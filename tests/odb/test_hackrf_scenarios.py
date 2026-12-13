"""HackRF real-board strike scenarios snap to the intended nets.

Additive, board-data-optional checks that the committed HackRF scenario files
inject on the micro-USB shield and on an LPC4320 ground pin, and share the same
mid-board GND probe.  Skipped when the gitignored board archive is absent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openemc.board.regions import snap_point
from openemc.board.stackup import stackup_from_board
from openemc.odb import load

REPO_ROOT = Path(__file__).resolve().parents[2]
BOARD = REPO_ROOT / "external/agni-samples/odb/kicad/hackrf-one.odb.tgz"
SCENARIOS = REPO_ROOT / "examples/realboards/hackrf_one"

pytestmark = pytest.mark.skipif(
    not BOARD.is_file(), reason="HackRF ODB++ board data is not present (gitignored)"
)


def _scenario(name: str) -> dict:
    return json.loads((SCENARIOS / name).read_text(encoding="utf-8"))


def _injection(scenario: dict) -> dict:
    injections = [r for r in scenario["regions"] if r["kind"] == "injection"]
    assert len(injections) == 1
    return injections[0]


def _probe(scenario: dict) -> dict:
    probes = [r for r in scenario["regions"] if r["kind"] == "observation"]
    assert len(probes) == 1
    return probes[0]


@pytest.fixture(scope="module")
def snaps() -> dict[str, dict[str, object]]:
    """Snap every scenario pick once; the board import dominates runtime."""

    board = load(BOARD)
    stackup, _ = stackup_from_board(board)
    result: dict[str, dict[str, object]] = {}
    for filename in ("scenario_usb_shield_esd.json", "scenario_mcu_gnd_esd.json"):
        scenario = _scenario(filename)
        injection = _injection(scenario)
        snap = snap_point(
            board,
            injection["x"],
            injection["y"],
            threshold=1.0,
            layer=injection["layer"],
            stackup=stackup,
        )
        assert snap is not None
        result[filename] = {"injection": injection, "snap": snap, "probe": _probe(scenario)}
    return result


@pytest.mark.parametrize(
    ("filename", "net", "component", "pin"),
    [
        ("scenario_usb_shield_esd.json", "/mcu/usb/power/USB_SHIELD", "J1", "6"),
        ("scenario_mcu_gnd_esd.json", "GND", "U23", "134"),
    ],
)
def test_injection_snaps_to_expected_pin(snaps, filename, net, component, pin) -> None:  # type: ignore[no-untyped-def]
    entry = snaps[filename]
    injection = entry["injection"]
    snap = entry["snap"]
    assert snap.layer == injection["layer"] == "C1F"
    assert snap.net == injection["net"] == net
    assert snap.component == injection["component"] == component
    assert snap.pin == injection["pin"] == pin
    assert snap.distance == pytest.approx(0.0)


@pytest.mark.parametrize(
    "filename",
    ["scenario_usb_shield_esd.json", "scenario_mcu_gnd_esd.json"],
)
def test_shared_probe_targets_midboard_gnd(snaps, filename) -> None:  # type: ignore[no-untyped-def]
    probe = snaps[filename]["probe"]
    assert probe["layer"] == "C2"
    assert probe["net"] == "GND"
    assert (probe["x"], probe["y"]) == pytest.approx((120.0, -140.0))
    assert probe["component"] is None and probe["pin"] is None
