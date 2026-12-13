"""Feature file parsing tests: lines, arcs, pads, surfaces, text and units."""

from __future__ import annotations

import pytest

from openemc.odb.features import (
    ArcFeature,
    LineFeature,
    PadFeature,
    SlotFeature,
    SurfaceFeature,
    TextFeature,
    parse_coordinate,
    parse_feature_file,
)
from openemc.odb.model import ArcSegment, LineSegment, Point

HEADER = """\
UNITS=MM
F 6
$0 r300.0
$1 rect1200.0x600.0
$2 r100.0
@0 .smd
@1 .nomenclature
@2 .pad_usage
&0 fid_0
"""


def test_line_pad_arc_text_and_rotation() -> None:
    text = (
        HEADER
        + "\n"
        + "L 0 0 5 0 0 P 0\n"
        + "P 2 2 1 P 0 8 45.0\n"
        + "P 6 6 1 P 0 9 30.0\n"
        + "A 0 0 2 0 1 0 2 P 0 N\n"
        + "T 1 2 standard P 8 45.0 1.5 2.0 2.0 'Hello World' 0\n"
    )
    parsed = parse_feature_file(text)
    assert parsed.units == "MM"
    assert parsed.declared_count == 6
    assert len(parsed.features) == 5

    line = parsed.features[0]
    assert isinstance(line, LineFeature)
    assert line.start == Point(0, 0)
    assert line.end == Point(5, 0)
    assert line.width == pytest.approx(0.3)

    pad = parsed.features[1]
    assert isinstance(pad, PadFeature)
    assert pad.position == Point(2, 2)
    assert pad.rotation == pytest.approx(45.0)
    assert not pad.mirrored
    box = pad.bbox
    assert box.center.x == pytest.approx(2.0, abs=1e-9)
    assert box.center.y == pytest.approx(2.0, abs=1e-9)
    # A 1.2 x 0.6 rectangle at 45 degrees has ~1.273 x 1.273 extents.
    assert box.width == pytest.approx((1.2 + 0.6) / 2**0.5, rel=1e-3)
    assert box.height == pytest.approx((1.2 + 0.6) / 2**0.5, rel=1e-3)

    mirrored = parsed.features[2]
    assert isinstance(mirrored, PadFeature)
    assert mirrored.mirrored
    assert mirrored.rotation == pytest.approx(30.0)

    arc = parsed.features[3]
    assert isinstance(arc, ArcFeature)
    assert arc.center == Point(1, 0)
    assert arc.radius == pytest.approx(1.0)
    assert not arc.clockwise
    assert arc.width == pytest.approx(0.1)

    text_feature = parsed.features[4]
    assert isinstance(text_feature, TextFeature)
    assert text_feature.text == "Hello World"
    assert text_feature.height == pytest.approx(2.0)
    assert text_feature.rotation == pytest.approx(45.0)


def test_surface_new_style_with_hole_and_arc() -> None:
    text = """\
UNITS=MM
F 1
S P 0;ID=10
OB 0 0 I
OS 4 0
OS 4 4
OS 0 4
OS 0 0
OE
OB 1 1 H
OS 2 1
OS 2 2
OS 1 2
OS 1 1
OE
SE
"""
    parsed = parse_feature_file(text)
    assert len(parsed.features) == 1
    surface = parsed.features[0]
    assert isinstance(surface, SurfaceFeature)
    assert len(surface.contours) == 2
    assert surface.contours[0].is_hole is False
    assert surface.contours[1].is_hole is True
    assert surface.bbox.width == pytest.approx(4.0)
    assert surface.bbox.height == pytest.approx(4.0)
    assert sum(polygon.area for polygon in surface.polygons() if not polygon.is_hole) - sum(
        polygon.area for polygon in surface.polygons() if polygon.is_hole
    ) == pytest.approx(15.0)


def test_new_style_surface_arc_segment_is_flattened() -> None:
    text = """\
UNITS=MM
S P 0
OB 0 0 I
OC 2 2 2 0 Y
OS 0 2
OS 0 0
OE
SE
"""
    parsed = parse_feature_file(text)
    surface = parsed.features[0]
    assert isinstance(surface, SurfaceFeature)
    contour = surface.contours[0]
    assert isinstance(contour.segments[0], ArcSegment)
    assert contour.segments[0].clockwise is True
    polygon = contour.flatten(max_step_deg=2.0)
    assert len(polygon) > 4
    assert polygon.bbox.width == pytest.approx(2.0)


def test_legacy_surface_point_lists() -> None:
    text = """\
UNITS=MM
S P 0 2
0 0
4 0
4 4
0 4
0 0
6 6
7 6
7 7
6 7
6 6
"""
    parsed = parse_feature_file(text)
    surface = parsed.features[0]
    assert isinstance(surface, SurfaceFeature)
    assert len(surface.contours) == 2
    assert all(
        isinstance(segment, LineSegment)
        for contour in surface.contours
        for segment in contour.segments
    )


def test_inch_units_and_symbol_scale() -> None:
    text = """\
UNITS=INCH
F 2
$0 r10.0
$1 rect3x5 I
P 0 0 0 P 0 0
P 1 0 1 P 0 0
"""
    parsed = parse_feature_file(text)
    pad0, pad1 = parsed.features
    assert isinstance(pad0, PadFeature) and isinstance(pad1, PadFeature)
    # r10 in an inch file is 0.010 inch = 0.254 mm.
    assert pad0.bbox.width == pytest.approx(0.254)
    # rect3x5 I is always imperial: 3 x 5 mil.
    assert pad1.bbox.width == pytest.approx(3 * 0.0254, rel=1e-3)
    assert pad1.bbox.height == pytest.approx(5 * 0.0254, rel=1e-3)


def test_scaled_coordinate_format() -> None:
    assert parse_coordinate("12340X1000", "MM") == pytest.approx(12.34)
    assert parse_coordinate("12340x1000", "INCH") == pytest.approx(12.34 * 25.4)


def test_attributes_and_boolean_option_text_resolution() -> None:
    text = HEADER + "\nP 1 2 0 P 0 0 ;0;1=0;2=1\n"
    parsed = parse_feature_file(text)
    pad = parsed.features[0]
    assert isinstance(pad, PadFeature)
    assert pad.attributes[".smd"] is True
    assert pad.attributes[".nomenclature"] == "fid_0"
    assert pad.attributes[".pad_usage"] == 1


def test_unknown_symbol_warns_and_uses_placeholder() -> None:
    text = "UNITS=MM\n$0 mystery_shape\nP 0 0 0 P 0 0\n"
    warnings: list[str] = []
    parsed = parse_feature_file(text, warnings=warnings)
    pad = parsed.features[0]
    assert isinstance(pad, PadFeature)
    assert pad.fallback is True
    assert pad.outline
    assert any("unknown symbol" in warning for warning in warnings)


def test_empty_feature_file_is_valid() -> None:
    parsed = parse_feature_file("UNITS=MM\nF 0\n")
    assert parsed.features == []
    parsed = parse_feature_file("")
    assert parsed.features == []


def test_slot_record_is_parsed() -> None:
    text = "UNITS=MM\n$0 r500.0\nSL 0 0 3 0 0 P 0\n"
    parsed = parse_feature_file(text)
    slot = parsed.features[0]
    assert isinstance(slot, SlotFeature)
    assert slot.start == Point(0, 0)
    assert slot.end == Point(3, 0)
    assert slot.width == pytest.approx(0.5)
