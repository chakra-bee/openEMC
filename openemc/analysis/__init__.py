"""Post-processing subpackage: S-params, spectra, metrics, reporting.

Pure NumPy/SciPy/scikit-rf; no simulator or GUI imports.  The public helpers
used by the pipeline are re-exported here for convenience.
"""

from .metrics import (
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
from .spectra import fft_spectrum, peak_frequencies, sample_interval_s, spectral_peaks

__all__ = [
    "compute_all",
    "coupling_ratio",
    "delay_between",
    "fft_spectrum",
    "metrics_summary",
    "peak_amplitude",
    "peak_frequencies",
    "peak_to_peak",
    "rise_time",
    "rms",
    "sample_interval_s",
    "spectral_peaks",
    "threshold_crossing_time",
]
