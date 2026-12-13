"""Region-to-port mapping on the synthetic 2-layer test board."""

from __future__ import annotations

import pytest

from openemc.board import Region, regions_from_points
from openemc.board.stackup import Stackup
from openemc.em.ports import (
    Patch,
    Port,
    port_transit_time_s,
    ports_from_points,
    ports_from_regions,
)
from openemc.odb.model import Board


def _regions(board: Board, stackup: Stackup) -> list[Region]:
    return regions_from_points(
        board,
        [("SRC", "injection", 5.0, -10.0), ("PROBE", "observation", 50.0, -40.0)],
        stackup=stackup,
    )


def test_source_port_connects_trace_to_ground_plane(board: Board, stackup: Stackup) -> None:
    src, probe = ports_from_regions(board, stackup, _regions(board, stackup))

    assert src.number == 1
    assert src.kind == "excite"
    assert src.net == "SIG1"
    assert src.layer == "F.CU"
    assert src.reference_layer == "B.CU"
    assert src.patch is None
    assert src.direction == "z"
    # F.CU sheet is at 1.6625 mm, B.CU sheet at 0.0275 mm on this stackup.
    assert src.start_mm[2] == pytest.approx(1.6625)
    assert src.stop_mm[2] == pytest.approx(0.0275)
    # Port footprint follows the 0.2 mm trace width.
    assert src.size_mm[0] == pytest.approx(0.2)
    assert src.size_mm[1] == pytest.approx(0.2)
    assert src.center_xy_mm == pytest.approx((5.0, -10.0))

    assert probe.number == 2
    assert probe.kind == "probe"


def test_plane_probe_gets_local_reference_patch(board: Board, stackup: Stackup) -> None:
    _src, probe = ports_from_regions(board, stackup, _regions(board, stackup))

    assert probe.net == "GND"
    assert probe.layer == "B.CU"
    assert probe.reference_layer == "F.CU"
    assert isinstance(probe.patch, Patch)
    assert probe.patch.layer == "F.CU"
    assert probe.patch.z_mm == pytest.approx(1.6625)
    assert probe.patch.size_mm == pytest.approx(1.0)
    assert probe.start_mm[2] == pytest.approx(0.0275)
    assert probe.stop_mm[2] == pytest.approx(1.6625)


def test_ports_from_points_convenience_matches_regions(board: Board, stackup: Stackup) -> None:
    ports = ports_from_points(
        board,
        stackup,
        [("SRC", "injection", 5.0, -10.0), (50.0, -40.0)],
    )
    assert [port.kind for port in ports] == ["excite", "probe"]


def test_unsnapped_region_is_rejected(board: Board, stackup: Stackup) -> None:
    region = Region(name="BAD", kind="probe", x=5.0, y=-10.0, snapped=False)
    with pytest.raises(ValueError, match="not snapped"):
        ports_from_regions(board, stackup, [region])


def test_region_without_copper_layer_is_rejected(board: Board, stackup: Stackup) -> None:
    region = Region(name="BAD", kind="probe", x=5.0, y=-10.0, layer=None, snapped=True)
    with pytest.raises(ValueError, match="copper layer"):
        ports_from_regions(board, stackup, [region])


def test_source_on_plane_without_reference_copper_is_rejected(
    board: Board, stackup: Stackup
) -> None:
    region = Region(
        name="BAD_SRC",
        kind="injection",
        x=50.0,
        y=-40.0,
        layer="B.CU",
        net="GND",
        snapped=True,
    )
    with pytest.raises(ValueError, match="no copper on the reference layer"):
        ports_from_regions(board, stackup, [region])


def test_port_transit_time_uses_effective_permittivity() -> None:
    a = Port(number=1, name="A", kind="excite", start_mm=(0, 0, 1), stop_mm=(0, 0, 0))
    b = Port(number=2, name="B", kind="probe", start_mm=(10, 0, 1), stop_mm=(10, 0, 0))
    vacuum = port_transit_time_s(a, b, epsilon_r=1.0)
    fr4 = port_transit_time_s(a, b, epsilon_r=4.0)
    assert fr4 == pytest.approx(2.0 * vacuum, rel=1e-6)


def test_port_validation() -> None:
    with pytest.raises(ValueError):
        Port(number=1, name="X", kind="bad", start_mm=(0, 0, 1), stop_mm=(0, 0, 0))
    with pytest.raises(ValueError):
        Port(number=1, name="X", kind="excite", start_mm=(0, 0, 1), stop_mm=(0, 0, 0), direction="w")
    with pytest.raises(ValueError):
        Port(
            number=1,
            name="X",
            kind="excite",
            start_mm=(0, 0, 1),
            stop_mm=(0, 0, 1),
        )
    with pytest.raises(ValueError):
        Port(
            number=1,
            name="X",
            kind="excite",
            start_mm=(0, 0, 1),
            stop_mm=(0, 0, 0),
            resistance_ohm=0.0,
        )
