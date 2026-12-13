"""Map snapped board regions to openEMS lumped ports.

A port is a short vertical lumped element between the copper at the picked
region and the nearest copper reference layer below or above.  On the 2-layer
test board that is a via-less vertical edge from an ``F.CU`` trace down to the
``B.CU`` ground plane.

Probe regions on a plane with no copper on the reference layer get a small
local copper patch on that layer; the 50 ohm probe then measures the potential
difference between the plane and the patch.  This is the M1 "ground probe"
mechanism.

All coordinates are millimetres.  Ports are passive/reference-impedance
normalised to :attr:`Port.resistance_ohm` (default 50 ohm).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from openemc.board.geometry import trace_polylines
from openemc.board.regions import Region, snap_point
from openemc.board.stackup import Stackup
from openemc.odb.model import Board

Point3 = tuple[float, float, float]

#: Port kinds understood by the runner and the FDTD script.
PORT_KINDS = ("excite", "probe")

#: Region kinds mapped to an excited port.
EXCITE_REGION_KINDS = ("injection", "source", "excite")

#: Default series resistance at every port, in ohms.
DEFAULT_RESISTANCE_OHM = 50.0

#: Smallest port footprint (in-plane square side), in millimetres.
MIN_PORT_SIZE_MM = 0.2

#: Largest port footprint (in-plane square side), in millimetres.
MAX_PORT_SIZE_MM = 2.0

#: Default copper-proximity tolerance for the reference-layer check, in mm.
COPPER_TOLERANCE_MM = 0.05


@dataclass(frozen=True)
class Patch:
    """A local copper patch added as the reference conductor of a probe port."""

    x_mm: float
    y_mm: float
    z_mm: float
    size_mm: float
    layer: str

    def as_dict(self) -> dict[str, float | str]:
        """Return a JSON-friendly representation (mm)."""

        return {
            "x_mm": self.x_mm,
            "y_mm": self.y_mm,
            "z_mm": self.z_mm,
            "size_mm": self.size_mm,
            "layer": self.layer,
        }


@dataclass(frozen=True)
class Port:
    """A lumped openEMS port derived from a simulation region.

    Attributes
    ----------
    number:
        1-based port number used by openEMS (also the probe-file suffix).
    name:
        Human-readable port name.
    kind:
        ``"excite"`` (driven) or ``"probe"`` (passive observation port).
    start_mm, stop_mm:
        Opposite corners of the lumped-element box in millimetres.  The
        excitation direction is always ``"z"``; the two other axes carry the
        port footprint.
    resistance_ohm:
        Reference/series resistance in ohms.
    net, layer:
        Net and copper layer the port attaches to.
    reference_layer:
        Copper layer forming the return conductor.
    patch:
        Copper patch added when the return conductor is synthesised.
    region:
        Original snapped region, for provenance.
    """

    number: int
    name: str
    kind: str
    start_mm: Point3
    stop_mm: Point3
    resistance_ohm: float = DEFAULT_RESISTANCE_OHM
    net: str | None = None
    layer: str | None = None
    reference_layer: str | None = None
    patch: Patch | None = None
    direction: str = "z"
    region: Region | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.kind not in PORT_KINDS:
            raise ValueError(f"port kind must be one of {PORT_KINDS}, got {self.kind!r}")
        if self.direction not in ("x", "y", "z"):
            raise ValueError(f"unsupported port direction {self.direction!r}")
        if self.resistance_ohm <= 0.0:
            raise ValueError("port resistance must be positive")
        if self.start_mm[2] == self.stop_mm[2]:
            raise ValueError("port start and stop must differ in z")

    @property
    def excited(self) -> bool:
        """True when this port is driven by the FDTD source."""

        return self.kind == "excite"

    @property
    def excite_amplitude(self) -> float:
        """openEMS ``excite`` argument (1 for sources, 0 for probes)."""

        return 1.0 if self.excited else 0.0

    @property
    def span_mm(self) -> float:
        """Vertical separation between the two conductors in millimetres."""

        return abs(self.stop_mm[2] - self.start_mm[2])

    @property
    def size_mm(self) -> tuple[float, float]:
        """In-plane footprint ``(x, y)`` in millimetres."""

        return (
            abs(self.stop_mm[0] - self.start_mm[0]),
            abs(self.stop_mm[1] - self.start_mm[1]),
        )

    @property
    def center_xy_mm(self) -> tuple[float, float]:
        """Centre of the in-plane footprint in millimetres."""

        return (
            (self.start_mm[0] + self.stop_mm[0]) / 2.0,
            (self.start_mm[1] + self.stop_mm[1]) / 2.0,
        )

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-friendly representation used by the FDTD script."""

        return {
            "number": self.number,
            "name": self.name,
            "kind": self.kind,
            "start_mm": list(self.start_mm),
            "stop_mm": list(self.stop_mm),
            "direction": self.direction,
            "resistance_ohm": self.resistance_ohm,
            "excite": self.excite_amplitude,
            "net": self.net,
            "layer": self.layer,
            "reference_layer": self.reference_layer,
            "patch": self.patch.as_dict() if self.patch is not None else None,
        }


def _layer_sheets(board: Board, stackup: Stackup) -> dict[str, float]:
    """Map copper-layer name to its modelled sheet z in millimetres."""

    sheets: dict[str, float] = {}
    for name in board.copper_layers:
        metal = stackup.metal_layer(name)
        if metal is not None:
            sheets[name] = metal.center_z
    return sheets


def _copper_at(
    board: Board,
    layer: str,
    x: float,
    y: float,
    stackup: Stackup,
    tolerance: float,
) -> bool:
    """True when copper of *layer* covers/nearly covers ``(x, y)``."""

    snap = snap_point(
        board,
        x,
        y,
        threshold=tolerance,
        layer=layer,
        stackup=stackup,
        net_tolerance=tolerance,
    )
    return snap is not None and snap.layer is not None and snap.layer.casefold() == layer.casefold()


def _local_trace_width(
    board: Board,
    layer: str,
    x: float,
    y: float,
    *,
    tolerance: float,
) -> float | None:
    """Return the width of the trace at ``(x, y)`` on *layer*, if any."""

    best: tuple[float, float] | None = None
    for polyline in trace_polylines(board, layer):
        distance, _nx, _ny = polyline.distance_to(x, y)
        if distance <= max(polyline.width / 2.0, tolerance) and (
            best is None or distance < best[0]
        ):
            best = (distance, polyline.width)
    return best[1] if best is not None else None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _reference_choice(
    board: Board,
    stackup: Stackup,
    layer: str,
    x: float,
    y: float,
    *,
    tolerance: float,
) -> tuple[str, bool]:
    """Return ``(reference_layer, needs_patch)`` for a port on *layer*.

    The nearest other copper layer with copper at the point wins.  When none
    has copper there, the nearest layer is used and the caller must synthesise
    a patch (probe ports only).
    """

    sheets = _layer_sheets(board, stackup)
    if layer not in sheets:
        raise ValueError(f"layer {layer!r} has no stackup metal layer")
    layer_z = sheets[layer]
    ordered = sorted(
        ((name, abs(z - layer_z)) for name, z in sheets.items() if name != layer),
        key=lambda item: item[1],
    )
    if not ordered:
        raise ValueError(
            f"layer {layer!r} is the only copper layer; a two-conductor port is impossible"
        )
    for name, _distance in ordered:
        if _copper_at(board, name, x, y, stackup, tolerance):
            return name, False
    return ordered[0][0], True


def _region_kind(region: Region) -> str:
    return "excite" if region.kind.strip().lower() in EXCITE_REGION_KINDS else "probe"


def ports_from_regions(
    board: Board,
    stackup: Stackup,
    regions: Iterable[Region],
    *,
    resistance_ohm: float = DEFAULT_RESISTANCE_OHM,
    min_size_mm: float = MIN_PORT_SIZE_MM,
    max_size_mm: float = MAX_PORT_SIZE_MM,
    copper_tolerance_mm: float = COPPER_TOLERANCE_MM,
) -> list[Port]:
    """Convert snapped regions into lumped ports.

    Parameters
    ----------
    board, stackup:
        Board geometry and its z-aware stackup (millimetres).
    regions:
        Regions produced by :func:`openemc.board.regions.regions_from_points`.
        Unsnapped regions and regions without a copper layer are rejected.
    resistance_ohm:
        Series/reference impedance for all ports, in ohms.
    min_size_mm, max_size_mm:
        Bounds on the in-plane port footprint (square side), in millimetres.
    copper_tolerance_mm:
        Distance in millimetres within which a layer counts as copper at the
        port location.

    Returns
    -------
    list[Port]
        Ports numbered from 1 in input order.

    Raises
    ------
    ValueError
        If a region is unsnapped, has no copper layer, or a source region has
        no reference copper and cannot use a probe patch.
    """

    sheets = _layer_sheets(board, stackup)
    if not sheets:
        raise ValueError("board has no copper layers matched by the stackup")

    ports: list[Port] = []
    for index, region in enumerate(regions):
        name = region.name or f"P{index + 1}"
        if not region.snapped:
            raise ValueError(
                f"region {name!r} is not snapped to copper; pick a point on a pad, trace or plane"
            )
        layer = region.layer
        if layer is None or layer.casefold() not in {key.casefold() for key in sheets}:
            raise ValueError(
                f"region {name!r} has no usable copper layer (got {region.layer!r}); "
                "restrict the pick to a copper layer"
            )
        canonical_layer = next(key for key in sheets if key.casefold() == layer.casefold())

        if not _copper_at(board, canonical_layer, region.x, region.y, stackup, copper_tolerance_mm):
            raise ValueError(
                f"region {name!r} at ({region.x:.3f}, {region.y:.3f}) mm does not lie on copper "
                f"of layer {canonical_layer!r}"
            )

        reference_layer, needs_patch = _reference_choice(
            board,
            stackup,
            canonical_layer,
            region.x,
            region.y,
            tolerance=copper_tolerance_mm,
        )
        kind = _region_kind(region)
        if needs_patch and kind == "excite":
            raise ValueError(
                f"source region {name!r} on {canonical_layer!r} has no copper on the reference "
                f"layer {reference_layer!r} at ({region.x:.3f}, {region.y:.3f}) mm; "
                "place the source on a trace/pad over a plane"
            )

        width = _local_trace_width(
            board,
            canonical_layer,
            region.x,
            region.y,
            tolerance=copper_tolerance_mm,
        )
        if width is not None:
            footprint = _clamp(width, min_size_mm, max_size_mm)
        else:
            footprint = _clamp(2.0 * max(region.radius, 0.0), min_size_mm, max_size_mm)

        half = footprint / 2.0
        layer_z = sheets[canonical_layer]
        reference_z = sheets[reference_layer]
        start = (region.x - half, region.y - half, layer_z)
        stop = (region.x + half, region.y + half, reference_z)

        patch: Patch | None = None
        if needs_patch:
            patch = Patch(
                x_mm=region.x,
                y_mm=region.y,
                z_mm=reference_z,
                size_mm=footprint,
                layer=reference_layer,
            )

        ports.append(
            Port(
                number=index + 1,
                name=name,
                kind=kind,
                start_mm=start,
                stop_mm=stop,
                resistance_ohm=resistance_ohm,
                net=region.net,
                layer=canonical_layer,
                reference_layer=reference_layer,
                patch=patch,
                region=region,
            )
        )

    if not ports:
        raise ValueError("at least one region is required to build a port")
    return ports


def ports_from_points(
    board: Board,
    stackup: Stackup,
    picks: Sequence[object],
    *,
    threshold_mm: float = 1.0,
    resistance_ohm: float = DEFAULT_RESISTANCE_OHM,
) -> list[Port]:
    """Convenience wrapper: snap pick points and return ports.

    *picks* accepts the same forms as
    :func:`openemc.board.regions.regions_from_points`.  This helper exists for
    scripts and tests; the pipeline usually snaps interactively first.
    """

    from openemc.board.regions import regions_from_points

    regions = regions_from_points(
        board,
        picks,
        threshold=threshold_mm,
        stackup=stackup,
    )
    return ports_from_regions(
        board,
        stackup,
        regions,
        resistance_ohm=resistance_ohm,
    )


def port_transit_time_s(port_a: Port, port_b: Port, epsilon_r: float = 1.0) -> float:
    """Approximate signal transit time between two ports in seconds.

    Uses the straight-line xy distance and a homogeneous effective
    permittivity; handy for sizing :class:`RunOptions.end_time_s` in tests.
    """

    xa, ya = port_a.center_xy_mm
    xb, yb = port_b.center_xy_mm
    distance_mm = math.hypot(xb - xa, yb - ya)
    speed_m_s = 299_792_458.0 / math.sqrt(max(epsilon_r, 1.0))
    return distance_mm * 1e-3 / speed_m_s


__all__ = [
    "COPPER_TOLERANCE_MM",
    "DEFAULT_RESISTANCE_OHM",
    "EXCITE_REGION_KINDS",
    "MAX_PORT_SIZE_MM",
    "MIN_PORT_SIZE_MM",
    "PORT_KINDS",
    "Patch",
    "Port",
    "port_transit_time_s",
    "ports_from_points",
    "ports_from_regions",
]
