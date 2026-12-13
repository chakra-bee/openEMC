"""Viewer Run-button wiring: background orchestration, plotting and recovery."""

from __future__ import annotations

import time

import pytest

from openemc.pipeline import Scenario
from tests.pipeline.helpers import FakeOrchestrator


def _pump(qapp, timeout_ms: int = 10_000) -> None:
    """Wait for the global thread pool and deliver queued signals."""

    from PySide6 import QtCore

    QtCore.QThreadPool.globalInstance().waitForDone(timeout_ms)
    for _ in range(5):
        qapp.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents)


def test_run_button_plots_probe_waveform(qapp, testboard_path, monkeypatch) -> None:
    monkeypatch.setattr("openemc.pipeline.orchestrator.Orchestrator", FakeOrchestrator)
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)
        assert app.run_button.isEnabled()

        finished = []
        app.simulation_finished.connect(finished.append)

        app._on_run_clicked()

        # The GUI thread returned immediately; the run is on the pool.
        assert app._pipeline_running is True
        assert app.run_button.isEnabled() is False
        assert len(app.waveforms.curves) == 1  # the initial demo curve

        _pump(qapp)

        assert app._pipeline_running is False
        assert app.run_button.isEnabled() is True
        assert len(finished) == 1
        assert app.last_result is finished[0]
        assert FakeOrchestrator.instances[-1].calls == 1

        curves = app.waveforms.curves
        assert len(curves) == 1
        assert "PROBE1" in curves[0].label
        assert "GND" in curves[0].label
        # x axis is ns, not seconds: the synthetic run lasts ~12 ns.
        assert curves[0].x.max() == pytest.approx(12.0, abs=0.1)
        assert curves[0].y.max() == pytest.approx(1.0e-3, rel=0.05)

        assert "coupling" in app.statusBar().currentMessage()
        assert "coupling" in app.last_summary
    finally:
        app.close()


def test_run_does_not_block_gui_thread(qapp, testboard_path, monkeypatch) -> None:
    class SlowOrchestrator(FakeOrchestrator):
        def run(self, scenario, *, progress=None, base_dir=None):
            time.sleep(0.25)
            return super().run(scenario, progress=progress, base_dir=base_dir)

    monkeypatch.setattr("openemc.pipeline.orchestrator.Orchestrator", SlowOrchestrator)
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)

        started = time.monotonic()
        app._on_run_clicked()
        elapsed = time.monotonic() - started
        assert elapsed < 0.15, f"Run click blocked the GUI thread for {elapsed:.3f} s"
        assert app._pipeline_running is True

        _pump(qapp)
        assert app._pipeline_running is False
        assert app.waveforms.curves
    finally:
        app.close()


def test_pipeline_failure_re_enables_button(qapp, testboard_path, monkeypatch) -> None:
    class FailingOrchestrator(FakeOrchestrator):
        def run(self, scenario, *, progress=None, base_dir=None):
            from openemc.pipeline import PipelineError

            raise PipelineError("em", "simulated engine failure")

    monkeypatch.setattr("openemc.pipeline.orchestrator.Orchestrator", FailingOrchestrator)
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)
        failures = []
        app.simulation_failed.connect(failures.append)

        app._on_run_clicked()
        _pump(qapp)

        assert app._pipeline_running is False
        assert app.run_button.isEnabled() is True
        assert failures and "simulated engine failure" in failures[0]
        assert "failed" in app.statusBar().currentMessage().casefold()
        assert len(app.waveforms.curves) == 1  # demo curve untouched
    finally:
        app.close()


def test_progress_bar_shows_absolute_fractions_and_hides_when_idle(
    qapp, testboard_path
) -> None:
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        assert app.progress_bar.isHidden() is True
        assert app.progress_bar.maximum() == 1000

        app._set_running_ui(True)
        assert app.progress_bar.isHidden() is False
        assert app.progress_bar.maximum() == 0  # indeterminate before first report

        app._on_pipeline_progress("em", 0.42, "run 1/2: FDTD: 63%")
        assert app.progress_bar.maximum() == 1000
        assert app.progress_bar.value() == 420  # absolute: no viewer rescaling
        assert "FDTD: 63%" in app.statusBar().currentMessage()
        assert "FDTD: 63%" in app.region_hint.text()

        app._on_pipeline_progress("em", 1.0, "2-port FDTD data ready")
        assert app.progress_bar.value() == 1000

        app._set_running_ui(False)
        assert app.progress_bar.isHidden() is True
        assert app.progress_bar.value() == 0
        assert app.run_button.isEnabled() is False  # no picks yet
    finally:
        app.close()


def test_build_scenario_model_matches_picks(qapp, testboard_path) -> None:
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)
        scenario = app.build_scenario_model()

        assert isinstance(scenario, Scenario)
        assert scenario.board == str(testboard_path)
        assert [region["net"] for region in scenario.regions] == ["SIG1", "GND"]
        assert scenario.workflow == "esd_bounce"
        assert scenario.spice == {"voltage_kv": 4.0}
    finally:
        app.close()


def test_run_button_plots_esd_bounce_when_spice_present(
    qapp, testboard_path, monkeypatch
) -> None:
    """An esd_bounce RunResult plots the SPICE bounce as the headline curve."""

    from dataclasses import replace

    from tests.pipeline.helpers import make_fake_spice_result

    class EsdOrchestrator(FakeOrchestrator):
        def run(self, scenario, *, progress=None, base_dir=None):
            result = super().run(scenario, progress=progress, base_dir=base_dir)
            metrics = dict(result.metrics)
            metrics.update(
                {
                    "bounce_peak_v": -0.231,
                    "bounce_peak_time_s": 1.2e-9,
                    "rebound_v": 0.02,
                    "rebound_time_s": 0.0,
                    "gun_voltage_v": 4000.0,
                }
            )
            return replace(
                result,
                metrics=metrics,
                spice_result=make_fake_spice_result(),
            )

    monkeypatch.setattr("openemc.pipeline.orchestrator.Orchestrator", EsdOrchestrator)
    from openemc.viewer.app import ViewerApp

    app = ViewerApp(testboard_path)
    try:
        app._handle_pick_point(5.0, -10.0)
        app._handle_pick_point(50.0, -40.0)
        app._on_run_clicked()
        _pump(qapp)

        assert app._pipeline_running is False
        curves = app.waveforms.curves
        assert len(curves) == 1
        assert "ESD bounce" in curves[0].label
        assert "PROBE1" in curves[0].label
        assert "GND" in curves[0].label
        assert curves[0].x.max() == pytest.approx(150.0, abs=1.0)
        assert curves[0].y.min() < -0.2

        assert "bounce peak" in app.last_summary
        assert "rebound" in app.last_summary
        assert "kV" in app.last_summary
        assert "bounce peak" in app.statusBar().currentMessage()
    finally:
        app.close()

