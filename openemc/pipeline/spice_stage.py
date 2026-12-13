"""ESD SPICE stage: 2-port FDTD data -> board model -> gun transient.

This module is the pipeline glue between the EM and circuit domains.  It is
the only place that turns :class:`openemc.em.results.EmResult` objects into an
:class:`openemc.spice.spice_result.SpiceResult`: the frequency-domain board
data crosses the package boundary as an :class:`skrf.Network` / Touchstone
file, exactly as the standalone M2 tests assemble the chain.

Scenario options (``Scenario.spice``) are human-friendly: ``voltage_kv``
(kilovolts), ``capacitance_pf`` (picofarads), ``resistance_ohm`` (ohms) and
``inductance_nh`` (nanohenries).  They map onto :class:`openemc.spice.Gun`
defaults; absent keys keep the IEC 61000-4-2 values (4 kV, 150 pF, 330 ohm,
150 nH).  ``components`` is the M3 user overlay (see
:mod:`openemc.spice.components`); ``fit_weighted`` opts into reliability-
weighted vector fitting (see :mod:`openemc.spice.subckt`).  Unknown keys are
ignored with a warning.  All quantities handed to the SPICE API are SI
(volts, farads, ohms, henries, seconds).
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from openemc.analysis.metrics import peak_amplitude
from openemc.spice import (
    EsdDeckOptions,
    Gun,
    SpiceResult,
    as_network,
    build_board_subcircuit,
    build_esd_deck,
    build_overlay,
    detect_fit_artifact,
    parse_components,
    probe_waveform,
)
from openemc.spice.components import Component

#: Default IEC 61000-4-2 precharge when the scenario does not override it, kV.
DEFAULT_VOLTAGE_KV = 4.0

#: Recognised ``Scenario.spice`` keys; the suffix names the input unit.
#: ``components`` is the M3 user component overlay (see
#: :mod:`openemc.spice.components`).
SPICE_OPTION_KEYS = (
    "voltage_kv",
    "capacitance_pf",
    "resistance_ohm",
    "inductance_nh",
    "components",
    "fit_weighted",
)

#: Default probe node inside the generated ESD deck.
DEFAULT_PROBE_NODE = "prb"


@dataclass(frozen=True)
class SpiceStageResult:
    """Textual and binary artifacts produced by one ESD SPICE stage.

    Attributes
    ----------
    result:
        Parsed ngspice waveforms (seconds, volts, amperes).
    gun:
        The physical ESD gun used for the deck.
    gun_metadata:
        JSON-friendly provenance of the gun parameters (SI units).
    deck_text:
        Complete flat ngspice deck that was executed.
    subcircuit_text:
        Vector-fitted board subcircuit embedded in the deck.
    subcircuit_metadata:
        Fit provenance (errors, pole counts, warnings) without model objects.
    touchstone_text:
        Serialized 2-port Touchstone data the subcircuit was fitted from.
    touchstone_path:
        On-disk ``.s2p`` file inside :attr:`directory`.
    directory:
        Scratch directory holding the deck, raw file and subcircuit.
    metadata:
        Combined JSON-friendly provenance (gun + subcircuit fit).
    """

    result: SpiceResult
    gun: Gun
    gun_metadata: dict[str, Any]
    deck_text: str
    subcircuit_text: str
    subcircuit_metadata: dict[str, Any]
    touchstone_text: str
    touchstone_path: Path
    directory: Path
    metadata: dict[str, Any] = field(default_factory=dict)
    components: tuple[Component, ...] = ()


def gun_from_options(options: Mapping[str, Any] | None) -> tuple[Gun, dict[str, Any]]:
    """Build an IEC 61000-4-2 :class:`Gun` from scenario options.

    Parameters
    ----------
    options:
        ``Scenario.spice`` mapping.  Recognised keys are
        ``voltage_kv``, ``capacitance_pf``, ``resistance_ohm`` and
        ``inductance_nh``; missing keys use the spice API defaults.

    Returns
    -------
    (gun, metadata)
        The gun and a JSON-friendly record of the effective SI values
        (volts, farads, ohms, henries) plus any ignored keys.

    Raises
    ------
    ValueError
        When a recognised option is not numeric or violates the gun model.
    """

    raw = dict(options or {})
    unknown = sorted(set(raw) - set(SPICE_OPTION_KEYS))
    if unknown:
        warnings.warn(
            f"ignoring unknown SPICE option(s) {unknown}; "
            f"supported: {list(SPICE_OPTION_KEYS)}",
            UserWarning,
            stacklevel=2,
        )

    def number(key: str, default: float) -> float:
        value = raw.get(key, default)
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"SPICE option {key!r} must be numeric, got {value!r}") from exc

    kwargs: dict[str, Any] = {"v0_v": number("voltage_kv", DEFAULT_VOLTAGE_KV) * 1e3}
    if "capacitance_pf" in raw:
        kwargs["capacitance_f"] = number("capacitance_pf", 150.0) * 1e-12
    if "resistance_ohm" in raw:
        kwargs["resistance_ohm"] = number("resistance_ohm", 330.0)
    if "inductance_nh" in raw:
        kwargs["inductance_h"] = number("inductance_nh", 150.0) * 1e-9

    gun = Gun(**kwargs)
    metadata = {
        "voltage_v": float(gun.v0_v),
        "capacitance_f": float(gun.capacitance_f),
        "resistance_ohm": float(gun.resistance_ohm),
        "inductance_h": float(gun.inductance_h),
        "ignored_keys": unknown,
    }
    return gun, metadata


def bounce_metrics(
    result: SpiceResult,
    *,
    gun_voltage_v: float,
    node: str = DEFAULT_PROBE_NODE,
    raw_probe: tuple[Any, Any] | None = None,
    pulse_window_s: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Return ground-bounce metrics from a transient :class:`SpiceResult`.

    The **headline** bounce is the most negative probe voltage in the first
    pulse.  When :func:`openemc.spice.detect_fit_artifact` flags a late-time
    excursion that the raw FDTD waveform does not support, the headline is
    taken from the artifact-excluded first-pulse window and the global
    (artifact-affected) extremum is reported separately under
    ``spice_bounce_raw_global_v``.  Without an artifact the headline is the
    ordinary global trough/crest, so existing behaviour is unchanged.

    Parameters
    ----------
    result:
        Parsed ngspice transient.
    gun_voltage_v:
        IEC 61000-4-2 precharge for provenance.
    node:
        Probe node (default ``prb``).
    raw_probe:
        Optional ``(time_s, voltage_v)`` from the raw forward FDTD probe; used
        to check that a late feature is supported by the raw waveform.  The
        first-pulse window itself defaults to 2 ns (override with
        *pulse_window_s*).
    pulse_window_s:
        Optional explicit first-pulse window.
    """

    time_s, voltage_v = probe_waveform(result, node)
    time = np.asarray(time_s, dtype=float).reshape(-1)
    values = np.asarray(voltage_v, dtype=float).reshape(-1)
    if time.size < 2 or values.size != time.size:
        raise ValueError("SPICE probe waveform needs at least two matching samples")
    if not np.all(np.isfinite(time)) or not np.all(np.isfinite(values)):
        raise ValueError("SPICE probe waveform contains non-finite samples")

    raw_time = raw_voltage = None
    if raw_probe is not None:
        raw_time = np.asarray(raw_probe[0], dtype=float).reshape(-1)
        raw_voltage = np.asarray(raw_probe[1], dtype=float).reshape(-1)
    report = detect_fit_artifact(
        time,
        values,
        raw_time_s=raw_time,
        raw_voltage_v=raw_voltage,
        pulse_window_s=pulse_window_s,
    )

    trough = int(np.argmin(values))
    crest = int(np.argmax(values))
    if report.flagged:
        bounce = report.pulse_min_v
        bounce_time = report.pulse_min_time_s
        rebound = report.pulse_max_v
        rebound_time = report.pulse_max_time_s
    else:
        bounce = float(values[trough])
        bounce_time = float(time[trough])
        rebound = float(values[crest])
        rebound_time = float(time[crest])

    return {
        "bounce_peak_v": float(bounce),
        "bounce_peak_time_s": float(bounce_time),
        "rebound_v": float(rebound),
        "rebound_time_s": float(rebound_time),
        "gun_voltage_v": float(gun_voltage_v),
        "spice_probe_peak_v": peak_amplitude(values),
        "spice_duration_s": float(time[-1] - time[0]),
        "pulse_window_s": [float(report.pulse_window_s[0]), float(report.pulse_window_s[1])],
        "spice_bounce_pulse_v": float(report.pulse_min_v),
        "spice_bounce_pulse_time_s": float(report.pulse_min_time_s),
        "spice_bounce_raw_global_v": float(report.global_min_v),
        "spice_bounce_raw_global_time_s": float(report.global_min_time_s),
        "fit_artifact": report.as_metadata(),
    }


def _safe_name(name: str) -> str:
    """Return a filesystem-safe stem for a board name."""

    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    return cleaned.strip("._") or "board"


def _public_subcircuit_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Drop the fitted model objects, keeping JSON-friendly provenance."""

    return {
        key: value
        for key, value in metadata.items()
        if key not in ("z11_model", "z21_model", "probe_models")
    }


def run_esd_stage(
    em_results: Sequence[Any],
    spice_options: Mapping[str, Any] | None = None,
    *,
    runner: Any,
    out_dir: str | Path,
    fmax_hz: float | None = None,
    board_name: str = "board",
    title: str | None = None,
) -> SpiceStageResult:
    """Build and run the M2 ESD chain for one combined 2-port board.

    Parameters
    ----------
    em_results:
        Two one-excitation ``EmResult``-like objects (port 1 driven, then
        port 2 driven).  They are merged into one 2-port network by
        :func:`openemc.spice.as_network`.
    spice_options:
        ``Scenario.spice`` gun options (see :func:`gun_from_options`).
    runner:
        An object with ``run(deck_text, out_dir) -> SpiceResult`` (normally
        :class:`openemc.spice.runner.Runner`).
    out_dir:
        Scratch directory for the deck, subcircuit, Touchstone file and raw
        output.  Created when missing.
    fmax_hz:
        Highest frequency used for the vector fit in hertz; ``None`` uses the
        network maximum.
    board_name:
        Stem used for the ``.s2p`` artifact.
    title:
        Optional deck title.

    Returns
    -------
    SpiceStageResult
        The parsed waveforms plus every textual artifact.
    """

    directory = Path(out_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    gun, gun_metadata = gun_from_options(spice_options)
    component_warnings: list[str] = []
    components = parse_components(
        (spice_options or {}).get("components"), warnings=component_warnings
    )
    if component_warnings:
        warnings.warn("; ".join(component_warnings), UserWarning, stacklevel=2)

    network = as_network(tuple(em_results))
    touchstone_path = directory / f"{_safe_name(board_name)}.s2p"
    network.write_touchstone(str(touchstone_path))
    touchstone_text = touchstone_path.read_text(encoding="utf-8")

    subcircuit_text, subcircuit_metadata = build_board_subcircuit(
        network,
        fmax=fmax_hz,
        out_dir=directory,
        weighted=bool((spice_options or {}).get("fit_weighted", False)),
    )
    deck_options = EsdDeckOptions(v0_v=gun.v0_v)
    deck_text = build_esd_deck(
        subcircuit_text,
        gun=gun,
        options=deck_options,
        components=components,
        title=title,
    )
    result = runner.run(deck_text, directory)

    overlay = build_overlay(
        components,
        inj_node=deck_options.inj_node,
        ref_node=deck_options.ref_node,
        probe_node=deck_options.probe_node,
    )
    public_fit = _public_subcircuit_metadata(subcircuit_metadata)
    component_metadata = {
        "count": len(components),
        "items": [component.as_metadata() for component in components],
        "deck_lines": list(overlay.lines),
        "board_nodes": {
            "injection": overlay.inj_board_node,
            "probe": overlay.probe_board_node,
        },
        "warnings": component_warnings,
    }
    metadata = {
        "gun": gun_metadata,
        "subcircuit": public_fit,
        "components": component_metadata,
    }
    return SpiceStageResult(
        result=result,
        gun=gun,
        gun_metadata=gun_metadata,
        deck_text=deck_text,
        subcircuit_text=subcircuit_text,
        subcircuit_metadata=public_fit,
        touchstone_text=touchstone_text,
        touchstone_path=touchstone_path,
        directory=directory,
        metadata=metadata,
        components=tuple(components),
    )


def run_multi_probe_stage(
    em_result: Any,
    spice_options: Mapping[str, Any] | None = None,
    *,
    runner: Any,
    out_dir: str | Path,
    fmax_hz: float | None = None,
    board_name: str = "board",
    title: str | None = None,
) -> SpiceStageResult:
    """Build one multi-observation deck and run the ESD gun through ngspice.

    The input is a **single forward** ``EmResult``-like object: one excitation
    port and N observation ports recorded in the same FDTD run.  The board
    subcircuit fits ``Z11`` once and one transfer per probe, then exposes N
    probe output pairs.  The reverse excitation and ``Z22`` are deliberately
    not required (documented ideal-sense-probe limitation); the response map is
    the forward transfer from the strike current to each probe.

    Returns a :class:`SpiceStageResult` whose metadata carries the per-probe
    node mapping under ``metadata["multi_probe"]["probe_nodes"]``.
    """

    directory = Path(out_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    gun, gun_metadata = gun_from_options(spice_options)
    component_warnings: list[str] = []
    components = parse_components(
        (spice_options or {}).get("components"), warnings=component_warnings
    )
    if component_warnings:
        warnings.warn("; ".join(component_warnings), UserWarning, stacklevel=2)

    subcircuit_text, subcircuit_metadata = build_board_subcircuit(
        em_result,
        fmax=fmax_hz,
        out_dir=directory,
        weighted=bool((spice_options or {}).get("fit_weighted", False)),
        multi_probe=True,
    )
    ports = sorted(
        (
            port
            for port in getattr(em_result, "ports", ())
            if not getattr(port, "is_source", False)
        ),
        key=lambda port: int(port.number),
    )
    if not ports:
        raise ValueError("multi-observation SPICE stage needs at least one probe port")

    probe_nodes: dict[str, str] = {}
    probe_entries: list[dict[str, Any]] = []
    for port in ports:
        label = str(getattr(port, "name", None) or f"P{int(port.number)}")
        key = label
        if key in probe_nodes:
            key = f"{label}_{int(port.number)}"
        node = f"prb{int(port.number)}"
        probe_nodes[key] = node
        probe_entries.append(
            {
                "port": int(port.number),
                "name": label,
                "net": getattr(port, "net", None),
                "node": node,
                "probe_key": key,
            }
        )

    deck_options = EsdDeckOptions(v0_v=gun.v0_v)
    deck_text = build_esd_deck(
        subcircuit_text,
        gun=gun,
        options=deck_options,
        components=components,
        title=title,
        probe_nodes=probe_nodes,
    )
    result = runner.run(deck_text, directory)

    count = 1 + len(probe_nodes)
    touchstone_path = directory / f"{_safe_name(board_name)}.s{count}p"
    try:
        em_result.to_touchstone(touchstone_path)
        touchstone_text = touchstone_path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - the Touchstone is provenance only
        touchstone_text = (
            f"# forward-only multi-observation result; Touchstone export skipped: {exc}\n"
        )
        touchstone_path.write_text(touchstone_text, encoding="utf-8")

    overlay = build_overlay(
        components,
        inj_node=deck_options.inj_node,
        ref_node=deck_options.ref_node,
        probe_node=deck_options.probe_node,
        probe_nodes=probe_nodes,
    )
    public_fit = _public_subcircuit_metadata(subcircuit_metadata)
    component_metadata = {
        "count": len(components),
        "items": [component.as_metadata() for component in components],
        "deck_lines": list(overlay.lines),
        "board_nodes": {
            "injection": overlay.inj_board_node,
            "probes": {name: node for name, node in overlay.probe_board_nodes},
        },
        "warnings": component_warnings,
    }
    metadata = {
        "gun": gun_metadata,
        "subcircuit": public_fit,
        "components": component_metadata,
        "multi_probe": {
            "probe_count": len(probe_nodes),
            "fdtd_runs": 1,
            "formulation": "forward-only Z11 + Zk1",
            "probe_nodes": probe_entries,
        },
    }
    return SpiceStageResult(
        result=result,
        gun=gun,
        gun_metadata=gun_metadata,
        deck_text=deck_text,
        subcircuit_text=subcircuit_text,
        subcircuit_metadata=public_fit,
        touchstone_text=touchstone_text,
        touchstone_path=touchstone_path,
        directory=directory,
        metadata=metadata,
        components=tuple(components),
    )


__all__ = [
    "DEFAULT_PROBE_NODE",
    "DEFAULT_VOLTAGE_KV",
    "SPICE_OPTION_KEYS",
    "SpiceStageResult",
    "bounce_metrics",
    "gun_from_options",
    "run_esd_stage",
    "run_multi_probe_stage",
]
