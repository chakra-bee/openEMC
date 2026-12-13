"""Time-domain excitation primitives for the FDTD stage.

The M1 FDTD runs use openEMS' built-in Gaussian voltage excitation
(``SetGaussExcite``); the sampled waveforms here are used for analysis, for
the M2 ESD source and for unit tests.  They are plain NumPy arrays, no
simulator import.

Units: time in seconds (SI), amplitude in the waveform's own unit (V or A).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: Default sample interval for ESD waveform generation, in seconds.
DEFAULT_ESD_DT_S = 1e-12

#: Default total duration of the ESD waveform, in seconds.
DEFAULT_ESD_DURATION_S = 150e-9

#: Peak short-circuit current of an IEC 61000-4-2 8 kV contact discharge, A.
DEFAULT_ESD_PEAK_CURRENT_A = 30.0


@dataclass(frozen=True)
class Waveform:
    """A uniformly sampled real waveform."""

    t_s: np.ndarray
    values: np.ndarray
    name: str = "waveform"
    unit: str = "V"

    def __post_init__(self) -> None:
        if self.t_s.ndim != 1 or self.values.ndim != 1:
            raise ValueError("waveform arrays must be one-dimensional")
        if self.t_s.size != self.values.size:
            raise ValueError("time and value arrays must have the same length")
        if self.t_s.size < 2:
            raise ValueError("waveform needs at least two samples")
        if not np.all(np.isfinite(self.t_s)) or not np.all(np.isfinite(self.values)):
            raise ValueError("waveform samples must be finite")

    @property
    def dt_s(self) -> float:
        """Nominal sample interval in seconds."""

        return float(self.t_s[1] - self.t_s[0])

    @property
    def duration_s(self) -> float:
        """Sample span in seconds."""

        return float(self.t_s[-1] - self.t_s[0])

    @property
    def peak(self) -> float:
        """Signed value at the largest absolute sample."""

        return float(self.values[np.argmax(np.abs(self.values))])

    @property
    def peak_abs(self) -> float:
        """Largest absolute sample."""

        return float(np.max(np.abs(self.values)))

    @property
    def peak_time_s(self) -> float:
        """Time of the largest absolute sample, in seconds."""

        return float(self.t_s[np.argmax(np.abs(self.values))])

    def rise_time_s(self, low: float = 0.1, high: float = 0.9) -> float:
        """Return the first ``low`` -> ``high`` fraction crossing time, in seconds.

        Fractions are relative to :attr:`peak_abs`.  Returns ``nan`` when the
        waveform never reaches the higher fraction before its peak.
        """

        if not 0.0 <= low < high <= 1.0:
            raise ValueError("rise-time fractions must satisfy 0 <= low < high <= 1")
        magnitude = np.abs(self.values)
        peak_index = int(np.argmax(magnitude))
        peak = magnitude[peak_index]
        if peak <= 0.0:
            return float("nan")
        low_hits = np.nonzero(magnitude[: peak_index + 1] >= low * peak)[0]
        high_hits = np.nonzero(magnitude[: peak_index + 1] >= high * peak)[0]
        if low_hits.size == 0 or high_hits.size == 0:
            return float("nan")
        return float(self.t_s[high_hits[0]] - self.t_s[low_hits[0]])

    def spectrum(self, *, nfft: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Return a one-sided FFT ``(frequency_hz, complex_amplitude)``.

        No window is applied: Gaussian/ESD pulses are already self-windowing
        over the sampled duration.
        """

        samples = self.values.astype(float, copy=False)
        count = samples.size
        if nfft is None:
            nfft = 1 << int(np.ceil(np.log2(max(count, 2))))
        spectrum = np.fft.rfft(samples, n=nfft)
        freq = np.fft.rfftfreq(nfft, d=self.dt_s)
        return freq, spectrum


def _time_axis(dt_s: float, duration_s: float) -> np.ndarray:
    if dt_s <= 0.0:
        raise ValueError("dt_s must be positive")
    if duration_s <= 0.0:
        raise ValueError("duration_s must be positive")
    count = max(2, round(duration_s / dt_s) + 1)
    return np.arange(count, dtype=float) * dt_s


def gaussian_pulse(
    f0_hz: float = 0.0,
    bandwidth_hz: float = 5.0e9,
    *,
    dt_s: float = 1e-12,
    amplitude: float = 1.0,
    duration_s: float | None = None,
) -> Waveform:
    """Return a Gaussian (optionally modulated) pulse.

    The envelope is ``amp * exp(-((t-t0)/tau)^2)`` with ``t0 = 4*tau`` and
    ``tau = sqrt(ln 10) / (pi * bandwidth_hz)``, so the one-sided spectrum is
    -20 dB at ``bandwidth_hz`` (matching openEMS' ``fc`` convention).  A
    carrier ``f0_hz`` is applied when non-zero; ``f0_hz=0`` is baseband.

    Parameters
    ----------
    f0_hz:
        Carrier frequency in Hz (0 for a baseband pulse).
    bandwidth_hz:
        -20 dB one-sided bandwidth in Hz.
    dt_s:
        Sample interval in seconds.
    amplitude:
        Peak amplitude in the waveform's unit.
    duration_s:
        Optional total duration in seconds; defaults to ``8*tau``.
    """

    if bandwidth_hz <= 0.0:
        raise ValueError("bandwidth_hz must be positive")
    tau = np.sqrt(np.log(10.0)) / (np.pi * bandwidth_hz)
    if duration_s is None:
        duration_s = 8.0 * tau
    if duration_s < 8.0 * tau:
        raise ValueError("duration_s must cover at least 8*tau of the Gaussian envelope")
    t = _time_axis(dt_s, duration_s)
    t0 = 4.0 * tau
    envelope = np.exp(-(((t - t0) / tau) ** 2))
    carrier = np.cos(2.0 * np.pi * f0_hz * (t - t0))
    values = amplitude * envelope * carrier
    return Waveform(t_s=t, values=values, name="gaussian", unit="V")


def derivative_gaussian(
    f0_hz: float = 0.0,
    bandwidth_hz: float = 5.0e9,
    *,
    dt_s: float = 1e-12,
    amplitude: float = 1.0,
    duration_s: float | None = None,
) -> Waveform:
    """Return a derivative-Gaussian pulse (DC-free, peak-normalised to *amplitude*)."""

    base = gaussian_pulse(
        f0_hz,
        bandwidth_hz,
        dt_s=dt_s,
        amplitude=1.0,
        duration_s=duration_s,
    )
    derivative = np.gradient(base.values, base.dt_s)
    peak = np.max(np.abs(derivative))
    if peak > 0.0:
        derivative = derivative * (amplitude / peak)
    return Waveform(
        t_s=base.t_s.copy(),
        values=derivative,
        name="derivative-gaussian",
        unit="V",
    )


def iec_esd_pulse(
    *,
    dt_s: float = DEFAULT_ESD_DT_S,
    peak_current_a: float = DEFAULT_ESD_PEAK_CURRENT_A,
    duration_s: float = DEFAULT_ESD_DURATION_S,
    fast_rise_s: float = 0.5e-9,
    fast_decay_s: float = 2.5e-9,
    slow_weight: float = 0.6,
    slow_rise_s: float = 2.0e-9,
    slow_decay_s: float = 40.0e-9,
) -> Waveform:
    """Return a sampled IEC 61000-4-2 short-circuit current approximation.

    The waveform is a two-exponential fit::

        i(t) = A * [(1 - exp(-t/tr_fast)) * exp(-t/td_fast)
                    + w * (1 - exp(-t/tr_slow)) * exp(-t/td_slow)]

    normalised to *peak_current_a*.  The defaults give a ~1.2 ns first peak,
    a ~0.6 ns 10-90 % rise and a tail that decays to ~1/3 of the peak after
    30 ns.  This is a waveform-shape approximation suitable for FDTD/SPICE
    excitation, **not** a certified IEC 61000-4-2 calibration waveform.

    Parameters
    ----------
    dt_s:
        Sample interval in seconds.
    peak_current_a:
        Short-circuit peak current in amperes (30 A is the 8 kV contact
        discharge level; scale down for lower test levels).
    duration_s:
        Total waveform duration in seconds.
    fast_rise_s, fast_decay_s:
        Fast (ESD tip) rise/decay time constants in seconds.
    slow_weight, slow_rise_s, slow_decay_s:
        Weight and time constants of the slow (human-body) tail, in seconds.
    """

    if peak_current_a <= 0.0:
        raise ValueError("peak_current_a must be positive")
    for name, value in (
        ("fast_rise_s", fast_rise_s),
        ("fast_decay_s", fast_decay_s),
        ("slow_rise_s", slow_rise_s),
        ("slow_decay_s", slow_decay_s),
    ):
        if value <= 0.0:
            raise ValueError(f"{name} must be positive")
    if slow_weight < 0.0:
        raise ValueError("slow_weight must be non-negative")

    t = _time_axis(dt_s, duration_s)
    fast = (1.0 - np.exp(-t / fast_rise_s)) * np.exp(-t / fast_decay_s)
    slow = (1.0 - np.exp(-t / slow_rise_s)) * np.exp(-t / slow_decay_s)
    shape = fast + slow_weight * slow
    peak = shape.max()
    if peak <= 0.0:
        raise ValueError("ESD waveform is identically zero")
    values = shape * (peak_current_a / peak)
    return Waveform(t_s=t, values=values, name="iec-61000-4-2", unit="A")


def gaussian_spectrum_bandwidth_hz(
    f0_hz: float,
    bandwidth_hz: float,
    *,
    level_db: float = -20.0,
    dt_s: float = 1e-12,
) -> float:
    """Return the frequency (Hz) at which the sampled Gaussian falls to *level_db*.

    This is a convenience wrapper for validating the excitation bandwidth; it
    uses the analytic baseband envelope, so it is cheap and exact for the
    :func:`gaussian_pulse` shape.
    """

    if level_db >= 0.0:
        raise ValueError("level_db must be negative")
    # |H(f)| = exp(-(pi f tau)^2); solve for the requested relative amplitude.
    tau = np.sqrt(np.log(10.0)) / (np.pi * bandwidth_hz)
    target = 10.0 ** (level_db / 20.0)
    return float(np.sqrt(-np.log(target)) / (np.pi * tau))


__all__ = [
    "DEFAULT_ESD_DT_S",
    "DEFAULT_ESD_DURATION_S",
    "DEFAULT_ESD_PEAK_CURRENT_A",
    "Waveform",
    "derivative_gaussian",
    "gaussian_pulse",
    "gaussian_spectrum_bandwidth_hz",
    "iec_esd_pulse",
]
