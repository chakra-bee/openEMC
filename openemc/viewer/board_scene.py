"""PyVista mesh construction for the 3D board view.

This module turns the normalized :class:`openemc.odb.model.Board` into simple
VTK/PyVista geometry:

* the board substrate is the extruded outline (falling back to the board
  bounding rectangle),
* every copper layer becomes one mesh of extruded trace ribbons, pad polygons
  and surface polygons at that layer's temporary z height,
* vias become cylinders spanning their start/end copper layers,
* components become boxes built from ``Component.package_bounds`` (falling
  back to a 5 x 5 x 1 mm default).

The renderer is intentionally tolerant: malformed/degenerate features are
skipped with a warning rather than aborting the whole scene.  It also does not
attempt boolean subtraction of negative (clearance) features yet.

Coordinates are millimetres.  ODB++ native x/y map directly to VTK x/y and
z is the board height.  Because ODB++ has +y up, a top-down VTK view may look
vertically mirrored compared with a mechanical CAD tool; native coordinates
are preserved for picking and downstream EM work.

z positions come from :mod:`openemc.viewer.render`, the temporary 2-layer
stackup shim, and will be swapped for ``openemc.board.stackup`` later.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pyvista as pv

from openemc.odb.model import (
    ArcFeature,
    BBox,
    Board,
    LineFeature,
    PadFeature,
    Point,
    Polarity,
    Polygon,
    SlotFeature,
    SurfaceFeature,
    TextFeature,
)

from .render import (
    DEFAULT_TRACE_WIDTH_MM,
    DEFAULT_VIA_DIAMETER_MM,
    ZProfile,
    copper_z_map,
    default_z_profile,
)

# ---------------------------------------------------------------------------
# Tuning defaults
# ---------------------------------------------------------------------------

DEFAULT_SUBSTRATE_COLOR = (0.16, 0.48, 0.29)  # FR-4 green
DEFAULT_SUBSTRATE_OPACITY = 0.35
DEFAULT_COPPER_COLOR = (0.85, 0.52, 0.20)  # bare/copper orange
DEFAULT_COPPER_OPACITY = 1.0
DEFAULT_VIA_COLOR = (0.72, 0.62, 0.38)  # plated barrel
DEFAULT_COMPONENT_COLOR = (0.22, 0.23, 0.25)  # dark grey epoxy
DEFAULT_COMPONENT_OPACITY = 1.0

#: Component body height used when the package has no 3D data (millimetres).
DEFAULT_COMPONENT_HEIGHT_MM = 1.0
#: Default component footprint when ``package_bounds`` is missing (millimetres).
DEFAULT_COMPONENT_SIZE_MM = 5.0
#: Triangle budget above which a warning is emitted and meshes are decimated.
DEFAULT_MAX_TRIANGLES = 200_000


# ---------------------------------------------------------------------------
# Small geometry helpers (pure PyVista, unit-testable)
# ---------------------------------------------------------------------------


def _dedupe_points(points: list[Point], tolerance: float = 1e-9) -> list[Point]:
    """Drop consecutive duplicate and closing points from a polygon/ring."""

    cleaned: list[Point] = []
    for point in points:
        if not cleaned or point.distance_to(cleaned[-1]) > tolerance:
            cleaned.append(point)
    if len(cleaned) > 1 and cleaned[0].distance_to(cleaned[-1]) <= tolerance:
        cleaned.pop()
    return cleaned


def polygon_polydata(points: list[Point], z: float, *, orient: bool = True) -> pv.PolyData | None:
    """Build a flat VTK polygon from *points* at height *z*.

    Returns ``None`` for degenerate input.  The winding is normalized to
    counter-clockwise (when *orient*) so extruded caps face outwards.
    """

    cleaned = _dedupe_points(list(points))
    if len(cleaned) < 3:
        return None
    if orient and Polygon(tuple(cleaned)).signed_area < 0.0:
        cleaned.reverse()
    coords = np.array([(point.x, point.y, z) for point in cleaned], dtype=float)
    faces = np.array([len(cleaned), *range(len(cleaned))], dtype=np.int64)
    try:
        return pv.PolyData(coords, faces=faces)
    except (ValueError, TypeError):
        return None


def extrude_polygon(points: list[Point], z_center: float, thickness: float) -> pv.PolyData | None:
    """Extrude a flat polygon centred on *z_center* by *thickness* millimetres."""

    thickness = max(float(thickness), 0.0)
    base = polygon_polydata(points, z_center - thickness / 2.0)
    if base is None:
        return None
    if thickness <= 0.0:
        return base
    try:
        return base.extrude((0.0, 0.0, thickness), capping=True)
    except (ValueError, RuntimeError):
        return None


def polyline_ribbon(
    points: list[Point],
    width: float,
    z_center: float,
    thickness: float,
) -> pv.PolyData | None:
    """Build a flat, constant-width ribbon along a 2D polyline and extrude it.

    This is used for both straight traces and arcs (arcs are pre-sampled into a
    polyline).  The ribbon is extruded by *thickness* around *z_center*.
    """

    cleaned = _dedupe_points(list(points))
    if len(cleaned) < 2:
        return None
    half = max(float(width), 0.0) / 2.0
    if half <= 0.0:
        return None

    left: list[Point] = []
    right: list[Point] = []
    for index, point in enumerate(cleaned):
        if index == 0:
            previous, following = point, cleaned[1]
        elif index == len(cleaned) - 1:
            previous, following = cleaned[-2], point
        else:
            previous, following = cleaned[index - 1], cleaned[index + 1]
        tx = following.x - previous.x
        ty = following.y - previous.y
        length = math.hypot(tx, ty)
        if length <= 1e-12:
            continue
        nx, ny = -ty / length, tx / length
        left.append(Point(point.x + nx * half, point.y + ny * half))
        right.append(Point(point.x - nx * half, point.y - ny * half))

    if len(left) < 2 or len(left) != len(right):
        return None

    thickness = max(float(thickness), 0.0)
    z_base = z_center - thickness / 2.0
    count = len(left)
    coords = [(point.x, point.y, z_base) for point in left]
    coords += [(point.x, point.y, z_base) for point in right]
    faces: list[int] = []
    for index in range(count - 1):
        # left[i], right[i], right[i+1], left[i+1] is CCW seen from +z.
        faces.extend([4, index, count + index, count + index + 1, index + 1])
    try:
        base = pv.PolyData(np.asarray(coords, dtype=float), faces=np.asarray(faces, dtype=np.int64))
    except (ValueError, TypeError):
        return None
    if thickness <= 0.0:
        return base
    try:
        return base.extrude((0.0, 0.0, thickness), capping=True)
    except (ValueError, RuntimeError):
        return None


def arc_points(feature: ArcFeature, max_step_deg: float = 12.0) -> list[Point]:
    """Sample an ODB++ arc feature into a polyline of points."""

    center = feature.center
    a0 = math.atan2(feature.start.y - center.y, feature.start.x - center.x)
    radius = max(feature.start.distance_to(center), 1e-12)
    coincidence = feature.start.distance_to(feature.end)
    if coincidence <= max(1e-9, radius * 1e-7):
        sweep = -2.0 * math.pi if feature.clockwise else 2.0 * math.pi
    else:
        a1 = math.atan2(feature.end.y - center.y, feature.end.x - center.x)
        if feature.clockwise:
            delta = a0 - a1
            while delta <= 0.0:
                delta += 2.0 * math.pi
            sweep = -delta
        else:
            delta = a1 - a0
            while delta <= 0.0:
                delta += 2.0 * math.pi
            sweep = delta
    step = math.radians(max(max_step_deg, 1.0))
    count = max(1, math.ceil(abs(sweep) / step))
    points = [
        Point(
            center.x + radius * math.cos(a0 + sweep * index / count),
            center.y + radius * math.sin(a0 + sweep * index / count),
        )
        for index in range(count + 1)
    ]
    # Use the exact endpoint to avoid tiny sampling drift.
    points[-1] = feature.end
    return points


def component_xy_bbox(component) -> BBox:
    """Absolute x/y bounding box of a placed component.

    ``Component.package_bounds`` is stored in the package's local frame (see
    the ODB++ component tests), so it is rotated by the component rotation and
    translated to the placement position here.  Mirrored footprints are not
    reflected yet; M0 uses an axis-aligned approximation.
    """

    bounds = component.package_bounds
    if bounds is None or bounds.is_empty() or bounds.width <= 0.0 or bounds.height <= 0.0:
        half = DEFAULT_COMPONENT_SIZE_MM / 2.0
        return BBox(component.x - half, component.y - half, component.x + half, component.y + half)

    corners = [
        Point(bounds.xmin, bounds.ymin),
        Point(bounds.xmax, bounds.ymin),
        Point(bounds.xmax, bounds.ymax),
        Point(bounds.xmin, bounds.ymax),
    ]
    if abs(component.rotation) > 1e-9:
        corners = [corner.rotated_clockwise(component.rotation) for corner in corners]
    origin = Point(component.x, component.y)
    return BBox.from_points(corner + origin for corner in corners)


def box_polydata(bounds: BBox, zmin: float, zmax: float) -> pv.PolyData | None:
    """Axis-aligned box between *zmin* and *zmax* as a PolyData surface."""

    if bounds.is_empty() or bounds.width <= 0.0 or bounds.height <= 0.0:
        return None
    if zmax < zmin:
        zmin, zmax = zmax, zmin
    if zmax - zmin <= 1e-12:
        return None
    try:
        box = pv.Box(bounds=(bounds.xmin, bounds.xmax, bounds.ymin, bounds.ymax, zmin, zmax))
    except (ValueError, TypeError):
        return None
    return box.extract_surface(algorithm="dataset_surface")


# ---------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------


class BoardScene:
    """Build and hold all PyVista meshes for one board.

    Construction is side-effect free apart from mesh building; no plotter or GL
    context is needed until :meth:`to_plotter` is called.  This makes the scene
    testable in headless environments.

    Parameters
    ----------
    board:
        Normalized board from :func:`openemc.odb.load`.
    substrate_color, substrate_opacity:
        Appearance of the FR-4 substrate.
    copper_color, copper_opacity:
        Appearance of every copper layer.
    via_color:
        Appearance of plated barrel cylinders.
    component_color, component_opacity:
        Appearance of component bodies.
    component_height:
        Body height in millimetres.
    default_trace_width:
        Width used when a line/slot has no usable width.
    max_triangles:
        Soft triangle budget; exceeding it warns and decimates copper meshes
        (or every mesh if non-copper geometry alone exceeds the budget).
    """

    def __init__(
        self,
        board: Board,
        *,
        substrate_color: tuple[float, float, float] = DEFAULT_SUBSTRATE_COLOR,
        substrate_opacity: float = DEFAULT_SUBSTRATE_OPACITY,
        copper_color: tuple[float, float, float] = DEFAULT_COPPER_COLOR,
        copper_opacity: float = DEFAULT_COPPER_OPACITY,
        via_color: tuple[float, float, float] = DEFAULT_VIA_COLOR,
        component_color: tuple[float, float, float] = DEFAULT_COMPONENT_COLOR,
        component_opacity: float = DEFAULT_COMPONENT_OPACITY,
        component_height: float = DEFAULT_COMPONENT_HEIGHT_MM,
        default_trace_width: float = DEFAULT_TRACE_WIDTH_MM,
        max_triangles: int = DEFAULT_MAX_TRIANGLES,
    ) -> None:
        self.board = board
        self.profile: ZProfile = default_z_profile(board)
        self.layer_z: dict[str, float] = copper_z_map(board, self.profile)
        self.substrate_color = substrate_color
        self.substrate_opacity = substrate_opacity
        self.copper_color = copper_color
        self.copper_opacity = copper_opacity
        self.via_color = via_color
        self.component_color = component_color
        self.component_opacity = component_opacity
        self.component_height = max(float(component_height), 0.0)
        self.default_trace_width = max(float(default_trace_width), 0.0)
        self.max_triangles = max(int(max_triangles), 1)

        self.warnings: list[str] = []
        self.actors: dict[str, Any] = {}
        #: Lengths of all straight/arc *copper traces* in millimetres.
        self.trace_lengths: list[float] = []
        self._negative_warned: set[str] = set()

        self.substrate = self._build_substrate()
        self.copper: dict[str, pv.PolyData] = self._build_copper()
        self.via_meshes: list[pv.PolyData] = self._build_vias()
        self.vias = self._merge(self.via_meshes)
        self.component_meshes = self._build_components()
        self.components = self._merge(self.component_meshes)
        self._enforce_polygon_budget()

    # -- public helpers --------------------------------------------------

    @property
    def copper_layer_names(self) -> list[str]:
        return list(self.copper)

    @property
    def copper_actor_count(self) -> int:
        return len(self.copper)

    @property
    def via_count(self) -> int:
        return len(self.via_meshes)

    @property
    def component_count(self) -> int:
        return len(self.component_meshes)

    @property
    def polygon_count(self) -> int:
        """Approximate polygon (cell) count over all rendered meshes."""

        return sum(int(mesh.n_cells) for _, mesh in self._render_meshes().items())

    @property
    def triangle_count(self) -> int:
        """Triangle count over all rendered meshes after triangulation.

        Copper meshes are polygon soups (extruded traces, pads and planes), so
        their cell count badly understates the triangles a GPU actually draws.
        This property triangulates each rendered mesh so the budget is checked
        against the real triangle load.
        """

        return sum(self._triangulated(mesh).n_cells for _, mesh in self._render_meshes().items())

    def _render_meshes(self) -> dict[str, pv.PolyData]:
        """Map stable actor keys to the meshes that will be rendered."""

        meshes: dict[str, pv.PolyData] = {}
        if self.substrate is not None:
            meshes["substrate"] = self.substrate
        for name, mesh in self.copper.items():
            meshes[f"copper:{name}"] = mesh
        if self.vias is not None:
            meshes["vias"] = self.vias
        if self.components is not None:
            meshes["components"] = self.components
        return meshes

    def _set_render_mesh(self, key: str, mesh: pv.PolyData) -> None:
        """Replace the rendered mesh stored under *key*."""

        if key == "substrate":
            self.substrate = mesh
        elif key == "vias":
            self.vias = mesh
        elif key == "components":
            self.components = mesh
        elif key.startswith("copper:"):
            self.copper[key.split(":", 1)[1]] = mesh

    def to_plotter(
        self,
        plotter=None,
        add_labels: bool = False,
        *,
        off_screen: bool = False,
        show_edges: bool = False,
    ):
        """Add the scene to a PyVista plotter and record actor handles.

        Passing an existing *plotter* lets the Qt app compose the 3D view with
        other panels later.  Actor handles are stored in :attr:`actors` keyed as
        ``"substrate"``, ``"copper:<layer>"``, ``"vias"`` and ``"components"``.
        """

        if plotter is None:
            plotter = pv.Plotter(off_screen=off_screen)
        self.actors = {}

        if self.substrate is not None:
            self.actors["substrate"] = plotter.add_mesh(
                self.substrate,
                color=self.substrate_color,
                opacity=self.substrate_opacity,
                name="substrate",
                show_edges=show_edges,
            )
        for name, mesh in self.copper.items():
            key = f"copper:{name}"
            self.actors[key] = plotter.add_mesh(
                mesh,
                color=self.copper_color,
                opacity=self.copper_opacity,
                name=key,
                show_edges=show_edges,
            )
        if self.vias is not None:
            self.actors["vias"] = plotter.add_mesh(
                self.vias,
                color=self.via_color,
                name="vias",
                show_edges=show_edges,
            )
        if self.components is not None:
            self.actors["components"] = plotter.add_mesh(
                self.components,
                color=self.component_color,
                opacity=self.component_opacity,
                name="components",
                show_edges=show_edges,
            )
        if add_labels:
            self._add_component_labels(plotter)
        plotter.reset_camera()
        return plotter

    # -- substrate -------------------------------------------------------

    def _outline_polygons(self) -> list[list[Point]]:
        outline = self.board.outline
        if outline is not None and outline.contours:
            polygons: list[list[Point]] = []
            for contour in outline.contours:
                if contour.is_hole:
                    self.warnings.append(
                        "board outline: hole contours are not subtracted from the substrate"
                    )
                    continue
                points = _dedupe_points(list(contour.flatten(10.0).points))
                if len(points) >= 3:
                    polygons.append(points)
            if polygons:
                return polygons

        bounds = self.board.bounds
        if bounds.is_empty() or bounds.width <= 0.0 or bounds.height <= 0.0:
            self.warnings.append("board bounds are empty; substrate uses a 10 x 10 mm placeholder")
            bounds = BBox(0.0, 0.0, 10.0, 10.0)
        else:
            self.warnings.append("board outline unavailable; substrate uses the bounds rectangle")
        return [
            [
                Point(bounds.xmin, bounds.ymin),
                Point(bounds.xmax, bounds.ymin),
                Point(bounds.xmax, bounds.ymax),
                Point(bounds.xmin, bounds.ymax),
            ]
        ]

    def _build_substrate(self) -> pv.PolyData | None:
        meshes: list[pv.PolyData] = []
        thickness = self.profile.board_thickness
        z_center = 0.0
        for points in self._outline_polygons():
            mesh = extrude_polygon(points, z_center, thickness)
            if mesh is not None:
                meshes.append(mesh)
        return self._merge(meshes)

    # -- copper ----------------------------------------------------------

    def _build_copper(self) -> dict[str, pv.PolyData]:
        result: dict[str, pv.PolyData] = {}
        for layer_name, copper_layer in self.board.copper_layers.items():
            z = self.layer_z.get(layer_name, 0.0)
            meshes: list[pv.PolyData] = []
            skipped = 0
            for feature in copper_layer.features:
                if feature.polarity is Polarity.NEGATIVE:
                    if layer_name not in self._negative_warned:
                        self.warnings.append(
                            f"{layer_name}: negative/clearance features are not subtracted yet"
                        )
                        self._negative_warned.add(layer_name)
                    skipped += 1
                    continue
                built = self._feature_meshes(feature, layer_name, z)
                if built:
                    meshes.extend(built)
                else:
                    skipped += 1
            if skipped:
                self.warnings.append(f"{layer_name}: {skipped} feature(s) skipped")
            merged = self._merge(meshes)
            if merged is not None:
                result[layer_name] = merged
        return result

    def _feature_meshes(self, feature, layer_name: str, z: float) -> list[pv.PolyData]:
        thickness = self.profile.copper_thickness
        if isinstance(feature, LineFeature):
            if feature.length <= 1e-9:
                self.warnings.append(f"{layer_name}: zero-length line at {feature.start}")
                return []
            width = feature.width if feature.width > 1e-9 else self.default_trace_width
            self.trace_lengths.append(feature.length)
            mesh = polyline_ribbon([feature.start, feature.end], width, z, thickness)
            return [mesh] if mesh is not None else []

        if isinstance(feature, ArcFeature):
            width = feature.width if feature.width > 1e-9 else self.default_trace_width
            points = arc_points(feature)
            self.trace_lengths.append(
                max(feature.start.distance_to(feature.center), 0.0) * self._sweep_radians(feature)
            )
            mesh = polyline_ribbon(points, width, z, thickness)
            return [mesh] if mesh is not None else []

        if isinstance(feature, PadFeature):
            if not feature.outline:
                self.warnings.append(
                    f"{layer_name}: pad {feature.symbol or '?'} at {feature.position} "
                    "has no outline; skipped"
                )
                return []
            if feature.holes:
                self.warnings.append(
                    f"{layer_name}: pad {feature.symbol or '?'} at {feature.position} "
                    "has drill holes; not subtracted"
                )
            mesh = extrude_polygon(list(feature.outline), z, thickness)
            return [mesh] if mesh is not None else []

        if isinstance(feature, SurfaceFeature):
            meshes: list[pv.PolyData] = []
            for polygon in feature.polygons(10.0):
                if polygon.is_hole:
                    self.warnings.append(f"{layer_name}: surface hole contour skipped")
                    continue
                mesh = extrude_polygon(list(polygon.points), z, thickness)
                if mesh is not None:
                    meshes.append(mesh)
            return meshes

        if isinstance(feature, SlotFeature):
            if feature.start.distance_to(feature.end) <= 1e-9:
                return []
            width = feature.width if feature.width > 1e-9 else self.default_trace_width
            mesh = polyline_ribbon([feature.start, feature.end], width, z, thickness)
            return [mesh] if mesh is not None else []

        if isinstance(feature, TextFeature):
            return []
        return []

    @staticmethod
    def _sweep_radians(feature: ArcFeature) -> float:
        """Absolute sweep of an arc, used only for the trace-length statistic."""

        center = feature.center
        a0 = math.atan2(feature.start.y - center.y, feature.start.x - center.x)
        if feature.start.distance_to(feature.end) <= 1e-9:
            return 2.0 * math.pi
        a1 = math.atan2(feature.end.y - center.y, feature.end.x - center.x)
        delta = (a0 - a1) if feature.clockwise else (a1 - a0)
        while delta <= 0.0:
            delta += 2.0 * math.pi
        return delta

    # -- vias ------------------------------------------------------------

    def _via_extents(self, via) -> tuple[float, float]:
        top = self.profile.top_z
        bottom = self.profile.bottom_z
        from_z = self.layer_z.get(_casefold_get(self.layer_z, via.from_layer))
        to_z = self.layer_z.get(_casefold_get(self.layer_z, via.to_layer))
        if from_z is None and to_z is None:
            return top, bottom
        if from_z is None:
            from_z = top if (to_z or 0.0) <= 0.0 else bottom
        if to_z is None:
            to_z = bottom if from_z >= 0.0 else top
        return from_z, to_z

    def _build_vias(self) -> list[pv.PolyData]:
        meshes: list[pv.PolyData] = []
        for via in self.board.vias:
            z1, z2 = self._via_extents(via)
            height = abs(z2 - z1)
            radius = via.diameter / 2.0 if via.diameter > 1e-9 else DEFAULT_VIA_DIAMETER_MM / 2.0
            if height <= 1e-9 or radius <= 1e-9:
                self.warnings.append(f"via at ({via.x}, {via.y}) is degenerate; skipped")
                continue
            try:
                cylinder = pv.Cylinder(
                    center=(via.x, via.y, (z1 + z2) / 2.0),
                    direction=(0.0, 0.0, 1.0),
                    radius=radius,
                    height=height,
                    resolution=12,
                    capping=True,
                )
            except (ValueError, TypeError):
                self.warnings.append(f"via at ({via.x}, {via.y}) could not be meshed")
                continue
            meshes.append(cylinder)
        return meshes

    # -- components ------------------------------------------------------

    def _build_components(self) -> list[pv.PolyData]:
        meshes: list[pv.PolyData] = []
        height = self.component_height
        if height <= 0.0:
            return meshes
        for component in self.board.components:
            bounds = component_xy_bbox(component)
            if component.side.casefold() == "bottom":
                zmax = self.profile.board_bottom
                zmin = zmax - height
            else:
                zmin = self.profile.board_top
                zmax = zmin + height
            mesh = box_polydata(bounds, zmin, zmax)
            if mesh is None:
                self.warnings.append(f"component {component.refdes}: degenerate body box; skipped")
                continue
            meshes.append(mesh)
        return meshes

    def _add_component_labels(self, plotter) -> None:
        points: list[tuple[float, float, float]] = []
        labels: list[str] = []
        for component in self.board.components:
            if not component.refdes:
                continue
            if component.side.casefold() == "bottom":
                z = self.profile.board_bottom - self.component_height - 0.2
            else:
                z = self.profile.board_top + self.component_height + 0.2
            points.append((component.x, component.y, z))
            labels.append(component.refdes)
        if not points:
            return
        try:
            actor = plotter.add_point_labels(
                np.asarray(points, dtype=float),
                labels,
                font_size=12,
                text_color="black",
                shape=None,
                always_visible=True,
            )
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:  # pragma: no cover
            self.warnings.append(f"component labels unavailable: {exc}")
            return
        if actor is not None:
            self.actors["component_labels"] = actor

    # -- budget ----------------------------------------------------------

    def _enforce_polygon_budget(self) -> None:
        """Decimate until the *triangulated* scene fits :attr:`max_triangles`.

        The old implementation compared raw cell counts.  Copper meshes are
        polygon soups, so that count missed most of the triangles: HackRF's
        269 k cells triangulate to ~844 k triangles, and a 25 % cell-based
        decimation left almost the same triangle load because ``decimate``
        cannot collapse disconnected extruded features.  We therefore
        triangulate first, take the real triangle count and decimate with
        ``decimate_pro`` (which works on disconnected geometry).
        """

        meshes = self._render_meshes()
        upper_bound = sum(self._triangle_upper_bound(mesh) for mesh in meshes.values())
        if upper_bound <= self.max_triangles:
            return

        # Over budget: pay for one exact triangulation and reuse it below.
        triangulated = {key: self._triangulated(mesh) for key, mesh in meshes.items()}
        counts = {key: mesh.n_cells for key, mesh in triangulated.items()}
        total = sum(counts.values())
        if total <= self.max_triangles:
            return

        self.warnings.append(f"scene has {total} triangles (> {self.max_triangles}); decimating")

        # Decimate copper only while it can absorb the whole overshoot, so
        # small vias/components/substrate keep their original geometry.
        for _attempt in range(3):
            if total <= self.max_triangles:
                break
            copper_keys = [key for key in counts if key.startswith("copper:")]
            other_total = total - sum(counts[key] for key in copper_keys)
            if copper_keys and other_total < self.max_triangles:
                target_total = self.max_triangles - other_total
                keys = copper_keys
            else:
                target_total = self.max_triangles
                keys = [key for key in counts if counts[key] > 4]
            if not keys:
                break

            # A little headroom absorbs per-mesh rounding in the decimator.
            target_source = sum(counts[key] for key in keys)
            factor = (target_total / float(target_source)) * 0.995
            for key in keys:
                mesh = triangulated[key]
                current = mesh.n_cells
                target = int(current * factor)
                if target >= current or current <= 4:
                    continue
                target = max(target, 4)
                try:
                    simplified = mesh.decimate_pro(1.0 - target / float(current))
                except (RuntimeError, TypeError, ValueError) as exc:  # pragma: no cover
                    self.warnings.append(f"{key}: decimation failed ({exc})")
                    continue
                if simplified.n_points == 0 or simplified.n_cells >= current:
                    continue
                simplified = self._triangulated(simplified)
                self._set_render_mesh(key, simplified)
                triangulated[key] = simplified
                counts[key] = simplified.n_cells

            total = sum(counts.values())
        if total > self.max_triangles:  # pragma: no cover - decimator shortfall
            self.warnings.append(
                f"scene still has {total} triangles after decimation (budget {self.max_triangles})"
            )

    # -- utilities -------------------------------------------------------

    @staticmethod
    def _triangle_upper_bound(mesh: pv.PolyData) -> int:
        """Cheap upper bound on the triangulated cell count of *mesh*.

        Polygons and triangle strips with ``k`` vertices become at most
        ``k - 2`` triangles.  Reading the VTK offset arrays avoids the cost of
        an actual triangulation when the scene is already under budget.
        """

        total = 0
        try:
            offsets_list = (np.asarray(mesh.face_offsets), np.asarray(mesh.strip_offsets))
        except AttributeError:  # pragma: no cover - older PyVista
            return int(mesh.n_cells)
        for offsets in offsets_list:
            if offsets.size > 1:
                total += int(np.maximum(np.diff(offsets) - 2, 0).sum())
        return max(total, 0)

    @staticmethod
    def _triangulated(mesh: pv.PolyData) -> pv.PolyData:
        """Return an all-triangle copy of *mesh* (or *mesh* if that fails)."""

        try:
            return mesh.triangulate()
        except (RuntimeError, TypeError, ValueError):  # pragma: no cover
            return mesh

    @staticmethod
    def _merge(meshes: list[pv.PolyData]) -> pv.PolyData | None:
        if not meshes:
            return None
        if len(meshes) == 1:
            return meshes[0]
        try:
            merged = pv.merge(meshes, merge_points=False)
        except (ValueError, RuntimeError):
            return None
        return merged if isinstance(merged, pv.PolyData) and merged.n_points > 0 else None


def _casefold_get(mapping: dict[str, float], key: str | None) -> str | None:
    """Return the key in *mapping* matching *key* case-insensitively."""

    if not key:
        return None
    wanted = key.casefold()
    for candidate in mapping:
        if candidate.casefold() == wanted:
            return candidate
    return None
