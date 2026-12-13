"""Façade for ODB++ ingestion: :func:`load` -> :class:`~openemc.odb.model.Board`.

Everything below this module deals with one ODB++ file/dialect; this module
decides which files to read, which step to use and how to degrade gracefully.
Downstream packages must import only this module (and the model).

Supported layout::

    <job>/
        matrix/matrix            (or matrix/matrix.dat)
        misc/info, misc/attrlist
        symbols/<name>/features
        steps/<step>/
            stephdr, profile
            netlists/cadnet/netlist
            eda/data
            layers/<layer>/features
            layers/<layer>/attrlist
            layers/<layer>/tools
            layers/comp_+_top/components

Coordinates remain in ODB++ native orientation (Cartesian, +y up).  KiCad
exports invert y relative to KiCad's UI, so a KiCad point at y=+10 appears at
y=-10 here; that is expected and consistent with ODB++.

Malformed files are reported through :attr:`Board.warnings`; a broken optional
file never aborts the import.  A non-existent path raises ``FileNotFoundError``;
an unreadable archive container is converted into a warning-only Board so that
a failed import pipeline can inspect the diagnostics.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import attributes as attr_mod
from . import features as feature_mod
from .archive import ArchiveError, ArchiveView, open_archive
from .components import (
    PackageInfo,
    attach_packages,
    net_pin_map,
    parse_components,
    parse_eda_net_names,
    parse_eda_packages,
    remap_pin_net_indices,
)
from .matrix import parse_matrix
from .model import (
    ArcFeature,
    Board,
    Component,
    Contour,
    CopperLayer,
    Layer,
    LayerType,
    LineFeature,
    Matrix,
    Net,
    NetPin,
    Outline,
    PadFeature,
    Point,
    SlotFeature,
    SurfaceFeature,
    Via,
    normalize_units,
    unit_scale,
)
from .netlist import parse_netlist
from .symbols import SymbolShape, UserSymbolLoader

_TOOL_BLOCK = re.compile(r"TOOLS\s*\{([^}]*)\}", re.IGNORECASE | re.DOTALL)
_TOOL_FIELD = re.compile(r"^\s*(\w+)\s*=\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _warn(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _first_existing(archive: ArchiveView, paths: list[str]) -> str | None:
    for path in paths:
        found = archive.find(path)
        if found:
            return found
    return None


def _read_optional(archive: ArchiveView, path: str | None) -> str | None:
    if not path:
        return None
    try:
        return archive.read_text(path)
    except (KeyError, OSError, EOFError):
        return None


def _matrix_text(archive: ArchiveView) -> str | None:
    path = _first_existing(
        archive,
        ["matrix/matrix", "matrix/matrix.dat", "matrix/matrix.txt"],
    )
    return _read_optional(archive, path)


def _choose_step(
    requested: str | None,
    available: list[str],
    matrix_steps: list[str],
    warnings: list[str],
) -> str:
    lookup = {name.casefold(): name for name in available}

    def matrix_match(name: str) -> str | None:
        return next(
            (candidate for candidate in matrix_steps if candidate.casefold() == name.casefold()),
            None,
        )

    if requested:
        found = matrix_match(requested) or lookup.get(requested.casefold())
        if found is None:
            _warn(warnings, f"requested step {requested!r} not found; using it as-is")
            return requested
        return found

    for candidate in matrix_steps:
        if lookup.get(candidate.casefold()):
            # Preserve the matrix spelling; archive lookups are case-insensitive.
            return candidate
    if available:
        if matrix_steps:
            _warn(warnings, "matrix steps and step directories do not match; using first directory")
        return available[0]
    if matrix_steps:
        return matrix_steps[0]
    return ""


def _layer_dir_name(archive: ArchiveView, step: str, layer_name: str) -> str | None:
    """Resolve a matrix layer name to the actual (case-sensitive) directory."""

    wanted = layer_name.casefold()
    for actual in archive.layer_names(step):
        if actual.casefold() == wanted:
            return actual
    return None


# ---------------------------------------------------------------------------
# User-defined symbols
# ---------------------------------------------------------------------------


def _make_symbol_loader(
    archive: ArchiveView,
    step_units: str,
    warnings: list[str],
) -> UserSymbolLoader:
    cache: dict[str, SymbolShape | None] = {}

    def load_symbol(name: str) -> SymbolShape | None:
        key = name.casefold()
        if key in cache:
            return cache[key]
        path = archive.find(f"symbols/{name}/features")
        if path is None:
            cache[key] = None
            return None
        text = _read_optional(archive, path)
        if text is None:
            cache[key] = None
            return None
        parsed = feature_mod.parse_feature_file(
            text,
            default_units=step_units,
            warnings=warnings,
        )
        contours: list[tuple[Point, ...]] = []
        hole_flags: list[bool] = []
        line_features: list[LineFeature | ArcFeature] = []
        for feature in parsed.features:
            if isinstance(feature, SurfaceFeature):
                for contour in feature.contours:
                    points = contour.points()
                    if len(points) >= 3:
                        contours.append(points)
                        hole_flags.append(contour.is_hole)
            elif isinstance(feature, PadFeature) and feature.outline:
                contours.append(feature.outline)
                hole_flags.append(False)
                for hole in feature.holes:
                    contours.append(hole)
                    hole_flags.append(True)
            elif isinstance(feature, (LineFeature, ArcFeature)):
                line_features.append(feature)

        if line_features:
            outline = feature_mod.build_outline_from_features(line_features)
            for contour in outline.contours:
                points = contour.points()
                if len(points) >= 3:
                    contours.append(points)
                    hole_flags.append(contour.is_hole)
        if not contours:
            cache[key] = None
            return None
        shape = SymbolShape(name=name, contours=tuple(contours), hole_flags=tuple(hole_flags))
        cache[key] = shape
        return shape

    return load_symbol


# ---------------------------------------------------------------------------
# Drill tools / vias
# ---------------------------------------------------------------------------


def _parse_tools(text: str, default_units: str) -> dict[int, tuple[float, str | None]]:
    """Return ``tool_number -> (finish_diameter_mm, type)``.

    Tool sizes are stored in thousandths of the file unit (KiCad: ``600.0`` in a
    millimetre file means 0.6 mm).  Multiple ``TOOLS`` blocks may describe the
    same hole; we deliberately keep every block (no deduplication assumptions).
    """

    units_match = re.search(r"^\s*UNITS\s*=\s*(\w+)", text, re.IGNORECASE | re.MULTILINE)
    units = normalize_units(units_match.group(1)) if units_match else default_units
    scale = 0.001 * unit_scale(units)
    tools: dict[int, tuple[float, str | None]] = {}
    for block in _TOOL_BLOCK.finditer(text):
        fields = {
            match.group(1).upper(): match.group(2).strip()
            for match in _TOOL_FIELD.finditer(block.group(1))
        }
        try:
            number = int(fields.get("NUM", ""))
        except ValueError:
            continue
        size_text = fields.get("FINISH_SIZE") or fields.get("DRILL_SIZE") or "0"
        try:
            size = float(size_text) * scale
        except ValueError:
            size = 0.0
        tools[number] = (size, fields.get("TYPE"))
    return tools


def _is_plated(layer: Layer, tool_type: str | None) -> bool:
    name = (layer.name or "").casefold()
    if "non_plated" in name or "nonplated" in name or "npth" in name:
        return False
    if tool_type:
        upper = tool_type.upper()
        if "NON" in upper and "PLAT" in upper:
            return False
        if "PLAT" in upper or "VIA" in upper:
            return True
    return True


def _copper_span(stackup: list[Layer]) -> tuple[str | None, str | None]:
    copper = [layer.name for layer in stackup if layer.is_copper]
    if not copper:
        return None, None
    return copper[0], copper[-1]


def _drill_features_to_vias(
    drill_layer: Layer,
    parsed: feature_mod.ParsedFeatures,
    tools: dict[int, tuple[float, str | None]],
    stackup: list[Layer],
    warnings: list[str],
    net_by_point: dict[tuple[int, int], str],
) -> tuple[list[Via], list[SlotFeature]]:
    fallback_from, fallback_to = _copper_span(stackup)
    from_layer = drill_layer.start_name or fallback_from
    to_layer = drill_layer.end_name or fallback_to
    vias: list[Via] = []
    slots: list[SlotFeature] = []

    for feature in parsed.features:
        if isinstance(feature, PadFeature):
            width, height = feature.size
            diameter = max(width, height)
            tool_type = None
            if feature.dcode and feature.dcode in tools:
                tool_diameter, tool_type = tools[feature.dcode]
                if diameter <= 0.0:
                    diameter = tool_diameter
            if diameter <= 0.0:
                _warn(
                    warnings,
                    f"drill layer {drill_layer.name!r}: hole at "
                    f"({feature.position.x:.3f}, {feature.position.y:.3f}) has no diameter",
                )
            net_name = net_by_point.get(
                (round(feature.position.x * 1000), round(feature.position.y * 1000))
            )
            vias.append(
                Via(
                    x=feature.position.x,
                    y=feature.position.y,
                    diameter=diameter,
                    from_layer=from_layer,
                    to_layer=to_layer,
                    plated=_is_plated(drill_layer, tool_type),
                    tool=feature.dcode or None,
                    net=net_name,
                    drill_layer=drill_layer.name,
                    attributes=dict(feature.attributes),
                )
            )
        elif isinstance(feature, SlotFeature):
            slots.append(feature)
        elif isinstance(feature, LineFeature) and feature.width > 0.0:
            # Some exporters encode slots as short thick lines on drill layers.
            slots.append(
                SlotFeature(
                    start=feature.start,
                    end=feature.end,
                    width=feature.width,
                    polarity=feature.polarity,
                    dcode=feature.dcode,
                    attributes=dict(feature.attributes),
                    uid=feature.uid,
                )
            )
    return vias, slots


def _net_point_index(nets: list[Net]) -> dict[tuple[int, int], str]:
    index: dict[tuple[int, int], str] = {}
    for net in nets:
        if net.is_none:
            continue
        for point in net.points:
            index.setdefault((round(point.x * 1000), round(point.y * 1000)), net.name)
    return index


# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------


def _outline_from_parsed(parsed: feature_mod.ParsedFeatures) -> Outline:
    contours: list[Contour] = []
    for feature in parsed.features:
        if isinstance(feature, SurfaceFeature):
            contours.extend(feature.contours)
    if contours:
        return Outline(contours=contours)
    return feature_mod.build_outline_from_features(
        feature for feature in parsed.features if isinstance(feature, (LineFeature, ArcFeature))
    )


def _find_board_outline(
    archive: ArchiveView,
    step: str,
    step_units: str,
    loader: UserSymbolLoader,
    stackup: list[Layer],
    misc_layers: list[Layer],
    warnings: list[str],
    parsed_cache: dict[str, feature_mod.ParsedFeatures],
) -> Outline | None:
    """Locate the board outline, preferring the step profile."""

    profile_path = archive.step_file(step, "profile")
    if profile_path:
        text = _read_optional(archive, profile_path)
        if text:
            outline = attr_mod.parse_profile(text, step_units, loader, warnings)
            if outline.contours:
                return outline
            _warn(warnings, f"step profile {profile_path!r} contained no contours")

    def layer_features(layer_name: str) -> feature_mod.ParsedFeatures | None:
        key = layer_name.casefold()
        if key in parsed_cache:
            return parsed_cache[key]
        directory = _layer_dir_name(archive, step, layer_name)
        if directory is None:
            return None
        path = archive.layer_file(step, directory, "features")
        text = _read_optional(archive, path)
        if text is None:
            return None
        parsed = feature_mod.parse_feature_file(text, step_units, loader, warnings)
        parsed_cache[key] = parsed
        return parsed

    candidates: list[str] = []
    for layer in (*misc_layers, *stackup):
        name = layer.name.casefold()
        if name in ("odb_board_outline", "board_outline", "outline"):
            candidates.append(layer.name)
    # KiCad puts the mechanical outline on EDGE.CUTS.
    for actual in archive.layer_names(step):
        if actual.casefold() in ("edge.cuts", "edge_cuts", "boardoutline"):
            candidates.append(actual)
    for layer in stackup:
        if layer.type is LayerType.ROUT:
            candidates.append(layer.name)

    for candidate in candidates:
        parsed = layer_features(candidate)
        if parsed is None:
            continue
        outline = _outline_from_parsed(parsed)
        if outline.contours:
            return outline

    # Last resort: a large surface on a copper layer (some panel exports).
    for layer in stackup:
        if not layer.is_copper:
            continue
        parsed = layer_features(layer.name)
        if parsed is None:
            continue
        surfaces = [feature for feature in parsed.features if isinstance(feature, SurfaceFeature)]
        if surfaces:
            biggest = max(surfaces, key=lambda surface: surface.bbox.width * surface.bbox.height)
            if biggest.contours:
                _warn(warnings, f"using copper surface on {layer.name!r} as board outline")
                return Outline(contours=list(biggest.contours))
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load(path: str | Path, step: str | None = None) -> Board:
    """Load an ODB++ job (directory, zip, tar, tgz) into a normalized :class:`Board`.

    ``step`` selects a matrix step by name (case-insensitive); by default the
    first step column / first step directory is used.

    The function is intentionally permissive: malformed individual files become
    entries in :attr:`Board.warnings`, and empty layers are kept as empty
    geometry rather than raising.  A non-existent path raises
    ``FileNotFoundError``; other archive-container failures return a Board
    containing only diagnostics.
    """

    warnings: list[str] = []
    source = str(path)
    try:
        archive = open_archive(path)
    except ArchiveError as exc:
        return Board(
            name=Path(path).stem,
            source=source,
            warnings=[str(exc)],
        )

    warnings.extend(archive.warnings)

    # ---- product-level metadata ---------------------------------------
    info_text = _read_optional(archive, archive.find("misc/info"))
    info = attr_mod.parse_info(info_text) if info_text else {}
    product_attrs_text = _read_optional(archive, archive.find("misc/attrlist"))
    product_attrs = attr_mod.parse_attrlist(product_attrs_text) if product_attrs_text else {}
    product_units = normalize_units(info.get("UNITS") or "MM")

    # ---- matrix / steps ------------------------------------------------
    matrix_text = _matrix_text(archive)
    if matrix_text is None:
        warnings.append("matrix/matrix (or matrix/matrix.dat) not found")
        matrix = Matrix(units=product_units)
    else:
        matrix = parse_matrix(matrix_text, default_units=product_units)

    available_steps = archive.step_names()
    step_name = _choose_step(step, available_steps, matrix.steps, warnings)
    step_dir = next(
        (name for name in available_steps if name.casefold() == step_name.casefold()),
        step_name,
    )

    stephdr_text = _read_optional(archive, archive.step_file(step_dir, "stephdr"))
    stephdr = attr_mod.parse_stephdr(stephdr_text) if stephdr_text else {}
    step_units = normalize_units(stephdr.get("UNITS") or matrix.units or product_units)

    # ---- layer attribute enrichment -----------------------------------
    for layer in matrix.layers:
        directory = _layer_dir_name(archive, step_dir, layer.name)
        if directory is None:
            continue
        attr_text = _read_optional(archive, archive.layer_file(step_dir, directory, "attrlist"))
        if not attr_text:
            continue
        layer_attrs = attr_mod.parse_attrlist(attr_text)
        attr_units = normalize_units(layer_attrs.get("UNITS") or step_units)
        attr_mod.apply_layer_attributes(layer, layer_attrs, attr_units)

    stackup = matrix.board_layers
    misc_layers = matrix.misc_layers
    if stackup:
        missing = [layer.name for layer in stackup if not layer.thickness]
        if len(missing) == len(stackup):
            _warn(
                warnings,
                "stackup has no thickness/dielectric data (matrix and layer "
                "attrlists omitted it); Board.thickness data is unknown",
            )
        elif missing:
            _warn(
                warnings,
                f"thickness missing for {len(missing)} layer(s): {', '.join(missing[:6])}"
                + (" ..." if len(missing) > 6 else ""),
            )

    # ---- feature/symbol machinery -------------------------------------
    symbol_loader = _make_symbol_loader(archive, step_units, warnings)
    parsed_cache: dict[str, feature_mod.ParsedFeatures] = {}

    def parsed_layer(layer: Layer) -> feature_mod.ParsedFeatures | None:
        key = layer.name.casefold()
        if key in parsed_cache:
            return parsed_cache[key]
        directory = _layer_dir_name(archive, step_dir, layer.name)
        if directory is None:
            _warn(warnings, f"matrix layer {layer.name!r} has no directory in step {step_name!r}")
            return None
        path = archive.layer_file(step_dir, directory, "features")
        text = _read_optional(archive, path)
        if text is None:
            _warn(warnings, f"layer {layer.name!r} has no features file")
            return None
        parsed = feature_mod.parse_feature_file(text, step_units, symbol_loader, warnings)
        parsed_cache[key] = parsed
        return parsed

    copper_layers: dict[str, CopperLayer] = {}
    for layer in stackup:
        if not layer.is_copper:
            continue
        parsed = parsed_layer(layer)
        if parsed is None:
            copper_layers[layer.name] = CopperLayer(name=layer.name, polarity=layer.polarity)
            continue
        copper_layers[layer.name] = CopperLayer(
            name=layer.name,
            features=parsed.features,
            attributes=dict(layer.attributes),
            polarity=layer.polarity,
        )

    # ---- netlist -------------------------------------------------------
    netlist_path = _first_existing(
        archive,
        [
            f"steps/{step_dir}/netlists/refnet/netlist",
            f"steps/{step_dir}/netlists/cadnet/netlist",
            f"steps/{step_dir}/netlist",
        ],
    )
    netlist_text = _read_optional(archive, netlist_path)
    if netlist_text is None:
        warnings.append(f"netlist not found in step {step_name!r}")
        nets: list[Net] = []
    else:
        nets = parse_netlist(netlist_text, step_units, warnings).nets

    # ---- components ----------------------------------------------------
    components: list[Component] = []
    component_layers: list[Layer] = [
        layer for layer in matrix.layers if layer.type is LayerType.COMPONENT
    ]
    if not component_layers:
        for actual in archive.layer_names(step_dir):
            if actual.casefold().startswith(("comp_+_", "comp_+")):
                component_layers.append(Layer(name=actual, type=LayerType.COMPONENT))
    eda_text = _read_optional(archive, archive.find(f"steps/{step_dir}/eda/data"))
    packages: dict[int, PackageInfo] = (
        parse_eda_packages(eda_text, step_units, warnings) if eda_text else {}
    )

    for layer in component_layers:
        directory = _layer_dir_name(archive, step_dir, layer.name)
        if directory is None:
            directory = layer.name
        path = archive.layer_file(step_dir, directory, "components") or archive.layer_file(
            step_dir, directory, "components2"
        )
        text = _read_optional(archive, path)
        if not text:
            continue
        lower = layer.name.casefold()
        if "top" in lower:
            side = "top"
        elif "bot" in lower or "bottom" in lower:
            side = "bottom"
        else:
            side = "unknown"
        parsed_components = parse_components(text, step_units, side, layer.name, warnings)
        components.extend(parsed_components.components)

    for component in components:
        if component.package and component.package_index in packages:
            packages[component.package_index].name = component.package
    attach_packages(components, packages)

    # Attach component pins to nets.  TOP net indices refer to the NET order in
    # eda/data, which is not guaranteed to match the cadnet serial numbers
    # (KiCad's exporter lists extra nets there), so remap by net name first.
    if eda_text:
        eda_net_names = parse_eda_net_names(eda_text)
        if eda_net_names:
            net_by_name: dict[str, int] = {}
            for net in nets:
                if not net.is_none:
                    net_by_name.setdefault(net.name, net.index)
            remapped = remap_pin_net_indices(components, eda_net_names, net_by_name)
            if remapped:
                warnings.append(
                    f"remapped {remapped} component pin(s) from eda/data NET order "
                    "to cadnet net numbers"
                )
    pin_owner: dict[int, str] = {}
    for component in components:
        for pin in component.pins:
            pin_owner[id(pin)] = component.refdes
    nets_by_index = {net.index: net for net in nets}
    max_index = max(nets_by_index, default=-1)

    for index, pins in net_pin_map(components, max_index + 1).items():
        net = nets_by_index.get(index)
        if net is None or net.is_none:
            continue
        for pin in pins:
            net.pins.append(
                NetPin(
                    refdes=pin_owner.get(id(pin), ""),
                    pin=pin.number,
                    x=pin.x,
                    y=pin.y,
                    net_index=index,
                )
            )

    # ---- vias / slots --------------------------------------------------
    vias: list[Via] = []
    slots: list[SlotFeature] = []
    net_points = _net_point_index(nets)
    for layer in stackup:
        if not layer.is_drill:
            continue
        parsed = parsed_layer(layer)
        if parsed is None:
            continue
        tools: dict[int, tuple[float, str | None]] = {}
        directory = _layer_dir_name(archive, step_dir, layer.name)
        if directory:
            tool_text = _read_optional(archive, archive.layer_file(step_dir, directory, "tools"))
            if tool_text:
                tools = _parse_tools(tool_text, step_units)
        layer_vias, layer_slots = _drill_features_to_vias(
            layer, parsed, tools, stackup, warnings, net_points
        )
        vias.extend(layer_vias)
        slots.extend(layer_slots)

    # ---- outline -------------------------------------------------------
    outline = _find_board_outline(
        archive,
        step_dir,
        step_units,
        symbol_loader,
        stackup,
        misc_layers,
        warnings,
        parsed_cache,
    )
    if outline is None:
        warnings.append("no board outline/profile found")
    elif not outline.islands:
        warnings.append("board outline has no island contour")

    # ---- assemble ------------------------------------------------------
    version_parts = [info.get("ODB_VERSION_MAJOR"), info.get("ODB_VERSION_MINOR")]
    odb_version = ".".join(part for part in version_parts if part) or None
    board = Board(
        name=info.get("JOB_NAME") or archive.job_name,
        source=source,
        step=step_name,
        step_directory=step_dir,
        units="mm",
        odb_version=odb_version,
        outline=outline,
        stackup=stackup,
        misc_layers=misc_layers,
        copper_layers=copper_layers,
        vias=vias,
        slots=slots,
        nets=nets,
        components=components,
        attributes=dict(product_attrs),
        metadata=info,
        warnings=[],
        steps=available_steps,
    )

    thickness = attr_mod.board_thickness_from_attributes(product_attrs, product_units)
    if thickness is not None:
        board.attributes[".board_thickness_mm"] = thickness
        if not board.has_thickness_data:
            _warn(
                warnings,
                f"using product attribute .board_thickness={thickness:.3f} mm; "
                "per-layer thickness is unavailable",
            )

    board.warnings = list(dict.fromkeys(warnings))
    return board
