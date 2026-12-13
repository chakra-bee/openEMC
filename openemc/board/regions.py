"""Named simulation regions and pick-to-copper snapping.

The 3D viewer eventually hands us a click point in board millimetres.  This
module binds that point to the nearest copper feature/pad/via/net and produces
a :class:`Region` that the EM/SPICE stages can use as an injection or
observation location.

Everything here is pure Python and works on the simulator-agnostic
:class:`openemc.odb.model.Board`; no viewer or simulator imports are needed.
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from openemc.odb.model import ArcFeature, Board, LineFeature, Net, PadFeature, Via

from .geometry import (
    PolygonShape,
    feature_polyline,
    pad_polygon,
    surface_polygons,
)
from .stackup import Stackup, stackup_from_board

#: The three region kinds used by the workflow.  Free-form kinds are tolerated.
REGION_KINDS = ("injection", "observation", "probe")


@dataclass(frozen=True)
class Region:
    """A named point/disk on the board used as an EM source or probe.

    Attributes
    ----------
    name:
        User-facing identifier, e.g. ``"ESD_IN"``.
    kind:
        ``"injection"``, ``"observation"`` or ``"probe"``.
    x, y:
        Board coordinates in millimetres.  When snapping succeeded these are the
        nearest point on the matched copper feature.
    z_hint:
        Optional height in millimetres.  It is filled from the matched layer's
        stackup mid-plane when a stackup is supplied.
    layer:
        Matched copper layer name, if any.
    net:
        Matched net name, if any.
    radius:
        Region radius in millimetres used by downstream ports/probes.
    component, pin:
        Matched component/pin, if the snap landed on a pad or pin.
    distance:
        Original pick-to-feature distance in millimetres.
    snapped:
        True when a copper feature/net was found within the threshold.
    """

    name: str
    kind: str
    x: float
    y: float
    z_hint: float | None = None
    layer: str | None = None
    net: str | None = None
    radius: float = 0.5
    component: str | None = None
    pin: str | None = None
    distance: float = 0.0
    snapped: bool = False

    @property
    def z(self) -> float | None:
        """Alias for :attr:`z_hint` in millimetres."""

        return self.z_hint


@dataclass(frozen=True)
class SnapResult:
    """Result of snapping a raw pick point to board copper."""

    x: float
    y: float
    distance: float = 0.0
    layer: str | None = None
    net: str | None = None
    kind: str = "none"
    component: str | None = None
    pin: str | None = None
    z: float | None = None
    label: str = ""


@dataclass(frozen=True)
class Pick:
    """A raw pick request before snapping.

    ``Pick(x, y)`` is the minimal form; the remaining fields are optional.
    """

    x: float
    y: float
    name: str | None = None
    kind: str = "probe"
    z_hint: float | None = None
    layer: str | None = None
    radius: float = 0.5


PickInput = Pick | Sequence[object] | Mapping[str, Any]


@dataclass(frozen=True)
class _Candidate:
    """Internal snap candidate; lower priority wins ties."""

    distance: float
    priority: int
    x: float
    y: float
    layer: str | None
    net: str | None
    kind: str
    component: str | None = None
    pin: str | None = None
    label: str = ""


def _distance(x0: float, y0: float, x1: float, y1: float) -> float:
    return math.hypot(x1 - x0, y1 - y0)


def _anchor_entries(
    board: Board,
    net: Net,
) -> list[tuple[float, float, str | None, str | None]]:
    """Return ``(x, y, refdes, pin)`` anchors for a net.

    ODB++ netlists are inconsistent about where pin coordinates live: some
    exporters write them as netlist points, some as net pins, and some only as
    component pins with a ``net_index``.  All three are merged here.
    """

    entries: list[tuple[float, float, str | None, str | None]] = []
    index_by_position: dict[tuple[float, float], int] = {}

    def add(x: float, y: float, refdes: str | None, pin: str | None) -> None:
        key = (float(x), float(y))
        index = index_by_position.get(key)
        if index is None:
            index_by_position[key] = len(entries)
            entries.append((float(x), float(y), refdes, pin))
        elif entries[index][2] is None and refdes is not None:
            entries[index] = (float(x), float(y), refdes, pin)

    for point in net.points:
        add(point.x, point.y, None, None)
    for pin in net.pins:
        add(pin.x, pin.y, pin.refdes, pin.pin)
    for component in board.components:
        for component_pin in component.pins:
            if component_pin.net_index == net.index:
                add(component_pin.x, component_pin.y, component.refdes, component_pin.number)
    return entries


@dataclass(frozen=True)
class _NetAnchor:
    """One point carrying a net name, used for nearest-anchor lookups."""

    x: float
    y: float
    net: str
    refdes: str | None = None
    pin: str | None = None


class _NetAnchorIndex:
    """Uniform-grid spatial index over every netlist anchor of a board.

    Boards with hundreds of nets and thousands of net points make the obvious
    "scan every anchor" lookup quadratic: inferring a large plane's net alone
    probes thousands of vias/pads, and each probe used to rebuild and scan all
    net anchors.  Anchors are bucketed into 1 mm cells so a query only visits
    the few cells within its tolerance.
    """

    #: Grid cell size in millimetres.
    CELL_MM = 1.0

    def __init__(self, board: Board) -> None:
        unique: dict[tuple[str, float, float], _NetAnchor] = {}
        for net in board.nets:
            if net.is_none:
                continue
            for x, y, refdes, pin in _anchor_entries(board, net):
                key = (net.name, float(x), float(y))
                previous = unique.get(key)
                if previous is None or (previous.refdes is None and refdes is not None):
                    unique[key] = _NetAnchor(float(x), float(y), net.name, refdes, pin)
        self._grid: dict[tuple[int, int], list[_NetAnchor]] = {}
        for anchor in unique.values():
            cell = (math.floor(anchor.x / self.CELL_MM), math.floor(anchor.y / self.CELL_MM))
            self._grid.setdefault(cell, []).append(anchor)

    def nearest(
        self,
        x: float,
        y: float,
        tolerance: float,
    ) -> tuple[float, str, str | None, str | None] | None:
        """Return ``(distance, net, refdes, pin)`` for the closest anchor."""

        if tolerance < 0.0:
            return None
        reach = math.ceil(tolerance / self.CELL_MM) if tolerance > 0.0 else 0
        center_x = math.floor(x / self.CELL_MM)
        center_y = math.floor(y / self.CELL_MM)
        best: tuple[float, str, str | None, str | None] | None = None
        for cell_x in range(center_x - reach, center_x + reach + 1):
            for cell_y in range(center_y - reach, center_y + reach + 1):
                for anchor in self._grid.get((cell_x, cell_y), ()):
                    distance = _distance(x, y, anchor.x, anchor.y)
                    if distance > tolerance:
                        continue
                    if best is None or distance < best[0]:
                        best = (distance, anchor.net, anchor.refdes, anchor.pin)
        return best


#: Small LRU of anchor indexes keyed by board identity.  The board is kept in
#: the value so a recycled ``id()`` cannot serve a stale index.
_ANCHOR_INDEX_CACHE: OrderedDict[int, tuple[Board, _NetAnchorIndex]] = OrderedDict()
_ANCHOR_INDEX_CACHE_SIZE = 4


def _anchor_index(board: Board) -> _NetAnchorIndex:
    """Return the cached spatial index of *board*'s net anchors."""

    key = id(board)
    entry = _ANCHOR_INDEX_CACHE.get(key)
    if entry is not None and entry[0] is board:
        _ANCHOR_INDEX_CACHE.move_to_end(key)
        return entry[1]
    index = _NetAnchorIndex(board)
    _ANCHOR_INDEX_CACHE[key] = (board, index)
    _ANCHOR_INDEX_CACHE.move_to_end(key)
    while len(_ANCHOR_INDEX_CACHE) > _ANCHOR_INDEX_CACHE_SIZE:
        _ANCHOR_INDEX_CACHE.popitem(last=False)
    return index


def _nearest_net_anchor(
    board: Board,
    x: float,
    y: float,
    tolerance: float = 0.05,
) -> tuple[str | None, str | None, str | None]:
    """Return ``(net, refdes, pin)`` of the closest netlist anchor within tolerance."""

    best = _anchor_index(board).nearest(x, y, tolerance)
    if best is None:
        return None, None, None
    return best[1], best[2], best[3]


def _infer_net_from_endpoints(
    board: Board,
    endpoints: Sequence[tuple[float, float]],
    tolerance: float,
) -> str | None:
    """Bind a trace to the net whose anchor is closest to either endpoint."""

    index = _anchor_index(board)
    best: tuple[float, str] | None = None
    for x, y in endpoints:
        nearest = index.nearest(x, y, tolerance)
        if nearest is not None and (best is None or nearest[0] < best[0]):
            best = (nearest[0], nearest[1])
    return best[1] if best is not None else None


def _infer_surface_net(
    board: Board,
    layer_name: str,
    shape: PolygonShape,
    tolerance: float,
) -> str | None:
    """Infer a plane's net from the vias/pads that land inside it.

    A filled ODB++ surface has no net attribute.  For a ground/power plane the
    vias and same-layer pads inside the polygon are the best local evidence.
    """

    votes: Counter[str] = Counter()
    xmin, ymin, xmax, ymax = shape.bbox

    def inside(x: float, y: float) -> bool:
        # Bounding-box reject first: polygon containment is O(vertices) and a
        # large plane covers thousands of vias/pads on a real board.
        return xmin <= x <= xmax and ymin <= y <= ymax and shape.contains(x, y)

    for via in board.vias:
        if not inside(via.x, via.y):
            continue
        net = via.net or _nearest_net_anchor(board, via.x, via.y, tolerance)[0]
        if net:
            votes[net] += 1

    copper_layer = board.copper_layer(layer_name)
    if copper_layer is not None:
        for pad in copper_layer.pads:
            if not inside(pad.position.x, pad.position.y):
                continue
            net = _nearest_net_anchor(board, pad.position.x, pad.position.y, tolerance)[0]
            if net:
                votes[net] += 1

    if not votes:
        return None
    return votes.most_common(1)[0][0]


def _is_via_pad(pad: PadFeature) -> bool:
    usage = str(pad.attributes.get(".pad_usage", "")).strip().lower()
    geometry = str(pad.attributes.get(".geometry", "")).upper()
    return usage in ("1", "via") or geometry.startswith("VIA")


def _matching_via(board: Board, x: float, y: float) -> Via | None:
    for via in board.vias:
        if _distance(x, y, via.x, via.y) <= 0.01:
            return via
    return None


def _via_outer_radius(board: Board, via: Via) -> float:
    radius = max(via.diameter, 0.0) / 2.0
    for copper_layer in board.copper_layers.values():
        for pad in copper_layer.pads:
            if _distance(via.x, via.y, pad.position.x, pad.position.y) > 0.01:
                continue
            box = pad.bbox
            radius = max(radius, box.width / 2.0, box.height / 2.0)
    return radius


def _via_reaches_layer(via: Via, layer_name: str) -> bool:
    wanted = layer_name.casefold()
    names = [name.casefold() for name in (via.from_layer, via.to_layer) if name is not None]
    return not names or wanted in names


def _candidates_for_copper(
    board: Board,
    x: float,
    y: float,
    *,
    threshold: float,
    layer: str | None,
    net_tolerance: float,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    wanted = layer.casefold() if layer is not None else None

    for layer_name, copper_layer in board.copper_layers.items():
        if wanted is not None and layer_name.casefold() != wanted:
            continue

        for pad in copper_layer.pads:
            shape = pad_polygon(pad, layer=layer_name)
            if shape is None:
                continue
            distance, nearest_x, nearest_y = shape.distance_to(x, y)
            if distance > threshold:
                continue

            if _is_via_pad(pad):
                via = _matching_via(board, pad.position.x, pad.position.y)
                net = via.net if via is not None and via.net else None
                component = pin = None
                if net is None:
                    net, component, pin = _nearest_net_anchor(
                        board, pad.position.x, pad.position.y, net_tolerance
                    )
                kind, priority = "via", 1
            else:
                net, component, pin = _nearest_net_anchor(
                    board, pad.position.x, pad.position.y, net_tolerance
                )
                kind, priority = "pad", 0

            candidates.append(
                _Candidate(
                    distance=distance,
                    priority=priority,
                    x=nearest_x,
                    y=nearest_y,
                    layer=layer_name,
                    net=net,
                    kind=kind,
                    component=component,
                    pin=pin,
                    label=pad.symbol,
                )
            )

        for feature in copper_layer.features:
            if not isinstance(feature, (LineFeature, ArcFeature)):
                continue
            polyline = feature_polyline(feature, layer=layer_name)
            if polyline is None:
                continue
            distance, nearest_x, nearest_y = polyline.distance_to(x, y)
            if distance > threshold:
                continue
            endpoints = (polyline.points[0], polyline.points[-1])
            net = _infer_net_from_endpoints(board, endpoints, net_tolerance)
            candidates.append(
                _Candidate(
                    distance=distance,
                    priority=2,
                    x=nearest_x,
                    y=nearest_y,
                    layer=layer_name,
                    net=net,
                    kind="trace",
                    label=f"width={polyline.width:.3f} mm",
                )
            )

        for surface in copper_layer.surfaces:
            for shape in surface_polygons(surface, layer=layer_name):
                distance, nearest_x, nearest_y = shape.distance_to(x, y)
                if distance > threshold:
                    continue
                net = _infer_surface_net(board, layer_name, shape, net_tolerance)
                candidates.append(
                    _Candidate(
                        distance=distance,
                        priority=3,
                        x=nearest_x,
                        y=nearest_y,
                        layer=layer_name,
                        net=net,
                        kind="surface",
                        label=f"area={shape.area:.3f} mm^2",
                    )
                )

    return candidates


def _via_candidates(
    board: Board,
    x: float,
    y: float,
    *,
    threshold: float,
    layer: str | None,
    net_tolerance: float,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for via in board.vias:
        if layer is not None and not _via_reaches_layer(via, layer):
            continue
        radius = _via_outer_radius(board, via)
        distance = max(0.0, _distance(x, y, via.x, via.y) - radius)
        if distance > threshold:
            continue
        net = via.net or _nearest_net_anchor(board, via.x, via.y, net_tolerance)[0]
        candidate_layer = layer or via.from_layer or via.to_layer
        candidates.append(
            _Candidate(
                distance=distance,
                priority=1,
                x=via.x,
                y=via.y,
                layer=candidate_layer,
                net=net,
                kind="via",
                label=f"drill={via.diameter:.3f} mm",
            )
        )
    return candidates


def _netpoint_candidates(
    board: Board,
    x: float,
    y: float,
    *,
    threshold: float,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for net in board.nets:
        if net.is_none:
            continue
        for pin in net.pins:
            distance = _distance(x, y, pin.x, pin.y)
            if distance <= threshold:
                candidates.append(
                    _Candidate(
                        distance=distance,
                        priority=4,
                        x=pin.x,
                        y=pin.y,
                        layer=None,
                        net=net.name,
                        kind="pin",
                        component=pin.refdes,
                        pin=pin.pin,
                        label=pin.name,
                    )
                )
        for point in net.points:
            distance = max(0.0, _distance(x, y, point.x, point.y) - point.radius)
            if distance <= threshold:
                candidates.append(
                    _Candidate(
                        distance=distance,
                        priority=4,
                        x=point.x,
                        y=point.y,
                        layer=None,
                        net=net.name,
                        kind="netpoint",
                        label="via" if point.via else "pad",
                    )
                )
    return candidates


def snap_point(
    board: Board,
    x: float,
    y: float,
    *,
    threshold: float = 1.0,
    layer: str | None = None,
    stackup: Stackup | None = None,
    net_tolerance: float = 1.0,
) -> SnapResult | None:
    """Snap a pick point to the nearest pad/via/trace/surface/net.

    Parameters
    ----------
    board:
        Normalized board to search.
    x, y:
        Pick coordinates in millimetres.
    threshold:
        Maximum distance in millimetres.  Points inside a pad/plane have
        distance zero regardless of the threshold.
    layer:
        Optional copper-layer filter (case-insensitive).
    stackup:
        Optional stackup used to fill :attr:`SnapResult.z`.
    net_tolerance:
        Distance in millimetres used when binding a feature to a net anchor.

    Returns
    -------
    SnapResult or None
        The best candidate, or ``None`` when nothing is within *threshold*.
    """

    candidates = _candidates_for_copper(
        board,
        x,
        y,
        threshold=threshold,
        layer=layer,
        net_tolerance=net_tolerance,
    )
    candidates.extend(
        _via_candidates(
            board,
            x,
            y,
            threshold=threshold,
            layer=layer,
            net_tolerance=net_tolerance,
        )
    )
    if layer is None:
        candidates.extend(_netpoint_candidates(board, x, y, threshold=threshold))

    if not candidates:
        return None

    candidate = min(candidates, key=lambda item: (item.distance, item.priority))
    z = None
    if stackup is not None and candidate.layer is not None:
        z = stackup.z_center(candidate.layer)
    return SnapResult(
        x=candidate.x,
        y=candidate.y,
        distance=candidate.distance,
        layer=candidate.layer,
        net=candidate.net,
        kind=candidate.kind,
        component=candidate.component,
        pin=candidate.pin,
        z=z,
        label=candidate.label,
    )


def _normalize_pick(pick: PickInput, index: int, default_kind: str) -> Pick:
    """Convert the accepted pick forms into a :class:`Pick`."""

    if isinstance(pick, Pick):
        return pick

    if isinstance(pick, Mapping):
        x = float(pick["x"])
        y = float(pick["y"])
        return Pick(
            x=x,
            y=y,
            name=str(pick["name"]) if pick.get("name") is not None else None,
            kind=str(pick.get("kind", default_kind)),
            z_hint=float(pick["z_hint"]) if pick.get("z_hint") is not None else None,
            layer=str(pick["layer"]) if pick.get("layer") is not None else None,
            radius=float(pick.get("radius", 0.5)),
        )

    if isinstance(pick, Sequence) and not isinstance(pick, (str, bytes)):
        values: list[Any] = list(pick)
        if len(values) == 2:
            return Pick(x=float(values[0]), y=float(values[1]), kind=default_kind)
        if len(values) == 3:
            return Pick(
                x=float(values[1]),
                y=float(values[2]),
                name=str(values[0]),
                kind=default_kind,
            )
        if len(values) == 4:
            return Pick(
                x=float(values[2]),
                y=float(values[3]),
                name=str(values[0]),
                kind=str(values[1]),
            )

    raise TypeError(
        f"pick must be a Pick, a mapping with x/y, or a 2/3/4-tuple (got {pick!r} for pick {index})"
    )


def regions_from_points(
    board: Board,
    picks: Iterable[PickInput],
    *,
    threshold: float = 1.0,
    stackup: Stackup | None = None,
    net_tolerance: float = 1.0,
    default_kind: str = "probe",
) -> list[Region]:
    """Snap a sequence of pick points and return :class:`Region` objects.

    Accepted pick forms::

        Pick(x=5, y=-10, name="ESD", kind="injection")
        (5, -10)
        ("ESD", 5, -10)
        ("ESD", "injection", 5, -10)
        {"x": 5, "y": -10, "name": "ESD", "kind": "injection"}

    A stackup is built from the board when one is not supplied, so regions get a
    ``z_hint`` at the matched layer's mid-plane.  Unsnapped picks are returned
    as regions with ``snapped=False`` and no net.
    """

    if stackup is None:
        stackup, _ = stackup_from_board(board)

    regions: list[Region] = []
    for index, raw_pick in enumerate(picks):
        pick = _normalize_pick(raw_pick, index, default_kind)
        name = pick.name or f"P{index + 1}"
        snap = snap_point(
            board,
            pick.x,
            pick.y,
            threshold=threshold,
            layer=pick.layer,
            stackup=stackup,
            net_tolerance=net_tolerance,
        )

        if snap is not None:
            z_hint = pick.z_hint if pick.z_hint is not None else snap.z
            regions.append(
                Region(
                    name=name,
                    kind=pick.kind,
                    x=snap.x,
                    y=snap.y,
                    z_hint=z_hint,
                    layer=pick.layer or snap.layer,
                    net=snap.net,
                    radius=pick.radius,
                    component=snap.component,
                    pin=snap.pin,
                    distance=snap.distance,
                    snapped=True,
                )
            )
            continue

        layer = pick.layer
        z_hint = pick.z_hint
        if z_hint is None and layer is not None:
            z_hint = stackup.z_center(layer)
        regions.append(
            Region(
                name=name,
                kind=pick.kind,
                x=pick.x,
                y=pick.y,
                z_hint=z_hint,
                layer=layer,
                radius=pick.radius,
                snapped=False,
            )
        )
    return regions


def describe_region(region: Region) -> str:
    """Return a compact human-readable description of *region*."""

    parts = [
        f"{region.kind} {region.name!r}",
        f"@ ({region.x:.3f}, {region.y:.3f}) mm",
    ]
    if region.z_hint is not None:
        parts.append(f"z={region.z_hint:.3f} mm")
    if region.layer:
        parts.append(f"layer={region.layer}")
    parts.append(f"net={region.net or 'none'}")
    parts.append(f"r={region.radius:.3f} mm")
    if region.component:
        pin = f"-{region.pin}" if region.pin else ""
        parts.append(f"pin={region.component}{pin}")
    parts.append("snapped" if region.snapped else "unsnapped")
    return " ".join(parts)


__all__ = [
    "REGION_KINDS",
    "Pick",
    "PickInput",
    "Region",
    "SnapResult",
    "describe_region",
    "regions_from_points",
    "snap_point",
]
