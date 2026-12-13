"""CSXCAD geometry description built from the simulator-agnostic board model.

The openEMS/CSXCAD Python bindings are **not** installed in the project
virtualenv (they live in ``<openems_dir>/venv``).  This module therefore keeps
two clearly separated layers:

* :func:`csx_spec` -- a pure-Python, JSON-serialisable description of the
  geometry (materials, metal primitives, simulation bounds) derived from
  :class:`openemc.odb.model.Board` and :class:`openemc.board.stackup.Stackup`.
  This is what the unit tests and the runner inspect.
* :func:`build_csx` -- applies a spec to an object that looks like
  ``CSXCAD.ContinuousStructure`` (``AddMaterial``/``AddMetal`` + primitives).
  It is only executed where the bindings exist, or with a fake in tests.

Model simplifications for M1 (recorded in :attr:`CsxSpec.warnings`):

* copper is modelled as a zero-thickness perfect conductor at the centre plane
  of each metal layer (35 um copper is far below the FDTD cell size),
* dielectrics between two copper layers are homogenised into one effective
  material (thickness-weighted ``epsilon_r``/``tan_delta``),
* solder mask is omitted unless requested,
* holes in planes/pads are ignored,
* component bodies are not modelled yet.

All coordinates and lengths in this module are millimetres.  The generated
openEMS script converts them to metres.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from openemc.board.geometry import (
    PointXY,
    board_outline,
    pad_polygon,
    surface_polygons,
    trace_polylines,
    via_cylinders,
)
from openemc.board.stackup import Stackup
from openemc.odb.model import Board

Point3 = tuple[float, float, float]

#: Relative permittivity used when a stackup gap has no dielectric data.
DEFAULT_DIELECTRIC_ER = 4.5

#: Loss tangent used when a stackup gap has no dielectric data.
DEFAULT_DIELECTRIC_TAND = 0.02

#: Vacuum permittivity in F/m.
EPSILON_0 = 8.854_187_812_8e-12

#: Conductivity of copper in S/m (used by the optional lossy-metal model).
COPPER_CONDUCTIVITY_S_PER_M = 5.8e7

#: Minimum feature width used for zero-width traces, in millimetres.
DEFAULT_MIN_FEATURE_MM = 0.05

#: Default FDTD cell size in millimetres (coarse M1 setting).
DEFAULT_CELL_SIZE_MM = 1.0

#: Default free-space padding around the simulated board region, in millimetres.
DEFAULT_PADDING_MM = 5.0

#: Default frequency at which dielectric loss is evaluated, in Hz.
DEFAULT_LOSS_FREQUENCY_HZ = 1.0e9


@dataclass(frozen=True)
class SimBounds:
    """Axis-aligned simulation box in millimetres."""

    xmin: float
    ymin: float
    zmin: float
    xmax: float
    ymax: float
    zmax: float

    def __post_init__(self) -> None:
        if not (self.xmin < self.xmax and self.ymin < self.ymax and self.zmin < self.zmax):
            raise ValueError(f"simulation bounds must be ordered and non-empty: {self}")

    @property
    def width(self) -> float:
        """Size along x in millimetres."""

        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        """Size along y in millimetres."""

        return self.ymax - self.ymin

    @property
    def depth(self) -> float:
        """Size along z in millimetres."""

        return self.zmax - self.zmin

    @property
    def size(self) -> Point3:
        """``(width, height, depth)`` in millimetres."""

        return (self.width, self.height, self.depth)

    def contains_xy(self, x: float, y: float, *, tolerance: float = 0.0) -> bool:
        """True when ``(x, y)`` lies inside the x/y footprint (mm)."""

        return (
            self.xmin - tolerance <= x <= self.xmax + tolerance
            and self.ymin - tolerance <= y <= self.ymax + tolerance
        )

    def as_dict(self) -> dict[str, float]:
        """Return the six bounds as a JSON-friendly mapping (mm)."""

        return {
            "xmin": self.xmin,
            "ymin": self.ymin,
            "zmin": self.zmin,
            "xmax": self.xmax,
            "ymax": self.ymax,
            "zmax": self.zmax,
        }


@dataclass(frozen=True)
class DielectricBlock:
    """A homogeneous dielectric box in millimetres.

    ``kappa_s_per_m`` is the equivalent conductivity representing dielectric
    loss at the reference frequency used when the spec was built.
    """

    name: str
    start_mm: Point3
    stop_mm: Point3
    epsilon_r: float
    loss_tangent: float = 0.0
    kappa_s_per_m: float = 0.0
    priority: int = 0

    @property
    def thickness_mm(self) -> float:
        """Box height along z in millimetres."""

        return self.stop_mm[2] - self.start_mm[2]


@dataclass(frozen=True)
class MetalBox:
    """A closed (possibly zero-thickness) box primitive in millimetres."""

    name: str
    start_mm: Point3
    stop_mm: Point3
    priority: int = 10

    @property
    def kind(self) -> str:
        """Primitive kind, used by the generated script."""

        return "box"


@dataclass(frozen=True)
class MetalPolygon:
    """A flat polygon in a constant-z plane, in millimetres."""

    name: str
    points_mm: tuple[PointXY, ...]
    z_mm: float
    priority: int = 10

    @property
    def kind(self) -> str:
        """Primitive kind, used by the generated script."""

        return "polygon"

    @property
    def bbox_mm(self) -> tuple[float, float, float, float]:
        """Axis-aligned bounds ``(xmin, ymin, xmax, ymax)`` in millimetres."""

        xs = [point[0] for point in self.points_mm]
        ys = [point[1] for point in self.points_mm]
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class MetalCylinder:
    """A vertical metal cylinder in millimetres."""

    name: str
    x_mm: float
    y_mm: float
    radius_mm: float
    zmin_mm: float
    zmax_mm: float
    priority: int = 10

    @property
    def kind(self) -> str:
        """Primitive kind, used by the generated script."""

        return "cylinder"


MetalPrimitive = MetalBox | MetalPolygon | MetalCylinder


@dataclass(frozen=True)
class CsxSpec:
    """A serialisable CSXCAD structure description.

    Everything is in millimetres.  The runner embeds :meth:`as_dict` into a
    self-contained openEMS script, so no openEMS import is needed in the
    project virtualenv.
    """

    bounds: SimBounds
    board_bounds_mm: tuple[float, float, float, float]
    dielectrics: tuple[DielectricBlock, ...]
    metal_boxes: tuple[MetalBox, ...]
    metal_polygons: tuple[MetalPolygon, ...]
    metal_cylinders: tuple[MetalCylinder, ...]
    layer_sheets_mm: Mapping[str, float] = field(default_factory=dict)
    counts: Mapping[str, int] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    metal_model: str = "pec"

    @property
    def metal_primitives(self) -> tuple[MetalPrimitive, ...]:
        """All metal primitives, in a stable order."""

        return (*self.metal_boxes, *self.metal_polygons, *self.metal_cylinders)

    @property
    def metal_property_names(self) -> tuple[str, ...]:
        """Unique metal property names, in first-seen order."""

        seen: dict[str, None] = {}
        for primitive in self.metal_primitives:
            seen.setdefault(primitive.name, None)
        return tuple(seen)

    def summary(self) -> dict[str, Any]:
        """Return a compact, log-friendly summary (mm counts, bounds)."""

        return {
            "bounds_mm": self.bounds.as_dict(),
            "board_bounds_mm": list(self.board_bounds_mm),
            "counts": dict(self.counts),
            "metal_properties": list(self.metal_property_names),
            "metal_model": self.metal_model,
            "layer_sheets_mm": dict(self.layer_sheets_mm),
        }

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation of the whole spec."""

        return {
            "bounds_mm": self.bounds.as_dict(),
            "board_bounds_mm": list(self.board_bounds_mm),
            "layer_sheets_mm": dict(self.layer_sheets_mm),
            "counts": dict(self.counts),
            "warnings": list(self.warnings),
            "metal_model": self.metal_model,
            "dielectrics": [
                {
                    "name": block.name,
                    "start_mm": list(block.start_mm),
                    "stop_mm": list(block.stop_mm),
                    "epsilon_r": block.epsilon_r,
                    "loss_tangent": block.loss_tangent,
                    "kappa_s_per_m": block.kappa_s_per_m,
                    "priority": block.priority,
                }
                for block in self.dielectrics
            ],
            "metal_boxes": [
                {
                    "name": primitive.name,
                    "start_mm": list(primitive.start_mm),
                    "stop_mm": list(primitive.stop_mm),
                    "priority": primitive.priority,
                }
                for primitive in self.metal_boxes
            ],
            "metal_polygons": [
                {
                    "name": primitive.name,
                    "points_mm": [list(point) for point in primitive.points_mm],
                    "z_mm": primitive.z_mm,
                    "priority": primitive.priority,
                }
                for primitive in self.metal_polygons
            ],
            "metal_cylinders": [
                {
                    "name": primitive.name,
                    "x_mm": primitive.x_mm,
                    "y_mm": primitive.y_mm,
                    "radius_mm": primitive.radius_mm,
                    "zmin_mm": primitive.zmin_mm,
                    "zmax_mm": primitive.zmax_mm,
                    "priority": primitive.priority,
                }
                for primitive in self.metal_cylinders
            ],
        }


@dataclass(frozen=True)
class CsxBuildSummary:
    """What :func:`build_csx` added to a CSXCAD structure."""

    dielectric_blocks: int
    metal_primitives: int
    metal_properties: tuple[str, ...]

    @property
    def total(self) -> int:
        """Number of CSXCAD primitives added."""

        return self.dielectric_blocks + self.metal_primitives


class _PrimitiveSink(Protocol):
    """Subset of the CSXCAD property API used by :func:`build_csx`."""

    def AddBox(self, start: Any, stop: Any, priority: int = 0) -> Any: ...

    def AddPolygon(
        self, points: Any, norm_dir: Any, elevation: float, priority: int = 0
    ) -> Any: ...

    def AddCylinder(
        self, start: Any, stop: Any, radius: float, priority: int = 0
    ) -> Any: ...


class _CsxLike(Protocol):
    """Subset of ``CSXCAD.ContinuousStructure`` used by :func:`build_csx`."""

    def AddMaterial(self, name: str, **kwargs: Any) -> _PrimitiveSink: ...

    def AddMetal(self, name: str, **kwargs: Any) -> _PrimitiveSink: ...


def _board_bounds_mm(board: Board) -> tuple[float, float, float, float]:
    """Return the board profile bounds ``(xmin, ymin, xmax, ymax)`` in mm."""

    bounds = board.bounds
    if bounds.is_empty():
        raise ValueError("board has no outline or copper geometry; cannot build CSX")
    return (bounds.xmin, bounds.ymin, bounds.xmax, bounds.ymax)


def _resolve_region(
    region_mm: tuple[float, float, float, float] | None,
    board_bounds: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """Return the simulated x/y region in millimetres."""

    if region_mm is None:
        return board_bounds
    xmin, ymin, xmax, ymax = (float(value) for value in region_mm)
    if not (xmin < xmax and ymin < ymax):
        raise ValueError(f"region_mm must be (xmin, ymin, xmax, ymax) with xmin<xmax: {region_mm}")
    return (xmin, ymin, xmax, ymax)


def _gap_dielectric(
    stackup: Stackup,
    z_low: float,
    z_high: float,
    *,
    loss_frequency_hz: float,
) -> tuple[float, float, float, int]:
    """Return homogenised ``(epsilon_r, tan_delta, kappa, layer_count)``.

    Dielectric layers overlapping ``(z_low, z_high)`` are weighted by their
    overlapping thickness.
    """

    total = 0.0
    er_sum = 0.0
    tand_sum = 0.0
    count = 0
    for layer in stackup.dielectrics:
        overlap = min(layer.zmax, z_high) - max(layer.zmin, z_low)
        if overlap <= 0.0:
            continue
        er_sum += layer.epsilon_r * overlap
        tand_sum += layer.loss_tangent * overlap
        total += overlap
        count += 1
    if total <= 0.0:
        return (DEFAULT_DIELECTRIC_ER, DEFAULT_DIELECTRIC_TAND, 0.0, 0)
    epsilon_r = er_sum / total
    tan_delta = tand_sum / total
    kappa = 0.0
    if loss_frequency_hz > 0.0 and tan_delta > 0.0:
        kappa = 2.0 * math.pi * loss_frequency_hz * EPSILON_0 * epsilon_r * tan_delta
    return (epsilon_r, tan_delta, kappa, count)


def _ribbon_quad(p0: PointXY, p1: PointXY, width_mm: float) -> tuple[PointXY, ...] | None:
    """Return a rectangle covering the segment ``p0 -> p1`` with *width_mm*."""

    x0, y0 = p0
    x1, y1 = p1
    dx = x1 - x0
    dy = y1 - y0
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return None
    half = max(width_mm, 1e-3) / 2.0
    nx = -dy / length * half
    ny = dx / length * half
    return (
        (x0 + nx, y0 + ny),
        (x1 + nx, y1 + ny),
        (x1 - nx, y1 - ny),
        (x0 - nx, y0 - ny),
    )


def _polyline_quads(points: Iterable[PointXY], width_mm: float) -> list[tuple[PointXY, ...]]:
    """Split a polyline into ribbon rectangles (one per segment)."""

    vertices = list(points)
    quads: list[tuple[PointXY, ...]] = []
    for p0, p1 in itertools.pairwise(vertices):
        quad = _ribbon_quad(p0, p1, width_mm)
        if quad is not None:
            quads.append(quad)
    return quads


def _layer_sheets(
    board: Board, stackup: Stackup, warnings: list[str]
) -> dict[str, tuple[float, float]]:
    """Map board copper-layer name to ``(sheet_z_mm, metal_thickness_mm)``."""

    sheets: dict[str, tuple[float, float]] = {}
    for name in board.copper_layers:
        metal = stackup.metal_layer(name)
        if metal is None:
            warnings.append(
                f"copper layer {name!r} has no matching stackup metal layer; skipped"
            )
            continue
        sheets[name] = (metal.center_z, metal.thickness)
    return sheets


def _add_copper_features(
    board: Board,
    stackup: Stackup,
    sheets: Mapping[str, tuple[float, float]],
    *,
    min_feature_mm: float,
    warnings: list[str],
    counts: dict[str, int],
) -> tuple[list[MetalPolygon], list[MetalCylinder]]:
    """Extract copper polygons and via cylinders from the board model."""

    polygons: list[MetalPolygon] = []
    cylinders: list[MetalCylinder] = []
    holes_ignored = 0

    for layer_name, copper_layer in board.copper_layers.items():
        if layer_name not in sheets:
            continue
        sheet_z = sheets[layer_name][0]
        property_name = f"CU_{layer_name}"

        for polyline in trace_polylines(board, layer_name):
            width = max(polyline.width, min_feature_mm)
            for quad in _polyline_quads(polyline.points, width):
                polygons.append(
                    MetalPolygon(
                        name=property_name,
                        points_mm=quad,
                        z_mm=sheet_z,
                    )
                )
                counts["trace_segments"] += 1

        for surface in copper_layer.surfaces:
            for shape in surface_polygons(surface, layer=layer_name):
                polygons.append(
                    MetalPolygon(
                        name=property_name,
                        points_mm=shape.outer,
                        z_mm=sheet_z,
                    )
                )
                counts["surfaces"] += 1
                holes_ignored += len(shape.holes)

        for pad in copper_layer.pads:
            shape = pad_polygon(pad, layer=layer_name)
            if shape is None:
                continue
            polygons.append(
                MetalPolygon(
                    name=property_name,
                    points_mm=shape.outer,
                    z_mm=sheet_z,
                )
            )
            counts["pads"] += 1
            holes_ignored += len(shape.holes)

    for via in via_cylinders(board, stackup):
        sheet_values = sorted(value[0] for value in sheets.values())
        if not sheet_values:
            continue
        z_low = min(sheet_values, key=lambda value: abs(value - via.zmin))
        z_high = min(sheet_values, key=lambda value: abs(value - via.zmax))
        if z_high <= z_low:
            continue
        cylinders.append(
            MetalCylinder(
                name="VIAS",
                x_mm=via.x,
                y_mm=via.y,
                radius_mm=max(via.radius, min_feature_mm / 2.0),
                zmin_mm=z_low,
                zmax_mm=z_high,
            )
        )
        counts["vias"] += 1

    if holes_ignored:
        warnings.append(
            f"{holes_ignored} hole(s) inside pads/planes were ignored (M1 limitation)"
        )
    return polygons, cylinders


def csx_spec(
    board: Board,
    stackup: Stackup,
    *,
    ports: Iterable[Any] = (),
    region_mm: tuple[float, float, float, float] | None = None,
    padding_mm: float = DEFAULT_PADDING_MM,
    min_feature_mm: float = DEFAULT_MIN_FEATURE_MM,
    loss_frequency_hz: float = DEFAULT_LOSS_FREQUENCY_HZ,
    include_soldermask: bool = False,
    include_components: bool = False,
    metal_model: str = "pec",
    clip_to_bounds: bool = True,
) -> CsxSpec:
    """Build a serialisable CSXCAD geometry description.

    Parameters
    ----------
    board, stackup:
        Normalised board and its z-aware stackup (millimetres).
    ports:
        Optional ports (see :mod:`openemc.em.ports`).  Probe ports that need a
        local reference patch contribute a copper patch primitive.
    region_mm:
        Simulated ``(xmin, ymin, xmax, ymax)`` region in board millimetres.
        ``None`` uses the full board profile.  The free-space padding is added
        around it; the region is **not** expanded here (the runner does that
        to keep all ports inside).
    padding_mm:
        Free-space padding in x, y and z (millimetres).
    min_feature_mm:
        Minimum trace width / via radius used for zero-width features (mm).
    loss_frequency_hz:
        Frequency in Hz at which dielectric loss is converted to conductivity.
        ``0`` disables dielectric loss.
    include_soldermask:
        Add thin solder-mask blocks (identity-scaled thickness).  Off by
        default because 10 um layers would force a very small FDTD timestep.
    include_components:
        Reserved; component bodies are not modelled yet (M1).
    metal_model:
        ``"pec"`` (ideal conductor, default) or ``"copper"`` (lossy material
        with ``kappa=5.8e7 S/m``).
    clip_to_bounds:
        Drop copper primitives lying entirely outside the simulation box
        (covered by the "coupling region" restriction).  Partially overlapping
        traces are kept.

    Returns
    -------
    CsxSpec
        Geometry description in millimetres, ready to be embedded in the
        generated openEMS script.
    """

    if padding_mm <= 0.0:
        raise ValueError("padding_mm must be positive")
    if min_feature_mm <= 0.0:
        raise ValueError("min_feature_mm must be positive")
    if metal_model not in ("pec", "copper"):
        raise ValueError("metal_model must be 'pec' or 'copper'")

    warnings: list[str] = []
    counts: dict[str, int] = {
        "dielectric_blocks": 0,
        "metal_boxes": 0,
        "metal_polygons": 0,
        "metal_cylinders": 0,
        "trace_segments": 0,
        "surfaces": 0,
        "pads": 0,
        "vias": 0,
        "patches": 0,
        "ports": 0,
        "holes_ignored": 0,
    }

    board_bounds = _board_bounds_mm(board)
    region = _resolve_region(region_mm, board_bounds)
    z_board_min = stackup.zmin
    z_board_max = stackup.zmax

    bounds = SimBounds(
        xmin=region[0] - padding_mm,
        ymin=region[1] - padding_mm,
        zmin=z_board_min - padding_mm,
        xmax=region[2] + padding_mm,
        ymax=region[3] + padding_mm,
        zmax=z_board_max + padding_mm,
    )

    sheets = _layer_sheets(board, stackup, warnings)
    layer_sheets_mm = {name: value[0] for name, value in sheets.items()}

    # --- dielectric blocks ------------------------------------------------
    # One homogenised block per gap between adjacent copper sheets.
    ordered = sorted(sheets.values(), key=lambda item: item[0])
    dielectrics: list[DielectricBlock] = []
    xmin_b, ymin_b, xmax_b, ymax_b = board_bounds
    for index, (lower, upper) in enumerate(itertools.pairwise(ordered)):
        z_low = lower[0]
        z_high = upper[0]
        if z_high - z_low <= 1e-9:
            continue
        epsilon_r, tan_delta, kappa, layer_count = _gap_dielectric(
            stackup, z_low, z_high, loss_frequency_hz=loss_frequency_hz
        )
        if layer_count == 0:
            warnings.append(
                f"no dielectric data between z={z_low:.3f} mm and z={z_high:.3f} mm; "
                f"using epsilon_r={DEFAULT_DIELECTRIC_ER:g}, tan_delta={DEFAULT_DIELECTRIC_TAND:g}"
            )
        elif layer_count > 1:
            warnings.append(
                f"homogenised {layer_count} dielectric layers between z={z_low:.3f} mm "
                f"and z={z_high:.3f} mm into one effective material"
            )
        dielectrics.append(
            DielectricBlock(
                name=f"DIELECTRIC_{index + 1}",
                start_mm=(xmin_b, ymin_b, z_low),
                stop_mm=(xmax_b, ymax_b, z_high),
                epsilon_r=epsilon_r,
                loss_tangent=tan_delta,
                kappa_s_per_m=kappa,
            )
        )
        counts["dielectric_blocks"] += 1

    if include_soldermask and stackup.soldermasks:
        for index, mask in enumerate(stackup.soldermasks):
            block = DielectricBlock(
                name=f"SOLDERMASK_{index + 1}",
                start_mm=(xmin_b, ymin_b, mask.zmin),
                stop_mm=(xmax_b, ymax_b, mask.zmax),
                epsilon_r=mask.epsilon_r,
                loss_tangent=mask.loss_tangent,
                kappa_s_per_m=(
                    2.0 * math.pi * loss_frequency_hz * EPSILON_0 * mask.epsilon_r * mask.loss_tangent
                    if loss_frequency_hz > 0.0
                    else 0.0
                ),
            )
            dielectrics.append(block)
            counts["dielectric_blocks"] += 1
            warnings.append(
                f"solder-mask block {mask.name!r} is only {mask.thickness:.4f} mm thick; "
                "expect a very small FDTD timestep"
            )

    # --- copper -----------------------------------------------------------
    metal_polygons, metal_cylinders = _add_copper_features(
        board,
        stackup,
        sheets,
        min_feature_mm=min_feature_mm,
        warnings=warnings,
        counts=counts,
    )

    if clip_to_bounds:
        def _intersects(xmin: float, ymin: float, xmax: float, ymax: float) -> bool:
            return not (
                xmax < bounds.xmin or xmin > bounds.xmax or ymax < bounds.ymin or ymin > bounds.ymax
            )

        kept_polygons = [
            polygon for polygon in metal_polygons if _intersects(*polygon.bbox_mm)
        ]
        dropped_polygons = len(metal_polygons) - len(kept_polygons)
        metal_polygons = kept_polygons
        kept_cylinders = [
            cylinder
            for cylinder in metal_cylinders
            if _intersects(
                cylinder.x_mm - cylinder.radius_mm,
                cylinder.y_mm - cylinder.radius_mm,
                cylinder.x_mm + cylinder.radius_mm,
                cylinder.y_mm + cylinder.radius_mm,
            )
        ]
        dropped_cylinders = len(metal_cylinders) - len(kept_cylinders)
        metal_cylinders = kept_cylinders
        counts["metal_polygons_dropped"] = dropped_polygons
        counts["metal_cylinders_dropped"] = dropped_cylinders
        if dropped_polygons or dropped_cylinders:
            warnings.append(
                f"{dropped_polygons} copper polygon(s) and {dropped_cylinders} via(s) lie "
                f"outside the simulated region and were omitted"
            )

    # --- probe reference patches -----------------------------------------
    metal_boxes: list[MetalBox] = []
    for port in ports:
        counts["ports"] += 1
        patch = getattr(port, "patch", None)
        if patch is None:
            continue
        half = patch.size_mm / 2.0
        metal_boxes.append(
            MetalBox(
                name="PROBE_PATCHES",
                start_mm=(patch.x_mm - half, patch.y_mm - half, patch.z_mm),
                stop_mm=(patch.x_mm + half, patch.y_mm + half, patch.z_mm),
            )
        )
        counts["patches"] += 1

    if include_components:
        warnings.append("component bodies are not modelled yet (M1 limitation)")

    # A board outline with holes (cutouts) is not represented by the simple
    # bounding-box dielectric block.
    outline = board_outline(board)
    if len(outline) > 1 or any(shape.holes for shape in outline):
        warnings.append(
            "board outline has multiple islands or holes; the dielectric block uses its bounding box"
        )

    counts["metal_boxes"] = len(metal_boxes)
    counts["metal_polygons"] = len(metal_polygons)
    counts["metal_cylinders"] = len(metal_cylinders)

    if not dielectrics:
        warnings.append("no dielectric block was created (copper stack has fewer than two layers)")

    return CsxSpec(
        bounds=bounds,
        board_bounds_mm=board_bounds,
        dielectrics=tuple(dielectrics),
        metal_boxes=tuple(metal_boxes),
        metal_polygons=tuple(metal_polygons),
        metal_cylinders=tuple(metal_cylinders),
        layer_sheets_mm=layer_sheets_mm,
        counts=counts,
        warnings=tuple(warnings),
        metal_model=metal_model,
    )


def build_csx(csx: _CsxLike, spec: CsxSpec) -> CsxBuildSummary:
    """Apply *spec* to a CSXCAD-like structure object.

    The object only needs ``AddMaterial``/``AddMetal`` and the property
    primitives ``AddBox``/``AddPolygon``/``AddCylinder``.  This function is
    executed inside the openEMS interpreter (or against a fake in unit tests);
    the project virtualenv never imports CSXCAD itself.
    """

    for block in spec.dielectrics:
        material = csx.AddMaterial(
            block.name,
            epsilon=block.epsilon_r,
            kappa=block.kappa_s_per_m,
        )
        material.AddBox(
            list(block.start_mm),
            list(block.stop_mm),
            priority=block.priority,
        )

    properties: dict[str, _PrimitiveSink] = {}
    primitive_count = 0
    for primitive in spec.metal_primitives:
        sink = properties.get(primitive.name)
        if sink is None:
            if spec.metal_model == "copper":
                sink = csx.AddMaterial(
                    primitive.name,
                    epsilon=1.0,
                    kappa=COPPER_CONDUCTIVITY_S_PER_M,
                )
            else:
                sink = csx.AddMetal(primitive.name)
            properties[primitive.name] = sink
        if isinstance(primitive, MetalBox):
            sink.AddBox(
                list(primitive.start_mm),
                list(primitive.stop_mm),
                priority=primitive.priority,
            )
        elif isinstance(primitive, MetalPolygon):
            xs = [point[0] for point in primitive.points_mm]
            ys = [point[1] for point in primitive.points_mm]
            sink.AddPolygon(
                [xs, ys],
                norm_dir=2,
                elevation=primitive.z_mm,
                priority=primitive.priority,
            )
        else:
            sink.AddCylinder(
                [primitive.x_mm, primitive.y_mm, primitive.zmin_mm],
                [primitive.x_mm, primitive.y_mm, primitive.zmax_mm],
                radius=primitive.radius_mm,
                priority=primitive.priority,
            )
        primitive_count += 1

    return CsxBuildSummary(
        dielectric_blocks=len(spec.dielectrics),
        metal_primitives=primitive_count,
        metal_properties=tuple(properties),
    )


__all__ = [
    "COPPER_CONDUCTIVITY_S_PER_M",
    "DEFAULT_CELL_SIZE_MM",
    "DEFAULT_DIELECTRIC_ER",
    "DEFAULT_DIELECTRIC_TAND",
    "DEFAULT_LOSS_FREQUENCY_HZ",
    "DEFAULT_MIN_FEATURE_MM",
    "DEFAULT_PADDING_MM",
    "CsxBuildSummary",
    "CsxSpec",
    "DielectricBlock",
    "MetalBox",
    "MetalCylinder",
    "MetalPolygon",
    "MetalPrimitive",
    "Point3",
    "SimBounds",
    "build_csx",
    "csx_spec",
]
