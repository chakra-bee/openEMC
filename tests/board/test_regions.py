"""Pick-to-region snapping: pads, vias, traces, planes and net binding."""

from __future__ import annotations

from pathlib import Path

import pytest

from openemc.board import (
    Pick,
    Region,
    describe_region,
    regions_from_points,
    snap_point,
)
from openemc.odb import load
from openemc.odb.model import Board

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


def test_snap_finds_sig1_at_launch_pad(board: Board) -> None:
    snap = snap_point(board, 5.0, -10.0)

    assert snap is not None
    assert snap.net == "SIG1"
    assert snap.layer == "F.CU"
    assert snap.kind == "pad"
    assert snap.component == "J1"
    assert snap.distance == pytest.approx(0.0)
    assert (snap.x, snap.y) == pytest.approx((5.0, -10.0))


def test_snap_finds_ground_plane_at_board_center(board: Board) -> None:
    snap = snap_point(board, 50.0, -40.0)

    assert snap is not None
    assert snap.net == "GND"
    assert snap.layer == "B.CU"
    assert snap.kind == "surface"
    assert snap.distance == pytest.approx(0.0)


def test_snap_finds_ground_via(board: Board) -> None:
    snap = snap_point(board, 7.0, -6.0)

    assert snap is not None
    assert snap.net == "GND"
    assert snap.kind == "via"
    assert snap.component is None


def test_snap_respects_threshold_and_outside_board(board: Board) -> None:
    assert snap_point(board, 150.0, 50.0) is None
    # Filtering out the B.CU plane leaves the two F.CU traces 1 mm away.
    assert snap_point(board, 50.0, -15.0, layer="F.CU", threshold=0.5) is None


def test_snap_can_be_restricted_to_a_layer(board: Board) -> None:
    assert snap_point(board, 50.0, -40.0, layer="F.CU") is None
    snap = snap_point(board, 50.0, -10.0, layer="F.CU")
    assert snap is not None
    assert snap.net == "SIG1"
    assert snap.kind == "trace"


def test_regions_from_points_binds_names_kinds_and_nets(board: Board) -> None:
    regions = regions_from_points(
        board,
        [
            Pick(x=5.0, y=-10.0, name="ESD", kind="injection"),
            ("OBS", "observation", 50.0, -40.0),
            {"x": 7.0, "y": -6.0, "name": "PROBE", "kind": "probe"},
        ],
    )

    assert [region.name for region in regions] == ["ESD", "OBS", "PROBE"]
    assert [region.kind for region in regions] == ["injection", "observation", "probe"]
    assert [region.net for region in regions] == ["SIG1", "GND", "GND"]
    assert all(region.snapped for region in regions)
    assert all(region.z_hint is not None for region in regions)

    esd = regions[0]
    assert isinstance(esd, Region)
    assert (esd.x, esd.y) == pytest.approx((5.0, -10.0))
    assert esd.layer == "F.CU"
    assert esd.component == "J1"
    # The stackup is built automatically, so the injection sits on F.CU.
    assert esd.z_hint == pytest.approx(1.6625)


def test_unsnapped_pick_becomes_unsnapped_region(board: Board) -> None:
    regions = regions_from_points(board, [Pick(x=150.0, y=50.0, name="FAR")])

    assert len(regions) == 1
    region = regions[0]
    assert not region.snapped
    assert region.net is None
    assert (region.x, region.y) == pytest.approx((150.0, 50.0))


def test_describe_region_is_human_readable(board: Board) -> None:
    region = regions_from_points(
        board,
        [Pick(x=5.0, y=-10.0, name="ESD", kind="injection")],
    )[0]
    text = describe_region(region)

    assert "injection" in text
    assert "ESD" in text
    assert "SIG1" in text
    assert "F.CU" in text
    assert "snapped" in text
