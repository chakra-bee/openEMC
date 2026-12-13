"""Multi-observation workflow: one FDTD map, one SPICE run, per-probe output."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from openemc.pipeline import Orchestrator, PipelineError, RunResult, Scenario, spice_stage
from tests.pipeline.helpers import (
    FakeRunner,
    make_fake_multi_em_result,
    make_fake_multiprobe_spice_stage_result,
)


class PortEchoRunner(FakeRunner):
    """Fake runner that returns its result with the requested port metadata."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.requested_ports: list[object] = []

    def run(self, board, stackup, ports, options, **kwargs):
        result = super().run(board, stackup, ports, options, **kwargs)
        requested = list(ports)
        self.requested_ports = requested
        echoed = tuple(
            replace(
                port,
                name=requested[index].name,
                net=requested[index].net,
                layer=requested[index].layer,
            )
            for index, port in enumerate(result.ports)
        )
        return replace(result, ports=echoed)


def _multiprobe_scenario(testboard_path: Path) -> Scenario:
    return Scenario(
        name="multiprobe-testboard",
        board=str(testboard_path),
        workflow="multi_probe",
        regions=[
            {"name": "STRIKE", "kind": "injection", "x": 5.0, "y": -10.0},
        ],
        probes=[
            {"name": "MID_GND", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        differential_pairs=[
            {
                "name": "U1_SIG1_SIG2",
                "layer": "F.CU",
                "a": {"x": 95.6, "y": -10.0},
                "b": {"x": 95.6, "y": -12.0},
            }
        ],
        em={
            "cell_size_mm": 1.5,
            "region_mm": [0.0, -50.0, 100.0, -5.0],
            "end_time_s": 3.0e-9,
            "num_threads": 1,
        },
        spice={"voltage_kv": 4.0},
    )


@pytest.fixture
def fake_multiprobe_spice(monkeypatch):
    calls: list[dict] = []

    def fake_run(em_result, spice_options=None, *, runner, out_dir, **kwargs):
        calls.append(
            {
                "em_result": em_result,
                "options": dict(spice_options or {}),
                "runner": runner,
                "out_dir": Path(out_dir),
                "kwargs": dict(kwargs),
            }
        )
        return make_fake_multiprobe_spice_stage_result(
            em_result,
            dict(spice_options or {}),
            directory=Path(out_dir),
        )

    monkeypatch.setattr(spice_stage, "run_multi_probe_stage", fake_run)
    return calls


def test_one_fdtd_run_feeds_all_probes_and_one_spice_run(
    testboard_path, fake_multiprobe_spice
) -> None:
    runner = PortEchoRunner(result=make_fake_multi_em_result(probe_count=2))
    orchestrator = Orchestrator(
        runner=runner,
        spice_runner=object(),
        disk_cache=False,
    )
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(
        _multiprobe_scenario(testboard_path),
        progress=lambda *event: events.append(event),
    )

    # One forward FDTD run for the whole map.
    assert runner.calls == 1
    assert len(fake_multiprobe_spice) == 1
    assert [port.kind for port in result.em_result.ports] == [
        "excite",
        "probe",
        "probe",
    ]
    differential = runner.requested_ports[2]
    assert differential.name == "U1_SIG1_SIG2"
    assert differential.differential is True
    assert differential.direction == "y"
    assert result.em_result_reverse is None

    # Stage metadata records the single run.
    assert result.metrics["fdtd_runs"] == 1
    assert result.metrics["probe_count"] == 2
    assert set(result.metrics["probe_bounce"]) == {"2", "3"}
    assert result.metrics["probe_bounce"]["2"]["name"] == "MID_GND"
    assert result.metrics["probe_metrics"]["2"]["coupling_ratio"] is not None
    assert "probe bounce" in result.summary_text()
    assert "MID_GND" in result.summary_text()

    stages = [stage for stage, _fraction, _message in events]
    assert stages.index("em") < stages.index("spice") < stages.index("analysis")
    fractions = [fraction for _stage, fraction, _message in events if fraction is not None]
    assert fractions == sorted(fractions)

    curves = result.spice_waveforms()
    assert len(curves) == 2
    assert {label.split(" (")[0] for label, _time, _voltage in curves} == {
        "MID_GND",
        "U1_SIG1_SIG2",
    }
    assert all(np.all(np.isfinite(curve[2])) for curve in curves)


def test_multiprobe_caching_is_one_key_for_the_whole_map(
    testboard_path, fake_multiprobe_spice
) -> None:
    runner = FakeRunner(result=make_fake_multi_em_result(probe_count=2))
    orchestrator = Orchestrator(
        runner=runner,
        spice_runner=object(),
        disk_cache=False,
    )
    scenario = _multiprobe_scenario(testboard_path)

    orchestrator.run(scenario)
    assert runner.calls == 1
    assert len(fake_multiprobe_spice) == 1

    # Unchanged scenario: both the FDTD map and the SPICE run are reused.
    orchestrator.run(scenario)
    assert runner.calls == 1
    assert len(fake_multiprobe_spice) == 1

    # SPICE-only change reuses the FDTD map.
    orchestrator.run(scenario.with_updates(spice={"voltage_kv": 8.0}))
    assert runner.calls == 1
    assert len(fake_multiprobe_spice) == 2
    assert fake_multiprobe_spice[-1]["options"] == {"voltage_kv": 8.0}

    # EM option change invalidates exactly the one FDTD map.
    orchestrator.run(scenario.with_em(cell_size_mm=2.0))
    assert runner.calls == 2
    assert len(fake_multiprobe_spice) == 3


def test_multiprobe_result_persists_probe_metrics_and_waveforms(
    tmp_path, testboard_path, fake_multiprobe_spice
) -> None:
    runner = FakeRunner(result=make_fake_multi_em_result(probe_count=2))
    orchestrator = Orchestrator(
        runner=runner,
        spice_runner=object(),
        disk_cache=False,
    )
    result = orchestrator.run(_multiprobe_scenario(testboard_path))

    target = result.save(tmp_path / "artifacts")
    restored = RunResult.load(target)

    assert restored.metrics["fdtd_runs"] == 1
    assert restored.metrics["probe_bounce"]["3"]["bounce_peak_v"] == pytest.approx(
        result.metrics["probe_bounce"]["3"]["bounce_peak_v"]
    )
    assert restored.spice_touchstone_name == "board.s3p"
    assert (target / "spice" / "board.s3p").is_file()
    assert len(restored.spice_waveforms()) == 2


def test_multiprobe_requires_exactly_one_injection(
    testboard_path, fake_multiprobe_spice
) -> None:
    scenario = _multiprobe_scenario(testboard_path).with_updates(
        regions=[
            {"name": "A", "kind": "probe", "x": 50.0, "y": -40.0},
            {"name": "B", "kind": "probe", "x": 60.0, "y": -30.0},
        ],
        probes=[],
        differential_pairs=[],
    )
    runner = FakeRunner(result=make_fake_multi_em_result(probe_count=2))
    orchestrator = Orchestrator(runner=runner, spice_runner=object(), disk_cache=False)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(scenario)

    assert excinfo.value.stage == "ports"
    assert "exactly one injection" in str(excinfo.value)
    assert runner.calls == 0
