"""Click-to-region picking tests (no real VTK picking required)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from openemc.viewer.picking import (
    INJECTION_COLOR,
    PROBE_COLOR,
    RegionCollection,
    RegionPicker,
    color_for_kind,
)

# Known-good picks for the synthetic testboard:
#   (5, -10)   is the J1 SIG1 pad on F.CU,
#   (50, -40)  is the B.CU ground plane.
SIG1_PICK = (5.0, -10.0)
GND_PICK = (50.0, -40.0)


class FakePlotter:
    """Tiny stand-in for the marker/picking subset of ``pyvista.Plotter``."""

    def __init__(self) -> None:
        self.meshes: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, tuple[Any, list[str]]] = {}
        self.removed: list[Any] = []
        self.picking_kwargs: dict[str, Any] | None = None
        self.picking_disabled = False

    def add_mesh(self, mesh, **kwargs):
        name = kwargs.get("name", f"mesh{len(self.meshes)}")
        self.meshes[name] = {"mesh": mesh, **kwargs}
        return name

    def add_point_labels(self, points, labels, **kwargs):
        name = kwargs.get("name", f"labels{len(self.labels)}")
        self.labels[name] = (points, labels)
        return name

    def remove_actor(self, actor, **_kwargs):
        self.removed.append(actor)
        self.meshes.pop(actor, None)
        self.labels.pop(actor, None)
        return True

    def enable_point_picking(self, **kwargs):
        self.picking_kwargs = kwargs

    def disable_picking(self):
        self.picking_disabled = True


# ---------------------------------------------------------------------------
# Pure RegionCollection
# ---------------------------------------------------------------------------


def test_first_pick_is_injection_and_second_is_probe(testboard) -> None:
    collection = RegionCollection(testboard)

    injection = collection.add(*SIG1_PICK)
    assert injection is not None
    assert injection.kind == "injection"
    assert injection.name == "INJ1"
    assert injection.net == "SIG1"
    assert injection.layer == "F.CU"
    assert injection.component == "J1"
    assert injection.snapped
    assert injection.x == pytest.approx(SIG1_PICK[0])
    assert injection.y == pytest.approx(SIG1_PICK[1])

    probe = collection.add(*GND_PICK)
    assert probe is not None
    assert probe.kind == "probe"
    assert probe.name == "PROBE1"
    assert probe.net == "GND"
    assert probe.layer == "B.CU"
    assert len(collection) == 2
    assert collection.last is probe


def test_custom_name_and_kind_override_defaults(testboard) -> None:
    collection = RegionCollection(testboard)

    custom = collection.add(*SIG1_PICK, name="ESD_IN", kind="probe")
    assert custom is not None
    assert custom.name == "ESD_IN"
    assert custom.kind == "probe"

    automatic = collection.add(*GND_PICK)
    assert automatic is not None
    assert automatic.kind == "probe"
    assert automatic.name == "PROBE1"


def test_auto_names_deduplicate(testboard) -> None:
    collection = RegionCollection(testboard)

    first = collection.add(*SIG1_PICK, kind="injection")
    second = collection.add(*GND_PICK, kind="injection")
    third = collection.add(*SIG1_PICK, kind="probe")
    assert first is not None and first.name == "INJ1"
    assert second is not None and second.name == "INJ2"
    assert third is not None and third.name == "PROBE1"


def test_unsnapped_pick_is_ignored(testboard) -> None:
    collection = RegionCollection(testboard, threshold=1.0)

    assert collection.add(500.0, 500.0) is None
    assert len(collection) == 0


def test_undo_and_clear(testboard) -> None:
    collection = RegionCollection(testboard)
    first = collection.add(*SIG1_PICK)
    second = collection.add(*GND_PICK)

    assert collection.pop() is second
    assert collection.pop() is first
    assert collection.pop() is None

    collection.add(*SIG1_PICK)
    collection.add(*GND_PICK)
    removed = collection.clear()
    assert {region.name for region in removed} == {"INJ1", "PROBE1"}
    assert len(collection) == 0


def test_as_dicts_are_scenario_ready(testboard) -> None:
    collection = RegionCollection(testboard)
    collection.add(*SIG1_PICK)
    collection.add(*GND_PICK)

    payload = collection.as_dicts()
    assert [item["name"] for item in payload] == ["INJ1", "PROBE1"]
    assert payload[0]["net"] == "SIG1"
    assert payload[0]["kind"] == "injection"
    assert payload[1]["net"] == "GND"
    assert payload[1]["kind"] == "probe"
    for item in payload:
        assert {"x", "y", "z", "layer", "radius", "snapped"} <= item.keys()


# ---------------------------------------------------------------------------
# Qt wrapper + scene markers (fake plotter, no VTK picking)
# ---------------------------------------------------------------------------


def test_region_picker_adds_and_removes_markers(qapp, testboard) -> None:
    plotter = FakePlotter()
    picker = RegionPicker(testboard, plotter=plotter)

    region = picker.handle_pick(*SIG1_PICK)
    assert region is not None
    assert plotter.picking_kwargs is not None  # attach() enabled picking
    assert plotter.picking_kwargs["callback"] == picker._on_point_picked
    marker = plotter.meshes[f"region:{region.name}"]
    assert marker["color"] == INJECTION_COLOR
    assert f"region-label:{region.name}" in plotter.labels
    # Markers sit on the rendered F.CU copper, not at the stackup z origin.
    assert marker["mesh"].center[2] > 0.8

    picker.undo()
    assert f"region:{region.name}" not in plotter.meshes
    assert f"region-label:{region.name}" not in plotter.labels
    assert picker.regions == []


def test_region_picker_callback_and_signals(qapp, testboard) -> None:
    plotter = FakePlotter()
    picker = RegionPicker(testboard, plotter=plotter)
    picked = []
    failures = []
    picker.region_picked.connect(picked.append)
    picker.pick_failed.connect(lambda x, y, message: failures.append((x, y, message)))

    callback = plotter.picking_kwargs["callback"]
    callback(np.array([SIG1_PICK[0], SIG1_PICK[1], 0.8]))
    assert len(picked) == 1
    assert picked[0].net == "SIG1"

    callback(np.array([500.0, 500.0, 0.8]))
    assert len(picked) == 1
    assert len(failures) == 1
    assert failures[0][0] == pytest.approx(500.0)


def test_region_picker_warns_on_ignored_pick(qapp, testboard) -> None:
    picker = RegionPicker(testboard, plotter=FakePlotter())

    with pytest.warns(UserWarning, match="pick ignored"):
        assert picker.handle_pick(500.0, 500.0) is None


def test_region_picker_clear_removes_all_markers(qapp, testboard) -> None:
    plotter = FakePlotter()
    picker = RegionPicker(testboard, plotter=plotter)
    picker.handle_pick(*SIG1_PICK)
    picker.handle_pick(*GND_PICK)
    assert len(plotter.meshes) == 2

    removed = picker.clear()
    assert len(removed) == 2
    assert plotter.meshes == {}
    assert plotter.labels == {}
    assert picker.regions == []


def test_color_for_kind() -> None:
    assert color_for_kind("injection") == INJECTION_COLOR
    assert color_for_kind("probe") == PROBE_COLOR
    assert color_for_kind("observation") == PROBE_COLOR
    assert color_for_kind("custom") != INJECTION_COLOR


def test_undo_removes_marker_and_label_subactors(qapp, testboard) -> None:
    """Regression: PyVista point labels create ``-points``/``-labels`` actors."""

    import pyvista as pv

    try:
        plotter = pv.Plotter(off_screen=True)
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        pytest.skip(f"no PyVista plotter available: {exc}")

    try:
        picker = RegionPicker(testboard, plotter=plotter)
        region = picker.handle_pick(*SIG1_PICK)
        assert region is not None
        keys = set(plotter.actors)
        assert f"region:{region.name}" in keys
        assert any(key.startswith(f"region-label:{region.name}") for key in keys)

        picker.undo()
        remaining = set(plotter.actors)
        assert f"region:{region.name}" not in remaining
        assert not any(key.startswith(f"region-label:{region.name}") for key in remaining)
    finally:
        plotter.close()
