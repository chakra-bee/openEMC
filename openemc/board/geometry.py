"""Simulator-independent geometry helpers over ODB++ features.

Everything returned by this module is plain Python data (tuples of floats), so
both the openEMS backend and the PyVista viewer can consume it without pulling
in each other's dependencies.

Units
-----
All coordinates and lengths are millimetres.  Arc tessellation is controlled by
``sagitta`` (maximum chord-to-arc deviation, mm) and ``max_step_deg`` (maximum
angle between consecutive vertices); the tighter of the two wins.

Coordinates are in ODB++/board space: +y up, negative y values are normal for
boards exported by KiCad.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from openemc.odb.model import (
    ArcFeature,
    ArcSegment,
    Board,
    Contour,
    LineFeature,
    LineSegment,
    Net,
    PadFeature,
    Point,
    SurfaceFeature,
)

from .stackup import Stackup

PointXY = tuple[float, float]

#: Default maximum chord-to-arc deviation in millimetres (10 um).
DEFAULT_SAGITTA = 0.01

#: Default maximum angle between tessellation vertices in degrees.
DEFAULT_MAX_STEP_DEG = 10.0


def point_xy(point: Point) -> PointXY:
    """Convert an :class:`openemc.odb.model.Point` to an ``(x, y)`` tuple."""

    return (float(point.x), float(point.y))


def points_xy(points: Iterable[Point]) -> tuple[PointXY, ...]:
    """Convert an iterable of model points to a tuple of ``(x, y)`` tuples."""

    return tuple(point_xy(point) for point in points)


def polyline_length(points: Iterable[PointXY], *, closed: bool = False) -> float:
    """Return the Euclidean length of a polyline in millimetres."""

    vertices = list(points)
    if len(vertices) < 2:
        return 0.0
    total = 0.0
    for (x0, y0), (x1, y1) in itertools.pairwise(vertices):
        total += math.hypot(x1 - x0, y1 - y0)
    if closed:
        (x0, y0), (x1, y1) = vertices[-1], vertices[0]
        total += math.hypot(x1 - x0, y1 - y0)
    return total


def _closest_on_segment(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> tuple[float, float, float]:
    """Return ``(distance, nearest_x, nearest_y)`` from a point to a segment."""

    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 0.0:
        return math.hypot(px - ax, py - ay), ax, ay
    t = ((px - ax) * dx + (py - ay) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    nx, ny = ax + t * dx, ay + t * dy
    return math.hypot(px - nx, py - ny), nx, ny


def _closest_on_polyline(
    px: float,
    py: float,
    points: tuple[PointXY, ...],
    *,
    closed: bool = False,
) -> tuple[float, float, float]:
    """Return the closest distance/point from ``(px, py)`` to a polyline."""

    if not points:
        return math.inf, px, py
    if len(points) == 1:
        x, y = points[0]
        return math.hypot(px - x, py - y), x, y

    best = (math.inf, px, py)
    pairs = list(itertools.pairwise(points))
    if closed:
        pairs.append((points[-1], points[0]))
    for (ax, ay), (bx, by) in pairs:
        candidate = _closest_on_segment(px, py, ax, ay, bx, by)
        if candidate[0] < best[0]:
            best = candidate
    return best


def _shoelace(points: tuple[PointXY, ...]) -> float:
    """Signed area of a closed polygon in square millimetres."""

    if len(points) < 3:
        return 0.0
    total = 0.0
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        total += x0 * y1 - x1 * y0
    x0, y0 = points[-1]
    x1, y1 = points[0]
    total += x0 * y1 - x1 * y0
    return total / 2.0


def _bbox(points: Iterable[PointXY]) -> tuple[float, float, float, float]:
    """Return ``(xmin, ymin, xmax, ymax)``; all infinities when empty."""

    vertices = list(points)
    if not vertices:
        return (math.inf, math.inf, -math.inf, -math.inf)
    xs = [x for x, _ in vertices]
    ys = [y for _, y in vertices]
    return (min(xs), min(ys), max(xs), max(ys))


def _point_in_polygon(px: float, py: float, points: tuple[PointXY, ...]) -> bool:
    """Even-odd ray casting test (boundaries may return either result)."""

    if len(points) < 3:
        return False
    inside = False
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        if (y0 > py) != (y1 > py):
            cross_x = (x1 - x0) * (py - y0) / (y1 - y0) + x0
            if px < cross_x:
                inside = not inside
    (x0, y0), (x1, y1) = points[-1], points[0]
    if (y0 > py) != (y1 > py):
        cross_x = (x1 - x0) * (py - y0) / (y1 - y0) + x0
        if px < cross_x:
            inside = not inside
    return inside


@dataclass(frozen=True)
class Polyline:
    """An open or closed polyline in millimetres.

    ``points`` are not duplicated at the closing vertex when ``closed`` is true.
    """

    points: tuple[PointXY, ...]
    width: float = 0.0
    closed: bool = False
    layer: str | None = None
    net: str | None = None

    @property
    def length(self) -> float:
        """Total path length in millimetres."""

        return polyline_length(self.points, closed=self.closed)

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """Axis-aligned bounds ``(xmin, ymin, xmax, ymax)`` in millimetres."""

        return _bbox(self.points)

    def distance_to(self, x: float, y: float) -> tuple[float, float, float]:
        """Return ``(distance, nearest_x, nearest_y)`` from ``(x, y)``."""

        return _closest_on_polyline(x, y, self.points, closed=self.closed)


@dataclass(frozen=True)
class PolygonShape:
    """A filled polygon with zero or more holes, in millimetres.

    Vertices are stored without a duplicated closing vertex.
    """

    outer: tuple[PointXY, ...]
    holes: tuple[tuple[PointXY, ...], ...] = ()
    layer: str | None = None
    net: str | None = None

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """Axis-aligned bounds of the outer contour in millimetres."""

        return _bbox(self.outer)

    @property
    def area(self) -> float:
        """Net area (outer minus holes) in square millimetres."""

        outer = abs(_shoelace(self.outer))
        holes = sum(abs(_shoelace(hole)) for hole in self.holes)
        return max(0.0, outer - holes)

    def contains(self, x: float, y: float) -> bool:
        """True when ``(x, y)`` lies inside the outer contour and outside holes."""

        if not _point_in_polygon(x, y, self.outer):
            return False
        return not any(_point_in_polygon(x, y, hole) for hole in self.holes)

    def distance_to(self, x: float, y: float) -> tuple[float, float, float]:
        """Return ``(distance, nearest_x, nearest_y)``.

        The distance is zero for a point inside the filled area.  For points in
        a hole or outside the shape it is the distance to the nearest boundary.
        """

        if self.contains(x, y):
            return 0.0, x, y

        best = _closest_on_polyline(x, y, self.outer, closed=True)
        for hole in self.holes:
            candidate = _closest_on_polyline(x, y, hole, closed=True)
            if candidate[0] < best[0]:
                best = candidate
        return best


@dataclass(frozen=True)
class ViaCylinder:
    """A plated/non-plated via as a vertical cylinder in millimetres."""

    x: float
    y: float
    radius: float
    drill_radius: float = 0.0
    zmin: float = 0.0
    zmax: float = 0.0
    net: str | None = None
    plated: bool = True

    @property
    def height(self) -> float:
        """Cylinder height in millimetres."""

        return self.zmax - self.zmin


# ---------------------------------------------------------------------------
# Arc tessellation
# ---------------------------------------------------------------------------


def _arc_angles(start: Point, end: Point, center: Point, clockwise: bool) -> tuple[float, float]:
    """Return ``(start_angle_rad, signed_sweep_rad)`` for an ODB++ arc."""

    a0 = math.atan2(start.y - center.y, start.x - center.x)
    radius = max(start.distance_to(center), end.distance_to(center), 1e-12)
    if start.distance_to(end) <= max(1e-9, radius * 1e-7):
        return a0, -2.0 * math.pi if clockwise else 2.0 * math.pi

    a1 = math.atan2(end.y - center.y, end.x - center.x)
    if clockwise:
        delta = a0 - a1
        while delta <= 0.0:
            delta += 2.0 * math.pi
        return a0, -delta

    delta = a1 - a0
    while delta <= 0.0:
        delta += 2.0 * math.pi
    return a0, delta


def _max_step_rad(radius: float, sagitta: float, max_step_deg: float) -> float:
    """Return the tightest angular step allowed by sagitta and degree caps."""

    step = math.radians(max_step_deg) if max_step_deg > 0.0 else math.radians(DEFAULT_MAX_STEP_DEG)
    if sagitta > 0.0:
        if radius <= sagitta:
            step = min(step, math.pi)
        else:
            ratio = max(-1.0, min(1.0, 1.0 - sagitta / radius))
            step = min(step, 2.0 * math.acos(ratio))
    return max(step, 1e-6)


def _arc_vertices(
    start: Point,
    end: Point,
    center: Point,
    clockwise: bool,
    *,
    sagitta: float,
    max_step_deg: float,
) -> list[PointXY]:
    """Tessellate an ODB++ arc, including both endpoints."""

    radius = start.distance_to(center)
    if radius <= 0.0:
        return [point_xy(start), point_xy(end)]

    a0, sweep = _arc_angles(start, end, center, clockwise)
    step = _max_step_rad(radius, sagitta, max_step_deg)
    count = max(1, math.ceil(abs(sweep) / step))

    vertices: list[PointXY] = [point_xy(start)]
    for index in range(1, count):
        angle = a0 + sweep * index / count
        vertices.append(
            (
                center.x + radius * math.cos(angle),
                center.y + radius * math.sin(angle),
            )
        )
    vertices.append(point_xy(end))
    return vertices


def arc_polyline(
    feature: ArcFeature,
    *,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
    layer: str | None = None,
    net: str | None = None,
) -> Polyline:
    """Tessellate an :class:`ArcFeature` into a :class:`Polyline`."""

    vertices = _arc_vertices(
        feature.start,
        feature.end,
        feature.center,
        feature.clockwise,
        sagitta=sagitta,
        max_step_deg=max_step_deg,
    )
    closed = feature.start.distance_to(feature.end) <= 1e-9
    if closed and len(vertices) > 1 and vertices[0] == vertices[-1]:
        vertices.pop()
    return Polyline(
        points=tuple(vertices),
        width=feature.width,
        closed=closed,
        layer=layer,
        net=net,
    )


def line_polyline(
    feature: LineFeature,
    *,
    layer: str | None = None,
    net: str | None = None,
) -> Polyline:
    """Convert a :class:`LineFeature` into a two-point :class:`Polyline`."""

    return Polyline(
        points=(point_xy(feature.start), point_xy(feature.end)),
        width=feature.width,
        layer=layer,
        net=net,
    )


def feature_polyline(
    feature: LineFeature | ArcFeature,
    *,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
    layer: str | None = None,
    net: str | None = None,
) -> Polyline | None:
    """Convert a line/arc feature to a polyline, or return ``None``."""

    if isinstance(feature, LineFeature):
        return line_polyline(feature, layer=layer, net=net)
    if isinstance(feature, ArcFeature):
        return arc_polyline(
            feature,
            sagitta=sagitta,
            max_step_deg=max_step_deg,
            layer=layer,
            net=net,
        )
    return None


def trace_polylines(
    board: Board,
    layer: str | None = None,
    *,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
) -> list[Polyline]:
    """Return polylines for every line/arc trace on the requested copper layer(s).

    An unknown layer name yields an empty list.  ``layer=None`` covers all
    copper layers.
    """

    wanted = layer.casefold() if layer is not None else None
    result: list[Polyline] = []
    for name, copper_layer in board.copper_layers.items():
        if wanted is not None and name.casefold() != wanted:
            continue
        for feature in copper_layer.features:
            if not isinstance(feature, (LineFeature, ArcFeature)):
                continue
            polyline = feature_polyline(
                feature,
                sagitta=sagitta,
                max_step_deg=max_step_deg,
                layer=name,
            )
            if polyline is not None:
                result.append(polyline)
    return result


# ---------------------------------------------------------------------------
# Net binding helpers
# ---------------------------------------------------------------------------


def net_anchor_points(net: Net) -> tuple[PointXY, ...]:
    """Return the unique netlist/pin coordinates of *net* in millimetres."""

    anchors: list[PointXY] = []
    seen: set[tuple[float, float]] = set()
    for position in (point.position for point in net.points):
        key = (float(position.x), float(position.y))
        if key not in seen:
            seen.add(key)
            anchors.append(key)
    for pin in net.pins:
        key = (float(pin.x), float(pin.y))
        if key not in seen:
            seen.add(key)
            anchors.append(key)
    return tuple(anchors)


def polylines_for_net(
    board: Board,
    net_name: str,
    *,
    layer: str | None = None,
    tolerance: float = 1.0,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
) -> list[Polyline]:
    """Return trace polylines whose endpoints touch a net anchor.

    ODB++ line/arc features do not carry a net attribute, so binding is done by
    proximity: a trace belongs to *net_name* when either endpoint is within
    *tolerance* millimetres of a netlist point or pin of that net.  This is the
    same heuristic used by the viewer's pick-to-net snapping.
    """

    net = board.net(net_name)
    if net is None:
        return []
    anchors = list(net_anchor_points(net))
    for component in board.components:
        for pin in component.pins:
            if pin.net_index == net.index:
                anchors.append((pin.x, pin.y))
    if not anchors:
        return []

    bound: list[Polyline] = []
    for polyline in trace_polylines(
        board,
        layer,
        sagitta=sagitta,
        max_step_deg=max_step_deg,
    ):
        endpoints = polyline.points[:1] or ()
        if len(polyline.points) > 1:
            endpoints = (polyline.points[0], polyline.points[-1])
        if any(
            math.hypot(ex - ax, ey - ay) <= tolerance for ex, ey in endpoints for ax, ay in anchors
        ):
            bound.append(replace(polyline, net=net.name))
    return bound


# ---------------------------------------------------------------------------
# Polygons
# ---------------------------------------------------------------------------


def _flatten_contour(
    contour: Contour,
    *,
    sagitta: float,
    max_step_deg: float,
) -> tuple[PointXY, ...]:
    """Flatten an ODB++ contour into a closed polygon without duplicate end."""

    vertices: list[PointXY] = [point_xy(contour.start)]
    previous = contour.start
    for segment in contour.segments:
        if isinstance(segment, ArcSegment):
            vertices.extend(
                _arc_vertices(
                    previous,
                    segment.end,
                    segment.center,
                    segment.clockwise,
                    sagitta=sagitta,
                    max_step_deg=max_step_deg,
                )[1:]
            )
        else:
            assert isinstance(segment, LineSegment)
            vertices.append(point_xy(segment.end))
        previous = segment.end

    if len(vertices) > 1 and vertices[0] == vertices[-1]:
        vertices.pop()
    return tuple(vertices)


def _polygons_from_contours(
    contours: Iterable[Contour],
    *,
    sagitta: float,
    max_step_deg: float,
) -> list[PolygonShape]:
    """Flatten contours and attach explicitly-marked holes to their outer ring."""

    contour_list = list(contours)
    pairs = [
        (contour, _flatten_contour(contour, sagitta=sagitta, max_step_deg=max_step_deg))
        for contour in contour_list
    ]
    pairs = [(contour, points) for contour, points in pairs if len(points) >= 3]
    if not pairs:
        return []

    outer_pairs = [points for contour, points in pairs if not contour.is_hole]
    hole_pairs = [points for contour, points in pairs if contour.is_hole]
    if not outer_pairs:
        largest = max(pairs, key=lambda pair: abs(_shoelace(pair[1])))
        outer_pairs = [largest[1]]
        hole_pairs = [points for _, points in pairs if points is not largest[1]]

    assigned: list[list[tuple[PointXY, ...]]] = [[] for _ in outer_pairs]
    outer_areas = [abs(_shoelace(points)) for points in outer_pairs]
    for hole in hole_pairs:
        hx, hy = hole[0]
        candidates = [
            index for index, outer in enumerate(outer_pairs) if _point_in_polygon(hx, hy, outer)
        ]
        index = min(candidates, key=lambda item: outer_areas[item]) if candidates else 0
        assigned[index].append(hole)

    return [
        PolygonShape(outer=outer, holes=tuple(holes))
        for outer, holes in zip(outer_pairs, assigned, strict=True)
    ]


def surface_polygons(
    feature: SurfaceFeature,
    *,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
    layer: str | None = None,
    net: str | None = None,
) -> list[PolygonShape]:
    """Extract filled polygons (with holes) from an ODB++ surface feature."""

    polygons = _polygons_from_contours(
        feature.contours,
        sagitta=sagitta,
        max_step_deg=max_step_deg,
    )
    return [replace(polygon, layer=layer, net=net) for polygon in polygons]


_CIRCLE_SYMBOL = re.compile(r"^r(\d+(?:\.\d+)?)$", re.IGNORECASE)
_RECT_SYMBOL = re.compile(
    r"^(?:rect|oval|obround|oct|octagon)(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def _regular_ring(radius: float, segments: int = 32) -> list[PointXY]:
    return [
        (
            radius * math.cos(2.0 * math.pi * index / segments),
            radius * math.sin(2.0 * math.pi * index / segments),
        )
        for index in range(segments)
    ]


def _pad_outline_from_symbol(
    feature: PadFeature,
    *,
    symbol_unit_mm: float,
) -> tuple[PointXY, ...] | None:
    """Reconstruct a simple pad outline from its symbol name.

    This is only a fallback for pads whose upstream symbol resolution produced
    no outline.  Standard ODB++ symbol dimensions are in thousandths of the
    file unit, hence the ``symbol_unit_mm=0.001`` default for millimetre jobs.
    """

    symbol = feature.symbol.strip()
    if not symbol:
        return None
    # Strip an optional explicit unit marker (``" I"``/``" M"``).
    symbol = symbol.split()[0]

    local: list[PointXY] | None = None
    circle = _CIRCLE_SYMBOL.match(symbol)
    rectangle = _RECT_SYMBOL.match(symbol)
    if circle:
        diameter = float(circle.group(1)) * symbol_unit_mm
        local = _regular_ring(diameter / 2.0)
    elif rectangle:
        width = float(rectangle.group(1)) * symbol_unit_mm
        height = float(rectangle.group(2)) * symbol_unit_mm
        hw, hh = width / 2.0, height / 2.0
        local = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]

    if not local:
        return None

    transformed: list[PointXY] = []
    for x, y in local:
        if feature.mirrored:
            x = -x
        point = Point(x, y).rotated_clockwise(feature.rotation)
        transformed.append((point.x + feature.position.x, point.y + feature.position.y))
    return tuple(transformed)


def pad_polygon(
    feature: PadFeature,
    *,
    layer: str | None = None,
    net: str | None = None,
    symbol_unit_mm: float = 0.001,
) -> PolygonShape | None:
    """Return the transformed pad outline, including see-through holes.

    Upstream symbol resolution normally populates ``PadFeature.outline``; when
    it is missing, simple round/rectangular symbols are reconstructed from the
    symbol name using *symbol_unit_mm* (millimetres per thousandth of the file
    unit).
    """

    outer = points_xy(feature.outline)
    if not outer:
        outer = _pad_outline_from_symbol(feature, symbol_unit_mm=symbol_unit_mm) or ()
    if len(outer) < 3:
        return None
    holes = tuple(points_xy(hole) for hole in feature.holes if len(hole) >= 3)
    return PolygonShape(outer=outer, holes=holes, layer=layer, net=net)


def board_outline(
    board: Board,
    *,
    sagitta: float = DEFAULT_SAGITTA,
    max_step_deg: float = DEFAULT_MAX_STEP_DEG,
) -> list[PolygonShape]:
    """Return the board profile as filled polygons (with holes) in millimetres.

    If the exporter omitted the profile, the copper bounding box is used as a
    rectangular fallback.
    """

    if board.outline is not None and board.outline.contours:
        polygons = _polygons_from_contours(
            board.outline.contours,
            sagitta=sagitta,
            max_step_deg=max_step_deg,
        )
        return [replace(polygon, layer="OUTLINE") for polygon in polygons]

    bounds = board.bounds
    if bounds.is_empty():
        return []
    return [
        PolygonShape(
            outer=(
                (bounds.xmin, bounds.ymin),
                (bounds.xmax, bounds.ymin),
                (bounds.xmax, bounds.ymax),
                (bounds.xmin, bounds.ymax),
            ),
            layer="OUTLINE",
        )
    ]


# ---------------------------------------------------------------------------
# Z mapping and vias
# ---------------------------------------------------------------------------


def z_span_for_layer(stackup: Stackup, layer_name: str) -> tuple[float, float] | None:
    """Return the ``(zmin, zmax)`` span of a named layer in millimetres."""

    return stackup.z_span(layer_name)


def z_center_for_layer(stackup: Stackup, layer_name: str) -> float | None:
    """Return the mid-plane height of a named layer in millimetres."""

    return stackup.z_center(layer_name)


def via_cylinders(board: Board, stackup: Stackup) -> list[ViaCylinder]:
    """Return vertical cylinders for every via, using the stackup for z spans.

    The outer radius is the largest matching copper pad radius; the drill radius
    comes from the ODB++ drill ``Via.diameter``.  When no pad is found the drill
    radius is also used as the outer radius.
    """

    pad_radius: dict[tuple[float, float], float] = {}
    for copper_layer in board.copper_layers.values():
        for pad in copper_layer.pads:
            if not pad.outline:
                continue
            box = pad.bbox
            radius = max(box.width, box.height) / 2.0
            key = (round(pad.position.x, 6), round(pad.position.y, 6))
            pad_radius[key] = max(pad_radius.get(key, 0.0), radius)

    cylinders: list[ViaCylinder] = []
    for via in board.vias:
        key = (round(via.x, 6), round(via.y, 6))
        drill_radius = max(via.diameter, 0.0) / 2.0
        outer_radius = pad_radius.get(key, drill_radius)
        zmin, zmax = stackup.zmin, stackup.zmax
        spans = [
            span
            for name in (via.from_layer, via.to_layer)
            if name is not None and (span := stackup.z_span(name)) is not None
        ]
        if spans:
            zmin = min(span[0] for span in spans)
            zmax = max(span[1] for span in spans)
        cylinders.append(
            ViaCylinder(
                x=via.x,
                y=via.y,
                radius=outer_radius,
                drill_radius=drill_radius,
                zmin=zmin,
                zmax=zmax,
                net=via.net,
                plated=via.plated,
            )
        )
    return cylinders


__all__ = [
    "DEFAULT_MAX_STEP_DEG",
    "DEFAULT_SAGITTA",
    "PointXY",
    "PolygonShape",
    "Polyline",
    "ViaCylinder",
    "arc_polyline",
    "board_outline",
    "feature_polyline",
    "line_polyline",
    "net_anchor_points",
    "pad_polygon",
    "point_xy",
    "points_xy",
    "polyline_length",
    "polylines_for_net",
    "surface_polygons",
    "trace_polylines",
    "via_cylinders",
    "z_center_for_layer",
    "z_span_for_layer",
]
