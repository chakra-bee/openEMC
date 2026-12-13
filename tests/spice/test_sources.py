"""IEC 61000-4-2 source-model tests."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.spice import (
    EsdDeckOptions,
    Runner,
    build_board_subcircuit,
    build_current_source_deck,
    build_short_circuit_deck,
)
from openemc.spice.sources import (
    Gun,
    double_exponential_current_source,
    double_exponential_current_waveform,
)
from tests.spice.conftest import requires_ngspice


def test_gun_defaults_and_fragment():
    gun = Gun(v0_v=4000.0)
    assert gun.capacitance_f == pytest.approx(150e-12)
    assert gun.resistance_ohm == pytest.approx(330.0)
    assert gun.inductance_h == pytest.approx(150e-9)
    fragment = gun.netlist("inj", "0")
    for needle in ("150 pF", "330 ohm", "150 nH", "IC=4000", "PWL", "SW(", "sense"):
        assert needle in fragment.text
    assert fragment.current_vector == "i(VGsense)"
    assert fragment.injection_node == "inj"


def test_gun_rejects_invalid_parameters():
    with pytest.raises(ValueError):
        Gun(v0_v=0.0)
    with pytest.raises(ValueError):
        Gun(capacitance_f=0.0)
    with pytest.raises(ValueError):
        Gun(inductance_h=-1e-9)
    with pytest.raises(ValueError):
        Gun(switch_ron_ohm=10.0, switch_roff_ohm=1.0)


def test_analytic_short_circuit_waveform_levels():
    low = Gun(v0_v=4000.0).short_circuit_waveform()
    high = Gun(v0_v=8000.0).short_circuit_waveform()
    # V0/R = 12.1 A and 24.2 A; the ideal network peaks just below that.
    assert 10.0 < low.peak_a < 13.0
    assert 20.0 < high.peak_a < 26.0
    assert 0.3e-9 < low.rise_time_s() < 1.5e-9
    # The tail is the 330 ohm * 150 pF ~= 50 ns decay.
    tail = low.current_a[np.argmin(np.abs(low.t_s - 50e-9))]
    assert 0.25 * low.peak_a < tail < 0.6 * low.peak_a


def test_gun_inductance_controls_the_edge():
    # Without a tip inductance the precharged capacitor current jumps at t=0;
    # with it the edge takes about a nanosecond, matching IEC 61000-4-2.
    slow = Gun(v0_v=4000.0, inductance_h=0.0).short_circuit_waveform()
    fast = Gun(v0_v=4000.0).short_circuit_waveform()
    assert slow.peak_time_s <= 1e-12
    assert 0.2e-9 < fast.peak_time_s < 3e-9
    assert 0.3e-9 < fast.rise_time_s() < 2e-9


@requires_ngspice
def test_ngspice_short_circuit_matches_analytic(tmp_path):
    gun = Gun(v0_v=4000.0)
    result = Runner().run(build_short_circuit_deck(gun), tmp_path)
    current = result.vector(gun.netlist().current_vector)
    analytic = gun.short_circuit_waveform()
    assert np.all(np.isfinite(current))
    peak = float(np.max(current))
    assert peak == pytest.approx(analytic.peak_a, rel=0.02)
    # ngspice's non-uniform timestep is finer near t=0; compare sampled edges.
    t = result.time_s
    peak_index = int(np.argmax(current))
    low_index = int(np.argmax(current[: peak_index + 1] >= 0.1 * peak))
    high_index = int(np.argmax(current[: peak_index + 1] >= 0.9 * peak))
    rise = float(t[high_index] - t[low_index])
    assert rise == pytest.approx(analytic.rise_time_s(), rel=0.25)
    # Tail at 50 ns is still a substantial fraction of the peak.
    tail = float(np.interp(50e-9, t, current))
    assert 0.25 * peak < tail < 0.6 * peak


def test_double_exponential_waveform_shape():
    waveform = double_exponential_current_waveform(peak_current_a=30.0)
    assert waveform.peak_a == pytest.approx(30.0, rel=1e-9)
    assert waveform.peak_time_s < 3e-9
    assert 0.3e-9 < waveform.rise_time_s() < 1.2e-9
    tail = waveform.current_a[np.argmin(np.abs(waveform.t_s - 30e-9))]
    assert 0.25 * waveform.peak_a < tail < 0.5 * waveform.peak_a


def test_double_exponential_current_source_fragment():
    line = double_exponential_current_source("inj", "0", peak_current_a=30.0)
    assert line.startswith("B")
    assert "0 inj I =" in line
    assert "exp(-time/" in line
    assert "30" in line or "30.0" in line


def test_current_waveform_validation():
    with pytest.raises(ValueError):
        double_exponential_current_waveform(peak_current_a=0.0)


@requires_ngspice
def test_current_source_comparison_deck_runs(tmp_path):
    import numpy as np
    import skrf

    freq = np.logspace(4, 9, 50)
    z = np.zeros((freq.size, 2, 2), dtype=complex)
    z[:, 0, 0] = 150.0
    z[:, 0, 1] = 50.0
    z[:, 1, 0] = 50.0
    z[:, 1, 1] = 50.0
    identity = np.eye(2, dtype=complex)
    s = np.array([(matrix - 50.0 * identity) @ np.linalg.inv(matrix + 50.0 * identity) for matrix in z])
    network = skrf.Network(
        frequency=skrf.Frequency.from_f(freq, unit="hz"), s=s, z0=50.0
    )
    text, _ = build_board_subcircuit(network)
    deck = build_current_source_deck(
        text,
        options=EsdDeckOptions(tstop_s=50e-9, tstep_s=20e-12),
        peak_current_a=30.0,
    )
    result = Runner().run(deck, tmp_path)
    voltage = result.voltage("prb")
    assert np.all(np.isfinite(voltage))
    assert np.max(np.abs(voltage)) > 0.0
