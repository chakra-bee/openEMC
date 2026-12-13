"""Parsers for ODB++ component placements and EDA package data.

``steps/<step>/layers/comp_+_{top,bot}/components`` contains one ``CMP`` record
per placed component, followed by:

* ``PRP`` - arbitrary name/value properties (value, description, ...)
* ``TOP`` - component "toeprint" records.  Despite the name these carry the
  board-coordinate location of every pin, its net index and pin number, which
  is exactly what the viewer needs for click-to-pick and port snapping.
* BOM records (``CPN``, ``PKG``, ``VPL_MPN`` ...)

The companion ``steps/<step>/eda/data`` file holds package definitions
(``PKG`` with a bounding box and ``PIN`` positions).  We parse the bounding
boxes and pin centres - enough for SMD body rendering and net-aware picking -
but deliberately do not triangulate the full package artwork; the component
layer features already provide that if needed.

All coordinates are converted to millimetres.  Component rotation is clockwise
as defined by ODB++.
"""

from __future__ import annotations

import math
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import attributes as attr_mod
from .model import BBox, Component, ComponentPin, normalize_units, to_mm

_UNITS = re.compile(r"^\s*UNITS\s*=\s*([A-Za-z_]+)", re.IGNORECASE)
_PRP = re.compile(r"^PRP\s+(\S+)\s*(.*)$", re.IGNORECASE)


@dataclass
class ComponentFile:
    """Parsed contents of one component file."""

    units: str = "MM"
    components: list[Component] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def __iter__(self) -> Iterator[Component]:
        return iter(self.components)

    def __len__(self) -> int:
        return len(self.components)


@dataclass
class PackageInfo:
    """Minimal package definition from ``eda/data``."""

    index: int
    name: str = ""
    pitch: float = 0.0
    bounds: BBox | None = None
    pins: list[ComponentPin] = field(default_factory=list)


def _parse_mirror(token: str | None) -> bool:
    return bool(token) and token.strip().upper().startswith("M")


def parse_components(
    text: str,
    default_units: str = "MM",
    side: str = "unknown",
    layer: str | None = None,
    warnings: list[str] | None = None,
) -> ComponentFile:
    """Parse a ``components`` file.

    ``side`` is normally ``"top"`` or ``"bottom"`` depending on whether the
    file came from ``comp_+_top`` or ``comp_+_bot``.
    """

    collected = warnings if warnings is not None else []
    result = ComponentFile(units=normalize_units(default_units), warnings=collected)
    attribute_names: dict[int, str] = {}
    attribute_strings: dict[int, str] = {}
    current: Component | None = None

    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        units_match = _UNITS.match(line)
        if units_match:
            result.units = normalize_units(units_match.group(1))
            continue
        if line.startswith("@"):
            head, _, rest = line.partition(" ")
            try:
                attribute_names[int(head[1:])] = rest.strip()
            except ValueError:
                collected.append(f"components: invalid attribute definition {line!r}")
            continue
        if line.startswith("&"):
            head, _, rest = line.partition(" ")
            try:
                attribute_strings[int(head[1:])] = rest.strip()
            except ValueError:
                collected.append(f"components: invalid attribute text {line!r}")
            continue

        upper = line.upper()
        if upper.startswith("CMP "):
            data, _, trailer = line.partition(";")
            tokens = shlex.split(data, comments=False, posix=True)
            if len(tokens) < 7:
                collected.append(f"components: truncated CMP record {line!r}")
                current = None
                continue
            try:
                package_index = int(tokens[1])
                x = to_mm(float(tokens[2]), result.units)
                y = to_mm(float(tokens[3]), result.units)
                rotation = float(tokens[4])
            except ValueError:
                collected.append(f"components: malformed CMP record {line!r}")
                current = None
                continue
            attrs, uid = attr_mod.parse_assignments(trailer, attribute_names, attribute_strings)
            current = Component(
                refdes=tokens[6],
                part=tokens[7] if len(tokens) > 7 else "",
                package_index=package_index,
                x=x,
                y=y,
                rotation=rotation,
                mirrored=_parse_mirror(tokens[5]),
                side=side,
                attributes=attrs,
                layer=layer,
            )
            if uid:
                current.attributes.setdefault("ID", uid)
            result.components.append(current)
            continue

        if upper.startswith("TOP ") and current is not None:
            tokens = line.split()
            if len(tokens) < 8:
                collected.append(f"components: truncated TOP record {line!r}")
                continue
            try:
                x = to_mm(float(tokens[2]), result.units)
                y = to_mm(float(tokens[3]), result.units)
                rotation = float(tokens[4])
                net_index = int(tokens[6])
                subnet = int(tokens[7])
            except ValueError:
                collected.append(f"components: malformed TOP record {line!r}")
                continue
            current.pins.append(
                ComponentPin(
                    number=tokens[1],
                    x=x,
                    y=y,
                    rotation=rotation,
                    mirrored=_parse_mirror(tokens[5]),
                    net_index=net_index,
                    subnet=subnet,
                    name=tokens[8] if len(tokens) > 8 else "",
                )
            )
            continue

        prp_match = _PRP.match(line)
        if prp_match and current is not None:
            name, rest = prp_match.group(1), prp_match.group(2).strip()
            if rest[:1] in ("'", '"'):
                quote = rest[0]
                end = rest.find(quote, 1)
                value = rest[1:end] if end != -1 else rest[1:]
            else:
                value = rest.split(",")[0].strip()
            current.properties[name] = value
            continue

        # BOM DATA section: simple key / free-text value lines.
        if current is not None:
            key, _, value = line.partition(" ")
            key_upper = key.upper()
            if key_upper in {
                "CPN",
                "PKG",
                "IPN",
                "DSC",
                "VPL_VND",
                "VPL_MPN",
                "VND",
                "MPN",
                "VSC",
                "VND_PN",
                "QUAL",
            }:
                current.bom[key] = value.strip()
                if key_upper == "PKG" and value.strip():
                    current.package = value.strip()
                continue

    # Fill package names from BOM data.
    for component in result.components:
        if not component.package:
            component.package = component.properties.get("PKG", "")
    return result


def parse_eda_packages(
    text: str,
    default_units: str = "MM",
    warnings: list[str] | None = None,
) -> dict[int, PackageInfo]:
    """Parse package bounding boxes and pin centres from ``eda/data``.

    The return value is keyed by the 0-based package order, which is exactly the
    ``pkg_ref`` stored in ``CMP`` records.
    """

    collected = warnings if warnings is not None else []
    units = normalize_units(default_units)
    packages: dict[int, PackageInfo] = {}
    current: PackageInfo | None = None
    next_index = 0

    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        units_match = _UNITS.match(line)
        if units_match:
            units = normalize_units(units_match.group(1))
            continue
        upper = line.upper()
        if upper.startswith("PKG "):
            data = line.split(";", 1)[0]
            tokens = shlex.split(data, comments=False, posix=True)
            if len(tokens) < 7:
                collected.append(f"eda/data: truncated PKG record {line!r}")
                current = None
                continue
            try:
                pitch = to_mm(float(tokens[2]), units)
                xmin = to_mm(float(tokens[3]), units)
                ymin = to_mm(float(tokens[4]), units)
                xmax = to_mm(float(tokens[5]), units)
                ymax = to_mm(float(tokens[6]), units)
            except ValueError:
                collected.append(f"eda/data: malformed PKG record {line!r}")
                current = None
                continue
            current = PackageInfo(
                index=next_index,
                name=tokens[1],
                pitch=pitch,
                bounds=BBox(
                    min(xmin, xmax),
                    min(ymin, ymax),
                    max(xmin, xmax),
                    max(ymin, ymax),
                ),
            )
            packages[next_index] = current
            next_index += 1
            continue
        if upper.startswith("PIN ") and current is not None:
            data = line.split(";", 1)[0]
            tokens = shlex.split(data, comments=False, posix=True)
            if len(tokens) < 5:
                continue
            try:
                x = to_mm(float(tokens[3]), units)
                y = to_mm(float(tokens[4]), units)
            except ValueError:
                collected.append(f"eda/data: malformed PIN record {line!r}")
                continue
            current.pins.append(ComponentPin(number=tokens[1], x=x, y=y))
    return packages


def attach_packages(
    components: list[Component],
    packages: dict[int, PackageInfo],
) -> None:
    """Attach package name/bounds and absolute pin coordinates to components."""

    for component in components:
        package = None
        if component.package_index is not None:
            package = packages.get(component.package_index)
        if package is None and component.package:
            package = next(
                (
                    candidate
                    for candidate in packages.values()
                    if candidate.name.casefold() == component.package.casefold()
                ),
                None,
            )
        if package is None:
            continue
        if package.name and not component.package:
            component.package = package.name
        component.package_bounds = package.bounds
        # TOP records already provide absolute pin locations.  Package pins are
        # only a fallback for exporters that omit TOP records.
        if not component.pins and package.pins:
            angle = math.radians(component.rotation)
            cos_a, sin_a = math.cos(angle), math.sin(angle)
            for pin in package.pins:
                # Component rotation is clockwise, mirroring is across x-axis.
                x = pin.x * cos_a + pin.y * sin_a
                y = -pin.x * sin_a + pin.y * cos_a
                if component.mirrored:
                    y = -y
                component.pins.append(
                    ComponentPin(
                        number=pin.number,
                        x=component.x + x,
                        y=component.y + y,
                    )
                )


def parse_eda_net_names(text: str) -> list[str]:
    """Return the ``NET`` declaration names from ``eda/data``, in file order.

    The ``NET`` records in ``eda/data`` are the numbering used by the ``TOP``
    toeprint records of the component file.  Their order does **not** always
    match the ``$<n> <name>`` serial numbers of the cadnet netlist (KiCad's
    exporter, for instance, lists extra nets such as power flags in
    ``eda/data``), so the names must be mapped back by name.

    Exporters that write no ``NET`` records yield an empty list; callers then
    keep the raw ``TOP`` net index.
    """

    names: list[str] = []
    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if len(line) < 4 or line[:4].upper() != "NET ":
            continue
        name = line[4:].strip()
        names.append(name or f"$NET{len(names)}")
    return names


def remap_pin_net_indices(
    components: list[Component],
    eda_net_names: list[str],
    net_by_name: dict[str, int],
) -> int:
    """Rewrite ``TOP`` net indices from ``eda/data`` order to cadnet indices.

    Returns the number of component pins whose index changed.  Names missing
    from *net_by_name* (nets the cadnet netlist does not carry) are left
    untouched; the reader then drops them from :func:`net_pin_map` output as
    out of range.
    """

    if not eda_net_names:
        return 0
    lookup = {name.casefold(): index for name, index in net_by_name.items()}
    changed = 0
    for component in components:
        for pin in component.pins:
            if pin.net_index is None or not 0 <= pin.net_index < len(eda_net_names):
                continue
            target = lookup.get(eda_net_names[pin.net_index].casefold())
            if target is not None and target != pin.net_index:
                pin.net_index = target
                changed += 1
    return changed


def net_pin_map(
    components: list[Component],
    net_count: int | None = None,
) -> dict[int, list[ComponentPin]]:
    """Group component pins by their ODB++ net index.

    Indices are expected to be cadnet serial numbers by this point; the reader
    remaps ``eda/data`` ordering with :func:`remap_pin_net_indices` first.
    Out-of-range indices are ignored.
    """

    result: dict[int, list[ComponentPin]] = {}
    for component in components:
        for pin in component.pins:
            if pin.net_index is None or pin.net_index < 0:
                continue
            if net_count is not None and pin.net_index >= net_count:
                continue
            result.setdefault(pin.net_index, []).append(pin)
    return result
