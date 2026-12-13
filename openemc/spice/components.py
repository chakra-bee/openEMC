"""User component overlay for the ESD deck (M3).

The board model is a 2-port transfer impedance, so the physically meaningful
placements for a user-supplied component are **at the injection port** and
**at the probe port**:

* ``shunt`` -- connected from the port's signal node to the port reference
  conductor (e.g. a decoupling capacitor across the injection region, which is
  exactly what a local decap does to the plane impedance);
* ``series`` -- inserted in the signal path between the source/measurement and
  the board port (e.g. a series resistor or ferrite on the injection path).

The ``tvs`` kind is a nonlinear ESD clamp.  It is always a shunt from the port's
signal node to the reference conductor.  Its ``value`` is the reverse
breakdown/clamp voltage (volts); optional ``cap_pf`` (off-state capacitance in
picofarads) and ``esd_r_on`` (dynamic on-resistance in ohms) refine the model.
The clamp is emitted as an ngspice diode (``.model ... D(BV= IBV= RS= CJO=0)``)
with the cathode at the signal node, so it avalanches when the node rises above
+``BV`` and forward-clamps negative excursions (a single-clamp simplification;
see :func:`_tvs_lines`).  A separate capacitor carries the off-state parasitics.

Schema (JSON) inside ``Scenario.spice``::

    {
      "voltage_kv": 4.0,
      "components": [
        {"refdes": "C1", "kind": "cap", "value": "100n",
         "at": "injection", "config": "shunt", "net": "GND"},
        {"refdes": "R1", "kind": "res", "value": "4k7",
         "at": "injection", "config": "series"},
        {"refdes": "U15", "kind": "tvs", "value": "7.9V",
         "at": "injection", "config": "shunt", "cap_pf": 1.2,
         "esd_r_on": 0.9}
      ]
    }

Recognised keys per component: ``refdes`` (required), ``kind`` (``res`` /
``cap`` / ``ind`` / ``tvs``), ``value`` (required, SI-prefixed string or a
number in SI units), ``at`` (``injection`` / ``probe``), ``config`` (``shunt``
/ ``series``, default ``shunt``), the informational ``net``, and the ``tvs``
extras ``cap_pf`` / ``esd_r_on``.  Unknown keys are ignored with a warning,
matching the pipeline's existing option handling.

Values accept the usual engineering notation: ``100n``, ``1u``, ``4k7``,
``47``, ``1n5``, ``2.2uF``, ``330R``, ``4.7kΩ``, ``10mH``, and for a TVS a
voltage such as ``5V`` or ``7.9V``.  The parser returns SI units (farads,
ohms, henries, volts).  A unit suffix that contradicts the declared kind
raises :class:`ValueError`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Supported component kinds and their SPICE device letters.
COMPONENT_KINDS: dict[str, str] = {"res": "R", "cap": "C", "ind": "L", "tvs": "D"}

#: Accepted aliases for :data:`COMPONENT_KINDS`.
_KIND_ALIASES = {
    "res": "res",
    "r": "res",
    "resistor": "res",
    "cap": "cap",
    "c": "cap",
    "capacitor": "cap",
    "ind": "ind",
    "l": "ind",
    "inductor": "ind",
    "tvs": "tvs",
    "tvs_diode": "tvs",
    "tvsdiode": "tvs",
    "esd": "tvs",
}

#: Default TVS off-state capacitance in picofarads (USBLC6-class part).
DEFAULT_TVS_CAP_PF = 1.0

#: Default TVS dynamic on-resistance in ohms (USBLC6-class part).
DEFAULT_TVS_RS_OHM = 1.0

#: Default TVS breakdown test current in amperes (the datasheet ``VBR @ 1 mA``).
DEFAULT_TVS_IBV_A = 1e-3

#: Port locations a component can attach to.
COMPONENT_LOCATIONS = ("injection", "probe")

_LOCATION_ALIASES = {
    "injection": "injection",
    "inj": "injection",
    "source": "injection",
    "probe": "probe",
    "prb": "probe",
    "observation": "probe",
}

#: Shunt/series configuration.
COMPONENT_CONFIGS = ("shunt", "series")

#: Recognised component keys.
COMPONENT_KEYS = (
    "refdes",
    "kind",
    "value",
    "at",
    "at_probe",
    "config",
    "net",
    "cap_pf",
    "esd_r_on",
)

#: SPICE-style magnitude prefixes (case sensitive: ``m`` milli, ``M`` mega).
_PREFIXES: dict[str, float] = {
    "": 1.0,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "f": 1e-15,
}

_UNIT_DIMENSIONS: dict[str, str] = {
    "": "",
    "r": "res",
    "ohm": "res",
    "ohms": "res",
    "ω": "res",
    "f": "cap",
    "farad": "cap",
    "farads": "cap",
    "h": "ind",
    "henry": "ind",
    "henries": "ind",
    "v": "volt",
    "volt": "volt",
    "volts": "volt",
}

_VALUE_RE = re.compile(
    r"^\s*(?P<mantissa>[+-]?(?:\d+(?:\.\d*)?|\.\d+))"
    r"\s*(?P<prefix>[pnuµmkKMGTf]?)"
    r"\s*(?P<fraction>\d*)"
    r"\s*(?P<unit>[A-Za-zµμΩω]*)\s*$"
)


@dataclass(frozen=True)
class Component:
    """One validated user component in the overlay."""

    refdes: str
    kind: str
    value: float
    value_text: str
    at: str
    config: str
    net: str | None = None
    at_probe: str | None = None
    cap_pf: float | None = None
    esd_r_on: float | None = None

    @property
    def effective_cap_pf(self) -> float | None:
        """Off-state capacitance in picofarads (TVS only)."""

        if self.kind != "tvs":
            return None
        return self.cap_pf if self.cap_pf is not None else DEFAULT_TVS_CAP_PF

    @property
    def effective_esd_r_on(self) -> float | None:
        """Dynamic on-resistance in ohms (TVS only)."""

        if self.kind != "tvs":
            return None
        return self.esd_r_on if self.esd_r_on is not None else DEFAULT_TVS_RS_OHM

    def as_metadata(self) -> dict[str, Any]:
        """Return a JSON-friendly description (value in SI units)."""

        metadata: dict[str, Any] = {
            "refdes": self.refdes,
            "kind": self.kind,
            "value": float(self.value),
            "value_text": self.value_text,
            "at": self.at,
            "at_probe": self.at_probe,
            "config": self.config,
            "net": self.net,
        }
        if self.kind == "tvs":
            metadata["cap_pf"] = float(self.effective_cap_pf)
            metadata["esd_r_on"] = float(self.effective_esd_r_on)
        return metadata


@dataclass(frozen=True)
class OverlayDeck:
    """Netlist fragment and port-node mapping for one component overlay."""

    lines: tuple[str, ...]
    inj_board_node: str
    probe_board_node: str
    warnings: tuple[str, ...] = ()
    components: tuple[Component, ...] = ()
    save_vectors: tuple[str, ...] = ()
    #: ``(probe_name, board_node)`` pairs for a multi-probe overlay.  Empty for
    #: the historical single-probe path, where :attr:`probe_board_node` applies.
    probe_board_nodes: tuple[tuple[str, str], ...] = ()

    @property
    def empty(self) -> bool:
        return not self.components


def parse_component_value(text: Any, *, kind: str | None = None) -> float:
    """Parse an engineering value such as ``"4k7"`` or ``"100nF"`` to SI.

    Parameters
    ----------
    text:
        Value string.  A plain ``int``/``float`` is interpreted as already
        being in SI units.
    kind:
        Optional component kind (``res``/``cap``/``ind``) used to validate an
        explicit unit suffix.

    Returns
    -------
    float
        The value in SI units (ohms, farads or henries).

    Raises
    ------
    ValueError
        When the string cannot be parsed, is not positive, or carries a unit
        suffix that contradicts *kind*.
    """

    if isinstance(text, bool):
        raise TypeError(f"component value must be a string or number, got {text!r}")
    if isinstance(text, (int, float)):
        value = float(text)
        if not value > 0.0:
            raise ValueError(f"component value must be positive, got {text!r}")
        return value
    if not isinstance(text, str):
        raise TypeError(
            f"component value must be a string or number, got {type(text).__name__}"
        )

    match = _VALUE_RE.match(text)
    if match is None:
        # Accept plain scientific notation (``1e-6``) as an SI number.
        try:
            fallback = float(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"cannot parse component value {text!r}") from exc
        if not math.isfinite(fallback) or not fallback > 0.0:
            raise ValueError(f"component value must be positive, got {text!r}")
        return float(fallback)
    mantissa = match.group("mantissa")
    prefix = match.group("prefix")
    fraction = match.group("fraction")
    unit = match.group("unit")
    if "." in mantissa and fraction:
        raise ValueError(f"ambiguous component value {text!r}")
    if fraction and not prefix:
        raise ValueError(f"component value {text!r} needs a magnitude prefix before '{fraction}'")

    base = float(mantissa)
    if fraction:
        base += float(f"0.{fraction}")
    value = base * _PREFIXES[prefix]
    if not value > 0.0:
        raise ValueError(f"component value must be positive, got {text!r}")

    normalized = unit.strip().lower()
    if normalized and normalized not in _UNIT_DIMENSIONS:
        raise ValueError(f"unknown unit {unit!r} in component value {text!r}")
    dimension = _UNIT_DIMENSIONS.get(normalized, "")
    if kind is not None and dimension:
        # A TVS value is a voltage; every other kind uses its own dimension.
        valid = dimension == ("volt" if kind == "tvs" else kind)
        if not valid:
            raise ValueError(
                f"unit {unit!r} is not valid for a {kind} component (value {text!r})"
            )
    return float(value)


def _normalise_kind(raw: Any, index: int) -> str:
    text = str(raw or "").strip().lower()
    if text not in _KIND_ALIASES:
        raise ValueError(
            f"component {index}: kind must be one of {sorted(COMPONENT_KINDS)}, got {raw!r}"
        )
    return _KIND_ALIASES[text]


def _normalise_location(raw: Any, index: int) -> str:
    text = str(raw or "").strip().lower()
    if text not in _LOCATION_ALIASES:
        raise ValueError(
            f"component {index}: at must be one of {list(COMPONENT_LOCATIONS)}, "
            f"got {raw!r}"
        )
    return _LOCATION_ALIASES[text]


def _normalise_config(raw: Any, index: int) -> str:
    text = str(raw or "shunt").strip().lower()
    if text not in COMPONENT_CONFIGS:
        raise ValueError(
            f"component {index}: config must be one of {list(COMPONENT_CONFIGS)}, "
            f"got {raw!r}"
        )
    return text


def _normalise_refdes(raw: Any, index: int) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"component {index} is missing a refdes")
    if not text[0].isalpha() or not all(ch.isalnum() or ch == "_" for ch in text):
        raise ValueError(
            f"component {index}: refdes {raw!r} must start with a letter and contain "
            "only letters, digits and underscores"
        )
    return text


def _positive_number(raw: Any, index: int, key: str) -> float:
    """Parse an optional positive plain number (used by the TVS extras)."""

    if isinstance(raw, bool):
        raise TypeError(f"component {index}: {key} must be a number, got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"component {index}: {key} must be a number, got {raw!r}") from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"component {index}: {key} must be positive, got {raw!r}")
    return value


def parse_components(
    raw: Any,
    *,
    warnings: list[str] | None = None,
) -> list[Component]:
    """Validate a ``Scenario.spice['components']`` list.

    Unknown per-component keys are appended to *warnings* (when provided) and
    ignored.  Invalid required fields, kinds or units raise :class:`ValueError`.
    """

    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise TypeError("spice.components must be a list of component mappings")
    components: list[Component] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise TypeError(
                f"component {index} must be a mapping, got {type(entry).__name__}"
            )
        unknown = sorted(set(entry) - set(COMPONENT_KEYS))
        if unknown and warnings is not None:
            warnings.append(
                f"component {index} ({entry.get('refdes', '?')}): ignoring unknown "
                f"key(s) {unknown}"
            )
        if "value" not in entry:
            raise ValueError(f"component {index} is missing a value")
        kind = _normalise_kind(entry.get("kind"), index)
        refdes = _normalise_refdes(entry.get("refdes"), index)
        value = parse_component_value(entry["value"], kind=kind)
        at = _normalise_location(entry.get("at"), index)
        config = _normalise_config(entry.get("config"), index)
        at_probe = entry.get("at_probe")
        at_probe = str(at_probe).strip() if at_probe is not None else None
        if at_probe is not None:
            if at != "probe":
                if warnings is not None:
                    warnings.append(
                        f"component {index} ({refdes}): at_probe only applies to "
                        "at='probe' and was ignored"
                    )
                at_probe = None
            elif config != "shunt":
                raise ValueError(
                    f"component {index} ({refdes}): at_probe is only supported for "
                    "config 'shunt'"
                )
            elif not at_probe:
                raise ValueError(
                    f"component {index} ({refdes}): at_probe must name a probe"
                )
        if kind == "tvs" and config != "shunt":
            raise ValueError(
                f"component {index} ({refdes}): a tvs must use config 'shunt'; "
                "a series clamp is not physical"
            )
        cap_pf: float | None = None
        esd_r_on: float | None = None
        if "cap_pf" in entry:
            cap_pf = _positive_number(entry["cap_pf"], index, "cap_pf")
        if "esd_r_on" in entry:
            esd_r_on = _positive_number(entry["esd_r_on"], index, "esd_r_on")
        if kind != "tvs":
            for key in ("cap_pf", "esd_r_on"):
                if key in entry and warnings is not None:
                    warnings.append(
                        f"component {index} ({refdes}): {key} only applies to kind "
                        "'tvs' and was ignored"
                    )
            cap_pf = esd_r_on = None
        if refdes in seen:
            raise ValueError(f"duplicate component refdes {refdes!r}")
        seen.add(refdes)
        net = entry.get("net")
        components.append(
            Component(
                refdes=refdes,
                kind=kind,
                value=float(value),
                value_text=str(entry["value"]),
                at=at,
                config=config,
                net=str(net) if net is not None else None,
                at_probe=at_probe,
                cap_pf=cap_pf,
                esd_r_on=esd_r_on,
            )
        )
    return components


def _element_name(component: Component, used: set[str]) -> str:
    letter = COMPONENT_KINDS[component.kind]
    name = component.refdes
    if not name or name[0].upper() != letter:
        name = f"{letter}{name}"
    candidate = name
    suffix = 2
    while candidate in used:
        candidate = f"{name}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _line(component: Component, name: str, first: str, second: str) -> str:
    value = f"{float(component.value):.15g}"
    return f"{name} {first} {second} {value}"


def _tvs_lines(
    component: Component,
    name: str,
    cap_name: str,
    model_name: str,
    node: str,
    ref_node: str,
) -> list[str]:
    """Return the diode clamp, off-state capacitor and ``.model`` for a TVS.

    The diode is written ``D<name> ref node model`` (anode at the port
    reference, cathode at the signal node), so it breaks down when
    ``v(node) - v(ref)`` exceeds ``BV``.  That is the positive-strike clamp.
    Negative excursions are clamped by the diode's forward drop (~0.7 V); a
    full two-sided (back-to-back) clamp is deliberately not modelled here.
    ``CJO`` is zero because the off-state capacitance is a separate element.
    """

    bv = float(component.value)
    current = DEFAULT_TVS_IBV_A
    rs = float(component.effective_esd_r_on or DEFAULT_TVS_RS_OHM)
    cap_f = float(component.effective_cap_pf or DEFAULT_TVS_CAP_PF) * 1e-12
    return [
        f"{name} {ref_node} {node} {model_name}",
        f"{cap_name} {node} {ref_node} {cap_f:.15g}",
        (
            f".model {model_name} D(BV={bv:.15g} IBV={current:.15g} "
            f"RS={rs:.15g} CJO=0)"
        ),
    ]


def _unique_name(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def build_overlay(
    components: list[Component] | tuple[Component, ...],
    *,
    inj_node: str,
    ref_node: str,
    probe_node: str,
    probe_nodes: Mapping[str, str] | None = None,
) -> OverlayDeck:
    """Return the netlist fragment and board-node mapping for *components*.

    ``inj_node`` is the gun's output node and ``probe_node`` the node where the
    (default/first) probe voltage is measured.  The board subcircuit is
    connected to :attr:`OverlayDeck.inj_board_node` /
    :attr:`OverlayDeck.probe_board_node`.  With no components the mapping is
    the identity, so the default deck is unchanged.

    For a multi-probe deck, *probe_nodes* maps named probes to their
    measurement nodes.  A component with ``at_probe`` attaches its shunt at the
    named probe instead of the default one.
    """

    if not components:
        if probe_nodes is None:
            return OverlayDeck(lines=(), inj_board_node=inj_node, probe_board_node=probe_node)
        nodes = dict(probe_nodes)
        if not nodes:
            raise ValueError("probe_nodes must not be empty")
        default_key = next(iter(nodes))
        return OverlayDeck(
            lines=(),
            inj_board_node=inj_node,
            probe_board_node=nodes[default_key],
            probe_board_nodes=tuple(nodes.items()),
        )

    if probe_nodes is not None:
        nodes = dict(probe_nodes)
        if not nodes:
            raise ValueError("probe_nodes must not be empty")
        default_key = next(iter(nodes))
        for component in components:
            if component.at != "probe":
                continue
            key = component.at_probe or default_key
            if key not in nodes:
                raise ValueError(
                    f"component {component.refdes}: at_probe {key!r} is not one of "
                    f"the probe names {sorted(nodes)}"
                )
    else:
        nodes = {None: probe_node}
        default_key = None

    injection = [c for c in components if c.at == "injection"]
    probe = [c for c in components if c.at == "probe"]
    injection_series = [c for c in injection if c.config == "series"]
    injection_shunt = [c for c in injection if c.config == "shunt"]
    probe_series = [c for c in probe if c.config == "series"]
    probe_shunt = [c for c in probe if c.config == "shunt"]

    lines: list[str] = []
    warnings: list[str] = []
    used: set[str] = set()
    save_vectors: list[str] = []

    def chain(items: list[Component], label: str, measurement_node: str) -> str:
        """Emit a series chain and return the board-side node."""

        current = inj_node if label == "inj" else measurement_node
        # For the injection path the gun drives ``inj_node`` and the board is
        # the final node; for the probe path the board is the *first* node and
        # the measurement node is the outer side, so the chain is written in
        # reverse.
        nodes = [f"{label}_b"] if len(items) == 1 else [f"{label}_b{i + 1}" for i in range(len(items))]
        if label == "inj":
            for component, target in zip(items, nodes, strict=True):
                name = _element_name(component, used)
                lines.append(_line(component, name, current, target))
                current = target
            return current
        # probe: board node is nodes[0]; series elements run toward the
        # measurement node.
        nodes.append(measurement_node)
        for index, component in enumerate(items):
            name = _element_name(component, used)
            lines.append(_line(component, name, nodes[index], nodes[index + 1]))
        return nodes[0]

    inj_board = chain(injection_series, "inj", inj_node) if injection_series else inj_node
    probe_board_nodes: dict[str, str] = {}
    for key, measurement_node in nodes.items():
        if key is None:
            label = "prb"
        else:
            safe = "".join(ch if ch.isalnum() else "_" for ch in str(key))
            label = f"prb_{safe}"
        series = [
            c for c in probe_series if (c.at_probe or default_key) == key
        ]
        probe_board_nodes[key] = (
            chain(series, label, measurement_node) if series else measurement_node
        )

    def emit_shunt(component: Component, node: str) -> None:
        name = _element_name(component, used)
        if component.kind != "tvs":
            lines.append(_line(component, name, node, ref_node))
            return
        cap_name = _unique_name(f"C{name}", used)
        model_name = _unique_name(f"{name}_TVSMOD", used)
        lines.extend(_tvs_lines(component, name, cap_name, model_name, node, ref_node))
        save_vectors.append(f"@{name.lower()}[id]")

    for component in injection_shunt:
        emit_shunt(component, inj_board)
    for component in probe_shunt:
        key = component.at_probe or default_key
        emit_shunt(component, probe_board_nodes[key])

    if len(injection_series) > 1:
        warnings.append(
            f"{len(injection_series)} series injection components form a chain; "
            "verify the intended order"
        )
    if len(probe_series) > 1:
        warnings.append(
            f"{len(probe_series)} series probe components form a chain between the "
            "board probe pin and the measurement node"
        )
    default_board = probe_board_nodes[default_key]
    return OverlayDeck(
        lines=tuple(lines),
        inj_board_node=inj_board,
        probe_board_node=default_board,
        warnings=tuple(warnings),
        components=tuple(components),
        save_vectors=tuple(save_vectors),
        probe_board_nodes=(
            tuple((str(key), node) for key, node in probe_board_nodes.items())
            if probe_nodes is not None
            else ()
        ),
    )


__all__ = [
    "COMPONENT_CONFIGS",
    "COMPONENT_KEYS",
    "COMPONENT_KINDS",
    "COMPONENT_LOCATIONS",
    "DEFAULT_TVS_CAP_PF",
    "DEFAULT_TVS_IBV_A",
    "DEFAULT_TVS_RS_OHM",
    "Component",
    "OverlayDeck",
    "build_overlay",
    "parse_component_value",
    "parse_components",
]
