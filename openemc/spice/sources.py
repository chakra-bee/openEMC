"""Physical IEC 61000-4-2 ESD gun models for ngspice.

The FDTD excitation in :mod:`openemc.em.excitation` is a *sampled waveform*
that is imposed on the grid.  A SPICE gun must instead **interact** with the
board's input impedance: it is a 150 pF capacitor precharged to ``V0``,
discharged through the standard 330 ohm resistor and a small tip inductance
by a switch that closes at ``t = 0``.  The board loading is therefore part of
the circuit, which is the point of M2.

Two variants are provided:

``Gun`` (default)
    The physical R-C-L-switch network.  Units: V, F, ohm, H, s.  The tip
    inductance is a modelling knob (the IEC standard does not specify it); the
    default 150 nH gives a ~0.9 ns 10-90 % rise at a 4 kV setting, matching
    the IEC 61000-4-2 edge.  Into a short the network gives ``V0/R`` (12.1 A
    at 4 kV, 24.2 A at 8 kV) with a ~50 ns RC tail.  The IEC headline 30 A at
    8 kV includes generator/arc effects beyond this idealised network; that is
    documented rather than hidden.

:func:`double_exponential_current_source`
    A pure current source with the two-exponential shape copied from
    :func:`openemc.em.excitation.iec_esd_pulse` (no cross-package import).
    This is **for comparison/validation only** because it ignores the board's
    input impedance.

The analytic short-circuit current of the R-C-L gun is exposed by
:meth:`Gun.short_circuit_waveform` so tests and the M2 cross-check can compare
ngspice against an independent formula.

Energy-rich disturbances beyond contact ESD
--------------------------------------------
Contact ESD is a 0.6 uC event.  A mains surge delivers millicoulombs and an
electrical fast transient (EFT) burst delivers microcoulombs *repeatedly*;
both can move a decoupled rail by ``dV = Q/C`` by more than ESD can.  This
module adds the two missing source models:

:class:`Surge`
    IEC 61000-4-5 combination wave generator (CWG): a precharged capacitor
    discharged through the standard R-L-C wave-shaping network, giving a
    1.2/50 us open-circuit voltage and an 8/20 us short-circuit current with
    a 2 ohm effective output impedance.  ``line_ground`` coupling adds the
    standard 10 ohm series resistor (nominal 12 ohm source).  The component
    values are the closed-form Carobbi et al. solution reproduced below; no
    prescribed waveform source is used, so the generator interacts with the
    load.  The package is charged to a calibrated voltage so the open-circuit
    peak equals the requested test level.

:class:`EftBurst`
    IEC 61000-4-4 EFT/burst: a 5 ns (10-90 %) / 50 ns (50 %-width) pulse train
    at 5 or 100 kHz, emitted by an ideal 50 ohm Thevenin source.  The full
    capacitive-coupling/decoupling network is **not** modelled (see the
    docstring below); the burst is shortened by default for simulation.

Both fragments compose with the existing deck assembly
(:func:`openemc.spice.circuit.build_esd_deck`, ``source=``) and expose a
current-sense vector, so the delivered charge can be integrated directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import numpy as np

from .netlist_writer import fmt

#: Default IEC 61000-4-2 charging voltage, in volts (4 kV test level).
DEFAULT_V0_V = 4000.0

#: IEC 61000-4-2 discharge capacitor, in farads.
DEFAULT_CAPACITANCE_F = 150e-12

#: IEC 61000-4-2 series (human-body) resistor, in ohms.
DEFAULT_RESISTANCE_OHM = 330.0

#: Tip/lead inductance used to reproduce the ~1 ns edge, in henries.
DEFAULT_TIP_INDUCTANCE_H = 150e-9

#: Closed switch resistance, in ohms.
DEFAULT_SWITCH_RON_OHM = 1e-3

#: Open switch resistance, in ohms.
DEFAULT_SWITCH_ROFF_OHM = 1e12

#: Switch control rise time, in seconds.
DEFAULT_SWITCH_RISE_S = 1e-12

#: Switch threshold voltage, in volts.
DEFAULT_SWITCH_VT_V = 0.5

#: Default short-circuit current duration, in seconds.
DEFAULT_DURATION_S = 150e-9

#: Default sample interval for analytic waveforms, in seconds.
DEFAULT_DT_S = 1e-12

#: Double-exponential shape parameters (copied from em.excitation.iec_esd_pulse).
ESD_FAST_RISE_S = 0.5e-9
ESD_FAST_DECAY_S = 2.5e-9
ESD_SLOW_WEIGHT = 0.6
ESD_SLOW_RISE_S = 2.0e-9
ESD_SLOW_DECAY_S = 40.0e-9


@dataclass(frozen=True)
class CurrentWaveform:
    """A uniformly sampled current waveform in amperes."""

    t_s: np.ndarray
    current_a: np.ndarray
    name: str = "current"

    def __post_init__(self) -> None:
        t = np.asarray(self.t_s, dtype=float)
        current = np.asarray(self.current_a, dtype=float)
        if t.ndim != 1 or current.ndim != 1 or t.size != current.size:
            raise ValueError("time and current arrays must be one-dimensional and equal length")
        if t.size < 2:
            raise ValueError("waveform needs at least two samples")
        if not np.all(np.isfinite(t)) or not np.all(np.isfinite(current)):
            raise ValueError("waveform samples must be finite")
        object.__setattr__(self, "t_s", t)
        object.__setattr__(self, "current_a", current)

    @property
    def dt_s(self) -> float:
        """Nominal sample interval in seconds."""

        return float(self.t_s[1] - self.t_s[0])

    @property
    def duration_s(self) -> float:
        """Sampled time span in seconds."""

        return float(self.t_s[-1] - self.t_s[0])

    @property
    def peak_a(self) -> float:
        """Largest positive current in amperes."""

        return float(np.max(self.current_a))

    @property
    def peak_abs_a(self) -> float:
        """Largest absolute current in amperes."""

        return float(np.max(np.abs(self.current_a)))

    @property
    def peak_time_s(self) -> float:
        """Time of the largest current sample, in seconds."""

        return float(self.t_s[int(np.argmax(self.current_a))])

    def rise_time_s(self, low: float = 0.1, high: float = 0.9) -> float:
        """First ``low`` -> ``high`` fraction crossing time, in seconds."""

        if not 0.0 <= low < high <= 1.0:
            raise ValueError("rise-time fractions must satisfy 0 <= low < high <= 1")
        peak = self.peak_a
        if peak <= 0.0:
            return float("nan")
        low_hits = np.nonzero(self.current_a >= low * peak)[0]
        high_hits = np.nonzero(self.current_a >= high * peak)[0]
        if low_hits.size == 0 or high_hits.size == 0:
            return float("nan")
        return float(self.t_s[high_hits[0]] - self.t_s[low_hits[0]])


@dataclass(frozen=True)
class GunFragment:
    """Netlist fragment and node names for one physical ESD gun."""

    text: str
    current_vector: str
    injection_node: str
    reference_node: str
    capacitor_node: str
    initial_condition: str

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.text


@dataclass(frozen=True)
class Gun:
    """Physical IEC 61000-4-2 contact-discharge network.

    Attributes
    ----------
    v0_v:
        Capacitor precharge in volts (4 kV default; 2/6/8 kV are common).
    capacitance_f:
        Discharge capacitor in farads (150 pF).
    resistance_ohm:
        Series resistor in ohms (330 ohm).
    inductance_h:
        Tip/lead inductance in henries (150 nH default).  Set ``0`` for a
        pure RC discharge (slow ~110 ns rise; useful as a contrast).
    switch_ron_ohm, switch_roff_ohm:
        Closed/open switch resistance in ohms.
    switch_rise_s:
        Control waveform 0->1 transition time in seconds.
    switch_vt_v:
        Switch threshold in volts.
    prefix:
        Instance-name prefix; the current sense vector is ``i(<prefix>sense)``.
    """

    v0_v: float = DEFAULT_V0_V
    capacitance_f: float = DEFAULT_CAPACITANCE_F
    resistance_ohm: float = DEFAULT_RESISTANCE_OHM
    inductance_h: float = DEFAULT_TIP_INDUCTANCE_H
    switch_ron_ohm: float = DEFAULT_SWITCH_RON_OHM
    switch_roff_ohm: float = DEFAULT_SWITCH_ROFF_OHM
    switch_rise_s: float = DEFAULT_SWITCH_RISE_S
    switch_vt_v: float = DEFAULT_SWITCH_VT_V
    prefix: str = "G"
    _extra_nodes: tuple[str, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.v0_v <= 0.0:
            raise ValueError("v0_v must be positive")
        if self.capacitance_f <= 0.0:
            raise ValueError("capacitance_f must be positive")
        if self.resistance_ohm <= 0.0:
            raise ValueError("resistance_ohm must be positive")
        if self.inductance_h < 0.0:
            raise ValueError("inductance_h must be non-negative")
        if self.switch_ron_ohm <= 0.0 or self.switch_roff_ohm <= self.switch_ron_ohm:
            raise ValueError("switch resistances must satisfy 0 < Ron < Roff")
        if self.switch_rise_s <= 0.0:
            raise ValueError("switch_rise_s must be positive")
        if not self.prefix or not self.prefix[0].isalpha():
            raise ValueError("prefix must start with a letter")

    @property
    def expected_peak_current_a(self) -> float:
        """Analytic short-circuit peak current in amperes."""

        return self.short_circuit_waveform().peak_a

    @property
    def expected_rise_time_s(self) -> float:
        """Analytic short-circuit 10-90 % rise time in seconds."""

        return self.short_circuit_waveform().rise_time_s()

    def netlist(self, injection_node: str = "inj", reference_node: str = "0") -> GunFragment:
        """Return the gun element lines, ``.model`` and ``.ic`` directive.

        The voltage-sense source ``Vsense`` is in series with the injection
        node so the board current is available as ``i(<prefix>sense)``.
        """

        if not injection_node or not reference_node:
            raise ValueError("node names must not be empty")
        p = self.prefix
        ctrl = f"{p}ctrl"
        cap = f"{p}cap"
        mid = f"{p}n1"
        sw = f"{p}n2"
        out = f"{p}n3"
        lines = [
            (
                f"* IEC 61000-4-2 gun: {self.v0_v:.0f} V, "
                f"{self.capacitance_f * 1e12:.0f} pF, {self.resistance_ohm:.0f} ohm, "
                f"{self.inductance_h * 1e9:.0f} nH"
            ),
            f"V{ctrl} {ctrl} {reference_node} PWL(0 0 {self.switch_rise_s:.6g} 1)",
            # `IC=` is honoured by `.tran ... uic` and, unlike `.ic V(a,b)=`,
            # works for a gun referenced to a non-global node.
            f"C{p}gun {cap} {reference_node} {self.capacitance_f:.6g} IC={self.v0_v:.6g}",
            f"R{p}gun {cap} {mid} {self.resistance_ohm:.6g}",
            f"L{p}gun {mid} {sw} {self.inductance_h:.6g}",
            f"S{p}sw {sw} {out} {ctrl} {reference_node} {p}SWMOD",
            f"V{p}sense {out} {injection_node} 0",
            (
                f".model {p}SWMOD SW(Ron={self.switch_ron_ohm:.6g} "
                f"Roff={self.switch_roff_ohm:.6g} Vt={self.switch_vt_v:.6g} Vh=0)"
            ),
        ]
        return GunFragment(
            text="\n".join(lines),
            current_vector=f"i(V{p}sense)",
            injection_node=injection_node,
            reference_node=reference_node,
            capacitor_node=cap,
            initial_condition=f"C{p}gun IC={self.v0_v:.6g}",
        )

    def short_circuit_waveform(
        self,
        *,
        duration_s: float = DEFAULT_DURATION_S,
        dt_s: float = DEFAULT_DT_S,
    ) -> CurrentWaveform:
        """Return the analytic current into an ideal short, in amperes.

        Solves the series R-L-C discharge of the precharged capacitor.  The
        switch is ideal (closed at ``t=0``) and ``switch_ron_ohm`` is ignored;
        this is the validation reference for the ngspice gun fragment.
        """

        if duration_s <= 0.0 or dt_s <= 0.0:
            raise ValueError("duration_s and dt_s must be positive")
        count = max(2, round(duration_s / dt_s) + 1)
        t = np.arange(count, dtype=float) * dt_s
        v0 = float(self.v0_v)
        r = float(self.resistance_ohm)
        c = float(self.capacitance_f)
        l = float(self.inductance_h)
        if l == 0.0:
            current = (v0 / r) * np.exp(-t / (r * c))
        else:
            a = l * c
            b = r * c
            discriminant = b * b - 4.0 * a
            if discriminant < 0.0:
                root = np.sqrt(complex(discriminant))
                p1 = (-b + root) / (2.0 * a)
                p2 = (-b - root) / (2.0 * a)
                current = np.real((v0 / l) / (p1 - p2) * (np.exp(p1 * t) - np.exp(p2 * t)))
            else:
                p1 = (-b + np.sqrt(discriminant)) / (2.0 * a)
                p2 = (-b - np.sqrt(discriminant)) / (2.0 * a)
                if abs(p1 - p2) < 1e-12 * max(abs(p1), abs(p2), 1.0):
                    current = (v0 / l) * t * np.exp(p1 * t)
                else:
                    current = (v0 / l) / (p1 - p2) * (np.exp(p1 * t) - np.exp(p2 * t))
        return CurrentWaveform(t_s=t, current_a=np.asarray(current, dtype=float), name="IEC-61000-4-2 short circuit")


def double_exponential_current_waveform(
    *,
    peak_current_a: float = 30.0,
    duration_s: float = DEFAULT_DURATION_S,
    dt_s: float = DEFAULT_DT_S,
    fast_rise_s: float = ESD_FAST_RISE_S,
    fast_decay_s: float = ESD_FAST_DECAY_S,
    slow_weight: float = ESD_SLOW_WEIGHT,
    slow_rise_s: float = ESD_SLOW_RISE_S,
    slow_decay_s: float = ESD_SLOW_DECAY_S,
) -> CurrentWaveform:
    """Return the IEC double-exponential current shape (comparison only)."""

    if peak_current_a <= 0.0:
        raise ValueError("peak_current_a must be positive")
    count = max(2, round(duration_s / dt_s) + 1)
    t = np.arange(count, dtype=float) * dt_s
    fast = (1.0 - np.exp(-t / fast_rise_s)) * np.exp(-t / fast_decay_s)
    slow = (1.0 - np.exp(-t / slow_rise_s)) * np.exp(-t / slow_decay_s)
    shape = fast + slow_weight * slow
    peak = float(shape.max())
    if peak <= 0.0:
        raise ValueError("double-exponential shape is identically zero")
    return CurrentWaveform(
        t_s=t,
        current_a=shape * (peak_current_a / peak),
        name="IEC-61000-4-2 double exponential",
    )


def double_exponential_current_source(
    injection_node: str = "inj",
    reference_node: str = "0",
    *,
    peak_current_a: float = 30.0,
    fast_rise_s: float = ESD_FAST_RISE_S,
    fast_decay_s: float = ESD_FAST_DECAY_S,
    slow_weight: float = ESD_SLOW_WEIGHT,
    slow_rise_s: float = ESD_SLOW_RISE_S,
    slow_decay_s: float = ESD_SLOW_DECAY_S,
    name: str = "Iesd",
) -> str:
    """Return a behavioural current-source line with the IEC shape.

    The source **injects** current into *injection_node* (SPICE current-source
    convention: ``B... 0 inj I = ...``).  This is the non-physical comparison
    variant; use :class:`Gun` for the M2 chain.
    """

    if peak_current_a <= 0.0:
        raise ValueError("peak_current_a must be positive")
    # Normalise the analytic shape to the requested peak on a 1 ps grid.
    waveform = double_exponential_current_waveform(
        peak_current_a=1.0,
        duration_s=150e-9,
        dt_s=1e-12,
        fast_rise_s=fast_rise_s,
        fast_decay_s=fast_decay_s,
        slow_weight=slow_weight,
        slow_rise_s=slow_rise_s,
        slow_decay_s=slow_decay_s,
    )
    scale = peak_current_a / waveform.peak_a
    expression = (
        f"{scale:.15g}*((1-exp(-time/{fast_rise_s:.6g}))*exp(-time/{fast_decay_s:.6g})"
        f" + {slow_weight:.15g}*(1-exp(-time/{slow_rise_s:.6g}))*exp(-time/{slow_decay_s:.6g}))"
    )
    return f"B{name} 0 {injection_node} I = {expression}"


# ---------------------------------------------------------------------------
# IEC 61000-4-5: 1.2/50 us voltage / 8/20 us current combination wave generator
# ---------------------------------------------------------------------------
#
# Topology of the simplified generator in IEC 61000-4-5 Figure 1 (C = Cc,
# R1 = Rs1, R2 = Rm, R3 = Rs2, L = Lr):
#
#     node A: C precharged to E, R1 to reference
#     A -- R2 -- B -- L -- OUT
#     OUT -- R3 -- reference
#
# The output is taken across R3.  With the output open, the transfer is
#
#     V(s) = E (R3/L) / (s^2 + s(alpha+beta) + alpha beta),
#     alpha+beta = (R2+R3)/L + 1/(R1 C),
#     alpha beta = (R1+R2+R3)/(R1 L C),
#
# and with the output shorted R3 is bypassed:
#
#     I(s) = (E/L) / (s^2 + s(a/2) + b),
#     a = 1/(R1 C) + (R2+Rext)/L,
#     b = (R1+R2+Rext)/(R1 L C).
#
# Solving these for the IEC 60469/61000-4-5 front/half-value definitions gives
# the Carobbi et al. (IEEE EMC Magazine 2(4), 2013) values below.  They are
# normalised for a 2 ohm generator; Rext is the additional line-to-ground
# coupling resistor (nominal 10 ohm, giving the 12 ohm source).

#: CWG storage capacitance, in farads (Carobbi et al.).
SURGE_CAPACITANCE_F = 5.93e-6
#: RS1: shunt impulse-duration resistor at the storage node, in ohms.
SURGE_SHUNT_RESISTANCE_OHM = 20.2
#: RM: series impedance-matching resistor, in ohms.
SURGE_SERIES_RESISTANCE_OHM = 0.814
#: LR: rise-time shaping inductor, in henries.
SURGE_INDUCTANCE_H = 10.9e-6
#: RS2: shunt output resistor across which the open-circuit voltage appears.
SURGE_OUTPUT_RESISTANCE_OHM = 26.1
#: Extra series resistor for the line-to-ground coupling (2 ohm + 10 ohm).
SURGE_LINE_GROUND_SERIES_OHM = 10.0

#: Supported IEC 61000-4-5 coupling modes.
SURGE_COUPLINGS = ("line_line", "line_ground")

#: Default surge test level for a signal line, in kilovolts.
DEFAULT_SURGE_LEVEL_KV = 1.0

#: IEC 61000-4-5 target waveform parameters (virtual front / time to half).
SURGE_TARGET_FRONT_VOLTAGE_S = 1.2e-6
SURGE_TARGET_HALF_VOLTAGE_S = 50e-6
SURGE_TARGET_FRONT_CURRENT_S = 8e-6
SURGE_TARGET_HALF_CURRENT_S = 20e-6

_SURGE_METRIC_DT_S = 2e-9
_SURGE_METRIC_SPAN_S = 500e-6


def _virtual_front(
    t: np.ndarray,
    y: np.ndarray,
    *,
    lower: float,
    upper: float,
    multiplier: float,
) -> tuple[float, float]:
    """Return ``(virtual_origin_s, front_time_s)`` from the first rise."""

    peak = float(np.max(y))
    if peak <= 0.0:
        return float("nan"), float("nan")
    low_time = float(t[int(np.argmax(y >= lower * peak))])
    high_time = float(t[int(np.argmax(y >= upper * peak))])
    front = multiplier * (high_time - low_time)
    return low_time - lower * front, front


def _half_value_time(t: np.ndarray, y: np.ndarray, origin_s: float) -> float:
    """Time from *origin_s* to the first 50 % point on the falling edge."""

    peak = float(np.max(y))
    peak_index = int(np.argmax(y))
    hits = np.nonzero(y[peak_index:] <= 0.5 * peak)[0]
    if hits.size == 0:
        return float("nan")
    return float(t[peak_index + int(hits[0])]) - origin_s


@dataclass(frozen=True)
class SurgeMetrics:
    """Waveform metrics of the ideal CWG at a unit charge voltage."""

    voltage_efficiency: float
    peak_current_per_volt: float
    first_lobe_charge_per_volt: float
    positive_charge_per_volt: float
    front_time_voltage_s: float
    time_to_half_voltage_s: float
    front_time_current_s: float
    time_to_half_current_s: float
    current_undershoot: float


@cache
def _surge_metrics(coupling: str) -> SurgeMetrics:
    """Numerically evaluate the CWG shape (cached; shape is level independent)."""

    capacitance = SURGE_CAPACITANCE_F
    r1 = SURGE_SHUNT_RESISTANCE_OHM
    r2 = SURGE_SERIES_RESISTANCE_OHM
    inductance = SURGE_INDUCTANCE_H
    r3 = SURGE_OUTPUT_RESISTANCE_OHM
    rext = SURGE_LINE_GROUND_SERIES_OHM if coupling == "line_ground" else 0.0

    t = np.arange(0.0, _SURGE_METRIC_SPAN_S + 0.5 * _SURGE_METRIC_DT_S, _SURGE_METRIC_DT_S)

    # Open-circuit voltage.
    a_v = (r2 + r3) / inductance + 1.0 / (r1 * capacitance)
    b_v = (r1 + r2 + r3) / (r1 * inductance * capacitance)
    root_v = np.sqrt(a_v * a_v - 4.0 * b_v)
    alpha = 0.5 * (a_v - root_v)
    beta = 0.5 * (a_v + root_v)
    peak_time_v = np.log(beta / alpha) / (beta - alpha)
    peak_ratio = (r3 / inductance) / (beta - alpha) * (
        np.exp(-alpha * peak_time_v) - np.exp(-beta * peak_time_v)
    )
    voltage = (np.exp(-alpha * t) - np.exp(-beta * t)) / (
        np.exp(-alpha * peak_time_v) - np.exp(-beta * peak_time_v)
    )
    voltage_origin, front_v = _virtual_front(
        t, voltage, lower=0.30, upper=0.90, multiplier=1.67
    )
    half_v = _half_value_time(t, voltage, voltage_origin)

    # Short-circuit current, normalised as i(t) = (E/L) * shape(t).
    # For line-ground the 10 ohm coupling resistor sits at the output node in
    # parallel with R3, so the load current is the R3/(R3+Rext) fraction of the
    # inductor current and the dynamic series resistance is R2 + (R3||Rext).
    if rext > 0.0:
        parallel = r3 * rext / (r3 + rext)
        current_scale = r3 / (r3 + rext)
    else:
        parallel = 0.0
        current_scale = 1.0
    series = r2 + parallel
    a_i = 1.0 / (r1 * capacitance) + series / inductance
    b_i = (r1 + series) / (r1 * inductance * capacitance)
    discriminant = a_i * a_i - 4.0 * b_i
    if discriminant < 0.0:
        omega_n = np.sqrt(b_i - 0.25 * a_i * a_i)
        shape = np.exp(-0.5 * a_i * t) * np.sin(omega_n * t) / omega_n
    else:
        alpha_i = 0.5 * (a_i - np.sqrt(discriminant))
        beta_i = 0.5 * (a_i + np.sqrt(discriminant))
        shape = (np.exp(-alpha_i * t) - np.exp(-beta_i * t)) / (beta_i - alpha_i)
    peak_current_per_volt = current_scale * float(np.max(shape)) / inductance
    current_origin, front_i = _virtual_front(
        t, shape, lower=0.10, upper=0.90, multiplier=1.25
    )
    half_i = _half_value_time(t, shape, current_origin)
    peak_index = int(np.argmax(shape))
    crossings = np.nonzero(shape[peak_index:] <= 0.0)[0]
    stop = peak_index + int(crossings[0]) if crossings.size else shape.size
    first_lobe_charge = (
        current_scale * float(np.trapezoid(shape[:stop], t[:stop])) / inductance
    )
    positive_charge = (
        current_scale * float(np.trapezoid(np.maximum(shape, 0.0), t)) / inductance
    )
    undershoot = max(0.0, -float(np.min(shape)) / float(np.max(shape)))
    return SurgeMetrics(
        voltage_efficiency=float(peak_ratio),
        peak_current_per_volt=peak_current_per_volt,
        first_lobe_charge_per_volt=first_lobe_charge,
        positive_charge_per_volt=positive_charge,
        front_time_voltage_s=front_v,
        time_to_half_voltage_s=half_v,
        front_time_current_s=front_i,
        time_to_half_current_s=half_i,
        current_undershoot=undershoot,
    )


@dataclass(frozen=True)
class SurgeFragment:
    """Netlist fragment and metadata for one IEC 61000-4-5 surge event."""

    text: str
    current_vector: str
    injection_node: str
    reference_node: str
    capacitor_node: str
    initial_condition: str
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.text


@dataclass(frozen=True)
class Surge:
    """Physical IEC 61000-4-5 combination wave generator.

    Attributes
    ----------
    level_kv:
        Open-circuit peak voltage in kilovolts (1 kV default for signal lines,
        2 kV for power ports; 4 kV and higher are accepted).
    coupling:
        ``"line_line"`` (2 ohm effective output impedance) or
        ``"line_ground"`` (the 2 ohm network plus the standard 10 ohm series
        resistor, nominal 12 ohm).
    polarity:
        ``+1`` or ``-1``.
    prefix:
        Instance-name prefix; the current sense vector is
        ``i(V<prefix>sense)``.

    The generator is a precharged capacitor and an R-L-C pulse-shaping network,
    so its waveform depends on the load.  The charge voltage is calibrated
    (about 1.061 x the test level) so the *open-circuit* peak equals
    ``level_kv``.  See :func:`_surge_metrics` for the reference waveforms.
    """

    level_kv: float = DEFAULT_SURGE_LEVEL_KV
    coupling: str = "line_line"
    polarity: int = 1
    prefix: str = "S"

    def __post_init__(self) -> None:
        if not np.isfinite(self.level_kv) or self.level_kv <= 0.0:
            raise ValueError("level_kv must be positive and finite")
        if self.coupling not in SURGE_COUPLINGS:
            raise ValueError(f"coupling must be one of {SURGE_COUPLINGS}")
        if self.polarity not in (-1, 1):
            raise ValueError("polarity must be +1 or -1")
        if not self.prefix or not self.prefix[0].isalpha():
            raise ValueError("prefix must start with a letter")

    @property
    def level_v(self) -> float:
        """Open-circuit peak magnitude in volts."""

        return float(self.level_kv) * 1e3

    @property
    def metrics(self) -> SurgeMetrics:
        """Ideal waveform metrics for this coupling."""

        return _surge_metrics(self.coupling)

    @property
    def nominal_output_impedance_ohm(self) -> float:
        """Nominal generator output impedance (2 ohm or 12 ohm)."""

        return 12.0 if self.coupling == "line_ground" else 2.0

    @property
    def series_resistance_ohm(self) -> float:
        """Additional output series resistor (10 ohm for line-ground)."""

        return SURGE_LINE_GROUND_SERIES_OHM if self.coupling == "line_ground" else 0.0

    @property
    def charge_voltage_v(self) -> float:
        """Signed capacitor precharge that gives the requested open-circuit peak."""

        return self.polarity * self.level_v / self.metrics.voltage_efficiency

    @property
    def expected_peak_voltage_v(self) -> float:
        return self.polarity * self.level_v

    @property
    def expected_peak_current_a(self) -> float:
        return self.charge_voltage_v * self.metrics.peak_current_per_volt

    @property
    def effective_output_impedance_ohm(self) -> float:
        """Peak open-circuit voltage divided by peak short-circuit current."""

        return abs(self.expected_peak_voltage_v / self.expected_peak_current_a)

    @property
    def expected_charge_c(self) -> float:
        """Charge delivered in the first short-circuit current lobe, in coulombs."""

        return abs(self.charge_voltage_v) * self.metrics.first_lobe_charge_per_volt

    @property
    def expected_positive_charge_c(self) -> float:
        """Integral of all positive short-circuit current, in coulombs."""

        return abs(self.charge_voltage_v) * self.metrics.positive_charge_per_volt

    @property
    def expected_front_time_voltage_s(self) -> float:
        return self.metrics.front_time_voltage_s

    @property
    def expected_time_to_half_voltage_s(self) -> float:
        return self.metrics.time_to_half_voltage_s

    @property
    def expected_front_time_current_s(self) -> float:
        return self.metrics.front_time_current_s

    @property
    def expected_time_to_half_current_s(self) -> float:
        return self.metrics.time_to_half_current_s

    @property
    def expected_current_undershoot(self) -> float:
        return self.metrics.current_undershoot

    def netlist(
        self, injection_node: str = "inj", reference_node: str = "0"
    ) -> SurgeFragment:
        """Return the CWG element lines and a current-sense source."""

        if not injection_node or not reference_node:
            raise ValueError("node names must not be empty")
        p = self.prefix
        store = f"{p}store"
        mid = f"{p}n1"
        out = f"{p}out"
        ext = f"{p}ext"
        ref = reference_node
        lines = [
            (
                f"* IEC 61000-4-5 combination wave: {self.level_kv:g} kV "
                f"{self.coupling}, polarity {self.polarity:+d}"
            ),
            f"C{p}store {store} {ref} {fmt(SURGE_CAPACITANCE_F)} IC={fmt(self.charge_voltage_v)}",
            f"R{p}shunt {store} {ref} {fmt(SURGE_SHUNT_RESISTANCE_OHM)}",
            f"R{p}series {store} {mid} {fmt(SURGE_SERIES_RESISTANCE_OHM)}",
            f"L{p}rise {mid} {out} {fmt(SURGE_INDUCTANCE_H)}",
            f"R{p}out {out} {ref} {fmt(SURGE_OUTPUT_RESISTANCE_OHM)}",
        ]
        if self.coupling == "line_ground":
            lines.append(f"R{p}ext {out} {ext} {fmt(SURGE_LINE_GROUND_SERIES_OHM)}")
            lines.append(f"V{p}sense {ext} {injection_node} 0")
        else:
            lines.append(f"V{p}sense {out} {injection_node} 0")
        metadata: dict[str, Any] = {
            "kind": "surge",
            "standard": "IEC 61000-4-5",
            "level_kv": float(self.level_kv),
            "level_v": self.level_v,
            "coupling": self.coupling,
            "polarity": self.polarity,
            "nominal_output_impedance_ohm": self.nominal_output_impedance_ohm,
            "series_resistance_ohm": self.series_resistance_ohm,
            "effective_output_impedance_ohm": self.effective_output_impedance_ohm,
            "charge_voltage_v": self.charge_voltage_v,
            "expected_peak_voltage_v": self.expected_peak_voltage_v,
            "expected_peak_current_a": self.expected_peak_current_a,
            "expected_charge_c": self.expected_charge_c,
            "expected_positive_charge_c": self.expected_positive_charge_c,
            "expected_front_time_voltage_s": self.expected_front_time_voltage_s,
            "expected_time_to_half_voltage_s": self.expected_time_to_half_voltage_s,
            "expected_front_time_current_s": self.expected_front_time_current_s,
            "expected_time_to_half_current_s": self.expected_time_to_half_current_s,
            "expected_current_undershoot": self.expected_current_undershoot,
            "target_front_time_voltage_s": SURGE_TARGET_FRONT_VOLTAGE_S,
            "target_time_to_half_voltage_s": SURGE_TARGET_HALF_VOLTAGE_S,
            "target_front_time_current_s": SURGE_TARGET_FRONT_CURRENT_S,
            "target_time_to_half_current_s": SURGE_TARGET_HALF_CURRENT_S,
            "components": {
                "capacitance_f": SURGE_CAPACITANCE_F,
                "shunt_resistance_ohm": SURGE_SHUNT_RESISTANCE_OHM,
                "series_resistance_ohm": SURGE_SERIES_RESISTANCE_OHM,
                "inductance_h": SURGE_INDUCTANCE_H,
                "output_resistance_ohm": SURGE_OUTPUT_RESISTANCE_OHM,
            },
        }
        return SurgeFragment(
            text="\n".join(lines),
            current_vector=f"i(V{p}sense)",
            injection_node=injection_node,
            reference_node=reference_node,
            capacitor_node=store,
            initial_condition=f"C{p}store IC={fmt(self.charge_voltage_v)}",
            metadata=metadata,
        )


def surge_source(
    level_kv: float = DEFAULT_SURGE_LEVEL_KV,
    coupling: str = "line_line",
    polarity: int = 1,
    *,
    injection_node: str = "inj",
    reference_node: str = "0",
    prefix: str = "S",
) -> SurgeFragment:
    """Return an IEC 61000-4-5 CWG netlist fragment and its metadata."""

    return Surge(
        level_kv=level_kv,
        coupling=coupling,
        polarity=polarity,
        prefix=prefix,
    ).netlist(injection_node, reference_node)


# ---------------------------------------------------------------------------
# IEC 61000-4-4: electrical fast transient / burst
# ---------------------------------------------------------------------------

#: Generator output (Thevenin) resistance, in ohms.
EFT_SOURCE_RESISTANCE_OHM = 50.0
#: Pulse rise time (10-90 %), in seconds; the standard allows +/-30 %.
EFT_RISE_TIME_S = 5e-9
#: Pulse width (50 % to 50 %), in seconds; the standard allows +/-30 %.
EFT_PULSE_WIDTH_S = 50e-9
#: Standard burst repetition period (burst on for 15 ms every 300 ms).
EFT_BURST_PERIOD_S = 300e-3
#: Standard burst duration, in seconds.
EFT_STANDARD_BURST_DURATION_S = 15e-3
#: Shortened burst length used by default, in pulses (75 pulses = 0.75 ms at
#: 100 kHz; the full 15 ms burst at 100 kHz would be 1500 pulses).
EFT_DEFAULT_PULSE_COUNT = 75
#: Delay before the first pulse, in seconds (keeps t = 0 at zero).
EFT_FIRST_PULSE_DELAY_S = 10e-9
#: Repetition frequencies defined by IEC 61000-4-4, in kilohertz.
EFT_STANDARD_REP_RATES_KHZ = (5.0, 100.0)

#: Default EFT test level, in kilovolts.
DEFAULT_EFT_LEVEL_KV = 1.0


def _pwl_element(
    name: str,
    node: str,
    reference_node: str,
    points: list[tuple[float, float]],
    *,
    per_line: int = 4,
) -> str:
    """Return a multi-line ngspice ``PWL(...)`` element with continuations."""

    chunks = [
        " ".join(f"{fmt(t)} {fmt(v)}" for t, v in points[start : start + per_line])
        for start in range(0, len(points), per_line)
    ]
    lines = [f"{name} {node} {reference_node} PWL("]
    lines.extend(f"+ {chunk}" for chunk in chunks)
    lines[-1] = f"{lines[-1]} )"
    return "\n".join(lines)


@dataclass(frozen=True)
class EftFragment:
    """Netlist fragment and metadata for one IEC 61000-4-4 burst."""

    text: str
    current_vector: str
    injection_node: str
    reference_node: str
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return self.text


@dataclass(frozen=True)
class EftBurst:
    """Ideal-Thevenin IEC 61000-4-4 EFT/burst generator.

    Each pulse is a trapezoid whose 10-90 % rise is ``rise_s`` and whose 50 %
    width is ``width_s``.  The standard's full burst is 15 ms (75 pulses at
    5 kHz or 1500 at 100 kHz) followed by a 300 ms quiet period; a burst that
    long is expensive in a transient simulation, so the default is a shortened
    75-pulse burst (0.75 ms at 100 kHz).  Pass ``n_pulses`` or ``burst_ms`` to
    change that; the 300 ms off-period is metadata only, not simulated.

    The full IEC coupling/decoupling network (33 nF/50 ohm CDN, capacitive
    clamp) is **not** modelled: the source is the standard's 50 ohm Thevenin
    generator, which is the right abstraction for a board-level SPICE deck.
    With a matched 50 ohm load the delivered amplitude is half the open-circuit
    level; into a short the current is ``level / 50``.
    """

    level_kv: float = DEFAULT_EFT_LEVEL_KV
    rep_rate_khz: float = 100.0
    n_pulses: int | None = None
    burst_ms: float | None = None
    polarity: int = 1
    source_resistance_ohm: float = EFT_SOURCE_RESISTANCE_OHM
    rise_s: float = EFT_RISE_TIME_S
    width_s: float = EFT_PULSE_WIDTH_S
    first_pulse_delay_s: float = EFT_FIRST_PULSE_DELAY_S
    prefix: str = "E"

    def __post_init__(self) -> None:
        if not np.isfinite(self.level_kv) or self.level_kv <= 0.0:
            raise ValueError("level_kv must be positive and finite")
        if not np.isfinite(self.rep_rate_khz) or self.rep_rate_khz <= 0.0:
            raise ValueError("rep_rate_khz must be positive and finite")
        if self.n_pulses is not None and self.burst_ms is not None:
            raise ValueError("pass n_pulses or burst_ms, not both")
        if self.n_pulses is not None and int(self.n_pulses) < 1:
            raise ValueError("n_pulses must be at least 1")
        if self.burst_ms is not None and self.burst_ms <= 0.0:
            raise ValueError("burst_ms must be positive")
        if self.polarity not in (-1, 1):
            raise ValueError("polarity must be +1 or -1")
        if self.source_resistance_ohm <= 0.0:
            raise ValueError("source_resistance_ohm must be positive")
        if self.rise_s <= 0.0 or self.width_s <= 0.0:
            raise ValueError("rise_s and width_s must be positive")
        if self.width_s <= self.rise_s / 0.8:
            raise ValueError("width_s must exceed the 10-90 % rise/fall time")
        if self.first_pulse_delay_s <= 0.0:
            raise ValueError("first_pulse_delay_s must be positive")
        if not self.prefix or not self.prefix[0].isalpha():
            raise ValueError("prefix must start with a letter")

    @property
    def level_v(self) -> float:
        return float(self.level_kv) * 1e3

    @property
    def rep_rate_hz(self) -> float:
        return float(self.rep_rate_khz) * 1e3

    @property
    def pulse_period_s(self) -> float:
        return 1.0 / self.rep_rate_hz

    @property
    def pulse_count(self) -> int:
        """Number of pulses in the simulated (possibly shortened) burst."""

        if self.n_pulses is not None:
            return int(self.n_pulses)
        if self.burst_ms is not None:
            return max(1, round(self.burst_ms * 1e-3 * self.rep_rate_hz))
        return EFT_DEFAULT_PULSE_COUNT

    @property
    def standard_pulse_count(self) -> int:
        """Pulses in the standard's full 15 ms burst at this repetition rate."""

        return max(1, round(EFT_STANDARD_BURST_DURATION_S * self.rep_rate_hz))

    @property
    def is_shortened(self) -> bool:
        return self.pulse_count < self.standard_pulse_count

    @property
    def trapezoid_rise_s(self) -> float:
        """Linear ramp duration that gives the requested 10-90 % rise time."""

        return self.rise_s / 0.8

    @property
    def trapezoid_flat_s(self) -> float:
        return self.width_s - self.trapezoid_rise_s

    @property
    def pulse_end_offset_s(self) -> float:
        return self.trapezoid_rise_s + self.trapezoid_flat_s + self.trapezoid_rise_s

    @property
    def burst_duration_s(self) -> float:
        """Time from t = 0 to the falling edge of the last pulse."""

        return (
            self.first_pulse_delay_s
            + (self.pulse_count - 1) * self.pulse_period_s
            + self.pulse_end_offset_s
        )

    @property
    def open_circuit_peak_v(self) -> float:
        return self.polarity * self.level_v

    @property
    def matched_load_peak_v(self) -> float:
        return self.open_circuit_peak_v / 2.0

    @property
    def short_circuit_peak_a(self) -> float:
        return self.open_circuit_peak_v / float(self.source_resistance_ohm)

    @property
    def charge_per_pulse_short_c(self) -> float:
        """Charge per pulse into an ideal short, in coulombs."""

        return self.level_v / float(self.source_resistance_ohm) * self.width_s

    @property
    def charge_per_pulse_matched_c(self) -> float:
        """Charge per pulse through a matched 50 ohm load, in coulombs."""

        return self.level_v / (2.0 * float(self.source_resistance_ohm)) * self.width_s

    @property
    def burst_charge_short_c(self) -> float:
        """Total charge in the shortened burst into an ideal short, in coulombs."""

        return self.pulse_count * self.charge_per_pulse_short_c

    def _pwl_points(self) -> list[tuple[float, float]]:
        amplitude = self.open_circuit_peak_v
        ramp = self.trapezoid_rise_s
        flat = self.trapezoid_flat_s
        points: list[tuple[float, float]] = [(0.0, 0.0)]
        for index in range(self.pulse_count):
            start = self.first_pulse_delay_s + index * self.pulse_period_s
            points.extend(
                (
                    (start, 0.0),
                    (start + ramp, amplitude),
                    (start + ramp + flat, amplitude),
                    (start + self.pulse_end_offset_s, 0.0),
                )
            )
        return points

    def netlist(
        self, injection_node: str = "inj", reference_node: str = "0"
    ) -> EftFragment:
        """Return the PWL burst, 50 ohm source resistor and current sense."""

        if not injection_node or not reference_node:
            raise ValueError("node names must not be empty")
        p = self.prefix
        source_node = f"{p}pwl"
        gate_node = f"{p}gate"
        lines = [
            (
                f"* IEC 61000-4-4 EFT burst: {self.level_kv:g} kV, "
                f"{self.rep_rate_khz:g} kHz, {self.pulse_count} pulses, "
                f"polarity {self.polarity:+d}"
            ),
            _pwl_element(
                f"V{p}pwl", source_node, reference_node, self._pwl_points()
            ),
            f"R{p}src {source_node} {gate_node} {fmt(self.source_resistance_ohm)}",
            f"V{p}sense {gate_node} {injection_node} 0",
        ]
        metadata: dict[str, Any] = {
            "kind": "eft",
            "standard": "IEC 61000-4-4",
            "level_kv": float(self.level_kv),
            "level_v": self.level_v,
            "polarity": self.polarity,
            "rep_rate_khz": float(self.rep_rate_khz),
            "rep_rate_hz": self.rep_rate_hz,
            "pulse_count": self.pulse_count,
            "standard_pulse_count": self.standard_pulse_count,
            "is_shortened": self.is_shortened,
            "pulse_period_s": self.pulse_period_s,
            "burst_duration_s": self.burst_duration_s,
            "standard_burst_duration_s": EFT_STANDARD_BURST_DURATION_S,
            "burst_period_s": EFT_BURST_PERIOD_S,
            "rise_s": self.rise_s,
            "width_s": self.width_s,
            "trapezoid_rise_s": self.trapezoid_rise_s,
            "trapezoid_flat_s": self.trapezoid_flat_s,
            "first_pulse_delay_s": self.first_pulse_delay_s,
            "source_resistance_ohm": float(self.source_resistance_ohm),
            "open_circuit_peak_v": self.open_circuit_peak_v,
            "matched_load_peak_v": self.matched_load_peak_v,
            "short_circuit_peak_a": self.short_circuit_peak_a,
            "charge_per_pulse_short_c": self.charge_per_pulse_short_c,
            "charge_per_pulse_matched_c": self.charge_per_pulse_matched_c,
            "burst_charge_short_c": self.burst_charge_short_c,
        }
        return EftFragment(
            text="\n".join(lines),
            current_vector=f"i(V{p}sense)",
            injection_node=injection_node,
            reference_node=reference_node,
            metadata=metadata,
        )


def eft_burst_source(
    level_kv: float = DEFAULT_EFT_LEVEL_KV,
    rep_rate_khz: float = 100.0,
    n_pulses: int | None = None,
    burst_ms: float | None = None,
    polarity: int = 1,
    *,
    injection_node: str = "inj",
    reference_node: str = "0",
    prefix: str = "E",
) -> EftFragment:
    """Return an IEC 61000-4-4 EFT burst netlist fragment and its metadata."""

    return EftBurst(
        level_kv=level_kv,
        rep_rate_khz=rep_rate_khz,
        n_pulses=n_pulses,
        burst_ms=burst_ms,
        polarity=polarity,
        prefix=prefix,
    ).netlist(injection_node, reference_node)


__all__ = [
    "DEFAULT_CAPACITANCE_F",
    "DEFAULT_DT_S",
    "DEFAULT_DURATION_S",
    "DEFAULT_EFT_LEVEL_KV",
    "DEFAULT_RESISTANCE_OHM",
    "DEFAULT_SURGE_LEVEL_KV",
    "DEFAULT_SWITCH_RISE_S",
    "DEFAULT_SWITCH_ROFF_OHM",
    "DEFAULT_SWITCH_RON_OHM",
    "DEFAULT_SWITCH_VT_V",
    "DEFAULT_TIP_INDUCTANCE_H",
    "DEFAULT_V0_V",
    "EFT_BURST_PERIOD_S",
    "EFT_DEFAULT_PULSE_COUNT",
    "EFT_FIRST_PULSE_DELAY_S",
    "EFT_PULSE_WIDTH_S",
    "EFT_RISE_TIME_S",
    "EFT_SOURCE_RESISTANCE_OHM",
    "EFT_STANDARD_BURST_DURATION_S",
    "EFT_STANDARD_REP_RATES_KHZ",
    "ESD_FAST_DECAY_S",
    "ESD_FAST_RISE_S",
    "ESD_SLOW_DECAY_S",
    "ESD_SLOW_RISE_S",
    "ESD_SLOW_WEIGHT",
    "SURGE_CAPACITANCE_F",
    "SURGE_COUPLINGS",
    "SURGE_INDUCTANCE_H",
    "SURGE_LINE_GROUND_SERIES_OHM",
    "SURGE_OUTPUT_RESISTANCE_OHM",
    "SURGE_SERIES_RESISTANCE_OHM",
    "SURGE_SHUNT_RESISTANCE_OHM",
    "SURGE_TARGET_FRONT_CURRENT_S",
    "SURGE_TARGET_FRONT_VOLTAGE_S",
    "SURGE_TARGET_HALF_CURRENT_S",
    "SURGE_TARGET_HALF_VOLTAGE_S",
    "CurrentWaveform",
    "EftBurst",
    "EftFragment",
    "Gun",
    "GunFragment",
    "Surge",
    "SurgeFragment",
    "SurgeMetrics",
    "double_exponential_current_source",
    "double_exponential_current_waveform",
    "eft_burst_source",
    "surge_source",
]
