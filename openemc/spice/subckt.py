"""Board S/Z-parameter to ngspice subcircuit synthesis.

Efref checkpoint (ngspice 45.2, verified 2026-12-13)
====================================================

The M2 plan asked for an empirical check of ngspice's ``E ... FREQ`` /
"Efref" frequency-table element before relying on it.  Findings on
``ngspice-45.2`` (``/usr/bin/ngspice``, source build "Fri Sep 12 2025"):

**Accepted syntax (AC analysis only)**

.. code-block:: none

    EXFER out 0 FREQ {V(in)} = R_I
    +(0 1 0) (1e6 0.5 0) (1e9 0.1 0)

* ``FREQ {<control expression>} = <keyword> <table>`` where the keyword is
  ``MAG`` (linear gain + degrees, the default phase unit), ``DEG``, ``RAD``,
  ``DB`` (gain in dB + degrees) or ``R_I`` (real + imaginary parts).
* The table is a list of ``(frequency, real, imag)`` tuples.  Frequencies are
  in **Hz**.  Both spaces and commas separate the three fields.
* 45.2 quirk 1: a ``Hz`` suffix on the frequency (as printed in the manual)
  makes the parser fail with ``Undefined parameter [v]``.  Emit bare numbers.
* 45.2 quirk 2: the **first** frequency must be a **single-digit integer
  literal** (``0``-``9``).  ``0`` is the natural DC point; ``10``, ``1e3`` or
  ``2.0`` in the first tuple fail with ``Undefined parameter [v]``.  Later
  tuples accept scientific notation.
* The response is multiplied by the control expression with no
  normalisation.  AC interpolation is **piecewise linear in frequency**;
  below the first point the first value is held and above the last point the
  last value is held (tested from 10 mHz to 1 THz).

**Transient analysis is not supported in 45.2**

The ``E ... FREQ`` element is not a native transient device: ngspice rewrites
it into an XSPICE ``xfer`` code model.  In transient mode the log contains::

    Instance: a_gen_out   Message: The xfer code model does not support transient analysis.

and the source behaves as a constant gain equal to its DC/first-table value
(it does not convolve).  A unity table therefore passes the control waveform
through unchanged, and an RC-low-pass table never produces the exponential
step response.  This is independent of the element name
(``Efref`` vs ``Eout``) and of ``uic``.  The manual (v45/v47) confirms "only
AC analysis is supported".  **Efref therefore cannot implement the M2
transient and the project pivots to vector fitting.**

Chosen fallback: vector-fitted Z-parameter state space
======================================================

The board is represented as the open-circuit two-port

.. code-block:: none

    V1(f) = Z11(f) * I1(f) + Z12(f) * I2(f)
    V2(f) = Z21(f) * I1(f) + Z22(f) * I2(f)

with the probe open (``I2 = 0``).  Only ``Z11`` (input impedance seen by the
gun) and ``Z21`` (transfer impedance to the probe) are needed.  Each is fitted
independently with :class:`skrf.vectorFitting.VectorFitting` (pole/residue
form) and realised as a small state-space network driven by the sensed
injection current:

* a 0 V source ``V1`` in series with port 1 senses ``I1 = i(V1)``;
* one 1 nF state capacitor per real pole (two per complex-conjugate pair),
  with a resistor ``R = -1/(Re(p) * C)`` and cross-coupling ``±Im(p) * C``;
* a behavioural voltage source drives ``V1`` from ``Z11(s) * I1`` and another
  drives the probe from ``Z21(s) * I1``.

The 1 nF state capacitors keep every resistor in a numerically comfortable
range (instead of ngspice's 1e-12 ohm clamp for 1 F realisations).  The
Y-parameter/Thevenin alternative (input admittance plus a voltage-transfer
block) was also considered; the direct Z form is simpler here because the
probe is open (``I2 = 0``), so only ``Z11`` and ``Z21`` are required.  A
passive RLC/Cauer one-port synthesis was **not** used: ``Z21`` is a transfer
impedance, not a positive-real one-port impedance (its real part changes sign
with frequency), so a passive one-port synthesis of it is not generally
valid.  The state-space realisation of the same pole/residue model is stable,
handles ``Z21`` directly and is numerically robust.  The gun itself (see
:mod:`openemc.spice.sources`) is a physical 150 pF / 330 ohm network, so the
board loading is included.  The S-parameter state-space export of
scikit-rf was evaluated and also works in ngspice, but its Z21 low-frequency
extrapolation is poor because it weights absolute S error while the probe
port is nearly open (``S22 ~ 1``); the direct Z fit is better conditioned.

Data-quality caveat and weighted fitting (M3)
---------------------------------------------
The testboard's FDTD ``Z21`` between ~50 and ~300 MHz is visibly noisy
(the real part changes sign on a 25 MHz grid) because the transfer impedance
is tiny compared with the port impedances.  A plain least-squares vector fit
chases that oscillation and places spurious low-frequency poles; in the
ngspice transient they show up as late bumps that are not present in the raw
FDTD waveform (the moat/isolation controls: the fitted waveform reaches
-0.055 V at 8.6 ns even though its physical first pulse is only -0.017 V).

M3 **can down-weight low-frequency / low-magnitude samples** before fitting
(``weighted=True``, opt-in; off by default so the M2 board model and its
established pulse/tail behaviour are unchanged).  For each response ``H`` the
reliability weight is

.. code-block:: none

    w(f) = clip((|H(f)| / max|H|)**exponent, floor, 1)

with ``exponent`` and ``floor`` configurable (:data:`DEFAULT_WEIGHT_EXPONENT`,
:data:`DEFAULT_WEIGHT_FLOOR`).  A sample is kept with *density* proportional
to ``w`` (deterministic stratified selection), which is equivalent to a
weighted least-squares fit with integer weights: full-weight samples are all
kept, low-weight (noise-dominated) samples are thinned instead of dropped
abruptly.  On high-coupling boards the low-frequency transfer is large, the
weights are ~1 and the fit is unchanged; on low-coupling boards the tiny,
noise-dominated near-DC samples no longer manufacture poles.  The trade-off
is that the weighted low-frequency estimate no longer averages the noise, so
the first-pulse amplitude and the slow tail can move by ~10-20 %; that is why
weighting is **opt-in**.  The pipeline uses the unweighted model and reports
the first-pulse (artifact-excluded) bounce from
:mod:`openemc.spice.artifact` as the headline metric.

``Z11`` is only fitted with weights when ``weight_z11`` is enabled (default)
because its magnitude is usually dominated by the real, smooth input
impedance; ``Z21`` is the response that benefits most from weighting.  The
synthetic low-frequency points below the measured band still enforce the
physical ``Z21(0) = 0`` limit; the tolerance for reporting a bad DC
extrapolation is configurable (``dc_floor_ratio``).  Fitted poles are checked
for stability/marginality and ``Z11`` is checked for a negative real part
(passivity); deviations are
nudged/rescaled where safe and recorded under ``passivity`` in the metadata.
"""

from __future__ import annotations

import json
import warnings as _warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import skrf  # type: ignore[import-untyped]
from skrf.vectorFitting import VectorFitting  # type: ignore[import-untyped]

#: Default reference impedance for Touchstone/S-parameter input, in ohms.
DEFAULT_REFERENCE_OHM = 50.0

#: Name of the generated ngspice subcircuit.
BOARD_SUBCKT_NAME = "OPENEMC_BOARD"

#: Pins of the generated subcircuit: port 1 signal/reference, port 2 signal/reference.
BOARD_PINS = ("inj", "ref", "prb", "pref")

#: State capacitance used by the realisation; large enough to avoid tiny resistors.
DEFAULT_STATE_CAPACITANCE_F = 1e-9

#: Default target RMS error for the vector fit.
DEFAULT_FIT_TARGET_ERROR = 1e-5

#: Default maximum model order (real poles + twice complex poles).
DEFAULT_FIT_MAX_ORDER = 40

#: Synthetic low-frequency samples inserted below the FDTD band, in hertz.
DEFAULT_LOW_FREQ_POINTS_HZ = (1.0e5, 1.0e6, 1.0e7)

#: Default exponent of the sample-reliability weight ``(|H| / max|H|)**exponent``.
DEFAULT_WEIGHT_EXPONENT = 1.0

#: Default lower bound of the sample-reliability weight (never fully discard).
DEFAULT_WEIGHT_FLOOR = 0.05

#: Default relative floor for the ``Z21(0)`` extrapolation warning.
DEFAULT_DC_FLOOR_RATIO = 0.02

#: Poles faster than this multiple of the fit bandwidth are folded into the constant.
_POLE_PRUNING_FACTOR = 50.0

#: Relative pole real-part tolerance below which a pole is treated as marginal.
_MARGINAL_POLE_TOLERANCE = 1e-6


class BoardModelError(RuntimeError):
    """Raised when frequency-domain board data cannot be fitted or synthesised."""


class EfrefUnsupportedError(BoardModelError):
    """Raised when the unusable ``E ... FREQ`` strategy is requested.

    ngspice 45.2 rewrites ``E ... FREQ`` to an XSPICE ``xfer`` model that only
    supports AC analysis; in transient it applies only its DC table gain.  Use
    ``strategy="vectorfit"`` instead (see the module docstring).
    """


@dataclass(frozen=True)
class RationalModel:
    """A real rational response ``H(s) = d + s*e + sum(r_k/(s-p_k))``.

    Units are those of the fitted response (ohms for Z11/Z21).  Pole pairs
    returned by the fit are conjugate; only the positive-imaginary pole is
    used as the pair representative.
    """

    name: str
    poles: np.ndarray
    residues: np.ndarray
    constant: float = 0.0
    proportional: float = 0.0
    rms_error: float = 0.0
    relative_error_median: float = 0.0
    relative_error_p90: float = 0.0
    relative_error_max: float = 0.0
    normalized_abs_error: float = 0.0
    pruned_poles: int = 0
    fit_warnings: tuple[str, ...] = ()

    def evaluate(self, freq_hz: Sequence[float] | np.ndarray) -> np.ndarray:
        """Evaluate the fitted response at frequencies in hertz."""

        freqs = np.asarray(freq_hz, dtype=float)
        s = 2j * np.pi * freqs
        response = np.full(s.shape, complex(self.constant) + complex(self.proportional) * s)
        for pole, residue in zip(self.poles, self.residues, strict=True):
            if np.imag(pole) == 0.0:
                response += residue / (s - pole)
            else:
                response += residue / (s - pole) + np.conjugate(residue) / (
                    s - np.conjugate(pole)
                )
        return response

    @property
    def pole_count(self) -> int:
        """Number of modelled poles (complex pairs counted once each)."""

        return int(self.poles.size)

    def as_metadata(self) -> dict[str, Any]:
        """Return a JSON-friendly description of the model."""

        return {
            "name": self.name,
            "poles": [[float(np.real(p)), float(np.imag(p))] for p in self.poles],
            "residues": [[float(np.real(r)), float(np.imag(r))] for r in self.residues],
            "constant": float(self.constant),
            "proportional": float(self.proportional),
            "poles_count": self.pole_count,
            "rms_error": float(self.rms_error),
            "relative_error_median": float(self.relative_error_median),
            "relative_error_p90": float(self.relative_error_p90),
            "relative_error_max": float(self.relative_error_max),
            "normalized_abs_error": float(self.normalized_abs_error),
            "pruned_poles": int(self.pruned_poles),
            "fit_warnings": list(self.fit_warnings),
        }


def as_network(
    data: Any,
    *,
    reference_ohm: float = DEFAULT_REFERENCE_OHM,
) -> skrf.Network:
    """Convert supported board data into a 2-port :class:`skrf.Network`.

    Accepted inputs:

    * :class:`skrf.Network` (must have two ports);
    * a path to a Touchstone file (``.s2p``);
    * a mapping with ``freq_hz``/``frequency_hz`` (or ``f``), ``s``/``S``
      (shape ``(n, 2, 2)``) and optional scalar/array ``z0``;
    * an ``EmResult``-like object exposing ``ports`` and ``s_parameters()``.
      The full 2-port matrix must be present; a single-excitation result
      raises :class:`BoardModelError` rather than guessing S12/S22.
    * a tuple/list of such one-excitation ``EmResult``-like objects (one per
      port driven), which are combined into the full 2-port matrix.  Only
      excited-port columns are trusted; passive-port "measurements" are
      ignored because they are numerical noise.

    The returned network is always 2-port and referenced to
    *reference_ohm* (unless an input Network carries its own ``z0``).
    """

    if isinstance(data, skrf.Network):
        network = data.copy()
    elif isinstance(data, (str, Path)):
        try:
            network = skrf.Network(str(data))
        except Exception as exc:
            raise BoardModelError(f"cannot read Touchstone/Network from {data}: {exc}") from exc
    elif isinstance(data, Mapping):
        network = _network_from_mapping(data, reference_ohm=reference_ohm)
    elif hasattr(data, "s_parameters") and hasattr(data, "ports"):
        network = _network_from_em_result(data, reference_ohm=reference_ohm)
    elif isinstance(data, (tuple, list)) and data and hasattr(data[0], "s_parameters"):
        network = _network_from_em_results(data, reference_ohm=reference_ohm)
    elif isinstance(data, tuple) and len(data) >= 2:
        freq, values = data[0], data[1]
        z0 = data[2] if len(data) > 2 else reference_ohm
        network = _network_from_arrays(freq, values, z0=z0)
    else:
        raise BoardModelError(
            "unsupported board data; pass a 2-port skrf.Network, a Touchstone path, "
            "a mapping with freq_hz/s, or an EmResult-like object"
        )

    if network.nports != 2:
        raise BoardModelError(
            f"board subcircuit synthesis needs a 2-port network, got {network.nports} ports"
        )
    if network.frequency.npoints < 4:
        raise BoardModelError("at least four frequency points are required for a fit")
    if not np.all(np.isfinite(network.s)):
        raise BoardModelError("network contains non-finite S-parameters")
    return network


def _network_from_arrays(
    freq_hz: Any,
    s: Any,
    *,
    z0: Any = DEFAULT_REFERENCE_OHM,
) -> skrf.Network:
    freq = np.asarray(freq_hz, dtype=float).reshape(-1)
    values = np.asarray(s, dtype=complex)
    if values.ndim != 3 or values.shape[0] != freq.size or values.shape[1:] != (2, 2):
        raise BoardModelError(
            f"S must have shape (n_freq, 2, 2), got {values.shape} for {freq.size} frequencies"
        )
    z0_array = np.asarray(z0, dtype=float)
    if z0_array.ndim == 0:
        z0_value: Any = float(z0_array)
    elif z0_array.ndim == 1 and z0_array.size == 2:
        if np.allclose(z0_array[0], z0_array[1]):
            z0_value = float(z0_array[0])
        else:
            z0_value = np.broadcast_to(z0_array.reshape(1, 2), (freq.size, 2))
    else:
        raise BoardModelError("z0 must be a scalar or two-element vector")
    return skrf.Network(
        frequency=skrf.Frequency.from_f(freq, unit="hz"),
        s=values,
        z0=z0_value,
    )


def _network_from_mapping(data: Mapping[str, Any], *, reference_ohm: float) -> skrf.Network:
    freq = None
    for key in ("freq_hz", "frequency_hz", "f", "frequency"):
        if key in data:
            freq = data[key]
            break
    if freq is None:
        raise BoardModelError("mapping input needs a 'freq_hz' (or 'frequency_hz'/'f') key")
    values = None
    for key in ("s", "S", "sparams", "s_parameters"):
        if key in data:
            values = data[key]
            break
    if values is None:
        raise BoardModelError("mapping input needs an 's' (or 'S') key")
    return _network_from_arrays(
        freq,
        values,
        z0=data.get("z0", data.get("z0_ohm", reference_ohm)),
    )


def _em_result_terms(data: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, list[tuple[int, int]]]:
    """Return (freq, S, filled-mask, z0, measured terms) from an EmResult-like object.

    Only columns belonging to an **excited** port are trusted.  A passive
    port can expose a numerically non-zero incident-wave vector in the raw
    result, so treating every ``s_parameters()`` entry as a real S term would
    silently inject noise into S12/S22 for a single-excitation run.
    """

    ports = list(data.ports)
    by_number = {port.number: port for port in ports}
    if 1 not in by_number or 2 not in by_number:
        raise BoardModelError("EmResult-like input must contain ports 1 and 2")
    freq = np.asarray(by_number[1].freq_hz, dtype=float)
    measured = data.s_parameters()
    values = np.zeros((freq.size, 2, 2), dtype=complex)
    filled = np.zeros((2, 2), dtype=bool)
    for source in ports:
        if getattr(source, "kind", "") != "excite":
            continue
        j = int(source.number)
        if j not in (1, 2):
            continue
        for i in (1, 2):
            term = measured.get((i, j))
            if term is None:
                continue
            values[:, i - 1, j - 1] = np.asarray(term, dtype=complex).reshape(-1)
            filled[i - 1, j - 1] = True
    z0 = (
        float(by_number[1].reference_ohm)
        if getattr(by_number[1], "reference_ohm", None)
        else DEFAULT_REFERENCE_OHM
    )
    terms = [(i + 1, j + 1) for i in range(2) for j in range(2) if filled[i, j]]
    return freq, values, filled, z0, terms


def _network_from_em_result(data: Any, *, reference_ohm: float) -> skrf.Network:
    """Build a 2-port Network from one EmResult-like object (duck typed)."""

    freq, values, filled, z0, terms = _em_result_terms(data)
    if not np.all(filled):
        missing = [(i, j) for i in (1, 2) for j in (1, 2) if not filled[i - 1, j - 1]]
        raise BoardModelError(
            "a single EmResult-like object does not contain a full 2-port S matrix; "
            f"missing {missing} (measured: {terms}). Run the second excitation "
            "direction (port roles swapped) and pass both results as a tuple, or "
            "combine them into an skrf.Network."
        )
    return _network_from_arrays(freq, values, z0=z0 or reference_ohm)


def _network_from_em_results(data: Sequence[Any], *, reference_ohm: float) -> skrf.Network:
    """Combine several one-excitation EmResult-like objects into one 2-port."""

    if not data:
        raise BoardModelError("no EmResult-like objects supplied")
    first_freq, first_values, first_filled, first_z0, _terms = _em_result_terms(data[0])
    freq = first_freq
    values = np.zeros((freq.size, 2, 2), dtype=complex)
    filled = np.zeros((2, 2), dtype=bool)
    z0 = first_z0
    for i in range(2):
        for j in range(2):
            if first_filled[i, j]:
                values[:, i, j] = first_values[:, i, j]
                filled[i, j] = True
    for item in data[1:]:
        item_freq, item_values, item_filled, item_z0, _terms = _em_result_terms(item)
        if item_freq.size != freq.size or not np.allclose(item_freq, freq):
            raise BoardModelError(
                "combined EmResult-like objects must use the same frequency grid"
            )
        z0 = z0 or item_z0
        for i in range(2):
            for j in range(2):
                if item_filled[i, j]:
                    values[:, i, j] = item_values[:, i, j]
                    filled[i, j] = True
    if not np.all(filled):
        missing = [(i, j) for i in (1, 2) for j in (1, 2) if not filled[i - 1, j - 1]]
        raise BoardModelError(
            f"combined EmResult-like objects still miss S terms {missing}; "
            "run both excitation directions and pass both results"
        )
    return _network_from_arrays(freq, values, z0=z0 or reference_ohm)


def _select_band(
    network: skrf.Network,
    *,
    fmax_hz: float | None,
    fmin_hz: float | None,
) -> tuple[np.ndarray, np.ndarray]:
    freq = np.asarray(network.f, dtype=float)
    order = np.argsort(freq)
    freq = freq[order]
    s = np.asarray(network.s, dtype=complex)[order]
    keep = np.ones(freq.size, dtype=bool)
    if fmax_hz is not None:
        if fmax_hz <= 0.0:
            raise BoardModelError("fmax_hz must be positive")
        keep &= freq <= float(fmax_hz)
    if fmin_hz is not None:
        if fmin_hz < 0.0:
            raise BoardModelError("fmin_hz must be non-negative")
        keep &= freq >= float(fmin_hz)
    freq = freq[keep]
    s = s[keep]
    if freq.size < 4:
        raise BoardModelError(
            f"only {freq.size} frequency points remain after band selection; need at least four"
        )
    return freq, s


def _z_from_s(freq: np.ndarray, s: np.ndarray, z0: Any) -> np.ndarray:
    """Convert S to Z for a 2-port with reference impedance *z0*.

    ``z0`` may be a scalar or a two-element vector (per-port reference
    impedances).  The general formula is
    ``Z = sqrt(Z0) (I + S) (I - S)^-1 sqrt(Z0)``.
    """

    z0_vector = np.asarray(z0, dtype=float).reshape(-1)
    if z0_vector.size == 1:
        z0_vector = np.full(2, float(z0_vector[0]))
    if z0_vector.size != 2 or np.any(z0_vector <= 0.0):
        raise BoardModelError("reference impedance must be a positive scalar or two-vector")
    root = np.diag(np.sqrt(z0_vector))
    identity = np.eye(2, dtype=complex)
    z = np.empty_like(s)
    for index in range(freq.size):
        matrix = s[index]
        try:
            z[index] = root @ (identity + matrix) @ np.linalg.inv(identity - matrix) @ root
        except np.linalg.LinAlgError as exc:
            raise BoardModelError(
                f"S matrix is singular at {freq[index]:.6g} Hz; cannot convert to Z"
            ) from exc
    return z


def _dc_estimate(values: np.ndarray, freq: np.ndarray) -> float:
    """Linear-extrapolate the real part of *values* to DC; clamp to positive."""

    count = min(8, freq.size)
    if count < 2:
        estimate = float(np.real(values[0]))
    else:
        estimate = float(np.polyfit(freq[:count], np.real(values[:count]), 1)[-1])
    if not np.isfinite(estimate):
        estimate = float(np.real(values[0]))
    if estimate < 0.0:
        estimate = max(float(np.real(values[0])), 1e-3)
    return estimate


def _fit_warnings(callable_: Any) -> tuple[Any, tuple[str, ...]]:
    """Run *callable_* while capturing warnings; return (result, messages)."""

    with _warnings.catch_warnings(record=True) as records:
        _warnings.simplefilter("always")
        result = callable_()
    return result, tuple(str(record.message) for record in records)


def _prune_fast_poles(
    poles: np.ndarray,
    residues: np.ndarray,
    constant: float,
    *,
    fmax_hz: float,
) -> tuple[np.ndarray, np.ndarray, float, int]:
    """Fold poles far above the fit band into the constant term.

    A pole much faster than the highest fitted frequency contributes
    ``-r/p`` at low frequency.  Removing it avoids very fast state variables
    (and ngspice's tiny-resistor clamp) without changing the in-band response.
    """

    if poles.size == 0:
        return poles, residues, constant, 0
    limit = 2.0 * np.pi * max(fmax_hz, 1.0) * _POLE_PRUNING_FACTOR
    keep = np.ones(poles.size, dtype=bool)
    added = 0.0
    pruned = 0
    for index, pole in enumerate(poles):
        if abs(pole) <= limit:
            continue
        residue = residues[index]
        if np.imag(pole) == 0.0:
            added += float(np.real(-residue / pole))
            keep[index] = False
            pruned += 1
        else:
            if np.imag(pole) < 0.0:
                continue
            added += float(np.real(-2.0 * residue / pole))
            keep[index] = False
            # Drop the conjugate partner as well.
            for partner in range(index + 1, poles.size):
                if np.isclose(poles[partner], np.conjugate(pole), rtol=1e-6, atol=1e-9):
                    keep[partner] = False
                    break
            pruned += 1
    return poles[keep], residues[keep], constant + added, pruned


def _relative_stats(
    model_values: np.ndarray,
    reference_values: np.ndarray,
) -> tuple[float, float, float, float]:
    """Return (median, p90, max) relative error and normalized absolute error."""

    magnitude = np.abs(reference_values)
    floor = max(1e-12, 1e-3 * float(np.max(magnitude)))
    relative = np.abs(model_values - reference_values) / np.maximum(magnitude, floor)
    absolute = float(np.max(np.abs(model_values - reference_values)))
    normalized = absolute / max(float(np.max(magnitude)), 1e-12)
    return (
        float(np.median(relative)),
        float(np.percentile(relative, 90)),
        float(np.max(relative)),
        normalized,
    )


def _density_weights(
    response: np.ndarray,
    *,
    exponent: float,
    floor: float,
) -> np.ndarray:
    """Return per-sample reliability weights in ``[floor, 1]``.

    ``w = clip((|H| / max|H|)**exponent, floor, 1)``.  ``floor`` keeps a small
    statistical weight so a noisy near-DC sample is thinned, not discarded
    entirely, and ``exponent`` controls how aggressively small magnitudes are
    suppressed.
    """

    if exponent <= 0.0:
        raise BoardModelError("weight_exponent must be positive")
    if not 0.0 < floor <= 1.0:
        raise BoardModelError("weight_floor must be in (0, 1]")
    magnitude = np.abs(np.asarray(response, dtype=complex))
    scale = float(np.max(magnitude)) if magnitude.size else 0.0
    if not np.isfinite(scale) or scale <= 0.0:
        return np.ones(magnitude.shape, dtype=float)
    return np.clip((magnitude / scale) ** float(exponent), float(floor), 1.0)


def _density_mask(weights: np.ndarray) -> np.ndarray:
    """Select samples with density proportional to *weights*.

    The deterministic stratified pass keeps every unit of accumulated weight:
    a full-weight sample is always kept, while a sample at the floor is kept
    roughly ``floor`` of the time.  This realises a weighted least-squares
    objective with integer sample multiplicities without duplicating
    frequencies (which would break the fitter's error-band diagnostics).
    """

    count = int(weights.size)
    if count == 0:
        return np.zeros(0, dtype=bool)
    keep = np.zeros(count, dtype=bool)
    accumulated = 0.0
    for index, weight in enumerate(weights):
        accumulated += float(weight)
        if accumulated >= 1.0:
            keep[index] = True
            accumulated -= 1.0
    keep[-1] = True  # always anchor the top of the band
    if int(np.count_nonzero(keep)) < 4:
        # Never thin below the four points the fit requires.
        keep[:] = True
    return keep


def _stabilize_poles(
    poles: np.ndarray,
    *,
    fmax_hz: float,
    name: str,
) -> tuple[np.ndarray, list[str]]:
    """Nudge exactly-marginal poles into the open left half-plane.

    A fit can return a complex pair with a real part that is numerically zero
    (the ngspice realisation cannot represent an undamped pair).  Substantially
    unstable poles still raise; only ``|Re p| < tolerance`` is repaired.
    """

    messages: list[str] = []
    if poles.size == 0:
        return poles, messages
    tolerance = _MARGINAL_POLE_TOLERANCE * 2.0 * np.pi * max(float(fmax_hz), 1.0)
    adjusted = np.asarray(poles, dtype=complex).copy()
    for index, pole in enumerate(adjusted):
        real = float(np.real(pole))
        if real > tolerance:
            raise BoardModelError(
                f"vector fit for {name} is unstable (max pole real part {real:.3e} rad/s); "
                "the board data may violate passivity"
            )
        if real > -tolerance:
            limit = -tolerance if tolerance > 0.0 else -1.0
            adjusted[index] = complex(limit, float(np.imag(pole)))
            messages.append(
                f"{name}: marginal pole {real:.3e}{np.imag(pole):+.3e}j nudged to "
                f"{limit:.3e} rad/s"
            )
    return adjusted, messages


def _passivity_report(
    model: RationalModel,
    *,
    fmin_hz: float,
    fmax_hz: float,
    frequency_points: int = 240,
) -> dict[str, Any]:
    """Check ``Re Z11(jw) >= 0`` over a dense frequency sweep.

    This is the positive-real (passivity) condition for the one-port input
    impedance.  The full 2-port passivity condition also needs ``Z22``, which
    is not part of the open-circuit probe model, but a negative ``Re Z11`` is
    already a clear physical violation.  The tolerance is scaled by the
    impedance *inside the fitted band* so a large low-frequency reactance does
    not mask a small negative resistance.
    """

    upper = max(float(fmax_hz), 1.0)
    grid = np.logspace(0.0, np.log10(upper), int(frequency_points))
    values = model.evaluate(grid)
    real = np.real(values)
    minimum = float(np.min(real)) if real.size else 0.0
    band = (grid >= max(float(fmin_hz), 1.0)) & (grid <= upper)
    band_scale = float(np.max(np.abs(values[band]))) if np.any(band) else 0.0
    tolerance = max(1e-9, 1e-6 * band_scale)
    negative = np.where(real < -tolerance)[0]

    # Cross-check with scikit-rf's own passivity test on the equivalent 1-port
    # S-parameter network (Z11 -> S with a 50 ohm reference).
    skrf_passive: bool | None = None
    try:
        z0 = 50.0
        s_values = (values - z0) / (values + z0)
        network = skrf.Network(
            frequency=skrf.Frequency.from_f(grid, unit="hz"),
            s=s_values[:, None, None],
            z0=z0,
        )
        skrf_passive = bool(network.is_passive(tol=1e-6))
    except Exception:  # noqa: BLE001 - diagnostics must not fail the fit
        skrf_passive = None

    return {
        "parameter": "Z11",
        "passive": bool(negative.size == 0),
        "skrf_is_passive": skrf_passive,
        "min_re_ohm": minimum,
        "tolerance_ohm": tolerance,
        "negative_samples": int(negative.size),
        "sweep_hz": [1.0, upper],
    }


def _low_frequency_report(
    model: RationalModel,
    *,
    fmin_hz: float,
    fmax_hz: float,
    dc_floor_ratio: float,
) -> dict[str, Any]:
    """Describe the sub-band extrapolation against the physical DC limit."""

    lower = max(float(fmin_hz), 1.0)
    grid = np.logspace(0.0, np.log10(lower), 24)
    values = model.evaluate(grid)
    magnitude = np.abs(values)
    band = np.logspace(np.log10(lower), np.log10(max(float(fmax_hz), lower)), 64)
    band_max = float(np.max(np.abs(model.evaluate(band))))
    return {
        "dc_value": [float(np.real(values[0])), float(np.imag(values[0]))],
        "max_magnitude": float(np.max(magnitude)) if magnitude.size else 0.0,
        "band_max_magnitude": band_max,
        "dc_floor_ratio": float(dc_floor_ratio),
    }


def _fit_one_port(
    response: np.ndarray,
    freq: np.ndarray,
    *,
    name: str,
    dc_value: float,
    low_freq_points_hz: Sequence[float],
    target_error: float,
    max_order: int,
    weighted: bool = False,
    weight_exponent: float = DEFAULT_WEIGHT_EXPONENT,
    weight_floor: float = DEFAULT_WEIGHT_FLOOR,
) -> RationalModel:
    """Fit one complex frequency response with VectorFitting.

    When *weighted* is set the measured samples are reliability-weighted (see
    the module docstring) before the fit; the synthetic DC-bridge points and
    the reported error statistics still use the full measured band.
    """

    weights: np.ndarray | None = None
    mask = np.ones(freq.size, dtype=bool)
    if weighted:
        weights = _density_weights(response, exponent=weight_exponent, floor=weight_floor)
        mask = _density_mask(weights)
    fit_grid = np.asarray(freq[mask], dtype=float)
    fit_response = np.asarray(response[mask], dtype=complex)

    extras = sorted(float(value) for value in low_freq_points_hz if 0.0 < value < fit_grid[0])
    fit_freq = np.concatenate([np.asarray(extras, dtype=float), fit_grid])
    fit_values = np.zeros(fit_freq.size, dtype=complex)
    for index, extra in enumerate(extras):
        fraction = extra / fit_grid[0]
        # Linear bridge from the physical DC value to the lowest fitted point.
        fit_values[index] = (1.0 - fraction) * dc_value + fraction * fit_response[0]
    fit_values[len(extras) :] = fit_response

    network = skrf.Network(
        frequency=skrf.Frequency.from_f(fit_freq, unit="hz"),
        s=fit_values[:, None, None],
        z0=1.0,
    )
    fitter = VectorFitting(network)
    _, messages = _fit_warnings(
        lambda: fitter.auto_fit(
            target_error=float(target_error),
            model_order_max=int(max_order),
            parameter_type="s",
            enforce_dc=True,
        )
    )
    if fitter.poles is None or fitter.residues is None:
        raise BoardModelError(f"vector fitting produced no poles for {name}")

    poles = np.asarray(fitter.poles, dtype=complex).copy()
    residues = np.asarray(fitter.residues[0, :], dtype=complex).copy()
    constant = float(np.real(fitter.constant_coeff[0]))
    proportional = float(np.real(fitter.proportional_coeff[0]))
    poles, stabilize_messages = _stabilize_poles(
        poles, fmax_hz=float(freq[-1]), name=name
    )
    messages = tuple(messages) + tuple(stabilize_messages)

    poles, residues, constant, pruned = _prune_fast_poles(
        poles, residues, constant, fmax_hz=float(freq[-1])
    )
    model = RationalModel(
        name=name,
        poles=poles,
        residues=residues,
        constant=constant,
        proportional=proportional,
        pruned_poles=pruned,
        fit_warnings=messages,
    )
    model_values = model.evaluate(freq)
    median, p90, maximum, normalized = _relative_stats(model_values, response)
    if weights is not None:
        # Report the fit quality achieved *under the weighting* as well; the
        # plain statistics above intentionally include the down-weighted
        # noisy samples, where a weighted fit is allowed to deviate.
        weighted_median, weighted_p90, _, _ = _relative_stats(
            model_values[mask], response[mask]
        )
        messages = messages + (
            (
                f"{name}: weighted fit used {int(np.count_nonzero(mask))}/{freq.size} "
                f"samples (exponent {weight_exponent:g}, floor {weight_floor:g}); "
                f"weighted median error {weighted_median:.2%}, p90 {weighted_p90:.2%}"
            ),
        )
    rms = float(np.sqrt(np.mean(np.abs(model_values - response) ** 2)))
    return RationalModel(
        name=model.name,
        poles=model.poles,
        residues=model.residues,
        constant=model.constant,
        proportional=model.proportional,
        rms_error=rms,
        relative_error_median=median,
        relative_error_p90=p90,
        relative_error_max=maximum,
        normalized_abs_error=normalized,
        pruned_poles=model.pruned_poles,
        fit_warnings=messages,
    )


def fit_z_models(
    network: skrf.Network,
    *,
    fmax_hz: float | None = None,
    fmin_hz: float | None = None,
    low_freq_points_hz: Sequence[float] = DEFAULT_LOW_FREQ_POINTS_HZ,
    z11_dc_ohm: float | None = None,
    z21_dc_ohm: float = 0.0,
    target_error: float = DEFAULT_FIT_TARGET_ERROR,
    max_order: int = DEFAULT_FIT_MAX_ORDER,
    weighted: bool = False,
    weight_z11: bool = True,
    weight_exponent: float = DEFAULT_WEIGHT_EXPONENT,
    weight_floor: float = DEFAULT_WEIGHT_FLOOR,
    dc_floor_ratio: float = DEFAULT_DC_FLOOR_RATIO,
) -> tuple[RationalModel, RationalModel, dict[str, Any]]:
    """Fit ``Z11`` and ``Z21`` of an open-circuit 2-port board.

    Parameters
    ----------
    network:
        2-port S-parameter network (see :func:`as_network`).
    fmax_hz, fmin_hz:
        Fit band in hertz.  ``None`` uses the network's full band.
    low_freq_points_hz:
        Synthetic samples inserted below the lowest measured frequency to
        constrain the DC extrapolation (hertz).  Entries above the lowest
        measured frequency are ignored.
    z11_dc_ohm:
        Physical DC input resistance; ``None`` extrapolates the measured
        ``Re(Z11)`` linearly to DC and clamps it positive.
    z21_dc_ohm:
        Physical DC transfer impedance.  The default ``0`` reflects a
        continuous ground plane / capacitive probe with no DC transfer.
    target_error, max_order:
        Vector-fitting accuracy/order knobs.
    weighted, weight_z11:
        Enable reliability-weighted fitting (see the module docstring) for
        ``Z21`` (always when *weighted*) and optionally for ``Z11``.
    weight_exponent, weight_floor:
        Shape of the reliability weight ``clip((|Z|/max|Z|)**exponent,
        floor, 1)``.  A larger exponent or smaller floor thins noisy
        low-magnitude samples more aggressively.
    dc_floor_ratio:
        Relative floor for the ``Z21(0) == 0`` extrapolation warning.

    Returns
    -------
    (z11_model, z21_model, metadata)
        The rational models plus JSON-friendly fit provenance and warnings.

    Raises
    ------
    BoardModelError
        If the band is too small, the fit is unstable, or required data is
        missing.
    """

    if not isinstance(network, skrf.Network):
        raise BoardModelError("fit_z_models expects an skrf.Network")
    if network.nports != 2:
        raise BoardModelError("fit_z_models needs a 2-port network")
    if not 0.0 < float(dc_floor_ratio) <= 1.0:
        raise BoardModelError("dc_floor_ratio must be in (0, 1]")
    freq, s = _select_band(network, fmax_hz=fmax_hz, fmin_hz=fmin_hz)
    z0_vector = np.real(np.asarray(network.z0[0])).astype(float).reshape(-1)
    if z0_vector.size == 1:
        z0_vector = np.full(2, float(z0_vector[0]))
    if not np.all(np.isfinite(z0_vector)) or np.any(z0_vector <= 0.0):
        raise BoardModelError(f"invalid reference impedance {z0_vector}")
    z = _z_from_s(freq, s, z0_vector)
    z11 = z[:, 0, 0]
    z21 = z[:, 1, 0]

    warnings: list[str] = []
    if z11_dc_ohm is None:
        z11_dc = _dc_estimate(z11, freq)
    else:
        z11_dc = float(z11_dc_ohm)
    if z11_dc < 0.0:
        warnings.append(f"negative Z11 DC estimate {z11_dc:.3e} ohm clamped to 0")
        z11_dc = 0.0
    z21_dc = float(z21_dc_ohm)
    if z21_dc != 0.0:
        warnings.append(
            f"Z21 DC set to {z21_dc:.3e} ohm by the caller; the default is 0 for a "
            "continuous plane / capacitive probe"
        )

    model11 = _fit_one_port(
        z11,
        freq,
        name="Z11",
        dc_value=z11_dc,
        low_freq_points_hz=low_freq_points_hz,
        target_error=target_error,
        max_order=max_order,
        weighted=bool(weighted and weight_z11),
        weight_exponent=weight_exponent,
        weight_floor=weight_floor,
    )
    model21 = _fit_one_port(
        z21,
        freq,
        name="Z21",
        dc_value=z21_dc,
        low_freq_points_hz=low_freq_points_hz,
        target_error=target_error,
        max_order=max_order,
        weighted=bool(weighted),
        weight_exponent=weight_exponent,
        weight_floor=weight_floor,
    )

    # Passivity: a negative real part of the input impedance is unphysical.
    # Add the smallest non-negative offset that removes it and record the
    # change; this is a conservative, energy-dissipating correction.
    passivity11 = _passivity_report(
        model11, fmin_hz=float(freq[0]), fmax_hz=float(freq[-1])
    )
    if not passivity11["passive"]:
        correction = max(0.0, -float(passivity11["min_re_ohm"]))
        if correction > 0.0:
            model11 = replace(model11, constant=model11.constant + correction)
            passivity11 = _passivity_report(
                model11, fmin_hz=float(freq[0]), fmax_hz=float(freq[-1])
            )
            passivity11["rescaled_by_ohm"] = correction
            warnings.append(
                f"Z11 was non-passive (min Re "
                f"{passivity11['min_re_ohm'] - correction:.3e} ohm); "
                f"rescaled by +{correction:.3e} ohm"
            )
    # Z21 is a transfer impedance, so Re(Z21) may legitimately change sign;
    # the positive-real test does not apply and is recorded as not checked.
    passivity21: dict[str, Any] = {
        "parameter": "Z21",
        "checked": False,
        "note": "transfer impedance: Re(Z21) may change sign",
    }

    low_frequency = {
        "z11": _low_frequency_report(
            model11,
            fmin_hz=float(freq[0]),
            fmax_hz=float(freq[-1]),
            dc_floor_ratio=dc_floor_ratio,
        ),
        "z21": _low_frequency_report(
            model21,
            fmin_hz=float(freq[0]),
            fmax_hz=float(freq[-1]),
            dc_floor_ratio=dc_floor_ratio,
        ),
    }

    for model in (model11, model21):
        if model.relative_error_median > 0.05:
            warnings.append(
                f"{model.name} median fit error {model.relative_error_median:.1%} exceeds 5%"
            )
        if model.relative_error_p90 > 0.20:
            warnings.append(
                f"{model.name} 90th-percentile fit error {model.relative_error_p90:.1%} exceeds 20%"
            )

    # The rational fit is only constrained near the synthetic low-frequency
    # points; record what it actually does at DC for provenance.
    dc_model11 = complex(model11.evaluate(np.array([0.0]))[0])
    dc_model21 = complex(model21.evaluate(np.array([0.0]))[0])
    dc_limit = max(
        float(dc_floor_ratio) * float(np.max(np.abs(z21))),
        1e-6 * max(1.0, float(np.max(np.abs(z21)))),
    )
    if abs(dc_model21) > dc_limit:
        warnings.append(
            f"Z21 extrapolates to {abs(dc_model21):.3e} ohm at DC; "
            f"the physical target is 0 (floor {dc_limit:.3e} ohm for a "
            "continuous plane/capacitive probe)"
        )

    metadata: dict[str, Any] = {
        "strategy": "vectorfit",
        "formulation": "open-circuit Z11/Z21 state space",
        "subcircuit_name": BOARD_SUBCKT_NAME,
        "pins": list(BOARD_PINS),
        "reference_ohm": float(z0_vector[0]),
        "reference_ohm_vector": [float(value) for value in z0_vector],
        "f_min_hz": float(freq[0]),
        "f_max_hz": float(freq[-1]),
        "n_points": int(freq.size),
        "fit_band_hz": [float(freq[0]), float(freq[-1])],
        "low_frequency_points_hz": [
            float(value) for value in low_freq_points_hz if 0.0 < float(value) < freq[0]
        ],
        "dc": {"z11_ohm": float(z11_dc), "z21_ohm": float(z21_dc)},
        "dc_model": {
            "z11_ohm": [float(np.real(dc_model11)), float(np.imag(dc_model11))],
            "z21_ohm": [float(np.real(dc_model21)), float(np.imag(dc_model21))],
        },
        "weighting": {
            "enabled": bool(weighted),
            "z11": bool(weighted and weight_z11),
            "exponent": float(weight_exponent),
            "floor": float(weight_floor),
        },
        "low_frequency": low_frequency,
        "passivity": {"z11": passivity11, "z21": passivity21},
        "z11": model11.as_metadata(),
        "z21": model21.as_metadata(),
        "warnings": warnings,
    }
    return model11, model21, metadata


def _format_number(value: float) -> str:
    return f"{float(value):.15g}"


def _b_source_line(name: str, positive: str, negative: str, expression: str) -> str:
    """Emit a behavioural voltage source, wrapping long expressions with '+'."""

    prefix = f"B{name} {positive} {negative} V = "
    # Keep physical lines below ~900 characters; ngspice accepts '+' continuations.
    chunks: list[str] = []
    current = prefix
    for token in expression.split(" + "):
        addition = token if current is prefix else " + " + token
        if len(current) + len(addition) > 900 and current is not prefix:
            # Keep the operator at the end of the previous line; the leading
            # '+' on the next line is the SPICE continuation marker.
            chunks.append(current + " +")
            current = "+ " + token
        else:
            current += addition
    chunks.append(current)
    return "\n".join(chunks)


def _state_lines(
    model: RationalModel,
    *,
    prefix: str,
    capacitance_f: float,
) -> tuple[list[str], list[tuple[float, str]]]:
    """Return (netlist lines, output terms) for one rational response."""

    lines: list[str] = []
    terms: list[tuple[float, str]] = []
    cap = float(capacitance_f)
    for index, pole in enumerate(model.poles):
        real = float(np.real(pole))
        imag = float(np.imag(pole))
        residue = model.residues[index]
        if imag == 0.0:
            if real >= 0.0:
                raise BoardModelError(f"{model.name}: non-negative real pole {real:.3e}")
            node = f"{prefix}x{index}"
            lines.append(f"C{node} {node} 0 {_format_number(cap)}")
            lines.append(f"F{node} 0 {node} V1 {_format_number(cap)}")
            if abs(real) > 1e-9:
                lines.append(f"R{node}p 0 {node} {_format_number(-1.0 / (real * cap))}")
            terms.append((float(np.real(residue)), node))
            continue

        if imag < 0.0:
            # The conjugate partner handles the pair; skip the negative pole.
            continue
        if real >= 0.0:
            raise BoardModelError(
                f"{model.name}: unstable complex pole pair with real part {real:.3e}"
            )
        xr = f"{prefix}x{index}r"
        xi = f"{prefix}x{index}i"
        resistance = -1.0 / (real * cap)
        lines.append(f"C{xr} {xr} 0 {_format_number(cap)}")
        lines.append(f"F{xr} 0 {xr} V1 {_format_number(cap)}")
        lines.append(f"R{xr}p 0 {xr} {_format_number(resistance)}")
        lines.append(f"G{xr}x 0 {xr} {xi} 0 {_format_number(-imag * cap)}")
        lines.append(f"C{xi} {xi} 0 {_format_number(cap)}")
        lines.append(f"R{xi}p 0 {xi} {_format_number(resistance)}")
        lines.append(f"G{xi}x 0 {xi} {xr} 0 {_format_number(imag * cap)}")
        terms.append((2.0 * float(np.real(residue)), xr))
        terms.append((-2.0 * float(np.imag(residue)), xi))
    return lines, terms


def state_space_subcircuit(
    z11: RationalModel,
    z21: RationalModel,
    *,
    name: str = BOARD_SUBCKT_NAME,
    capacitance_f: float = DEFAULT_STATE_CAPACITANCE_F,
    comment: str | None = None,
) -> str:
    """Render the open-circuit Z11/Z21 state-space subcircuit.

    Pins are ``inj ref prb pref``: drive ``inj``-``ref`` and observe
    ``prb``-``pref``.  ``pref`` is tied to ``ref`` through a 1 nOhm resistor
    so a four-terminal caller can leave it connected or short it externally.
    """

    if capacitance_f <= 0.0:
        raise BoardModelError("capacitance_f must be positive")
    if name != BOARD_SUBCKT_NAME and not name:
        raise BoardModelError("subcircuit name must not be empty")

    lines: list[str] = []
    if comment:
        lines.extend(f"* {line}" for line in comment.splitlines())
    lines.append("* strategy: vector-fitted open-circuit Z-parameter state space")
    lines.append(f"* Z11 poles: {z11.pole_count}, Z21 poles: {z21.pole_count}")
    lines.append(f".SUBCKT {name} {' '.join(BOARD_PINS)}")
    lines.append("* 0 V sense source: I1 = i(V1) flows into the board")
    lines.append("V1 inj s1 0")

    lines11, terms11 = _state_lines(z11, prefix="a", capacitance_f=capacitance_f)
    lines21, terms21 = _state_lines(z21, prefix="b", capacitance_f=capacitance_f)
    lines.append("* --- Z11 state networks ---")
    lines.extend(lines11)
    lines.append("* --- Z21 state networks ---")
    lines.extend(lines21)

    def expression(model: RationalModel, terms: list[tuple[float, str]]) -> str:
        parts: list[str] = []
        if model.constant != 0.0:
            parts.append(f"({_format_number(model.constant)}*I(V1))")
        for coefficient, node in terms:
            if coefficient != 0.0:
                parts.append(f"({_format_number(coefficient)}*V({node}))")
        if model.proportional != 0.0:
            # e * dI1/dt; the 1 H inductor converts the sensed current into its derivative.
            node = f"{model.name.lower()}de"
            parts.append(f"({_format_number(model.proportional / capacitance_f)}*V({node}))")
        return " + ".join(parts) if parts else "0"

    proportional_lines: list[str] = []
    for model in (z11, z21):
        if model.proportional != 0.0:
            node = f"{model.name.lower()}de"
            proportional_lines.append(f"L{node} {node} 0 1")
            proportional_lines.append(f"F{node} 0 {node} V1 {_format_number(capacitance_f)}")
    if proportional_lines:
        lines.append("* --- proportional terms ---")
        lines.extend(proportional_lines)

    lines.append(
        _b_source_line("Z11", "s1", "ref", expression(z11, terms11))
    )
    lines.append(
        _b_source_line("Z21", "prb", "ref", expression(z21, terms21))
    )
    lines.append("Rpref pref ref 1e-9")
    lines.append(f".ENDS {name}")
    return "\n".join(lines) + "\n"


def _select_forward_band(
    freq: np.ndarray,
    *,
    fmax_hz: float | None,
    fmin_hz: float | None,
) -> np.ndarray:
    """Return a boolean mask selecting the requested forward-data band."""

    keep = np.ones(freq.size, dtype=bool)
    if fmax_hz is not None:
        if fmax_hz <= 0.0:
            raise BoardModelError("fmax_hz must be positive")
        keep &= freq <= float(fmax_hz)
    if fmin_hz is not None:
        if fmin_hz < 0.0:
            raise BoardModelError("fmin_hz must be non-negative")
        keep &= freq >= float(fmin_hz)
    return keep


def _forward_measurement_data(
    data: Any,
    *,
    fmax_hz: float | None,
    fmin_hz: float | None,
) -> tuple[np.ndarray, Any, np.ndarray, list[tuple[Any, np.ndarray]]]:
    """Return ``(freq, source_port, Z11, [(probe, Zk1), ...])``.

    The multi-observation FDTD run excites one port and records every port in
    the same run.  Driven by the source current ``I1`` (recorded by the 0 V
    sense port) the open-circuit response at probe ``k`` is ``Vk / I1``; port
    1's loading is ``V1 / I1``.  This is the forward-only response map: no
    reverse excitation and no ``Z22`` are available, exactly like the M1
    ideal voltage-sense probe model.
    """

    ports = list(getattr(data, "ports", ()))
    if not ports:
        raise BoardModelError("multi-observation synthesis needs an EmResult-like port list")
    sources = [port for port in ports if str(getattr(port, "kind", "")) == "excite"]
    if len(sources) != 1:
        raise BoardModelError(
            "multi-observation synthesis needs exactly one excited (source) port; "
            f"got {[port.number for port in sources]}"
        )
    source = sources[0]
    freq = np.asarray(source.freq_hz, dtype=float).reshape(-1)
    if freq.size < 4:
        raise BoardModelError("at least four frequency points are required for a fit")
    for port in ports:
        other = np.asarray(port.freq_hz, dtype=float).reshape(-1)
        if other.size != freq.size or not np.allclose(other, freq):
            raise BoardModelError(
                "all ports in one multi-observation result must share the same frequency grid"
            )

    order = np.argsort(freq)
    freq = freq[order]
    keep = _select_forward_band(freq, fmax_hz=fmax_hz, fmin_hz=fmin_hz)
    current = np.asarray(source.current_f, dtype=complex).reshape(-1)[order]
    voltage = np.asarray(source.voltage_f, dtype=complex).reshape(-1)[order]
    if not (np.all(np.isfinite(current)) and np.all(np.isfinite(voltage))):
        raise BoardModelError("source port spectra contain non-finite values")
    probes = sorted(
        (port for port in ports if port is not source),
        key=lambda port: int(port.number),
    )
    probe_values = []
    for probe in probes:
        values = np.asarray(probe.voltage_f, dtype=complex).reshape(-1)[order]
        if not np.all(np.isfinite(values)):
            raise BoardModelError(f"probe port {probe.number} spectra contain non-finite values")
        probe_values.append((probe, values))

    keep &= np.abs(current) > max(1e-30, 1e-12 * float(np.max(np.abs(current))))
    if int(np.count_nonzero(keep)) < 4:
        raise BoardModelError(
            "fewer than four usable source-current samples remain after band selection"
        )
    freq = freq[keep]
    current = current[keep]
    z11 = voltage[keep] / current
    transfers = [(probe, values[keep] / current) for probe, values in probe_values]
    return freq, source, z11, transfers


def fit_multiprobe_models(
    em_result: Any,
    *,
    fmax_hz: float | None = None,
    fmin_hz: float | None = None,
    low_freq_points_hz: Sequence[float] = DEFAULT_LOW_FREQ_POINTS_HZ,
    z11_dc_ohm: float | None = None,
    transfer_dc_ohm: float = 0.0,
    target_error: float = DEFAULT_FIT_TARGET_ERROR,
    max_order: int = DEFAULT_FIT_MAX_ORDER,
    weighted: bool = False,
    weight_z11: bool = True,
    weight_exponent: float = DEFAULT_WEIGHT_EXPONENT,
    weight_floor: float = DEFAULT_WEIGHT_FLOOR,
    dc_floor_ratio: float = DEFAULT_DC_FLOOR_RATIO,
) -> tuple[RationalModel, list[tuple[int, RationalModel]], dict[str, Any]]:
    """Fit ``Z11`` plus one ``Zk1`` transfer per observation port.

    This is the SPICE side of the M3.6 multi-observation path.  The input is a
    single forward ``EmResult`` (one excitation, many probes); the fit is
    additive to :func:`fit_z_models`, which remains the 2-port/full-S path.

    Returns ``(z11_model, [(probe_port_number, transfer_model), ...], metadata)``.
    The response names follow the measured terms: probe 2 of a port-1
    excitation is ``Z21``, probe 3 is ``Z31``, and so on.
    """

    if not 0.0 < float(dc_floor_ratio) <= 1.0:
        raise BoardModelError("dc_floor_ratio must be in (0, 1]")
    freq, source, z11_values, transfers = _forward_measurement_data(
        em_result, fmax_hz=fmax_hz, fmin_hz=fmin_hz
    )
    if not transfers:
        raise BoardModelError("multi-observation synthesis needs at least one probe port")

    warnings: list[str] = []
    z11_dc = _dc_estimate(z11_values, freq) if z11_dc_ohm is None else float(z11_dc_ohm)
    if z11_dc < 0.0:
        warnings.append(f"negative Z11 DC estimate {z11_dc:.3e} ohm clamped to 0")
        z11_dc = 0.0
    if transfer_dc_ohm != 0.0:
        warnings.append(
            f"transfer DC set to {transfer_dc_ohm:.3e} ohm by the caller; the default is 0"
        )

    model11 = _fit_one_port(
        z11_values,
        freq,
        name=f"Z{source.number}{source.number}",
        dc_value=z11_dc,
        low_freq_points_hz=low_freq_points_hz,
        target_error=target_error,
        max_order=max_order,
        weighted=bool(weighted and weight_z11),
        weight_exponent=weight_exponent,
        weight_floor=weight_floor,
    )
    probe_models: list[tuple[int, RationalModel]] = []
    for probe, values in transfers:
        name = f"Z{probe.number}{source.number}"
        model = _fit_one_port(
            values,
            freq,
            name=name,
            dc_value=float(transfer_dc_ohm),
            low_freq_points_hz=low_freq_points_hz,
            target_error=target_error,
            max_order=max_order,
            weighted=bool(weighted),
            weight_exponent=weight_exponent,
            weight_floor=weight_floor,
        )
        probe_models.append((int(probe.number), model))

    passivity11 = _passivity_report(
        model11, fmin_hz=float(freq[0]), fmax_hz=float(freq[-1])
    )
    if not passivity11["passive"]:
        correction = max(0.0, -float(passivity11["min_re_ohm"]))
        if correction > 0.0:
            model11 = replace(model11, constant=model11.constant + correction)
            passivity11 = _passivity_report(
                model11, fmin_hz=float(freq[0]), fmax_hz=float(freq[-1])
            )
            passivity11["rescaled_by_ohm"] = correction
            warnings.append(
                f"Z11 was non-passive; rescaled by +{correction:.3e} ohm"
            )

    for model in (model11, *(model for _number, model in probe_models)):
        if model.relative_error_median > 0.05:
            warnings.append(
                f"{model.name} median fit error {model.relative_error_median:.1%} exceeds 5%"
            )
        if model.relative_error_p90 > 0.20:
            warnings.append(
                f"{model.name} 90th-percentile fit error {model.relative_error_p90:.1%} "
                "exceeds 20%"
            )

    low_frequency = {
        model11.name: _low_frequency_report(
            model11,
            fmin_hz=float(freq[0]),
            fmax_hz=float(freq[-1]),
            dc_floor_ratio=dc_floor_ratio,
        )
    }
    for _number, model in probe_models:
        low_frequency[model.name] = _low_frequency_report(
            model,
            fmin_hz=float(freq[0]),
            fmax_hz=float(freq[-1]),
            dc_floor_ratio=dc_floor_ratio,
        )

    transfer_metadata = {model.name: model.as_metadata() for _number, model in probe_models}
    dc_model = {
        model.name: [
            float(np.real(model.evaluate(np.array([0.0]))[0])),
            float(np.imag(model.evaluate(np.array([0.0]))[0])),
        ]
        for _number, model in probe_models
    }
    for number, model in probe_models:
        magnitude = abs(complex(dc_model[model.name][0], dc_model[model.name][1]))
        transfer_scale = max(
            1e-6, float(np.max(np.abs(model.evaluate(freq)))), 1e-12
        )
        if magnitude > max(float(dc_floor_ratio) * transfer_scale, 1e-9):
            warnings.append(
                f"{model.name} extrapolates to {magnitude:.3e} ohm at DC; "
                "the physical target is 0"
            )

    metadata: dict[str, Any] = {
        "strategy": "vectorfit",
        "formulation": "forward-only multi-observation Z11/Zk1 state space",
        "multi_probe": True,
        "subcircuit_name": BOARD_SUBCKT_NAME,
        "source_port": int(source.number),
        "probe_ports": [int(number) for number, _model in probe_models],
        "reference_ohm": float(getattr(source, "reference_ohm", DEFAULT_REFERENCE_OHM)),
        "f_min_hz": float(freq[0]),
        "f_max_hz": float(freq[-1]),
        "n_points": int(freq.size),
        "fit_band_hz": [float(freq[0]), float(freq[-1])],
        "low_frequency_points_hz": [
            float(value) for value in low_freq_points_hz if 0.0 < float(value) < freq[0]
        ],
        "dc": {
            f"z{source.number}{source.number}_ohm": float(z11_dc),
            "transfers_ohm": {
                f"Z{number}{source.number}": float(transfer_dc_ohm)
                for number, _model in probe_models
            },
        },
        "dc_model": dc_model,
        "weighting": {
            "enabled": bool(weighted),
            "z11": bool(weighted and weight_z11),
            "exponent": float(weight_exponent),
            "floor": float(weight_floor),
        },
        "low_frequency": low_frequency,
        "passivity": {
            "z11": passivity11,
            "transfers": {
                f"Z{number}{source.number}": {
                    "checked": False,
                    "note": "transfer impedance: Re(Z) may change sign",
                }
                for number, _model in probe_models
            },
        },
        "z11": model11.as_metadata(),
        "transfers": transfer_metadata,
        "warnings": warnings,
    }
    if probe_models:
        metadata["z21"] = probe_models[0][1].as_metadata()
    return model11, probe_models, metadata


def state_space_multiprobe_subcircuit(
    z11: RationalModel,
    responses: Sequence[tuple[str, RationalModel, tuple[str, str]]],
    *,
    name: str = BOARD_SUBCKT_NAME,
    capacitance_f: float = DEFAULT_STATE_CAPACITANCE_F,
    comment: str | None = None,
) -> str:
    """Render the forward-only multi-observation state-space subcircuit.

    Pins are ``inj ref`` followed by one positive/negative pair per response:
    ``inj ref prb2 pref2 prb3 pref3 ...``.  Each response is the transfer
    impedance from the sensed injection current to its probe pair.  The
    injection loading is the single fitted ``Z11`` block.
    """

    if capacitance_f <= 0.0:
        raise BoardModelError("capacitance_f must be positive")
    if not responses:
        raise BoardModelError("at least one probe response is required")
    if not name:
        raise BoardModelError("subcircuit name must not be empty")
    pins = ["inj", "ref"]
    seen_pins = set(pins)
    response_names: set[str] = set()
    for response_name, model, (positive, negative) in responses:
        if not response_name or response_name in response_names:
            raise BoardModelError(f"duplicate/empty response name {response_name!r}")
        response_names.add(response_name)
        if positive == negative or positive in seen_pins or negative in seen_pins:
            raise BoardModelError(
                f"response {response_name!r} needs unique probe pin names, "
                f"got {(positive, negative)}"
            )
        seen_pins.update((positive, negative))
        pins.extend((positive, negative))
        if not model.name:
            raise BoardModelError("response model has an empty name")

    lines: list[str] = []
    if comment:
        lines.extend(f"* {line}" for line in comment.splitlines())
    lines.append("* strategy: vector-fitted forward-only multi-observation Z state space")
    pole_summary = ", ".join(
        f"{response_name}:{model.pole_count}"
        for response_name, model, _pins in responses
    )
    lines.append(f"* Z11 poles: {z11.pole_count}, responses: {pole_summary}")
    lines.append(f".SUBCKT {name} {' '.join(pins)}")
    lines.append("* 0 V sense source: I1 = i(V1) flows into the board")
    lines.append("V1 inj s1 0")

    lines11, terms11 = _state_lines(z11, prefix="a", capacitance_f=capacitance_f)
    lines.append("* --- Z11 state networks ---")
    lines.extend(lines11)

    response_terms: list[tuple[RationalModel, list[tuple[float, str]]]] = []
    for index, (response_name, model, _pins) in enumerate(responses):
        state_lines, terms = _state_lines(
            model, prefix=f"b{index + 1}", capacitance_f=capacitance_f
        )
        lines.append(f"* --- {response_name} state networks ---")
        lines.extend(state_lines)
        response_terms.append((model, terms))

    proportional_lines: list[str] = []
    for model in (z11, *(item[1] for item in responses)):
        if model.proportional != 0.0:
            node = f"{model.name.lower()}de"
            proportional_lines.append(f"L{node} {node} 0 1")
            proportional_lines.append(f"F{node} 0 {node} V1 {_format_number(capacitance_f)}")
    if proportional_lines:
        lines.append("* --- proportional terms ---")
        lines.extend(proportional_lines)

    def expression(model: RationalModel, terms: list[tuple[float, str]]) -> str:
        parts: list[str] = []
        if model.constant != 0.0:
            parts.append(f"({_format_number(model.constant)}*I(V1))")
        for coefficient, node in terms:
            if coefficient != 0.0:
                parts.append(f"({_format_number(coefficient)}*V({node}))")
        if model.proportional != 0.0:
            node = f"{model.name.lower()}de"
            parts.append(f"({_format_number(model.proportional / capacitance_f)}*V({node}))")
        return " + ".join(parts) if parts else "0"

    lines.append(_b_source_line("Z11", "s1", "ref", expression(z11, terms11)))
    for index, ((response_name, model, (positive, negative)), (_m, terms)) in enumerate(
        zip(responses, response_terms, strict=True)
    ):
        lines.append(
            _b_source_line(response_name, positive, negative, expression(model, terms))
        )
        lines.append(f"Rpref{index + 1} {negative} ref 1e-9")
    lines.append(f".ENDS {name}")
    return "\n".join(lines) + "\n"


def build_board_subcircuit(
    network_or_data: Any,
    *,
    strategy: str = "vectorfit",
    fmax: float | None = None,
    fmin: float | None = None,
    out_dir: str | Path | None = None,
    name: str = BOARD_SUBCKT_NAME,
    target_error: float = DEFAULT_FIT_TARGET_ERROR,
    max_order: int = DEFAULT_FIT_MAX_ORDER,
    z11_dc_ohm: float | None = None,
    z21_dc_ohm: float = 0.0,
    low_freq_points_hz: Sequence[float] = DEFAULT_LOW_FREQ_POINTS_HZ,
    weighted: bool = False,
    weight_z11: bool = True,
    weight_exponent: float = DEFAULT_WEIGHT_EXPONENT,
    weight_floor: float = DEFAULT_WEIGHT_FLOOR,
    dc_floor_ratio: float = DEFAULT_DC_FLOOR_RATIO,
    multi_probe: bool | None = None,
) -> tuple[str, dict[str, Any]]:
    """Convert frequency-domain board data into an ngspice subcircuit.

    Parameters
    ----------
    network_or_data:
        A 2-port :class:`skrf.Network`, Touchstone path, mapping, or
        ``EmResult``-like object (see :func:`as_network`).  When
        *multi_probe* is selected this must be a single forward
        ``EmResult``-like object with one excited port and one or more probes.
    strategy:
        ``"vectorfit"`` (default) or ``"auto"``.  ``"efref"`` raises
        :class:`EfrefUnsupportedError` because ngspice 45.2 cannot run
        ``E ... FREQ`` in transient analysis.
    fmax:
        Highest fitted frequency in hertz.  ``None`` uses the network maximum.
        For an ESD edge with ~1 ns rise, 8-10 GHz is ample.
    fmin:
        Lowest fitted frequency in hertz.
    out_dir:
        When given, write ``<name>.sp`` and ``<name>.json`` there.
    name:
        Subcircuit name.
    target_error, max_order:
        Vector-fitting accuracy/order knobs.
    z11_dc_ohm, z21_dc_ohm:
        Physical DC limits; see :func:`fit_z_models`.
    low_freq_points_hz:
        Synthetic low-frequency samples used to constrain DC extrapolation.
    weighted, weight_z11, weight_exponent, weight_floor:
        Reliability-weighted fitting controls; see :func:`fit_z_models`.
    dc_floor_ratio:
        Relative floor for the ``Z21(0) == 0`` extrapolation warning.
    multi_probe:
        ``None`` (default) auto-selects the forward-only multi-observation
        path when *network_or_data* is an ``EmResult``-like object with one
        excitation and more than one probe.  ``False`` forces the historical
        2-port/full-S path; ``True`` forces the multi-observation path.  The
        two paths emit different pin lists but otherwise share the fitting and
        state-space realisation machinery.

    Returns
    -------
    (subcircuit_text, metadata)
        Metadata contains fit errors, pole counts, DC assumptions, weighting,
        passivity checks, warnings and (when applicable) the written file
        paths.  The fitted :class:`RationalModel` objects are also returned
        under ``"z11_model"`` / ``"z21_model"`` (and ``"probe_models"`` for the
        multi-observation path) for downstream validation code.
    """

    mode = strategy.strip().lower()
    if mode == "efref":
        raise EfrefUnsupportedError(
            "ngspice 45.2 rewrites `E ... FREQ` to an XSPICE xfer model that only runs "
            "in AC analysis; transient applies only the DC table gain. See "
            "openemc.spice.subckt module docstring. Use strategy='vectorfit'."
        )
    if mode not in ("vectorfit", "auto", "z_state_space", "state_space"):
        raise BoardModelError(
            f"unknown strategy {strategy!r}; use 'vectorfit' or 'auto' "
            "('efref' is documented as unusable in ngspice 45.2)"
        )

    if multi_probe is None:
        ports_attr = getattr(network_or_data, "ports", None)
        if ports_attr is not None:
            excited = [
                port for port in ports_attr if str(getattr(port, "kind", "")) == "excite"
            ]
            passive = [
                port for port in ports_attr if str(getattr(port, "kind", "")) != "excite"
            ]
            multi_probe = len(excited) == 1 and len(passive) > 1
        else:
            multi_probe = False

    if multi_probe:
        z11_model, probe_models, metadata = fit_multiprobe_models(
            network_or_data,
            fmax_hz=fmax,
            fmin_hz=fmin,
            low_freq_points_hz=low_freq_points_hz,
            z11_dc_ohm=z11_dc_ohm,
            transfer_dc_ohm=z21_dc_ohm,
            target_error=target_error,
            max_order=max_order,
            weighted=weighted,
            weight_z11=weight_z11,
            weight_exponent=weight_exponent,
            weight_floor=weight_floor,
            dc_floor_ratio=dc_floor_ratio,
        )
        source_number = int(metadata["source_port"])
        responses: list[tuple[str, RationalModel, tuple[str, str]]] = []
        pins = ["inj", "ref"]
        for number, model in probe_models:
            positive = f"prb{number}"
            negative = f"pref{number}"
            responses.append((f"Z{number}{source_number}", model, (positive, negative)))
            pins.extend((positive, negative))
        error_summary = ", ".join(
            f"{model.name} median error {model.relative_error_median:.2%}"
            for _number, model in probe_models
        )
        header = (
            f"openEMC multi-observation board subcircuit {name}\n"
            f"fit band {metadata['f_min_hz']:.3e} .. {metadata['f_max_hz']:.3e} Hz, "
            f"{metadata['n_points']} points, {len(responses)} probe response(s)\n"
            f"Z{source_number}{source_number} median error "
            f"{z11_model.relative_error_median:.2%}; {error_summary}"
        )
        text = state_space_multiprobe_subcircuit(
            z11_model, responses, name=name, comment=header
        )
        metadata = dict(metadata)
        metadata["subcircuit_name"] = name
        metadata["pins"] = pins
        metadata["z11_model"] = z11_model
        metadata["probe_models"] = probe_models
        if probe_models:
            metadata["z21_model"] = probe_models[0][1]
        if out_dir is not None:
            target = Path(out_dir).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            sp_path = target / f"{name}.sp"
            sp_path.write_text(text, encoding="utf-8")
            json_metadata = {
                key: value
                for key, value in metadata.items()
                if key not in ("z11_model", "z21_model", "probe_models")
            }
            json_path = target / f"{name}.json"
            json_path.write_text(json.dumps(json_metadata, indent=2), encoding="utf-8")
            metadata["subcircuit_path"] = str(sp_path)
            metadata["metadata_path"] = str(json_path)
        return text, metadata

    network = as_network(network_or_data)
    z11_model, z21_model, metadata = fit_z_models(
        network,
        fmax_hz=fmax,
        fmin_hz=fmin,
        low_freq_points_hz=low_freq_points_hz,
        z11_dc_ohm=z11_dc_ohm,
        z21_dc_ohm=z21_dc_ohm,
        target_error=target_error,
        max_order=max_order,
        weighted=weighted,
        weight_z11=weight_z11,
        weight_exponent=weight_exponent,
        weight_floor=weight_floor,
        dc_floor_ratio=dc_floor_ratio,
    )
    header = (
        f"openEMC board subcircuit {name}\n"
        f"fit band {metadata['f_min_hz']:.3e} .. {metadata['f_max_hz']:.3e} Hz, "
        f"{metadata['n_points']} points\n"
        f"Z11 median error {z11_model.relative_error_median:.2%}, "
        f"Z21 median error {z21_model.relative_error_median:.2%}"
    )
    text = state_space_subcircuit(z11_model, z21_model, name=name, comment=header)
    metadata = dict(metadata)
    metadata["subcircuit_name"] = name
    metadata["z11_model"] = z11_model
    metadata["z21_model"] = z21_model

    if out_dir is not None:
        target = Path(out_dir).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        sp_path = target / f"{name}.sp"
        sp_path.write_text(text, encoding="utf-8")
        json_metadata = {
            key: value
            for key, value in metadata.items()
            if key not in ("z11_model", "z21_model")
        }
        json_path = target / f"{name}.json"
        json_path.write_text(json.dumps(json_metadata, indent=2), encoding="utf-8")
        metadata["subcircuit_path"] = str(sp_path)
        metadata["metadata_path"] = str(json_path)
    return text, metadata


__all__ = [
    "BOARD_PINS",
    "BOARD_SUBCKT_NAME",
    "DEFAULT_DC_FLOOR_RATIO",
    "DEFAULT_FIT_MAX_ORDER",
    "DEFAULT_FIT_TARGET_ERROR",
    "DEFAULT_LOW_FREQ_POINTS_HZ",
    "DEFAULT_REFERENCE_OHM",
    "DEFAULT_STATE_CAPACITANCE_F",
    "DEFAULT_WEIGHT_EXPONENT",
    "DEFAULT_WEIGHT_FLOOR",
    "BoardModelError",
    "EfrefUnsupportedError",
    "RationalModel",
    "as_network",
    "build_board_subcircuit",
    "fit_multiprobe_models",
    "fit_z_models",
    "state_space_multiprobe_subcircuit",
    "state_space_subcircuit",
]
