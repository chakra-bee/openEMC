"""openEMS FDTD runner using a subprocess + self-contained generated script.

The project virtualenv intentionally does **not** contain ``openEMS`` or
``CSXCAD``.  Those live in the openEMS Python venv
(``<openems_dir>/venv/bin/python``).  This runner therefore:

1. builds a serialisable :class:`~openemc.em.csx.CsxSpec` and a
   :class:`~openemc.em.mesh.MeshPlan` in the project interpreter,
2. embeds them as JSON in a small, **self-contained** Python script,
3. executes that script with the openEMS interpreter in a scratch directory,
4. loads the port arrays back into an :class:`~openemc.em.results.EmResult`.

The generated script uses the openEMS Python bindings directly (rather than the
``openEMS`` CLI): it builds the CSX structure, runs the FDTD engine, calls
``CalcPort`` for every port and writes ``em_result.npz`` + ``result.json``.
A ``model.xml`` (via ``FDTD.Write2XML``) is kept for inspection/AppCSXCAD.

All user-facing lengths are millimetres and frequencies hertz; the generated
script converts to metres at the boundary.
"""

from __future__ import annotations

import codecs
import json
import math
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, TextIO
from uuid import uuid4

from openemc.board.stackup import Stackup
from openemc.config import OpenEMCConfig
from openemc.odb.model import Board

from .csx import (
    DEFAULT_CELL_SIZE_MM,
    DEFAULT_MIN_FEATURE_MM,
    DEFAULT_PADDING_MM,
    CsxSpec,
    csx_spec,
)
from .mesh import MeshOptions, MeshPlan, MeshStats, mesh_for
from .ports import Port
from .results import EmResult

#: FDTD boundaries supported by the runner (absorbing on all six sides).
BOUNDARIES = ("MUR", "PML_8")

#: Default maximum simulation frequency, in Hz.
DEFAULT_FMAX_HZ = 5.0e9

#: Default end-criterion level (openEMS -40 dB energy decay).
DEFAULT_END_CRITERIA = 1e-4

#: Multiples of the Gaussian pulse length simulated when no end time is given.
DEFAULT_END_TIME_FACTOR = 3.0

#: Default subprocess timeout in seconds.
DEFAULT_TIMEOUT_S = 3600.0

#: Per-run progress callback: ``callback(fraction, message)``.
#:
#: *fraction* is in ``[0, 1]`` and covers this single FDTD run only; *message*
#: is a short human-readable line.  The callback is invoked from the background
#: reader thread that drains the openEMS pipe (never from the GUI thread), so
#: implementations must be thread-safe and cheap -- typically they should only
#: emit a queued Qt signal or append to a lock-protected list.
ProgressCallback = Callable[[float, str], None]

#: One openEMS stdout progress line, e.g.
#: ``[@   41s] Timestep:   15982 || Speed: 85.5 MC/s (365 TS/s) || Energy: ~1.9e-13 (-12.02dB)``.
_TIMESTEP_RE = re.compile(r"\[@[^\]]*\]\s*Timestep:\s*(\d+)")
#: Throughput in the ``(... TS/s)`` field of a progress line.
_SPEED_TS_RE = re.compile(r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*TS/s\s*\)")
#: Energy in dB from the ``Energy: ~1e-13 (-12.02dB)`` field.
_ENERGY_DB_RE = re.compile(r"Energy:.*?\(\s*([-+]?\s*[0-9.]+)\s*dB\s*\)")
#: Actual engine timestep header: ``Timestep (s)\t\t: 8.16499e-14``.
_DT_HEADER_RE = re.compile(r"\bTimestep \(s\)\s*:\s*([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)")
#: Alternative actual-timestep line: ``FDTD timestep is: 8.16499e-14 s; ...``.
_DT_ALT_RE = re.compile(r"\bFDTD timestep is:\s*([-+]?[0-9.]+(?:[eE][-+]?[0-9]+)?)")
#: Engine-reported step total: ``Max. number of timesteps: 29393 ( --> ...)``.
_MAX_STEPS_RE = re.compile(r"Max\. number of timesteps:\s*(\d+)")

#: Line terminators used by the engine: plain ``\n`` or in-place ``\r`` updates.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


class EmRunnerError(RuntimeError):
    """Raised when the FDTD subprocess cannot be started or fails."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        log_path: Path | None = None,
        log_tail: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.log_path = log_path
        self.log_tail = log_tail


@dataclass(frozen=True)
class RunOptions:
    """Knobs for one openEMS FDTD run.

    Attributes
    ----------
    cell_size_mm:
        Base FDTD cell size in millimetres (before *accuracy*).
    padding_mm:
        Free-space padding around the simulated board/coupling region, mm.
    fmax_hz:
        Highest simulated frequency in Hz.  The Gaussian excitation uses
        ``f0=fmax/2`` and ``fc=fmax/2`` by default.
    f0_hz, fc_hz:
        Explicit Gaussian centre/-20 dB bandwidth in Hz; default to
        ``fmax/2`` each.
    end_time_s:
        Physical simulation time in seconds.  ``None`` derives it from
        :attr:`end_time_factor` and the pulse length.
    end_time_factor:
        Simulated time as a multiple of the Gaussian pulse length
        (``2/fc``) when :attr:`end_time_s` is ``None``.
    nr_ts:
        Hard cap on timesteps.  ``None`` computes it from the end time and the
        CFL timestep.
    num_threads:
        openEMS threads; ``0`` lets the engine choose.
    end_criteria:
        openEMS energy end criterion (e.g. ``1e-4`` is -40 dB).
    over_sampling:
        Time-domain probe oversampling factor.
    accuracy:
        Mesh-density multiplier; effective base cell is
        ``cell_size_mm / accuracy``.
    region_mm:
        Optional coupling region ``(xmin, ymin, xmax, ymax)`` in board
        millimetres.  This is the M1 "restrict the full-wave region"
        mechanism: the simulation box is this region plus :attr:`padding_mm`.
        ``None`` uses the full board profile.  The region is automatically
        expanded to include every port footprint.
    boundary:
        ``"MUR"`` (default, robust with ~5 mm padding) or ``"PML_8"`` (needs
        at least eight cells of padding on every side).
    timeout_s:
        Wall-clock subprocess timeout in seconds.
    verbose:
        openEMS verbosity (0..3).
    min_feature_mm:
        Minimum copper feature width used for zero-width traces, mm.
    min_cell_mm:
        Minimum base-grid cell produced by the mesh builder; ``None`` uses
        ``cell_size_mm/20``.
    metal_model:
        ``"pec"`` (default) or ``"copper"`` (reserved; currently PEC).
    refine_thin_features:
        Refine the mesh at both edges of copper features thinner than a base
        cell.  Disable on dense real boards, where thousands of sub-cell
        pads/traces otherwise create a sub-micron timestep.  Port footprints
        are always exact.
    refine_vias:
        Add mandatory mesh lines at via cylinder edges.
    """

    cell_size_mm: float = DEFAULT_CELL_SIZE_MM
    padding_mm: float = DEFAULT_PADDING_MM
    fmax_hz: float = DEFAULT_FMAX_HZ
    f0_hz: float | None = None
    fc_hz: float | None = None
    end_time_s: float | None = None
    end_time_factor: float = DEFAULT_END_TIME_FACTOR
    nr_ts: int | None = None
    num_threads: int = 0
    end_criteria: float = DEFAULT_END_CRITERIA
    over_sampling: int = 10
    accuracy: float = 1.0
    region_mm: tuple[float, float, float, float] | None = None
    boundary: str = "MUR"
    timeout_s: float = DEFAULT_TIMEOUT_S
    verbose: int = 2
    min_feature_mm: float = DEFAULT_MIN_FEATURE_MM
    min_cell_mm: float | None = None
    metal_model: str = "pec"
    refine_thin_features: bool = True
    refine_vias: bool = True

    def __post_init__(self) -> None:
        if self.cell_size_mm <= 0.0:
            raise ValueError("cell_size_mm must be positive")
        if self.padding_mm <= 0.0:
            raise ValueError("padding_mm must be positive")
        if self.fmax_hz <= 0.0:
            raise ValueError("fmax_hz must be positive")
        if self.accuracy <= 0.0:
            raise ValueError("accuracy must be positive")
        if self.end_time_factor <= 0.0:
            raise ValueError("end_time_factor must be positive")
        if self.num_threads < 0:
            raise ValueError("num_threads must be non-negative")
        if self.nr_ts is not None and self.nr_ts <= 0:
            raise ValueError("nr_ts must be positive when given")
        if self.end_criteria < 0.0:
            raise ValueError("end_criteria must be non-negative")
        if self.over_sampling <= 0:
            raise ValueError("over_sampling must be positive")
        if self.boundary not in BOUNDARIES:
            raise ValueError(f"boundary must be one of {BOUNDARIES}, got {self.boundary!r}")
        if self.metal_model not in ("pec", "copper"):
            raise ValueError("metal_model must be 'pec' or 'copper'")
        if self.region_mm is not None:
            xmin, ymin, xmax, ymax = self.region_mm
            if not (xmin < xmax and ymin < ymax):
                raise ValueError("region_mm must be (xmin, ymin, xmax, ymax) with xmin<xmax")
        if self.boundary == "PML_8":
            required = 8.0 * self.effective_cell_mm
            if self.padding_mm < required:
                raise ValueError(
                    f"PML_8 needs padding_mm >= {required:.3f} mm "
                    f"(8 cells at cell_size {self.effective_cell_mm:.3f} mm); "
                    "use boundary='MUR' or increase padding"
                )

    @property
    def effective_cell_mm(self) -> float:
        """Base cell size after applying :attr:`accuracy`, in millimetres."""

        return self.cell_size_mm / self.accuracy

    @property
    def resolved_min_cell_mm(self) -> float:
        """Smallest base-grid cell the mesh builder may create, in millimetres."""

        if self.min_cell_mm is not None:
            return self.min_cell_mm
        return max(0.01, self.effective_cell_mm / 20.0)

    @property
    def resolved_f0_hz(self) -> float:
        """Gaussian centre frequency in Hz."""

        return self.f0_hz if self.f0_hz is not None else self.fmax_hz / 2.0

    @property
    def resolved_fc_hz(self) -> float:
        """Gaussian -20 dB bandwidth in Hz."""

        return self.fc_hz if self.fc_hz is not None else self.fmax_hz / 2.0

    @property
    def pulse_length_s(self) -> float:
        """Approximate openEMS Gaussian pulse length in seconds."""

        return 2.0 / self.resolved_fc_hz

    @property
    def resolved_end_time_s(self) -> float:
        """Simulation time in seconds (explicit or derived from the pulse)."""

        if self.end_time_s is not None:
            return self.end_time_s
        return self.end_time_factor * self.pulse_length_s

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly mapping (mm/Hz/s)."""

        document = asdict(self)
        document["region_mm"] = list(self.region_mm) if self.region_mm is not None else None
        return document


@dataclass(frozen=True)
class GeneratedRun:
    """Information about the generated simulation directory."""

    run_dir: Path
    sim_dir: Path
    script_path: Path
    log_path: Path
    script_source: str = field(repr=False, default="")


def _resolve_region(
    board: Board,
    ports: Iterable[Port],
    options: RunOptions,
) -> tuple[float, float, float, float]:
    """Return the simulated x/y region expanded to contain every port."""

    if options.region_mm is not None:
        xmin, ymin, xmax, ymax = options.region_mm
    else:
        bounds = board.bounds
        if bounds.is_empty():
            raise ValueError("board has no geometry; cannot derive a simulation region")
        xmin, ymin, xmax, ymax = bounds.xmin, bounds.ymin, bounds.xmax, bounds.ymax

    margin = options.effective_cell_mm
    for port in ports:
        (x0, y0, _z0), (x1, y1, _z1) = port.start_mm, port.stop_mm
        xmin = min(xmin, x0 - margin)
        ymin = min(ymin, y0 - margin)
        xmax = max(xmax, x1 + margin)
        ymax = max(ymax, y1 + margin)
    return (xmin, ymin, xmax, ymax)


def _tail(path: Path, *, lines: int = 40) -> str:
    """Return the last *lines* lines of a text file, or an empty string."""

    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


def estimate_total_steps(
    nr_ts: int,
    timestep_s: float,
    max_time_s: float | None,
) -> int:
    """Estimate the number of FDTD timesteps a run will execute.

    The generated script passes ``NrTS`` as a safety cap **and** calls
    ``SetMaxTime``; openEMS therefore stops at whichever comes first.  The cap
    is deliberately generous (three simulated pulse lengths), so the effective
    total is normally ``ceil(max_time_s / dt)``.  When the engine prints its own
    ``Max. number of timesteps`` line that value wins instead (see
    :class:`FdtdProgressParser`).

    Parameters
    ----------
    nr_ts:
        ``NrTS`` cap embedded in the generated script.
    timestep_s:
        CFL timestep estimate (or the actual engine timestep once parsed).
    max_time_s:
        ``SetMaxTime`` duration in seconds, or ``None``/``0`` when unset.
    """

    if max_time_s is not None and max_time_s > 0.0 and timestep_s > 0.0:
        by_time = math.ceil(max_time_s / timestep_s)
        return max(1, min(int(nr_ts), by_time))
    return max(1, int(nr_ts))


def _format_eta(seconds: float) -> str:
    """Format an ETA in seconds as ``25s``, ``1m05s`` or ``1h02m``."""

    total = max(0, round(seconds))
    if total < 60:
        return f"{total}s"
    minutes, total = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m{total:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


class FdtdProgressParser:
    """Incrementally turn openEMS console lines into progress updates.

    Feed complete lines (the reader thread splits them on ``\\r``, ``\\n`` or
    ``\\r\\n``) via :meth:`feed`.  The parser learns the real timestep from the
    ``Timestep (s)`` header and the engine's exact step count from
    ``Max. number of timesteps``; until then it uses the caller's CFL estimate.

    Parameters
    ----------
    nr_ts:
        Step cap embedded in the generated script (fallback total).
    timestep_s:
        CFL timestep estimate in seconds (fallback total).
    max_time_s:
        ``SetMaxTime`` duration in seconds, if any.
    callback:
        Optional ``callback(fraction, message)``; called from
        :meth:`feed` (normally the pipe-reader thread).

    Attributes
    ----------
    total_steps:
        Current best total-step estimate.
    timestep_s:
        Current best timestep (estimate first, engine value after the header).
    started:
        ``True`` once a live ``Timestep:`` line was seen.
    """

    def __init__(
        self,
        *,
        nr_ts: int,
        timestep_s: float,
        max_time_s: float | None,
        callback: ProgressCallback | None = None,
    ) -> None:
        self._nr_ts = max(1, int(nr_ts))
        self._max_time_s = max_time_s if max_time_s is not None else 0.0
        self.timestep_s = timestep_s
        self.total_steps = estimate_total_steps(
            self._nr_ts, self.timestep_s, self._max_time_s
        )
        self._total_is_estimate = True
        self.started = False
        self._callback = callback

    @property
    def total_is_estimate(self) -> bool:
        """``True`` while :attr:`total_steps` is a derived estimate."""

        return self._total_is_estimate

    def _update_total(self) -> None:
        if self._total_is_estimate:
            self.total_steps = estimate_total_steps(
                self._nr_ts, self.timestep_s, self._max_time_s
            )

    def feed(self, line: str) -> tuple[float, str] | None:
        """Consume one line; return and report ``(fraction, message)`` if live.

        Lines without a ``Timestep:`` field update the timestep/total estimate
        and return ``None``.  The fraction is clamped to ``[0, 1]``.
        """

        if not line:
            return None

        match = _DT_HEADER_RE.search(line) or _DT_ALT_RE.search(line)
        if match:
            try:
                value = float(match.group(1))
            except ValueError:
                value = 0.0
            if value > 0.0:
                self.timestep_s = value
                self._update_total()
            return None

        match = _MAX_STEPS_RE.search(line)
        if match:
            total = int(match.group(1))
            if total > 0:
                self.total_steps = total
                self._total_is_estimate = False
            return None

        match = _TIMESTEP_RE.search(line)
        if not match:
            return None
        timestep = int(match.group(1))
        self.started = True

        fraction = timestep / self.total_steps if self.total_steps > 0 else 0.0
        fraction = min(max(fraction, 0.0), 1.0)

        speed_match = _SPEED_TS_RE.search(line)
        speed = float(speed_match.group(1)) if speed_match else None
        energy_match = _ENERGY_DB_RE.search(line)
        energy_db = (
            float(energy_match.group(1).replace(" ", "")) if energy_match else None
        )
        if energy_db == 0.0:
            energy_db = 0.0  # normalise signed zero from "(- 0.00dB)"

        message = self._message(timestep, fraction, speed, energy_db)
        if self._callback is not None:
            self._callback(fraction, message)
        return fraction, message

    def _message(
        self,
        timestep: int,
        fraction: float,
        speed_ts: float | None,
        energy_db: float | None,
    ) -> str:
        total = f"~{self.total_steps}" if self._total_is_estimate else str(self.total_steps)
        details = [f"timestep {timestep}/{total}"]
        if speed_ts is not None:
            details.append(f"{speed_ts:.0f} TS/s")
        if energy_db is not None:
            details.append(f"energy {energy_db:.1f}dB")
        if speed_ts is not None and speed_ts > 0.0:
            remaining = max(self.total_steps - timestep, 0)
            details.append(f"ETA ~{_format_eta(remaining / speed_ts)}")
        return f"FDTD: {round(fraction * 100):.0f}% ({', '.join(details)})"


def _split_stream_lines(text: str) -> tuple[list[str], str]:
    """Split *text* on ``\\r``/``\\n``, returning ``(complete_lines, remainder)``."""

    parts = _LINE_BREAK_RE.split(text)
    return parts[:-1], parts[-1]


def _drain_stream(
    stream: BinaryIO,
    log_handle: TextIO,
    parser: FdtdProgressParser | None = None,
) -> None:
    """Copy *stream* to *log_handle* and feed complete lines to *parser*.

    Runs in a dedicated reader thread.  Handles openEMS' in-place ``\\r``
    progress updates as well as plain newline-terminated lines and keeps the
    ``runner.log`` tee byte-for-byte equivalent to the historical
    ``subprocess.run(stdout=log)`` behaviour.
    """

    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    pending = ""
    while True:
        chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
        if not chunk:
            break
        text = decoder.decode(chunk)
        log_handle.write(text)
        log_handle.flush()
        pending += text
        lines, pending = _split_stream_lines(pending)
        if parser is not None:
            for line in lines:
                parser.feed(line)
        # Guard against a pathological stream without any line break.
        if len(pending) > 64_000:
            pending = pending[-64_000:]
    tail = decoder.decode(b"", final=True)
    if tail:
        log_handle.write(tail)
        log_handle.flush()
        pending += tail
    if parser is not None and pending:
        parser.feed(pending)


def _build_spec(
    board: Board,
    stackup: Stackup,
    ports: Iterable[Port],
    *,
    region: tuple[float, float, float, float],
    options: RunOptions,
) -> CsxSpec:
    return csx_spec(
        board,
        stackup,
        ports=ports,
        region_mm=region,
        padding_mm=options.padding_mm,
        min_feature_mm=options.min_feature_mm,
        loss_frequency_hz=options.resolved_f0_hz,
        metal_model=options.metal_model,
    )


def _build_mesh(
    spec: CsxSpec,
    ports: Iterable[Port],
    options: RunOptions,
) -> MeshPlan:
    mesh_options = MeshOptions(
        cell_size_mm=options.effective_cell_mm,
        min_cell_mm=options.resolved_min_cell_mm,
        refine_vias=options.refine_vias,
        refine_thin_features=options.refine_thin_features,
    )
    return mesh_for(
        spec,
        ports,
        options=mesh_options,
        end_time_s=options.resolved_end_time_s,
    )


def _build_config(
    board: Board,
    spec: CsxSpec,
    plan: MeshPlan,
    ports: Iterable[Port],
    *,
    region: tuple[float, float, float, float],
    options: RunOptions,
) -> dict[str, Any]:
    """Assemble the JSON payload embedded in the generated script."""

    port_list = list(ports)
    timestep = plan.stats.timestep_s
    end_time = options.resolved_end_time_s
    # NrTS is a safety cap; SetMaxTime in the generated script guarantees the
    # requested physical duration even if openEMS chooses a smaller timestep
    # than our CFL estimate.
    nr_ts = (
        options.nr_ts
        if options.nr_ts is not None
        else max(1, math.ceil(3.0 * end_time / timestep))
    )
    freq_points = 401
    meta = {
        "board": board.name,
        "source": board.source,
        "region_mm": list(region),
        "options": options.to_dict(),
        "spec": spec.summary(),
        "spec_warnings": list(spec.warnings),
        "mesh": plan.stats.as_dict(),
    }
    return {
        "geometry": spec.as_dict(),
        "mesh": plan.lines_m,
        "ports": [port.as_dict() for port in port_list],
        "fdtd": {
            "nr_ts": int(nr_ts),
            "max_time_s": float(end_time),
            "end_criteria": float(options.end_criteria),
            "over_sampling": int(options.over_sampling),
            "f0_hz": float(options.resolved_f0_hz),
            "fc_hz": float(options.resolved_fc_hz),
            "boundary": [options.boundary] * 6,
            "num_threads": int(options.num_threads),
            "verbose": int(options.verbose),
            "freq_start_hz": max(1.0, float(options.fmax_hz) / 200.0),
            "freq_stop_hz": float(options.fmax_hz),
            "freq_points": freq_points,
        },
        "meta": meta,
    }


_SCRIPT_TEMPLATE = '''#!/usr/bin/env python
"""Self-contained openEMS FDTD script generated by openemc.em.runner.

Do not edit: it is regenerated for every run.  It imports only openEMS,
CSXCAD and numpy from the openEMS virtualenv.
"""
import json
import os
import sys
import time

import numpy as np
from CSXCAD import ContinuousStructure
from openEMS import openEMS

CFG = json.loads(__CFG_JSON__)
MM = 1e-3


def _box(prop, start_mm, stop_mm, priority):
    prop.AddBox([value * MM for value in start_mm],
                [value * MM for value in stop_mm],
                priority=int(priority))


def _polygon(prop, points_mm, z_mm, priority):
    xs = [point[0] * MM for point in points_mm]
    ys = [point[1] * MM for point in points_mm]
    prop.AddPolygon([xs, ys], norm_dir=2, elevation=z_mm * MM,
                    priority=int(priority))


def _cylinder(prop, primitive, priority):
    prop.AddCylinder(
        [primitive["x_mm"] * MM, primitive["y_mm"] * MM, primitive["zmin_mm"] * MM],
        [primitive["x_mm"] * MM, primitive["y_mm"] * MM, primitive["zmax_mm"] * MM],
        radius=primitive["radius_mm"] * MM,
        priority=int(priority),
    )


def main():
    sim_path = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(__file__))
    os.makedirs(sim_path, exist_ok=True)
    with open(os.path.join(sim_path, "sim_config.json"), "w") as handle:
        json.dump(CFG, handle, indent=2)

    fdtd_cfg = CFG["fdtd"]
    geometry = CFG["geometry"]

    FDTD = openEMS(
        NrTS=int(fdtd_cfg["nr_ts"]),
        EndCriteria=float(fdtd_cfg["end_criteria"]),
        OverSampling=int(fdtd_cfg["over_sampling"]),
    )
    if float(fdtd_cfg.get("max_time_s", 0.0)) > 0.0:
        FDTD.SetMaxTime(float(fdtd_cfg["max_time_s"]))
    FDTD.SetGaussExcite(float(fdtd_cfg["f0_hz"]), float(fdtd_cfg["fc_hz"]))
    FDTD.SetBoundaryCond(list(fdtd_cfg["boundary"]))

    CSX = ContinuousStructure()
    FDTD.SetCSX(CSX)

    for block in geometry["dielectrics"]:
        material = CSX.AddMaterial(
            block["name"],
            epsilon=float(block["epsilon_r"]),
            kappa=float(block["kappa_s_per_m"]),
        )
        _box(material, block["start_mm"], block["stop_mm"], block["priority"])

    metal_properties = {}

    metal_model = geometry.get("metal_model", "pec")

    def metal(name):
        prop = metal_properties.get(name)
        if prop is None:
            if metal_model == "copper":
                prop = CSX.AddMaterial(name, epsilon=1.0, kappa=5.8e7)
            else:
                prop = CSX.AddMetal(name)
            metal_properties[name] = prop
        return prop

    for box in geometry["metal_boxes"]:
        _box(metal(box["name"]), box["start_mm"], box["stop_mm"], box["priority"])
    for polygon in geometry["metal_polygons"]:
        _polygon(metal(polygon["name"]), polygon["points_mm"], polygon["z_mm"],
                 polygon["priority"])
    for cylinder in geometry["metal_cylinders"]:
        _cylinder(metal(cylinder["name"]), cylinder, cylinder["priority"])

    grid = CSX.GetGrid()
    grid.SetDeltaUnit(1.0)
    for axis in ("x", "y", "z"):
        grid.SetLines(axis, np.asarray(CFG["mesh"][axis], dtype=float))

    ports = []
    for port_cfg in CFG["ports"]:
        port = FDTD.AddLumpedPort(
            int(port_cfg["number"]),
            float(port_cfg["resistance_ohm"]),
            [value * MM for value in port_cfg["start_mm"]],
            [value * MM for value in port_cfg["stop_mm"]],
            port_cfg["direction"],
            excite=float(port_cfg["excite"]),
            priority=20,
        )
        ports.append(port)

    FDTD.Write2XML(os.path.join(sim_path, "model.xml"))

    run_kwargs = {"cleanup": True, "verbose": int(fdtd_cfg["verbose"])}
    if int(fdtd_cfg["num_threads"]) > 0:
        run_kwargs["numThreads"] = int(fdtd_cfg["num_threads"])
    started = time.time()
    FDTD.Run(sim_path, **run_kwargs)
    wall_time = time.time() - started

    freq = np.linspace(
        float(fdtd_cfg["freq_start_hz"]),
        float(fdtd_cfg["freq_stop_hz"]),
        int(fdtd_cfg["freq_points"]),
    )
    arrays = {}
    port_meta = []
    for port_cfg, port in zip(CFG["ports"], ports):
        number = int(port_cfg["number"])
        prefix = "port%d" % number
        port.CalcPort(sim_path, freq, ref_impedance=float(port_cfg["resistance_ohm"]))
        arrays[prefix + "_t"] = np.asarray(port.u_time)
        arrays[prefix + "_u"] = np.asarray(port.ut_tot)
        arrays[prefix + "_i"] = np.asarray(port.it_tot)
        arrays[prefix + "_f"] = freq
        arrays[prefix + "_uf"] = np.asarray(port.uf_tot)
        arrays[prefix + "_if"] = np.asarray(port.if_tot)
        if hasattr(port, "uf_inc"):
            arrays[prefix + "_uf_inc"] = np.asarray(port.uf_inc)
        if hasattr(port, "uf_ref"):
            arrays[prefix + "_uf_ref"] = np.asarray(port.uf_ref)
        port_meta.append({
            "number": number,
            "name": port_cfg["name"],
            "kind": port_cfg["kind"],
            "net": port_cfg.get("net"),
            "layer": port_cfg.get("layer"),
            "reference_ohm": float(port_cfg["resistance_ohm"]),
            "peak_voltage_v": float(np.max(np.abs(np.asarray(port.ut_tot)))),
            "peak_current_a": float(np.max(np.abs(np.asarray(port.it_tot)))),
            "duration_s": float(arrays[prefix + "_t"][-1] - arrays[prefix + "_t"][0]),
            "samples": int(len(arrays[prefix + "_t"])),
            "freq_points": int(len(freq)),
        })

    np.savez_compressed(os.path.join(sim_path, "em_result.npz"), **arrays)
    document = {
        "wall_time_s": wall_time,
        "ports": port_meta,
        "metadata": CFG["meta"],
        "options": CFG["meta"]["options"],
        "spec": CFG["meta"]["spec"],
        "mesh": CFG["meta"]["mesh"],
    }
    with open(os.path.join(sim_path, "result.json"), "w") as handle:
        json.dump(document, handle, indent=2)
    print(json.dumps({
        "wall_time_s": wall_time,
        "ports": [{"number": item["number"], "peak_voltage_v": item["peak_voltage_v"],
                   "peak_current_a": item["peak_current_a"]} for item in port_meta],
    }, indent=2))


if __name__ == "__main__":
    main()
'''


def render_runner_script(config: Mapping[str, Any]) -> str:
    """Render the self-contained openEMS script for a JSON-friendly config."""

    payload = json.dumps(config, sort_keys=True)
    return _SCRIPT_TEMPLATE.replace("__CFG_JSON__", repr(payload))


class Runner:
    """Run openEMS through its Python bindings in a dedicated interpreter."""

    def __init__(
        self,
        config: OpenEMCConfig | None = None,
        *,
        python: str | Path | None = None,
        scratch_root: str | Path | None = None,
    ) -> None:
        self.config = config or OpenEMCConfig()
        self.python = (
            Path(python).expanduser() if python is not None else self.config.resolved_openems_python
        )
        self.scratch_root = (
            Path(scratch_root).expanduser()
            if scratch_root is not None
            else Path(self.config.scratch_dir).expanduser()
        )

    @property
    def available(self) -> bool:
        """True when the configured openEMS interpreter exists and is executable."""

        return self.python.is_file() and self.python.stat().st_mode & 0o111 != 0

    def generate(
        self,
        board: Board,
        stackup: Stackup,
        ports: Iterable[Port],
        options: RunOptions | None = None,
        *,
        run_dir: str | Path | None = None,
    ) -> tuple[GeneratedRun, dict[str, Any], CsxSpec, MeshPlan]:
        """Build the spec/mesh/script without executing openEMS.

        Returns ``(generated, config, spec, mesh_plan)``.  Useful for tests,
        logging and for inspecting a run before launching it.
        """

        options = options or RunOptions()
        port_list = list(ports)
        if not port_list:
            raise ValueError("at least one port is required")
        if not any(port.kind == "excite" for port in port_list):
            raise ValueError("at least one port must be an excited (source) port")

        region = _resolve_region(board, port_list, options)
        spec = _build_spec(board, stackup, port_list, region=region, options=options)
        plan = _build_mesh(spec, port_list, options)
        config = _build_config(board, spec, plan, port_list, region=region, options=options)

        if run_dir is not None:
            target = Path(run_dir).expanduser()
        else:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
            target = self.scratch_root / f"openemc_run_{stamp}_{uuid4().hex[:8]}"
        target.mkdir(parents=True, exist_ok=True)
        script_path = target / "run_openems.py"
        script_source = render_runner_script(config)
        script_path.write_text(script_source, encoding="utf-8")
        generated = GeneratedRun(
            run_dir=target,
            sim_dir=target / "sim",
            script_path=script_path,
            log_path=target / "runner.log",
            script_source=script_source,
        )
        return generated, config, spec, plan

    def run(
        self,
        board: Board,
        stackup: Stackup,
        ports: Iterable[Port],
        options: RunOptions | None = None,
        *,
        run_dir: str | Path | None = None,
        progress: ProgressCallback | None = None,
    ) -> EmResult:
        """Run one FDTD simulation and return the loaded :class:`EmResult`.

        Parameters
        ----------
        progress:
            Optional ``callback(fraction, message)`` reporting live progress
            **within this run** (``0..1``).  A ``0.0`` "operator build…" update
            is sent immediately; live ``Timestep:`` lines then yield updates
            such as ``"FDTD: 63% (timestep 15982/~24000, 365 TS/s, energy
            -12.0dB, ETA ~25s)"``.  The callback fires from the pipe-reader
            thread, not the caller's thread, so it must be thread-safe and
            cheap (the viewer uses queued Qt signals).

        Raises
        ------
        EmRunnerError
            When the interpreter is missing, the subprocess fails or times out,
            or the result files are absent.
        """

        options = options or RunOptions()
        if not self.available:
            raise EmRunnerError(
                f"openEMS Python interpreter not found or not executable: {self.python}. "
                "Set OPENEMS_PYTHON or OPENEMS_DIR, or pass python=<path> to Runner()."
            )

        generated, config, _spec, plan = self.generate(
            board, stackup, ports, options, run_dir=run_dir
        )
        generated.sim_dir.mkdir(parents=True, exist_ok=True)

        command = [str(self.python), str(generated.script_path), str(generated.sim_dir)]
        parser: FdtdProgressParser | None = None
        if progress is not None:
            fdtd = config["fdtd"]
            parser = FdtdProgressParser(
                nr_ts=int(fdtd["nr_ts"]),
                timestep_s=float(plan.stats.timestep_s),
                max_time_s=float(fdtd.get("max_time_s") or 0.0),
                callback=progress,
            )
            progress(0.0, "FDTD: operator build...")

        started = time.monotonic()
        try:
            with generated.log_path.open("w", encoding="utf-8") as log_handle:
                process = subprocess.Popen(
                    command,
                    cwd=generated.run_dir,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                assert process.stdout is not None  # PIPE guarantees a stream
                reader = threading.Thread(
                    target=_drain_stream,
                    args=(process.stdout, log_handle, parser),
                    name="openemc-openems-reader",
                    daemon=True,
                )
                reader.start()
                try:
                    returncode = process.wait(timeout=options.timeout_s)
                except subprocess.TimeoutExpired as exc:
                    process.kill()
                    process.wait()
                    reader.join(timeout=10.0)
                    tail = _tail(generated.log_path)
                    raise EmRunnerError(
                        f"openEMS run exceeded the {options.timeout_s:.0f} s timeout; "
                        f"see {generated.log_path}",
                        log_path=generated.log_path,
                        log_tail=tail,
                    ) from exc
                finally:
                    reader.join(timeout=10.0)
                    process.stdout.close()
        except OSError as exc:
            raise EmRunnerError(
                f"could not start openEMS: {exc}; see {generated.log_path}",
                log_path=generated.log_path,
            ) from exc
        wall_time = time.monotonic() - started

        if returncode != 0:
            tail = _tail(generated.log_path)
            raise EmRunnerError(
                f"openEMS exited with code {returncode}; see {generated.log_path}",
                returncode=returncode,
                log_path=generated.log_path,
                log_tail=tail,
            )

        try:
            result = EmResult.load(generated.sim_dir)
        except (FileNotFoundError, KeyError, ValueError) as exc:
            tail = _tail(generated.log_path)
            raise EmRunnerError(
                f"openEMS finished but results could not be loaded: {exc}; "
                f"see {generated.log_path}",
                returncode=returncode,
                log_path=generated.log_path,
                log_tail=tail,
            ) from exc

        metadata = dict(result.metadata)
        metadata.update(
            {
                "runner": "openemc.em.runner",
                "command": command,
                "log_path": str(generated.log_path),
                "model_xml": str(generated.sim_dir / "model.xml"),
            }
        )
        return replace(
            result,
            metadata=metadata,
            options=config["meta"]["options"],
            spec_summary=config["meta"]["spec"],
            mesh=plan.stats.as_dict(),
            scratch_dir=generated.run_dir,
            wall_time_s=wall_time,
        )

    def estimate(
        self,
        board: Board,
        stackup: Stackup,
        ports: Iterable[Port],
        options: RunOptions | None = None,
    ) -> MeshStats:
        """Return the mesh/stability estimate without writing or running anything."""

        options = options or RunOptions()
        port_list = list(ports)
        region = _resolve_region(board, port_list, options)
        spec = _build_spec(board, stackup, port_list, region=region, options=options)
        return _build_mesh(spec, port_list, options).stats


__all__ = [
    "BOUNDARIES",
    "DEFAULT_END_CRITERIA",
    "DEFAULT_END_TIME_FACTOR",
    "DEFAULT_FMAX_HZ",
    "DEFAULT_TIMEOUT_S",
    "EmRunnerError",
    "FdtdProgressParser",
    "GeneratedRun",
    "ProgressCallback",
    "RunOptions",
    "Runner",
    "estimate_total_steps",
    "render_runner_script",
]
