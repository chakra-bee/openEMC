"""Off-screen smoke tests for the Qt viewer application."""

from __future__ import annotations

import pytest

from openemc.viewer.app import APP_TITLE, ViewerApp


def test_public_viewer_exports() -> None:
    from openemc.viewer import BoardScene, RegionPicker, ViewerApp, WaveformPanel

    assert ViewerApp is not None
    assert RegionPicker is not None
    assert WaveformPanel is not None
    assert BoardScene is not None


def test_empty_app_starts_with_prompt(qapp) -> None:
    app = ViewerApp()
    try:
        assert app.board is None
        assert app.board_path is None
        assert app.view_stack.currentIndex() == 0
        assert not app.run_button.isEnabled()
        assert not app.undo_button.isEnabled()
        assert not app.clear_button.isEnabled()
        assert app.windowTitle() == APP_TITLE
    finally:
        app.close()


def test_app_loads_testboard_and_picks_two_regions(qapp, testboard_path) -> None:
    app = ViewerApp(testboard_path)
    try:
        assert app.board is not None
        assert app.board_path == testboard_path
        assert app.board_scene is not None
        assert app.picker is not None
        assert app.view_stack.currentIndex() == 1
        assert app.region_list.count() == 0
        assert not app.run_button.isEnabled()

        injection = app._handle_pick_point(5.0, -10.0)
        assert injection is not None
        assert injection.kind == "injection"
        assert injection.name == "INJ1"
        assert injection.net == "SIG1"
        assert app.region_list.count() == 1
        assert not app.run_button.isEnabled()  # still missing a probe

        probe = app._handle_pick_point(50.0, -40.0)
        assert probe is not None
        assert probe.kind == "probe"
        assert probe.name == "PROBE1"
        assert probe.net == "GND"
        assert app.region_list.count() == 2
        assert app.run_button.isEnabled()

        assert "INJ1" in app.region_list.item(0).text()
        assert "SIG1" in app.region_list.item(0).text()
        assert "PROBE1" in app.region_list.item(1).text()
        assert "GND" in app.region_list.item(1).text()

        scenario = app.build_scenario()
        assert scenario["board"].endswith("testboard.zip")
        assert [region["name"] for region in scenario["regions"]] == ["INJ1", "PROBE1"]
    finally:
        app.close()


def test_run_requested_signal_carries_scenario(qapp, testboard_path) -> None:
    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)

        emitted = []
        app.run_requested.connect(emitted.append)
        scenario = app.run_simulation()

        assert emitted == [scenario]
        assert scenario["regions"][0]["net"] == "SIG1"
        assert scenario["regions"][1]["net"] == "GND"
        assert app.last_scenario is scenario
    finally:
        app.close()


def test_undo_and_clear_picks(qapp, testboard_path) -> None:
    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)

        removed = app.undo_pick()
        assert removed is not None
        assert removed.name == "PROBE1"
        assert app.region_list.count() == 1

        cleared = app.clear_picks()
        assert [region.name for region in cleared] == ["INJ1"]
        assert app.region_list.count() == 0
        assert not app.undo_button.isEnabled()
        assert not app.run_button.isEnabled()
    finally:
        app.close()


def test_failed_pick_is_reported_without_crashing(qapp, testboard_path) -> None:
    app = ViewerApp(testboard_path)
    try:
        with pytest.warns(UserWarning, match="pick ignored"):
            result = app._handle_pick_point(500.0, 500.0)
        assert result is None
        assert app.region_list.count() == 0
        assert "ignored" in app.statusBar().currentMessage().casefold()
    finally:
        app.close()


def test_gun_voltage_spin_feeds_the_scenario(qapp, testboard_path) -> None:
    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)

        assert app.gun_voltage_spin.minimum() == pytest.approx(0.5)
        assert app.gun_voltage_spin.maximum() == pytest.approx(16.0)
        assert app.gun_voltage_spin.singleStep() == pytest.approx(0.5)
        assert app.gun_voltage_spin.value() == pytest.approx(4.0)
        assert app.build_scenario_model().spice == {"voltage_kv": 4.0}

        app.gun_voltage_spin.setValue(8.0)
        scenario = app.build_scenario_model()
        assert scenario.workflow == "esd_bounce"
        assert scenario.spice == {"voltage_kv": 8.0}
    finally:
        app.close()
