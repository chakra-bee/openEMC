"""Orchestrator ESD workflow tests with fake EM and SPICE stages."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from openemc.pipeline import Orchestrator, PipelineError, RunResult, Scenario, spice_stage
from tests.pipeline.helpers import (
    EmittingRunner,
    FakeRunner,
    make_fake_em_result,
    make_fake_spice_stage_result,
)


class KindRecordingRunner(FakeRunner):
    """Fake EM runner that records the requested port kinds per call."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.port_kinds: list[tuple[str, ...]] = []

    def run(self, board, stackup, ports, options, **kwargs):
        self.port_kinds.append(tuple(port.kind for port in ports))
        return super().run(board, stackup, ports, options, **kwargs)


@pytest.fixture
def esd_scenario(testboard_scenario):
    return testboard_scenario.with_updates(
        workflow="esd_bounce",
        spice={"voltage_kv": 4.0},
    )


@pytest.fixture
def recording_runner() -> KindRecordingRunner:
    return KindRecordingRunner(result=make_fake_em_result())


@pytest.fixture
def fake_spice(monkeypatch):
    calls: list[dict] = []

    def fake_run(em_results, spice_options=None, *, runner, out_dir, **kwargs):
        calls.append(
            {
                "em_results": em_results,
                "options": dict(spice_options or {}),
                "runner": runner,
                "out_dir": Path(out_dir),
                "kwargs": dict(kwargs),
            }
        )
        return make_fake_spice_stage_result(
            dict(spice_options or {}),
            directory=Path(out_dir),
        )

    monkeypatch.setattr(spice_stage, "run_esd_stage", fake_run)
    return calls


def test_esd_stage_order_progress_and_bounce_metrics(
    esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(esd_scenario, progress=lambda *event: events.append(event))

    stages = [stage for stage, _fraction, _message in events]
    order = [
        "import",
        "stackup",
        "regions",
        "ports",
        "em",
        "spice",
        "analysis",
        "done",
    ]
    positions = [stages.index(stage) for stage in order]
    assert positions == sorted(positions)
    fractions = [fraction for _stage, fraction, _message in events if fraction is not None]
    assert fractions == sorted(fractions)

    # Two excitation directions, then one SPICE run.
    assert recording_runner.calls == 2
    assert recording_runner.port_kinds == [("excite", "probe"), ("probe", "excite")]
    assert len(fake_spice) == 1
    assert fake_spice[0]["options"] == {"voltage_kv": 4.0}
    assert fake_spice[0]["kwargs"]["fmax_hz"] == pytest.approx(5.0e9)

    assert isinstance(result, RunResult)
    assert result.spice_result is not None
    assert result.em_result_reverse is not None
    assert result.metrics["bounce_peak_v"] < 0.0
    assert result.metrics["rebound_v"] > 0.0
    assert result.metrics["gun_voltage_v"] == pytest.approx(4000.0)
    assert result.metrics["coupling_ratio"] == pytest.approx(1.0e-3)
    assert result.stage_times_s["spice"] >= 0.0
    assert any("[spice]" in line for line in result.log)
    assert "bounce peak" in result.summary_text()
    assert "gun=4.0 kV" in result.summary_text()


def test_live_progress_maps_to_absolute_run_slices(esd_scenario, fake_spice) -> None:
    """Runner fractions land inside 8–45 % / 45–80 % with run prefixes."""

    runner = EmittingRunner()
    orchestrator = Orchestrator(runner=runner, spice_runner=object(), disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    orchestrator.run(esd_scenario, progress=lambda *event: events.append(event))

    assert runner.progress_calls == 6  # three updates per excitation direction
    fractions = [fraction for _stage, fraction, _message in events if fraction is not None]
    assert fractions == sorted(fractions)

    fdtd = [(f, m) for stage, f, m in events if stage == "em" and "FDTD:" in m]
    assert [round(fraction, 4) for fraction, _message in fdtd] == [
        0.08,
        0.265,
        0.45,
        0.45,
        0.625,
        0.80,
    ]
    assert [message for _fraction, message in fdtd] == [
        "run 1/2: FDTD: 0%",
        "run 1/2: FDTD: 50%",
        "run 1/2: FDTD: 100%",
        "run 2/2: FDTD: 0%",
        "run 2/2: FDTD: 50%",
        "run 2/2: FDTD: 100%",
    ]

    spice = [(f, m) for stage, f, m in events if stage == "spice"]
    assert [round(fraction, 4) for fraction, _message in spice] == [0.80, 0.82, 0.86, 0.97]
    assert "gun" in spice[0][1]
    assert "ngspice finished" in spice[-1][1]


def test_spice_option_change_does_not_rerun_fdtd(
    esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )

    orchestrator.run(esd_scenario)
    assert recording_runner.calls == 2
    assert len(fake_spice) == 1

    # Unchanged scenario: both FDTD results and the SPICE result are reused.
    orchestrator.run(esd_scenario)
    assert recording_runner.calls == 2
    assert len(fake_spice) == 1

    # SPICE-only change: both FDTD directions stay cached, SPICE re-runs.
    orchestrator.run(
        esd_scenario.with_updates(spice={"voltage_kv": 8.0})
    )
    assert recording_runner.calls == 2
    assert len(fake_spice) == 2
    assert fake_spice[-1]["options"] == {"voltage_kv": 8.0}

    # EM option change invalidates both FDTD directions.
    orchestrator.run(esd_scenario.with_em(cell_size_mm=2.0))
    assert recording_runner.calls == 4
    assert len(fake_spice) == 3


def test_run_result_persists_spice_and_reverse_em(
    tmp_path, esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )
    result = orchestrator.run(esd_scenario)

    target = result.save(tmp_path / "artifacts")
    restored = RunResult.load(target)

    assert restored.spice_result is not None
    assert restored.em_result_reverse is not None
    np.testing.assert_allclose(restored.spice_result.time_s, result.spice_result.time_s)
    np.testing.assert_allclose(
        restored.spice_result.voltage("prb"),
        result.spice_result.voltage("prb"),
    )
    assert restored.spice_deck_text.startswith("* fake ESD deck")
    assert restored.spice_subcircuit_text.startswith(".SUBCKT OPENEMC_BOARD")
    assert restored.spice_touchstone_text.startswith("# fake 2-port")
    assert restored.spice_metadata["gun"]["voltage_v"] == pytest.approx(4000.0)
    assert restored.metrics["bounce_peak_v"] == pytest.approx(
        result.metrics["bounce_peak_v"]
    )
    assert (target / "em_reverse" / "em_result.npz").is_file()
    assert (target / "spice" / "deck.cir").is_file()
    assert (target / "spice" / "OPENEMC_BOARD.sp").is_file()
    assert (target / "spice" / "board.s2p").is_file()
    assert (target / "spice" / "spice_result.npz").is_file()


def test_signaling_workflow_stays_em_only(
    testboard_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(runner=recording_runner, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(testboard_scenario, progress=lambda *event: events.append(event))

    assert "spice" not in [stage for stage, _f, _m in events]
    assert fake_spice == []
    assert recording_runner.calls == 1
    assert result.spice_result is None
    assert result.em_result_reverse is None
    assert "spice" not in result.stage_times_s
    assert "bounce_peak_v" not in result.metrics
    assert "coupling" in result.summary_text()


def test_spice_failure_is_attributed_to_spice_stage(
    monkeypatch, esd_scenario, recording_runner
) -> None:
    def explode(*_args, **_kwargs):
        raise RuntimeError("vector fit exploded")

    monkeypatch.setattr(spice_stage, "run_esd_stage", explode)
    orchestrator = Orchestrator(runner=recording_runner, disk_cache=False)

    with pytest.raises(PipelineError) as excinfo:
        orchestrator.run(esd_scenario)

    assert excinfo.value.stage == "spice"
    assert "vector fit exploded" in str(excinfo.value)
    assert isinstance(excinfo.value.cause, RuntimeError)


def test_unknown_spice_option_warns(
    esd_scenario, recording_runner, fake_spice
) -> None:
    scenario = esd_scenario.with_updates(spice={"voltage_kv": 4.0, "not_a_gun_knob": 1})
    orchestrator = Orchestrator(runner=recording_runner, disk_cache=False)

    with pytest.warns(UserWarning, match="unknown SPICE option"):
        result = orchestrator.run(scenario)

    assert result.spice_result is not None


def test_component_overlay_changes_rerun_spice_not_fdtd(
    esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )
    components = [
        {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"}
    ]
    overlay = esd_scenario.with_updates(
        spice={"voltage_kv": 4.0, "components": components}
    )

    orchestrator.run(esd_scenario)
    assert recording_runner.calls == 2
    assert len(fake_spice) == 1

    orchestrator.run(overlay)
    assert recording_runner.calls == 2  # FDTD reused
    assert len(fake_spice) == 2
    assert fake_spice[-1]["options"]["components"] == components


def test_artifact_metadata_and_overlay_delta(
    esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )
    components = [
        {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"}
    ]
    bare = orchestrator.run(esd_scenario)
    overlay = orchestrator.run(
        esd_scenario.with_updates(spice={"voltage_kv": 4.0, "components": components})
    )

    assert overlay.metrics["fit_artifact"]["flagged"] is False
    assert overlay.spice_metadata["fit_artifact"]["flagged"] is False
    delta = overlay.metrics["overlay_delta"]
    assert delta["available"] is True
    assert delta["bare_bounce_peak_v"] == pytest.approx(bare.metrics["bounce_peak_v"])
    assert delta["delta_v"] == pytest.approx(0.0)


def test_overlay_delta_is_absent_without_a_cached_bare_run(
    esd_scenario, recording_runner, fake_spice
) -> None:
    orchestrator = Orchestrator(
        runner=recording_runner,
        spice_runner=object(),
        disk_cache=False,
    )
    overlay = esd_scenario.with_updates(
        spice={
            "voltage_kv": 4.0,
            "components": [
                {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection"}
            ],
        }
    )

    result = orchestrator.run(overlay)
    assert "overlay_delta" not in result.metrics


def test_esd_requires_exactly_two_ports(tmp_path, recording_runner, fake_spice) -> None:
    scenario = Scenario(
        board=str(tmp_path / "unused.zip"),
        workflow="esd_bounce",
        regions=[{"x": 0.0, "y": 0.0}],
    )
    # The board is re-used from the scenario fixture path in the valid tests;
    # here we only need the port check, so reach it directly.
    orchestrator = Orchestrator(runner=recording_runner, disk_cache=False)
    ports = [
        _dummy_port(1, "excite"),
        _dummy_port(2, "probe"),
        _dummy_port(3, "probe"),
    ]

    with pytest.raises(PipelineError) as excinfo:
        orchestrator._run_em_stage(
            board=object(),
            stackup=object(),
            ports=ports,
            options=None,
            scenario=scenario,
            board_key="board",
            esd=True,
            notify=lambda *_args: None,
            stage_times={},
        )

    assert excinfo.value.stage == "em"
    assert "exactly two ports" in str(excinfo.value)
    assert recording_runner.calls == 0


def _dummy_port(number: int, kind: str):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class DummyPort:
        number: int
        kind: str

        def as_dict(self):
            return {"number": self.number, "kind": self.kind}

    return DummyPort(number=number, kind=kind)
