"""Geometry extraction: trace polylines, surfaces, outlines and arc tessellation."""

from __future__ import annotations

import math
from itertools import pairwise
from pathlib import Path

import pytest

from openemc.board import (
    board_outline,
    pad_polygon,
    polylines_for_net,
    surface_polygons,
    trace_polylines,
    via_cylinders,
)
from openemc.board.geometry import arc_polyline
from openemc.board.stackup import stackup_from_board
from openemc.odb import load
from openemc.odb.model import ArcFeature, Board, Contour, LineSegment, Point, SurfaceFeature

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"

pytestmark = pytest.mark.skipif(
    not TESTBOARD_ZIP.exists(),
    reason=(
        "examples/testboard/odb/testboard.zip is missing; regenerate it with "
        "`kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb "
        "-o examples/testboard/odb/testboard.zip`"
    ),
)


@pytest.fixture(scope="module")
def board() -> Board:
    return load(TESTBOARD_ZIP)


def test_sig_net_trace_lengths_are_about_90_mm(board: Board) -> None:
    expected = {"SIG1": 90.0, "SIG2": 90.0, "SIG3": 90.0, "SIG4": 90.9}
    for net_name, length in expected.items():
        polylines = polylines_for_net(board, net_name, layer="F.CU")
        assert polylines, f"no trace bound to {net_name}"
        assert sum(polyline.length for polyline in polylines) == pytest.approx(length, abs=1.0)
        assert all(polyline.net == net_name for polyline in polylines)


def test_trace_polylines_preserve_width_and_layer(board: Board) -> None:
    polylines = trace_polylines(board, "F.CU")
    assert len(polylines) == 13
    assert all(polyline.layer == "F.CU" for polyline in polylines)
    assert all(polyline.width == pytest.approx(0.2) for polyline in polylines)

    long_traces = [polyline for polyline in polylines if polyline.length == pytest.approx(90.0)]
    assert len(long_traces) == 4


def test_board_outline_area_and_bbox(board: Board) -> None:
    polygons = board_outline(board)
    assert len(polygons) == 1
    assert polygons[0].area == pytest.approx(100.0 * 80.0)
    assert polygons[0].bbox == pytest.approx((0.0, -80.0, 100.0, 0.0))


def test_pad_polygon_uses_resolved_outline(board: Board) -> None:
    copper = board.copper_layer("F.CU")
    assert copper is not None
    launch_pad = next(
        pad
        for pad in copper.pads
        if pad.position.x == pytest.approx(4.7) and pad.position.y == pytest.approx(-10.0)
    )
    polygon = pad_polygon(launch_pad)
    assert polygon is not None
    assert polygon.area == pytest.approx(0.6 * 0.3)
    assert polygon.contains(4.7, -10.0)


def test_surface_polygon_keeps_holes() -> None:
    outer = Contour(
        start=Point(0.0, 0.0),
        segments=[
            LineSegment(Point(10.0, 0.0)),
            LineSegment(Point(10.0, 10.0)),
            LineSegment(Point(0.0, 10.0)),
            LineSegment(Point(0.0, 0.0)),
        ],
    )
    hole = Contour(
        start=Point(3.0, 3.0),
        segments=[
            LineSegment(Point(7.0, 3.0)),
            LineSegment(Point(7.0, 7.0)),
            LineSegment(Point(3.0, 7.0)),
            LineSegment(Point(3.0, 3.0)),
        ],
        is_hole=True,
    )
    polygons = surface_polygons(SurfaceFeature(contours=[outer, hole]))

    assert len(polygons) == 1
    assert polygons[0].area == pytest.approx(100.0 - 16.0)
    assert len(polygons[0].holes) == 1
    assert polygons[0].contains(1.0, 1.0)
    assert not polygons[0].contains(5.0, 5.0)


def test_arc_tessellation_error_is_bounded_by_sagitta() -> None:
    sagitta = 0.05
    arc = ArcFeature(
        start=Point(10.0, 0.0),
        end=Point(0.0, 10.0),
        center=Point(0.0, 0.0),
        width=0.2,
    )
    polyline = arc_polyline(arc, sagitta=sagitta)

    assert polyline.points[0] == pytest.approx((10.0, 0.0))
    assert polyline.points[-1] == pytest.approx((0.0, 10.0))
    assert len(polyline.points) > 4
    assert polyline.length == pytest.approx(math.pi * 10.0 / 2.0, rel=1e-2)

    for (x0, y0), (x1, y1) in pairwise(polyline.points):
        mid_x, mid_y = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        chord_sagitta = 10.0 - math.hypot(mid_x, mid_y)
        assert chord_sagitta <= sagitta + 1e-9


def test_via_cylinders_use_stackup_z_spans(board: Board) -> None:
    stackup, _ = stackup_from_board(board)
    cylinders = via_cylinders(board, stackup)

    assert len(cylinders) == len(board.vias) == 6
    for cylinder in cylinders:
        assert cylinder.radius == pytest.approx(0.4)
        assert cylinder.drill_radius == pytest.approx(0.2)
        assert cylinder.net == "GND"
        assert cylinder.zmin < cylinder.zmax
