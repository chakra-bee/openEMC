"""Circuit-domain (ngspice) subpackage.

Owns ngspice invocation, board-subcircuit synthesis and ESD source models.
It must never import :mod:`openemc.em` directly; frequency-domain board data
crosses the boundary as a Touchstone file, an :class:`skrf.Network`, or plain
arrays (see :func:`openemc.spice.subckt.as_network`).

Public surface
--------------
Board model
    :func:`build_board_subcircuit`, :func:`fit_z_models`,
    :class:`RationalModel`, :func:`as_network`.
Sources
    :class:`Gun`, :func:`double_exponential_current_source`.
Deck assembly
    :func:`build_esd_deck`, :func:`build_short_circuit_deck`,
    :func:`build_current_source_deck`, :class:`EsdDeckOptions`.
Execution
    :class:`Runner`, :class:`SpiceResult`, :func:`parse_ascii_raw`.

The Efref checkpoint findings live in :mod:`openemc.spice.subckt`'s docstring.
"""

from __future__ import annotations

from .artifact import (
    DEFAULT_LATE_RATIO_THRESHOLD,
    DEFAULT_RAW_DECAY_FRACTION,
    DEFAULT_RAW_RATIO_MARGIN,
    ArtifactReport,
    detect_fit_artifact,
    raw_pulse_window,
)
from .circuit import (
    DEFAULT_PROBE_RESISTANCE_OHM,
    DEFAULT_TSTEP_S,
    DEFAULT_TSTOP_S,
    EsdDeckOptions,
    build_current_source_deck,
    build_esd_deck,
    build_short_circuit_deck,
    gun_current_waveform,
    probe_waveform,
)
from .components import (
    Component,
    OverlayDeck,
    build_overlay,
    parse_component_value,
    parse_components,
)
from .runner import (
    NgspiceNotFoundError,
    RawData,
    RawFormatError,
    Runner,
    SpiceError,
    SpiceResult,
    SpiceRunError,
    SpiceTimeoutError,
    parse_ascii_raw,
    parse_ascii_raw_text,
    write_ascii_raw,
)
from .sources import (
    CurrentWaveform,
    Gun,
    GunFragment,
    double_exponential_current_source,
    double_exponential_current_waveform,
)
from .subckt import (
    BOARD_PINS,
    BOARD_SUBCKT_NAME,
    DEFAULT_DC_FLOOR_RATIO,
    DEFAULT_REFERENCE_OHM,
    DEFAULT_WEIGHT_EXPONENT,
    DEFAULT_WEIGHT_FLOOR,
    BoardModelError,
    EfrefUnsupportedError,
    RationalModel,
    as_network,
    build_board_subcircuit,
    fit_z_models,
    state_space_subcircuit,
)

__all__ = [
    "BOARD_PINS",
    "BOARD_SUBCKT_NAME",
    "DEFAULT_DC_FLOOR_RATIO",
    "DEFAULT_LATE_RATIO_THRESHOLD",
    "DEFAULT_PROBE_RESISTANCE_OHM",
    "DEFAULT_RAW_DECAY_FRACTION",
    "DEFAULT_RAW_RATIO_MARGIN",
    "DEFAULT_REFERENCE_OHM",
    "DEFAULT_TSTEP_S",
    "DEFAULT_TSTOP_S",
    "DEFAULT_WEIGHT_EXPONENT",
    "DEFAULT_WEIGHT_FLOOR",
    "ArtifactReport",
    "BoardModelError",
    "Component",
    "CurrentWaveform",
    "EfrefUnsupportedError",
    "EsdDeckOptions",
    "Gun",
    "GunFragment",
    "NgspiceNotFoundError",
    "OverlayDeck",
    "RationalModel",
    "RawData",
    "RawFormatError",
    "Runner",
    "SpiceError",
    "SpiceResult",
    "SpiceRunError",
    "SpiceTimeoutError",
    "as_network",
    "build_board_subcircuit",
    "build_current_source_deck",
    "build_esd_deck",
    "build_overlay",
    "build_short_circuit_deck",
    "detect_fit_artifact",
    "double_exponential_current_source",
    "double_exponential_current_waveform",
    "fit_z_models",
    "gun_current_waveform",
    "parse_ascii_raw",
    "parse_ascii_raw_text",
    "parse_component_value",
    "parse_components",
    "probe_waveform",
    "raw_pulse_window",
    "state_space_subcircuit",
    "write_ascii_raw",
]
