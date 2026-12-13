"""Normalized, exporter-agnostic board data model for ODB++ ingestion.

This module is the *single interface* between the ODB++ reader and all downstream
packages (``openemc.board``, ``openemc.em``, ``openemc.viewer``, ...).  It is a
pure-stdlib module: dataclasses and simple geometry helpers only.  In particular
there is **no numpy** here, so the model can be imported cheaply and used in unit
tests without the numerical stack.

Unit policy
-----------
Everything in this module is expressed in **millimetres** (and degrees for
angles).  Conversion from the ODB++ file units happens at parse time; see
:func:`to_mm` and :func:`symbol_dim_to_mm`.  Coordinates are Cartesian with +y
up, matching ODB++.

The model is intentionally permissive: fields that an exporter did not provide
are ``None`` / empty rather than being invented.  Consumers should use the
derived helpers (:meth:`Board.bounds`, :meth:`CopperLayer.bbox`, ...) which cope
with missing geometry.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise
from typing import Any

# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

INCH_IN_MM = 25.4

#: Scale factors from an ODB++ ``UNITS=`` value to millimetres.
_UNIT_TO_MM: dict[str, float] = {
    "MM": 1.0,
    "MILLIMETER": 1.0,
    "MILLIMETRE": 1.0,
    "MICRON": 0.001,
    "UM": 0.001,
    "INCH": INCH_IN_MM,
    "IN": INCH_IN_MM,
    "MIL": 0.0254,
    "THOU": 0.0254,
}

DEFAULT_UNITS = "MM"


def normalize_units(units: str | None) -> str:
    """Return a canonical unit name (``"MM"`` or ``"INCH"``).

    ODB++ only officially uses ``MM`` and ``INCH``; a few exporters emit
    ``MILS``/``MICRON`` in attribute files.  Unknown values fall back to the
    ODB++ default of imperial units (per the specification), but ``None`` is
    treated as millimetres because that is the most common modern dialect and
    our fallback when the caller has no better idea.
    """

    if not units:
        return DEFAULT_UNITS
    value = units.strip().upper()
    if value in ("MM", "MILLIMETER", "MILLIMETRE"):
        return "MM"
    if value in ("INCH", "IN", "MIL", "MILS", "THOU"):
        return "INCH"
    if value in ("MICRON", "MICRONS", "UM", "µM"):
        return "MICRON"
    return DEFAULT_UNITS


def unit_scale(units: str | None) -> float:
    """Millimetres per one coordinate unit of *units*."""

    return _UNIT_TO_MM.get(normalize_units(units), 1.0)


def to_mm(value: float, units: str | None) -> float:
    """Convert a coordinate/length expressed in *units* to millimetres."""

    return float(value) * unit_scale(units)


def symbol_dim_to_mm(value: float, units: str | None, explicit: str | None = None) -> float:
    """Convert a dimension from an ODB++ symbol *name* to millimetres.

    Standard symbol names carry bare numbers in thousandths of the file unit
    (``r120`` in a millimetre file is 0.120 mm; the same name in an inch file is
    0.120 mil = 0.003048 mm).  A trailing ``I``/``M`` on the ``$`` definition
    overrides the file unit: ``rect3x5 I`` is 3 x 5 mil while
    ``rect20x60 M`` is 20 x 60 microns, regardless of the file units.

    ``explicit`` is the optional symbol unit marker (``"I"`` or ``"M"``).
    """

    if explicit:
        marker = explicit.strip().upper()
        if marker == "I":
            return float(value) * 0.001 * INCH_IN_MM
        if marker == "M":
            return float(value) * 0.001
    return float(value) * 0.001 * unit_scale(units)


def fix_none(value: str | None) -> str | None:
    """ODB++ writes empty fields as empty strings; normalize them to ``None``."""

    if value is None:
        return None
    value = value.strip()
    return value or None


# ---------------------------------------------------------------------------
# Basic geometry
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class Point:
    """A 2D point in millimetres (+y up)."""

    x: float
    y: float

    def __add__(self, other: Point) -> Point:
        return Point(self.x + other.x, self.y + other.y)

    def __sub__(self, other: Point) -> Point:
        return Point(self.x - other.x, self.y - other.y)

    def __mul__(self, factor: float) -> Point:
        return Point(self.x * factor, self.y * factor)

    __rmul__ = __mul__

    def distance_to(self, other: Point) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)

    def rotated(self, angle_deg: float, origin: Point | None = None) -> Point:
        """Rotate **counter-clockwise** by *angle_deg* around *origin*.

        ODB++ pad/text rotations are defined clockwise; callers that consume the
        format apply ``-rotation`` (or use :meth:`rotated_clockwise`).
        """

        origin = origin or Point(0.0, 0.0)
        rad = math.radians(angle_deg)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        dx, dy = self.x - origin.x, self.y - origin.y
        return Point(origin.x + dx * cos_a - dy * sin_a, origin.y + dx * sin_a + dy * cos_a)

    def rotated_clockwise(self, angle_deg: float, origin: Point | None = None) -> Point:
        """Rotate clockwise by *angle_deg* (the ODB++ rotation convention)."""

        return self.rotated(-angle_deg, origin)

    def mirrored_x(self, axis_y: float = 0.0) -> Point:
        """Mirror across a horizontal axis (ODB++ "mirror in x-axis")."""

        return Point(self.x, 2.0 * axis_y - self.y)

    def as_tuple(self) -> tuple[float, float]:
        return (self.x, self.y)


@dataclass(frozen=True)
class BBox:
    """Axis-aligned bounding box in millimetres."""

    xmin: float
    ymin: float
    xmax: float
    ymax: float

    @classmethod
    def from_points(cls, points: Iterable[Point]) -> BBox:
        iterator = iter(points)
        try:
            first = next(iterator)
        except StopIteration:
            return cls.empty()
        xmin = xmax = first.x
        ymin = ymax = first.y
        for point in iterator:
            xmin = min(xmin, point.x)
            xmax = max(xmax, point.x)
            ymin = min(ymin, point.y)
            ymax = max(ymax, point.y)
        return cls(xmin, ymin, xmax, ymax)

    @classmethod
    def empty(cls) -> BBox:
        return cls(math.inf, math.inf, -math.inf, -math.inf)

    def is_empty(self) -> bool:
        return self.xmax < self.xmin or self.ymax < self.ymin

    def union(self, other: BBox | None) -> BBox:
        if other is None or other.is_empty():
            return self
        if self.is_empty():
            return other
        return BBox(
            min(self.xmin, other.xmin),
            min(self.ymin, other.ymin),
            max(self.xmax, other.xmax),
            max(self.ymax, other.ymax),
        )

    @property
    def width(self) -> float:
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        return self.ymax - self.ymin

    @property
    def center(self) -> Point:
        return Point((self.xmin + self.xmax) / 2.0, (self.ymin + self.ymax) / 2.0)

    def contains(self, point: Point) -> bool:
        return self.xmin <= point.x <= self.xmax and self.ymin <= point.y <= self.ymax

    def expanded(self, margin: float) -> BBox:
        return BBox(self.xmin - margin, self.ymin - margin, self.xmax + margin, self.ymax + margin)


@dataclass(frozen=True)
class Polygon:
    """A closed polygon stored without a duplicated closing vertex."""

    points: tuple[Point, ...]
    is_hole: bool = False

    def __post_init__(self) -> None:
        if len(self.points) > 1 and self.points[0] == self.points[-1]:
            object.__setattr__(self, "points", self.points[:-1])

    def __len__(self) -> int:
        return len(self.points)

    def __iter__(self) -> Iterator[Point]:
        return iter(self.points)

    @property
    def signed_area(self) -> float:
        """Shoelace area; positive for counter-clockwise winding."""

        if len(self.points) < 3:
            return 0.0
        total = 0.0
        for a, b in pairwise(self.points):
            total += a.x * b.y - b.x * a.y
        last, first = self.points[-1], self.points[0]
        total += last.x * first.y - first.x * last.y
        return total / 2.0

    @property
    def area(self) -> float:
        return abs(self.signed_area)

    @property
    def bbox(self) -> BBox:
        return BBox.from_points(self.points)

    def reversed(self) -> Polygon:
        return Polygon(tuple(reversed(self.points)), is_hole=self.is_hole)

    def closed_points(self) -> tuple[Point, ...]:
        if not self.points:
            return ()
        return self.points + (self.points[0],)


# ---------------------------------------------------------------------------
# Contours (ODB++ supports arcs inside outlines/surfaces)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LineSegment:

    """Straight segment from the previous contour point to :attr:`end`."""

    end: Point


@dataclass(frozen=True)
class ArcSegment:
    """Circular arc from the previous contour point to :attr:`end`.

    ``center`` and ``clockwise`` follow the ODB++ ``OC`` record.  ODB++ treats
    an arc whose start and end points coincide as a full 360 degree arc.
    """

    end: Point
    center: Point
    clockwise: bool = False


ContourSegment = LineSegment | ArcSegment


def _arc_sweep(start: Point, seg: ArcSegment) -> tuple[float, float]:
    """Return ``(start_angle, sweep_radians)`` for an arc segment."""

    cx, cy = seg.center.x, seg.center.y
    a0 = math.atan2(start.y - cy, start.x - cx)
    a1 = math.atan2(seg.end.y - cy, seg.end.x - cx)
    coincidence = start.distance_to(seg.end)
    radius = max(start.distance_to(seg.center), seg.end.distance_to(seg.center), 1e-12)
    if coincidence <= max(1e-9, radius * 1e-7):
        sweep = -2.0 * math.pi if seg.clockwise else 2.0 * math.pi
        return a0, sweep
    if seg.clockwise:
        delta = a0 - a1
        while delta <= 0.0:
            delta += 2.0 * math.pi
        return a0, -delta
    delta = a1 - a0
    while delta <= 0.0:
        delta += 2.0 * math.pi
    return a0, delta


#: Tolerance for "same point" comparisons, in millimetres (1 nanometre).
_POINT_EPS = 1e-9


def _points_equal(a: Point, b: Point) -> bool:
    return abs(a.x - b.x) <= _POINT_EPS and abs(a.y - b.y) <= _POINT_EPS


def _drop_zero_length_segments(
    start: Point, segments: list[ContourSegment]
) -> list[ContourSegment]:
    """Remove segments that do not move away from their predecessor's end.

    Some exporters emit zero-length segments (e.g. an ``OS`` contour point
    that repeats the ``OB`` start point). They carry no geometry and only
    produce duplicate vertices downstream.
    """

    kept: list[ContourSegment] = []
    current = start
    for segment in segments:
        if _points_equal(current, segment.end):
            continue
        kept.append(segment)
        current = segment.end
    return kept


@dataclass
class Contour:
    """A closed ODB++ contour made of line and arc segments.

    The contour owns an explicit start point; each segment's start point is the
    end of the preceding segment (or the contour start for the first one).
    """

    start: Point
    segments: list[ContourSegment] = field(default_factory=list)
    is_hole: bool = False

    def __post_init__(self) -> None:
        self.segments = _drop_zero_length_segments(self.start, self.segments)

    def points(self) -> tuple[Point, ...]:
        result = [self.start]
        result.extend(segment.end for segment in self.segments)
        return tuple(result)

    def flatten(self, max_step_deg: float = 10.0) -> Polygon:
        """Approximate arcs and return a closed :class:`Polygon`.

        A step of 10 degrees is a good compromise for rendering and meshing; a
        finer value (2-5 degrees) can be requested for manufacturing checks.
        """

        if max_step_deg <= 0.0:
            max_step_deg = 10.0
        step_rad = math.radians(max_step_deg)
        points: list[Point] = [self.start]
        previous = self.start
        for segment in self.segments:
            if isinstance(segment, ArcSegment):
                radius = max(previous.distance_to(segment.center), 1e-12)
                a0, sweep = _arc_sweep(previous, segment)
                count = max(1, math.ceil(abs(sweep) / step_rad))
                for index in range(1, count):
                    angle = a0 + sweep * index / count
                    points.append(
                        Point(
                            segment.center.x + radius * math.cos(angle),
                            segment.center.y + radius * math.sin(angle),
                        )
                    )
                points.append(segment.end)
            else:
                points.append(segment.end)
            previous = segment.end
        return Polygon(tuple(points), is_hole=self.is_hole)


@dataclass
class Outline:
    """Board/step outline: one or more islands plus optional holes."""

    contours: list[Contour] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.contours)

    def to_polygons(self, max_step_deg: float = 10.0) -> list[Polygon]:
        return [contour.flatten(max_step_deg) for contour in self.contours]

    @property
    def polygons(self) -> list[Polygon]:
        return self.to_polygons()

    @property
    def islands(self) -> list[Contour]:
        return [contour for contour in self.contours if not contour.is_hole]

    @property
    def holes(self) -> list[Contour]:
        return [contour for contour in self.contours if contour.is_hole]

    @property
    def outer(self) -> Contour | None:
        islands = self.islands
        if islands:
            return max(islands, key=lambda contour: Polygon(contour.points()).area)
        return self.contours[0] if self.contours else None

    @property
    def bbox(self) -> BBox:
        box = BBox.empty()
        for polygon in self.to_polygons():
            box = box.union(polygon.bbox)
        return box

    @property
    def area(self) -> float:
        islands = sum(polygon.area for polygon in self.to_polygons() if not polygon.is_hole)
        holes = sum(polygon.area for polygon in self.to_polygons() if polygon.is_hole)
        return islands - holes


# ---------------------------------------------------------------------------
# Enumerations / layer metadata
# ---------------------------------------------------------------------------


class Polarity(str, Enum):
    """Feature/layer polarity."""

    POSITIVE = "P"
    NEGATIVE = "N"

    @classmethod
    def parse(cls, value: str | None) -> Polarity:
        if value and value.strip().upper().startswith("N"):
            return cls.NEGATIVE
        return cls.POSITIVE

    @property
    def sign(self) -> int:
        return 1 if self is Polarity.POSITIVE else -1


class LayerType(str, Enum):
    """Normalized ODB++ layer types."""

    SIGNAL = "signal"
    PLANE = "plane"
    MIXED = "mixed"
    DIELECTRIC = "dielectric"
    SOLDER_MASK = "solder_mask"
    SOLDER_PASTE = "solder_paste"
    SILK_SCREEN = "silk_screen"
    DRILL = "drill"
    ROUT = "rout"
    DOCUMENT = "document"
    COMPONENT = "component"
    MASK = "mask"
    CONDUCTIVE_PASTE = "conductive_paste"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: str | None) -> LayerType:
        text = (value or "").strip().upper()
        mapping = {
            "SIGNAL": cls.SIGNAL,
            "SIGNAL_FLEX": cls.SIGNAL,
            "POWER_GROUND": cls.PLANE,
            "PLANE": cls.PLANE,
            "PG_FLEX": cls.PLANE,
            "MIXED": cls.MIXED,
            "MIXED_FLEX": cls.MIXED,
            "DIELECTRIC": cls.DIELECTRIC,
            "SOLDER_MASK": cls.SOLDER_MASK,
            "SOLDERMASK": cls.SOLDER_MASK,
            "SOLDER_PASTE": cls.SOLDER_PASTE,
            "SOLDERPASTE": cls.SOLDER_PASTE,
            "SILK_SCREEN": cls.SILK_SCREEN,
            "SILKSCREEN": cls.SILK_SCREEN,
            "DRILL": cls.DRILL,
            "ROUT": cls.ROUT,
            "DOCUMENT": cls.DOCUMENT,
            "COMPONENT": cls.COMPONENT,
            "MASK": cls.MASK,
            "CONDUCTIVE_PASTE": cls.CONDUCTIVE_PASTE,
        }
        return mapping.get(text, cls.UNKNOWN)

    @property
    def is_copper(self) -> bool:
        return self in (LayerType.SIGNAL, LayerType.PLANE, LayerType.MIXED)


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


@dataclass
class LineFeature:
    """A straight ODB++ ``L`` feature.

    ``width`` is the line width in millimetres (diameter of the round symbol
    referenced by the feature; ``0.0`` for zero-width lines).
    """

    start: Point
    end: Point
    width: float
    polarity: Polarity = Polarity.POSITIVE
    symbol: str = ""
    dcode: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None

    @property
    def length(self) -> float:
        return self.start.distance_to(self.end)

    @property
    def bbox(self) -> BBox:
        half = self.width / 2.0
        return BBox.from_points((self.start, self.end)).expanded(half)


@dataclass
class ArcFeature:
    """A circular arc feature (ODB++ ``A``), such as a curved trace."""

    start: Point
    end: Point
    center: Point
    width: float
    clockwise: bool = False
    polarity: Polarity = Polarity.POSITIVE
    symbol: str = ""
    dcode: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None

    @property
    def radius(self) -> float:
        return self.start.distance_to(self.center)

    @property
    def bbox(self) -> BBox:
        return BBox.from_points((self.start, self.end, self.center)).expanded(
            self.radius + self.width / 2.0
        )


@dataclass
class PadFeature:
    """A pad (ODB++ ``P``).

    ``outline`` contains the already-transformed (translated, rotated, mirrored)
    outer polygon in absolute millimetres.  ``holes`` holds any see-through
    contours of the symbol.  The geometry is also retained in local form via
    ``symbol`` for callers that need the untransformed shape.
    """

    position: Point
    symbol: str
    outline: tuple[Point, ...] = ()
    holes: tuple[tuple[Point, ...], ...] = ()
    rotation: float = 0.0
    mirrored: bool = False
    polarity: Polarity = Polarity.POSITIVE
    dcode: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None
    fallback: bool = False

    @property
    def bbox(self) -> BBox:
        if self.outline:
            return BBox.from_points(self.outline)
        return BBox.from_points((self.position,))

    @property
    def size(self) -> tuple[float, float]:
        box = BBox.from_points(self.outline)
        return (box.width, box.height)


@dataclass
class SurfaceFeature:
    """A filled polygon/surface (ODB++ ``S``), including holes."""

    contours: list[Contour] = field(default_factory=list)
    polarity: Polarity = Polarity.POSITIVE
    dcode: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None

    def polygons(self, max_step_deg: float = 10.0) -> list[Polygon]:
        return [contour.flatten(max_step_deg) for contour in self.contours]

    @property
    def bbox(self) -> BBox:
        box = BBox.empty()
        for polygon in self.polygons():
            box = box.union(polygon.bbox)
        return box


@dataclass
class TextFeature:
    """A text or barcode feature.  Text is retained but not turned into geometry."""

    position: Point
    text: str
    font: str = "standard"
    height: float = 0.0
    width: float = 0.0
    rotation: float = 0.0
    mirrored: bool = False
    polarity: Polarity = Polarity.POSITIVE
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None
    kind: str = "text"  # "text" or "barcode"


@dataclass
class SlotFeature:
    """A routed/drilled slot (``SL`` or a zero-width line on a drill layer)."""

    start: Point
    end: Point
    width: float
    polarity: Polarity = Polarity.POSITIVE
    dcode: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None


Feature = LineFeature | ArcFeature | PadFeature | SurfaceFeature | TextFeature | SlotFeature


def feature_bbox(feature: Feature) -> BBox:
    """Bounding box of any feature (text/zero-size features return a point box)."""

    if isinstance(feature, (LineFeature, ArcFeature, PadFeature, SurfaceFeature, SlotFeature)):
        return feature.bbox
    return BBox.from_points((feature.position,))


# ---------------------------------------------------------------------------
# Vias, nets, components
# ---------------------------------------------------------------------------


@dataclass
class Via:
    """A plated/non-plated hole derived from an ODB++ drill layer."""

    x: float
    y: float
    diameter: float = 0.0
    from_layer: str | None = None
    to_layer: str | None = None
    plated: bool = True
    tool: int | None = None
    net: str | None = None
    drill_layer: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def position(self) -> Point:
        return Point(self.x, self.y)


@dataclass
class NetPoint:
    """One point of a cadnet/refnet netlist."""

    x: float
    y: float
    radius: float = 0.0
    side: str = "B"
    end_point: bool = True
    exposure: str = "e"
    via: bool = False
    fiducial: bool = False
    test_point: bool = False
    layer_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def position(self) -> Point:
        return Point(self.x, self.y)


@dataclass
class NetPin:
    """A component pin attached to a net (from a ``TOP`` toeprint record)."""

    refdes: str
    pin: str
    x: float
    y: float
    net_index: int | None = None

    @property
    def position(self) -> Point:
        return Point(self.x, self.y)

    @property
    def name(self) -> str:
        return f"{self.refdes}-{self.pin}"


@dataclass
class Net:
    """An electrical net and its geometry/connectivity."""

    index: int
    name: str
    points: list[NetPoint] = field(default_factory=list)
    pins: list[NetPin] = field(default_factory=list)
    fromtos: list[tuple[str, str]] = field(default_factory=list)

    @property
    def is_none(self) -> bool:
        return self.name.strip().upper() in ("$NONE$", "NONE", "") or self.name.strip() == ""

    @property
    def pin_names(self) -> list[str]:
        return [pin.name for pin in self.pins]


@dataclass
class ComponentPin:
    """Pin of a component as defined by a ``TOP`` toeprint record."""

    number: str
    x: float
    y: float
    rotation: float = 0.0
    mirrored: bool = False
    net_index: int | None = None
    subnet: int | None = None
    name: str = ""

    @property
    def position(self) -> Point:
        return Point(self.x, self.y)


@dataclass
class Component:
    """A placed component (``CMP``) with properties, BOM data and pins."""

    refdes: str
    part: str = ""
    package: str = ""
    package_index: int | None = None
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    mirrored: bool = False
    side: str = "unknown"  # top / bottom / unknown
    pins: list[ComponentPin] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)
    attributes: dict[str, Any] = field(default_factory=dict)
    bom: dict[str, str] = field(default_factory=dict)
    package_bounds: BBox | None = None
    layer: str | None = None

    @property
    def position(self) -> Point:
        return Point(self.x, self.y)


# ---------------------------------------------------------------------------
# Layers and board
# ---------------------------------------------------------------------------


@dataclass
class Layer:
    """A row of the ODB++ matrix, normalized to millimetres."""

    name: str
    row: int = 0
    type: LayerType = LayerType.UNKNOWN
    raw_type: str = ""
    context: str = "BOARD"
    polarity: Polarity = Polarity.POSITIVE
    thickness: float | None = None  # millimetres; None when the exporter omitted it
    material: str | None = None
    dielectric_constant: float | None = None
    loss_tangent: float | None = None
    dielectric_type: str | None = None
    dielectric_name: str | None = None
    color: str | None = None
    add_type: str | None = None
    form: str | None = None
    start_name: str | None = None
    end_name: str | None = None
    old_name: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    uid: str | None = None

    @property
    def is_copper(self) -> bool:
        return self.type.is_copper

    @property
    def is_drill(self) -> bool:
        return self.type is LayerType.DRILL

    @property
    def is_dielectric(self) -> bool:
        return self.type is LayerType.DIELECTRIC


@dataclass
class CopperLayer:
    """Parsed features for one conductive (signal/plane/mixed) layer."""

    name: str
    features: list[Feature] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    polarity: Polarity = Polarity.POSITIVE

    def __iter__(self) -> Iterator[Feature]:
        return iter(self.features)

    def __len__(self) -> int:
        return len(self.features)

    @property
    def bbox(self) -> BBox:
        box = BBox.empty()
        for feature in self.features:
            box = box.union(feature_bbox(feature))
        return box

    @property
    def pads(self) -> list[PadFeature]:
        return [feature for feature in self.features if isinstance(feature, PadFeature)]

    @property
    def lines(self) -> list[LineFeature]:
        return [feature for feature in self.features if isinstance(feature, LineFeature)]

    @property
    def arcs(self) -> list[ArcFeature]:
        return [feature for feature in self.features if isinstance(feature, ArcFeature)]

    @property
    def surfaces(self) -> list[SurfaceFeature]:
        return [feature for feature in self.features if isinstance(feature, SurfaceFeature)]


@dataclass
class Matrix:
    """Parsed ``matrix/matrix`` file: step columns and layer rows."""

    steps: list[str] = field(default_factory=list)
    layers: list[Layer] = field(default_factory=list)
    units: str = DEFAULT_UNITS

    @property
    def board_layers(self) -> list[Layer]:
        return [layer for layer in self.layers if layer.context.upper() == "BOARD"]

    @property
    def misc_layers(self) -> list[Layer]:
        return [layer for layer in self.layers if layer.context.upper() != "BOARD"]

    def __iter__(self) -> Iterator[Layer]:
        return iter(self.layers)

    def __len__(self) -> int:
        return len(self.layers)


@dataclass
class Board:
    """The normalized board handed to every downstream package.

    All lengths are millimetres.  ``stackup`` contains the physical
    (``CONTEXT=BOARD``) matrix rows in top-to-bottom order; ``misc_layers``
    holds documentation/test layers.  ``copper_layers`` maps layer names to
    parsed copper features (signal, plane and mixed layers only).
    """

    name: str = ""
    source: str = ""
    step: str = ""
    step_directory: str = ""
    units: str = "mm"
    odb_version: str | None = None
    outline: Outline | None = None
    stackup: list[Layer] = field(default_factory=list)
    misc_layers: list[Layer] = field(default_factory=list)
    copper_layers: dict[str, CopperLayer] = field(default_factory=dict)
    vias: list[Via] = field(default_factory=list)
    slots: list[SlotFeature] = field(default_factory=list)
    nets: list[Net] = field(default_factory=list)
    components: list[Component] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)

    # -- lookups ---------------------------------------------------------
    @property
    def layers(self) -> list[Layer]:
        """Physical stackup layers (alias for :attr:`stackup`)."""

        return self.stackup

    def layer(self, name: str) -> Layer | None:
        wanted = name.casefold()
        for layer in (*self.stackup, *self.misc_layers):
            if layer.name.casefold() == wanted:
                return layer
        return None

    def copper_layer(self, name: str) -> CopperLayer | None:
        wanted = name.casefold()
        for key, layer in self.copper_layers.items():
            if key.casefold() == wanted:
                return layer
        return None

    def net(self, name: str) -> Net | None:
        wanted = name.casefold()
        for net in self.nets:
            if net.name.casefold() == wanted:
                return net
        return None

    def component(self, refdes: str) -> Component | None:
        wanted = refdes.casefold()
        for component in self.components:
            if component.refdes.casefold() == wanted:
                return component
        return None

    # -- geometry --------------------------------------------------------
    @property
    def copper(self) -> list[CopperLayer]:
        return list(self.copper_layers.values())

    @property
    def fromtos(self) -> list[tuple[str, str]]:
        return [pair for net in self.nets for pair in net.fromtos]

    @property
    def bounds(self) -> BBox:
        """Board bounding box: outline if present, else copper extents."""

        if self.outline is not None and self.outline.contours:
            box = self.outline.bbox
            if not box.is_empty():
                return box
        box = BBox.empty()
        for copper_layer in self.copper_layers.values():
            box = box.union(copper_layer.bbox)
        return box

    @property
    def board_thickness(self) -> float:
        """Sum of known physical layer thicknesses in millimetres (0 if unknown).

        Non-physical rows (drill, component, documentation layers) are
        excluded: including a DRILL row would double-count the core if an
        exporter ever attached a thickness to it.
        """

        return sum(
            layer.thickness
            for layer in self.stackup
            if layer.thickness and not layer.is_drill
        )

    @property
    def has_thickness_data(self) -> bool:
        return any(layer.thickness and not layer.is_drill for layer in self.stackup)

    def iter_features(self) -> Iterator[tuple[str, Feature]]:
        for name, copper_layer in self.copper_layers.items():
            for feature in copper_layer.features:
                yield name, feature

    def add_warning(self, message: str) -> None:
        self.warnings.append(message)
