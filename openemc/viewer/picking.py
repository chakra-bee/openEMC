"""Click-to-region picking for the 3D board view.

The module is split in two layers so the interesting logic is testable without
a VTK render window:

* :class:`RegionCollection` -- pure bookkeeping (no Qt, no VTK).  It snaps a
  picked ``(x, y)`` board coordinate to copper with
  :func:`openemc.board.regions.snap_point`, assigns a name/kind and keeps the
  resulting :class:`~openemc.board.regions.Region` list.
* :class:`RegionPicker` -- a thin Qt wrapper that translates PyVista point
  picks into :meth:`RegionCollection.add` calls, draws a coloured marker/label
  at the snapped point and exposes Qt signals so the application can react.

All coordinates are board millimetres.  Snapping itself lives entirely in
:mod:`openemc.board.regions`; nothing here re-implements copper lookup.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from PySide6 import QtCore

from openemc.board.regions import Region, describe_region, snap_point
from openemc.board.stackup import Stackup, stackup_from_board
from openemc.odb.model import Board

_LOGGER = logging.getLogger(__name__)


def _qtwidgets() -> Any | None:
    """Return :mod:`PySide6.QtWidgets`, or ``None`` when Qt is unavailable.

    ``picking.py`` is a Qt module (it already imports ``QtCore`` at module
    level), but the helper keeps the widget-class check lazy and defensive so
    pure region tests and headless code paths can reuse the module.
    """

    try:
        from PySide6 import QtWidgets
    except Exception:  # noqa: BLE001 - Qt widgets are an optional runtime detail
        return None
    return QtWidgets


#: Marker colour for an injection (source) region.
INJECTION_COLOR = (0.90, 0.20, 0.20)
#: Marker colour for a probe/observation region.
PROBE_COLOR = (0.20, 0.78, 0.32)
#: Marker colour for any other (user supplied) region kind.
OTHER_COLOR = (0.25, 0.45, 0.95)

#: Sphere radius used for pick markers in millimetres.
MARKER_RADIUS_MM = 0.75
#: Height of the marker centre above the matched copper surface in millimetres.
MARKER_LIFT_MM = 0.45
#: How far the text label floats above the marker in millimetres.
LABEL_LIFT_MM = 1.40

#: First-letter/prefix table for automatic names.
_NAME_PREFIXES = {
    "injection": "INJ",
    "probe": "PROBE",
    "observation": "OBS",
}


def color_for_kind(kind: str) -> tuple[float, float, float]:
    """Return the marker colour for a region *kind*."""

    normalized = kind.casefold()
    if normalized == "injection":
        return INJECTION_COLOR
    if normalized in {"probe", "observation"}:
        return PROBE_COLOR
    return OTHER_COLOR


def _viewer_z(board: Board, region: Region) -> float:
    """Return the viewer z of *region*'s copper (board midplane convention).

    ``SnapResult.z`` from the board package uses ``z = 0`` at the bottom of the
    stackup, while the viewer puts the board midplane at ``z = 0``.  Map the
    region's layer through :func:`openemc.viewer.render.copper_z_map` so markers
    sit on the rendered copper instead of floating above it.
    """

    from openemc.viewer.render import copper_z_map, default_z_profile

    if region.layer:
        wanted = region.layer.casefold()
        for name, z in copper_z_map(board).items():
            if name.casefold() == wanted:
                return float(z)
    if region.z_hint is not None:
        # Best effort for layer-less picks (e.g. netlist-only pins).
        return float(region.z_hint) - default_z_profile(board).board_thickness / 2.0
    return float(default_z_profile(board).top_z)


@dataclass
class RegionCollection:
    """Pure region bookkeeping: snap, name, add, undo, clear.

    This class has no GUI dependencies and is the unit-testable core of the
    click-to-region workflow.

    Parameters
    ----------
    board:
        Normalized board from :func:`openemc.odb.load`.
    stackup:
        Optional stackup used for ``z_hint``; built from *board* when omitted.
    threshold:
        Pick-to-copper distance in millimetres passed to
        :func:`openemc.board.regions.snap_point`.
    first_kind:
        Kind assigned to the first successful pick (default ``"injection"``).
    next_kind:
        Kind assigned to later picks unless the caller overrides it (default
        ``"probe"``).
    net_tolerance:
        Distance used when binding a copper feature to a net anchor.
    radius:
        Default region radius in millimetres.
    """

    board: Board
    stackup: Stackup | None = None
    threshold: float = 1.0
    first_kind: str = "injection"
    next_kind: str = "probe"
    net_tolerance: float = 1.0
    radius: float = 0.5
    regions: list[Region] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.stackup is None:
            self.stackup, _notes = stackup_from_board(self.board)

    def __len__(self) -> int:
        return len(self.regions)

    def __iter__(self) -> Iterator[Region]:
        return iter(self.regions)

    @property
    def last(self) -> Region | None:
        """Most recently added region, if any."""

        return self.regions[-1] if self.regions else None

    def add(
        self,
        x: float,
        y: float,
        *,
        name: str | None = None,
        kind: str | None = None,
        layer: str | None = None,
        radius: float | None = None,
    ) -> Region | None:
        """Snap ``(x, y)`` and append a region, or return ``None``.

        A pick that finds no copper within :attr:`threshold` is ignored (the
        caller decides how to warn the user).  Explicit *kind* values override
        the first/next-kind defaults, and an explicit *name* overrides the
        automatic ``INJ1``/``PROBE1`` naming.
        """

        snap = snap_point(
            self.board,
            float(x),
            float(y),
            threshold=self.threshold,
            layer=layer,
            stackup=self.stackup,
            net_tolerance=self.net_tolerance,
        )
        if snap is None:
            return None

        region_kind = kind or (self.first_kind if not self.regions else self.next_kind)
        region_name = name or self._auto_name(region_kind)
        region = Region(
            name=region_name,
            kind=region_kind,
            x=snap.x,
            y=snap.y,
            z_hint=snap.z,
            layer=layer or snap.layer,
            net=snap.net,
            radius=self.radius if radius is None else float(radius),
            component=snap.component,
            pin=snap.pin,
            distance=snap.distance,
            snapped=True,
        )
        self.regions.append(region)
        return region

    def pop(self) -> Region | None:
        """Remove and return the most recent region."""

        return self.regions.pop() if self.regions else None

    def clear(self) -> list[Region]:
        """Remove every region and return the previous list."""

        removed = list(self.regions)
        self.regions.clear()
        return removed

    def as_dicts(self) -> list[dict[str, Any]]:
        """Return region dicts suitable for a scenario / JSON payload."""

        result: list[dict[str, Any]] = []
        for region in self.regions:
            result.append(
                {
                    "name": region.name,
                    "kind": region.kind,
                    "x": region.x,
                    "y": region.y,
                    "z": region.z_hint,
                    "layer": region.layer,
                    "net": region.net,
                    "radius": region.radius,
                    "component": region.component,
                    "pin": region.pin,
                    "distance": region.distance,
                    "snapped": region.snapped,
                }
            )
        return result

    def _auto_name(self, kind: str) -> str:
        prefix = _NAME_PREFIXES.get(kind.casefold(), "REG")
        existing = {region.name for region in self.regions}
        index = 1
        while f"{prefix}{index}" in existing:
            index += 1
        return f"{prefix}{index}"


class RegionPicker(QtCore.QObject):
    """Translate board clicks into named, snapped regions.

    Two picking backends, chosen automatically in :meth:`attach`:

    * **Qt event filter** (preferred for real interactive widgets): left
      clicks on the render widget are converted to board coordinates by
      intersecting the click ray with the board plane.  This path is immune
      to the device-pixel-ratio mismatches that occur under Qt fractional
      scaling (XWayland), where VTK's own picker can silently pick in a
      different coordinate space than the events are delivered in.
    * **PyVista point picking** (fallback for non-Qt plotters): delegates to
      ``Plotter.enable_point_picking``.

    Signals
    -------
    region_picked:
        Emitted with the new :class:`~openemc.board.regions.Region` after a
        successful snap.
    pick_failed:
        Emitted as ``(x, y, message)`` when the pick did not snap to copper.
    region_removed:
        Emitted with the removed region after :meth:`undo`.
    regions_cleared:
        Emitted after :meth:`clear`.
    regions_changed:
        Emitted after every add/remove/clear, for list refresh.
    """

    region_picked = QtCore.Signal(object)
    pick_failed = QtCore.Signal(float, float, str)
    region_removed = QtCore.Signal(object)
    regions_cleared = QtCore.Signal()
    regions_changed = QtCore.Signal()

    #: Maximum press→release travel (pixels) still treated as a click pick
    #: rather than a camera gesture.
    CLICK_TRAVEL_PX = 4.0

    def __init__(
        self,
        board: Board,
        *,
        plotter: Any | None = None,
        stackup: Stackup | None = None,
        threshold: float = 1.0,
        first_kind: str = "injection",
        next_kind: str = "probe",
        net_tolerance: float = 1.0,
        radius: float = 0.5,
        interactive: bool = True,
        pick_plane_z: float = 0.0,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.board = board
        self.collection = RegionCollection(
            board,
            stackup=stackup,
            threshold=threshold,
            first_kind=first_kind,
            next_kind=next_kind,
            net_tolerance=net_tolerance,
            radius=radius,
        )
        self.plotter = plotter
        self.interactive = interactive
        #: Board-plane z used by the Qt click ray (board midplane by default).
        self.pick_plane_z = float(pick_plane_z)
        self._markers: dict[str, list[str]] = {}
        self._picking_enabled = False
        self._qt_filter_installed = False
        self._press_pos: tuple[float, float] | None = None
        self._press_button: QtCore.Qt.MouseButton | None = None
        if plotter is not None:
            self.attach(plotter)

    # -- public API ------------------------------------------------------

    @property
    def regions(self) -> list[Region]:
        """Regions picked so far, oldest first."""

        return list(self.collection.regions)

    @property
    def threshold(self) -> float:
        """Pick-to-copper distance in millimetres."""

        return self.collection.threshold

    def attach(self, plotter: Any, *, left_clicking: bool = True) -> None:
        """Enable click picking on *plotter* and draw markers there.

        *plotter* may be a real :class:`pyvista.Plotter`/:class:`pyvistaqt.QtInteractor`
        or any object implementing the small marker subset used below.  When
        :attr:`interactive` is ``False`` the plotter is only used for markers.

        When *plotter* is a Qt widget, the Qt event-filter backend is used
        (see the class docstring); otherwise this falls back to PyVista's
        ``enable_point_picking``.
        """

        self.plotter = plotter
        if not self.interactive:
            return

        if self._attach_qt_filter(plotter):
            self._picking_enabled = True
            return

        enable = getattr(plotter, "enable_point_picking", None)
        if not callable(enable):
            return
        try:
            enable(
                callback=self._on_point_picked,
                left_clicking=left_clicking,
                show_message=False,
                show_point=False,
                pickable_window=False,
                picker="point",
            )
        except Exception as exc:  # noqa: BLE001 - picking support is optional
            warnings.warn(f"point picking could not be enabled: {exc}", stacklevel=2)
            return
        self._picking_enabled = True

    def _attach_qt_filter(self, plotter: Any) -> bool:
        """Install the Qt event-filter backend on a QWidget *plotter*.

        Returns ``True`` when the filter was installed.
        """

        QtWidgets = _qtwidgets()
        if QtWidgets is None or not isinstance(plotter, QtWidgets.QWidget):
            return False
        if not hasattr(plotter, "renderer") or not hasattr(plotter, "render_window"):
            return False
        plotter.installEventFilter(self)
        self._qt_filter_installed = True
        return True

    def detach(self) -> None:
        """Disable picking and forget the plotter (markers are left alone)."""

        if self._qt_filter_installed and self.plotter is not None:
            try:
                self.plotter.removeEventFilter(self)
            except Exception as exc:  # noqa: BLE001 - best-effort teardown
                _LOGGER.debug("could not remove the pick event filter: %s", exc)
        self._qt_filter_installed = False
        if self.plotter is not None and self._picking_enabled:
            disable = getattr(self.plotter, "disable_picking", None)
            if callable(disable):
                try:
                    disable()
                except Exception as exc:  # noqa: BLE001 - best-effort teardown
                    _LOGGER.debug("could not disable point picking: %s", exc)
        self._picking_enabled = False
        self.plotter = None

    # -- Qt event filter backend -----------------------------------------

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        """Intercept quick left clicks on the render widget (Qt backend)."""

        if obj is not self.plotter or not self._qt_filter_installed:
            return False
        etype = event.type()
        if etype == QtCore.QEvent.Type.MouseButtonPress:
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                self._press_pos = (event.position().x(), event.position().y())
                self._press_button = event.button()
            else:
                self._press_pos = None
            return False
        if etype == QtCore.QEvent.Type.MouseButtonRelease:
            if event.button() == QtCore.Qt.MouseButton.LeftButton and self._press_pos is not None:
                travel = (
                    (event.position().x() - self._press_pos[0]) ** 2
                    + (event.position().y() - self._press_pos[1]) ** 2
                ) ** 0.5
                if travel <= self.CLICK_TRAVEL_PX:
                    self._pick_from_widget(event.position().x(), event.position().y())
            self._press_pos = None
            return False
        if etype == QtCore.QEvent.Type.MouseButtonDblClick:
            self._press_pos = None
            return False
        return False

    def _pick_from_widget(self, qx: float, qy: float) -> None:
        """Convert a Qt widget click into board coordinates and snap it.

        The click position is mapped through the renderer's display→world
        transform (focal-plane point), turned into a ray from the camera,
        and intersected with the board plane at :attr:`pick_plane_z`.  All
        quantities are normalized fractions, so the result is independent of
        the widget's device pixel ratio.
        """

        plotter = self.plotter
        if plotter is None:
            return
        try:
            point = self._qt_click_to_board(float(qx), float(qy))
        except Exception as exc:  # noqa: BLE001 - report, never crash the UI
            message = f"click could not be mapped to the board: {exc}"
            warnings.warn(f"pick ignored: {message}", UserWarning, stacklevel=2)
            self.pick_failed.emit(float("nan"), float("nan"), message)
            return
        if point is None:
            message = "click is too oblique to map onto the board plane"
            warnings.warn(f"pick ignored: {message}", UserWarning, stacklevel=2)
            self.pick_failed.emit(float("nan"), float("nan"), message)
            return
        self.handle_pick(point[0], point[1])

    def _qt_click_to_board(self, qx: float, qy: float) -> tuple[float, float] | None:
        """Return the board-plane ``(x, y)`` (mm) under a Qt widget click."""

        renderer = self.plotter.renderer
        widget = self.plotter
        width, height = float(widget.width()), float(widget.height())
        if width <= 0.0 or height <= 0.0:
            return None
        fx = float(qx) / width
        fy = float(qy) / height

        size = renderer.GetSize()
        if float(size[0]) <= 0.0 or float(size[1]) <= 0.0:
            return None
        display = (fx * float(size[0]), (1.0 - fy) * float(size[1]), 0.0)
        renderer.SetDisplayPoint(*display)
        renderer.DisplayToWorld()
        wp = renderer.GetWorldPoint()
        focal = np.asarray(wp[:3], dtype=float)
        if float(wp[3]) == 0.0 or not np.all(np.isfinite(focal)):
            return None

        camera = renderer.GetActiveCamera()
        origin = np.asarray(camera.GetPosition(), dtype=float)
        direction = focal - origin
        norm = float(np.linalg.norm(direction))
        if norm <= 0.0:
            return None
        direction = direction / norm

        dz = direction[2]
        if abs(dz) < 1e-9:
            return None
        travel = (self.pick_plane_z - origin[2]) / dz
        if travel <= 0.0:
            # The ray leaves the board plane instead of entering it.
            return None
        hit = origin + travel * direction
        return float(hit[0]), float(hit[1])

    def handle_pick(
        self,
        x: float,
        y: float,
        *,
        name: str | None = None,
        kind: str | None = None,
        layer: str | None = None,
        radius: float | None = None,
    ) -> Region | None:
        """Snap a picked board point, add a region and update the scene.

        Returns the new region, or ``None`` (with ``pick_failed`` and a
        :class:`UserWarning`) when no copper feature is within range.
        """

        region = self.collection.add(
            x,
            y,
            name=name,
            kind=kind,
            layer=layer,
            radius=radius,
        )
        if region is None:
            message = (
                f"no copper feature within {self.collection.threshold:g} mm "
                f"of ({x:.3f}, {y:.3f}) mm"
            )
            warnings.warn(f"pick ignored: {message}", UserWarning, stacklevel=2)
            self.pick_failed.emit(float(x), float(y), message)
            return None

        self._add_marker(region)
        self.region_picked.emit(region)
        self.regions_changed.emit()
        return region

    def undo(self) -> Region | None:
        """Remove the most recent region and its marker."""

        region = self.collection.pop()
        if region is None:
            return None
        self._remove_marker(region.name)
        self.region_removed.emit(region)
        self.regions_changed.emit()
        return region

    def clear(self) -> list[Region]:
        """Remove all regions and markers, returning the removed regions."""

        removed = self.collection.clear()
        for region in removed:
            self._remove_marker(region.name)
        if removed:
            self.regions_cleared.emit()
            self.regions_changed.emit()
        return removed

    def as_dicts(self) -> list[dict[str, Any]]:
        """Return the current regions as scenario-ready dictionaries."""

        return self.collection.as_dicts()

    def describe(self, region: Region) -> str:
        """Return a compact human-readable description for status messages."""

        return describe_region(region)

    # -- callbacks -------------------------------------------------------

    def _on_point_picked(self, point: Any, *_args: Any) -> None:
        """PyVista point-picking callback (world coordinates in mm)."""

        try:
            coords = np.asarray(point, dtype=float).reshape(-1)
        except (TypeError, ValueError):
            return
        if coords.size < 2 or not np.all(np.isfinite(coords[:2])):
            return
        self.handle_pick(float(coords[0]), float(coords[1]))

    # -- marker helpers --------------------------------------------------

    def _add_marker(self, region: Region) -> None:
        if self.plotter is None:
            return
        try:
            import pyvista as pv

            z = _viewer_z(self.board, region) + MARKER_LIFT_MM
            sphere = pv.Sphere(
                center=(region.x, region.y, z),
                radius=MARKER_RADIUS_MM,
                theta_resolution=16,
                phi_resolution=16,
            )
        except Exception as exc:  # noqa: BLE001 - markers are cosmetic
            warnings.warn(f"could not build pick marker: {exc}", stacklevel=2)
            return

        key = f"region:{region.name}"
        try:
            self.plotter.add_mesh(
                sphere,
                color=color_for_kind(region.kind),
                name=key,
                pickable=False,
                reset_camera=False,
            )
        except Exception as exc:  # noqa: BLE001 - markers are cosmetic
            warnings.warn(f"could not add pick marker: {exc}", stacklevel=2)
            return

        removal_names = [key]
        label_key = f"region-label:{region.name}"
        add_labels = getattr(self.plotter, "add_point_labels", None)
        if callable(add_labels):
            net = region.net or "no net"
            try:
                add_labels(
                    [(region.x, region.y, z + LABEL_LIFT_MM)],
                    [f"{region.name}\n{net}"],
                    name=label_key,
                    font_size=10,
                    text_color="black",
                    shape=None,
                    always_visible=True,
                )
            except Exception as exc:  # noqa: BLE001 - label is optional
                _LOGGER.debug("could not add region label: %s", exc)
            else:
                removal_names.append(label_key)
        self._markers[region.name] = removal_names
        self._request_render()

    def _remove_marker(self, region_name: str) -> None:
        names = self._markers.pop(region_name, [])
        if self.plotter is None:
            return
        remove = getattr(self.plotter, "remove_actor", None)
        if not callable(remove):
            return
        for name in names:
            try:
                # Removing by name also drops the `<name>-points`/`-labels`
                # sub-actors that PyVista creates for point labels.
                remove(name, reset_camera=False, render=False)
            except TypeError:
                try:
                    remove(name)
                except Exception as exc:  # noqa: BLE001 - already gone
                    _LOGGER.debug("could not remove marker %r: %s", name, exc)
            except Exception as exc:  # noqa: BLE001 - already gone
                _LOGGER.debug("could not remove marker %r: %s", name, exc)
        self._request_render()

    def _request_render(self) -> None:
        """Render the Qt/VTK view directly (PyVista's ``render`` waits for show)."""

        if self.plotter is None or getattr(self.plotter, "off_screen", False):
            return
        window = getattr(self.plotter, "render_window", None)
        if window is None:
            return
        try:
            window.Render()
        except Exception as exc:  # noqa: BLE001 - rendering is best effort
            _LOGGER.debug("could not render the 3D view: %s", exc)


__all__ = [
    "INJECTION_COLOR",
    "MARKER_LIFT_MM",
    "MARKER_RADIUS_MM",
    "OTHER_COLOR",
    "PROBE_COLOR",
    "RegionCollection",
    "RegionPicker",
    "color_for_kind",
]
