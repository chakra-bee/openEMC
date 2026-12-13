"""Late-time fit-artifact guard tests (pure waveforms, no ngspice)."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.spice import detect_fit_artifact, raw_pulse_window


def _waveform(
    *,
    pulse: float = -0.10,
    pulse_time: float = 0.4e-9,
    late: float = 0.0,
    late_time: float = 6.0e-9,
    duration: float = 40e-9,
    samples: int = 8000,
) -> tuple[np.ndarray, np.ndarray]:
    time = np.linspace(0.0, duration, samples)
    values = pulse * np.exp(-(((time - pulse_time) / 0.3e-9) ** 2))
    if late:
        values = values + late * np.exp(-(((time - late_time) / 0.8e-9) ** 2))
    return time, values


def _raw_waveform() -> tuple[np.ndarray, np.ndarray]:
    # Short raw FDTD pulse centred at 0.6 ns with a tiny decaying tail.
    time = np.linspace(0.0, 5e-9, 1000)
    values = np.exp(-(((time - 0.6e-9) / 0.15e-9) ** 2))
    values += 0.01 * np.exp(-(((time - 2.0e-9) / 0.3e-9) ** 2))
    return time, values


def test_raw_pulse_window_follows_the_raw_decay() -> None:
    raw_t, raw_v = _raw_waveform()
    start, end = raw_pulse_window(raw_t, raw_v)
    assert start == pytest.approx(raw_t[0])
    assert 0.8e-9 < end < 1.5e-9


def test_late_bump_without_raw_support_is_flagged() -> None:
    raw_t, raw_v = _raw_waveform()
    time, values = _waveform(pulse=-0.017, late=-0.055, late_time=8.6e-9)
    report = detect_fit_artifact(
        time, values, raw_time_s=raw_t, raw_voltage_v=raw_v
    )
    assert report.flagged
    assert report.pulse_min_v == pytest.approx(-0.017, rel=0.05)
    assert report.global_min_v < -0.05
    assert report.late_to_pulse_ratio > 1.0
    assert any("late excursion" in reason for reason in report.reasons)
    assert report.as_metadata()["flagged"] is True


def test_physical_rebound_is_not_flagged() -> None:
    # The plane control: a first trough of -0.164 V and a +0.147 V rebound.
    raw_t, raw_v = _raw_waveform()
    time, values = _waveform(pulse=-0.164, late=0.147, late_time=3.3e-9)
    report = detect_fit_artifact(
        time, values, raw_time_s=raw_t, raw_voltage_v=raw_v
    )
    assert not report.flagged
    assert report.pulse_min_v == pytest.approx(-0.164, rel=0.01)


def test_late_bump_supported_by_raw_is_not_flagged() -> None:
    raw_t, raw_v = _raw_waveform()
    # Give the raw waveform a comparable late feature (60 % of its peak).
    raw_v = raw_v + 0.60 * np.exp(-(((raw_t - 3.0e-9) / 0.6e-9) ** 2))
    time, values = _waveform(pulse=-0.20, late=0.30, late_time=3.0e-9)
    report = detect_fit_artifact(
        time, values, raw_time_s=raw_t, raw_voltage_v=raw_v
    )
    assert not report.flagged


def test_explicit_pulse_window_overrides_raw() -> None:
    time, values = _waveform(pulse=-0.05, late=-0.20, late_time=10e-9)
    report = detect_fit_artifact(time, values, pulse_window_s=(0.0, 1.0e-9))
    assert report.flagged
    assert report.pulse_window_s == (0.0, 1.0e-9)


def test_no_raw_waveform_uses_default_window() -> None:
    time, values = _waveform(pulse=-0.04, late=-0.08, late_time=8e-9)
    report = detect_fit_artifact(time, values)
    assert report.flagged
    assert report.pulse_window_s[1] == pytest.approx(2.0e-9)


def test_invalid_inputs_raise() -> None:
    time, values = _waveform()
    with pytest.raises(ValueError):
        detect_fit_artifact(time, values[:-1])
    with pytest.raises(ValueError):
        detect_fit_artifact(time, values, threshold=0.0)
