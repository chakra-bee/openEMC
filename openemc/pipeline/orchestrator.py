"""Scenario orchestration: board → ports → FDTD → analysis.

This is the only subpackage allowed to import ``odb``, ``board``, ``em`` and
``analysis`` together (see ``docs/architecture.md``).  The orchestrator keeps
every stage as a small, separately cached step:

1. **import** -- load the ODB++ board (cached per path, mtime and size),
2. **stackup** -- build the z-aware :class:`~openemc.board.stackup.Stackup`,
3. **regions** -- reconstruct/snap the scenario's picked regions,
4. **ports** -- map regions to lumped openEMS ports,
5. **em** -- run :class:`openemc.em.runner.Runner` (twice for ``esd_bounce``:
   port 1 driven, then port 2 driven, so a full 2-port board model exists),
6. **spice** -- ``esd_bounce`` only: vector-fit the 2-port data and run the
   IEC 61000-4-2 gun through ngspice (see :mod:`openemc.pipeline.spice_stage`),
7. **analysis** -- spectra, coupling metrics and (for ``esd_bounce``) ground
   bounce/rebound metrics.

Caching
-------
Within one :class:`Orchestrator` instance every stage result is memoised by a
hash of its inputs, so re-running an unchanged scenario does not re-simulate.
The board import is additionally keyed on the file mtime/size.  When
``disk_cache`` is enabled (default) EM results are also written below
``<config.scratch_dir>/openemc_cache/<hash>/`` and reused across processes.

Progress
--------
The optional callback receives ``(stage, progress, message)`` where *progress*
is an **absolute** fraction in ``[0, 1]`` for the whole run (or ``None`` for an
indeterminate update) and *message* is a short human-readable line suitable for
a status bar.  The slices are fixed up front so a progress bar moves smoothly
and never goes backwards:

* import: 0 % – 2 %
* stackup: 2 % – 4 %
* regions: 4 % – 6 %
* ports: 6 % – 8 %
* EM run 1 (port 1 driven): 8 % – 45 %
* EM run 2 (port 2 driven): 45 % – 80 %
* spice (gun model → deck → ngspice): 80 % – 97 %
* analysis: 97 % – 100 %

``signaling`` has no second excitation and no SPICE stage, so its single FDTD
run occupies 8 %–97 %.  Live openEMS progress from
:meth:`openemc.em.runner.Runner.run` is forwarded inside each run's slice and
the runner's message is passed through (prefixed with ``run 1/2`` / ``run 2/2``
when there are two runs).  Every fraction is already absolute; consumers (the
viewer) display it directly and must not rescale per stage.

All coordinates are millimetres and all EM/analysis quantities SI (seconds,
volts, hertz).  Failures are raised as :class:`PipelineError` carrying the stage
name, with the original exception chained for diagnostics.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

import numpy as np

from openemc import em as em_module
from openemc import odb
from openemc.analysis.metrics import compute_all, metrics_summary, rise_time
from openemc.analysis.spectra import fft_spectrum, peak_frequencies
from openemc.board.regions import Region, describe_region, snap_point
from openemc.board.stackup import Stackup, stackup_from_board
from openemc.config import OpenEMCConfig
from openemc.em.results import EmResult
from openemc.em.runner import RunOptions
from openemc.odb.model import Board
from openemc.pipeline import spice_stage
from openemc.pipeline.scenario import Scenario
from openemc.spice import SpiceResult

#: Progress callback: ``callback(stage, progress_fraction_or_None, message)``.
ProgressCallback = Callable[[str, float | None, str], None]

#: Default pick-to-copper tolerance when a scenario region is re-snapped, mm.
DEFAULT_SNAP_TOLERANCE_MM = 1.0

#: Stage names, in execution order.  ``spice`` runs only for ``esd_bounce``.
STAGES = ("import", "stackup", "regions", "ports", "em", "spice", "analysis")

#: Absolute ``(start, end)`` progress fractions for each stage (see module docstring).
STAGE_PROGRESS: dict[str, tuple[float, float]] = {
    "import": (0.00, 0.02),
    "stackup": (0.02, 0.04),
    "regions": (0.04, 0.06),
    "ports": (0.06, 0.08),
    "em": (0.08, 0.80),
    "spice": (0.80, 0.97),
    "analysis": (0.97, 1.00),
}

#: ``esd_bounce`` first excitation (port 1 driven) slice.
EM_RUN1_PROGRESS = (0.08, 0.45)

#: ``esd_bounce`` reverse excitation (port 2 driven) slice.
EM_RUN2_PROGRESS = (0.45, 0.80)

#: ``signaling`` single-run slice (no SPICE stage, so it may run to 97 %).
EM_SINGLE_PROGRESS = (0.08, 0.97)

#: ``multi_probe`` single-run slice, leaving 80 %-97 % for the SPICE stage.
EM_MULTI_PROGRESS = (0.08, 0.80)

#: Directory below the config scratch root used for the on-disk EM cache.
CACHE_DIR_NAME = "openemc_cache"


class PipelineError(RuntimeError):
    """A pipeline stage failed.

    Attributes
    ----------
    stage:
        One of :data:`STAGES` (or ``"result"`` outside a run).
    detail:
        The original error message without the stage prefix.
    """

    def __init__(self, stage: str, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(f"[{stage}] {message}")
        self.stage = stage
        self.detail = message
        self.cause = cause


@dataclass
class RunResult:
    """Everything produced by one orchestrator run.

    Attributes
    ----------
    scenario:
        The request that produced this result.
    em_result:
        Time/frequency-domain port data from the FDTD stage (the forward run,
        port 1 driven).
    metrics:
        JSON-friendly analysis dictionary (coupling ratio, peaks, rise times,
        spectral peaks, bounce/rebound, ...).  Times are seconds, voltages
        volts.
    artifacts:
        Named output locations (``scenario.json``, ``em``, runner scratch dir,
        SPICE deck/subcircuit/Touchstone artifacts).
    log:
        Human-readable stage log lines.
    stage_times_s:
        Wall-clock duration per stage in seconds.
    wall_time_s:
        Total orchestration wall-clock time in seconds.
    em_result_reverse:
        Second FDTD result (port 2 driven) for ``esd_bounce``; ``None`` for
        ``signaling``.
    spice_result:
        Parsed ngspice waveforms for ``esd_bounce``; ``None`` otherwise.
    spice_deck_text, spice_subcircuit_text, spice_touchstone_text:
        Text artifacts from the SPICE stage (empty when it did not run).
    spice_metadata:
        JSON-friendly SPICE provenance (gun parameters, fit diagnostics).
    """

    scenario: Scenario
    em_result: EmResult
    metrics: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    stage_times_s: dict[str, float] = field(default_factory=dict)
    wall_time_s: float = 0.0
    em_result_reverse: EmResult | None = None
    spice_result: SpiceResult | None = None
    spice_deck_text: str = ""
    spice_subcircuit_text: str = ""
    spice_touchstone_text: str = ""
    spice_touchstone_name: str = "board.s2p"
    spice_metadata: dict[str, Any] = field(default_factory=dict)

    # -- reporting -------------------------------------------------------
    def summary_text(self) -> str:
        """Return a one-line metric summary (workflow aware)."""

        probe_bounce = self.metrics.get("probe_bounce")
        if isinstance(probe_bounce, Mapping) and probe_bounce:
            parts: list[str] = []
            for key in sorted(probe_bounce, key=lambda item: str(item)):
                entry = probe_bounce[key]
                if not isinstance(entry, Mapping):
                    continue
                value = entry.get("bounce_peak_v")
                if not isinstance(value, (int, float)):
                    continue
                label = str(entry.get("name") or f"P{key}")
                parts.append(f"{label}={float(value):.3e} V")
            if parts:
                return "probe bounce: " + ", ".join(parts) + "; " + metrics_summary(
                    self.metrics
                )

        bounce = self.metrics.get("bounce_peak_v")
        if isinstance(bounce, (int, float)):
            rebound = self.metrics.get("rebound_v")
            gun = self.metrics.get("gun_voltage_v")
            bounce_time = self.metrics.get("bounce_peak_time_s")
            parts = [f"bounce peak={float(bounce):.3e} V"]
            if isinstance(bounce_time, (int, float)):
                parts[0] += f" @ {float(bounce_time) * 1e9:.2f} ns"
            if isinstance(rebound, (int, float)):
                parts.append(f"rebound={float(rebound):.3e} V")
            if isinstance(gun, (int, float)):
                parts.append(f"gun={float(gun) / 1e3:.1f} kV")
            return ", ".join(parts) + "; " + metrics_summary(self.metrics)
        return metrics_summary(self.metrics)

    def spice_waveform(
        self,
        node: str = spice_stage.DEFAULT_PROBE_NODE,
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """Return ``(time_s, probe_voltage_v)`` from the SPICE stage, if any."""

        if self.spice_result is None:
            return None
        time = np.asarray(self.spice_result.time_s, dtype=float)
        voltage = np.asarray(self.spice_result.voltage(node), dtype=float)
        return time, voltage

    def spice_waveforms(self) -> list[tuple[str, np.ndarray, np.ndarray]]:
        """Return every SPICE probe waveform as ``(label, time_s, voltage_v)``.

        Multi-observation runs expose one entry per probe; the historical
        single-probe runs return the same one waveform as
        :meth:`spice_waveform` with a descriptive label.
        """

        if self.spice_result is None:
            return []
        time = np.asarray(self.spice_result.time_s, dtype=float)
        entries: list[tuple[str, np.ndarray, np.ndarray]] = []
        multi = self.spice_metadata.get("multi_probe")
        probe_entries = multi.get("probe_nodes") if isinstance(multi, Mapping) else None
        if isinstance(probe_entries, list) and probe_entries:
            by_port = {port.number: port for port in self.em_result.ports}
            for item in probe_entries:
                if not isinstance(item, Mapping) or "node" not in item:
                    continue
                number = int(item.get("port", 0))
                probe = by_port.get(number)
                name = str(item.get("name") or getattr(probe, "name", f"P{number}"))
                net = item.get("net")
                label = f"{name} ({net or 'no net'})"
                voltage = np.asarray(self.spice_result.voltage(str(item["node"])), dtype=float)
                entries.append((label, time, voltage))
            if entries:
                return entries
        waveform = self.spice_waveform()
        if waveform is None:
            return []
        probes = [port for port in self.em_result.ports if not port.is_source]
        probe = probes[0] if probes else None
        name = getattr(probe, "name", None) or "PROBE"
        net = getattr(probe, "net", None) or "no net"
        return [(f"ESD bounce @ {name} ({net})", waveform[0], waveform[1])]

    def summary(self) -> dict[str, Any]:
        """Return a JSON-friendly run summary (without the sample arrays)."""

        document: dict[str, Any] = {
            "scenario": self.scenario.name,
            "board": self.scenario.board,
            "workflow": self.scenario.workflow,
            "wall_time_s": self.wall_time_s,
            "stage_times_s": dict(self.stage_times_s),
            "metrics": _jsonable(self.metrics),
            "ports": [port.as_metadata() for port in self.em_result.ports],
            "artifacts": dict(self.artifacts),
            "log": list(self.log),
        }
        if self.spice_result is not None:
            document["spice"] = {
                "wall_time_s": float(self.spice_result.wall_time_s),
                "duration_s": float(self.spice_result.duration_s),
                "plotname": self.spice_result.plotname,
                "vectors": sorted(self.spice_result.variables),
                "metadata": _jsonable(self.spice_metadata),
            }
        return document

    # -- persistence -----------------------------------------------------
    def save(self, directory: str | Path) -> Path:
        """Write scenario, EM/SPICE arrays and analysis summary.

        Layout::

            <directory>/scenario.json
            <directory>/em/em_result.npz
            <directory>/em/result.json
            <directory>/em_reverse/...        # esd_bounce only
            <directory>/spice/deck.cir        # esd_bounce only
            <directory>/spice/OPENEMC_BOARD.sp
            <directory>/spice/board.s2p
            <directory>/spice/spice_result.npz
            <directory>/spice/spice_result.json
            <directory>/spice/raw/*.vraw
            <directory>/run_result.json
        """

        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        scenario_name = self.scenario.save(target / "scenario.json").name
        em_dir = self.em_result.save(target / "em")
        artifacts = dict(self.artifacts)
        artifacts["scenario"] = scenario_name
        artifacts["em"] = em_dir.name
        if self.em_result_reverse is not None:
            reverse_dir = self.em_result_reverse.save(target / "em_reverse")
            artifacts["em_reverse"] = reverse_dir.name
        if self.spice_result is not None:
            spice_dir = target / "spice"
            _save_spice_result(
                self.spice_result,
                spice_dir,
                deck_text=self.spice_deck_text,
                subcircuit_text=self.spice_subcircuit_text,
                touchstone_text=self.spice_touchstone_text,
                touchstone_name=self.spice_touchstone_name,
            )
            artifacts["spice"] = spice_dir.name
            if self.spice_touchstone_text:
                artifacts["touchstone"] = (
                    f"{spice_dir.name}/{self.spice_touchstone_name}"
                )
        document = {
            "wall_time_s": self.wall_time_s,
            "stage_times_s": dict(self.stage_times_s),
            "metrics": _jsonable(self.metrics),
            "artifacts": artifacts,
            "log": list(self.log),
            "spice_metadata": _jsonable(self.spice_metadata),
        }
        (target / "run_result.json").write_text(
            json.dumps(document, indent=2) + "\n", encoding="utf-8"
        )
        return target

    @classmethod
    def load(cls, directory: str | Path) -> RunResult:
        """Load a directory written by :meth:`save`."""

        root = Path(directory)
        summary_path = root / "run_result.json"
        if not summary_path.is_file():
            raise FileNotFoundError(f"{root} does not contain run_result.json")
        document = json.loads(summary_path.read_text(encoding="utf-8"))
        stored_artifacts = document.get("artifacts", {})
        scenario = Scenario.load(
            root / str(stored_artifacts.get("scenario", "scenario.json"))
        )
        em_dir = root / str(stored_artifacts.get("em", "em"))
        em_result = EmResult.load(em_dir)

        em_result_reverse: EmResult | None = None
        reverse_name = stored_artifacts.get("em_reverse")
        reverse_dir = root / str(reverse_name) if reverse_name else root / "em_reverse"
        try:
            if (reverse_dir / "em_result.npz").is_file():
                em_result_reverse = EmResult.load(reverse_dir)
        except (FileNotFoundError, KeyError, ValueError):
            em_result_reverse = None

        spice_result: SpiceResult | None = None
        spice_deck_text = ""
        spice_subcircuit_text = ""
        spice_touchstone_text = ""
        spice_name = stored_artifacts.get("spice")
        spice_dir = root / str(spice_name) if spice_name else root / "spice"
        loaded = _load_spice_result(spice_dir)
        if loaded is not None:
            (
                spice_result,
                spice_deck_text,
                spice_subcircuit_text,
                spice_touchstone_text,
            ) = loaded

        return cls(
            scenario=scenario,
            em_result=em_result,
            metrics=dict(document.get("metrics", {})),
            artifacts={
                str(key): str(value) for key, value in stored_artifacts.items()
            },
            log=[str(line) for line in document.get("log", [])],
            stage_times_s={
                str(key): float(value) for key, value in document.get("stage_times_s", {}).items()
            },
            wall_time_s=float(document.get("wall_time_s", 0.0)),
            em_result_reverse=em_result_reverse,
            spice_result=spice_result,
            spice_deck_text=spice_deck_text,
            spice_subcircuit_text=spice_subcircuit_text,
            spice_touchstone_text=spice_touchstone_text,
            spice_touchstone_name=Path(
                str(stored_artifacts.get("touchstone", "board.s2p"))
            ).name,
            spice_metadata=dict(document.get("spice_metadata", {})),
        )


def _jsonable(value: Any) -> Any:
    """Best-effort conversion of NumPy values to JSON-friendly objects."""

    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _save_spice_result(
    result: SpiceResult,
    directory: Path,
    *,
    deck_text: str = "",
    subcircuit_text: str = "",
    touchstone_text: str = "",
    touchstone_name: str = "board.s2p",
) -> None:
    """Write a :class:`SpiceResult` and its text artifacts below *directory*."""

    directory.mkdir(parents=True, exist_ok=True)
    if deck_text:
        (directory / "deck.cir").write_text(deck_text, encoding="utf-8")
    if subcircuit_text:
        (directory / "OPENEMC_BOARD.sp").write_text(subcircuit_text, encoding="utf-8")
    if touchstone_text:
        (directory / touchstone_name).write_text(touchstone_text, encoding="utf-8")

    variables = list(result.variables)
    arrays: dict[str, np.ndarray] = {"time_s": np.asarray(result.time_s)}
    for index, name in enumerate(variables):
        arrays[f"var{index}"] = np.asarray(result.variables[name])
    np.savez_compressed(directory / "spice_result.npz", **arrays)

    raw_files: list[str] = []
    raw_dir = directory / "raw"
    for raw_path in result.raw_paths:
        source = Path(raw_path)
        if not source.is_file():
            continue
        raw_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, raw_dir / source.name)
        raw_files.append(source.name)

    document = {
        "plotname": result.plotname,
        "scale_name": result.scale_name,
        "wall_time_s": float(result.wall_time_s),
        "returncode": int(result.returncode),
        "log_tail": result.log_tail,
        "metadata": _jsonable(result.metadata),
        "variables": variables,
        "raw_files": raw_files,
    }
    (directory / "spice_result.json").write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8"
    )


def _load_spice_result(
    directory: Path,
) -> tuple[SpiceResult, str, str, str] | None:
    """Load a :class:`SpiceResult` written by :func:`_save_spice_result`."""

    summary_path = directory / "spice_result.json"
    npz_path = directory / "spice_result.npz"
    if not (summary_path.is_file() and npz_path.is_file()):
        return None
    document = json.loads(summary_path.read_text(encoding="utf-8"))
    variable_names = [str(name) for name in document.get("variables", [])]
    with np.load(npz_path, allow_pickle=False) as data:
        time_s = np.asarray(data["time_s"])
        variables = {
            name: np.asarray(data[f"var{index}"])
            for index, name in enumerate(variable_names)
            if f"var{index}" in data
        }
    raw_dir = directory / "raw"
    raw_paths = tuple(sorted(raw_dir.glob("*"))) if raw_dir.is_dir() else ()
    result = SpiceResult(
        time_s=time_s,
        variables=variables,
        metadata=document.get("metadata", {}),
        plotname=str(document.get("plotname", "Transient Analysis")),
        scale_name=str(document.get("scale_name", "time")),
        raw_paths=raw_paths,
        log_tail=str(document.get("log_tail", "")),
        wall_time_s=float(document.get("wall_time_s", 0.0)),
        returncode=int(document.get("returncode", 0)),
    )
    deck_text = _read_optional(directory / "deck.cir")
    subcircuit_text = _read_optional(directory / "OPENEMC_BOARD.sp")
    touchstone_text = _read_optional(directory / "board.s2p")
    if not touchstone_text:
        candidates = sorted(directory.glob("board.s*p"))
        if candidates:
            touchstone_text = _read_optional(candidates[0])
    return result, deck_text, subcircuit_text, touchstone_text


def _read_optional(path: Path) -> str:
    """Return a text file's content, or an empty string when absent."""

    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _canonical(value: Any) -> str:
    """Return a stable JSON string used for hashing."""

    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), default=str)


def _digest(*parts: Any) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(_canonical(part).encode("utf-8"))
        hasher.update(b"\x1f")
    return hasher.hexdigest()


def _accepts_keyword(method: Any, name: str) -> bool:
    """Return ``True`` when *method* accepts keyword argument *name*."""

    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    if name in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _clip(fraction: float, low: float = 0.0, high: float = 1.0) -> float:
    """Clamp *fraction* to ``[low, high]``."""

    return min(max(float(fraction), low), high)


class Orchestrator:
    """Execute scenarios with stage-wise caching and progress reporting.

    Parameters
    ----------
    config:
        Filesystem configuration (scratch/cache root, openEMS interpreter).
    runner:
        Optional runner instance implementing
        ``run(board, stackup, ports, options) -> EmResult``.  When omitted a
        :class:`openemc.em.runner.Runner` is constructed lazily (so tests can
        monkeypatch ``openemc.em.Runner``).
    spice_runner:
        Optional ngspice runner implementing
        ``run(deck_text, out_dir) -> SpiceResult``.  When omitted an
        :class:`openemc.spice.runner.Runner` is constructed lazily.
    disk_cache:
        Reuse/write EM results below ``<scratch_dir>/openemc_cache``.

    The instance keeps board and stage caches; create a new orchestrator (or
    call :meth:`clear_cache`) to force a fresh simulation.
    """

    def __init__(
        self,
        config: OpenEMCConfig | None = None,
        *,
        runner: Any | None = None,
        spice_runner: Any | None = None,
        disk_cache: bool = True,
    ) -> None:
        self.config = config or OpenEMCConfig()
        self._runner = runner
        self._spice_runner = spice_runner
        self.disk_cache = disk_cache
        self.cache_root = Path(self.config.scratch_dir).expanduser() / CACHE_DIR_NAME
        self._boards: dict[tuple[str, int, int], Board] = {}
        self._memo: dict[tuple[str, str], Any] = {}

    # -- cache helpers ---------------------------------------------------
    def clear_cache(self) -> None:
        """Forget every in-memory stage result (disk cache is untouched)."""

        self._boards.clear()
        self._memo.clear()

    def _active_runner(self) -> Any:
        if self._runner is not None:
            return self._runner
        # Deliberately dynamic: tests and embedders monkeypatch em.Runner.
        return em_module.Runner(config=self.config)

    def _active_spice_runner(self) -> Any:
        if self._spice_runner is not None:
            return self._spice_runner
        from openemc.spice import Runner as SpiceRunner

        return SpiceRunner(config=self.config)

    # -- public API ------------------------------------------------------
    def run(
        self,
        scenario: Scenario | Mapping[str, Any],
        *,
        progress: ProgressCallback | None = None,
        base_dir: str | Path | None = None,
    ) -> RunResult:
        """Execute *scenario* end-to-end and return a :class:`RunResult`.

        Parameters
        ----------
        scenario:
            A :class:`Scenario` or a viewer-style mapping (``{"board": ...,
            "regions": [...]}``).
        progress:
            Optional ``(stage, fraction, message)`` callback called from the
            calling thread.
        base_dir:
            Directory used as the first resolution root for a relative board
            path (defaults to the process working directory).  If the board is
            not found there, :meth:`Scenario.resolved_board` falls back to the
            scenario file's directory, its parent and the repository root.

        Raises
        ------
        PipelineError
            With :attr:`PipelineError.stage` set to the failing stage.
        """

        if not isinstance(scenario, Scenario):
            scenario = Scenario.from_dict(dict(scenario))

        started = time.monotonic()
        log: list[str] = []
        stage_times: dict[str, float] = {}

        def notify(stage: str, fraction: float | None, message: str) -> None:
            log.append(f"[{stage}] {message}")
            if progress is not None:
                progress(stage, fraction, message)

        board_path = scenario.resolved_board(base_dir)
        scenario_hash = _digest(scenario.to_dict())
        if not str(scenario.board).strip():
            raise PipelineError("import", "scenario has no board path")

        import_start, import_end = STAGE_PROGRESS["import"]
        stackup_start, stackup_end = STAGE_PROGRESS["stackup"]
        regions_start, regions_end = STAGE_PROGRESS["regions"]
        ports_start, ports_end = STAGE_PROGRESS["ports"]
        multi = scenario.workflow == "multi_probe"

        # 1. import ------------------------------------------------------
        notify("import", import_start, f"Importing board {board_path}")
        stage_start = time.monotonic()
        board, board_key = self._import_board(board_path)
        stage_times["import"] = time.monotonic() - stage_start
        notify(
            "import",
            import_end,
            f"Board {board.name or board_path.name}: "
            f"{len(board.copper_layers)} copper layer(s), {len(board.nets)} net(s)",
        )

        # 2. stackup -----------------------------------------------------
        notify("stackup", stackup_start, "Building stackup")
        stage_start = time.monotonic()
        stackup, notes = self._build_stackup(board, board_key)
        stage_times["stackup"] = time.monotonic() - stage_start
        for note in notes:
            log.append(f"[stackup] {note}")
        notify(
            "stackup",
            stackup_end,
            f"Stackup: {len(stackup)} layer(s), {len(notes)} note(s)",
        )

        # 3. regions -----------------------------------------------------
        notify("regions", regions_start, "Resolving picked regions")
        stage_start = time.monotonic()
        regions = self._resolve_regions(board, stackup, scenario, scenario_hash, board_key)
        stage_times["regions"] = time.monotonic() - stage_start
        notify("regions", regions_end, f"{len(regions)} region(s) ready")

        # 4. ports -------------------------------------------------------
        notify("ports", ports_start, "Creating lumped ports")
        stage_start = time.monotonic()
        ports = self._build_ports(
            board,
            stackup,
            regions,
            scenario_hash,
            board_key,
            scenario=scenario,
        )
        stage_times["ports"] = time.monotonic() - stage_start
        notify(
            "ports",
            ports_end,
            ", ".join(f"{port.name} ({port.topology}/{port.kind})" for port in ports),
        )

        # 5. EM ----------------------------------------------------------
        options = self._run_options(scenario)
        esd = scenario.workflow == "esd_bounce"
        em_result, em_result_reverse, em_keys = self._run_em_stage(
            board,
            stackup,
            ports,
            options,
            scenario,
            board_key,
            esd=esd,
            notify=notify,
            progress=progress,
            stage_times=stage_times,
        )

        # 6. SPICE -------------------------------------------------------
        spice_data: spice_stage.SpiceStageResult | None = None
        if esd:
            spice_data = self._run_spice_stage(
                em_result,
                em_result_reverse,
                em_keys,
                scenario,
                options,
                notify=notify,
                stage_times=stage_times,
            )
        elif multi:
            spice_data = self._run_multiprobe_spice_stage(
                em_result,
                em_keys,
                scenario,
                options,
                notify=notify,
                stage_times=stage_times,
            )

        # 7. analysis ----------------------------------------------------
        analysis_start, analysis_end = STAGE_PROGRESS["analysis"]
        notify("analysis", analysis_start, "Computing spectra and metrics")
        stage_start = time.monotonic()
        try:
            metrics = self._analyse(scenario, em_result)
            metrics["fdtd_runs"] = len(em_keys)
            if spice_data is not None and multi:
                probe_bounce = _multiprobe_bounce_metrics(em_result, spice_data)
                metrics["probe_bounce"] = probe_bounce
                metrics["probe_count"] = len(probe_bounce)
            elif spice_data is not None:
                raw_probe = _raw_probe_waveform(em_result)
                spice_metrics = spice_stage.bounce_metrics(
                    spice_data.result,
                    gun_voltage_v=spice_data.gun.v0_v,
                    raw_probe=raw_probe,
                )
                metrics.update(spice_metrics)
                spice_data.metadata["fit_artifact"] = spice_metrics["fit_artifact"]
                delta = self._overlay_delta(
                    scenario, em_keys, spice_metrics, raw_probe=raw_probe
                )
                if delta is not None:
                    metrics["overlay_delta"] = delta
        except Exception as exc:
            raise PipelineError("analysis", f"analysis failed: {exc}", cause=exc) from exc
        stage_times["analysis"] = time.monotonic() - stage_start
        notify("analysis", analysis_end, metrics_summary(metrics))

        artifacts: dict[str, str] = {}
        scratch = getattr(em_result, "scratch_dir", None)
        if scratch is not None:
            artifacts["em_scratch"] = str(scratch)
        if em_result_reverse is not None:
            reverse_scratch = getattr(em_result_reverse, "scratch_dir", None)
            if reverse_scratch is not None:
                artifacts["em_reverse_scratch"] = str(reverse_scratch)
        if spice_data is not None:
            artifacts["spice_scratch"] = str(spice_data.directory)
            artifacts["spice_deck"] = str(spice_data.directory / "circuit.cir")
            artifacts["spice_subcircuit"] = str(spice_data.directory / "OPENEMC_BOARD.sp")
            artifacts["touchstone"] = str(spice_data.touchstone_path)

        result = RunResult(
            scenario=scenario,
            em_result=em_result,
            metrics=metrics,
            artifacts=artifacts,
            log=log,
            stage_times_s=stage_times,
            wall_time_s=time.monotonic() - started,
            em_result_reverse=em_result_reverse,
            spice_result=spice_data.result if spice_data is not None else None,
            spice_deck_text=spice_data.deck_text if spice_data is not None else "",
            spice_subcircuit_text=(
                spice_data.subcircuit_text if spice_data is not None else ""
            ),
            spice_touchstone_text=(
                spice_data.touchstone_text if spice_data is not None else ""
            ),
            spice_touchstone_name=(
                f"board{Path(spice_data.touchstone_path).suffix}"
                if spice_data is not None and multi
                else "board.s2p"
            ),
            spice_metadata=dict(spice_data.metadata) if spice_data is not None else {},
        )
        notify("done", 1.0, f"Completed in {result.wall_time_s:.2f} s")
        return result

    # -- stages ----------------------------------------------------------
    def _run_em_stage(
        self,
        board: Board,
        stackup: Stackup,
        ports: list[Any],
        options: RunOptions,
        scenario: Scenario,
        board_key: str,
        *,
        esd: bool,
        notify: Callable[[str, float | None, str], None],
        progress: ProgressCallback | None = None,
        stage_times: dict[str, float],
    ) -> tuple[EmResult, EmResult | None, list[str]]:
        """Run one or two FDTD simulations (two for a 2-port ESD model).

        Each excitation direction is cached independently; the cache key is a
        digest of the board, the exact port set (including which port is
        driven) and the EM options.  A SPICE-only option change therefore
        reuses both FDTD results.

        Each run occupies a fixed absolute slice (:data:`EM_RUN1_PROGRESS`,
        :data:`EM_RUN2_PROGRESS`, or :data:`EM_SINGLE_PROGRESS` for
        ``signaling``); the runner's live ``progress(fraction, message)`` is
        rescaled into that slice and forwarded through ``notify``.
        """

        if esd:
            first_slice = EM_RUN1_PROGRESS
        elif scenario.workflow == "multi_probe":
            first_slice = EM_MULTI_PROGRESS
        else:
            first_slice = EM_SINGLE_PROGRESS
        plan: list[tuple[list[Any], str, tuple[float, float]]] = [
            (ports, "port 1 excitation", first_slice)
        ]
        if esd:
            if len(ports) != 2:
                raise PipelineError(
                    "em",
                    "esd_bounce needs exactly two ports (injection + probe) to "
                    f"build a 2-port board model; got {len(ports)}",
                )
            reverse_ports = [
                replace(ports[0], kind="probe"),
                replace(ports[1], kind="excite"),
            ]
            plan.append((reverse_ports, "port 2 excitation", EM_RUN2_PROGRESS))

        results: list[EmResult] = []
        keys: list[str] = []
        elapsed_total = 0.0
        run_count = len(plan)
        for index, (run_ports, label, (start_fraction, done_fraction)) in enumerate(plan):
            key = _digest(
                board_key,
                [port.as_dict() for port in run_ports],
                scenario.em,
            )
            keys.append(key)
            cached = self._memo.get(("em", key))
            if cached is not None:
                results.append(cached)
                notify("em", done_fraction, f"Reusing cached EM result ({label})")
                continue
            disk = self._load_disk_em(key)
            if disk is not None:
                self._memo[("em", key)] = disk
                results.append(disk)
                notify(
                    "em",
                    done_fraction,
                    f"Loaded cached EM result from disk ({label})",
                )
                continue
            notify(
                "em",
                start_fraction,
                f"Running openEMS FDTD ({label}); this may take a while",
            )

            def forward_run_progress(
                fraction: float,
                message: str,
                *,
                _start: float = start_fraction,
                _done: float = done_fraction,
                _index: int = index,
            ) -> None:
                """Map one run-local fraction into its absolute slice."""

                overall = _start + (_done - _start) * _clip(fraction)
                prefix = f"run {_index + 1}/{run_count}: " if run_count > 1 else ""
                notify("em", _clip(overall, _start, _done), prefix + message)

            runner = self._active_runner()
            callback = forward_run_progress if progress is not None else None
            stage_start = time.monotonic()
            try:
                if callback is not None and _accepts_keyword(runner.run, "progress"):
                    value = runner.run(
                        board, stackup, run_ports, options, progress=callback
                    )
                else:
                    value = runner.run(board, stackup, run_ports, options)
            except PipelineError:
                raise
            except Exception as exc:
                raise PipelineError(
                    "em", f"FDTD run failed ({label}): {exc}", cause=exc
                ) from exc
            elapsed = time.monotonic() - stage_start
            elapsed_total += elapsed
            self._memo[("em", key)] = value
            self._store_disk_em(key, value)
            results.append(value)
            notify(
                "em",
                done_fraction,
                f"FDTD finished ({label}) in {elapsed:.2f} s "
                f"({len(getattr(value, 'ports', ()))} port(s))",
            )

        stage_times["em"] = elapsed_total
        if esd:
            em_end = STAGE_PROGRESS["em"][1]
            notify("em", em_end, "2-port FDTD data ready (forward + reverse excitation)")
            return results[0], results[1], keys
        return results[0], None, keys

    def _run_spice_stage(
        self,
        forward: EmResult,
        reverse: EmResult | None,
        em_keys: list[str],
        scenario: Scenario,
        options: RunOptions,
        *,
        notify: Callable[[str, float | None, str], None],
        stage_times: dict[str, float],
    ) -> spice_stage.SpiceStageResult:
        """Fit the board model and run the ESD gun through ngspice."""

        if reverse is None:
            raise PipelineError(
                "spice", "the ESD stage needs both FDTD excitation directions"
            )
        spice_key = _digest(
            em_keys[0], em_keys[1], scenario.spice, scenario.name
        )
        spice_start, spice_end = STAGE_PROGRESS["spice"]
        cached = self._memo.get(("spice", spice_key))
        if cached is not None:
            stage_times["spice"] = 0.0
            notify("spice", spice_end, "Reusing cached SPICE result")
            return cached

        directory = self.cache_root / spice_key / "spice"
        # ngspice itself is very short; these text milestones make the coarse
        # 80 %-97 % slice meaningful without instrumenting spice_stage.
        notify("spice", spice_start, "Building the IEC 61000-4-2 gun model")
        notify("spice", 0.82, "Vector-fitting the board and writing the deck")
        notify("spice", 0.86, "Running the ngspice transient")
        stage_start = time.monotonic()
        try:
            data = spice_stage.run_esd_stage(
                (forward, reverse),
                scenario.spice,
                runner=self._active_spice_runner(),
                out_dir=directory,
                fmax_hz=float(options.fmax_hz),
                board_name=scenario.name or "board",
                title=f"openEMC ESD bounce: {scenario.name or 'scenario'}",
            )
        except Exception as exc:
            raise PipelineError("spice", f"SPICE stage failed: {exc}", cause=exc) from exc
        stage_times["spice"] = time.monotonic() - stage_start
        self._memo[("spice", spice_key)] = data
        notify(
            "spice",
            spice_end,
            f"ngspice finished in {stage_times['spice']:.2f} s "
            f"({len(getattr(data.result, 'variables', ()))} vector(s))",
        )
        return data

    def _run_multiprobe_spice_stage(
        self,
        forward: EmResult,
        em_keys: list[str],
        scenario: Scenario,
        options: RunOptions,
        *,
        notify: Callable[[str, float | None, str], None],
        stage_times: dict[str, float],
    ) -> spice_stage.SpiceStageResult:
        """Fit the forward-only response map and run the ESD gun once."""

        spice_key = _digest(em_keys[0], scenario.spice, scenario.name, "multi_probe")
        spice_start, spice_end = STAGE_PROGRESS["spice"]
        cached = self._memo.get(("spice", spice_key))
        if cached is not None:
            stage_times["spice"] = 0.0
            notify("spice", spice_end, "Reusing cached SPICE result")
            return cached

        directory = self.cache_root / spice_key / "spice"
        notify("spice", spice_start, "Building the IEC 61000-4-2 gun model")
        notify(
            "spice",
            0.82,
            "Vector-fitting Z11 and the probe transfer map; writing the deck",
        )
        notify("spice", 0.86, "Running the ngspice transient")
        stage_start = time.monotonic()
        try:
            data = spice_stage.run_multi_probe_stage(
                forward,
                scenario.spice,
                runner=self._active_spice_runner(),
                out_dir=directory,
                fmax_hz=float(options.fmax_hz),
                board_name=scenario.name or "board",
                title=f"openEMC multi-probe ESD: {scenario.name or 'scenario'}",
            )
        except Exception as exc:
            raise PipelineError("spice", f"SPICE stage failed: {exc}", cause=exc) from exc
        stage_times["spice"] = time.monotonic() - stage_start
        self._memo[("spice", spice_key)] = data
        notify(
            "spice",
            spice_end,
            f"ngspice finished in {stage_times['spice']:.2f} s "
            f"({len(getattr(data.result, 'variables', ()))} vector(s))",
        )
        return data

    def _import_board(self, path: Path) -> tuple[Board, str]:
        try:
            stat = path.stat()
        except OSError as exc:
            raise PipelineError("import", f"board not found: {path}", cause=exc) from exc
        key = (str(path), int(stat.st_mtime_ns), int(stat.st_size))
        cached = self._boards.get(key)
        if cached is not None:
            return cached, _digest("board", key)
        try:
            board = odb.load(path)
        except Exception as exc:
            raise PipelineError("import", f"could not load {path}: {exc}", cause=exc) from exc
        self._boards[key] = board
        return board, _digest("board", key)

    def _build_stackup(self, board: Board, board_key: str) -> tuple[Stackup, list[str]]:
        key = ("stackup", board_key)
        cached = self._memo.get(key)
        if cached is not None:
            return cached
        try:
            stackup, notes = stackup_from_board(board)
        except Exception as exc:
            raise PipelineError("stackup", f"stackup build failed: {exc}", cause=exc) from exc
        value = (stackup, list(notes))
        self._memo[key] = value
        return value

    def _resolve_regions(
        self,
        board: Board,
        stackup: Stackup,
        scenario: Scenario,
        scenario_hash: str,
        board_key: str,
    ) -> list[Region]:
        key = ("regions", _digest(board_key, scenario_hash))
        cached = self._memo.get(key)
        if cached is not None:
            return list(cached)
        raw_regions = list(scenario.regions)
        if scenario.workflow == "multi_probe":
            raw_regions.extend(scenario.probes)
        if not raw_regions:
            raise PipelineError("regions", "scenario contains no regions")
        regions = [
            self._region_from_dict(board, stackup, raw, index)
            for index, raw in enumerate(raw_regions)
        ]
        self._memo[key] = regions
        return list(regions)

    def _region_from_dict(
        self,
        board: Board,
        stackup: Stackup,
        raw: Mapping[str, Any],
        index: int,
    ) -> Region:
        try:
            x = float(raw["x"])
            y = float(raw["y"])
            radius = float(raw.get("radius", 0.5))
            kind = str(raw.get("kind") or ("injection" if index == 0 else "probe"))
            name = str(raw.get("name") or f"P{index + 1}")
            layer = raw.get("layer")
            layer = str(layer) if layer is not None else None
            z_hint = raw.get("z")
            z_hint = float(z_hint) if z_hint is not None else None
            snapped = bool(raw.get("snapped", False))
            net = raw.get("net")
            net = str(net) if net is not None else None
            component = raw.get("component")
            component = str(component) if component is not None else None
            pin = raw.get("pin")
            pin = str(pin) if pin is not None else None
            distance = float(raw.get("distance", 0.0))
        except (KeyError, TypeError, ValueError) as exc:
            raise PipelineError(
                "regions", f"invalid region {index}: {raw!r} ({exc})", cause=exc
            ) from exc

        if snapped and layer is not None:
            return Region(
                name=name,
                kind=kind,
                x=x,
                y=y,
                z_hint=z_hint,
                layer=layer,
                net=net,
                radius=max(radius, 0.0),
                component=component,
                pin=pin,
                distance=distance,
                snapped=True,
            )

        # Missing/unsnapped metadata (hand-written or CLI scenario): re-snap.
        try:
            snap = snap_point(
                board,
                x,
                y,
                threshold=DEFAULT_SNAP_TOLERANCE_MM,
                layer=layer,
                stackup=stackup,
            )
        except Exception as exc:
            raise PipelineError(
                "regions", f"snapping region {name!r} failed: {exc}", cause=exc
            ) from exc
        if snap is None:
            return Region(
                name=name,
                kind=kind,
                x=x,
                y=y,
                z_hint=z_hint,
                layer=layer,
                net=net,
                radius=max(radius, 0.0),
                component=component,
                pin=pin,
                distance=distance,
                snapped=False,
            )
        return Region(
            name=name,
            kind=kind,
            x=snap.x,
            y=snap.y,
            z_hint=z_hint if z_hint is not None else snap.z,
            layer=layer or snap.layer,
            net=snap.net or net,
            radius=max(radius, 0.0),
            component=snap.component or component,
            pin=snap.pin or pin,
            distance=snap.distance,
            snapped=True,
        )

    def _build_ports(
        self,
        board: Board,
        stackup: Stackup,
        regions: list[Region],
        scenario_hash: str,
        board_key: str,
        *,
        scenario: Scenario | None = None,
    ) -> list[Any]:
        key = (
            "ports",
            _digest(board_key, scenario_hash, [describe_region(region) for region in regions]),
        )
        cached = self._memo.get(key)
        if cached is not None:
            return list(cached)
        try:
            ports = em_module.ports_from_regions(board, stackup, regions)
            if scenario is not None and scenario.workflow == "multi_probe":
                if scenario.differential_pairs:
                    ports.extend(
                        em_module.ports_from_differential_pairs(
                            board,
                            stackup,
                            scenario.differential_pairs,
                            start_number=len(ports) + 1,
                        )
                    )
                sources = [port for port in ports if port.excited]
                if len(sources) != 1:
                    raise ValueError(
                        "multi_probe needs exactly one injection region "
                        f"(got {len(sources)})"
                    )
                if sources[0] is not ports[0]:
                    ordered = [sources[0], *(port for port in ports if port is not sources[0])]
                    ports = [
                        replace(port, number=index + 1)
                        for index, port in enumerate(ordered)
                    ]
        except Exception as exc:
            raise PipelineError("ports", str(exc), cause=exc) from exc
        self._memo[key] = ports
        return list(ports)

    def _run_options(self, scenario: Scenario) -> RunOptions:
        allowed = {item.name for item in fields(RunOptions)}
        unknown = sorted(set(scenario.em) - allowed)
        if unknown:
            raise PipelineError(
                "em",
                f"unknown EM option(s) {unknown}; supported: {sorted(allowed)}",
            )
        try:
            return RunOptions(**scenario.em)
        except (TypeError, ValueError) as exc:
            raise PipelineError("em", f"invalid EM options: {exc}", cause=exc) from exc

    def _overlay_delta(
        self,
        scenario: Scenario,
        em_keys: list[str],
        current_metrics: dict[str, Any],
        *,
        raw_probe: tuple[Any, Any] | None,
    ) -> dict[str, Any] | None:
        """Return the overlay-vs-bare bounce delta when the bare run is cached.

        The bare SPICE result is only available when the same orchestrator has
        already run the scenario without ``spice.components`` (the common
        interactive comparison).  No extra FDTD or ngspice run is forced.
        """

        if not scenario.spice.get("components"):
            return None
        if len(em_keys) < 2:
            return None
        bare_options = {
            key: value for key, value in scenario.spice.items() if key != "components"
        }
        bare_key = _digest(em_keys[0], em_keys[1], bare_options, scenario.name)
        cached = self._memo.get(("spice", bare_key))
        if cached is None:
            return None
        bare = spice_stage.bounce_metrics(
            cached.result,
            gun_voltage_v=cached.gun.v0_v,
            raw_probe=raw_probe,
        )
        current = float(current_metrics.get("bounce_peak_v", float("nan")))
        baseline = float(bare["bounce_peak_v"])
        delta = current - baseline
        relative = (
            delta / baseline
            if np.isfinite(baseline) and baseline != 0.0
            else None
        )
        return {
            "available": True,
            "bare_bounce_peak_v": baseline,
            "overlay_bounce_peak_v": current,
            "delta_v": delta,
            "relative": relative,
            "bare_bounce_peak_time_s": float(bare["bounce_peak_time_s"]),
            "overlay_bounce_peak_time_s": float(
                current_metrics.get("bounce_peak_time_s", float("nan"))
            ),
        }

    def _analyse(self, scenario: Scenario, em_result: EmResult) -> dict[str, Any]:
        ports = tuple(getattr(em_result, "ports", ()))
        if not ports:
            raise ValueError("EM result contains no ports")
        sources = [port for port in ports if getattr(port, "is_source", False)]
        probes = [port for port in ports if not getattr(port, "is_source", False)]
        source = sources[0] if sources else ports[0]
        probe = probes[0] if probes else (ports[1] if len(ports) > 1 else None)

        metrics: dict[str, Any] = {
            "workflow": scenario.workflow,
            "source_port": source.number,
            "probe_port": probe.number if probe is not None else None,
            "ports": {},
        }
        reference: tuple[str, float] | None = None
        for port in ports:
            entry: dict[str, Any] = {
                "name": port.name,
                "kind": port.kind,
                "net": port.net,
                "peak_v": float(getattr(port, "peak_voltage_v", 0.0)),
                "peak_to_peak_v": float(np.ptp(port.voltage_v)),
                "duration_s": float(getattr(port, "duration_s", 0.0)),
                "rise_time_s": None,
                "peak_freqs_hz": [],
            }
            try:
                entry["rise_time_s"] = float(rise_time(port.time_s, port.voltage_v))
            except (ValueError, TypeError):
                entry["rise_time_s"] = None
            try:
                freq, spectrum = fft_spectrum(port.time_s, port.voltage_v)
                entry["peak_freqs_hz"] = [
                    [float(f), float(a)] for f, a in peak_frequencies(freq, spectrum, count=3)
                ]
                if reference is None and freq.size > 1:
                    reference = ("bin_hz", float(freq[1] - freq[0]))
            except (ValueError, TypeError):
                entry["peak_freqs_hz"] = []
            metrics["ports"][str(port.number)] = entry

        if reference is not None:
            metrics["fft_resolution_hz"] = reference[1]

        if probe is not None:
            common = compute_all(
                source_t=source.time_s,
                source_v=source.voltage_v,
                probe_t=probe.time_s,
                probe_v=probe.voltage_v,
            )
            metrics.update(common)
            metrics["coupling_ratio"] = _coupling_or_none(em_result, probe, source)
            ratios: dict[str, float] = {}
            probe_metrics: dict[str, Any] = {}
            for source_port in sources:
                for probe_port in probes:
                    value = _coupling_or_none(em_result, probe_port, source_port)
                    if value is not None:
                        ratios[f"{probe_port.number}<-{source_port.number}"] = value
            if len(probes) > 1:
                for probe_port in probes:
                    try:
                        entry = compute_all(
                            source_t=source.time_s,
                            source_v=source.voltage_v,
                            probe_t=probe_port.time_s,
                            probe_v=probe_port.voltage_v,
                        )
                    except (ValueError, TypeError):
                        entry = {}
                    entry["coupling_ratio"] = _coupling_or_none(
                        em_result, probe_port, source
                    )
                    entry["name"] = probe_port.name
                    entry["net"] = probe_port.net
                    probe_metrics[str(probe_port.number)] = entry
            metrics["coupling_ratios"] = ratios
            if probe_metrics:
                metrics["probe_metrics"] = probe_metrics
        return _jsonable(metrics)

    # -- disk cache ------------------------------------------------------
    def _disk_em_dir(self, key: str) -> Path:
        return self.cache_root / key / "em"

    def _load_disk_em(self, key: str) -> EmResult | None:
        if not self.disk_cache:
            return None
        directory = self._disk_em_dir(key)
        try:
            if (directory / "em_result.npz").is_file() and (directory / "result.json").is_file():
                return EmResult.load(directory)
        except Exception:  # noqa: BLE001 - a corrupt cache must never fail a run
            return None
        return None

    def _store_disk_em(self, key: str, result: EmResult) -> None:
        if not self.disk_cache:
            return
        try:
            result.save(self._disk_em_dir(key))
        except Exception:  # noqa: BLE001 - caching is best effort
            return


def _raw_probe_waveform(em_result: EmResult) -> tuple[Any, Any] | None:
    """Return ``(time_s, voltage_v)`` for the raw forward-run probe port."""

    for port in getattr(em_result, "ports", ()):
        if not getattr(port, "is_source", False):
            return port.time_s, port.voltage_v
    return None


def _multiprobe_bounce_metrics(
    em_result: EmResult,
    spice_data: spice_stage.SpiceStageResult,
) -> dict[str, dict[str, Any]]:
    """Return per-probe bounce metrics mapped by probe port number."""

    entries = ((spice_data.metadata.get("multi_probe") or {}).get("probe_nodes")) or []
    by_port = {port.number: port for port in getattr(em_result, "ports", ())}
    metrics: dict[str, dict[str, Any]] = {}
    for item in entries:
        number = int(item.get("port", 0))
        probe = by_port.get(number)
        if probe is None:
            continue
        value = spice_stage.bounce_metrics(
            spice_data.result,
            gun_voltage_v=spice_data.gun.v0_v,
            node=str(item.get("node", f"prb{number}")),
            raw_probe=(probe.time_s, probe.voltage_v),
        )
        value["name"] = str(item.get("name") or getattr(probe, "name", f"P{number}"))
        value["net"] = item.get("net", getattr(probe, "net", None))
        value["node"] = str(item.get("node", f"prb{number}"))
        metrics[str(number)] = value
    return metrics


def _coupling_or_none(em_result: EmResult, probe: Any, source: Any) -> float | None:
    """Return a finite coupling ratio or ``None`` when it is undefined."""

    try:
        value = float(em_result.coupling_ratio(probe, source))
    except (ValueError, ZeroDivisionError, KeyError):
        return None
    if not np.isfinite(value):
        return None
    return value


__all__ = [
    "CACHE_DIR_NAME",
    "DEFAULT_SNAP_TOLERANCE_MM",
    "EM_MULTI_PROGRESS",
    "EM_RUN1_PROGRESS",
    "EM_RUN2_PROGRESS",
    "EM_SINGLE_PROGRESS",
    "STAGES",
    "STAGE_PROGRESS",
    "Orchestrator",
    "PipelineError",
    "ProgressCallback",
    "RunResult",
]
