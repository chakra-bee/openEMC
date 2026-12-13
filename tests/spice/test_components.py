"""User component overlay: value parsing, schema validation and deck wiring."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.spice import (
    EsdDeckOptions,
    Gun,
    Runner,
    build_board_subcircuit,
    build_esd_deck,
    build_overlay,
    parse_component_value,
    parse_components,
)
from tests.spice.conftest import requires_ngspice
from tests.spice.test_subckt import _resistive_divider_network


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("47", 47.0),
        ("4k7", 4.7e3),
        ("1n5", 1.5e-9),
        ("100n", 100e-9),
        ("1u", 1e-6),
        ("2.2u", 2.2e-6),
        ("10m", 10e-3),
        ("2M", 2e6),
        ("100nF", 100e-9),
        ("2.2uF", 2.2e-6),
        ("1.5nF", 1.5e-9),
        ("330R", 330.0),
        ("4.7kΩ", 4700.0),
        ("47ohm", 47.0),
        ("10mH", 10e-3),
        ("1H", 1.0),
        ("1e-6", 1e-6),
    ],
)
def test_parse_component_value(text: str, expected: float) -> None:
    assert parse_component_value(text) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize("bad", ["", "abc", "4k.7", "0", "0R", "-1k", "1.5k5", "10x"])
def test_parse_component_value_rejects_bad_values(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_component_value(bad)


def test_parse_component_value_validates_units_against_kind() -> None:
    assert parse_component_value("100nF", kind="cap") == pytest.approx(100e-9)
    assert parse_component_value("100n", kind="cap") == pytest.approx(100e-9)
    assert parse_component_value("4k7", kind="res") == pytest.approx(4700.0)
    with pytest.raises(ValueError, match="not valid for a res"):
        parse_component_value("100nF", kind="res")
    with pytest.raises(ValueError, match="not valid for a cap"):
        parse_component_value("10mH", kind="cap")


def test_parse_components_schema_and_warnings() -> None:
    warnings: list[str] = []
    components = parse_components(
        [
            {
                "refdes": "C1",
                "kind": "cap",
                "value": "100n",
                "at": "injection",
                "config": "shunt",
                "net": "GND",
                "extra": 1,
            },
            {"refdes": "R2", "kind": "resistor", "value": "4k7", "at": "probe"},
        ],
        warnings=warnings,
    )
    assert [c.refdes for c in components] == ["C1", "R2"]
    assert components[0].value == pytest.approx(100e-9)
    assert components[0].net == "GND"
    assert components[1].config == "shunt"  # documented default
    assert any("unknown key" in message for message in warnings)


def test_parse_components_rejects_invalid_fields() -> None:
    with pytest.raises(ValueError, match="kind"):
        parse_components([{"refdes": "X1", "kind": "diode", "value": "1", "at": "injection"}])
    with pytest.raises(ValueError, match="at must be"):
        parse_components([{"refdes": "C1", "kind": "cap", "value": "1n", "at": "middle"}])
    with pytest.raises(ValueError, match="duplicate"):
        parse_components(
            [
                {"refdes": "C1", "kind": "cap", "value": "1n", "at": "injection"},
                {"refdes": "C1", "kind": "cap", "value": "2n", "at": "probe"},
            ]
        )
    with pytest.raises(ValueError, match="refdes"):
        parse_components([{"refdes": "1C", "kind": "cap", "value": "1n", "at": "injection"}])


def test_overlay_netlist_places_components_at_board_side_nodes() -> None:
    components = parse_components(
        [
            {"refdes": "R1", "kind": "res", "value": "4k7", "at": "injection", "config": "series"},
            {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"},
            {"refdes": "C2", "kind": "cap", "value": "10n", "at": "probe", "config": "shunt"},
        ]
    )
    overlay = build_overlay(
        components, inj_node="inj", ref_node="0", probe_node="prb"
    )
    assert overlay.inj_board_node != "inj"
    assert overlay.probe_board_node == "prb"
    text = "\n".join(overlay.lines)
    # Series element goes from the gun node to the board node; the shunt sits
    # at the board-side node.
    assert f"R1 inj {overlay.inj_board_node} 4700" in text
    assert f"C1 {overlay.inj_board_node} 0 1e-07" in text
    assert "C2 prb 0 1e-08" in text


def test_default_deck_is_unchanged_without_components() -> None:
    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    deck = build_esd_deck(text, gun=Gun(), options=EsdDeckOptions())
    assert "Xboard inj 0 prb 0 OPENEMC_BOARD" in deck
    assert "inj_b" not in deck
    assert "user component overlay" not in deck


def test_overlay_deck_wires_series_and_shunt() -> None:
    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    components = parse_components(
        [
            {"refdes": "R1", "kind": "res", "value": "4k7", "at": "injection", "config": "series"},
            {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"},
        ]
    )
    deck = build_esd_deck(
        text, gun=Gun(), options=EsdDeckOptions(), components=components
    )
    assert "* --- user component overlay ---" in deck
    assert "R1 inj inj_b 4700" in deck
    assert "C1 inj_b 0 1e-07" in deck
    assert "Xboard inj_b 0 prb 0 OPENEMC_BOARD" in deck


def _uniform_magnitude_at(time_s: np.ndarray, values: np.ndarray, cut_hz: float) -> float:
    """RMS spectral magnitude above *cut_hz* on a uniform resampling."""

    dt = 20e-12
    grid = np.arange(0.0, float(time_s[-1]), dt)
    resampled = np.interp(grid, time_s, values)
    spectrum = np.abs(np.fft.rfft(resampled))
    frequency = np.fft.rfftfreq(grid.size, d=dt)
    band = spectrum[frequency >= cut_hz]
    return float(np.sqrt(np.mean(band**2))) if band.size else 0.0


@requires_ngspice
def test_injection_overlay_changes_the_esd_response(tmp_path) -> None:
    """A decap reduces the high-frequency injection drive; a series R attenuates."""

    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    gun = Gun(v0_v=4000.0)

    def run(components):
        deck = build_esd_deck(
            text, gun=gun, options=EsdDeckOptions(), components=components
        )
        return Runner().run(deck, tmp_path / (components[0].refdes if components else "bare"))

    bare = run([])
    shunt = run(
        parse_components(
            [{"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"}]
        )
    )
    series = run(
        parse_components(
            [{"refdes": "R1", "kind": "res", "value": "4k7", "at": "injection", "config": "series"}]
        )
    )

    bare_hf = _uniform_magnitude_at(bare.time_s, bare.voltage("inj"), 50e6)
    shunt_hf = _uniform_magnitude_at(shunt.time_s, shunt.voltage("inj"), 50e6)
    assert shunt_hf < 0.2 * bare_hf, "100 nF injection decap must reduce the HF drive"

    bare_probe = float(np.max(np.abs(bare.voltage("prb"))))
    shunt_probe = float(np.max(np.abs(shunt.voltage("prb"))))
    series_probe = float(np.max(np.abs(series.voltage("prb"))))
    assert shunt_probe < bare_probe
    assert series_probe < 0.25 * bare_probe, "4k7 series injection resistor must attenuate"


def test_probe_overlay_is_recorded_but_open_circuit_probe_is_ideal() -> None:
    """Probe-port overlays are wired; the open-circuit model has zero output Z."""

    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    components = parse_components(
        [{"refdes": "C9", "kind": "cap", "value": "1n", "at": "probe", "config": "shunt"}]
    )
    deck = build_esd_deck(
        text, gun=Gun(), options=EsdDeckOptions(), components=components
    )
    assert "C9 prb 0 1e-09" in deck
