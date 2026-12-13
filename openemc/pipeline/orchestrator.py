"""Scenario orchestration: board → ports → FDTD → analysis.

This is the only subpackage allowed to import ``odb``, ``board``, ``em`` and
``analysis`` together (see ``docs/architecture.md``).  The orchestrator keeps
every stage as a small, separately cached step:

1. **import** -- load the ODB++ board (cached per path, mtime and size),
2. **stackup** -- build the z-aware :class:`~openemc.board.stackup.Stackup`,
3. **regions** -- reconstruct/snap the scenario's picked regions,
4. **ports** -- map regions to lumped openEMS ports,
5. **em** -- run :class:`openemc.em.runner.Runner`,
6. **analysis** -- spectra and domain metrics.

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
is a fraction in ``[0, 1]`` (or ``None`` for an indeterminate update) and
*message* is a short human-readable line suitable for a status bar.

All coordinates are millimetres and all EM/analysis quantities SI (seconds,
volts, hertz).  Failures are raised as :class:`PipelineError` carrying the stage
name, with the original exception chained for diagnostics.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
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
from openemc.pipeline.scenario import Scenario

#: Progress callback: ``callback(stage, progress_fraction_or_None, message)``.
ProgressCallback = Callable[[str, float | None, str], None]

#: Default pick-to-copper tolerance when a scenario region is re-snapped, mm.
DEFAULT_SNAP_TOLERANCE_MM = 1.0

#: Stage names, in execution order.
STAGES = ("import", "stackup", "regions", "ports", "em", "analysis")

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
        Time/frequency-domain port data from the FDTD stage.
    metrics:
        JSON-friendly analysis dictionary (coupling ratio, peaks, rise times,
        spectral peaks, ...).  Times are seconds, voltages volts.
    artifacts:
        Named output locations (``scenario.json``, ``em``, runner scratch dir).
    log:
        Human-readable stage log lines.
    stage_times_s:
        Wall-clock duration per stage in seconds.
    wall_time_s:
        Total orchestration wall-clock time in seconds.
    """

    scenario: Scenario
    em_result: EmResult
    metrics: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    stage_times_s: dict[str, float] = field(default_factory=dict)
    wall_time_s: float = 0.0

    # -- reporting -------------------------------------------------------
    def summary_text(self) -> str:
        """Return a one-line metric summary (coupling, probe peak, delay)."""

        return metrics_summary(self.metrics)

    def summary(self) -> dict[str, Any]:
        """Return a JSON-friendly run summary (without the sample arrays)."""

        return {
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

    # -- persistence -----------------------------------------------------
    def save(self, directory: str | Path) -> Path:
        """Write scenario, EM arrays and analysis summary; return the directory.

        Layout::

            <directory>/scenario.json
            <directory>/em/em_result.npz
            <directory>/em/result.json
            <directory>/run_result.json
        """

        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        scenario_name = self.scenario.save(target / "scenario.json").name
        em_dir = self.em_result.save(target / "em")
        artifacts = dict(self.artifacts)
        artifacts["scenario"] = scenario_name
        artifacts["em"] = em_dir.name
        document = {
            "wall_time_s": self.wall_time_s,
            "stage_times_s": dict(self.stage_times_s),
            "metrics": _jsonable(self.metrics),
            "artifacts": artifacts,
            "log": list(self.log),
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
        scenario = Scenario.load(
            root / str(document.get("artifacts", {}).get("scenario", "scenario.json"))
        )
        em_dir = root / str(document.get("artifacts", {}).get("em", "em"))
        em_result = EmResult.load(em_dir)
        return cls(
            scenario=scenario,
            em_result=em_result,
            metrics=dict(document.get("metrics", {})),
            artifacts={
                str(key): str(value) for key, value in document.get("artifacts", {}).items()
            },
            log=[str(line) for line in document.get("log", [])],
            stage_times_s={
                str(key): float(value) for key, value in document.get("stage_times_s", {}).items()
            },
            wall_time_s=float(document.get("wall_time_s", 0.0)),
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


def _canonical(value: Any) -> str:
    """Return a stable JSON string used for hashing."""

    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), default=str)


def _digest(*parts: Any) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(_canonical(part).encode("utf-8"))
        hasher.update(b"\x1f")
    return hasher.hexdigest()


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
        disk_cache: bool = True,
    ) -> None:
        self.config = config or OpenEMCConfig()
        self._runner = runner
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
            Directory used to resolve a relative board path (defaults to the
            process working directory).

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

        # 1. import ------------------------------------------------------
        notify("import", 0.0, f"Importing board {board_path}")
        stage_start = time.monotonic()
        board, board_key = self._import_board(board_path)
        stage_times["import"] = time.monotonic() - stage_start
        notify(
            "import",
            0.05,
            f"Board {board.name or board_path.name}: "
            f"{len(board.copper_layers)} copper layer(s), {len(board.nets)} net(s)",
        )

        # 2. stackup -----------------------------------------------------
        notify("stackup", 0.05, "Building stackup")
        stage_start = time.monotonic()
        stackup, notes = self._build_stackup(board, board_key)
        stage_times["stackup"] = time.monotonic() - stage_start
        for note in notes:
            log.append(f"[stackup] {note}")
        notify("stackup", 0.10, f"Stackup: {len(stackup)} layer(s), {len(notes)} note(s)")

        # 3. regions -----------------------------------------------------
        notify("regions", 0.10, "Resolving picked regions")
        stage_start = time.monotonic()
        regions = self._resolve_regions(board, stackup, scenario, scenario_hash, board_key)
        stage_times["regions"] = time.monotonic() - stage_start
        notify("regions", 0.15, f"{len(regions)} region(s) ready")

        # 4. ports -------------------------------------------------------
        notify("ports", 0.15, "Creating lumped ports")
        stage_start = time.monotonic()
        ports = self._build_ports(board, stackup, regions, scenario_hash, board_key)
        stage_times["ports"] = time.monotonic() - stage_start
        notify("ports", 0.20, ", ".join(f"{port.name} ({port.kind})" for port in ports))

        # 5. EM ----------------------------------------------------------
        options = self._run_options(scenario)
        em_key = _digest(
            board_key,
            [port.as_dict() for port in ports],
            scenario.em,
        )
        cached = self._memo.get(("em", em_key))
        if cached is not None:
            em_result: EmResult = cached
            notify("em", 0.90, "Reusing cached EM result")
        else:
            em_result = self._load_disk_em(em_key)
            if em_result is not None:
                self._memo[("em", em_key)] = em_result
                notify("em", 0.90, "Loaded cached EM result from disk")
            else:
                notify("em", 0.20, "Running openEMS FDTD (this may take a while)")
                stage_start = time.monotonic()
                try:
                    em_result = self._active_runner().run(board, stackup, ports, options)
                except PipelineError:
                    raise
                except Exception as exc:
                    raise PipelineError("em", f"FDTD run failed: {exc}", cause=exc) from exc
                stage_times["em"] = time.monotonic() - stage_start
                self._memo[("em", em_key)] = em_result
                self._store_disk_em(em_key, em_result)
                notify(
                    "em",
                    0.90,
                    f"FDTD finished in {stage_times['em']:.2f} s "
                    f"({len(getattr(em_result, 'ports', ()))} port(s))",
                )
        stage_times.setdefault("em", 0.0)

        # 6. analysis ----------------------------------------------------
        notify("analysis", 0.90, "Computing spectra and metrics")
        stage_start = time.monotonic()
        try:
            metrics = self._analyse(scenario, em_result)
        except Exception as exc:
            raise PipelineError("analysis", f"analysis failed: {exc}", cause=exc) from exc
        stage_times["analysis"] = time.monotonic() - stage_start
        notify("analysis", 0.98, metrics_summary(metrics))

        artifacts: dict[str, str] = {}
        scratch = getattr(em_result, "scratch_dir", None)
        if scratch is not None:
            artifacts["em_scratch"] = str(scratch)

        result = RunResult(
            scenario=scenario,
            em_result=em_result,
            metrics=metrics,
            artifacts=artifacts,
            log=log,
            stage_times_s=stage_times,
            wall_time_s=time.monotonic() - started,
        )
        notify("done", 1.0, f"Completed in {result.wall_time_s:.2f} s")
        return result

    # -- stages ----------------------------------------------------------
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
        if not scenario.regions:
            raise PipelineError("regions", "scenario contains no regions")
        regions = [
            self._region_from_dict(board, stackup, raw, index)
            for index, raw in enumerate(scenario.regions)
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
            for source_port in sources:
                for probe_port in probes:
                    value = _coupling_or_none(em_result, probe_port, source_port)
                    if value is not None:
                        ratios[f"{probe_port.number}<-{source_port.number}"] = value
            metrics["coupling_ratios"] = ratios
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
    "STAGES",
    "Orchestrator",
    "PipelineError",
    "ProgressCallback",
    "RunResult",
]
