"""Differential (same-layer pin-pair) port derivation on the test board."""

from __future__ import annotations

import pytest

from openemc.board.stackup import Stackup
from openemc.em.ports import Port, ports_from_differential_pairs
from openemc.odb.model import Board

# U1 signal pads at (95.6, -10) and (95.6, -12) on F.CU, 2 mm apart.
U1_PAIR = {
    "name": "U1_SIG1_SIG2",
    "layer": "F.CU",
    "a": {"x": 95.6, "y": -10.0},
    "b": {"x": 95.6, "y": -12.0},
}


def test_vertical_pair_derives_a_horizontal_port(board: Board, stackup: Stackup) -> None:
    (port,) = ports_from_differential_pairs(board, stackup, [U1_PAIR])

    assert isinstance(port, Port)
    assert port.number == 1
    assert port.name == "U1_SIG1_SIG2"
    assert port.kind == "probe"
    assert port.differential is True
    assert port.topology == "differential"
    assert port.layer == "F.CU"
    assert port.reference_layer is None
    assert port.patch is None
    # The pads differ only in y, so the lumped element runs along y.
    assert port.direction == "y"
    assert port.span_mm == pytest.approx(2.0)
    assert port.start_mm[2] == pytest.approx(port.stop_mm[2])
    assert port.start_mm[:2] == pytest.approx((95.6, -10.0))
    assert port.stop_mm[:2] == pytest.approx((95.6, -12.0))
    # A differential port measures V(a) - V(b), so both nets are recorded.
    assert port.net == "SIG1-SIG2"
    assert port.as_dict()["topology"] == "differential"


def test_horizontal_and_diagonal_orientation_follow_the_dominant_axis(
    board: Board, stackup: Stackup
) -> None:
    pairs = [
        {
            "name": "GND_U1",
            "layer": "F.CU",
            "pins": [{"x": 97.6, "y": -10.0}, {"x": 95.6, "y": -10.0}],
        },
        {
            "name": "DIAGONAL",
            "layer": "F.CU",
            "a": (95.6, -10.0),
            "b": (95.8, -12.0),
        },
    ]
    gnd, diagonal = ports_from_differential_pairs(board, stackup, pairs)

    assert gnd.direction == "x"
    assert gnd.span_mm == pytest.approx(2.0)
    assert diagonal.direction == "y"
    assert diagonal.span_mm == pytest.approx(
        ((95.8 - 95.6) ** 2 + (-12.0 + 10.0) ** 2) ** 0.5
    )


def test_endpoint_layers_must_match_and_be_copper(board: Board, stackup: Stackup) -> None:
    mismatched = dict(U1_PAIR, layer=None, a={"x": 95.6, "y": -10.0, "layer": "F.CU"})
    mismatched["b"] = {"x": 95.6, "y": -12.0, "layer": "B.CU"}
    with pytest.raises(ValueError, match="same layer"):
        ports_from_differential_pairs(board, stackup, [mismatched])

    with pytest.raises(ValueError, match="not a copper layer"):
        ports_from_differential_pairs(
            board, stackup, [dict(U1_PAIR, layer="INNER.CU")]
        )


def test_both_endpoints_must_lie_on_copper(board: Board, stackup: Stackup) -> None:
    pair = dict(
        U1_PAIR,
        a={"x": 95.6, "y": -10.0},
        b={"x": 20.0, "y": -30.0},
    )
    with pytest.raises(ValueError, match="does not lie on copper"):
        ports_from_differential_pairs(board, stackup, [pair])


def test_distance_bounds_are_enforced(board: Board, stackup: Stackup) -> None:
    too_short = dict(
        U1_PAIR,
        a={"x": 95.6, "y": -10.0},
        b={"x": 95.6, "y": -10.2},
    )
    with pytest.raises(ValueError, match="outside"):
        ports_from_differential_pairs(board, stackup, [too_short])

    too_long = {
        "name": "FAR",
        "layer": "F.CU",
        "a": {"x": 5.0, "y": -10.0},
        "b": {"x": 95.6, "y": -10.0},
    }
    with pytest.raises(ValueError, match="outside"):
        ports_from_differential_pairs(board, stackup, [too_long])


def test_layer_is_snapped_when_omitted(board: Board, stackup: Stackup) -> None:
    pair = {
        "name": "SNAPPED",
        "a": {"x": 95.6, "y": -10.0},
        "b": {"x": 95.6, "y": -12.0},
    }
    (port,) = ports_from_differential_pairs(board, stackup, [pair])
    assert port.layer == "F.CU"
    assert port.differential is True


def test_horizontal_port_validation() -> None:
    with pytest.raises(ValueError, match="differ in z"):
        Port(number=1, name="X", kind="probe", start_mm=(0, 0, 1), stop_mm=(1, 0, 1))
    with pytest.raises(ValueError, match="must differ along x"):
        Port(
            number=1,
            name="X",
            kind="probe",
            start_mm=(0, 0, 1),
            stop_mm=(0, 1, 1),
            direction="x",
            differential=True,
        )
    with pytest.raises(ValueError, match="one layer"):
        Port(
            number=1,
            name="X",
            kind="probe",
            start_mm=(0, 0, 1),
            stop_mm=(1, 0, 2),
            direction="x",
            differential=True,
        )
