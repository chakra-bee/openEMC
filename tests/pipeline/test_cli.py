"""CLI tests: headless run (fake runner) and ODB++ import summary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openemc.cli import main_import, main_run
from openemc.pipeline import Scenario
from tests.pipeline.helpers import FakeRunner, make_fake_em_result


def _write_scenario(tmp_path, board_path):
    scenario = Scenario(
        name="cli-test",
        board=str(board_path),
        workflow="signaling",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        em={"cell_size_mm": 1.5, "end_time_s": 3.0e-9},
    )
    return scenario.save(tmp_path / "scenario.json")


def test_main_run_with_fake_runner(monkeypatch, capsys, tmp_path, testboard_path) -> None:
    monkeypatch.setattr(
        "openemc.em.Runner",
        lambda **kwargs: FakeRunner(result=make_fake_em_result()),
    )
    scenario_path = _write_scenario(tmp_path, testboard_path)
    outdir = tmp_path / "out"

    code = main_run([str(scenario_path), "-o", str(outdir), "--quiet", "--no-cache"])

    captured = capsys.readouterr()
    assert code == 0
    assert "openEMC run: cli-test" in captured.out
    assert "coupling" in captured.out
    assert "wall time" in captured.out
    assert (outdir / "run_result.json").is_file()
    assert (outdir / "scenario.json").is_file()
    assert (outdir / "em" / "em_result.npz").is_file()


def test_main_run_resolves_board_relative_to_scenario_file(
    monkeypatch, capsys, tmp_path, testboard_path
) -> None:
    import shutil

    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    board = tmp_path / "scenarios" / "odb" / "testboard.zip"
    board.parent.mkdir(parents=True)
    shutil.copyfile(testboard_path, board)

    scenario = Scenario(
        name="cli-relative",
        board="odb/testboard.zip",
        workflow="signaling",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
    )
    scenario_path = scenario.save(scenario_dir / "scenario.json")
    monkeypatch.chdir(empty)
    monkeypatch.setattr(
        "openemc.em.Runner",
        lambda **kwargs: FakeRunner(result=make_fake_em_result()),
    )

    code = main_run(
        [str(scenario_path), "-o", str(tmp_path / "out"), "--quiet", "--no-cache"]
    )

    assert code == 0
    assert "board: odb/testboard.zip" in capsys.readouterr().out
    assert (tmp_path / "out" / "run_result.json").is_file()


def test_main_run_cell_size_override(monkeypatch, tmp_path, testboard_path) -> None:
    runner = FakeRunner(result=make_fake_em_result())
    monkeypatch.setattr("openemc.em.Runner", lambda **kwargs: runner)
    scenario_path = _write_scenario(tmp_path, testboard_path)

    code = main_run(
        [
            str(scenario_path),
            "-o",
            str(tmp_path / "out"),
            "--cell-size",
            "2.5",
            "--quiet",
            "--no-cache",
        ]
    )

    assert code == 0
    assert runner.options[-1].cell_size_mm == 2.5


def test_main_run_missing_scenario_returns_2(capsys, tmp_path) -> None:
    code = main_run([str(tmp_path / "missing.json"), "--quiet"])
    assert code == 2
    assert "cannot read scenario" in capsys.readouterr().err


def test_main_run_engine_failure_returns_2(monkeypatch, capsys, tmp_path, testboard_path) -> None:
    runner = FakeRunner(error=RuntimeError("no engine"))
    monkeypatch.setattr("openemc.em.Runner", lambda **kwargs: runner)
    scenario_path = _write_scenario(tmp_path, testboard_path)

    code = main_run([str(scenario_path), "-o", str(tmp_path / "out"), "--quiet", "--no-cache"])

    assert code == 2
    assert "no engine" in capsys.readouterr().err


def test_main_run_esd_summary_reports_bounce(
    monkeypatch, capsys, tmp_path, testboard_path
) -> None:
    from openemc.pipeline import spice_stage
    from tests.pipeline.helpers import make_fake_spice_stage_result

    def fake_spice(em_results, spice_options=None, *, runner, out_dir, **kwargs):
        return make_fake_spice_stage_result(
            dict(spice_options or {}),
            directory=Path(out_dir),
        )

    monkeypatch.setattr(spice_stage, "run_esd_stage", fake_spice)
    runner = FakeRunner(result=make_fake_em_result())
    monkeypatch.setattr("openemc.em.Runner", lambda **kwargs: runner)
    scenario = Scenario(
        name="cli-esd",
        board=str(testboard_path),
        workflow="esd_bounce",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        em={"cell_size_mm": 1.5, "end_time_s": 3.0e-9},
        spice={"voltage_kv": 4.0},
    )
    scenario_path = scenario.save(tmp_path / "scenario.json")
    outdir = tmp_path / "out"

    code = main_run([str(scenario_path), "-o", str(outdir), "--quiet", "--no-cache"])

    captured = capsys.readouterr()
    assert code == 0
    assert "bounce peak" in captured.out
    assert "rebound" in captured.out
    assert "gun=4.0 kV" in captured.out
    assert (outdir / "spice" / "deck.cir").is_file()
    assert (outdir / "spice" / "spice_result.npz").is_file()
    assert runner.calls == 2


def test_main_import_testboard(capsys, testboard_path) -> None:
    code = main_import([str(testboard_path)])

    captured = capsys.readouterr()
    assert code == 0
    assert "Board:" in captured.out
    assert "F.CU" in captured.out
    assert "SIG1" in captured.out
    assert "Stackup" in captured.out
    assert "Vias: 6" in captured.out
    assert "Warnings" in captured.out


def test_main_import_json(capsys, testboard_path) -> None:
    code = main_import([str(testboard_path), "--json"])

    captured = capsys.readouterr()
    assert code == 0
    summary = json.loads(captured.out)
    assert "F.CU" in summary["copper_layers"]
    assert "SIG1" in summary["nets"]
    assert {item["refdes"] for item in summary["components"]} == {"J1", "U1", "R1"}
    assert summary["vias"] == 6
    assert summary["stackup"]


def test_main_import_missing_returns_2(capsys, tmp_path) -> None:
    code = main_import([str(tmp_path / "missing.zip")])
    assert code == 2
    assert "cannot import" in capsys.readouterr().err


def test_run_parse_errors_exit_2() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main_run([])
    assert excinfo.value.code == 2
