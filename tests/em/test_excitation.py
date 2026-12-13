"""Excitation waveform shapes: Gaussian bandwidth and IEC ESD pulse."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.em.excitation import (
    derivative_gaussian,
    gaussian_pulse,
    gaussian_spectrum_bandwidth_hz,
    iec_esd_pulse,
)


def test_gaussian_pulse_is_peak_normalised_and_windowed() -> None:
    waveform = gaussian_pulse(0.0, 5e9, dt_s=2e-12, amplitude=1.0)
    assert waveform.values.size == waveform.t_s.size
    assert waveform.peak == pytest.approx(1.0, abs=1e-3)
    assert waveform.t_s[0] == 0.0
    # The 8*tau window makes the edges negligible.
    assert abs(waveform.values[0]) < 1e-6
    assert abs(waveform.values[-1]) < 1e-6
    assert waveform.dt_s == pytest.approx(2e-12)


def test_gaussian_spectrum_falls_to_minus_20_db_at_bandwidth() -> None:
    bandwidth = 4e9
    waveform = gaussian_pulse(0.0, bandwidth, dt_s=2e-12)
    freq, spectrum = waveform.spectrum()
    magnitude = np.abs(spectrum)
    dc = magnitude[0]
    at_bandwidth = np.interp(bandwidth, freq, magnitude)
    assert at_bandwidth / dc == pytest.approx(0.1, rel=0.05)
    # Cross-check the analytic helper.
    assert gaussian_spectrum_bandwidth_hz(0.0, bandwidth, level_db=-20.0) == pytest.approx(
        bandwidth, rel=1e-6
    )


def test_modulated_gaussian_has_carrier_zero_crossings() -> None:
    waveform = gaussian_pulse(2.5e9, 2.5e9, dt_s=1e-12)
    freq, spectrum = waveform.spectrum()
    magnitude = np.abs(spectrum)
    peak_frequency = freq[int(np.argmax(magnitude))]
    assert peak_frequency == pytest.approx(2.5e9, rel=0.2)


def test_derivative_gaussian_is_peak_normalised() -> None:
    waveform = derivative_gaussian(0.0, 5e9, dt_s=1e-12, amplitude=2.0)
    assert waveform.peak_abs == pytest.approx(2.0, rel=1e-3)
    # A derivative of a Gaussian has (almost) zero mean.
    assert abs(np.trapezoid(waveform.values, waveform.t_s)) < 1e-15


def test_iec_esd_pulse_matches_short_circuit_metrics() -> None:
    waveform = iec_esd_pulse(dt_s=2e-12)
    assert waveform.unit == "A"
    assert waveform.peak_abs == pytest.approx(30.0, rel=1e-6)
    # 8 kV contact discharge: first peak around 1 ns.
    assert 0.7e-9 <= waveform.peak_time_s <= 2.0e-9
    # 10-90 % rise time in the 0.7-1 ns class.
    assert 0.3e-9 <= waveform.rise_time_s() <= 1.2e-9
    # Slow human-body tail still carries a few tens of percent at 30 ns.
    at_30ns = np.interp(30e-9, waveform.t_s, waveform.values)
    assert 0.2 < at_30ns / waveform.peak_abs < 0.6
    assert np.all(waveform.values >= 0.0)
    # Monotonic decay after the first peak.
    peak_index = int(np.argmax(waveform.values))
    assert np.all(np.diff(waveform.values[peak_index:]) <= 1e-12)


def test_iec_esd_peak_scales_with_test_level() -> None:
    waveform = iec_esd_pulse(peak_current_a=15.0, dt_s=2e-12, duration_s=80e-9)
    assert waveform.peak_abs == pytest.approx(15.0, rel=1e-6)


def test_waveform_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        gaussian_pulse(0.0, -1.0)
    with pytest.raises(ValueError):
        gaussian_pulse(0.0, 5e9, dt_s=0.0)
    with pytest.raises(ValueError):
        gaussian_pulse(0.0, 5e9, dt_s=1e-12, duration_s=1e-12)
    with pytest.raises(ValueError):
        iec_esd_pulse(peak_current_a=0.0)
    with pytest.raises(ValueError):
        iec_esd_pulse(fast_rise_s=0.0)
    with pytest.raises(ValueError):
        gaussian_spectrum_bandwidth_hz(0.0, 5e9, level_db=0.0)
