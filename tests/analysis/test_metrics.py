"""Metric tests on synthetic waveforms (steps, pulses, propagation delay)."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.analysis.metrics import (
    compute_all,
    coupling_ratio,
    delay_between,
    metrics_summary,
    peak_amplitude,
    peak_to_peak,
    rise_time,
    rms,
    threshold_crossing_time,
)


def _ramp(t: np.ndarray, start_s: float, rise_s: float, amplitude: float = 1.0):
    return amplitude * np.clip((t - start_s) / rise_s, 0.0, 1.0)


def test_peak_metrics() -> None:
    v = np.array([-1.0, 0.0, 3.0, 2.0])
    assert peak_to_peak(v) == pytest.approx(4.0)
    assert peak_amplitude(v) == pytest.approx(3.0)
    assert rms(np.array([1.0, -1.0, 1.0, -1.0])) == pytest.approx(1.0)


def test_rise_time_on_linear_ramp() -> None:
    t = np.linspace(0.0, 1.0e-6, 100_001)
    v = _ramp(t, 100.0e-9, 200.0e-9)

    assert rise_time(t, v) == pytest.approx(0.8 * 200.0e-9, rel=1e-3)


def test_rise_time_returns_into_baseline() -> None:
    # A 10-90 edge followed by a slow decay to zero is still measured on the
    # initial rising edge.
    t = np.linspace(0.0, 5.0e-6, 50_001)
    v = _ramp(t, 1.0e-6, 100.0e-9) * np.exp(-np.clip(t - 1.1e-6, 0.0, None) / 1.0e-6)
    assert rise_time(t, v) == pytest.approx(0.8 * 100.0e-9, rel=5e-3)


def test_rise_time_errors() -> None:
    t = np.linspace(0.0, 1.0, 11)
    with pytest.raises(ValueError, match="flat"):
        rise_time(t, np.ones_like(t))
    with pytest.raises(ValueError, match="frac"):
        rise_time(t, np.linspace(0.0, 1.0, 11), frac=(0.9, 0.1))


def test_coupling_ratio_peak_ratio() -> None:
    source = np.array([0.0, 1.0, 0.0, -1.0])
    probe = np.array([0.0, 1.0e-3, 0.0, -1.0e-3])
    assert coupling_ratio(probe, source) == pytest.approx(1.0e-3)
    assert coupling_ratio(0.5, 2.0) == pytest.approx(0.25)
    with pytest.raises(ValueError, match="zero"):
        coupling_ratio(probe, np.zeros_like(source))


def test_delay_between_threshold_and_cross_correlation() -> None:
    t = np.linspace(0.0, 10.0e-9, 10_001)
    first = _ramp(t, 1.0e-9, 0.5e-9)
    second = _ramp(t, 3.0e-9, 0.5e-9)
    assert delay_between(t, first, t, second) == pytest.approx(2.0e-9, rel=2e-3)

    # Cross-correlation needs energy-limited (pulse) signals; a pair of ramps
    # that both plateau has an ambiguous correlation maximum.
    pulse1 = np.exp(-(((t - 2.0e-9) / 0.3e-9) ** 2))
    pulse2 = np.exp(-(((t - 4.0e-9) / 0.3e-9) ** 2))
    assert delay_between(t, pulse1, t, pulse2, method="cross_correlation") == pytest.approx(
        2.0e-9, abs=2e-12
    )


def test_delay_between_negative_and_bad_method() -> None:
    t = np.linspace(0.0, 10.0e-9, 10_001)
    first = _ramp(t, 3.0e-9, 0.5e-9)
    second = _ramp(t, 1.0e-9, 0.5e-9)
    assert delay_between(t, first, t, second) < 0.0

    with pytest.raises(ValueError, match="method"):
        delay_between(t, first, t, second, method="magic")


def test_threshold_crossing_time() -> None:
    t = np.linspace(0.0, 10.0e-9, 10_001)
    v = _ramp(t, 2.0e-9, 1.0e-9)
    assert threshold_crossing_time(t, v, fraction=0.5) == pytest.approx(2.5e-9, rel=2e-3)


def test_compute_all_registry() -> None:
    t = np.linspace(0.0, 20.0e-9, 20_001)
    source = _ramp(t, 1.0e-9, 0.5e-9) * np.exp(-np.clip(t - 1.5e-9, 0.0, None) / 5.0e-9)
    probe = 1.0e-3 * _ramp(t, 4.0e-9, 0.8e-9) * np.exp(-np.clip(t - 4.8e-9, 0.0, None) / 5.0e-9)

    metrics = compute_all(source_t=t, source_v=source, probe_t=t, probe_v=probe)

    expected = {
        "source_peak_v",
        "source_peak_to_peak_v",
        "source_rms_v",
        "source_rise_time_s",
        "probe_peak_v",
        "probe_peak_to_peak_v",
        "probe_rms_v",
        "probe_rise_time_s",
        "coupling_ratio",
        "delay_s",
    }
    assert expected <= set(metrics)
    assert metrics["coupling_ratio"] == pytest.approx(1.0e-3, rel=1e-6)
    assert metrics["delay_s"] == pytest.approx(3.15e-9, rel=1e-3)
    assert metrics["source_rise_time_s"] is not None

    summary = metrics_summary(metrics)
    assert "coupling=" in summary
    assert "probe peak=" in summary


def test_compute_all_without_probe() -> None:
    t = np.linspace(0.0, 1.0e-6, 1_001)
    metrics = compute_all(source_t=t, source_v=_ramp(t, 0.0, 1.0e-7))
    assert metrics["probe_peak_v"] is None
    assert metrics["coupling_ratio"] is None
    assert metrics["source_peak_v"] == pytest.approx(1.0)
