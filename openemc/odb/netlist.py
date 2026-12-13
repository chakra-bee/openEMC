"""Parser for ODB++ netlists (``netlists/cadnet/netlist`` etc.).

The modern ODB++ netlist is a list of net names followed by "net point"
records::

    $0 $NONE$
    $1 GND
    ...
    1 0.002 4.31 -4.045 T e e staggered 0 0 0

Coordinates are converted to millimetres.  The parser also understands the
classic ``net <name>`` / ``fromto <pin> <pin>`` dialect used by some older
exporters; those pairs are exposed as :attr:`Net.fromtos` and are useful for
pin-to-pin connectivity queries even though the v8 cadnet format only stores
geometric points.

Component pin coordinates and pin-to-net assignment come from the ``TOP``
records in the components file; the reader merges them into :class:`Net.pins`
after both files have been parsed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from .model import Net, NetPoint, normalize_units, to_mm

_NET_DECL = re.compile(r"^\$(\d+)\s*(.*)$")
_NET_SECTION = re.compile(r"^net\s+(.+)$", re.IGNORECASE)
_FROMTO = re.compile(r"^(?:fromto|fto|from_to)\s+(.+)$", re.IGNORECASE)
_UNITS = re.compile(r"^\s*UNITS\s*=\s*([A-Za-z_]+)", re.IGNORECASE)


@dataclass
class Netlist:
    """Parsed netlist plus dialect metadata."""

    units: str = "MM"
    nets: list[Net] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def net(self, name: str) -> Net | None:
        wanted = name.casefold()
        for net in self.nets:
            if net.name.casefold() == wanted:
                return net
        return None

    def __iter__(self) -> Iterator[Net]:
        return iter(self.nets)

    def __len__(self) -> int:
        return len(self.nets)


def _net_for(nets: dict[int, Net], index: int, fallback_name: str | None = None) -> Net:
    if index in nets:
        return nets[index]
    name = fallback_name or (f"$NET{index}" if index >= 0 else "$NONE$")
    net = Net(index=index, name=name)
    nets[index] = net
    return net


def _add_fromto(net: Net, first: str, second: str) -> None:
    pair = (first.strip(), second.strip())
    if pair[0] and pair[1] and pair not in net.fromtos:
        net.fromtos.append(pair)


def parse_netlist(
    text: str,
    default_units: str = "MM",
    warnings: list[str] | None = None,
) -> Netlist:
    """Parse a netlist file."""

    collected_warnings = warnings if warnings is not None else []
    result = Netlist(units=normalize_units(default_units), warnings=collected_warnings)

    nets: dict[int, Net] = {}
    declarations: dict[int, str] = {}
    current_net: Net | None = None
    next_implicit_index = 0

    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        units_match = _UNITS.match(line)
        if units_match:
            result.units = normalize_units(units_match.group(1))
            continue
        if line.upper().startswith("H "):
            continue

        declaration = _NET_DECL.match(line)
        if declaration:
            index = int(declaration.group(1))
            name = declaration.group(2).strip() or f"$NET{index}"
            declarations[index] = name
            net = _net_for(nets, index, name)
            net.name = name
            current_net = net
            next_implicit_index = max(next_implicit_index, index + 1)
            continue

        section = _NET_SECTION.match(line)
        if section and not line.lower().startswith("netlist"):
            name = section.group(1).strip()
            # Match an existing net by name, otherwise allocate the next index.
            existing_index = next(
                (idx for idx, item in nets.items() if item.name.casefold() == name.casefold()),
                None,
            )
            if existing_index is not None:
                current_net = nets[existing_index]
            else:
                index = next_implicit_index
                next_implicit_index += 1
                current_net = _net_for(nets, index, name)
                current_net.name = name
            continue

        pair_match = _FROMTO.match(line)
        if pair_match:
            parts = pair_match.group(1).replace(",", " ").split()
            net: Net | None = current_net
            named_index = (
                next(
                    (
                        idx
                        for idx, item in nets.items()
                        if item.name.casefold() == parts[0].casefold()
                    ),
                    None,
                )
                if parts
                else None
            )
            if len(parts) >= 3 and named_index is not None:
                net = nets[named_index]
                parts = parts[1:]
            if net is not None and len(parts) >= 2:
                for first, second in zip(parts[0::2], parts[1::2]):
                    _add_fromto(net, first, second)
            else:
                collected_warnings.append(f"netlist: could not parse fromto line {line!r}")
            continue

        # Net point records start with the numeric net index.
        parts = line.split()
        try:
            net_index = int(parts[0])
        except (ValueError, IndexError):
            # Unknown syntax; keep parsing rather than rejecting the file.
            continue

        if len(parts) < 5:
            collected_warnings.append(f"netlist: truncated net point {line!r}")
            continue
        try:
            radius = to_mm(float(parts[1]), result.units)
            x = to_mm(float(parts[2]), result.units)
            y = to_mm(float(parts[3]), result.units)
        except ValueError:
            collected_warnings.append(f"netlist: malformed net point {line!r}")
            continue
        side = parts[4].upper()
        position = 5
        width = height = None
        # Non-drilled pads (radius == 0) carry width and height before epoint.
        if abs(float(parts[1])) <= 1e-12 and len(parts) >= 8:
            try:
                width = to_mm(float(parts[5]), result.units)
                height = to_mm(float(parts[6]), result.units)
                position = 7
            except ValueError:
                width = height = None
        end_point = True
        exposure = "e"
        if position < len(parts) and parts[position] in ("e", "m"):
            end_point = parts[position] == "e"
            position += 1
        if position < len(parts) and parts[position] in ("e", "c", "p", "s"):
            exposure = parts[position]
            position += 1

        flags = parts[position:]
        via = "v" in flags
        fiducial = "f" in flags
        test_point = "t" in flags or "m" in flags
        layer_id = next(
            (item.split("=", 1)[1] for item in flags if item.lower().startswith("ld=")),
            None,
        )
        attributes: dict[str, object] = {}
        for item in flags:
            if "=" in item and not item.lower().startswith("ld="):
                key, _, value = item.partition("=")
                attributes[key] = value
        if width is not None:
            attributes.setdefault("width", width)
        if height is not None:
            attributes.setdefault("height", height)

        if net_index < 0:
            # ODB++ uses -1 for tooling holes: not an electrical net.
            continue
        net = _net_for(nets, net_index)
        net.points.append(
            NetPoint(
                x=x,
                y=y,
                radius=radius,
                side=side,
                end_point=end_point,
                exposure=exposure,
                via=via,
                fiducial=fiducial,
                test_point=test_point,
                layer_id=layer_id,
                attributes=attributes,
            )
        )

    # Preserve declaration order for stable output.
    result.nets = [nets[index] for index in sorted(nets)]
    return result
