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
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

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


__all__ = [
    "DEFAULT_CAPACITANCE_F",
    "DEFAULT_DT_S",
    "DEFAULT_DURATION_S",
    "DEFAULT_RESISTANCE_OHM",
    "DEFAULT_SWITCH_RISE_S",
    "DEFAULT_SWITCH_ROFF_OHM",
    "DEFAULT_SWITCH_RON_OHM",
    "DEFAULT_SWITCH_VT_V",
    "DEFAULT_TIP_INDUCTANCE_H",
    "DEFAULT_V0_V",
    "ESD_FAST_DECAY_S",
    "ESD_FAST_RISE_S",
    "ESD_SLOW_DECAY_S",
    "ESD_SLOW_RISE_S",
    "ESD_SLOW_WEIGHT",
    "CurrentWaveform",
    "Gun",
    "GunFragment",
    "double_exponential_current_source",
    "double_exponential_current_waveform",
]
