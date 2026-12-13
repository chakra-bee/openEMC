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
150 nH).  Unknown keys are ignored with a warning.  All quantities handed to
the SPICE API are SI (volts, farads, ohms, henries, seconds).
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
    probe_waveform,
)

#: Default IEC 61000-4-2 precharge when the scenario does not override it, kV.
DEFAULT_VOLTAGE_KV = 4.0

#: Recognised ``Scenario.spice`` keys; the suffix names the input unit.
SPICE_OPTION_KEYS = (
    "voltage_kv",
    "capacitance_pf",
    "resistance_ohm",
    "inductance_nh",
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
) -> dict[str, Any]:
    """Return ground-bounce metrics from a transient :class:`SpiceResult`.

    The bounce is the most negative probe voltage (trough) and the rebound is
    the largest positive voltage.  Times are seconds, voltages volts.
    """

    time_s, voltage_v = probe_waveform(result, node)
    time = np.asarray(time_s, dtype=float).reshape(-1)
    values = np.asarray(voltage_v, dtype=float).reshape(-1)
    if time.size < 2 or values.size != time.size:
        raise ValueError("SPICE probe waveform needs at least two matching samples")
    if not np.all(np.isfinite(time)) or not np.all(np.isfinite(values)):
        raise ValueError("SPICE probe waveform contains non-finite samples")

    trough = int(np.argmin(values))
    crest = int(np.argmax(values))
    return {
        "bounce_peak_v": float(values[trough]),
        "bounce_peak_time_s": float(time[trough]),
        "rebound_v": float(values[crest]),
        "rebound_time_s": float(time[crest]),
        "gun_voltage_v": float(gun_voltage_v),
        "spice_probe_peak_v": peak_amplitude(values),
        "spice_duration_s": float(time[-1] - time[0]),
    }


def _safe_name(name: str) -> str:
    """Return a filesystem-safe stem for a board name."""

    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    return cleaned.strip("._") or "board"


def _public_subcircuit_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Drop the fitted model objects, keeping JSON-friendly provenance."""

    return {key: value for key, value in metadata.items() if key not in ("z11_model", "z21_model")}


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

    network = as_network(tuple(em_results))
    touchstone_path = directory / f"{_safe_name(board_name)}.s2p"
    network.write_touchstone(str(touchstone_path))
    touchstone_text = touchstone_path.read_text(encoding="utf-8")

    subcircuit_text, subcircuit_metadata = build_board_subcircuit(
        network,
        fmax=fmax_hz,
        out_dir=directory,
    )
    deck_text = build_esd_deck(
        subcircuit_text,
        gun=gun,
        options=EsdDeckOptions(v0_v=gun.v0_v),
        title=title,
    )
    result = runner.run(deck_text, directory)

    public_fit = _public_subcircuit_metadata(subcircuit_metadata)
    metadata = {
        "gun": gun_metadata,
        "subcircuit": public_fit,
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
    )


__all__ = [
    "DEFAULT_PROBE_NODE",
    "DEFAULT_VOLTAGE_KV",
    "SPICE_OPTION_KEYS",
    "SpiceStageResult",
    "bounce_metrics",
    "gun_from_options",
    "run_esd_stage",
]
