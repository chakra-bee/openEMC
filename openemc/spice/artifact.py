"""Late-time fit-artifact detection for the ESD probe waveform.

A vector-fitted board model can contain poles that appear only because the
low-frequency FDTD data is noisy.  The resulting ngspice waveform then shows
late bumps that the raw FDTD waveform does not have (the moat / isolation
controls are the canonical example: a real first pulse of -0.017 V followed by
a fitted -0.055 V excursion at 8.6 ns).

This module is intentionally small and pure (NumPy only, no ngspice, no
:mod:`openemc.em`): given the SPICE probe waveform and, optionally, the raw
FDTD probe waveform, it

1. finds the **first-pulse window** (2 ns by default, or supplied by the
   caller);
2. compares the largest later excursion with the first-pulse magnitude;
3. flags the waveform when the later excursion dominates *and* the raw FDTD
   waveform shows no comparable relative late feature;
4. returns a JSON-friendly report plus the pulse-window and global extrema so
   the pipeline can report the trustworthy first-pulse number as the headline
   and the artifact as a warning.

:func:`raw_pulse_window` is also provided for diagnostics: it locates a raw
FDTD pulse's decay, but the guard itself uses the fixed window because a raw
ring can dip below the decay fraction within its own first lobe.

The check is deliberately conservative: a physical low-frequency rebound can
be almost as large as the first trough (the plane control is -0.164 V then
+0.147 V), so an excursion is only an artifact when it *exceeds* the first
pulse and the raw data does not support that ratio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

#: Default pulse-window end when no raw FDTD waveform is available, seconds.
DEFAULT_PULSE_WINDOW_S = 2.0e-9

#: Raw FDTD decay fraction that defines the end of its first pulse.
DEFAULT_RAW_DECAY_FRACTION = 0.10

#: Minimum late/pulse ratio that can be flagged as an artifact.
DEFAULT_LATE_RATIO_THRESHOLD = 1.0

#: How much larger the SPICE late/pulse ratio must be than the raw one.
DEFAULT_RAW_RATIO_MARGIN = 3.0


@dataclass(frozen=True)
class ArtifactReport:
    """JSON-friendly result of :func:`detect_fit_artifact`."""

    flagged: bool
    pulse_window_s: tuple[float, float]
    pulse_min_v: float
    pulse_min_time_s: float
    pulse_max_v: float
    pulse_max_time_s: float
    late_peak_abs_v: float
    late_peak_time_s: float
    global_min_v: float
    global_min_time_s: float
    global_max_v: float
    global_max_time_s: float
    late_to_pulse_ratio: float
    raw_late_to_pulse_ratio: float | None = None
    threshold: float = DEFAULT_LATE_RATIO_THRESHOLD
    raw_margin: float = DEFAULT_RAW_RATIO_MARGIN
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def as_metadata(self) -> dict[str, Any]:
        """Return a plain mapping suitable for ``spice_metadata``."""

        return {
            "flagged": bool(self.flagged),
            "pulse_window_s": [float(v) for v in self.pulse_window_s],
            "pulse_min_v": float(self.pulse_min_v),
            "pulse_min_time_s": float(self.pulse_min_time_s),
            "pulse_max_v": float(self.pulse_max_v),
            "pulse_max_time_s": float(self.pulse_max_time_s),
            "late_peak_abs_v": float(self.late_peak_abs_v),
            "late_peak_time_s": float(self.late_peak_time_s),
            "global_min_v": float(self.global_min_v),
            "global_min_time_s": float(self.global_min_time_s),
            "global_max_v": float(self.global_max_v),
            "global_max_time_s": float(self.global_max_time_s),
            "late_to_pulse_ratio": float(self.late_to_pulse_ratio),
            "raw_late_to_pulse_ratio": (
                None
                if self.raw_late_to_pulse_ratio is None
                else float(self.raw_late_to_pulse_ratio)
            ),
            "threshold": float(self.threshold),
            "raw_margin": float(self.raw_margin),
            "reasons": list(self.reasons),
        }


def _clean(time_s: Any, values: Any, name: str) -> tuple[np.ndarray, np.ndarray]:
    time = np.asarray(time_s, dtype=float).reshape(-1)
    data = np.asarray(values, dtype=float).reshape(-1)
    if time.size != data.size:
        raise ValueError(f"{name} time and voltage arrays must have equal length")
    if time.size < 2:
        raise ValueError(f"{name} needs at least two samples")
    if not np.all(np.isfinite(time)) or not np.all(np.isfinite(data)):
        raise ValueError(f"{name} contains non-finite samples")
    order = np.argsort(time)
    return time[order], data[order]


def raw_pulse_window(
    raw_time_s: Any,
    raw_voltage_v: Any,
    *,
    decay_fraction: float = DEFAULT_RAW_DECAY_FRACTION,
) -> tuple[float, float]:
    """Return the raw FDTD first-pulse window ``(start, end)`` in seconds.

    The window starts at the first sample and ends at the first time after the
    absolute peak where the raw signal has decayed below *decay_fraction* of
    its peak.  The full record is used when it never decays that far.
    """

    time, values = _clean(raw_time_s, raw_voltage_v, "raw probe")
    if not 0.0 < float(decay_fraction) <= 1.0:
        raise ValueError("decay_fraction must be in (0, 1]")
    magnitude = np.abs(values)
    peak_index = int(np.argmax(magnitude))
    peak = float(magnitude[peak_index])
    if peak <= 0.0:
        return float(time[0]), float(time[-1])
    below = np.nonzero(magnitude[peak_index:] <= float(decay_fraction) * peak)[0]
    end = float(time[peak_index + below[0]]) if below.size else float(time[-1])
    # Never end before the peak itself.
    end = max(end, float(time[peak_index]))
    return float(time[0]), end


def detect_fit_artifact(
    time_s: Any,
    voltage_v: Any,
    *,
    raw_time_s: Any | None = None,
    raw_voltage_v: Any | None = None,
    pulse_window_s: tuple[float, float] | None = None,
    threshold: float = DEFAULT_LATE_RATIO_THRESHOLD,
    raw_margin: float = DEFAULT_RAW_RATIO_MARGIN,
) -> ArtifactReport:
    """Detect a late-time excursion not supported by the raw FDTD waveform.

    Parameters
    ----------
    time_s, voltage_v:
        SPICE probe waveform (seconds, volts).
    raw_time_s, raw_voltage_v:
        Optional raw FDTD probe waveform from the forward excitation.  When
        given, (a) the pulse window is derived from its first-pulse decay and
        (b) the late/pulse ratio is compared against the raw ratio.
    pulse_window_s:
        Explicit ``(start, end)`` pulse window; overrides the raw-derived one.
    threshold:
        Minimum ``late_peak / |pulse_min|`` ratio for an artifact.
    raw_margin:
        The SPICE late/pulse ratio must also exceed the raw ratio by this
        factor (only applied when a raw waveform is supplied).

    Returns
    -------
    ArtifactReport
        ``flagged`` is ``True`` when the late excursion dominates the first
        pulse without raw-FDTD support.
    """

    time, values = _clean(time_s, voltage_v, "SPICE probe")
    if threshold <= 0.0:
        raise ValueError("threshold must be positive")
    if raw_margin <= 0.0:
        raise ValueError("raw_margin must be positive")

    raw_ratio: float | None = None
    window: tuple[float, float]
    if pulse_window_s is not None:
        window = (float(pulse_window_s[0]), float(pulse_window_s[1]))
    else:
        # A fixed first-pulse window is more robust than deriving one from the
        # raw waveform: the FDTD pulse can cross zero and re-enter the decay
        # fraction within its own ring, which would truncate the window too
        # early.  2 ns comfortably contains every ESD first pulse seen so far
        # and can be overridden by the caller.
        window = (
            float(time[0]),
            min(float(time[-1]), float(time[0]) + DEFAULT_PULSE_WINDOW_S),
        )
    if window[1] <= window[0]:
        raise ValueError("pulse window end must be greater than its start")

    in_window = (time >= window[0]) & (time <= window[1])
    if not np.any(in_window):
        in_window = time <= window[1]
    window_values = values[in_window]
    window_times = time[in_window]
    trough = int(np.argmin(window_values))
    crest = int(np.argmax(window_values))
    pulse_min = float(window_values[trough])
    pulse_min_time = float(window_times[trough])
    pulse_max = float(window_values[crest])
    pulse_max_time = float(window_times[crest])

    late = time > window[1]
    if np.any(late):
        late_values = values[late]
        late_times = time[late]
        late_index = int(np.argmax(np.abs(late_values)))
        late_peak = float(np.abs(late_values[late_index]))
        late_time = float(late_times[late_index])
    else:
        late_peak = 0.0
        late_time = float(window[1])

    if raw_time_s is not None and raw_voltage_v is not None:
        raw_time, raw_values = _clean(raw_time_s, raw_voltage_v, "raw probe")
        # Compare with the *same* first-pulse window as the SPICE waveform so
        # a raw ring that dips below a decay fraction cannot truncate it.
        raw_in = (raw_time >= window[0]) & (raw_time <= window[1])
        raw_peak = float(np.max(np.abs(raw_values[raw_in]))) if np.any(raw_in) else 0.0
        raw_late = raw_time > window[1]
        raw_late_peak = (
            float(np.max(np.abs(raw_values[raw_late]))) if np.any(raw_late) else 0.0
        )
        if raw_peak > 0.0:
            raw_ratio = raw_late_peak / raw_peak

    peak_scale = max(abs(pulse_min), abs(pulse_max), 1e-15)
    ratio = late_peak / peak_scale

    reasons: list[str] = []
    flagged = False
    if ratio > threshold:
        flagged = True
        reasons.append(
            f"late excursion {late_peak:.4g} V at {late_time * 1e9:.2f} ns exceeds the "
            f"first-pulse magnitude {peak_scale:.4g} V (ratio {ratio:.2f})"
        )
        if raw_ratio is not None and ratio > float(raw_margin) * max(raw_ratio, 1e-12):
            reasons.append(
                f"raw FDTD late/pulse ratio is only {raw_ratio:.3g} "
                f"(margin {raw_margin:g})"
            )
        elif raw_ratio is not None:
            # The raw waveform has a comparable late feature; not an artifact.
            flagged = False
            reasons.append(
                f"raw FDTD supports a comparable late feature (ratio {raw_ratio:.3g})"
            )

    global_min_index = int(np.argmin(values))
    global_max_index = int(np.argmax(values))
    return ArtifactReport(
        flagged=bool(flagged),
        pulse_window_s=window,
        pulse_min_v=pulse_min,
        pulse_min_time_s=pulse_min_time,
        pulse_max_v=pulse_max,
        pulse_max_time_s=pulse_max_time,
        late_peak_abs_v=late_peak,
        late_peak_time_s=late_time,
        global_min_v=float(values[global_min_index]),
        global_min_time_s=float(time[global_min_index]),
        global_max_v=float(values[global_max_index]),
        global_max_time_s=float(time[global_max_index]),
        late_to_pulse_ratio=float(ratio),
        raw_late_to_pulse_ratio=raw_ratio,
        threshold=float(threshold),
        raw_margin=float(raw_margin),
        reasons=tuple(reasons),
    )


__all__ = [
    "DEFAULT_LATE_RATIO_THRESHOLD",
    "DEFAULT_PULSE_WINDOW_S",
    "DEFAULT_RAW_DECAY_FRACTION",
    "DEFAULT_RAW_RATIO_MARGIN",
    "ArtifactReport",
    "detect_fit_artifact",
    "raw_pulse_window",
]
