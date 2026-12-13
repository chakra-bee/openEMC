"""Stackup construction: defaults, z ordering, and material assignment."""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from openemc.board import (
    DEFAULT_STACKUP,
    DielectricLayer,
    MetalLayer,
    SolderMaskLayer,
    Stackup,
    StackupDefaults,
    stackup_from_board,
    z_span_for_layer,
)
from openemc.odb import load
from openemc.odb.model import Board, Layer, LayerType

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


def test_default_stackup_is_two_layer_fallback() -> None:
    assert len(DEFAULT_STACKUP.metal_layers) == 2
    assert len(DEFAULT_STACKUP.dielectrics) == 1
    assert DEFAULT_STACKUP.soldermasks == ()

    bottom, top = DEFAULT_STACKUP.metal_layers
    assert bottom.name == "B.CU"
    assert top.name == "F.CU"
    assert bottom.thickness == pytest.approx(0.035)
    assert top.thickness == pytest.approx(0.035)

    dielectric = DEFAULT_STACKUP.dielectrics[0]
    assert isinstance(dielectric, DielectricLayer)
    assert dielectric.thickness == pytest.approx(1.6)
    assert dielectric.epsilon_r == pytest.approx(4.5)
    assert dielectric.loss_tangent == pytest.approx(0.02)

    assert DEFAULT_STACKUP.total_thickness == pytest.approx(1.67)


def test_kicad_board_fills_missing_stackup_from_defaults(board: Board) -> None:
    stackup, notes = stackup_from_board(board)

    assert isinstance(stackup, Stackup)
    assert len(stackup.metal_layers) == 2
    assert [layer.name for layer in stackup.metal_layers] == ["B.CU", "F.CU"]
    assert all(layer.thickness == pytest.approx(0.035) for layer in stackup.metal_layers)

    assert len(stackup.dielectrics) == 1
    dielectric = stackup.dielectrics[0]
    assert dielectric.thickness == pytest.approx(1.6)
    assert dielectric.epsilon_r == pytest.approx(4.5)
    assert dielectric.loss_tangent == pytest.approx(0.02)

    # The exporter declares mask rows but no thickness; the 10 um default is used.
    assert len(stackup.soldermasks) == 2
    assert all(mask.thickness == pytest.approx(0.010) for mask in stackup.soldermasks)
    assert stackup.total_thickness == pytest.approx(1.69)

    assert notes
    assert stackup.notes == tuple(notes)
    joined = "\n".join(notes)
    assert "no thickness" in joined
    assert "no dielectric constant" in joined
    assert "no loss tangent" in joined


def test_kicad_stackup_is_z_ordered(board: Board) -> None:
    stackup, _ = stackup_from_board(board)
    build = stackup.build

    assert [type(layer) for layer in build] == [
        SolderMaskLayer,
        MetalLayer,
        DielectricLayer,
        MetalLayer,
        SolderMaskLayer,
    ]
    for lower, upper in pairwise(build):
        assert upper.zmin == pytest.approx(lower.zmax)
    assert build[0].zmin == pytest.approx(0.0)
    assert build[-1].zmax == pytest.approx(stackup.total_thickness)

    bottom_copper = stackup.metal_layer("B.CU")
    top_copper = stackup.metal_layer("F.CU")
    assert bottom_copper is not None and top_copper is not None
    assert bottom_copper.zmax <= top_copper.zmin
    dielectric = stackup.dielectrics[0]
    assert bottom_copper.zmax == pytest.approx(dielectric.zmin)
    assert dielectric.zmax == pytest.approx(top_copper.zmin)

    assert stackup.z_span("f.cu") == pytest.approx(top_copper.z_span)
    assert z_span_for_layer(stackup, "F.CU") == pytest.approx(top_copper.z_span)
    assert stackup.z_center("F.CU") == pytest.approx(top_copper.center_z)
    assert stackup.z_span("does-not-exist") is None


def test_concrete_default_stackup_can_be_used_as_defaults(board: Board) -> None:
    stackup, notes = stackup_from_board(board, DEFAULT_STACKUP)

    assert stackup.total_thickness == pytest.approx(1.69)
    assert stackup.dielectrics[0].epsilon_r == pytest.approx(4.5)
    assert any("no thickness" in note for note in notes)


def test_custom_defaults_are_used_for_all_missing_properties(board: Board) -> None:
    defaults = StackupDefaults(
        copper_thickness=0.070,
        dielectric_thickness=0.8,
        dielectric_constant=3.0,
        loss_tangent=0.001,
        solder_mask_thickness=0.005,
    )
    stackup, _ = stackup_from_board(board, defaults)

    assert all(layer.thickness == pytest.approx(0.070) for layer in stackup.metal_layers)
    assert stackup.dielectrics[0].thickness == pytest.approx(0.8)
    assert stackup.dielectrics[0].epsilon_r == pytest.approx(3.0)
    assert stackup.dielectrics[0].loss_tangent == pytest.approx(0.001)
    assert all(mask.thickness == pytest.approx(0.005) for mask in stackup.soldermasks)


def test_known_thickness_and_properties_are_honoured() -> None:
    board = Board(
        stackup=[
            Layer(
                name="F.CU",
                row=1,
                type=LayerType.SIGNAL,
                thickness=0.070,
            ),
            Layer(
                name="CORE",
                row=2,
                type=LayerType.DIELECTRIC,
                thickness=0.800,
                material="FR-4",
                dielectric_constant=4.2,
                loss_tangent=0.015,
            ),
            Layer(
                name="B.CU",
                row=3,
                type=LayerType.SIGNAL,
            ),
        ]
    )

    stackup, notes = stackup_from_board(board, StackupDefaults())

    assert [layer.thickness for layer in stackup.metal_layers] == pytest.approx([0.035, 0.070])
    assert stackup.dielectrics[0].thickness == pytest.approx(0.800)
    assert stackup.dielectrics[0].epsilon_r == pytest.approx(4.2)
    assert stackup.dielectrics[0].loss_tangent == pytest.approx(0.015)
    assert stackup.total_thickness == pytest.approx(0.905)

    joined = "\n".join(notes)
    assert "B.CU" in joined
    assert "F.CU' has no thickness" not in joined


def test_board_with_fewer_than_two_copper_layers_uses_fallback() -> None:
    stackup, notes = stackup_from_board(Board())

    assert [layer.name for layer in stackup.metal_layers] == ["B.CU", "F.CU"]
    assert stackup.total_thickness == pytest.approx(1.67)
    assert any("fewer than two copper" in note for note in notes)


def _four_layer_rows(*, dielectric_thicknesses: tuple[float, ...] | None = None) -> list[Layer]:
    """A top-down 4-layer matrix, optionally with known dielectric thicknesses."""

    rows = [
        Layer(name="F.CU", row=1, type=LayerType.SIGNAL),
        Layer(name="PREPREG", row=2, type=LayerType.DIELECTRIC),
        Layer(name="IN1.CU", row=3, type=LayerType.SIGNAL),
        Layer(name="CORE", row=4, type=LayerType.DIELECTRIC),
        Layer(name="IN2.CU", row=5, type=LayerType.SIGNAL),
        Layer(name="PREPREG2", row=6, type=LayerType.DIELECTRIC),
        Layer(name="B.CU", row=7, type=LayerType.SIGNAL),
    ]
    if dielectric_thicknesses is not None:
        for row, thickness in zip((1, 3, 5), dielectric_thicknesses, strict=True):
            rows[row] = replace(rows[row], thickness=thickness)
    return rows


def test_four_layer_board_with_no_thicknesses_uses_1_6mm_preset() -> None:
    stackup, notes = stackup_from_board(Board(stackup=_four_layer_rows()))

    assert len(stackup.metal_layers) == 4
    assert all(layer.thickness == pytest.approx(0.035) for layer in stackup.metal_layers)
    # Bottom-up: prepreg, core, prepreg from the documented 1.6 mm preset.
    assert [layer.thickness for layer in stackup.dielectrics] == pytest.approx(
        [0.2104, 1.065, 0.2104]
    )
    assert stackup.total_thickness == pytest.approx(1.6258)

    joined = "\n".join(notes)
    assert "4-layer" in joined
    assert "preset" in joined
    # The degenerate 1.6 mm-per-gap build (4.94 mm) must not reappear.
    assert stackup.total_thickness < 2.0


def test_four_layer_known_dielectric_thicknesses_are_honoured() -> None:
    board = Board(stackup=_four_layer_rows(dielectric_thicknesses=(0.1, 0.8, 0.2)))
    stackup, notes = stackup_from_board(board)

    assert [layer.thickness for layer in stackup.dielectrics] == pytest.approx([0.2, 0.8, 0.1])
    assert stackup.total_thickness == pytest.approx(1.24)
    assert not any("preset" in note for note in notes)


def test_two_layer_board_with_no_dielectric_rows_keeps_existing_default() -> None:
    board = Board(
        stackup=[
            Layer(name="F.CU", row=1, type=LayerType.SIGNAL),
            Layer(name="B.CU", row=2, type=LayerType.SIGNAL),
        ]
    )
    stackup, notes = stackup_from_board(board)

    assert len(stackup.metal_layers) == 2
    assert [layer.thickness for layer in stackup.dielectrics] == pytest.approx([1.6])
    assert stackup.total_thickness == pytest.approx(1.67)
    assert not any("preset" in note for note in notes)
