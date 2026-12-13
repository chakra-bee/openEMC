"""Symbol resolution tests (standard shapes + user-defined symbols)."""

from __future__ import annotations

import math

import pytest

from openemc.odb import load
from openemc.odb.model import Point
from openemc.odb.symbols import placeholder_shape, resolve_symbol, standard_symbol
from tests.odb.conftest import _default_files, write_job


def test_round_and_square_units() -> None:
    circle = standard_symbol("r250", "MM")
    alt_circle = standard_symbol("c250", "MM")
    assert circle is not None and alt_circle is not None
    assert circle.width == pytest.approx(0.25)
    assert alt_circle.width == pytest.approx(0.25)
    inch_circle = standard_symbol("r10", "INCH")
    assert inch_circle is not None
    assert inch_circle.width == pytest.approx(0.254)
    square = standard_symbol("s200", "MM")
    assert square is not None
    assert square.bbox.width == pytest.approx(0.2)
    assert square.bbox.height == pytest.approx(0.2)


def test_task_named_standard_symbol_aliases() -> None:
    obround = standard_symbol("o200x100", "MM")
    octagon = standard_symbol("octagon100x100", "MM")
    regular = standard_symbol("poly100x8", "MM")
    assert obround is not None and octagon is not None and regular is not None
    assert obround.bbox.width == pytest.approx(0.2)
    assert obround.bbox.height == pytest.approx(0.1)
    assert len(octagon.outer) == 8
    assert len(regular.outer) == 8


def test_explicit_symbol_units_override_file_units() -> None:
    imperial = standard_symbol("rect3x5", "MM", explicit="I")
    metric = standard_symbol("rect20x60", "INCH", explicit="M")
    assert imperial is not None and metric is not None
    assert imperial.bbox.width == pytest.approx(3 * 0.0254)
    assert imperial.bbox.height == pytest.approx(5 * 0.0254)
    assert metric.bbox.width == pytest.approx(0.020)
    assert metric.bbox.height == pytest.approx(0.060)


def test_rounded_and_chamfered_rectangles() -> None:
    rounded = standard_symbol("rect100x50xr8", "MM")
    chamfered = standard_symbol("rect100x50xc8x1", "MM")
    assert rounded is not None and chamfered is not None
    assert rounded.bbox.width == pytest.approx(0.1)
    assert rounded.bbox.height == pytest.approx(0.05)
    assert len(rounded.outer) > 4  # corner arcs add vertices
    assert len(chamfered.outer) == 5  # one chamfered corner
    assert chamfered.bbox.width == pytest.approx(0.1)


def test_octagon_obround_donut_and_ellipse() -> None:
    octagon = standard_symbol("oct100x100x20", "MM")
    obround = standard_symbol("oval100x50", "MM")
    donut = standard_symbol("donut_r100x40", "MM")
    ellipse = standard_symbol("el100x50", "MM")
    assert octagon is not None and obround is not None and donut is not None and ellipse is not None
    assert len(octagon.outer) == 8
    assert octagon.bbox.width == pytest.approx(0.1)
    assert obround.bbox.width == pytest.approx(0.1)
    assert obround.bbox.height == pytest.approx(0.05)
    assert len(donut.holes) == 1
    assert donut.holes[0][0].distance_to(Point(0, 0)) == pytest.approx(0.02)
    assert len(ellipse.outer) > 16


def test_regular_polygon_and_placeholder() -> None:
    poly = standard_symbol("poly100x6", "MM")
    assert poly is not None
    assert len(poly.outer) == 6
    assert placeholder_shape("x").outer


def test_transform_is_clockwise_rotated_and_mirrored() -> None:
    square = standard_symbol("s200", "MM")
    assert square is not None
    outer, _holes = square.transformed(Point(1, 2), rotation=45.0)
    box_points = outer
    xs = [point.x for point in box_points]
    ys = [point.y for point in box_points]
    assert max(xs) - min(xs) == pytest.approx(0.2 * math.sqrt(2), rel=1e-3)
    assert max(ys) - min(ys) == pytest.approx(0.2 * math.sqrt(2), rel=1e-3)
    assert (max(xs) + min(xs)) / 2 == pytest.approx(1.0)
    assert (max(ys) + min(ys)) / 2 == pytest.approx(2.0)

    # Positive ODB++ rotation is clockwise: a point on +y moves toward +x.
    marker = resolve_symbol("di20x20", "MM")
    assert marker is not None
    top = max(marker.outer, key=lambda point: point.y)
    rotated, _ = marker.transformed(Point(0, 0), rotation=90.0)
    rotated_top = max(rotated, key=lambda point: point.x)
    assert rotated_top.x > 0
    assert top.y > 0

    mirrored, _ = square.transformed(Point(0, 0), mirrored=True)
    assert max(point.y for point in mirrored) == pytest.approx(0.1)
    assert min(point.y for point in mirrored) == pytest.approx(-0.1)


def test_resize_adds_margin() -> None:
    circle = standard_symbol("r100", "MM")
    assert circle is not None
    assert circle.width == pytest.approx(0.1)
    outer, _ = circle.transformed(Point(0, 0), resize=0.05)
    xs = [point.x for point in outer]
    assert max(xs) - min(xs) == pytest.approx(0.2)


def test_unknown_symbol_returns_none() -> None:
    assert resolve_symbol("definitely_not_a_symbol", "MM") is None


def test_user_defined_symbol_is_loaded_from_archive(tmp_path) -> None:
    files = _default_files()
    files["symbols/arrow/features"] = """\
UNITS=MM
S P 0
OB -1 -1 I
OS 1 -1
OS 0 2
OS -1 -1
OE
SE
"""
    files["steps/pcb/layers/f.cu/features"] = """\
UNITS=MM
F 1
$0 arrow
P 5 5 0 P 0 0
"""
    root = write_job(tmp_path / "job", files=files)
    board = load(root)
    copper = board.copper_layer("F.CU")
    assert copper is not None
    pad = copper.pads[0]
    assert pad.fallback is False
    assert pad.symbol == "arrow"
    assert pad.bbox.width == pytest.approx(2.0)
    assert pad.bbox.height == pytest.approx(3.0)
    assert pad.bbox.center.x == pytest.approx(5.0)
