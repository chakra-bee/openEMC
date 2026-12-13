"""IEC 61000-4-5 surge and IEC 61000-4-4 EFT source-model tests.

The surge tests check the physical combination-wave generator against the two
IEC waveform definitions (1.2/50 us open-circuit voltage, 8/20 us short-circuit
current) and integrate the short-circuit current to compare the delivered
charge with the 0.6 uC IEC 61000-4-2 event.  The EFT tests check the pulse
count, repetition interval, per-pulse rise/width and charge.  The final demo
puts a 10 uF decoupling capacitor on a synthetic rail and shows the
``dV = Q/C`` brown-out mechanism: volts for a surge, millivolts for ESD.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from openemc.spice import (
    DEFAULT_SURGE_TSTEP_S,
    DEFAULT_SURGE_TSTOP_S,
    EFT_STANDARD_BURST_DURATION_S,
    EftBurst,
    EsdDeckOptions,
    Gun,
    Runner,
    Surge,
    build_board_subcircuit,
    build_esd_deck,
    build_source_load_deck,
    eft_burst_source,
    parse_components,
    surge_source,
)
from openemc.spice.netlist_writer import fmt
from tests.spice.conftest import requires_ngspice
from tests.spice.test_subckt import _resistive_divider_network

#: Nameplate charge of the IEC 61000-4-2 event used throughout the project
#: (150 pF at 4 kV); the 150 ns delivered charge is 0.572 uC.
ESD_CHARGE_C = 150e-12 * 4000.0

#: SHA-256 of the pre-source-dispatch default deck for the synthetic divider
#: board below.  Captured before the surge/EFT sources were added, so this is a
#: regression guard for "the default path is byte-identical".
_DEFAULT_DECK_SHA256 = "6f0e02592cc47a60239f5dc486507ab1d37bf21656063cd3cd7a88ec7443b3eb"


def _synthetic_board_text() -> str:
    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network, fmax=1e9)
    return text


def _synthetic_rail_board_text(rail_ohm: float = 50.0) -> str:
    """The fitted divider board with a finite series impedance at the probe.

    The vector-fitted board subcircuit realises ``Z11``/``Z21`` and drives the
    probe from an ideal voltage source (the probe port is open), so a shunt at
    the probe would be an ideal-source load.  A small wrapper adds the rail
    impedance the decoupling capacitor actually sees; the fitted model is
    embedded unchanged under a second name.
    """

    freq = np.logspace(5, 9, 101)
    network, _ = _resistive_divider_network(freq)
    fitted, _ = build_board_subcircuit(network, fmax=1e9, name="OPENEMC_BOARD_FIT")
    wrapper = (
        ".SUBCKT OPENEMC_BOARD inj ref prb pref\n"
        "Xfit inj ref prb_int pref OPENEMC_BOARD_FIT\n"
        f"Rrail prb_int prb {rail_ohm:.15g}\n"
        ".ENDS OPENEMC_BOARD\n"
    )
    return wrapper + fitted


def _virtual_front(
    t: np.ndarray,
    y: np.ndarray,
    *,
    lower: float,
    upper: float,
    multiplier: float,
) -> tuple[float, float]:
    """Return ``(virtual_origin_s, front_time_s)`` for a first-rise waveform."""

    peak = float(np.max(y))
    low = float(t[int(np.argmax(y >= lower * peak))])
    high = float(t[int(np.argmax(y >= upper * peak))])
    front = multiplier * (high - low)
    return low - lower * front, front


def _time_to_half(t: np.ndarray, y: np.ndarray, origin_s: float) -> float:
    peak = float(np.max(y))
    peak_index = int(np.argmax(y))
    hits = np.nonzero(y[peak_index:] <= 0.5 * peak)[0]
    assert hits.size > 0
    return float(t[peak_index + int(hits[0])]) - origin_s


def _level(t: np.ndarray, y: np.ndarray, fraction: float) -> float:
    peak = float(np.max(y))
    return float(t[int(np.argmax(y >= fraction * peak))])


def _rising_crossings(t: np.ndarray, y: np.ndarray, threshold: float) -> np.ndarray:
    state = y > threshold
    indices = np.nonzero(~state[:-1] & state[1:])[0]
    crossings = []
    for index in indices:
        y0, y1 = float(y[index]), float(y[index + 1])
        frac = (threshold - y0) / (y1 - y0)
        crossings.append(float(t[index]) + frac * float(t[index + 1] - t[index]))
    return np.asarray(crossings)


def test_surge_default_metadata_and_fragment() -> None:
    surge = Surge(level_kv=1.0)
    assert surge.level_v == pytest.approx(1000.0)
    assert surge.coupling == "line_line"
    assert surge.nominal_output_impedance_ohm == pytest.approx(2.0)
    assert surge.series_resistance_ohm == pytest.approx(0.0)

    # Calibrated precharge and analytic output.
    assert surge.charge_voltage_v == pytest.approx(1060.6, rel=1e-3)
    assert surge.expected_peak_voltage_v == pytest.approx(1000.0)
    assert surge.expected_peak_current_a == pytest.approx(499.7, rel=0.01)
    assert surge.effective_output_impedance_ohm == pytest.approx(2.0, rel=0.02)

    # IEC 61000-4-5 waveform targets (virtual front / time to half value).
    assert surge.expected_front_time_voltage_s == pytest.approx(1.2e-6, rel=0.05)
    assert surge.expected_time_to_half_voltage_s == pytest.approx(50e-6, rel=0.02)
    assert surge.expected_front_time_current_s == pytest.approx(8e-6, rel=0.05)
    assert surge.expected_time_to_half_current_s == pytest.approx(20e-6, rel=0.03)
    # Current undershoot is the R-L-C ring below zero; reported, not hidden.
    assert 0.20 < surge.expected_current_undershoot < 0.40
    # Millicoulomb-scale: the energy headroom over a 0.6 uC ESD event.
    assert surge.expected_charge_c > 8e-3

    fragment = surge.netlist()
    assert fragment.current_vector == "i(VSsense)"
    assert fragment.injection_node == "inj"
    for needle in (
        "IEC 61000-4-5",
        "IC=1060",
        "5.93e-06",
        "20.2",
        "0.814",
        "1.09e-05",
        "26.1",
        "VSsense Sout inj 0",
    ):
        assert needle in fragment.text
    assert fragment.metadata["kind"] == "surge"
    assert fragment.metadata["expected_peak_current_a"] == pytest.approx(499.7, rel=0.01)


def test_surge_line_ground_is_twelve_ohm_nominal() -> None:
    line_line = Surge(level_kv=1.0)
    line_ground = Surge(level_kv=1.0, coupling="line_ground")
    assert line_ground.nominal_output_impedance_ohm == pytest.approx(12.0)
    assert line_ground.series_resistance_ohm == pytest.approx(10.0)
    assert line_ground.effective_output_impedance_ohm == pytest.approx(11.7, rel=0.03)
    assert line_ground.expected_peak_current_a < 0.25 * line_line.expected_peak_current_a
    # The extra resistor is outside the wave-shaping network: the open-circuit
    # voltage waveform is unchanged.
    assert line_ground.expected_front_time_voltage_s == pytest.approx(
        line_line.expected_front_time_voltage_s
    )

    fragment = line_ground.netlist()
    assert "RSext Sout Sext 10" in fragment.text
    assert "VSsense Sext inj 0" in fragment.text


def test_surge_polarity_and_validation() -> None:
    negative = Surge(level_kv=1.0, polarity=-1)
    assert negative.charge_voltage_v < 0.0
    assert negative.expected_peak_voltage_v == pytest.approx(-1000.0)
    assert negative.expected_peak_current_a < 0.0
    assert "IC=-1060" in negative.netlist().text

    with pytest.raises(ValueError):
        Surge(level_kv=0.0)
    with pytest.raises(ValueError):
        Surge(coupling="common")
    with pytest.raises(ValueError):
        Surge(polarity=0)
    with pytest.raises(ValueError):
        surge_source(1.0, prefix="1S")


def test_eft_default_burst_and_charge() -> None:
    burst = EftBurst()
    assert burst.pulse_count == 75
    assert burst.rep_rate_hz == pytest.approx(100e3)
    assert burst.pulse_period_s == pytest.approx(10e-6)
    assert burst.is_shortened
    assert burst.standard_pulse_count == 1500
    assert burst.standard_pulse_count == round(
        EFT_STANDARD_BURST_DURATION_S * burst.rep_rate_hz
    )
    # 5 ns 10-90 % rise / 50 ns 50 % width trapezoid.
    assert burst.trapezoid_rise_s == pytest.approx(6.25e-9)
    assert burst.trapezoid_flat_s == pytest.approx(43.75e-9)
    assert burst.pulse_end_offset_s == pytest.approx(56.25e-9)
    assert burst.burst_duration_s == pytest.approx(
        10e-9 + 74 * 10e-6 + 56.25e-9, rel=1e-12
    )
    # Ideal 50 ohm Thevenin: 1 uC per pulse into a short, 0.5 uC into 50 ohm.
    assert burst.charge_per_pulse_short_c == pytest.approx(1e-6, rel=1e-12)
    assert burst.charge_per_pulse_matched_c == pytest.approx(0.5e-6, rel=1e-12)
    assert burst.burst_charge_short_c == pytest.approx(75e-6, rel=1e-12)

    fragment = burst.netlist()
    assert fragment.current_vector == "i(VEsense)"
    assert "IEC 61000-4-4" in fragment.text
    assert "PWL(" in fragment.text
    assert fragment.metadata["kind"] == "eft"
    assert fragment.metadata["is_shortened"] is True


def test_eft_shortened_burst_and_validation() -> None:
    assert len(EftBurst(n_pulses=3)._pwl_points()) == 1 + 4 * 3
    burst = EftBurst(rep_rate_khz=5.0, burst_ms=2.0)
    assert burst.pulse_count == 10
    assert burst.is_shortened
    full = EftBurst(rep_rate_khz=5.0)
    assert full.pulse_count == 75
    assert not full.is_shortened

    with pytest.raises(ValueError):
        EftBurst(n_pulses=3, burst_ms=1.0)
    with pytest.raises(ValueError):
        EftBurst(rep_rate_khz=0.0)
    with pytest.raises(ValueError):
        EftBurst(level_kv=0.0)
    with pytest.raises(ValueError):
        EftBurst(width_s=5e-9)
    with pytest.raises(ValueError):
        eft_burst_source(1.0, polarity=0)


def test_default_deck_is_byte_identical_to_pre_source_dispatch() -> None:
    text = _synthetic_board_text()
    default = build_esd_deck(text, gun=Gun(), options=EsdDeckOptions())
    assert hashlib.sha256(default.encode()).hexdigest() == _DEFAULT_DECK_SHA256
    explicit = build_esd_deck(
        text, gun=Gun(), options=EsdDeckOptions(), source="esd_gun"
    )
    assert default == explicit


def test_source_dispatch_and_tran_overrides() -> None:
    text = _synthetic_board_text()

    surge_deck = build_esd_deck(
        text, source="surge", source_params={"level_kv": 2.0}
    )
    assert "IEC 61000-4-5" in surge_deck
    assert "CSstore Sstore 0" in surge_deck
    tran = next(line for line in surge_deck.splitlines() if line.startswith(".tran"))
    assert tran == f".tran {fmt(DEFAULT_SURGE_TSTEP_S)} {fmt(DEFAULT_SURGE_TSTOP_S)} uic"

    eft_deck = build_esd_deck(
        text, source="eft", source_params={"n_pulses": 3}
    )
    assert "IEC 61000-4-4" in eft_deck
    assert "PWL(" in eft_deck

    # Overrides touch only the .tran card, even on the default ESD path.
    base = build_esd_deck(text, gun=Gun(), options=EsdDeckOptions())
    overridden = build_esd_deck(
        text, gun=Gun(), options=EsdDeckOptions(), tstop_s=200e-9, tstep_s=10e-12
    )
    base_lines = [line for line in base.splitlines() if not line.startswith(".tran")]
    over_lines = [line for line in overridden.splitlines() if not line.startswith(".tran")]
    assert base_lines == over_lines
    over_tran = next(
        line for line in overridden.splitlines() if line.startswith(".tran")
    )
    assert over_tran == f".tran {fmt(10e-12)} {fmt(200e-9)} uic"

    with pytest.raises(ValueError):
        build_esd_deck(text, source="nope")
    with pytest.raises(ValueError):
        build_esd_deck(text, source="surge", gun=Gun())


def test_sources_compose_with_the_component_overlay() -> None:
    text = _synthetic_board_text()
    components = parse_components(
        [{"refdes": "D1", "kind": "tvs", "value": "5V", "at": "injection"}]
    )
    for source, params in (
        ("surge", {"level_kv": 1.0}),
        ("eft", {"n_pulses": 2}),
    ):
        deck = build_esd_deck(
            text, source=source, source_params=params, components=components
        )
        assert "user component overlay" in deck
        assert ".save" in deck
        assert "@d1[id]" in deck


@requires_ngspice
def test_surge_open_circuit_matches_iec_1_2_50(tmp_path) -> None:
    surge = Surge(level_kv=1.0)
    fragment = surge.netlist()
    deck = build_source_load_deck(
        fragment,
        options=EsdDeckOptions(tstop_s=300e-6, tstep_s=5e-9),
        load_resistance_ohm=1e12,
    )
    result = Runner().run(deck, tmp_path)
    t = result.time_s
    voltage = result.voltage("inj")
    assert np.all(np.isfinite(voltage))

    peak = float(np.max(voltage))
    origin, front = _virtual_front(
        t, voltage, lower=0.30, upper=0.90, multiplier=1.67
    )
    half = _time_to_half(t, voltage, origin)
    assert peak == pytest.approx(1000.0, rel=0.02)
    assert front == pytest.approx(1.2e-6, rel=0.20), f"1.2/50 front was {front*1e6:.3f} us"
    assert half == pytest.approx(50e-6, rel=0.20), f"1.2/50 half was {half*1e6:.3f} us"
    print(
        "\n[surge] open-circuit: "
        f"peak={peak:.2f} V, T1={front*1e6:.3f} us (target 1.2), "
        f"T2={half*1e6:.3f} us (target 50)"
    )


@requires_ngspice
def test_surge_short_circuit_matches_iec_8_20_and_delivers_millicoulombs(
    tmp_path,
) -> None:
    surge = Surge(level_kv=2.0)
    fragment = surge.netlist()
    deck = build_source_load_deck(
        fragment,
        options=EsdDeckOptions(tstop_s=300e-6, tstep_s=5e-9),
        load_resistance_ohm=0.0,
    )
    result = Runner().run(deck, tmp_path)
    t = result.time_s
    current = result.vector(fragment.current_vector)
    assert np.all(np.isfinite(current))

    peak = float(np.max(current))
    origin, front = _virtual_front(
        t, current, lower=0.10, upper=0.90, multiplier=1.25
    )
    half = _time_to_half(t, current, origin)
    effective_impedance = 2.0 * 1000.0 / peak

    # First zero crossing bounds the charge delivered before the R-L-C ring
    # reverses.  A real EUT may block that reverse current.
    peak_index = int(np.argmax(current))
    crossings = np.nonzero(current[peak_index:] <= 0.0)[0]
    stop = peak_index + int(crossings[0])
    charge = float(np.trapezoid(current[:stop], t[:stop]))

    assert peak == pytest.approx(surge.expected_peak_current_a, rel=0.03)
    assert front == pytest.approx(8e-6, rel=0.20), f"8/20 front was {front*1e6:.3f} us"
    assert half == pytest.approx(20e-6, rel=0.20), f"8/20 half was {half*1e6:.3f} us"
    assert effective_impedance == pytest.approx(2.0, rel=0.05)
    assert charge == pytest.approx(surge.expected_charge_c, rel=0.05)
    # Energy headroom: the surge is >10x the nameplate ESD charge; in practice
    # it is ~2.7e4x (millicoulombs versus 0.6 uC).
    assert charge > 10.0 * ESD_CHARGE_C
    print(
        "\n[surge] 2 kV short: "
        f"peak={peak:.1f} A, T1={front*1e6:.3f} us (target 8), "
        f"T2={half*1e6:.3f} us (target 20), "
        f"Zeff={effective_impedance:.3f} ohm, "
        f"Q={charge*1e6:.0f} uC ({charge/ESD_CHARGE_C:.0f}x ESD)"
    )


@requires_ngspice
def test_surge_line_ground_reduces_current_and_preserves_voltage(tmp_path) -> None:
    surge = Surge(level_kv=1.0, coupling="line_ground")
    fragment = surge.netlist()
    deck = build_source_load_deck(
        fragment,
        options=EsdDeckOptions(tstop_s=300e-6, tstep_s=5e-9),
        load_resistance_ohm=0.0,
    )
    result = Runner().run(deck, tmp_path)
    current = result.vector(fragment.current_vector)
    peak = float(np.max(current))
    assert peak == pytest.approx(surge.expected_peak_current_a, rel=0.03)
    assert peak < 0.25 * 499.7

    t = result.time_s
    origin, front = _virtual_front(
        t, current, lower=0.10, upper=0.90, multiplier=1.25
    )
    half = _time_to_half(t, current, origin)
    assert front == pytest.approx(surge.expected_front_time_current_s, rel=0.05)
    assert half == pytest.approx(surge.expected_time_to_half_current_s, rel=0.05)
    print(
        "\n[surge] 1 kV line-ground short: "
        f"peak={peak:.1f} A, Zeff={surge.effective_output_impedance_ohm:.2f} ohm, "
        f"T1={front*1e6:.2f} us, T2={half*1e6:.2f} us"
    )


@requires_ngspice
def test_eft_burst_count_timing_and_per_pulse_shape(tmp_path) -> None:
    fragment = eft_burst_source(level_kv=1.0, n_pulses=5)
    deck = build_source_load_deck(
        fragment,
        options=EsdDeckOptions(tstop_s=45e-6, tstep_s=0.1e-9),
        load_resistance_ohm=50.0,
    )
    result = Runner().run(deck, tmp_path)
    t = result.time_s
    voltage = result.voltage("inj")
    peak = float(np.max(voltage))
    # Matched 50 ohm load: half the 1 kV open-circuit level.
    assert peak == pytest.approx(500.0, rel=0.02)

    crossings = _rising_crossings(t, voltage, 0.5 * peak)
    assert crossings.size == 5, f"expected 5 pulses, found {crossings.size}"
    spacing = np.diff(crossings)
    assert np.allclose(spacing, 10e-6, rtol=0.01)

    window = (t >= 5e-9) & (t <= 100e-9)
    tw, vw = t[window], voltage[window]
    rise = _level(tw, vw, 0.90) - _level(tw, vw, 0.10)
    # 50 % width from the rising-edge crossing to the falling-edge crossing.
    rise_index = int(np.argmax(vw >= 0.5 * float(np.max(vw))))
    fall_hits = np.nonzero(vw[rise_index:] <= 0.5 * float(np.max(vw)))[0]
    width = float(tw[rise_index + int(fall_hits[0])] - tw[rise_index])
    assert rise == pytest.approx(5e-9, rel=0.25), f"EFT rise was {rise*1e9:.2f} ns"
    assert width == pytest.approx(50e-9, rel=0.25), f"EFT width was {width*1e9:.2f} ns"
    print(
        "\n[eft] 5-pulse burst: "
        f"count={crossings.size}, spacing={spacing.mean()*1e6:.3f} us, "
        f"peak={peak:.1f} V, rise={rise*1e9:.2f} ns, width={width*1e9:.2f} ns"
    )


@requires_ngspice
def test_eft_single_pulse_charge_is_about_one_microcoulomb(tmp_path) -> None:
    fragment = eft_burst_source(level_kv=1.0, n_pulses=1)
    deck = build_source_load_deck(
        fragment,
        options=EsdDeckOptions(tstop_s=200e-9, tstep_s=0.05e-9),
        load_resistance_ohm=0.0,
    )
    result = Runner().run(deck, tmp_path)
    current = result.vector(fragment.current_vector)
    charge = float(np.trapezoid(np.maximum(current, 0.0), result.time_s))
    assert charge == pytest.approx(1e-6, rel=0.10)
    print(f"\n[eft] 1 kV single pulse into a short: Q={charge*1e6:.3f} uC")


@requires_ngspice
def test_surge_vs_esd_decap_brownout_demo(tmp_path) -> None:
    """dV = Q/C on a 10 uF rail: volts for a surge, millivolts for ESD."""

    text = _synthetic_rail_board_text(rail_ohm=50.0)
    components = parse_components(
        [{"refdes": "Cdec", "kind": "cap", "value": "10u", "at": "probe", "config": "shunt"}]
    )

    surge_deck = build_esd_deck(
        text,
        source="surge",
        source_params={"level_kv": 2.0, "coupling": "line_line"},
        components=components,
        options=EsdDeckOptions(tstop_s=300e-6, tstep_s=5e-9),
    )
    surge_result = Runner().run(surge_deck, tmp_path / "surge")
    surge_probe = surge_result.voltage("prb")
    surge_peak = float(np.max(np.abs(surge_probe)))
    surge_peak_time = float(
        surge_result.time_s[int(np.argmax(np.abs(surge_probe)))]
    )

    esd_deck = build_esd_deck(
        text,
        gun=Gun(v0_v=4000.0),
        components=components,
        options=EsdDeckOptions(tstop_s=150e-9, tstep_s=20e-12),
    )
    esd_result = Runner().run(esd_deck, tmp_path / "esd")
    esd_probe = esd_result.voltage("prb")
    esd_peak = float(np.max(np.abs(esd_probe)))

    # ESD: the whole 0.6 uC event into 10 uF is ~60 mV.
    assert esd_peak < 0.2
    assert 0.3 * ESD_CHARGE_C / 10e-6 < esd_peak < 2.0 * ESD_CHARGE_C / 10e-6
    # Surge: volts-scale (Q/C with hundreds of uC reaching the rail).
    assert surge_peak > 10.0
    assert surge_peak > 100.0 * esd_peak
    delivered_charge = surge_peak * 10e-6
    assert delivered_charge > 10.0 * ESD_CHARGE_C
    print(
        "\n[brown-out] 10 uF rail, 50 ohm synthetic rail impedance: "
        f"surge 2 kV probe={surge_peak:.2f} V at {surge_peak_time*1e6:.1f} us "
        f"(Q_eff={delivered_charge*1e6:.0f} uC); "
        f"ESD 4 kV probe={esd_peak*1e3:.1f} mV "
        f"(Q/C={ESD_CHARGE_C/10e-6*1e3:.1f} mV); "
        f"ratio={surge_peak/esd_peak:.0f}x"
    )
