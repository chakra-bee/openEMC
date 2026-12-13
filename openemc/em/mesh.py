"""FDTD mesh strategy for the openEMC/openEMS stage.

The mesh is a rectilinear grid built from

* a uniform base grid at :attr:`MeshOptions.cell_size_mm`,
* mandatory lines at every dielectric/copper sheet (z), at copper feature
  edges (traces, pads, planes, vias) and at port footprints (x/y/z).

Near-thin features win over the base grid: a base-grid line that falls inside
a thin trace ribbon or a port footprint is removed, so a 0.2 mm trace is one
0.2 mm cell instead of being discarded or split into a pathological sliver.
The resulting spacings are checked for the FDTD CFL limit and a runtime
estimate is returned for logging.

All lengths in this module are millimetres.  Time is seconds.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .csx import DEFAULT_CELL_SIZE_MM, CsxSpec, MetalPolygon, SimBounds
from .ports import Port

#: Speed of light in vacuum, m/s.
C0_M_S = 299_792_458.0

#: Base-grid throughput used for the runtime estimate, MCells/s.
DEFAULT_THROUGHPUT_MCELLS_S = 120.0

#: Default smallest allowed cell, in millimetres.
DEFAULT_MIN_CELL_MM = 0.05

#: Tolerance used when merging coincident mesh lines, in millimetres.
LINE_TOLERANCE_MM = 1e-7


@dataclass(frozen=True)
class MeshOptions:
    """Knobs for :func:`mesh_for`.

    Attributes
    ----------
    cell_size_mm:
        Maximum base cell size in millimetres.
    min_cell_mm:
        Smallest cell the builder should create; base lines closer than this
        to a mandatory line are dropped.  Mandatory lines themselves may be
        closer (e.g. a very thin layer) and are reported by the stability
        estimate.
    refine_traces, refine_vias, refine_pads, refine_surfaces:
        Add mandatory lines at the corresponding copper features.
    refine_thin_features:
        Add mandatory x/y lines at both edges of features thinner than a base
        cell.  On a dense real board this turns thousands of pads/traces into
        thousands of near-coincident grid lines (and a sub-micron timestep);
        coarse board-level runs disable it and let openEMS rasterise the
        sub-cell copper onto the base grid.  Port footprints are always
        resolved exactly.
    """

    cell_size_mm: float = DEFAULT_CELL_SIZE_MM
    min_cell_mm: float = DEFAULT_MIN_CELL_MM
    refine_traces: bool = True
    refine_vias: bool = True
    refine_pads: bool = False
    refine_surfaces: bool = False
    refine_thin_features: bool = True

    def __post_init__(self) -> None:
        if self.cell_size_mm <= 0.0:
            raise ValueError("cell_size_mm must be positive")
        if self.min_cell_mm <= 0.0:
            raise ValueError("min_cell_mm must be positive")
        if self.min_cell_mm > self.cell_size_mm:
            raise ValueError("min_cell_mm must not exceed cell_size_mm")


@dataclass(frozen=True)
class MeshStats:
    """Cell counts and stability/runtime estimate for a mesh."""

    nx: int
    ny: int
    nz: int
    n_cells: int
    min_dx_mm: float
    min_dy_mm: float
    min_dz_mm: float
    timestep_s: float
    timesteps: int
    estimated_wall_s: float

    def as_dict(self) -> dict[str, float | int]:
        """Return a JSON-friendly summary."""

        return {
            "nx": self.nx,
            "ny": self.ny,
            "nz": self.nz,
            "n_cells": self.n_cells,
            "min_dx_mm": self.min_dx_mm,
            "min_dy_mm": self.min_dy_mm,
            "min_dz_mm": self.min_dz_mm,
            "timestep_s": self.timestep_s,
            "timesteps": self.timesteps,
            "estimated_wall_s": self.estimated_wall_s,
        }


@dataclass(frozen=True)
class MeshPlan:
    """A rectilinear FDTD mesh in millimetres."""

    x_mm: tuple[float, ...]
    y_mm: tuple[float, ...]
    z_mm: tuple[float, ...]
    stats: MeshStats

    @property
    def lines_m(self) -> dict[str, list[float]]:
        """Return the three line arrays in metres (for the generated script)."""

        return {
            "x": [value * 1e-3 for value in self.x_mm],
            "y": [value * 1e-3 for value in self.y_mm],
            "z": [value * 1e-3 for value in self.z_mm],
        }


def _uniform_lines(low: float, high: float, step: float) -> list[float]:
    """Return a uniform grid from *low* to *high* with spacing <= *step*."""

    if high <= low:
        return [low]
    count = max(1, math.ceil((high - low) / step))
    return [low + (high - low) * index / count for index in range(count + 1)]


def _unique_sorted(values: Iterable[float], *, tolerance: float = LINE_TOLERANCE_MM) -> list[float]:
    result: list[float] = []
    for value in sorted(values):
        if not result or value - result[-1] > tolerance:
            result.append(value)
    return result


def _inside_interval(value: float, interval: tuple[float, float], tol: float) -> bool:
    low, high = interval
    return low + tol < value < high - tol


def _merge_axis(
    base: Iterable[float],
    fixed: Iterable[float],
    forbidden: Iterable[tuple[float, float]],
    *,
    low: float,
    high: float,
    min_cell: float,
) -> list[float]:
    """Merge base and mandatory lines, honouring thin-feature intervals."""

    fixed_values = _unique_sorted(value for value in fixed if low - 1e-9 <= value <= high + 1e-9)
    fixed_values = [min(max(value, low), high) for value in fixed_values]
    fixed_set = _unique_sorted([low, high, *fixed_values])
    intervals = [(item[0], item[1]) for item in forbidden]
    base_values: list[float] = []
    for value in base:
        if value < low - 1e-9 or value > high + 1e-9:
            continue
        if any(_inside_interval(value, interval, LINE_TOLERANCE_MM) for interval in intervals):
            continue
        if any(abs(value - mandatory) <= min_cell for mandatory in fixed_set):
            continue
        base_values.append(value)
    merged = _unique_sorted([*fixed_set, *base_values])
    return merged


def _polygon_fixed_lines(
    primitive: MetalPolygon,
    *,
    cell_size: float,
    options: MeshOptions,
    x_fixed: list[float],
    y_fixed: list[float],
    z_fixed: list[float],
    forbidden: list[tuple[str, tuple[float, float]]],
) -> None:
    """Add refinement lines for one flat copper polygon."""

    xmin, ymin, xmax, ymax = primitive.bbox_mm
    width = xmax - xmin
    height = ymax - ymin
    z_fixed.append(primitive.z_mm)

    thin_x = width < cell_size
    thin_y = height < cell_size
    if thin_x:
        if options.refine_thin_features:
            x_fixed.extend([xmin, xmax])
            forbidden.append(("x", (xmin, xmax)))
    elif options.refine_surfaces:
        x_fixed.extend([xmin, xmax])
    if thin_y:
        if options.refine_thin_features:
            y_fixed.extend([ymin, ymax])
            forbidden.append(("y", (ymin, ymax)))
    elif options.refine_surfaces:
        y_fixed.extend([ymin, ymax])


def mesh_for(
    spec: CsxSpec,
    ports: Iterable[Port] = (),
    *,
    options: MeshOptions | None = None,
    end_time_s: float | None = None,
    throughput_mcells_s: float = DEFAULT_THROUGHPUT_MCELLS_S,
) -> MeshPlan:
    """Build a rectilinear mesh for *spec* and *ports*.

    Parameters
    ----------
    spec:
        Geometry description from :func:`openemc.em.csx.csx_spec`.
    ports:
        Ports whose footprints must be represented exactly.
    options:
        Mesh knobs; defaults to :class:`MeshOptions`.
    end_time_s:
        Physical simulation time used only for the timestep count estimate.
        Pass ``None`` to skip the step estimate.
    throughput_mcells_s:
        Rough solver throughput used for the wall-time estimate.

    Returns
    -------
    MeshPlan
        Line arrays in millimetres and :class:`MeshStats`.
    """

    options = options or MeshOptions()
    bounds: SimBounds = spec.bounds
    cell = options.cell_size_mm

    x_fixed: list[float] = [bounds.xmin, bounds.xmax]
    y_fixed: list[float] = [bounds.ymin, bounds.ymax]
    z_fixed: list[float] = [bounds.zmin, bounds.zmax]
    forbidden: list[tuple[str, tuple[float, float]]] = []

    # Dielectric/copper sheet heights.
    for block in spec.dielectrics:
        z_fixed.extend([block.start_mm[2], block.stop_mm[2]])
        if options.refine_surfaces:
            x_fixed.extend([block.start_mm[0], block.stop_mm[0]])
            y_fixed.extend([block.start_mm[1], block.stop_mm[1]])

    for box in spec.metal_boxes:
        x_fixed.extend([box.start_mm[0], box.stop_mm[0]])
        y_fixed.extend([box.start_mm[1], box.stop_mm[1]])
        z_fixed.extend([box.start_mm[2], box.stop_mm[2]])
        if abs(box.stop_mm[0] - box.start_mm[0]) < cell:
            forbidden.append(("x", (box.start_mm[0], box.stop_mm[0])))
        if abs(box.stop_mm[1] - box.start_mm[1]) < cell:
            forbidden.append(("y", (box.start_mm[1], box.stop_mm[1])))

    for primitive in spec.metal_polygons:
        _polygon_fixed_lines(
            primitive,
            cell_size=cell,
            options=options,
            x_fixed=x_fixed,
            y_fixed=y_fixed,
            z_fixed=z_fixed,
            forbidden=forbidden,
        )

    for cylinder in spec.metal_cylinders:
        if not options.refine_vias:
            continue
        x_fixed.extend([cylinder.x_mm - cylinder.radius_mm, cylinder.x_mm + cylinder.radius_mm])
        y_fixed.extend([cylinder.y_mm - cylinder.radius_mm, cylinder.y_mm + cylinder.radius_mm])
        z_fixed.extend([cylinder.zmin_mm, cylinder.zmax_mm])

    for port in ports:
        (x0, y0, z0), (x1, y1, z1) = port.start_mm, port.stop_mm
        x_fixed.extend([x0, x1])
        y_fixed.extend([y0, y1])
        z_fixed.extend([z0, z1])
        forbidden.append(("x", (min(x0, x1), max(x0, x1))))
        forbidden.append(("y", (min(y0, y1), max(y0, y1))))

    base_x = _uniform_lines(bounds.xmin, bounds.xmax, cell)
    base_y = _uniform_lines(bounds.ymin, bounds.ymax, cell)
    base_z = _uniform_lines(bounds.zmin, bounds.zmax, cell)

    x_lines = _merge_axis(
        base_x,
        x_fixed,
        (interval for axis, interval in forbidden if axis == "x"),
        low=bounds.xmin,
        high=bounds.xmax,
        min_cell=options.min_cell_mm,
    )
    y_lines = _merge_axis(
        base_y,
        y_fixed,
        (interval for axis, interval in forbidden if axis == "y"),
        low=bounds.ymin,
        high=bounds.ymax,
        min_cell=options.min_cell_mm,
    )
    z_lines = _merge_axis(
        base_z,
        z_fixed,
        (),
        low=bounds.zmin,
        high=bounds.zmax,
        min_cell=options.min_cell_mm,
    )

    if len(x_lines) < 2 or len(y_lines) < 2 or len(z_lines) < 2:
        raise ValueError("mesh must have at least two lines per axis")

    min_dx = min(b - a for a, b in itertools.pairwise(x_lines))
    min_dy = min(b - a for a, b in itertools.pairwise(y_lines))
    min_dz = min(b - a for a, b in itertools.pairwise(z_lines))
    if min(min_dx, min_dy, min_dz) <= 0.0:
        raise ValueError("mesh contains a zero-width cell; check duplicate feature lines")

    dx, dy, dz = min_dx * 1e-3, min_dy * 1e-3, min_dz * 1e-3
    timestep = 1.0 / (C0_M_S * math.sqrt(1.0 / dx**2 + 1.0 / dy**2 + 1.0 / dz**2))
    n_cells = (len(x_lines) - 1) * (len(y_lines) - 1) * (len(z_lines) - 1)
    timesteps = 0
    wall = 0.0
    if end_time_s is not None and end_time_s > 0.0:
        timesteps = math.ceil(end_time_s / timestep)
        wall = n_cells * timesteps / (throughput_mcells_s * 1e6)

    stats = MeshStats(
        nx=len(x_lines) - 1,
        ny=len(y_lines) - 1,
        nz=len(z_lines) - 1,
        n_cells=n_cells,
        min_dx_mm=min_dx,
        min_dy_mm=min_dy,
        min_dz_mm=min_dz,
        timestep_s=timestep,
        timesteps=timesteps,
        estimated_wall_s=wall,
    )
    return MeshPlan(
        x_mm=tuple(x_lines),
        y_mm=tuple(y_lines),
        z_mm=tuple(z_lines),
        stats=stats,
    )


def apply_mesh(csx: Any, plan: MeshPlan) -> None:
    """Apply *plan* to a CSXCAD-like structure (duck typed).

    The generated runner script sets the lines itself; this helper keeps the
    mapping testable without the openEMS bindings.
    """

    grid = csx.GetGrid()
    grid.SetDeltaUnit(1.0)
    grid.SetLines("x", np.asarray(plan.lines_m["x"], dtype=float))
    grid.SetLines("y", np.asarray(plan.lines_m["y"], dtype=float))
    grid.SetLines("z", np.asarray(plan.lines_m["z"], dtype=float))


def stability_timestep_s(min_dx_mm: float, min_dy_mm: float, min_dz_mm: float) -> float:
    """Return the 3-D CFL timestep in seconds for the smallest cell (mm)."""

    dx, dy, dz = min_dx_mm * 1e-3, min_dy_mm * 1e-3, min_dz_mm * 1e-3
    return 1.0 / (C0_M_S * math.sqrt(1.0 / dx**2 + 1.0 / dy**2 + 1.0 / dz**2))


__all__ = [
    "C0_M_S",
    "DEFAULT_MIN_CELL_MM",
    "DEFAULT_THROUGHPUT_MCELLS_S",
    "LINE_TOLERANCE_MM",
    "MeshOptions",
    "MeshPlan",
    "MeshStats",
    "apply_mesh",
    "mesh_for",
    "stability_timestep_s",
]
