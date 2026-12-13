"""Orchestrator tests with a fake EM runner (no openEMS needed)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from openemc.config import OpenEMCConfig
from openemc.pipeline import Orchestrator, PipelineError, RunResult, Scenario
from tests.pipeline.helpers import EmittingRunner, FakeRunner, make_fake_em_result


def test_stage_order_progress_and_metrics(testboard_scenario, fake_runner) -> None:
    orchestrator = Orchestrator(config=OpenEMCConfig(), runner=fake_runner, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(testboard_scenario, progress=lambda *event: events.append(event))

    stages = [stage for stage, _fraction, _message in events]
    for stage in ("import", "stackup", "regions", "ports", "em", "analysis", "done"):
        assert stage in stages
    fractions = [fraction for _stage, fraction, _message in events if fraction is not None]
    assert fractions == sorted(fractions)
    assert events[-1][0] == "done"
    assert events[-1][1] == 1.0

    assert fake_runner.calls == 1
    assert result.scenario == testboard_scenario
    assert [port.name for port in result.em_result.ports] == ["INJ1", "PROBE1"]
    assert result.metrics["coupling_ratio"] == pytest.approx(1.0e-3)
    assert result.metrics["ports"]["2"]["net"] == "GND"
    assert result.metrics["ports"]["2"]["peak_freqs_hz"]
    assert result.stage_times_s["em"] >= 0.0
    assert result.wall_time_s >= 0.0
    assert any("[stackup]" in line for line in result.log)


def test_board_and_em_caches_reuse(testboard_scenario, fake_runner) -> None:
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)

    first = orchestrator.run(testboard_scenario)
    second = orchestrator.run(testboard_scenario)

    assert fake_runner.calls == 1
    assert first.metrics["coupling_ratio"] == second.metrics["coupling_ratio"]

    changed = testboard_scenario.with_em(cell_size_mm=2.0)
    orchestrator.run(changed)

    assert fake_runner.calls == 2
    assert fake_runner.options[-1].cell_size_mm == 2.0


def test_board_import_cached_per_path(monkeypatch, testboard_path, fake_runner) -> None:
    import openemc.odb as odb_module

    real_load = odb_module.load
    calls: list[str] = []

    def counting_load(path):
        calls.append(str(path))
        return real_load(path)

    monkeypatch.setattr(odb_module, "load", counting_load)
    scenario = Scenario(
        board=str(testboard_path),
        workflow="signaling",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
    )
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)

    orchestrator.run(scenario)
    orchestrator.run(scenario.with_em(cell_size_mm=2.0))

    assert fake_runner.calls == 2
    assert len(calls) == 1


def test_em_error_is_attributed_to_stage(testboard_scenario) -> None:
    runner = FakeRunner(error=RuntimeError("engine exploded"))
    orchestrator = Orchestrator(runner=runner, disk_cache=False)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(testboard_scenario)

    error = excinfo.value
    assert error.stage == "em"
    assert "engine exploded" in str(error)
    assert isinstance(error.cause, RuntimeError)


def test_invalid_region_fails_at_ports_stage(testboard_path, fake_runner) -> None:
    scenario = Scenario(
        board=str(testboard_path),
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "LOST", "kind": "probe", "x": 1000.0, "y": 1000.0},
        ],
    )
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(scenario)

    assert excinfo.value.stage == "ports"
    assert fake_runner.calls == 0


def test_missing_board_fails_at_import_stage(tmp_path, fake_runner) -> None:
    scenario = Scenario(board=str(tmp_path / "nope.zip"), regions=[{"x": 0.0, "y": 0.0}])
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(scenario)

    assert excinfo.value.stage == "import"


def test_relative_board_resolves_via_scenario_directory(
    monkeypatch, tmp_path, testboard_path, fake_runner
) -> None:
    import shutil

    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    board = tmp_path / "scenarios" / "odb" / "testboard.zip"
    board.parent.mkdir(parents=True)
    shutil.copyfile(testboard_path, board)

    scenario = Scenario(
        name="relative-board",
        board="odb/testboard.zip",
        workflow="signaling",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
    )
    scenario_path = scenario.save(scenario_dir / "scenario.json")
    loaded = Scenario.load(scenario_path)
    monkeypatch.chdir(empty)

    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)
    result = orchestrator.run(loaded)

    assert fake_runner.calls == 1
    assert result.scenario.board == "odb/testboard.zip"
    assert any(str(board.resolve()) in line for line in result.log)


def test_unknown_em_option_is_rejected(testboard_scenario, fake_runner) -> None:
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)
    scenario = testboard_scenario.with_em(not_a_real_option=1)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(scenario)

    assert excinfo.value.stage == "em"
    assert "unknown EM option" in str(excinfo.value)


def test_run_result_save_and_load(tmp_path, testboard_scenario, fake_runner) -> None:
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)
    result = orchestrator.run(testboard_scenario)

    target = result.save(tmp_path / "result")
    restored = RunResult.load(target)

    assert (target / "scenario.json").is_file()
    assert (target / "em" / "em_result.npz").is_file()
    assert (target / "run_result.json").is_file()
    assert restored.scenario == testboard_scenario
    assert restored.metrics["coupling_ratio"] == pytest.approx(result.metrics["coupling_ratio"])
    assert restored.em_result.port(2).name == "PROBE1"
    assert restored.stage_times_s == result.stage_times_s


def test_disk_cache_reused_across_orchestrators(tmp_path, testboard_scenario, fake_runner) -> None:
    config = replace(OpenEMCConfig(), scratch_dir=tmp_path)
    first_runner = FakeRunner()
    Orchestrator(config=config, runner=first_runner, disk_cache=True).run(testboard_scenario)
    assert first_runner.calls == 1

    second_runner = FakeRunner()
    second = Orchestrator(config=config, runner=second_runner, disk_cache=True).run(
        testboard_scenario
    )

    assert second_runner.calls == 0
    assert second.metrics["coupling_ratio"] == pytest.approx(1.0e-3)
    assert any("disk" in line for line in second.log)


def test_progress_callback_is_optional_and_robust(testboard_scenario, fake_runner) -> None:
    orchestrator = Orchestrator(runner=fake_runner, disk_cache=False)
    result = orchestrator.run(testboard_scenario, progress=None)
    assert result.metrics["probe_port"] == 2


def test_signaling_live_progress_uses_single_8_to_97_slice(testboard_scenario) -> None:
    """A signaling run has one FDTD run spanning 8 %–97 % and no run prefix."""

    runner = EmittingRunner()
    orchestrator = Orchestrator(runner=runner, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    orchestrator.run(testboard_scenario, progress=lambda *event: events.append(event))

    fdtd = [(f, m) for stage, f, m in events if stage == "em" and m.startswith("FDTD:")]
    assert [round(fraction, 4) for fraction, _message in fdtd] == [0.08, 0.525, 0.97]
    assert [message for _fraction, message in fdtd] == [
        "FDTD: 0%",
        "FDTD: 50%",
        "FDTD: 100%",
    ]

    fractions = [fraction for _stage, fraction, _message in events if fraction is not None]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0


def test_runner_without_progress_kwarg_still_runs(testboard_scenario) -> None:
    """Old custom runners (no ``progress`` parameter) remain supported."""

    class LegacyRunner:
        def __init__(self) -> None:
            self.calls = 0
            self.result = make_fake_em_result()

        def run(self, board, stackup, ports, options):
            self.calls += 1
            return self.result

    legacy = LegacyRunner()
    orchestrator = Orchestrator(runner=legacy, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(
        testboard_scenario, progress=lambda *event: events.append(event)
    )

    assert legacy.calls == 1
    assert result.em_result is legacy.result
    assert any(stage == "analysis" for stage, _f, _m in events)
