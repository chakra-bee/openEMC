"""Component placement, BOM, package and pin-to-net tests."""

from __future__ import annotations

import pytest

from openemc.odb.components import (
    attach_packages,
    net_pin_map,
    parse_components,
    parse_eda_net_names,
    parse_eda_packages,
    remap_pin_net_indices,
)
from openemc.odb.model import BBox

COMPONENTS = """\
UNITS=MM
@0 .comp_mount_type
&0 SMT
# CMP 0
CMP 3 4.7 -13.0 90 N J1 openEMC_Conn ;0=1
PRP Value 'Conn_01x04'
PRP Description 'A, comma, value'
TOP 1 4.7 -10.0 90 N 1 0 1
TOP 2 4.7 -12.0 90 N 2 0 2
CPN C-1
PKG Conn_01x04_Test
VPL_MPN ABC-123
#
"""

EDA = """\
UNITS=MM
PKG Conn_01x04_Test 2.0 -0.98 -5.25 0.98 3.41;
PIN 1 S 0.0 3.0 0 E S
PIN 2 S 0.0 1.0 0 E S
"""


def test_component_placement_properties_and_pins() -> None:
    parsed = parse_components(COMPONENTS, "MM", side="top", layer="comp_+_top")
    assert len(parsed.components) == 1
    component = parsed.components[0]
    assert component.refdes == "J1"
    assert component.part == "openEMC_Conn"
    assert component.package_index == 3
    assert (component.x, component.y) == pytest.approx((4.7, -13.0))
    assert component.rotation == pytest.approx(90.0)
    assert component.side == "top"
    assert component.attributes[".comp_mount_type"] == 1
    assert component.properties["Value"] == "Conn_01x04"
    assert component.properties["Description"] == "A, comma, value"
    assert component.bom["CPN"] == "C-1"
    assert component.package == "Conn_01x04_Test"
    assert [pin.number for pin in component.pins] == ["1", "2"]
    assert [pin.net_index for pin in component.pins] == [1, 2]
    assert component.pins[0].position.x == pytest.approx(4.7)


def test_eda_net_names_keep_declaration_order() -> None:
    text = """\
UNITS=MM
NET $NONE$
NET GND
NET /mcu/usb/power/USB_SHIELD
NET Net-(J1-Pad3)
PKG PART 0 0 0 1 1;
"""
    assert parse_eda_net_names(text) == [
        "$NONE$",
        "GND",
        "/mcu/usb/power/USB_SHIELD",
        "Net-(J1-Pad3)",
    ]
    assert parse_eda_net_names("UNITS=MM\nPKG PART 0 0 0 1 1;\n") == []


def test_pin_net_indices_remap_from_eda_order_to_cadnet_serial() -> None:
    parsed = parse_components(
        "UNITS=MM\nCMP 0 5 5 0 N J1 PART\n"
        "TOP 0 4 5 0 N 2 0 1\n"
        "TOP 1 6 5 0 N 3 0 2\n",
        "MM",
    )
    # eda/data lists an extra PWR net, so SIG1 is its third declaration while
    # the cadnet netlist gives it $2.
    names = ["$NONE$", "PWR", "SIG1", "SIG2"]
    changed = remap_pin_net_indices(parsed.components, names, {"PWR": 3, "SIG1": 2, "SIG2": 4})
    assert changed == 1
    assert [pin.net_index for pin in parsed.components[0].pins] == [2, 4]
    assert set(net_pin_map(parsed.components, 5)) == {2, 4}


def test_eda_packages_and_attachment() -> None:
    packages = parse_eda_packages(EDA, "MM")
    assert list(packages) == [0]
    package = packages[0]
    assert package.name == "Conn_01x04_Test"
    assert package.bounds == BBox(-0.98, -5.25, 0.98, 3.41)
    assert [pin.number for pin in package.pins] == ["1", "2"]

    parsed = parse_components(COMPONENTS, "MM")
    attach_packages(parsed.components, packages)
    component = parsed.components[0]
    assert component.package_bounds == BBox(-0.98, -5.25, 0.98, 3.41)


def test_package_pin_fallback_rotates_and_translates() -> None:
    parsed = parse_components(
        "UNITS=MM\nCMP 0 10 20 90 N U1 PART\n",
        "MM",
    )
    packages = parse_eda_packages(EDA, "MM")
    # Remove TOP-derived pins so the package fallback is exercised.
    attach_packages(parsed.components, packages)
    component = parsed.components[0]
    assert len(component.pins) == 2
    # Package pin 1 is at (0, 3); 90 deg clockwise then translate (10, 20).
    assert component.pins[0].x == pytest.approx(13.0)
    assert component.pins[0].y == pytest.approx(20.0)


def test_net_pin_map() -> None:
    parsed = parse_components(COMPONENTS, "MM")
    mapping = net_pin_map(parsed.components, net_count=3)
    assert sorted(mapping) == [1, 2]
    assert mapping[1][0].number == "1"
    # Out-of-range net indices are ignored.
    assert net_pin_map(parsed.components, net_count=2) == {1: mapping[1]}


def test_malformed_component_file_warns_without_crashing() -> None:
    warnings: list[str] = []
    parsed = parse_components("UNITS=MM\nCMP broken\nCMP 1 a b c N X Y\n", warnings=warnings)
    assert parsed.components == []
    assert any("truncated CMP" in warning for warning in warnings)
