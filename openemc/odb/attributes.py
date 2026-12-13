"""ODB++ attribute records, step headers and the step profile.

ODB++ scatters "attributes" over many files:

* ``attrlist`` files (product, step, layer, symbol, wheel) contain
  ``<name> = <value>`` pairs.
* Feature records carry a compact ``;attr=value,...;ID=<uid>`` trailer whose
  numeric keys index the ``@``/``&`` lookup tables in the same features file.
* ``stephdr`` and ``misc/info`` contain simple ``KEY=VALUE`` pairs.
* the step ``profile`` is just a features file with a single surface, so it is
  parsed through :mod:`openemc.odb.features` (local import avoids a cycle).

The helpers in this module are deliberately forgiving: bad lines are skipped
and reported through an optional warnings list instead of raising.  Units are
converted to millimetres where the ODB++ semantics are clear; ambiguous values
(the legacy ``MIL_MICRON`` attributes) use a documented heuristic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .model import Layer, LayerType, Outline, normalize_units, unit_scale

_TRUE = {"true", "yes", "y", "1", "on"}
_FALSE = {"false", "no", "n", "0", "off"}

#: Attributes documented as BOOLEAN in the ODB++ specification.  A bare index
#: in a feature trailer (``;0``) means TRUE for these.
_BOOLEAN_ATTRIBUTES = {
    ".smd",
    ".test_point",
    ".via_in_pad",
    ".non_tp",
    ".tooling_hole",
    ".vcut",
    ".critical_tp",
    ".no_pop",
    ".is_capped",
    ".is_buried",
    ".is_shield",
    ".is_wirebonded",
    ".tear_drop",
}

#: Attributes whose value is an option index, not a text-table index.
_OPTION_ATTRIBUTES = {
    ".pad_usage",
    ".comp_mount_type",
    ".comp_type",
    ".comp_type2",
    ".package_type",
    ".via_type",
    ".layer_side",
    ".flip_chip",
}

#: Attributes whose numeric value indexes the ``&`` text table.
_TEXT_ATTRIBUTES = {
    ".geometry",
    ".nomenclature",
    ".package_version",
    ".part_label",
    ".net_name",
    ".comp_name",
    ".pin_name",
    ".bonding_profile",
    ".drill",
    ".mechanical",
    ".lyr_prf_ref",
    ".testpoint_name",
}


def parse_scalar(text: str) -> Any:
    """Parse a scalar attribute value without losing non-numeric strings."""

    value = text.strip()
    if not value:
        return True
    lowered = value.casefold()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def value_as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def value_as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().casefold()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


# ---------------------------------------------------------------------------
# attrlist / info / stephdr
# ---------------------------------------------------------------------------


def _clean_key(key: str) -> str:
    return key.strip().lstrip("\ufeff")


def parse_key_value_text(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` / ``KEY = VALUE`` lines, ignoring comments.

    Values keep their original spelling (quotes stripped) because different
    callers need different interpretations.
    """

    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line in ("{", "}"):
            continue
        if line.endswith("{"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = _clean_key(key)
        if not key:
            continue
        result[key] = strip_quotes(value)
    return result


def parse_attrlist(text: str) -> dict[str, Any]:
    """Parse an ``attrlist`` file into a name -> value dictionary.

    The ``UNITS=`` directive is included under the literal key ``"UNITS"``.
    Attribute values are parsed as int/float/bool where unambiguous, otherwise
    kept as text.  Empty values are kept as empty strings so callers can
    distinguish "not present" from "present but empty".
    """

    attributes: dict[str, Any] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = _clean_key(key)
        if not key:
            continue
        attributes[key] = strip_quotes(value)
    units = attributes.get("UNITS")
    if isinstance(units, str):
        attributes["UNITS"] = normalize_units(units)
    for key, value in list(attributes.items()):
        if key == "UNITS":
            continue
        if isinstance(value, str) and value != "":
            attributes[key] = parse_scalar(value)
    return attributes


def parse_stephdr(text: str) -> dict[str, str]:
    """Parse ``stephdr`` / ``misc/info`` style files."""

    return parse_key_value_text(text)


def parse_info(text: str) -> dict[str, str]:
    return parse_key_value_text(text)


# ---------------------------------------------------------------------------
# Feature attribute trailers
# ---------------------------------------------------------------------------


def split_feature_trailer(record: str) -> tuple[str, str]:
    """Split a feature record into its data part and ``;``-trailed attributes.

    The ODB++ feature data itself never contains a semicolon except as the
    attribute separator (text features quote their content), so the first
    semicolon is a safe split point.
    """

    if ";" not in record:
        return record.strip(), ""
    data, _, trailer = record.partition(";")
    return data.strip(), trailer


def parse_assignments(
    trailer: str,
    names: dict[int, str] | None = None,
    strings: dict[int, str] | None = None,
    boolean_names: Iterable[str] = _BOOLEAN_ATTRIBUTES,
) -> tuple[dict[str, Any], str | None]:
    """Parse the ``attr=value`` trailer of an ODB++ record.

    ``names`` maps ``@<index>`` to attribute names; ``strings`` maps
    ``&<index>`` to text values.  Returns ``(attributes, uid)``.  Trailer
    segments without ``=`` (e.g. legacy bare indices) are treated as booleans.
    """

    names = names or {}
    strings = strings or {}
    boolean_names = set(boolean_names)
    attributes: dict[str, Any] = {}
    uid: str | None = None
    if not trailer:
        return attributes, uid

    segments = [segment.strip() for segment in trailer.split(";") if segment.strip()]
    for segment in segments:
        if segment.upper().startswith("ID="):
            uid = segment.split("=", 1)[1].strip() or None
            continue
        for pair in segment.split(","):
            pair = pair.strip()
            if not pair:
                continue
            if "=" in pair:
                raw_key, _, raw_value = pair.partition("=")
                raw_key, raw_value = raw_key.strip(), raw_value.strip()
            else:
                raw_key, raw_value = pair, ""
            try:
                index = int(raw_key)
            except ValueError:
                # Unknown non-numeric key: keep it rather than dropping data.
                if raw_key:
                    attributes[raw_key] = parse_scalar(raw_value)
                continue
            name = names.get(index, f"@{index}")
            if raw_value == "":
                attributes[name] = True
                continue
            try:
                value_index = int(raw_value)
            except ValueError:
                attributes[name] = parse_scalar(raw_value)
                continue
            if name in boolean_names:
                attributes[name] = bool(value_index)
            elif name in _OPTION_ATTRIBUTES:
                attributes[name] = value_index
            elif name in _TEXT_ATTRIBUTES or name.startswith((".desc", ".part_desc")):
                attributes[name] = strings.get(value_index, value_index)
            else:
                # Unknown attribute type: numeric indices are far more common
                # than text references, and the numeric value is still useful.
                attributes[name] = value_index
    return attributes, uid


def parse_feature_attributes(
    record: str,
    names: dict[int, str] | None = None,
    strings: dict[int, str] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Convenience wrapper combining :func:`split_feature_trailer` and parsing."""

    _, trailer = split_feature_trailer(record)
    return parse_assignments(trailer, names, strings)


# ---------------------------------------------------------------------------
# Layer attribute enrichment
# ---------------------------------------------------------------------------


def mil_micron_to_mm(value: float, units: str | None) -> float:
    """Interpret a ``MIL_MICRON`` attribute value using the file units.

    ODB++ system attributes such as ``.copper_thickness`` are documented in
    "mil or micron".  Tools store the number without a unit, so we use the
    containing file's unit: imperial files -> mil, metric files -> micron.
    """

    if normalize_units(units) == "INCH":
        return value * 0.0254
    return value * 0.001


def board_thickness_from_attributes(attributes: dict[str, Any], units: str | None) -> float | None:
    """Return board thickness in mm, coping with exporter unit quirks.

    Some exporters write ``.board_thickness`` in file units (e.g. 0.0547 in)
    although the attribute table says MIL/MICRON.  Values below 1 in an inch
    file are almost certainly inches; larger values are mils.  The same
    heuristic is applied for metric files (values >= 10 are microns).
    """

    raw = value_as_float(attributes.get(".board_thickness"))
    if raw is None or raw <= 0.0:
        return None
    if normalize_units(units) == "INCH":
        if raw < 1.0:
            return raw * 25.4
        return raw * 0.0254
    if raw >= 10.0:
        return raw * 0.001
    return raw


def layer_thickness_from_attributes(
    attributes: dict[str, Any], units: str | None, layer_type: LayerType | None = None
) -> float | None:
    """Extract a layer material thickness (mm) from a layer ``attrlist``.

    ``.layer_dielectric`` is used for dielectric/mask/stencil layers and is
    expressed in the file's units.  ``.copper_thickness`` is a MIL_MICRON value
    used for copper layers.
    """

    raw = value_as_float(attributes.get(".layer_dielectric"))
    if raw is not None and raw > 0.0:
        return raw * unit_scale(units)

    if layer_type is None or layer_type.is_copper:
        raw = value_as_float(attributes.get(".copper_thickness"))
        if raw is not None and raw > 0.0:
            return mil_micron_to_mm(raw, units)
    return None


def apply_layer_attributes(layer: Layer, attributes: dict[str, Any], units: str | None) -> None:
    """Enrich a :class:`~openemc.odb.model.Layer` from its ``attrlist`` in place.

    Matrix fields win; attributes only fill gaps.  This mirrors how ODB++
    exporters split physical data between ``matrix/matrix`` (order, type) and
    per-layer attribute files (dielectric constant, loss tangent, thickness).
    """

    er = value_as_float(attributes.get(".dielectric_constant"))
    if (
        er is not None
        and er > 0.0
        and (layer.dielectric_constant is None or layer.type.is_dielectric)
    ):
        layer.dielectric_constant = er

    loss = value_as_float(attributes.get(".loss_tangent"))
    if loss is not None and loss >= 0.0 and layer.loss_tangent is None:
        layer.loss_tangent = loss

    if not layer.thickness or layer.thickness <= 0.0:
        thickness = layer_thickness_from_attributes(attributes, units, layer.type)
        if thickness is not None:
            layer.thickness = thickness

    copper_weight = value_as_float(attributes.get(".copper_weight"))
    if copper_weight is not None and copper_weight > 0.0:
        layer.attributes.setdefault(".copper_weight", copper_weight)

    material = attributes.get(".dielectric_name") or attributes.get(".material")
    if layer.material is None and isinstance(material, str) and material.strip():
        layer.material = material.strip()

    # Keep everything for downstream analysis, even if not mapped to a field.
    for key, value in attributes.items():
        layer.attributes.setdefault(key, value)


# ---------------------------------------------------------------------------
# Step profile (board outline)
# ---------------------------------------------------------------------------


def parse_profile(
    text: str,
    units: str | None = "MM",
    user_loader=None,
    warnings: list[str] | None = None,
) -> Outline:
    """Parse a step/layer ``profile`` file into an :class:`Outline`.

    The profile is a features file containing surface features; it is routed
    through the feature parser so both the modern ``OB/OS/OC`` dialect and the
    legacy bare-point surface dialect work.
    """

    from . import features  # local import: features imports this module
    from .model import SurfaceFeature

    parsed = features.parse_feature_file(
        text,
        default_units=units or "MM",
        user_loader=user_loader,
        warnings=warnings,
    )
    contours = []
    for surface in parsed.features:
        if isinstance(surface, SurfaceFeature):
            contours.extend(surface.contours)
    return Outline(contours=contours)


def parse_layer_profile(*args, **kwargs):
    """Compatibility alias for :func:`parse_profile`."""

    return parse_profile(*args, **kwargs)


def summarize_attributes(attributes: dict[str, Any], prefix: str = ".") -> dict[str, Any]:
    """Return only system attributes (keys starting with *prefix*)."""

    return {key: value for key, value in attributes.items() if key.startswith(prefix)}


_UNIT_IN_TEXT = re.compile(r"UNITS\s*=\s*(\w+)", re.IGNORECASE)


def units_from_text(text: str, default: str | None = None) -> str | None:
    """Return the first ``UNITS=`` directive in *text*, if any."""

    match = _UNIT_IN_TEXT.search(text)
    if match:
        return normalize_units(match.group(1))
    return default
