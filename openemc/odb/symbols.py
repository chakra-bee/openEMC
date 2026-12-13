"""Resolve ODB++ symbol names into concrete outline polygons.

Two kinds of symbols exist:

* **Standard symbols** are parametric and encoded entirely in the name
  (``r200``, ``rect120x60``, ``oval210x170``, ``oct100x100x30`` ...).  The bare
  numbers are in thousandths of the active unit: in a millimetre features file
  ``r250`` is a 0.25 mm circle, in an inch file it is 0.25 mil.  A trailing
  ``I``/``M`` in the symbol table entry overrides the file unit with
  imperial/metric respectively (``rect3x5 I`` = 3 x 5 mil).
* **User-defined symbols** live in ``<job>/symbols/<name>/features``.  The
  reader supplies a loader callback; this module only knows how to invoke it.

All returned coordinates are millimetres, local to the symbol origin.  Standard
symbols are centred on (0, 0); user symbols keep their own origin (ODB++ defines
the insertion point at 0,0).

ODB++ only prescribes exact geometry for a subset of the names; where a symbol
contains internal structure that is irrelevant for a copper pad (thermal spokes,
for instance) we return the outer envelope and document the approximation.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from .model import BBox, Point, symbol_dim_to_mm

UserSymbolLoader = Callable[[str], "SymbolShape | None"]


@dataclass(frozen=True)
class SymbolShape:
    """A resolved symbol: one outer contour plus optional see-through holes."""

    name: str
    contours: tuple[tuple[Point, ...], ...] = ()
    hole_flags: tuple[bool, ...] = ()
    approximated: bool = False

    def __post_init__(self) -> None:
        if not self.hole_flags:
            object.__setattr__(self, "hole_flags", tuple(False for _ in self.contours))

    @property
    def outer(self) -> tuple[Point, ...]:
        islands = [
            contour
            for contour, is_hole in zip(self.contours, self.hole_flags)
            if not is_hole and len(contour) >= 3
        ]
        if not islands:
            return self.contours[0] if self.contours else ()
        return max(islands, key=lambda contour: abs(_shoelace(contour)))

    @property
    def holes(self) -> tuple[tuple[Point, ...], ...]:
        return tuple(contour for contour, is_hole in zip(self.contours, self.hole_flags) if is_hole)

    @property
    def bbox(self) -> BBox:
        return BBox.from_points(self.outer)

    @property
    def width(self) -> float:
        return self.bbox.width

    @property
    def height(self) -> float:
        return self.bbox.height

    def transformed(
        self,
        position: Point,
        rotation: float = 0.0,
        mirrored: bool = False,
        resize: float = 0.0,
    ) -> tuple[tuple[Point, ...], tuple[tuple[Point, ...], ...]]:
        """Place the symbol on the board.

        Order of operations follows ODB++: optional resize (additive margin in
        mm), then clockwise rotation, then mirror in the x-axis, then
        translation.
        """

        box = self.bbox
        scale_x = scale_y = 1.0
        if resize and box.width > 1e-12 and box.height > 1e-12:
            scale_x = (box.width + 2.0 * resize) / box.width
            scale_y = (box.height + 2.0 * resize) / box.height

        def move(point: Point) -> Point:
            placed = Point(point.x * scale_x, point.y * scale_y)
            placed = placed.rotated_clockwise(rotation)
            if mirrored:
                placed = placed.mirrored_x()
            return placed + position

        adjusted = tuple(tuple(move(point) for point in contour) for contour in self.contours)
        outer_index = 0
        best_area = -1.0
        for index, (contour, is_hole) in enumerate(zip(adjusted, self.hole_flags)):
            if not is_hole and len(contour) >= 3:
                area = abs(_shoelace(contour))
                if area > best_area:
                    best_area = area
                    outer_index = index
        outer = adjusted[outer_index] if adjusted else ()
        holes = tuple(contour for contour, is_hole in zip(adjusted, self.hole_flags) if is_hole)
        return outer, holes


# ---------------------------------------------------------------------------
# Low-level polygon builders
# ---------------------------------------------------------------------------


def _dedupe(points: list[Point], eps: float = 1e-12) -> tuple[Point, ...]:
    result: list[Point] = []
    for point in points:
        if not result or result[-1].distance_to(point) > eps:
            result.append(point)
    if len(result) > 1 and result[0].distance_to(result[-1]) <= eps:
        result.pop()
    return tuple(result)


def _shoelace(points: tuple[Point, ...]) -> float:
    if len(points) < 3:
        return 0.0
    total = 0.0
    for index, a in enumerate(points):
        b = points[(index + 1) % len(points)]
        total += a.x * b.y - b.x * a.y
    return total / 2.0


def _arc(center: Point, radius: float, start_deg: float, end_deg: float, steps: int) -> list[Point]:
    points: list[Point] = []
    for index in range(steps + 1):
        angle = math.radians(start_deg + (end_deg - start_deg) * index / steps)
        points.append(
            Point(center.x + radius * math.cos(angle), center.y + radius * math.sin(angle))
        )
    return points


def _circle(diameter: float, steps: int = 40) -> tuple[Point, ...]:
    radius = diameter / 2.0
    return _dedupe(_arc(Point(0.0, 0.0), radius, 0.0, 360.0, steps))


def _ellipse(width: float, height: float, steps: int = 48) -> tuple[Point, ...]:
    points = []
    for index in range(steps):
        angle = 2.0 * math.pi * index / steps
        points.append(Point(width / 2.0 * math.cos(angle), height / 2.0 * math.sin(angle)))
    return _dedupe(points)


def _rect(width: float, height: float) -> tuple[Point, ...]:
    hw, hh = width / 2.0, height / 2.0
    return (Point(-hw, -hh), Point(hw, -hh), Point(hw, hh), Point(-hw, hh))


def _rounded_rect(
    width: float,
    height: float,
    radius: float,
    corners: set[int] | None = None,
    chamfer: bool = False,
) -> tuple[Point, ...]:
    """Build a rectangle with rounded or chamfered corners.

    Corner numbering follows ODB++: 1 = top-right, 2 = top-left, 3 =
    bottom-left, 4 = bottom-right (counter-clockwise).  ``None``/empty means
    all corners.
    """

    hw, hh = width / 2.0, height / 2.0
    radius = max(0.0, min(radius, hw, hh))
    corners = corners or {1, 2, 3, 4}
    if radius <= 0.0:
        return _rect(width, height)

    if chamfer:
        points: list[Point] = []
        # Walk counter-clockwise starting at bottom-right.
        if 4 in corners:
            points.append(Point(hw - radius, -hh))
        else:
            points.append(Point(hw, -hh))
        if 1 in corners:
            points.extend([Point(hw, hh - radius), Point(hw - radius, hh)])
        else:
            points.append(Point(hw, hh))
        if 2 in corners:
            points.extend([Point(-hw + radius, hh), Point(-hw, hh - radius)])
        else:
            points.append(Point(-hw, hh))
        if 3 in corners:
            points.extend([Point(-hw, -hh + radius), Point(-hw + radius, -hh)])
        else:
            points.append(Point(-hw, -hh))
        if 4 in corners:
            points.append(Point(hw - radius * 0.0, -hh))
        return _dedupe(points)

    points = []
    # Bottom-right
    if 4 in corners:
        points.extend(_arc(Point(hw - radius, -hh + radius), radius, -90.0, 0.0, 4))
    else:
        points.append(Point(hw, -hh))
    # Top-right
    if 1 in corners:
        points.extend(_arc(Point(hw - radius, hh - radius), radius, 0.0, 90.0, 4))
    else:
        points.append(Point(hw, hh))
    # Top-left
    if 2 in corners:
        points.extend(_arc(Point(-hw + radius, hh - radius), radius, 90.0, 180.0, 4))
    else:
        points.append(Point(-hw, hh))
    # Bottom-left
    if 3 in corners:
        points.extend(_arc(Point(-hw + radius, -hh + radius), radius, 180.0, 270.0, 4))
    else:
        points.append(Point(-hw, -hh))
    return _dedupe(points)


def _obround(width: float, height: float) -> tuple[Point, ...]:
    """Stadium/obround: rectangle capped by semicircles on the long axis."""

    if abs(width - height) < 1e-12:
        return _circle(width)
    if width > height:
        radius = height / 2.0
        half = width / 2.0 - radius
        points = [Point(-half, -radius), Point(half, -radius)]
        points.extend(_arc(Point(half, 0.0), radius, -90.0, 90.0, 12))
        points.append(Point(-half, radius))
        points.extend(_arc(Point(-half, 0.0), radius, 90.0, 270.0, 12))
        return _dedupe(points)
    radius = width / 2.0
    half = height / 2.0 - radius
    points = [Point(-radius, -half), Point(-radius, half)]
    points.extend(_arc(Point(0.0, half), radius, 180.0, 0.0, 12))
    points.append(Point(radius, -half))
    points.extend(_arc(Point(0.0, -half), radius, 0.0, -180.0, 12))
    return _dedupe(points)


def _regular_polygon(diameter: float, sides: int) -> tuple[Point, ...]:
    sides = max(3, sides)
    radius = diameter / 2.0
    return _dedupe(
        [
            Point(
                radius * math.cos(2.0 * math.pi * index / sides - math.pi / 2.0),
                radius * math.sin(2.0 * math.pi * index / sides - math.pi / 2.0),
            )
            for index in range(sides)
        ]
    )


def _octagon(width: float, height: float, corner: float | None) -> tuple[Point, ...]:
    if corner is None or corner <= 0.0:
        # Regular octagon inscribed in the bounding box: cut length per side.
        corner = min(width, height) * (1.0 - 1.0 / math.sqrt(2.0))
    hw, hh = width / 2.0, height / 2.0
    corner = max(0.0, min(corner, hw, hh))
    return _dedupe(
        [
            Point(hw - corner, -hh),
            Point(hw, -hh + corner),
            Point(hw, hh - corner),
            Point(hw - corner, hh),
            Point(-hw + corner, hh),
            Point(-hw, hh - corner),
            Point(-hw, -hh + corner),
            Point(-hw + corner, -hh),
        ]
    )


def _parse_corners(text: str | None) -> set[int] | None:
    if not text:
        return None
    digits = {int(char) for char in text if char.isdigit()}
    digits = {digit for digit in digits if 1 <= digit <= 4}
    return digits or None


# ---------------------------------------------------------------------------
# Standard symbol parsing
# ---------------------------------------------------------------------------

_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_RE_R = re.compile(rf"^r({_NUMBER})$", re.IGNORECASE)
_RE_C = re.compile(rf"^c({_NUMBER})$", re.IGNORECASE)
_RE_ROUND = re.compile(rf"^(?:round|circle|circ)({_NUMBER})$", re.IGNORECASE)
_RE_SQUARE = re.compile(rf"^(?:s|square|sq)({_NUMBER})$", re.IGNORECASE)
_RE_RECT = re.compile(
    rf"^(?:rect|rectangle)({_NUMBER})x({_NUMBER})(?:xr({_NUMBER})(x[1-4]+)?|xc({_NUMBER})(x[1-4]+)?)?$",
    re.IGNORECASE,
)
_RE_OBROUND = re.compile(
    rf"^(?:o|ob|obround|oval|stadium|oval_h)({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE
)
_RE_ELLIPSE = re.compile(rf"^(?:el|ellipse)({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE)
_RE_OCT = re.compile(
    rf"^(?:oct|octagon|octogon)({_NUMBER})(?:x({_NUMBER})(?:x({_NUMBER}))?)?$", re.IGNORECASE
)
_RE_DIAMOND = re.compile(rf"^(?:di|diamond)({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE)
_RE_TRIANGLE = re.compile(rf"^(?:tri|triangle)({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE)
_RE_HEX = re.compile(rf"^(hex_[ls]|hex)({_NUMBER})x({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE)
_RE_DONUT_R = re.compile(rf"^donut_r({_NUMBER})x({_NUMBER})$", re.IGNORECASE)
_RE_DONUT_S = re.compile(rf"^donut_s({_NUMBER})x({_NUMBER})(?:xr({_NUMBER}))?$", re.IGNORECASE)
_RE_DONUT_SR = re.compile(rf"^donut_sr({_NUMBER})x({_NUMBER})$", re.IGNORECASE)
_RE_DONUT_RC = re.compile(
    rf"^donut_rc({_NUMBER})x({_NUMBER})x({_NUMBER})(?:xr({_NUMBER}))?$", re.IGNORECASE
)
_RE_DONUT_O = re.compile(rf"^donut_o({_NUMBER})x({_NUMBER})x({_NUMBER})$", re.IGNORECASE)
_RE_THERMAL_R = re.compile(rf"^thr({_NUMBER})x({_NUMBER}).*$", re.IGNORECASE)
_RE_THERMAL_S = re.compile(rf"^(?:ths|s_ths|s_tho)({_NUMBER})x({_NUMBER}).*$", re.IGNORECASE)
_RE_HOLE = re.compile(rf"^hole({_NUMBER}).*$", re.IGNORECASE)
_RE_POLY = re.compile(rf"^(?:poly|polygon)({_NUMBER})(?:x({_NUMBER}))?$", re.IGNORECASE)


def standard_symbol(name: str, units: str, explicit: str | None = None) -> SymbolShape | None:
    """Return the shape for a standard symbol name, or ``None`` if unknown."""

    text = name.strip()
    if not text:
        return None

    def dim(value: str) -> float:
        return symbol_dim_to_mm(float(value), units, explicit)

    match = _RE_R.fullmatch(text) or _RE_C.fullmatch(text) or _RE_ROUND.fullmatch(text)
    if match:
        diameter = dim(match.group(1))
        if diameter <= 0.0:
            return SymbolShape(name=text, contours=((Point(0.0, 0.0),),))
        return SymbolShape(name=text, contours=(_circle(diameter),))

    match = _RE_SQUARE.fullmatch(text)
    if match:
        side = dim(match.group(1))
        return SymbolShape(name=text, contours=(_rect(side, side),))

    match = _RE_RECT.fullmatch(text)
    if match:
        width, height = dim(match.group(1)), dim(match.group(2))
        if match.group(3):  # rounded
            radius = dim(match.group(3))
            return SymbolShape(
                name=text,
                contours=(_rounded_rect(width, height, radius, _parse_corners(match.group(4))),),
            )
        if match.group(5):  # chamfered
            radius = dim(match.group(5))
            return SymbolShape(
                name=text,
                contours=(
                    _rounded_rect(
                        width, height, radius, _parse_corners(match.group(6)), chamfer=True
                    ),
                ),
            )
        return SymbolShape(name=text, contours=(_rect(width, height),))

    match = _RE_OBROUND.fullmatch(text)
    if match:
        width = dim(match.group(1))
        height = dim(match.group(2)) if match.group(2) else width
        return SymbolShape(name=text, contours=(_obround(width, height),))

    match = _RE_ELLIPSE.fullmatch(text)
    if match:
        width = dim(match.group(1))
        height = dim(match.group(2)) if match.group(2) else width
        return SymbolShape(name=text, contours=(_ellipse(width, height),))

    match = _RE_OCT.fullmatch(text)
    if match:
        width = dim(match.group(1))
        height = dim(match.group(2)) if match.group(2) else width
        corner = dim(match.group(3)) if match.group(3) else None
        return SymbolShape(name=text, contours=(_octagon(width, height, corner),))

    match = _RE_DIAMOND.fullmatch(text)
    if match:
        width = dim(match.group(1))
        height = dim(match.group(2)) if match.group(2) else width
        hw, hh = width / 2.0, height / 2.0
        return SymbolShape(
            name=text,
            contours=((Point(0.0, -hh), Point(hw, 0.0), Point(0.0, hh), Point(-hw, 0.0)),),
        )

    match = _RE_TRIANGLE.fullmatch(text)
    if match:
        base = dim(match.group(1))
        height = dim(match.group(2)) if match.group(2) else base
        return SymbolShape(
            name=text,
            contours=(
                (
                    Point(-base / 2.0, -height / 2.0),
                    Point(base / 2.0, -height / 2.0),
                    Point(0.0, height / 2.0),
                ),
            ),
        )

    match = _RE_HEX.fullmatch(text)
    if match:
        width, height = dim(match.group(2)), dim(match.group(3))
        if match.group(1).lower() == "hex_s":
            hw, hh = width / 2.0, height / 2.0
            points = (
                Point(0.0, -hh),
                Point(hw, -hh / 2.0),
                Point(hw, hh / 2.0),
                Point(0.0, hh),
                Point(-hw, hh / 2.0),
                Point(-hw, -hh / 2.0),
            )
        else:
            hw, hh = width / 2.0, height / 2.0
            points = (
                Point(-hw, 0.0),
                Point(-hw / 2.0, -hh),
                Point(hw / 2.0, -hh),
                Point(hw, 0.0),
                Point(hw / 2.0, hh),
                Point(-hw / 2.0, hh),
            )
        return SymbolShape(name=text, contours=(_dedupe(list(points)),))

    match = _RE_DONUT_R.fullmatch(text)
    if match:
        outer, inner = dim(match.group(1)), dim(match.group(2))
        return SymbolShape(
            name=text,
            contours=(_circle(outer), _circle(inner)),
            hole_flags=(False, True),
        )

    match = _RE_DONUT_S.fullmatch(text)
    if match:
        outer, inner = dim(match.group(1)), dim(match.group(2))
        radius = dim(match.group(3)) if match.group(3) else 0.0
        outer_points = _rounded_rect(outer, outer, radius) if radius else _rect(outer, outer)
        return SymbolShape(
            name=text,
            contours=(outer_points, _rect(inner, inner)),
            hole_flags=(False, True),
        )

    match = _RE_DONUT_SR.fullmatch(text)
    if match:
        outer, inner = dim(match.group(1)), dim(match.group(2))
        return SymbolShape(
            name=text,
            contours=(_rect(outer, outer), _circle(inner)),
            hole_flags=(False, True),
        )

    match = _RE_DONUT_RC.fullmatch(text)
    if match:
        ow, oh, line_width = dim(match.group(1)), dim(match.group(2)), dim(match.group(3))
        return SymbolShape(
            name=text,
            contours=(
                _rect(ow, oh),
                _rect(max(ow - 2.0 * line_width, 0.0), max(oh - 2.0 * line_width, 0.0)),
            ),
            hole_flags=(False, True),
            approximated=True,
        )

    match = _RE_DONUT_O.fullmatch(text)
    if match:
        ow, oh, line_width = dim(match.group(1)), dim(match.group(2)), dim(match.group(3))
        return SymbolShape(
            name=text,
            contours=(
                _obround(ow, oh),
                _obround(max(ow - 2.0 * line_width, 0.0), max(oh - 2.0 * line_width, 0.0)),
            ),
            hole_flags=(False, True),
            approximated=True,
        )

    match = _RE_THERMAL_R.fullmatch(text)
    if match:
        # Spokes/gaps do not matter for the copper envelope; keep the outer disk.
        return SymbolShape(name=text, contours=(_circle(dim(match.group(1))),), approximated=True)

    match = _RE_THERMAL_S.fullmatch(text)
    if match:
        outer = dim(match.group(1))
        return SymbolShape(name=text, contours=(_rect(outer, outer),), approximated=True)

    match = _RE_HOLE.fullmatch(text)
    if match:
        return SymbolShape(name=text, contours=(_circle(dim(match.group(1))),))

    match = _RE_POLY.fullmatch(text)
    if match:
        first = float(match.group(1))
        second = match.group(2)
        if second:
            diameter = dim(match.group(1))
            sides = max(3, int(float(second)))
        elif first.is_integer() and 3 <= int(first) <= 64:
            # ``poly<n>`` is an n-gon; no size is encoded, so use a 1 mm
            # reference diameter rather than failing the whole parse.
            diameter = 1.0
            sides = int(first)
        else:
            diameter = dim(match.group(1))
            sides = 8
        return SymbolShape(
            name=text, contours=(_regular_polygon(diameter, sides),), approximated=True
        )

    return None


def resolve_symbol(
    name: str,
    units: str,
    explicit: str | None = None,
    user_loader: UserSymbolLoader | None = None,
) -> SymbolShape | None:
    """Resolve a symbol table entry to its geometry.

    Standard symbols are handled locally; otherwise *user_loader* is called
    with the raw symbol name.  Returns ``None`` when nothing can resolve the
    name (the caller should warn and use a placeholder).
    """

    text = name.strip()
    if not text:
        return None
    shape = standard_symbol(text, units, explicit)
    if shape is not None:
        return shape
    if user_loader is not None:
        return user_loader(text)
    return None


def placeholder_shape(name: str = "<unknown>") -> SymbolShape:
    """Small square used when a symbol cannot be resolved (keeps geometry non-empty)."""

    return SymbolShape(name=name, contours=(_rect(0.1, 0.1),), approximated=True)
