"""Small, dependency-free helpers for emitting flat ngspice netlists.

This module only formats text; it never invokes ngspice.  Circuit assembly
(:mod:`openemc.spice.circuit`) and source/subcircuit builders use it to keep
number formatting and ``.control`` blocks consistent.

All numbers passed in are SI (volts, amperes, ohms, farads, henries, seconds,
hertz).  ngspice accepts ``1e-9``-style literals directly, so no unit suffixes
are emitted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import numpy as np


class NetlistError(ValueError):
    """Raised when a netlist fragment cannot be assembled."""


def fmt(value: float) -> str:
    """Format a finite number for a SPICE deck (scientific/decimal, no suffix)."""

    number = float(value)
    if not np.isfinite(number):
        raise NetlistError(f"non-finite value in netlist: {value!r}")
    return f"{number:.15g}"


def fmt_complex(real: float, imag: float) -> str:
    """Format a complex response point as ngspice ``(freq, real, imag)``."""

    return f"({fmt(real)}, {fmt(imag)})"


def element(kind: str, name: str, nodes: Sequence[str], *values: float | str) -> str:
    """Return one element line: ``<kind><name> <nodes...> <values...>``.

    ``kind`` is a single SPICE device letter (``R``, ``C``, ``L``, ``V``, ``E``,
    ``G``, ``F``, ``S``, ``B`` ...).  ``name`` is the unique instance suffix.
    """

    if not kind or kind[0].isalpha() is False:
        raise NetlistError(f"invalid device letter {kind!r}")
    if not name:
        raise NetlistError("element name must not be empty")
    node_text = " ".join(str(node) for node in nodes)
    value_text = " ".join(
        fmt(value) if isinstance(value, (int, float, np.integer, np.floating)) else str(value)
        for value in values
    )
    return f"{kind}{name} {node_text} {value_text}".rstrip()


def subcircuit(
    name: str,
    pins: Sequence[str],
    body_lines: Iterable[str],
    *,
    comment: str | None = None,
) -> str:
    """Wrap *body_lines* in a ``.SUBCKT``/``.ENDS`` pair."""

    if not name:
        raise NetlistError("subcircuit name must not be empty")
    if not pins:
        raise NetlistError("subcircuit needs at least one pin")
    lines: list[str] = []
    if comment:
        lines.extend(f"* {part}" for part in comment.splitlines())
    lines.append(f".SUBCKT {name} {' '.join(pins)}")
    lines.extend(f"+ {line}" if line.lstrip().startswith("+") else line for line in body_lines)
    lines.append(f".ENDS {name}")
    return "\n".join(lines)


def control_block(commands: Iterable[str], *, indent: str = "  ") -> str:
    """Return a ``.control`` block executing *commands* in batch mode."""

    lines = [".control"]
    lines.extend(f"{indent}{command}" for command in commands if command.strip())
    lines.append(".endc")
    return "\n".join(lines)


def deck(
    *,
    title: str,
    body_lines: Iterable[str] = (),
    includes: Iterable[str | None] = (),
    analyses: Iterable[str] = (),
    controls: Iterable[str] = (),
    options: Mapping[str, Any] | None = None,
) -> str:
    """Assemble a complete, flat ngspice deck.

    Parameters
    ----------
    title:
        First line of the deck (prefixed with ``*``).
    body_lines:
        Element/subcircuit lines.
    includes:
        ``.include`` targets; ``None`` entries are ignored.
    analyses:
        Analysis directives such as ``tran 20p 150n uic``.
    controls:
        Commands for a trailing ``.control`` block (e.g. ``write``).
    options:
        ``.options name=value`` entries.
    """

    lines: list[str] = [f"* {title}"]
    for include in includes:
        if include:
            lines.append(f'.include "{include}"')
    if options:
        option_text = " ".join(f"{key}={fmt(value)}" if isinstance(value, (int, float)) else f"{key}={value}"
                               for key, value in options.items())
        lines.append(f".options {option_text}")
    lines.extend(body_lines)
    lines.extend(analyses)
    if controls:
        lines.append(control_block(controls))
    lines.append(".end")
    return "\n".join(lines) + "\n"


def raw_vector_name(node: str) -> str:
    """Return the ngspice vector name for a node voltage (``v(<node>)``)."""

    name = node.strip()
    if not name:
        raise NetlistError("node name must not be empty")
    if name.startswith(("v(", "i(")) or name == "time":
        return name
    return f"v({name})"


__all__ = [
    "NetlistError",
    "control_block",
    "deck",
    "element",
    "fmt",
    "fmt_complex",
    "raw_vector_name",
    "subcircuit",
]
