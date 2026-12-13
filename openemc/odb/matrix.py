"""Parser for the ODB++ product matrix (``matrix/matrix`` or ``matrix.dat``).

The matrix is the ordered list of physical layers (rows) and steps (columns).
Rows are sorted by their ``ROW`` index, top to bottom.  Layer records carry the
layer type, polarity, display colour and - in older ODB++ versions - physical
data such as thickness and dielectric constant.  Newer v8 exporters often leave
the dielectric constants and thicknesses to per-layer ``attrlist`` files; the
reader enriches those after parsing (see :mod:`openemc.odb.attributes`).

Lengths are converted to millimetres.  When the matrix has no ``UNITS=``
directive (common for v8 files where matrix values are unitless) the caller's
product/step units are used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import (
    DEFAULT_UNITS,
    Layer,
    LayerType,
    Matrix,
    Polarity,
    fix_none,
    normalize_units,
    to_mm,
)

_BLOCK_START = re.compile(r"^\s*(STEP|LAYER)\s*\{", re.IGNORECASE)
_UNITS = re.compile(r"^\s*UNITS\s*=\s*([A-Za-z_]+)", re.IGNORECASE)
_FIELD = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)(?=\s+[A-Za-z_][A-Za-z0-9_]*\s*=|$)",
    re.DOTALL,
)


@dataclass
class _Record:
    kind: str
    values: dict[str, str] = field(default_factory=dict)


def _parse_block_text(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` pairs from the inside of a matrix block.

    Values may contain spaces (material names), so the parser scans key/value
    pairs instead of naively splitting tokens.  Both multiline blocks and the
    rare one-line ``LAYER { ROW=1 NAME=X }`` form are handled.
    """

    values: dict[str, str] = {}
    for match in _FIELD.finditer(text):
        key = match.group(1).strip().upper()
        value = " ".join(match.group(2).split())
        if key:
            values[key] = value
    return values


def _read_blocks(text: str) -> tuple[list[_Record], str | None]:
    """Return records and the top-level ``UNITS`` directive (if any)."""

    records: list[_Record] = []
    units: str | None = None
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        match = _UNITS.match(line)
        if match and not _BLOCK_START.match(line):
            units = match.group(1)
            index += 1
            continue
        start = _BLOCK_START.match(line)
        if not start:
            index += 1
            continue
        kind = start.group(1).upper()
        # Collect until the matching closing brace.  Blocks are not nested in
        # the matrix format, but a one-line block ends on the same line.
        collected: list[str] = []
        remainder = line.split("{", 1)[1]
        if "}" in remainder:
            collected.append(remainder.split("}", 1)[0])
            records.append(_Record(kind, _parse_block_text("\n".join(collected))))
            index += 1
            continue
        collected.append(remainder)
        index += 1
        while index < len(lines):
            current = lines[index]
            if "}" in current:
                collected.append(current.split("}", 1)[0])
                index += 1
                break
            collected.append(current)
            index += 1
        records.append(_Record(kind, _parse_block_text("\n".join(collected))))
    return records, units


def parse_matrix(text: str, default_units: str = DEFAULT_UNITS) -> Matrix:
    """Parse the text of a matrix file into a :class:`~openemc.odb.model.Matrix`."""

    text = text.lstrip("\ufeff")
    records, units_text = _read_blocks(text)
    units = normalize_units(units_text or default_units)

    steps: list[tuple[int, str]] = []
    layers: list[tuple[int, Layer]] = []
    for order, record in enumerate(records):
        values = record.values
        if record.kind == "STEP":
            name = fix_none(values.get("NAME"))
            if name:
                try:
                    column = int(values.get("COL", order + 1))
                except ValueError:
                    column = order + 1
                steps.append((column, name))
            continue

        name = fix_none(values.get("NAME"))
        if not name:
            continue
        try:
            row = int(values.get("ROW", order + 1))
        except ValueError:
            row = order + 1

        raw_type = (values.get("TYPE") or "").strip()
        layer = Layer(
            name=name,
            row=row,
            type=LayerType.parse(raw_type),
            raw_type=raw_type,
            context=(values.get("CONTEXT") or "BOARD").strip().upper() or "BOARD",
            polarity=Polarity.parse(values.get("POLARITY")),
            color=fix_none(values.get("COLOR")),
            dielectric_type=fix_none(values.get("DIELECTRIC_TYPE")),
            dielectric_name=fix_none(values.get("DIELECTRIC_NAME")),
            add_type=fix_none(values.get("ADD_TYPE")),
            form=fix_none(values.get("FORM")),
            start_name=fix_none(values.get("START_NAME")),
            end_name=fix_none(values.get("END_NAME")),
            old_name=fix_none(values.get("OLD_NAME")),
            uid=fix_none(values.get("ID")),
        )

        thickness = _float(values.get("THICKNESS"))
        if thickness is not None and thickness > 0.0:
            layer.thickness = to_mm(thickness, units)

        er = _float(values.get("DIELECTRIC"))
        if er is None:
            er = _float(values.get("DIELECTRIC_CONSTANT"))
        if er is not None and er > 0.0:
            layer.dielectric_constant = er

        loss = _float(values.get("LOSS_TANGENT"))
        if loss is None:
            loss = _float(values.get("DIELECTRIC_LOSS_TANGENT"))
        if loss is not None and loss >= 0.0:
            layer.loss_tangent = loss

        layer.material = fix_none(values.get("MATERIAL")) or fix_none(values.get("DIELECTRIC_NAME"))

        # Keep the complete record available to downstream callers.
        layer.attributes.update({key: value for key, value in values.items() if value != ""})
        layers.append((row, layer))

    layers.sort(key=lambda item: item[0])
    steps.sort(key=lambda item: item[0])
    return Matrix(
        steps=[name for _column, name in steps],
        layers=[layer for _row, layer in layers],
        units=units,
    )


def _float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None
