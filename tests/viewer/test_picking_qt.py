"""Qt event-filter picking tests (renderer stub, no real VTK picking)."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6 import QtCore, QtTest, QtWidgets

from openemc.viewer.picking import RegionPicker

# Testboard coordinates used below.
SIG1_WORLD = (5.0, -10.0)  # J1 pad on F.CU, net SIG1
GND_WORLD = (25.0, -20.0)  # B.CU ground plane, net GND
BARE_WORLD = (150.0, 50.0)  # outside the 100 x 80 mm board


class _StubCamera:
    """Minimal top-down camera at ``(0, 0, height)``."""

    def __init__(self, position: tuple[float, float, float] = (0.0, 0.0, 500.0)) -> None:
        self._position = position

    def GetPosition(self) -> tuple[float, float, float]:
        return self._position


class _StubRenderer:
    """Fake renderer implementing only the display→world subset we use.

    The display-to-world mapping is a simple top-down orthographic projection:
    fractions ``fx, fy`` of the render size map to world coordinates
    ``((fx-0.5)*view_w, (fy-0.5)*view_h, 0)``.  The camera sits at ``z=500``
    and looks towards ``z=0`` so the pick ray always hits the board plane.
    """

    def __init__(
        self,
        *,
        size: tuple[int, int] = (800, 600),
        view_size: tuple[float, float] = (100.0, 80.0),
    ) -> None:
        self._size = size
        self._view_size = view_size
        self._display = (0.0, 0.0, 0.0)
        self._world = (0.0, 0.0, 0.0, 1.0)
        self._camera = _StubCamera()

    def GetSize(self) -> tuple[int, int]:
        return self._size

    def SetDisplayPoint(self, x: float, y: float, z: float = 0.0) -> None:
        self._display = (float(x), float(y), float(z))

    def DisplayToWorld(self) -> None:
        display_x, display_y, _display_z = self._display
        width, height = self._size
        world_x = (display_x / width - 0.5) * self._view_size[0]
        world_y = (display_y / height - 0.5) * self._view_size[1]
        self._world = (world_x, world_y, 0.0, 1.0)

    def GetWorldPoint(self) -> tuple[float, float, float, float]:
        return self._world

    def GetActiveCamera(self) -> _StubCamera:
        return self._camera


class _StubQtPlotter(QtWidgets.QWidget):
    """A real QWidget carrying the small plotter/renderer API we need."""

    def __init__(
        self,
        *,
        widget_size: tuple[int, int] = (400, 400),
        render_size: tuple[int, int] = (800, 600),
        view_size: tuple[float, float] = (100.0, 80.0),
    ) -> None:
        super().__init__()
        self.resize(*widget_size)
        self.view_size = view_size
        self.renderer = _StubRenderer(size=render_size, view_size=view_size)
        self.render_window = None
        self.meshes: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, Any] = {}
        self.removed: list[str] = []
        self.picking_kwargs: dict[str, Any] | None = None

    # marker subset
    def add_mesh(self, mesh, **kwargs):
        name = kwargs.get("name", f"mesh{len(self.meshes)}")
        self.meshes[name] = {"mesh": mesh, **kwargs}
        return name

    def add_point_labels(self, points, labels, **kwargs):
        name = kwargs.get("name", f"labels{len(self.labels)}")
        self.labels[name] = (points, labels)
        return name

    def remove_actor(self, name, **_kwargs):
        self.removed.append(name)
        self.meshes.pop(name, None)
        self.labels.pop(name, None)
        return True

    # must NOT be used when the Qt path is active
    def enable_point_picking(self, **kwargs):
        self.picking_kwargs = kwargs


def _widget_point(widget: _StubQtPlotter, world: tuple[float, float]) -> QtCore.QPoint:
    """Return the widget position for *world* under the stub projection."""

    view_w, view_h = widget.view_size
    fx = 0.5 + world[0] / view_w
    fy = 0.5 - world[1] / view_h
    return QtCore.QPoint(round(fx * widget.width()), round(fy * widget.height()))


def _click(widget: _StubQtPlotter, point: QtCore.QPoint) -> None:
    QtTest.QTest.mousePress(widget, QtCore.Qt.MouseButton.LeftButton, pos=point)
    QtTest.QTest.mouseRelease(widget, QtCore.Qt.MouseButton.LeftButton, pos=point)


def _make_picker(qapp, testboard, **stub_kwargs):
    widget = _StubQtPlotter(**stub_kwargs)
    widget.show()
    qapp.processEvents()
    picker = RegionPicker(testboard, plotter=widget)
    return widget, picker


def test_qt_click_uses_event_filter_and_creates_sig1_region(qapp, testboard) -> None:
    widget, picker = _make_picker(qapp, testboard)

    assert picker._qt_filter_installed
    assert widget.picking_kwargs is None  # legacy VTK picking not used

    _click(widget, _widget_point(widget, SIG1_WORLD))

    assert len(picker.regions) == 1
    region = picker.regions[0]
    assert region.net == "SIG1"
    assert region.kind == "injection"
    assert region.x == pytest.approx(SIG1_WORLD[0], abs=0.5)
    assert region.y == pytest.approx(SIG1_WORLD[1], abs=0.5)


def test_qt_click_second_region_snaps_to_ground(qapp, testboard) -> None:
    widget, picker = _make_picker(qapp, testboard)

    _click(widget, _widget_point(widget, SIG1_WORLD))
    _click(widget, _widget_point(widget, GND_WORLD))

    assert [region.net for region in picker.regions] == ["SIG1", "GND"]
    assert [region.kind for region in picker.regions] == ["injection", "probe"]


def test_qt_drag_does_not_create_region(qapp, testboard) -> None:
    widget, picker = _make_picker(qapp, testboard)
    start = _widget_point(widget, SIG1_WORLD)
    end = start + QtCore.QPoint(20, 0)

    QtTest.QTest.mousePress(widget, QtCore.Qt.MouseButton.LeftButton, pos=start)
    QtTest.QTest.mouseMove(widget, end)
    QtTest.QTest.mouseRelease(widget, QtCore.Qt.MouseButton.LeftButton, pos=end)

    assert picker.regions == []


def test_qt_click_on_bare_area_emits_pick_failed(qapp, testboard) -> None:
    widget, picker = _make_picker(
        qapp,
        testboard,
        view_size=(400.0, 400.0),
    )
    failures: list[tuple[float, float, str]] = []
    picker.pick_failed.connect(lambda x, y, message: failures.append((x, y, message)))

    with pytest.warns(UserWarning, match="pick ignored"):
        _click(widget, _widget_point(widget, BARE_WORLD))

    assert picker.regions == []
    assert len(failures) == 1
    assert "no copper feature" in failures[0][2]


def test_detach_removes_event_filter(qapp, testboard) -> None:
    widget, picker = _make_picker(qapp, testboard)
    point = _widget_point(widget, SIG1_WORLD)

    picker.detach()
    assert not picker._qt_filter_installed
    assert picker.plotter is None

    _click(widget, point)
    assert picker.regions == []


def test_non_widget_plotter_still_uses_legacy_fallback(qapp, testboard) -> None:
    class FakePlotter:
        def __init__(self) -> None:
            self.picking_kwargs: dict[str, Any] | None = None

        def enable_point_picking(self, **kwargs):
            self.picking_kwargs = kwargs

        def add_mesh(self, *_args, **_kwargs):
            return None

        def add_point_labels(self, *_args, **_kwargs):
            return None

        def remove_actor(self, *_args, **_kwargs):
            return True

    plotter = FakePlotter()
    picker = RegionPicker(testboard, plotter=plotter)

    assert not picker._qt_filter_installed
    assert plotter.picking_kwargs is not None
    assert plotter.picking_kwargs["callback"] == picker._on_point_picked
