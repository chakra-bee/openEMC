"""Assemble complete M2 ESD decks: board subcircuit + gun + probe + ngspice control.

The generated deck is flat and self-contained (the board subcircuit text is
embedded, not included from a file).  A fine transient step near ``t = 0`` is
used because the IEC edge is sub-nanosecond; ``uic`` is essential so the gun
capacitor's precharge is not replaced by a DC operating point.

Units are SI throughout: seconds, volts, amperes, ohms, farads, henries.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from .components import Component, build_overlay
from .netlist_writer import deck as _deck
from .netlist_writer import fmt
from .runner import SpiceResult
from .sources import EftBurst, Gun, Surge, double_exponential_current_source
from .subckt import BOARD_SUBCKT_NAME

#: Default transient stop time for the M2 ESD run, in seconds.
DEFAULT_TSTOP_S = 150e-9

#: Default transient step for the M2 ESD run, in seconds.
DEFAULT_TSTEP_S = 20e-12

#: Default transient span for an IEC 61000-4-5 surge run, in seconds.
DEFAULT_SURGE_TSTOP_S = 300e-6

#: Default transient step for an IEC 61000-4-5 surge run, in seconds.
DEFAULT_SURGE_TSTEP_S = 5e-9

#: Default transient step for an IEC 61000-4-4 EFT run, in seconds.
DEFAULT_EFT_TSTEP_S = 1e-9

#: Default high-impedance probe resistor, in ohms.
DEFAULT_PROBE_RESISTANCE_OHM = 1e12


@dataclass(frozen=True)
class EsdDeckOptions:
    """Knobs for the M2 ESD transient deck.

    Attributes
    ----------
    v0_v:
        Default gun precharge when :func:`build_esd_deck` constructs a gun.
    tstop_s, tstep_s:
        Transient span/step in seconds.  20 ps over 150 ns resolves the
        sub-nanosecond edge and the ~50 ns tail.
    inj_node, ref_node, probe_node:
        Top-level node names.  ``ref_node`` is normally global ``0``.
    probe_resistance_ohm:
        High-impedance probe load in ohms (a DC path for the floating probe).
    raw_filename:
        ASCII raw file written by the ``.control`` block.
    method:
        ngspice integration method (``"trap"`` or ``"gear"``).
    reltol, abstol, vntol, chgtol, gmin, trtol:
        ngspice tolerance/option values.  Tighter than the defaults so
        millivolt-level ground bounce is not lost.
    save_current:
        Save the gun current vector in the raw file (needed by the M2 check).
    extra_options:
        Additional ``.options`` entries.
    """

    v0_v: float = 4000.0
    tstop_s: float = DEFAULT_TSTOP_S
    tstep_s: float = DEFAULT_TSTEP_S
    inj_node: str = "inj"
    ref_node: str = "0"
    probe_node: str = "prb"
    probe_resistance_ohm: float = DEFAULT_PROBE_RESISTANCE_OHM
    raw_filename: str = "probe.vraw"
    method: str = "trap"
    reltol: float = 1e-5
    abstol: float = 1e-12
    vntol: float = 1e-9
    chgtol: float = 1e-15
    gmin: float = 1e-12
    trtol: float = 1.0
    save_current: bool = True
    extra_options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.v0_v <= 0.0:
            raise ValueError("v0_v must be positive")
        if self.tstop_s <= 0.0 or self.tstep_s <= 0.0:
            raise ValueError("tstop_s and tstep_s must be positive")
        if self.tstep_s > self.tstop_s:
            raise ValueError("tstep_s must not exceed tstop_s")
        if self.probe_resistance_ohm <= 0.0:
            raise ValueError("probe_resistance_ohm must be positive")
        if self.method not in ("trap", "gear"):
            raise ValueError("method must be 'trap' or 'gear'")
        for name in (
            "inj_node",
            "ref_node",
            "probe_node",
            "raw_filename",
        ):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")

    def options_line(self) -> dict[str, Any]:
        """Return the ``.options`` mapping used by the deck writer."""

        options: dict[str, Any] = {
            "reltol": self.reltol,
            "abstol": self.abstol,
            "vntol": self.vntol,
            "chgtol": self.chgtol,
            "gmin": self.gmin,
            "trtol": self.trtol,
            "method": self.method,
        }
        options.update(dict(self.extra_options))
        return options


def _subcircuit_pins(text: str) -> list[str]:
    """Return the pin list of the first ``.SUBCKT`` in *text*."""

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith(".SUBCKT"):
            parts = stripped.split()
            return parts[2:]
    return []


def _subcircuit_name(text: str) -> str:
    """Return the first ``.SUBCKT`` name in *text*."""

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith(".SUBCKT"):
            parts = stripped.split()
            if len(parts) >= 2:
                return parts[1]
    return BOARD_SUBCKT_NAME


def _body_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def build_esd_deck(
    board_subcircuit_text: str,
    *,
    gun: Gun | None = None,
    options: EsdDeckOptions | None = None,
    components: Sequence[Component] | None = None,
    title: str | None = None,
    source: str = "esd_gun",
    source_params: Mapping[str, Any] | None = None,
    tstop_s: float | None = None,
    tstep_s: float | None = None,
    probe_nodes: Mapping[str, str] | None = None,
) -> str:
    """Return a complete source + board + probe + ``.tran`` deck.

    The board subcircuit must expose ``inj ref prb pref`` (the output of
    :func:`openemc.spice.subckt.build_board_subcircuit`).  The probe is left
    open apart from a 1e12 ohm DC path; its voltage is written to
    ``<raw_filename>`` as ``v(prb)``.

    *probe_nodes* selects the multi-observation path: a mapping of probe names
    to top-level measurement nodes, connected positionally to the subcircuit's
    probe pin pairs.  ``None`` (default) keeps the historical single-probe
    deck byte-for-byte unchanged.

    *components* is an optional validated overlay (see
    :mod:`openemc.spice.components`).  Shunt elements attach at the board-side
    port node, series elements are inserted between the source/measurement
    node and the board port.  With no components and the default source the
    emitted deck is byte-for-byte the M2 deck.

    *source* selects the disturbance: ``"esd_gun"`` (default),
    ``"surge"`` (IEC 61000-4-5) or ``"eft"`` (IEC 61000-4-4).  The source's
    constructor keywords are passed as *source_params*, e.g.
    ``source="surge", source_params={"level_kv": 2.0}``.  When *options* is
    omitted the surge/EFT paths choose a source-appropriate transient span;
    *tstop_s* and *tstep_s* override the final span without mutating *options*.
    """

    if source not in ("esd_gun", "surge", "eft"):
        raise ValueError("source must be 'esd_gun', 'surge' or 'eft'")
    if source != "esd_gun" and gun is not None:
        raise ValueError("gun= is only valid for source='esd_gun'")
    options_given = options is not None
    params = dict(source_params or {})
    board_name = _subcircuit_name(board_subcircuit_text)

    if source == "esd_gun":
        options = options or EsdDeckOptions()
        gun = gun or Gun(v0_v=options.v0_v)
        fragment = gun.netlist(options.inj_node, options.ref_node)
        source_comment = "* --- gun and measurement ---"
        header = title or (
            f"openEMC M2 ESD: {gun.v0_v:.0f} V IEC 61000-4-2 into {board_name}"
        )
    elif source == "surge":
        surge = Surge(**params)
        if not options_given:
            options = EsdDeckOptions(
                tstop_s=DEFAULT_SURGE_TSTOP_S,
                tstep_s=DEFAULT_SURGE_TSTEP_S,
            )
        fragment = surge.netlist(options.inj_node, options.ref_node)
        source_comment = "* --- IEC 61000-4-5 surge generator and measurement ---"
        header = title or (
            f"openEMC IEC 61000-4-5 surge: {surge.level_kv:g} kV "
            f"{surge.coupling} into {board_name}"
        )
    else:
        burst = EftBurst(**params)
        if not options_given:
            options = EsdDeckOptions(
                tstop_s=burst.burst_duration_s + 1e-6,
                tstep_s=DEFAULT_EFT_TSTEP_S,
            )
        fragment = burst.netlist(options.inj_node, options.ref_node)
        source_comment = "* --- IEC 61000-4-4 EFT burst and measurement ---"
        header = title or (
            f"openEMC IEC 61000-4-4 EFT: {burst.level_kv:g} kV, "
            f"{burst.rep_rate_khz:g} kHz, {burst.pulse_count} pulses "
            f"into {board_name}"
        )

    assert options is not None
    if tstop_s is not None or tstep_s is not None:
        options = replace(
            options,
            tstop_s=options.tstop_s if tstop_s is None else tstop_s,
            tstep_s=options.tstep_s if tstep_s is None else tstep_s,
        )

    overlay = build_overlay(
        list(components or ()),
        inj_node=options.inj_node,
        ref_node=options.ref_node,
        probe_node=options.probe_node,
        probe_nodes=probe_nodes,
    )

    body: list[str] = [f"* --- board subcircuit ({board_name}) ---"]
    body.extend(_body_lines(board_subcircuit_text))
    body.append(source_comment)
    body.extend(_body_lines(fragment.text))
    if overlay.lines:
        body.append("* --- user component overlay ---")
        body.extend(overlay.lines)
    if probe_nodes is None:
        body.append(
            f"Xboard {overlay.inj_board_node} {options.ref_node} "
            f"{overlay.probe_board_node} {options.ref_node} {board_name}"
        )
        body.append(
            f"Rprobe {options.probe_node} {options.ref_node} "
            f"{fmt(options.probe_resistance_ohm)}"
        )
        probe_measurement_nodes = [options.probe_node]
    else:
        if not probe_nodes:
            raise ValueError("probe_nodes must not be empty")
        pins = _subcircuit_pins(board_subcircuit_text)
        expected = 2 + 2 * len(probe_nodes)
        if len(pins) != expected:
            raise ValueError(
                f"board subcircuit exposes {len(pins)} pins, but {len(probe_nodes)} "
                f"probe node(s) need {expected}"
            )
        board_nodes = dict(overlay.probe_board_nodes)
        connections: list[str] = []
        for name in probe_nodes:
            if name not in board_nodes:
                raise ValueError(f"overlay did not map probe {name!r} to a board node")
            connections.append(f"{board_nodes[name]} {options.ref_node}")
        body.append(
            f"Xboard {overlay.inj_board_node} {options.ref_node} "
            + " ".join(connections)
            + f" {board_name}"
        )
        probe_measurement_nodes = list(probe_nodes.values())
        for index, node in enumerate(probe_measurement_nodes, start=1):
            body.append(
                f"Rprobe{index} {node} {options.ref_node} "
                f"{fmt(options.probe_resistance_ohm)}"
            )

    vectors = [f"v({node})" for node in probe_measurement_nodes]
    vectors.append(f"v({options.inj_node})")
    # Save the board-side overlay nodes too when a series element inserted one
    # (identity with no overlay, so the default deck is byte-identical).
    board_side_nodes = [overlay.inj_board_node]
    if probe_nodes is None:
        board_side_nodes.append(overlay.probe_board_node)
    else:
        board_side_nodes.extend(node for _name, node in overlay.probe_board_nodes)
    for node in board_side_nodes:
        candidate = f"v({node})"
        if candidate not in vectors:
            vectors.append(candidate)
    vectors.extend(overlay.save_vectors)
    if options.save_current:
        vectors.append(fragment.current_vector)
    # `.save` is required for per-timestep semiconductor branch currents
    # (`@d... [id]`); without it ngspice only records the first sample.  Emit it
    # only for a TVS overlay, so the no-overlay deck stays byte-identical.
    if overlay.save_vectors:
        body.append(".save " + " ".join(vectors))
    controls = [
        "set filetype=ascii",
        "run",
        f"write {options.raw_filename} " + " ".join(vectors),
    ]
    return _deck(
        title=header,
        body_lines=body,
        analyses=[f".tran {fmt(options.tstep_s)} {fmt(options.tstop_s)} uic"],
        controls=controls,
        options=options.options_line(),
    )


def build_source_load_deck(
    fragment: Any,
    *,
    options: EsdDeckOptions | None = None,
    load_resistance_ohm: float = 1e12,
    title: str | None = None,
) -> str:
    """Return a source fragment plus a resistive load for waveform validation.

    ``load_resistance_ohm=0`` is realised as 1 nOhm (an ideal short for
    ngspice); the source's own current-sense vector records the load current.
    """

    options = options or EsdDeckOptions()
    if load_resistance_ohm < 0.0:
        raise ValueError("load_resistance_ohm must be non-negative")
    load = 1e-9 if load_resistance_ohm == 0.0 else load_resistance_ohm
    body = _body_lines(fragment.text)
    body.append(
        f"Rload {fragment.injection_node} {fragment.reference_node} {fmt(load)}"
    )
    controls = [
        "set filetype=ascii",
        "run",
        (
            f"write {options.raw_filename} v({fragment.injection_node}) "
            f"{fragment.current_vector}"
        ),
    ]
    kind = getattr(fragment, "metadata", {}).get("kind", "source")
    header = title or f"openEMC {kind} source load check"
    return _deck(
        title=header,
        body_lines=body,
        analyses=[f".tran {fmt(options.tstep_s)} {fmt(options.tstop_s)} uic"],
        controls=controls,
        options=options.options_line(),
    )


def build_short_circuit_deck(
    gun: Gun | None = None,
    *,
    options: EsdDeckOptions | None = None,
    title: str | None = None,
) -> str:
    """Return a gun-into-a-short deck for current-waveform validation."""

    options = options or EsdDeckOptions()
    gun = gun or Gun(v0_v=options.v0_v)
    fragment = gun.netlist(options.inj_node, options.ref_node)
    body = [f"* --- gun ({gun.v0_v:.0f} V) ---"]
    body.extend(_body_lines(fragment.text))
    body.append(f"Vshort {options.inj_node} {options.ref_node} 0")
    controls = [
        "set filetype=ascii",
        "run",
        f"write {options.raw_filename} {fragment.current_vector} v({options.inj_node})",
    ]
    header = title or f"openEMC ESD gun short-circuit check ({gun.v0_v:.0f} V)"
    return _deck(
        title=header,
        body_lines=body,
        analyses=[f".tran {fmt(options.tstep_s)} {fmt(options.tstop_s)} uic"],
        controls=controls,
        options=options.options_line(),
    )


def build_current_source_deck(
    board_subcircuit_text: str,
    *,
    options: EsdDeckOptions | None = None,
    peak_current_a: float = 30.0,
    title: str | None = None,
) -> str:
    """Return a comparison deck using the double-exponential current source.

    This ignores the board input impedance (the source current is prescribed),
    so it is a validation/comparison variant, not the M2 default.
    """

    options = options or EsdDeckOptions()
    board_name = _subcircuit_name(board_subcircuit_text)
    body = [f"* --- board subcircuit ({board_name}) ---"]
    body.extend(_body_lines(board_subcircuit_text))
    body.append(
        double_exponential_current_source(
            options.inj_node,
            options.ref_node,
            peak_current_a=peak_current_a,
        )
    )
    body.append(
        f"Xboard {options.inj_node} {options.ref_node} "
        f"{options.probe_node} {options.ref_node} {board_name}"
    )
    body.append(
        f"Rprobe {options.probe_node} {options.ref_node} "
        f"{fmt(options.probe_resistance_ohm)}"
    )
    controls = [
        "set filetype=ascii",
        "run",
        f"write {options.raw_filename} v({options.probe_node}) v({options.inj_node})",
    ]
    header = title or (
        f"openEMC M2 comparison: {peak_current_a:.0f} A double-exponential into {board_name}"
    )
    return _deck(
        title=header,
        body_lines=body,
        analyses=[f".tran {fmt(options.tstep_s)} {fmt(options.tstop_s)} uic"],
        controls=controls,
        options=options.options_line(),
    )


def probe_waveform(
    result: SpiceResult,
    node: str = "prb",
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(time_s, probe_voltage_v)`` from a transient :class:`SpiceResult`."""

    return result.time_s, result.voltage(node)


def gun_current_waveform(
    result: SpiceResult,
    gun: Gun,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(time_s, gun_current_a)`` using the gun's sense vector."""

    return result.time_s, result.vector(gun.netlist().current_vector)


__all__ = [
    "DEFAULT_EFT_TSTEP_S",
    "DEFAULT_PROBE_RESISTANCE_OHM",
    "DEFAULT_SURGE_TSTEP_S",
    "DEFAULT_SURGE_TSTOP_S",
    "DEFAULT_TSTEP_S",
    "DEFAULT_TSTOP_S",
    "EsdDeckOptions",
    "build_current_source_deck",
    "build_esd_deck",
    "build_short_circuit_deck",
    "build_source_load_deck",
    "gun_current_waveform",
    "probe_waveform",
]
