"""Attribute files, step headers and profile/outline tests."""

from __future__ import annotations

import pytest

from openemc.odb.attributes import (
    apply_layer_attributes,
    board_thickness_from_attributes,
    parse_assignments,
    parse_attrlist,
    parse_profile,
    parse_stephdr,
)
from openemc.odb.model import Layer, LayerType


def test_attrlist_parsing_and_units() -> None:
    attrs = parse_attrlist(
        """\
UNITS=INCH
.dielectric_constant = 3.4
.loss_tangent=0.02
.layer_dielectric = 0.00255906
.comment = dielectric layer
"""
    )
    assert attrs["UNITS"] == "INCH"
    assert attrs[".dielectric_constant"] == 3.4
    assert attrs[".loss_tangent"] == 0.02
    assert attrs[".comment"] == "dielectric layer"


def test_layer_attributes_enrich_missing_matrix_data() -> None:
    layer = Layer(name="DIELECTRIC_1", type=LayerType.DIELECTRIC)
    apply_layer_attributes(
        layer,
        {
            "UNITS": "INCH",
            ".dielectric_constant": "3.4",
            ".loss_tangent": "0.02",
            ".layer_dielectric": "0.00255906",
            ".dielectric_name": "FR4 CORE",
        },
        "INCH",
    )
    assert layer.dielectric_constant == pytest.approx(3.4)
    assert layer.loss_tangent == pytest.approx(0.02)
    assert layer.thickness == pytest.approx(0.00255906 * 25.4)
    assert layer.material == "FR4 CORE"


def test_copper_thickness_mil_heuristic() -> None:
    layer = Layer(name="F.CU", type=LayerType.SIGNAL)
    apply_layer_attributes(layer, {"UNITS": "INCH", ".copper_thickness": "1"}, "INCH")
    assert layer.thickness == pytest.approx(0.0254)


def test_board_thickness_attribute_heuristics() -> None:
    assert board_thickness_from_attributes(
        {".board_thickness": "0.0547402"}, "INCH"
    ) == pytest.approx(0.0547402 * 25.4)
    assert board_thickness_from_attributes({".board_thickness": "62.5"}, "INCH") == pytest.approx(
        62.5 * 0.0254
    )
    assert board_thickness_from_attributes({".board_thickness": "1600"}, "MM") == pytest.approx(1.6)
    assert board_thickness_from_attributes({".board_thickness": "1.6"}, "MM") == pytest.approx(1.6)
    assert board_thickness_from_attributes({}, "MM") is None


def test_assignment_trailer_uid_and_boolean() -> None:
    names = {0: ".smd", 1: ".geometry", 2: ".pad_usage"}
    strings = {0: "moire"}
    attributes, uid = parse_assignments("0;1=0;2=1;ID=42", names, strings)
    assert attributes[".smd"] is True
    assert attributes[".geometry"] == "moire"
    assert attributes[".pad_usage"] == 1
    assert uid == "42"


def test_step_header_parsing() -> None:
    header = parse_stephdr("UNITS=MM\nX_ORIGIN=1\nY_ORIGIN=2\n")
    assert header == {"UNITS": "MM", "X_ORIGIN": "1", "Y_ORIGIN": "2"}


def test_profile_parsing() -> None:
    profile = """\
UNITS=MM
F 1
S P 0
OB 0 0 I
OS 10 0
OS 10 5
OS 0 5
OS 0 0
OE
OB 2 2 H
OS 3 2
OS 3 3
OS 2 3
OS 2 2
OE
SE
"""
    outline = parse_profile(profile, "MM")
    assert len(outline.contours) == 2
    assert outline.bbox.width == pytest.approx(10.0)
    assert outline.bbox.height == pytest.approx(5.0)
    assert outline.area == pytest.approx(50.0 - 1.0)


def test_profile_legacy_dialect() -> None:
    profile = """\
UNITS=INCH
S P 0 1
0 0
1 0
1 1
0 1
0 0
"""
    outline = parse_profile(profile, "INCH")
    assert outline.bbox.width == pytest.approx(25.4)
    assert outline.bbox.height == pytest.approx(25.4)
