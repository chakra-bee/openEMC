"""Netlist/fromto parsing and net-to-region binding tests."""

from __future__ import annotations

import pytest

from openemc.odb import load
from openemc.odb.archive import open_archive
from openemc.odb.netlist import parse_netlist
from tests.odb.conftest import SAMPLE_TGZ


def test_v8_netlist_names_points_and_flags() -> None:
    text = """\
UNITS=MM
H optimize n staggered n
$0 $NONE$
$1 GND
$2 SIG_A
#
#Netlist points
#
1 0.002 4.31 -4.045 T e e staggered 0 0 0
1 0.002 4.27 -3.893 B m c v ld=17
2 0 2.5 3.2 T 1.2 0.6 e s
"""
    netlist = parse_netlist(text)
    assert netlist.units == "MM"
    assert [net.name for net in netlist.nets] == ["$NONE$", "GND", "SIG_A"]
    gnd = netlist.net("GND")
    assert gnd is not None
    assert len(gnd.points) == 2
    first, second = gnd.points
    assert (first.x, first.y) == pytest.approx((4.31, -4.045))
    assert first.side == "T"
    assert first.end_point is True
    # Second point is a mid-point, covered by mask, a via, on layer id 17.
    assert second.side == "B"
    assert second.end_point is False
    assert second.exposure == "c"
    assert second.via is True
    assert second.layer_id == "17"
    sig = netlist.net("SIG_A")
    assert sig is not None
    assert sig.points[0].attributes["width"] == pytest.approx(1.2)
    assert sig.points[0].attributes["height"] == pytest.approx(0.6)


def test_netlist_inch_units_are_converted() -> None:
    text = "UNITS=INCH\n$1 N\n1 0.002 1.0 2.0 T e e\n"
    net = parse_netlist(text).nets[0]
    assert net.points[0].x == pytest.approx(25.4)
    assert net.points[0].y == pytest.approx(50.8)


def test_classic_net_and_fromto_dialect() -> None:
    text = """\
UNITS=MM
$1 GND
net GND
fromto R1-1 U1-2
net VCC
fromto C1-1 U1-8
"""
    netlist = parse_netlist(text)
    gnd = netlist.net("GND")
    vcc = netlist.net("VCC")
    assert gnd is not None and vcc is not None
    assert gnd.fromtos == [("R1-1", "U1-2")]
    assert vcc.fromtos == [("C1-1", "U1-8")]


def test_truncated_and_extension_records_are_ignored_gracefully() -> None:
    text = """\
UNITS=MM
$1 GND
1 0.002
1 e by=c ld=17
garbage line
"""
    warnings: list[str] = []
    netlist = parse_netlist(text, warnings=warnings)
    assert netlist.nets[0].name == "GND"
    assert netlist.nets[0].points == []
    assert any("truncated" in warning for warning in warnings)


def test_reader_binds_component_pins_to_nets(job) -> None:
    board = load(job)
    gnd = board.net("GND")
    sig = board.net("SIG")
    assert gnd is not None and sig is not None
    assert [pin.name for pin in gnd.pins] == ["R1-1"]
    assert [pin.name for pin in sig.pins] == ["R1-2"]
    assert gnd.points and gnd.points[0].via


@pytest.mark.skipif(not SAMPLE_TGZ.exists(), reason="official ODB++ sample not downloaded")
def test_official_sample_netlist() -> None:
    archive = open_archive(SAMPLE_TGZ)
    text = archive.read_text("steps/cellular_flip-phone/netlists/cadnet/netlist")
    netlist = parse_netlist(text, "INCH")
    assert len(netlist.nets) > 100
    gnd = netlist.net("GND")
    assert gnd is not None
    assert len(gnd.points) > 100
    assert any(point.via for point in gnd.points)
