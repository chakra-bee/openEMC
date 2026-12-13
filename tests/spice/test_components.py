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


def test_parse_tvs_value_and_extras() -> None:
    assert parse_component_value("5V", kind="tvs") == pytest.approx(5.0)
    assert parse_component_value("7.9V", kind="tvs") == pytest.approx(7.9)
    assert parse_component_value("5.5volt", kind="tvs") == pytest.approx(5.5)
    with pytest.raises(ValueError, match="not valid for a res"):
        parse_component_value("5V", kind="res")

    components = parse_components(
        [
            {
                "refdes": "U15",
                "kind": "tvs",
                "value": "7.9V",
                "at": "injection",
                "cap_pf": 1.2,
                "esd_r_on": 0.9,
            },
            {"refdes": "D2", "kind": "tvs", "value": "5V", "at": "probe"},
        ]
    )
    assert components[0].kind == "tvs"
    assert components[0].value == pytest.approx(7.9)
    assert components[0].effective_cap_pf == pytest.approx(1.2)
    assert components[0].effective_esd_r_on == pytest.approx(0.9)
    # Documented defaults for a TVS without optional parameters.
    assert components[1].effective_cap_pf == pytest.approx(1.0)
    assert components[1].effective_esd_r_on == pytest.approx(1.0)
    assert components[0].as_metadata()["value_text"] == "7.9V"


def test_parse_tvs_rejects_series_and_bad_extras() -> None:
    with pytest.raises(ValueError, match="must use config 'shunt'"):
        parse_components(
            [
                {
                    "refdes": "D1",
                    "kind": "tvs",
                    "value": "5V",
                    "at": "injection",
                    "config": "series",
                }
            ]
        )
    with pytest.raises(ValueError, match="cap_pf must be positive"):
        parse_components(
            [
                {
                    "refdes": "D1",
                    "kind": "tvs",
                    "value": "5V",
                    "at": "injection",
                    "cap_pf": 0,
                }
            ]
        )


def test_tvs_overlay_emits_diode_cap_and_model() -> None:
    components = parse_components(
        [
            {
                "refdes": "U15",
                "kind": "tvs",
                "value": "7.9V",
                "at": "injection",
                "cap_pf": 1.2,
                "esd_r_on": 0.9,
            }
        ]
    )
    overlay = build_overlay(components, inj_node="inj", ref_node="0", probe_node="prb")
    text = "\n".join(overlay.lines)
    # Anode at the reference, cathode at the signal node: positive-strike clamp.
    assert "DU15 0 inj DU15_TVSMOD" in text
    assert "CDU15 inj 0 1.2e-12" in text
    assert ".model DU15_TVSMOD D(BV=7.9 IBV=0.001 RS=0.9 CJO=0)" in text
    assert overlay.save_vectors == ("@du15[id]",)


def test_default_deck_is_byte_identical_with_empty_overlay() -> None:
    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    default = build_esd_deck(text, gun=Gun(), options=EsdDeckOptions())
    empty = build_esd_deck(text, gun=Gun(), options=EsdDeckOptions(), components=[])
    assert default == empty
    assert ".save" not in default
    assert "v(inj)" in default


def test_named_probe_overlay_attaches_shunt_at_that_probe() -> None:
    components = parse_components(
        [
            {
                "refdes": "C7",
                "kind": "cap",
                "value": "100n",
                "at": "probe",
                "at_probe": "VDD",
                "config": "shunt",
            }
        ]
    )
    overlay = build_overlay(
        components,
        inj_node="inj",
        ref_node="0",
        probe_node="prb_gnd",
        probe_nodes={"VDD": "prb_vdd", "GND": "prb_gnd"},
    )
    assert "C7 prb_vdd 0 1e-07" in "\n".join(overlay.lines)
    assert dict(overlay.probe_board_nodes) == {
        "VDD": "prb_vdd",
        "GND": "prb_gnd",
    }


def test_named_probe_overlay_rejects_unknown_or_series_placement() -> None:
    unknown = parse_components(
        [
            {
                "refdes": "C7",
                "kind": "cap",
                "value": "100n",
                "at": "probe",
                "at_probe": "MISSING",
            }
        ]
    )
    with pytest.raises(ValueError, match="not one of the probe names"):
        build_overlay(
            unknown,
            inj_node="inj",
            ref_node="0",
            probe_node="prb",
            probe_nodes={"VDD": "prb_vdd"},
        )

    with pytest.raises(ValueError, match="config 'shunt'"):
        parse_components(
            [
                {
                    "refdes": "R7",
                    "kind": "res",
                    "value": "1k",
                    "at": "probe",
                    "at_probe": "VDD",
                    "config": "series",
                }
            ]
        )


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


@requires_ngspice
def test_tvs_clamps_esd_injection_and_shunts_current(tmp_path) -> None:
    """A 5 V TVS clamps a 4 kV gun that would otherwise drive the node to 1.2 kV."""

    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    gun = Gun(v0_v=4000.0)
    components = parse_components(
        [{"refdes": "D1", "kind": "tvs", "value": "5V", "at": "injection"}]
    )

    bare = Runner().run(
        build_esd_deck(text, gun=gun, options=EsdDeckOptions()),
        tmp_path / "bare",
    )
    tvs = Runner().run(
        build_esd_deck(text, gun=gun, options=EsdDeckOptions(), components=components),
        tmp_path / "tvs",
    )

    bare_peak = float(np.max(np.abs(bare.voltage("inj"))))
    tvs_peak = float(np.max(np.abs(tvs.voltage("inj"))))
    assert bare_peak > 1000.0
    # BV + I*RS: 5 V + ~12 A * 1 ohm, with margin.
    assert 5.0 <= tvs_peak < 25.0
    assert tvs_peak < 0.05 * bare_peak

    # The clamp carries essentially all the gun current at the plateau.
    tvs_current = tvs.vector("@d1[id]")
    shunt_peak = float(np.max(np.abs(tvs_current)))
    assert shunt_peak > 5.0
    # KCL check on the known 150 ohm divider at t = 100 ns: the extra current
    # can only flow through the TVS (the 1 pF cap is negligible there).
    time = tvs.time_s
    sample = int(np.argmin(np.abs(time - 100e-9)))
    gun_current = float(tvs.vector("i(vgsense)")[sample])
    board_current = float(tvs.voltage("inj")[sample]) / 150.0
    derived_shunt = gun_current - board_current
    assert derived_shunt == pytest.approx(abs(float(tvs_current[sample])), rel=0.05)

    # The probe is driven by the same clamp and is no longer kilovolt-scale.
    assert float(np.max(np.abs(tvs.voltage("prb")))) < 0.05 * float(
        np.max(np.abs(bare.voltage("prb")))
    )


@requires_ngspice
def test_tvs_off_state_capacitance_loads_the_port(tmp_path) -> None:
    """Below breakdown the TVS is an open diode plus its shunt capacitance."""

    from openemc.spice.netlist_writer import deck as write_deck

    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    components = parse_components(
        [
            {
                "refdes": "D1",
                "kind": "tvs",
                "value": "5V",
                "at": "injection",
                "cap_pf": 10.0,
            }
        ]
    )
    overlay = build_overlay(components, inj_node="inj", ref_node="0", probe_node="prb")

    def ac_deck(extra_lines):
        body = [
            *text.splitlines(),
            *extra_lines,
            "Iac 0 inj AC 1",
            "Xboard inj 0 prb 0 OPENEMC_BOARD",
            "Rpr prb 0 1e12",
        ]
        return write_deck(
            title="TVS off-state capacitance",
            body_lines=body,
            controls=[
                "set filetype=ascii",
                "ac dec 20 1e6 1e9",
                "write ac.vraw v(inj)",
            ],
        )

    bare = Runner().run(ac_deck([]), tmp_path / "ac_bare")
    tvs = Runner().run(ac_deck(overlay.lines), tmp_path / "ac_tvs")
    # 10 pF at 1 GHz is ~16 ohm, in parallel with the 150 ohm divider: a clear
    # drop that can only come from the off-state capacitor.  CJO=0 in the model
    # prevents double counting.
    assert float(np.abs(tvs.voltage("inj")[-1])) < 0.5 * float(
        np.abs(bare.voltage("inj")[-1])
    )
    assert ".model" in "\n".join(overlay.lines)
    assert "CJO=0" in "\n".join(overlay.lines)
