"""FFT/windowing sanity tests on synthetic signals."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.analysis.spectra import (
    fft_spectrum,
    peak_frequencies,
    sample_interval_s,
)


def _tone(freq_hz: float, amplitude: float, *, duration_s: float = 0.1, fs: float = 10_000.0):
    t = np.arange(0.0, duration_s, 1.0 / fs)
    return t, amplitude * np.sin(2.0 * np.pi * freq_hz * t)


def test_tone_amplitude_and_frequency() -> None:
    t, v = _tone(1_000.0, 2.0)
    freq, spectrum = fft_spectrum(t, v)  # Hann, detrend, peak amplitude in V

    peak = np.argmax(spectrum)
    assert freq[peak] == pytest.approx(1_000.0, abs=5.0)
    assert spectrum[peak] == pytest.approx(2.0, rel=0.02)


def test_rectangular_window_amplitude() -> None:
    t, v = _tone(1_000.0, 1.5)
    freq, spectrum = fft_spectrum(t, v, window="none")
    assert freq[np.argmax(spectrum)] == pytest.approx(1_000.0, abs=5.0)
    assert spectrum[np.argmax(spectrum)] == pytest.approx(1.5, rel=0.02)


def test_dc_is_removed_by_default() -> None:
    t, v = _tone(500.0, 1.0)
    _freq, spectrum = fft_spectrum(t, v + 5.0, window="none")
    assert spectrum[0] == pytest.approx(0.0, abs=1e-9)

    freq_raw, spectrum_raw = fft_spectrum(t, v + 5.0, window="none", detrend=False)
    assert freq_raw[0] == 0.0
    assert spectrum_raw[0] == pytest.approx(5.0, rel=0.02)


def test_psd_integrates_to_sinusoid_power() -> None:
    amplitude = 1.0
    t, v = _tone(1_000.0, amplitude)
    freq, density = fft_spectrum(t, v, scaling="psd")
    df = float(freq[1] - freq[0])
    power = float(np.sum(density**2) * df)
    assert power == pytest.approx(amplitude**2 / 2.0, rel=0.03)


def test_peak_frequencies_sorted_by_magnitude() -> None:
    fs = 50_000.0
    t = np.arange(0.0, 0.1, 1.0 / fs)
    v = 1.0 * np.sin(2.0 * np.pi * 1_000.0 * t) + 0.5 * np.sin(2.0 * np.pi * 4_000.0 * t)
    freq, spectrum = fft_spectrum(t, v)
    peaks = peak_frequencies(freq, spectrum, count=3)

    assert peaks
    assert peaks[0][0] == pytest.approx(1_000.0, abs=10.0)
    assert peaks[0][1] > peaks[1][1]
    assert any(f == pytest.approx(4_000.0, abs=10.0) for f, _a in peaks)


def test_pad_factor_keeps_peak() -> None:
    t, v = _tone(1_000.0, 1.0)
    freq, spectrum = fft_spectrum(t, v, pad_factor=4)
    assert freq[np.argmax(spectrum)] == pytest.approx(1_000.0, abs=2.0)


def test_invalid_inputs() -> None:
    t = np.linspace(0.0, 1.0, 11)
    with pytest.raises(ValueError, match="equal length"):
        fft_spectrum(t, np.zeros(10))
    with pytest.raises(ValueError, match="uniform"):
        fft_spectrum(np.array([0.0, 1.0, 3.0]), np.zeros(3))
    with pytest.raises(ValueError, match="window"):
        fft_spectrum(t, np.zeros(11), window="triangle")
    with pytest.raises(ValueError, match="scaling"):
        fft_spectrum(t, np.zeros(11), scaling="power")
    with pytest.raises(ValueError, match="pad_factor"):
        fft_spectrum(t, np.zeros(11), pad_factor=0)


def test_sample_interval() -> None:
    assert sample_interval_s([0.0, 1e-9, 2e-9]) == pytest.approx(1e-9)
    with pytest.raises(ValueError):
        sample_interval_s([0.0])


def test_peak_frequencies_ignores_dc_by_default() -> None:
    freq = np.array([0.0, 1.0, 2.0, 3.0])
    spectrum = np.array([10.0, 1.0, 5.0, 2.0])
    peaks = peak_frequencies(freq, spectrum)
    assert peaks[0][0] == 2.0
    assert all(item[0] > 0.0 for item in peaks)
