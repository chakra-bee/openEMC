"""Matrix/stackup parsing tests (synthetic fixtures + optional real samples)."""

from __future__ import annotations

import pytest

from openemc.odb.archive import open_archive
from openemc.odb.matrix import parse_matrix
from openemc.odb.model import LayerType
from tests.odb.conftest import SAMPLE_KICAD_ZIP, SAMPLE_TGZ


def test_matrix_parses_ordered_stackup() -> None:
    text = """\
UNITS=MM
STEP { COL=2 NAME=PANEL }
STEP { COL=1 NAME=PCB }
LAYER {
    ROW=4
    CONTEXT=BOARD
    TYPE=POWER_GROUND
    NAME=GND_PLANE
    POLARITY=POSITIVE
    COLOR=999900
}
LAYER {
    ROW=2
    CONTEXT=BOARD
    TYPE=SIGNAL
    NAME=TOP
    POLARITY=POSITIVE
}
LAYER {
    ROW=3
    CONTEXT=BOARD
    TYPE=DIELECTRIC
    NAME=CORE
    DIELECTRIC=4.6
    DIELECTRIC_NAME=FR4 CORE
    MATERIAL=FR4
    THICKNESS=1.55
    DIELECTRIC_TYPE=CORE
    COLOR=208020
}
LAYER {
    ROW=1
    CONTEXT=BOARD
    TYPE=COMPONENT
    NAME=COMP_+_TOP
    POLARITY=POSITIVE
}
"""
    matrix = parse_matrix(text, "MM")
    assert matrix.steps == ["PCB", "PANEL"]
    assert [layer.name for layer in matrix.layers] == ["COMP_+_TOP", "TOP", "CORE", "GND_PLANE"]
    assert [layer.row for layer in matrix.layers] == [1, 2, 3, 4]
    assert matrix.layers[0].type is LayerType.COMPONENT
    assert matrix.layers[1].type is LayerType.SIGNAL
    core = matrix.layers[2]
    assert core.type is LayerType.DIELECTRIC
    assert core.thickness == pytest.approx(1.55)
    assert core.dielectric_constant == pytest.approx(4.6)
    assert core.material == "FR4"
    assert core.dielectric_type == "CORE"
    assert core.color == "208020"
    assert matrix.layers[3].type is LayerType.PLANE


def test_matrix_inch_thickness_is_converted_to_mm() -> None:
    text = """\
UNITS=INCH
LAYER {
    ROW=1
    CONTEXT=BOARD
    TYPE=DIELECTRIC
    NAME=FR4
    THICKNESS=0.005
    DIELECTRIC=4.2
}
"""
    matrix = parse_matrix(text, "MM")
    layer = matrix.layers[0]
    assert layer.thickness == pytest.approx(0.005 * 25.4)
    assert matrix.units == "INCH"


def test_matrix_missing_units_uses_default() -> None:
    text = "LAYER { ROW=1 CONTEXT=BOARD TYPE=SIGNAL NAME=TOP }"
    matrix = parse_matrix(text, "INCH")
    assert matrix.layers[0].name == "TOP"
    # No thickness in this record: must stay unknown, not invented.
    assert matrix.layers[0].thickness is None


def test_matrix_empty_and_malformed_is_permissive() -> None:
    assert parse_matrix("", "MM").layers == []
    matrix = parse_matrix("LAYER { ROW=1 TYPE=SIGNAL }\nLAYER { ROW=2 NAME=X TYPE=SIGNAL }", "MM")
    assert [layer.name for layer in matrix.layers] == ["X"]


@pytest.mark.skipif(not SAMPLE_TGZ.exists(), reason="official ODB++ sample not downloaded")
def test_official_sample_matrix() -> None:
    archive = open_archive(SAMPLE_TGZ)
    text = archive.read_text("matrix/matrix")
    matrix = parse_matrix(text, "INCH")
    assert len(matrix.layers) > 10
    names = {layer.name for layer in matrix.layers}
    assert {"SIGNAL_1", "DIELECTRIC_3", "PLANE_4"} <= names
    assert matrix.steps == ["CELLULAR_FLIP-PHONE"]
    assert any(layer.type is LayerType.DIELECTRIC for layer in matrix.layers)
    # Matrix v8 deliberately carries no physical thickness/er.
    assert all(layer.thickness is None for layer in matrix.layers)


@pytest.mark.skipif(not SAMPLE_KICAD_ZIP.exists(), reason="KiCad example archive missing")
def test_kicad_matrix_layer_types() -> None:
    archive = open_archive(SAMPLE_KICAD_ZIP)
    matrix = parse_matrix(archive.read_text("matrix/matrix"), "MM")
    assert [layer.name for layer in matrix.layers][:3] == [
        "COMP_+_TOP",
        "F.SILKSCREEN",
        "F.PASTE",
    ]
    f_cu = next(layer for layer in matrix.layers if layer.name == "F.CU")
    assert f_cu.type is LayerType.SIGNAL
    drill = next(layer for layer in matrix.layers if layer.type is LayerType.DRILL)
    assert drill.start_name == "F.CU"
    assert drill.end_name == "B.CU"
    assert drill.thickness is None
