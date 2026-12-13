"""Parser for ODB++ layer ``features`` files.

The features file is the geometric heart of ODB++: it contains lines, arcs,
pads, filled surfaces, text and slots.  Two dialects are common in the wild and
both are supported here:

* **ODB++ v7/legacy surfaces** – ``S P 0 <n_contours>`` followed by bare
  ``x y`` point lines.
* **ODB++ v8 surfaces** – ``S P 0`` followed by ``OB``/``OS``/``OC``/``OE`` and
  a terminating ``SE``.  This is what KiCad 9 and the official rigid-flex
  sample emit.

Coordinate values are converted to millimetres immediately.  ODB++ allows a
compact format suffix on coordinates (``12340X1000`` = 12.340 in file units);
:func:`parse_coordinate` handles that as well as plain decimal/integer values.

Symbol resolution lives in :mod:`openemc.odb.symbols`; this module only looks
up symbol table entries and applies the pad transform.  Unknown symbols are
reported through the warnings list and replaced by a small placeholder so a
single bad symbol cannot make an entire board unreadable.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import attributes as attr_mod
from .model import (
    ArcFeature,
    ArcSegment,
    Contour,
    Feature,
    LineFeature,
    LineSegment,
    Outline,
    PadFeature,
    Point,
    Polarity,
    SlotFeature,
    SurfaceFeature,
    TextFeature,
    normalize_units,
    to_mm,
    unit_scale,
)
from .symbols import (
    SymbolShape,
    UserSymbolLoader,
    placeholder_shape,
    resolve_symbol,
)

_FEATURE_KEYWORDS = {"L", "P", "A", "T", "B", "S", "SL", "SF"}
_SURFACE_KEYWORDS = {"OB", "OS", "OC", "OE", "SE"}

_COORD_SUFFIX = re.compile(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))[xX]([+-]?(?:\d+(?:\.\d*)?|\.\d+))$")


@dataclass(frozen=True)
class SymbolDef:
    """One ``$<index> <name> [I|M]`` entry from a features file."""

    index: int
    name: str
    explicit: str | None = None


@dataclass
class ParsedFeatures:
    """Result of parsing one features file."""

    units: str = "MM"
    features: list[
        LineFeature | ArcFeature | PadFeature | SurfaceFeature | TextFeature | SlotFeature
    ] = field(default_factory=list)
    symbols: dict[int, SymbolDef] = field(default_factory=dict)
    attribute_names: dict[int, str] = field(default_factory=dict)
    attribute_strings: dict[int, str] = field(default_factory=dict)
    declared_count: int | None = None
    declared_id: str | None = None
    warnings: list[str] = field(default_factory=list)

    def __iter__(self) -> Iterator[Feature]:
        return iter(self.features)

    def __len__(self) -> int:
        return len(self.features)


# ---------------------------------------------------------------------------
# Lexical helpers
# ---------------------------------------------------------------------------


def _tokens(line: str) -> list[str]:
    try:
        return shlex.split(line, comments=False, posix=True)
    except ValueError:
        # Unbalanced quotes in a malformed text record: fall back to whitespace.
        return line.split()


def is_number(text: str) -> bool:
    try:
        parse_coordinate(text, "MM")
        return True
    except ValueError:
        return False


def parse_coordinate(token: str, units: str) -> float:
    """Parse one ODB++ coordinate and return millimetres.

    Supported forms:

    * plain decimal / integer (``1.25``, ``-40``)
    * compact scaled form (``12340X1000`` = 12.34 in file units).  The value
      before ``X`` is divided by the factor after it, then multiplied by the
      unit scale.
    """

    text = token.strip().strip(",;")
    if not text:
        raise ValueError("empty coordinate")
    match = _COORD_SUFFIX.match(text)
    if match:
        value = float(match.group(1))
        factor = float(match.group(2))
        if factor == 0.0:
            raise ValueError(f"invalid coordinate scale in {token!r}")
        return value / factor * unit_scale(units)
    return to_mm(float(text), units)


def parse_length(token: str, units: str) -> float:
    """Alias for :func:`parse_coordinate` (lengths use the same syntax)."""

    return parse_coordinate(token, units)


def _coord_or_none(token: str | None, units: str) -> float | None:
    if token is None:
        return None
    try:
        return parse_coordinate(token, units)
    except ValueError:
        return None


def parse_orientation(tokens: list[str], position: int) -> tuple[float, bool, int]:
    """Parse an ODB++ orientation definition.

    Returns ``(rotation_degrees_clockwise, mirrored, next_position)``.  Legacy
    values 0-7 map to 90 degree steps plus an x-axis mirror; values 8/9 are
    followed by an arbitrary clockwise angle.
    """

    if position >= len(tokens):
        return 0.0, False, position
    token = tokens[position]
    try:
        code = int(token)
    except ValueError:
        try:
            return float(token), False, position + 1
        except ValueError:
            return 0.0, False, position

    if code in (8, 9) and position + 1 < len(tokens):
        try:
            angle = float(tokens[position + 1])
        except ValueError:
            angle = 0.0
        return angle, code == 9, position + 2
    if 0 <= code <= 7:
        return float(90 * (code % 4)), code >= 4, position + 1
    # Some exporters write a plain angle without the 8/9 prefix.
    return float(code), False, position + 1


class _WarnCollector:
    """Append each distinct warning once to keep malformed files readable."""

    def __init__(self, target: list[str] | None) -> None:
        self.target = target if target is not None else []
        self.seen: set[str] = set()

    def __call__(self, message: str) -> None:
        if message not in self.seen:
            self.seen.add(message)
            self.target.append(message)


# ---------------------------------------------------------------------------
# Symbol resolution
# ---------------------------------------------------------------------------


class _SymbolResolver:
    def __init__(
        self,
        symbols: dict[int, SymbolDef],
        units: str,
        user_loader: UserSymbolLoader | None,
        warn: _WarnCollector,
    ) -> None:
        self.symbols = symbols
        self.units = units
        self.user_loader = user_loader
        self.warn = warn
        self.cache: dict[tuple[str, str | None], SymbolShape | None] = {}

    def resolve(self, index: int) -> tuple[SymbolShape | None, bool]:
        """Return ``(shape, fallback)`` for a symbol index."""

        definition = self.symbols.get(index)
        if definition is None:
            self.warn(f"feature references undefined symbol index {index}")
            return None, True
        key = (definition.name, definition.explicit)
        if key not in self.cache:
            shape = resolve_symbol(
                definition.name,
                self.units,
                definition.explicit,
                self.user_loader,
            )
            if shape is None:
                self.warn(f"unknown symbol {definition.name!r}")
            self.cache[key] = shape
        shape = self.cache[key]
        return shape, shape is None


def _line_width(
    shape: SymbolShape | None,
    start: Point,
    end: Point,
    ups: float,
) -> float:
    """Width of a line drawn with *shape*.

    Symmetric symbols give their diameter/side.  For asymmetric symbols ODB++
    drags the symbol along the line; horizontally the height applies and
    vertically the width.  A 45 degree line is ambiguous, so we use the smaller
    dimension.
    """

    if shape is None or not shape.contours:
        return 0.0
    box = shape.bbox
    if box.width <= 0.0 and box.height <= 0.0:
        return 0.0
    dx, dy = abs(end.x - start.x), abs(end.y - start.y)
    if abs(dx - dy) <= 1e-9:
        width = min(box.width, box.height)
    elif dx > dy:
        width = box.height or box.width
    else:
        width = box.width or box.height
    if width <= 0.0:
        return 0.0
    return width + 2.0 * ups


def _symbol_width(shape: SymbolShape | None, ups: float = 0.0) -> float:
    if shape is None:
        return 0.0
    box = shape.bbox
    return max(box.width, box.height) + 2.0 * ups


# ---------------------------------------------------------------------------
# Record parsers
# ---------------------------------------------------------------------------


def _parse_line(
    data: str,
    tokens: list[str],
    units: str,
    resolver: _SymbolResolver,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> LineFeature | None:
    # L xs ys xe ye sym polarity dcode
    if len(tokens) < 7:
        warn(f"truncated line record: {data!r}")
        return None
    xs = _coord_or_none(tokens[1], units)
    ys = _coord_or_none(tokens[2], units)
    xe = _coord_or_none(tokens[3], units)
    ye = _coord_or_none(tokens[4], units)
    try:
        symbol_index = int(tokens[5])
    except ValueError:
        symbol_index = -1
    if None in (xs, ys, xe, ye):
        warn(f"invalid line coordinates: {data!r}")
        return None
    shape, _fallback = resolver.resolve(symbol_index) if symbol_index >= 0 else (None, False)
    start, end = Point(xs, ys), Point(xe, ye)
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    return LineFeature(
        start=start,
        end=end,
        width=_line_width(shape, start, end, 0.0),
        polarity=Polarity.parse(tokens[6] if len(tokens) > 6 else "P"),
        symbol=resolver.symbols.get(symbol_index).name if symbol_index in resolver.symbols else "",
        dcode=_int_or(tokens[7] if len(tokens) > 7 else None, 0),
        attributes=attrs,
        uid=uid,
    )


def _int_or(token: str | None, default: int) -> int:
    if token is None:
        return default
    try:
        return int(token)
    except ValueError:
        try:
            return int(float(token))
        except ValueError:
            return default


def _parse_pad(
    data: str,
    tokens: list[str],
    units: str,
    resolver: _SymbolResolver,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> PadFeature | None:
    # P x y <apt_def> <polarity> <dcode> <orient_def>
    if len(tokens) < 6:
        warn(f"truncated pad record: {data!r}")
        return None
    x = _coord_or_none(tokens[1], units)
    y = _coord_or_none(tokens[2], units)
    if x is None or y is None:
        warn(f"invalid pad coordinates: {data!r}")
        return None
    position = Point(x, y)
    pos = 3
    resize = 0.0
    if tokens[pos] == "-1":
        if len(tokens) < pos + 3:
            warn(f"truncated resized pad record: {data!r}")
            return None
        symbol_index = _int_or(tokens[pos + 1], -1)
        try:
            resize = float(tokens[pos + 2]) * 0.001 * unit_scale(units)
        except ValueError:
            resize = 0.0
        pos += 3
    else:
        symbol_index = _int_or(tokens[pos], -1)
        pos += 1

    polarity = Polarity.parse(tokens[pos] if pos < len(tokens) else "P")
    pos += 1
    dcode = _int_or(tokens[pos] if pos < len(tokens) else None, 0)
    pos += 1
    rotation, mirrored, _pos = parse_orientation(tokens, pos)

    shape, fallback = resolver.resolve(symbol_index) if symbol_index >= 0 else (None, True)
    if shape is None:
        shape = placeholder_shape(
            resolver.symbols[symbol_index].name if symbol_index in resolver.symbols else "<unknown>"
        )
        fallback = True
    outer, holes = shape.transformed(position, rotation, mirrored, resize)
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    return PadFeature(
        position=position,
        symbol=resolver.symbols.get(symbol_index).name if symbol_index in resolver.symbols else "",
        outline=outer,
        holes=holes,
        rotation=rotation,
        mirrored=mirrored,
        polarity=polarity,
        dcode=dcode,
        attributes=attrs,
        uid=uid,
        fallback=fallback,
    )


def _parse_arc(
    data: str,
    tokens: list[str],
    units: str,
    resolver: _SymbolResolver,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> ArcFeature | None:
    # A xs ys xe ye xc yc sym polarity dcode cw
    if len(tokens) < 9:
        warn(f"truncated arc record: {data!r}")
        return None
    values = [_coord_or_none(token, units) for token in tokens[1:7]]
    if any(value is None for value in values):
        warn(f"invalid arc coordinates: {data!r}")
        return None
    xs, ys, xe, ye, xc, yc = values  # type: ignore[misc]
    symbol_index = _int_or(tokens[7], -1)
    polarity = Polarity.parse(tokens[8] if len(tokens) > 8 else "P")
    dcode = _int_or(tokens[9] if len(tokens) > 9 else None, 0)
    clockwise = False
    if len(tokens) > 10 and tokens[10]:
        clockwise = tokens[10].strip().upper().startswith("Y")
    shape, _fallback = resolver.resolve(symbol_index) if symbol_index >= 0 else (None, False)
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    return ArcFeature(
        start=Point(xs, ys),
        end=Point(xe, ye),
        center=Point(xc, yc),
        width=_symbol_width(shape),
        clockwise=clockwise,
        polarity=polarity,
        symbol=resolver.symbols.get(symbol_index).name if symbol_index in resolver.symbols else "",
        dcode=dcode,
        attributes=attrs,
        uid=uid,
    )


def _parse_text(
    data: str,
    tokens: list[str],
    units: str,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> TextFeature | None:
    # T x y font polarity orient xsize ysize width_factor 'text' version
    if len(tokens) < 9:
        warn(f"truncated text record: {data!r}")
        return None
    x = _coord_or_none(tokens[1], units)
    y = _coord_or_none(tokens[2], units)
    if x is None or y is None:
        warn(f"invalid text coordinates: {data!r}")
        return None
    font = tokens[3]
    polarity = Polarity.parse(tokens[4])
    rotation, mirrored, pos = parse_orientation(tokens, 5)
    width = _coord_or_none(tokens[pos], units) or 0.0
    height = _coord_or_none(tokens[pos + 1], units) or 0.0
    text = tokens[pos + 3] if pos + 3 < len(tokens) else ""
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    return TextFeature(
        position=Point(x, y),
        text=text,
        font=font,
        height=height,
        width=width,
        rotation=rotation,
        mirrored=mirrored,
        polarity=polarity,
        attributes=attrs,
        uid=uid,
    )


def _parse_barcode(
    data: str,
    tokens: list[str],
    units: str,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> TextFeature | None:
    if len(tokens) < 6:
        warn(f"truncated barcode record: {data!r}")
        return None
    x = _coord_or_none(tokens[1], units)
    y = _coord_or_none(tokens[2], units)
    if x is None or y is None:
        return None
    text = tokens[-1] if tokens else ""
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    rotation, mirrored, _pos = parse_orientation(tokens, 6)
    return TextFeature(
        position=Point(x, y),
        text=text,
        font=tokens[4] if len(tokens) > 4 else "standard",
        rotation=rotation,
        mirrored=mirrored,
        polarity=Polarity.parse(tokens[5] if len(tokens) > 5 else "P"),
        attributes=attrs,
        uid=uid,
        kind="barcode",
    )


def _parse_slot(
    data: str,
    tokens: list[str],
    units: str,
    resolver: _SymbolResolver,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> SlotFeature | None:
    # The v8 SL record is not formally specified in older revisions; exporters
    # use "SL xs ys xe ye sym polarity dcode" or "SL xs ys xe ye width ...".
    if len(tokens) < 6:
        warn(f"truncated slot record: {data!r}")
        return None
    start = Point(_coord_or_none(tokens[1], units) or 0.0, _coord_or_none(tokens[2], units) or 0.0)
    end = Point(_coord_or_none(tokens[3], units) or 0.0, _coord_or_none(tokens[4], units) or 0.0)
    width = 0.0
    pos = 5
    try:
        symbol_index = int(tokens[pos])
    except ValueError:
        symbol_index = -1
    if symbol_index >= 0 and symbol_index in resolver.symbols:
        shape, _fallback = resolver.resolve(symbol_index)
        width = _symbol_width(shape)
        pos += 1
    else:
        try:
            width = parse_coordinate(tokens[pos], units)
            pos += 1
        except ValueError:
            width = 0.0
    polarity = (
        Polarity.parse(tokens[pos])
        if pos < len(tokens) and tokens[pos].upper() in ("P", "N")
        else Polarity.POSITIVE
    )
    if pos < len(tokens) and tokens[pos].upper() in ("P", "N"):
        pos += 1
    dcode = _int_or(tokens[pos] if pos < len(tokens) else None, 0)
    attrs, uid = attr_mod.parse_feature_attributes(data, names, strings)
    return SlotFeature(
        start=start,
        end=end,
        width=width,
        polarity=polarity,
        dcode=dcode,
        attributes=attrs,
        uid=uid,
    )


# ---------------------------------------------------------------------------
# Surfaces
# ---------------------------------------------------------------------------


def _legacy_contour(point_list: list[Point]) -> Contour:
    start = point_list[0]
    segments: list[LineSegment] = [LineSegment(point) for point in point_list[1:]]
    return Contour(start=start, segments=segments)


def _is_record_line(line: str) -> bool:
    if not line:
        return False
    first = line.split(None, 1)[0].upper()
    return first in _FEATURE_KEYWORDS or first in _SURFACE_KEYWORDS


def _parse_surface(
    lines: list[str],
    index: int,
    units: str,
    resolver: _SymbolResolver,
    names: dict[int, str],
    strings: dict[int, str],
    warn: _WarnCollector,
) -> tuple[SurfaceFeature | None, int]:
    """Parse a surface starting at ``lines[index]``.

    Returns ``(feature, next_index)``.  ``next_index`` points at the first line
    after the surface (or at the next feature record if a terminating ``SE`` was
    missing).
    """

    header, trailer = attr_mod.split_feature_trailer(lines[index])
    tokens = _tokens(header)
    polarity = Polarity.parse(tokens[1] if len(tokens) > 1 else "P")
    dcode = _int_or(tokens[2] if len(tokens) > 2 else None, 0)
    attrs, uid = attr_mod.parse_assignments(trailer, names, strings)

    # Legacy surfaces have a contour count as the 4th token; new-style ones do
    # not.  Look ahead to distinguish them rather than trusting the count alone.
    lookahead = index + 1
    while lookahead < len(lines) and not lines[lookahead].strip():
        lookahead += 1
    new_style = lookahead < len(lines) and lines[lookahead].split(None, 1)[0].upper() in (
        "OB",
        "OS",
        "OC",
        "OE",
    )

    contours: list[Contour] = []
    if new_style:
        current: Contour | None = None
        pos = index + 1
        while pos < len(lines):
            line = lines[pos]
            keyword = line.split(None, 1)[0].upper() if line.split() else ""
            if keyword == "SE":
                pos += 1
                break
            if keyword == "OB":
                data, _ = attr_mod.split_feature_trailer(line)
                parts = _tokens(data)
                x = _coord_or_none(parts[1], units) if len(parts) > 1 else None
                y = _coord_or_none(parts[2], units) if len(parts) > 2 else None
                if x is None or y is None:
                    warn(f"invalid surface start: {line!r}")
                    current = None
                else:
                    is_hole = len(parts) > 3 and parts[3].strip().upper().startswith("H")
                    current = Contour(start=Point(x, y), is_hole=is_hole)
            elif keyword == "OS":
                data, _ = attr_mod.split_feature_trailer(line)
                parts = _tokens(data)
                x = _coord_or_none(parts[1], units) if len(parts) > 1 else None
                y = _coord_or_none(parts[2], units) if len(parts) > 2 else None
                if current is not None and x is not None and y is not None:
                    current.segments.append(LineSegment(Point(x, y)))
                elif current is not None:
                    warn(f"invalid surface segment: {line!r}")
            elif keyword == "OC":
                data, _ = attr_mod.split_feature_trailer(line)
                parts = _tokens(data)
                values = [_coord_or_none(part, units) for part in parts[1:5]]
                if current is not None and all(value is not None for value in values):
                    xe, ye, xc, yc = values  # type: ignore[misc]
                    clockwise = len(parts) > 5 and parts[5].strip().upper().startswith("Y")
                    current.segments.append(
                        ArcSegment(end=Point(xe, ye), center=Point(xc, yc), clockwise=clockwise)
                    )
                elif current is not None:
                    warn(f"invalid surface arc: {line!r}")
            elif keyword == "OE":
                if current is not None and current.segments:
                    contours.append(current)
                current = None
            elif keyword == "SE":
                pos += 1
                break
            elif keyword in _FEATURE_KEYWORDS:
                # Missing SE: leave the next record for the main loop.
                break
            else:
                warn(f"unexpected line inside surface: {line!r}")
            pos += 1
        if current is not None and current.segments:
            contours.append(current)
        next_index = pos
    else:
        count: int | None = None
        if len(tokens) > 3:
            try:
                count = int(tokens[3])
            except ValueError:
                count = None
        parsed_points: list[Point] = []
        pos = index + 1
        while pos < len(lines):
            line = lines[pos]
            if _is_record_line(line):
                break
            parts = line.split()
            if len(parts) < 2:
                break
            x = _coord_or_none(parts[0], units)
            y = _coord_or_none(parts[1], units)
            if x is None or y is None:
                break
            point = Point(x, y)
            if parsed_points and point.distance_to(parsed_points[0]) <= 1e-7:
                parsed_points.append(point)
                contours.append(_legacy_contour(parsed_points))
                parsed_points = []
                if count is not None and len(contours) >= count:
                    pos += 1
                    break
            else:
                parsed_points.append(point)
            pos += 1
        if parsed_points:
            contours.append(_legacy_contour(parsed_points))
        if count is not None and len(contours) != count:
            warn(f"surface declares {count} contour(s) but {len(contours)} were parsed")
        next_index = pos

    if not contours:
        warn(f"surface without contours at line {index + 1}")
        return None, next_index
    return SurfaceFeature(
        contours=contours, polarity=polarity, dcode=dcode, attributes=attrs, uid=uid
    ), next_index


# ---------------------------------------------------------------------------
# File parser
# ---------------------------------------------------------------------------


def parse_feature_file(
    text: str,
    default_units: str = "MM",
    user_loader: UserSymbolLoader | None = None,
    warnings: list[str] | None = None,
) -> ParsedFeatures:
    """Parse a complete features file.

    Parameters
    ----------
    text:
        Decoded file contents (gzip decompression, if needed, happens in the
        archive view).
    default_units:
        Units to use when the file has no ``UNITS=`` directive.
    user_loader:
        Callback resolving user-defined symbols (see :mod:`openemc.odb.symbols`).
    warnings:
        Optional list that receives non-fatal parse problems.
    """

    warn = _WarnCollector(warnings)
    result = ParsedFeatures(units=normalize_units(default_units), warnings=warn.target)
    text = text.lstrip("\ufeff")
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    # ---- header pass -------------------------------------------------
    index = 0
    while index < len(lines):
        line = lines[index]
        upper = line.upper()
        if upper.startswith("UNITS="):
            result.units = normalize_units(line.split("=", 1)[1])
        elif upper.startswith("ID="):
            result.declared_id = line.split("=", 1)[1].strip() or None
        elif upper.startswith("F "):
            try:
                result.declared_count = int(line.split(None, 1)[1].strip())
            except (IndexError, ValueError):
                warn(f"invalid feature count line: {line!r}")
        elif line.startswith("$"):
            parts = line.split()
            try:
                symbol_index = int(parts[0][1:])
            except (IndexError, ValueError):
                warn(f"invalid symbol definition: {line!r}")
                index += 1
                continue
            name = parts[1] if len(parts) > 1 else ""
            explicit = None
            if len(parts) > 2 and parts[2].strip().upper() in ("I", "M"):
                explicit = parts[2].strip().upper()
            result.symbols[symbol_index] = SymbolDef(symbol_index, name, explicit)
        elif line.startswith("@"):
            head, _, rest = line.partition(" ")
            try:
                attr_index = int(head[1:])
            except ValueError:
                warn(f"invalid attribute definition: {line!r}")
            else:
                result.attribute_names[attr_index] = rest.strip()
        elif line.startswith("&"):
            head, _, rest = line.partition(" ")
            try:
                text_index = int(head[1:])
            except ValueError:
                warn(f"invalid attribute string definition: {line!r}")
            else:
                result.attribute_strings[text_index] = rest.strip()
        elif upper.startswith(("H ", "H=")):
            pass
        else:
            first = line.split(None, 1)[0].upper()
            if first in _FEATURE_KEYWORDS or first in _SURFACE_KEYWORDS:
                break  # first feature record
            warn(f"unrecognized header line: {line!r}")
        index += 1

    # ---- features pass ----------------------------------------------
    resolver = _SymbolResolver(result.symbols, result.units, user_loader, warn)
    while index < len(lines):
        line = lines[index]
        first = line.split(None, 1)[0].upper()
        if first == "L":
            feature = _parse_line(
                line,
                _tokens(line),
                result.units,
                resolver,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "P":
            feature = _parse_pad(
                line,
                _tokens(line),
                result.units,
                resolver,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "A":
            feature = _parse_arc(
                line,
                _tokens(line),
                result.units,
                resolver,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "T":
            feature = _parse_text(
                line,
                _tokens(line),
                result.units,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "B":
            feature = _parse_barcode(
                line,
                _tokens(line),
                result.units,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "SL":
            feature = _parse_slot(
                line,
                _tokens(line),
                result.units,
                resolver,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
            index += 1
        elif first == "S":
            feature, index = _parse_surface(
                lines,
                index,
                result.units,
                resolver,
                result.attribute_names,
                result.attribute_strings,
                warn,
            )
            if feature is not None:
                result.features.append(feature)
        elif first in _SURFACE_KEYWORDS:
            warn(f"surface record outside a surface: {line!r}")
            index += 1
        else:
            warn(f"unrecognized feature record: {line!r}")
            index += 1

    if result.declared_count is not None and result.declared_count != len(result.features):
        # Surfaces consume multiple records; a mismatch is common in quirky
        # exports and is informational only.
        warn(f"declared {result.declared_count} feature(s), parsed {len(result.features)}")
    return result


def build_outline_from_features(
    features: Iterable[LineFeature | ArcFeature],
    tolerance: float = 1e-4,
) -> Outline:
    """Stitch line/arc features into closed contours (fallback board outline).

    KiCad exports the board edge on ``Edge.Cuts`` as individual lines; ODB++
    documentation layers (``ODB_BOARD_OUTLINE``) may do the same.  Endpoints
    are matched to *tolerance* millimetres; open chains are still returned as
    contours (a polygon implicitly closes them).
    """

    segments = [feature for feature in features if isinstance(feature, (LineFeature, ArcFeature))]
    if not segments:
        return Outline()

    def key(point: Point) -> tuple[int, int]:
        scale = 1.0 / tolerance
        return (round(point.x * scale), round(point.y * scale))

    unused = list(segments)
    contours: list[Contour] = []
    while unused:
        first = unused.pop(0)
        start = first.start
        current_end = first.end
        contour = Contour(
            start=start,
            segments=[
                ArcSegment(end=first.end, center=first.center, clockwise=first.clockwise)
                if isinstance(first, ArcFeature)
                else LineSegment(first.end)
            ],
        )
        closed = current_end.distance_to(start) <= tolerance
        while not closed:
            match_index = None
            reversed_segment = False
            for idx, candidate in enumerate(unused):
                if candidate.start.distance_to(current_end) <= tolerance:
                    match_index, reversed_segment = idx, False
                    break
                if candidate.end.distance_to(current_end) <= tolerance:
                    match_index, reversed_segment = idx, True
                    break
            if match_index is None:
                break
            candidate = unused.pop(match_index)
            if isinstance(candidate, ArcFeature):
                contour.segments.append(
                    ArcSegment(
                        end=candidate.start if reversed_segment else candidate.end,
                        center=candidate.center,
                        clockwise=(not candidate.clockwise)
                        if reversed_segment
                        else candidate.clockwise,
                    )
                )
                current_end = candidate.start if reversed_segment else candidate.end
            else:
                contour.segments.append(
                    LineSegment(candidate.start if reversed_segment else candidate.end)
                )
                current_end = candidate.start if reversed_segment else candidate.end
            closed = current_end.distance_to(start) <= tolerance
        contours.append(contour)
    return Outline(contours=contours)
