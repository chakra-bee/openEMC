"""Windowed FFT / spectral helpers for transient port waveforms.

The functions here are pure NumPy: no simulator, GUI or file-system imports.
All inputs are SI (seconds, volts) and every returned frequency is in hertz.

Scaling
-------
:func:`fft_spectrum` supports two output conventions:

``scaling="amplitude"`` (default)
    One-sided **peak amplitude** in **volts**.  A real sinusoid of amplitude
    ``A`` produces a peak of approximately ``A`` at its frequency.  This is the
    most readable unit for inspecting ESD/EMI transients.

``scaling="psd"``
    One-sided **amplitude spectral density** in **V/sqrt(Hz)**.  A sinusoid of
    amplitude ``A`` produces ``A / sqrt(2 * ENBW)`` at its frequency; the
    integral of the squared density over the band recovers the signal power
    (``A**2 / 2`` for a sinusoid), which makes it suitable for limit-line
    comparison after band integration.

Windowing
---------
A Hann window is applied by default (low leakage, good for broadband
transients).  Pass ``window="none"`` for a rectangular window.  The coherent
gain is compensated for the amplitude scaling; the PSD path uses the window's
noise power bandwidth (ENBW).  Any non-zero mean is removed before windowing
unless ``detrend=False``.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

#: Supported window names (case-insensitive).
WINDOWS = ("none", "rectangular", "hann", "hamming", "blackman")

#: Supported output scalings.
SCALINGS = ("amplitude", "psd")

#: Number of peaks returned by :func:`peak_frequencies` by default.
DEFAULT_PEAK_COUNT = 5


def _as_1d(values: object, *, name: str) -> np.ndarray:
    array = np.asarray(values, dtype=float).reshape(-1)
    if array.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    return array


def _window(name: str, size: int) -> np.ndarray:
    key = name.strip().lower()
    if key in ("none", "rectangular", "rect", "boxcar"):
        return np.ones(size, dtype=float)
    if key == "hann":
        return np.hanning(size)
    if key == "hamming":
        return np.hamming(size)
    if key == "blackman":
        return np.blackman(size)
    raise ValueError(f"unsupported window {name!r}; choose one of {WINDOWS}")


def sample_interval_s(t: Sequence[float]) -> float:
    """Return the uniform sample interval of *t* in seconds.

    Raises
    ------
    ValueError
        When fewer than two samples are given or the grid is not uniform
        within 1 % of the mean spacing.
    """

    time = _as_1d(t, name="t")
    if time.size < 2:
        raise ValueError("at least two time samples are required")
    steps = np.diff(time)
    dt = float(np.mean(steps))
    if dt <= 0.0:
        raise ValueError("time samples must be strictly increasing")
    if not np.allclose(steps, dt, rtol=1e-2, atol=1e-15):
        raise ValueError("time samples must be uniformly spaced for an FFT")
    return dt


def fft_spectrum(
    t: Sequence[float],
    v: Sequence[float],
    *,
    window: str = "hann",
    detrend: bool = True,
    scaling: str = "amplitude",
    pad_factor: int = 1,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the one-sided spectrum of ``v(t)``.

    Parameters
    ----------
    t:
        Uniform time grid in seconds.
    v:
        Signal samples in volts (any real unit works; the result carries the
        same unit, or unit/sqrt(Hz) for ``scaling="psd"``).
    window:
        Window name, see :data:`WINDOWS`.
    detrend:
        Remove the mean before windowing (default ``True``).
    scaling:
        ``"amplitude"`` (peak units) or ``"psd"`` (units/sqrt(Hz)).
    pad_factor:
        Zero-pad the record by this integer factor for a finer frequency grid.
        The zero padding does not add information, only interpolation.

    Returns
    -------
    (freq_hz, spectrum)
        One-sided frequency grid in hertz and the real-valued magnitude (or
        amplitude spectral density).

    Raises
    ------
    ValueError
        For mismatched lengths, unsupported options or a non-uniform grid.
    """

    time = _as_1d(t, name="t")
    values = _as_1d(v, name="v")
    if time.size != values.size:
        raise ValueError(f"t and v must have equal length (got {time.size} and {values.size})")
    if time.size < 2:
        raise ValueError("at least two samples are required")
    if pad_factor < 1:
        raise ValueError("pad_factor must be >= 1")
    if scaling not in SCALINGS:
        raise ValueError(f"scaling must be one of {SCALINGS}, got {scaling!r}")

    dt = sample_interval_s(time)
    if detrend:
        values = values - float(np.mean(values))

    weights = _window(window, values.size)
    nfft = values.size * int(pad_factor)
    transformed = np.fft.rfft(values * weights, n=nfft)
    magnitude = np.abs(transformed)
    freq = np.fft.rfftfreq(nfft, d=dt)

    if scaling == "amplitude":
        coherent_gain = float(np.sum(weights))
        if coherent_gain <= 0.0:
            raise ValueError("window has zero coherent gain")
        spectrum = 2.0 * magnitude / coherent_gain
        # DC and (for even nfft) the Nyquist bin are not mirrored.
        spectrum[0] *= 0.5
        if nfft % 2 == 0:
            spectrum[-1] *= 0.5
    else:
        # Two-sided PSD -> one-sided amplitude spectral density, V/sqrt(Hz).
        # Standard windowed periodogram normalisation |X|^2 / (fs * sum(w^2)),
        # doubled for the discarded negative-frequency band.  A sinusoid of
        # amplitude A therefore peaks at A / sqrt(2 * ENBW).
        sum_w2 = float(np.sum(weights**2))
        if sum_w2 <= 0.0:
            raise ValueError("window has zero power")
        spectrum = magnitude * np.sqrt(2.0 * dt / sum_w2)
        spectrum[0] /= np.sqrt(2.0)
        if nfft % 2 == 0:
            spectrum[-1] /= np.sqrt(2.0)

    return freq, spectrum


def peak_frequencies(
    freq: Sequence[float],
    spectrum: Sequence[float],
    *,
    count: int = DEFAULT_PEAK_COUNT,
    min_freq_hz: float = 0.0,
    exclude_dc: bool = True,
) -> list[tuple[float, float]]:
    """Return the strongest spectral peaks as ``(freq_hz, magnitude)`` pairs.

    Peaks are local maxima sorted by decreasing magnitude.  The DC bin is
    ignored by default; pass ``exclude_dc=False`` to include it.

    Parameters
    ----------
    freq, spectrum:
        Arrays returned by :func:`fft_spectrum`.
    count:
        Maximum number of peaks to return (``<= 0`` returns none).
    min_freq_hz:
        Lower frequency bound in hertz.
    exclude_dc:
        Skip the zero-frequency bin.
    """

    frequencies = _as_1d(freq, name="freq")
    values = _as_1d(spectrum, name="spectrum")
    if frequencies.size != values.size:
        raise ValueError("freq and spectrum must have equal length")
    if frequencies.size < 3 or count <= 0:
        return []

    mask = frequencies >= float(min_freq_hz)
    if exclude_dc:
        mask &= frequencies > 0.0
    indices = np.flatnonzero(mask)
    if indices.size < 3:
        return []

    local: list[int] = []
    for position in range(1, indices.size - 1):
        index = int(indices[position])
        if values[index] > values[index - 1] and values[index] >= values[index + 1]:
            local.append(index)
    if not local:
        return []
    local.sort(key=lambda index: float(values[index]), reverse=True)
    return [(float(frequencies[index]), float(values[index])) for index in local[:count]]


#: Convenience alias used by reports.
spectral_peaks = peak_frequencies


__all__ = [
    "DEFAULT_PEAK_COUNT",
    "SCALINGS",
    "WINDOWS",
    "fft_spectrum",
    "peak_frequencies",
    "sample_interval_s",
    "spectral_peaks",
]
