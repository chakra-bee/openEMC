"""Domain metrics for transient waveforms (pure NumPy).

Everything here operates on real time-domain samples: time in seconds, voltage
(or any linear signal) in volts.  The helper functions are small enough to be
used individually; :func:`compute_all` is the reporting entry point used by the
pipeline, returning a flat JSON-friendly dictionary.

Crossing times are linearly interpolated between samples, so a 10-90 % rise
time is not quantised to the sample interval.  Signals are assumed to be
uniformly sampled for the cross-correlation delay; the threshold delay works on
arbitrary (monotonic) time grids.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

#: Default 10-90 % rise-time fractions.
DEFAULT_RISE_FRAC = (0.1, 0.9)

#: Default delay detection threshold as a fraction of the signal excursion.
DEFAULT_DELAY_FRAC = 0.5

#: Delay estimation methods accepted by :func:`delay_between`.
DELAY_METHODS = ("threshold", "cross_correlation", "xcorr")


def _as_1d(values: object, *, name: str) -> np.ndarray:
    return np.asarray(values, dtype=float).reshape(-1)


def _paired(t: object, v: object) -> tuple[np.ndarray, np.ndarray]:
    time = _as_1d(t, name="t")
    values = _as_1d(v, name="v")
    if time.size != values.size:
        raise ValueError(f"t and v must have equal length (got {time.size} and {values.size})")
    if time.size < 2:
        raise ValueError("at least two samples are required")
    if np.any(np.diff(time) <= 0.0):
        raise ValueError("time samples must be strictly increasing")
    return time, values


def peak_to_peak(v: Sequence[float]) -> float:
    """Return ``max(v) - min(v)`` (same unit as *v*, e.g. volts)."""

    values = _as_1d(v, name="v")
    if values.size == 0:
        raise ValueError("v must contain at least one sample")
    return float(np.max(values) - np.min(values))


def peak_amplitude(v: Sequence[float]) -> float:
    """Return the largest absolute sample ``max|v|`` (e.g. volts)."""

    values = _as_1d(v, name="v")
    if values.size == 0:
        raise ValueError("v must contain at least one sample")
    return float(np.max(np.abs(values)))


def rms(v: Sequence[float]) -> float:
    """Return the root-mean-square value of *v* (same unit as *v*)."""

    values = _as_1d(v, name="v")
    if values.size == 0:
        raise ValueError("v must contain at least one sample")
    return float(np.sqrt(np.mean(np.square(values))))


def coupling_ratio(u_probe: Sequence[float] | float, u_src: Sequence[float] | float) -> float:
    """Return the peak-amplitude coupling ratio ``peak(probe) / peak(source)``.

    Both arguments may be arrays of samples or already-computed scalar peak
    values (e.g. peak amplitudes).  The result is dimensionless and lies in
    ``[0, inf)`` for real signals.  It matches
    :meth:`openemc.em.results.EmResult.coupling_ratio` (peak absolute value,
    not peak-to-peak), so EM and analysis reports agree.

    Raises
    ------
    ValueError
        When the source excursion is zero (the ratio is undefined).
    """

    probe = float(np.max(np.abs(_as_1d(u_probe, name="u_probe"))))
    source = float(np.max(np.abs(_as_1d(u_src, name="u_src"))))
    if source <= 0.0:
        raise ValueError("source waveform is identically zero; coupling ratio is undefined")
    return probe / source


def _crossing_time(
    t: np.ndarray,
    v: np.ndarray,
    level: float,
    *,
    rising: bool,
) -> float | None:
    """Return the first interpolated time where *v* crosses *level*."""

    above = v >= level if rising else v <= level
    indices = np.flatnonzero(above)
    if indices.size == 0:
        return None
    first = int(indices[0])
    if first == 0:
        return float(t[0])
    t0, t1 = float(t[first - 1]), float(t[first])
    v0, v1 = float(v[first - 1]), float(v[first])
    if v1 == v0:
        return t1
    fraction = (level - v0) / (v1 - v0)
    return t0 + fraction * (t1 - t0)


def rise_time(
    t: Sequence[float],
    v: Sequence[float],
    frac: tuple[float, float] = DEFAULT_RISE_FRAC,
) -> float:
    """Return the *frac* rise time of the dominant edge in seconds.

    The waveform is referenced to its first sample and to the extreme
    (maximum or minimum, whichever is farther away).  The returned value is
    the interpolated time between the lower and upper fraction crossings of
    that excursion.  For a clean 0-to-1 step this is the textbook 10-90 %
    rise time; for a pulse the rising edge up to the peak is measured.

    Raises
    ------
    ValueError
        For an empty/flat waveform or fractions outside ``0 <= low < high <= 1``.
    """

    time, values = _paired(t, v)
    low_frac, high_frac = (float(frac[0]), float(frac[1]))
    if not (0.0 <= low_frac < high_frac <= 1.0):
        raise ValueError("frac must satisfy 0 <= low < high <= 1")

    baseline = float(values[0])
    excursion_max = float(np.max(values))
    excursion_min = float(np.min(values))
    if abs(excursion_max - baseline) >= abs(excursion_min - baseline):
        extreme = excursion_max
        rising = True
    else:
        extreme = excursion_min
        rising = False
    span = extreme - baseline
    if span == 0.0:
        raise ValueError("waveform is flat; rise time is undefined")

    low_level = baseline + low_frac * span
    high_level = baseline + high_frac * span
    t_low = _crossing_time(time, values, low_level, rising=rising)
    t_high = _crossing_time(time, values, high_level, rising=rising)
    if t_low is None or t_high is None:
        raise ValueError("waveform does not reach both rise-time thresholds")
    return abs(t_high - t_low)


def threshold_crossing_time(
    t: Sequence[float],
    v: Sequence[float],
    *,
    fraction: float = DEFAULT_DELAY_FRAC,
) -> float:
    """Return the first time *v* reaches ``fraction * max|v|``, in seconds."""

    time, values = _paired(t, v)
    if not (0.0 < fraction <= 1.0):
        raise ValueError("fraction must be in (0, 1]")
    peak = float(np.max(np.abs(values)))
    if peak <= 0.0:
        raise ValueError("waveform is identically zero")
    level = fraction * peak
    # Detect either polarity: whichever side has the first crossing.
    candidates = [
        value
        for value in (
            _crossing_time(time, values, level, rising=True),
            _crossing_time(time, values, -level, rising=False),
        )
        if value is not None
    ]
    if not candidates:
        raise ValueError("waveform never reaches the requested threshold")
    return min(candidates)


def _xcorr_delay(t1: np.ndarray, v1: np.ndarray, t2: np.ndarray, v2: np.ndarray) -> float:
    """Return the lag that maximises the cross-correlation of two signals."""

    dt1 = float(np.mean(np.diff(t1)))
    dt2 = float(np.mean(np.diff(t2)))
    dt = min(dt1, dt2)
    start = max(float(t1[0]), float(t2[0]))
    stop = min(float(t1[-1]), float(t2[-1]))
    if stop <= start:
        raise ValueError("waveforms do not overlap in time")
    count = int(np.floor((stop - start) / dt)) + 1
    grid = start + dt * np.arange(count)
    a = np.interp(grid, t1, v1)
    b = np.interp(grid, t2, v2)
    a = a - np.mean(a)
    b = b - np.mean(b)
    if not np.any(a) or not np.any(b):
        raise ValueError("waveforms are flat; cross-correlation delay is undefined")
    correlation = np.correlate(b, a, mode="full")
    lags = np.arange(-a.size + 1, b.size) * dt
    return float(lags[int(np.argmax(correlation))])


def delay_between(
    t1: Sequence[float],
    v1: Sequence[float],
    t2: Sequence[float],
    v2: Sequence[float],
    *,
    method: str = "threshold",
    fraction: float = DEFAULT_DELAY_FRAC,
) -> float:
    """Return the delay from signal 1 to signal 2 in seconds.

    ``method="threshold"`` (default) compares the first threshold crossings of
    ``fraction * max|v|``; ``method="cross_correlation"`` interpolates both
    waveforms onto a common uniform grid and returns the lag of the maximum
    normalised cross-correlation.  A positive result means signal 2 is later.
    """

    time1, values1 = _paired(t1, v1)
    time2, values2 = _paired(t2, v2)
    key = method.strip().lower()
    if key == "threshold":
        start1 = threshold_crossing_time(time1, values1, fraction=fraction)
        start2 = threshold_crossing_time(time2, values2, fraction=fraction)
        return start2 - start1
    if key in ("cross_correlation", "xcorr"):
        return _xcorr_delay(time1, values1, time2, values2)
    raise ValueError(f"method must be one of {DELAY_METHODS}, got {method!r}")


def compute_all(
    *,
    source_t: Sequence[float],
    source_v: Sequence[float],
    probe_t: Sequence[float] | None = None,
    probe_v: Sequence[float] | None = None,
    rise_frac: tuple[float, float] = DEFAULT_RISE_FRAC,
    delay_frac: float = DEFAULT_DELAY_FRAC,
) -> dict[str, float | None]:
    """Compute the standard metric registry for one source/probe pair.

    Returns a flat mapping with keys such as ``source_peak_v``,
    ``probe_peak_to_peak_v``, ``coupling_ratio``, ``source_rise_time_s`` and
    ``delay_s``.  Metrics that cannot be evaluated (flat or missing probe) are
    ``None`` rather than raising, so reports always render.

    All times are seconds, voltages volts; the coupling ratio is dimensionless.
    """

    time_source, values_source = _paired(source_t, source_v)
    metrics: dict[str, float | None] = {
        "source_peak_v": peak_amplitude(values_source),
        "source_peak_to_peak_v": peak_to_peak(values_source),
        "source_rms_v": rms(values_source),
        "source_rise_time_s": None,
        "probe_peak_v": None,
        "probe_peak_to_peak_v": None,
        "probe_rms_v": None,
        "probe_rise_time_s": None,
        "coupling_ratio": None,
        "delay_s": None,
    }
    try:
        metrics["source_rise_time_s"] = rise_time(time_source, values_source, frac=rise_frac)
    except ValueError:
        pass

    if probe_t is None or probe_v is None:
        return metrics

    time_probe, values_probe = _paired(probe_t, probe_v)
    metrics["probe_peak_v"] = peak_amplitude(values_probe)
    metrics["probe_peak_to_peak_v"] = peak_to_peak(values_probe)
    metrics["probe_rms_v"] = rms(values_probe)
    try:
        metrics["probe_rise_time_s"] = rise_time(time_probe, values_probe, frac=rise_frac)
    except ValueError:
        pass
    try:
        metrics["coupling_ratio"] = coupling_ratio(values_probe, values_source)
    except ValueError:
        pass
    try:
        metrics["delay_s"] = delay_between(
            time_source,
            values_source,
            time_probe,
            values_probe,
            method="threshold",
            fraction=delay_frac,
        )
    except ValueError:
        pass
    return metrics


def metrics_summary(metrics: Mapping[str, object]) -> str:
    """Return a compact one-line human-readable summary of *metrics*."""

    def number(key: str, unit: str = "") -> str:
        value = metrics.get(key)
        if not isinstance(value, (int, float)):
            return "n/a"
        return f"{float(value):.3e}{unit}"

    return (
        f"coupling={number('coupling_ratio')}, "
        f"probe peak={number('probe_peak_v', ' V')}, "
        f"probe p-p={number('probe_peak_to_peak_v', ' V')}, "
        f"delay={number('delay_s', ' s')}"
    )


__all__ = [
    "DEFAULT_DELAY_FRAC",
    "DEFAULT_RISE_FRAC",
    "DELAY_METHODS",
    "compute_all",
    "coupling_ratio",
    "delay_between",
    "metrics_summary",
    "peak_amplitude",
    "peak_to_peak",
    "rise_time",
    "rms",
    "threshold_crossing_time",
]
