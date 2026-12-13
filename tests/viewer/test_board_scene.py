"""Mesh construction and headless rendering tests for :mod:`openemc.viewer`."""

from __future__ import annotations

import os

import pytest
import pyvista as pv

from openemc.odb.model import BBox, Board, CopperLayer, LineFeature, PadFeature, Point
from openemc.viewer.board_scene import BoardScene, polyline_ribbon
from openemc.viewer.render import (
    DEFAULT_BOARD_THICKNESS_MM,
    copper_z_map,
    default_z_profile,
    layer_z,
    render_board,
)
from openemc.viewer.state import ViewerState

# ---------------------------------------------------------------------------
# Non-rendering mesh tests
# ---------------------------------------------------------------------------


def test_substrate_matches_board_bounds(testboard) -> None:
    scene = BoardScene(testboard)
    assert scene.substrate is not None
    xmin, xmax, ymin, ymax, zmin, zmax = scene.substrate.bounds
    board_bounds = testboard.bounds
    assert xmax - xmin == pytest.approx(board_bounds.width)  # 100 mm
    assert ymax - ymin == pytest.approx(board_bounds.height)  # 80 mm
    assert xmin == pytest.approx(0.0)
    assert xmax == pytest.approx(100.0)
    assert ymin == pytest.approx(-80.0)
    assert ymax == pytest.approx(0.0)
    # Default 1.67 mm stackup, symmetric about z = 0.
    assert zmax - zmin == pytest.approx(DEFAULT_BOARD_THICKNESS_MM, abs=1e-5)
    assert zmax == pytest.approx(-zmin, abs=1e-5)


def test_copper_layers_are_built_at_expected_z(testboard) -> None:
    scene = BoardScene(testboard)
    assert scene.copper_layer_names == ["F.CU", "B.CU"]
    assert scene.copper_actor_count == 2
    assert scene.layer_z["F.CU"] == pytest.approx(0.8175, abs=1e-4)
    assert scene.layer_z["B.CU"] == pytest.approx(-0.8175, abs=1e-4)
    assert scene.copper["F.CU"].bounds[4] > 0.0  # zmin above midplane
    assert scene.copper["B.CU"].bounds[5] < 0.0  # zmax below midplane


def test_vias_components_and_actor_plan(testboard) -> None:
    scene = BoardScene(testboard)
    assert scene.via_count == 6
    assert scene.component_count == 3
    assert scene.vias is not None
    # Through vias span both copper layers.
    assert scene.vias.bounds[4] == pytest.approx(-0.8175, abs=1e-4)
    assert scene.vias.bounds[5] == pytest.approx(0.8175, abs=1e-4)

    plotter = scene.to_plotter(off_screen=True)
    try:
        assert "substrate" in scene.actors
        copper_actors = [key for key in scene.actors if key.startswith("copper:")]
        assert len(copper_actors) == 2
        assert "vias" in scene.actors
        assert "components" in scene.actors
    finally:
        plotter.close()


def test_trace_ribbon_length_is_90mm(testboard) -> None:
    scene = BoardScene(testboard)
    assert max(scene.trace_lengths) == pytest.approx(90.0)

    long_lines = [line for line in testboard.copper_layer("F.CU").lines if line.length > 80.0]
    assert len(long_lines) == 4
    line = long_lines[0]
    width = line.width or 0.2
    mesh = polyline_ribbon([line.start, line.end], width, z_center=0.8175, thickness=0.035)
    assert mesh is not None
    xmin, xmax, ymin, ymax, zmin, zmax = mesh.bounds
    assert xmax - xmin == pytest.approx(90.0, abs=1e-5)
    assert ymax - ymin == pytest.approx(width, abs=1e-5)
    assert zmax - zmin == pytest.approx(0.035, abs=1e-5)


def test_component_box_is_translated_from_local_package_bounds(testboard) -> None:
    scene = BoardScene(testboard)
    component = testboard.component("J1")
    assert component is not None
    assert component.package_bounds == BBox(-0.98, -5.25, 0.98, 3.41)
    body = scene.component_meshes[0]
    xmin, xmax, ymin, ymax, zmin, zmax = body.bounds
    assert xmin == pytest.approx(component.x - 0.98)
    assert xmax == pytest.approx(component.x + 0.98)
    assert ymin == pytest.approx(component.y - 5.25)
    assert ymax == pytest.approx(component.y + 3.41)
    assert zmin == pytest.approx(scene.profile.board_top)
    assert zmax - zmin == pytest.approx(1.0, abs=1e-5)


def test_polygon_budget_is_enforced_on_triangulated_counts() -> None:
    """The budget targets triangles, not the much smaller polygon-cell count."""

    features = [
        LineFeature(
            Point((index % 60) * 1.5, (index // 60) * 1.5),
            Point((index % 60) * 1.5 + 1.0, (index // 60) * 1.5),
            width=0.1,
        )
        for index in range(3000)
    ]
    board = Board(
        name="dense",
        copper_layers={"F.CU": CopperLayer(name="F.CU", features=features)},
    )

    unbudgeted = BoardScene(board, max_triangles=10_000_000)
    assert unbudgeted.triangle_count > unbudgeted.polygon_count

    budget = 5_000
    scene = BoardScene(board, max_triangles=budget)
    assert scene.triangle_count <= budget
    assert any("triangles" in warning and "decimating" in warning for warning in scene.warnings)


def test_degenerate_features_warn_instead_of_crashing() -> None:
    board = Board(
        name="degenerate",
        copper_layers={
            "F.CU": CopperLayer(
                name="F.CU",
                features=[
                    LineFeature(Point(0.0, 0.0), Point(0.0, 0.0), width=0.0),
                    PadFeature(position=Point(1.0, 1.0), symbol="unknown", outline=()),
                ],
            )
        },
    )
    scene = BoardScene(board)
    assert scene.substrate is not None
    assert scene.warnings  # placeholder substrate + skipped features
    assert any("zero-length" in warning for warning in scene.warnings)
    assert any("no outline" in warning for warning in scene.warnings)


def test_z_helpers_fall_back_to_default_stackup() -> None:
    board = Board(name="empty")
    profile = default_z_profile(board)
    assert profile.board_thickness == pytest.approx(DEFAULT_BOARD_THICKNESS_MM)
    assert profile.top_z == pytest.approx(0.8175)
    assert profile.bottom_z == pytest.approx(-0.8175)
    assert copper_z_map(board) == {}
    assert layer_z(board, "F.CU") == pytest.approx(0.8175)
    assert layer_z(board, "B.CU") == pytest.approx(-0.8175)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


def test_viewer_state_roundtrip(testboard) -> None:
    state = ViewerState.with_board(testboard)
    assert state.visible_layers == {"F.CU", "B.CU"}
    assert state.is_visible("f.cu")
    state.set_visible("F.CU", False)
    assert not state.is_visible("F.CU")
    state.selected_regions.append(Point(12.5, -34.0))
    state.camera = {"position": [0.0, 0.0, 200.0], "focal_point": [50.0, -40.0, 0.0]}

    data = state.to_dict()
    assert data["board_name"] == testboard.name
    assert data["visible_layers"] == ["B.CU"]
    assert data["selected_regions"] == [{"x": 12.5, "y": -34.0}]

    restored = ViewerState.from_dict(data, board=testboard)
    assert restored.board is testboard
    assert restored.visible_layers == {"B.CU"}
    assert restored.selected_regions == [Point(12.5, -34.0)]
    assert restored.camera == state.camera

    # Without a board the camera/regions still round-trip.
    detached = ViewerState.from_dict(data)
    assert detached.board is None
    assert detached.selected_regions == [Point(12.5, -34.0)]


# ---------------------------------------------------------------------------
# Headless rendering (skips cleanly when no GL context is available)
# ---------------------------------------------------------------------------


def _try_start_xvfb() -> bool:
    """Start PyVista's bundled Xvfb helper if this version still ships one."""

    starter = getattr(pv, "start_xvfb", None)
    if starter is None:
        try:
            from pyvista.plotting.utilities.xvfb import start_xvfb as starter
        except ImportError:
            return False
    try:
        starter()
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError):
        return False
    return True


def test_offscreen_render_produces_image(testboard) -> None:
    pv.OFF_SCREEN = True
    started_xvfb = _try_start_xvfb()

    try:
        plotter = pv.Plotter(off_screen=True, window_size=(800, 600))
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        reason = "no GL context for off-screen PyVista rendering"
        if not os.environ.get("DISPLAY") and not started_xvfb:
            reason += " (DISPLAY is unset and pyvista.start_xvfb() is unavailable)"
        pytest.skip(f"{reason}: {exc}")

    try:
        scene = BoardScene(testboard)
        scene.to_plotter(plotter=plotter)
        image = plotter.screenshot(return_img=True)
        assert image is not None
        assert image.size > 0
        assert image.shape[:2] == (600, 800)
        assert "substrate" in scene.actors
        assert scene.copper_actor_count == 2
        assert scene.via_count == 6
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        pytest.skip(f"off-screen rendering failed in this environment: {exc}")
    finally:
        plotter.close()


def test_render_board_convenience_is_headless(testboard) -> None:
    pv.OFF_SCREEN = True
    _try_start_xvfb()
    try:
        plotter = render_board(testboard, show=False, off_screen=True)
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        pytest.skip(f"off-screen rendering failed in this environment: {exc}")

    try:
        image = plotter.screenshot(return_img=True)
        assert image is not None and image.size > 0
        # Top-view camera hint: camera is above the board.
        assert plotter.camera.position[2] > 0.0
    finally:
        plotter.close()
