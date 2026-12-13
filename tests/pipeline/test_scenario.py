"""Scenario model tests: validation and JSON round-trips."""

from __future__ import annotations

import json

import pytest

from openemc.pipeline import Scenario


def test_scenario_roundtrip_via_json() -> None:
    scenario = Scenario(
        name="roundtrip",
        notes="test notes",
        board="examples/testboard/odb/testboard.zip",
        workflow="signaling",
        regions=[
            {
                "name": "SRC",
                "kind": "injection",
                "x": 5.0,
                "y": -10.0,
                "layer": "F.CU",
                "net": "SIG1",
                "radius": 0.5,
                "snapped": True,
            },
            {"name": "OBS", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        em={"cell_size_mm": 1.5, "region_mm": [0.0, -50.0, 55.0, -5.0]},
        spice={"source": {"model": "iec_61000_4_2"}, "components": {"R1": 1000.0}},
    )

    restored = Scenario.from_json(scenario.to_json())

    assert restored == scenario
    assert restored.workflow == "signaling"
    assert restored.spice["components"]["R1"] == 1000.0


def test_scenario_save_and_load(tmp_path) -> None:
    scenario = Scenario(
        name="saved",
        board="/tmp/board.zip",
        regions=[{"x": 1.0, "y": 2.0, "kind": "injection"}],
        em={"padding_mm": 4.0},
    )
    path = scenario.save(tmp_path / "saved")

    assert path.suffix == ".json"
    assert path.is_file()
    document = json.loads(path.read_text())
    assert document["version"] == 1
    assert document["board"] == "/tmp/board.zip"
    assert Scenario.load(path) == scenario


def test_scenario_accepts_viewer_payload() -> None:
    payload = {
        "board": "examples/testboard/odb/testboard.zip",
        "regions": [{"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0}],
    }
    scenario = Scenario.from_dict(payload)

    assert scenario.workflow == "esd_bounce"
    assert scenario.em == {}
    assert scenario.spice == {}
    assert scenario.regions[0]["name"] == "INJ1"


def test_scenario_rejects_bad_workflow_and_region() -> None:
    with pytest.raises(ValueError, match="workflow"):
        Scenario(workflow="not-a-workflow")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="x/y"):
        Scenario(regions=[{"name": "missing"}])


def test_scenario_board_path_resolution(tmp_path) -> None:
    scenario = Scenario(board="odb/board.zip")
    assert scenario.resolved_board(tmp_path) == (tmp_path / "odb" / "board.zip").resolve()


def test_scenario_edit_helpers() -> None:
    scenario = Scenario(name="base", regions=[{"x": 0.0, "y": 0.0}])
    updated = scenario.with_em(cell_size_mm=2.0).with_board("/tmp/other.zip")

    assert scenario.em == {}
    assert updated.em == {"cell_size_mm": 2.0}
    assert updated.board == "/tmp/other.zip"
    assert updated.with_updates(name="renamed").name == "renamed"


def test_project_layout_and_scenario_handling(tmp_path) -> None:
    from openemc.pipeline import Project

    project = Project.open(tmp_path / ".openemc").ensure()
    assert project.scenarios_dir.is_dir()
    assert project.runs_dir.is_dir()
    assert project.cache_dir.is_dir()
    assert project.list_scenarios() == []

    scenario = Scenario(name="proj test", board="board.zip", regions=[{"x": 1.0, "y": 2.0}])
    path = project.save_scenario(scenario)

    assert path == project.scenario_path("proj-test")
    assert project.list_scenarios() == [path]
    assert project.load_scenario("proj test") == scenario
    assert project.load_scenario(path) == scenario
    assert project.run_dir("first run").is_dir()
