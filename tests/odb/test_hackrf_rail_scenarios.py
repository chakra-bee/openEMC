"""HackRF rail-observation scenarios: strike, probe and overlay targets.

Additive, board-data-optional checks that the rail scenarios reuse the
USB-shield strike verbatim, snap each rail probe to the intended net/pin, and
carry the documented decap overlay.  Skipped when the gitignored board archive
is absent.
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

#: Rail scenario -> (probe layer, probe net, component, pin).
RAIL_PROBES: dict[str, tuple[str, str, str | None, str | None]] = {
    "scenario_shield_vbus.json": ("C1F", "Net-(FB1-Pad1)", "J1", "12"),
    "scenario_shield_vcc.json": ("C1F", "VCC", "U23", "4"),
    "scenario_shield_vcc_nodecap.json": ("C1F", "VCC", "U23", "4"),
    "scenario_shield_vcc_entrycap.json": ("C1F", "VCC", "U23", "4"),
    "scenario_shield_vaa.json": ("C3", "VAA", None, None),
    "scenario_shield_vaa_nodecap.json": ("C3", "VAA", None, None),
}

pytestmark = pytest.mark.skipif(
    not BOARD.is_file(), reason="HackRF ODB++ board data is not present (gitignored)"
)


def _scenario(name: str) -> dict:
    return json.loads((SCENARIOS / name).read_text(encoding="utf-8"))


def _region(scenario: dict, kind: str) -> dict:
    matches = [r for r in scenario["regions"] if r["kind"] == kind]
    assert len(matches) == 1
    return matches[0]


@pytest.fixture(scope="module")
def board_and_stackup():
    board = load(BOARD)
    stackup, _ = stackup_from_board(board)
    return board, stackup


def test_rail_scenarios_reuse_the_shield_strike_verbatim() -> None:
    reference = _region(_scenario("scenario_usb_shield_esd.json"), "injection")
    for filename in RAIL_PROBES:
        scenario = _scenario(filename)
        injection = _region(scenario, "injection")
        for key in ("x", "y", "layer", "net", "component", "pin", "radius"):
            assert injection[key] == reference[key], f"{filename}: injection {key}"
        # Identical coupling window and gun; only the probe/overlay may differ.
        assert scenario["em"] == _scenario("scenario_usb_shield_esd.json")["em"]
        assert scenario["spice"]["voltage_kv"] == 4.0


@pytest.mark.parametrize("filename", sorted(RAIL_PROBES))
def test_rail_probe_snaps_to_the_documented_node(board_and_stackup, filename) -> None:
    board, stackup = board_and_stackup
    probe = _region(_scenario(filename), "observation")
    layer, net, component, pin = RAIL_PROBES[filename]
    snap = snap_point(
        board,
        probe["x"],
        probe["y"],
        threshold=1.0,
        layer=layer,
        stackup=stackup,
    )
    assert snap is not None
    assert snap.layer == layer
    assert snap.net == net
    assert snap.component == component
    assert snap.pin == pin
    assert snap.distance == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("filename", "at", "value"),
    [
        ("scenario_shield_vcc.json", "probe", "1.4u"),
        ("scenario_shield_vaa.json", "probe", "140n"),
        ("scenario_shield_vcc_entrycap.json", "injection", "100n"),
    ],
)
def test_decap_overlays_are_the_documented_values(filename, at, value) -> None:
    components = _scenario(filename)["spice"]["components"]
    assert len(components) == 1
    component = components[0]
    assert component["kind"] == "cap"
    assert component["config"] == "shunt"
    assert component["at"] == at
    assert component["value"] == value


@pytest.mark.parametrize(
    "filename", ["scenario_shield_vbus.json", "scenario_shield_vcc_nodecap.json",
                 "scenario_shield_vaa_nodecap.json"]
)
def test_nodecap_baselines_have_no_overlay(filename) -> None:
    assert "components" not in _scenario(filename)["spice"]
