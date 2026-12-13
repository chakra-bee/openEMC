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


def test_scenario_component_overlay_roundtrips() -> None:
    scenario = Scenario(
        name="overlay",
        board="examples/testboard/odb/testboard.zip",
        regions=[{"x": 5.0, "y": -10.0}, {"x": 50.0, "y": -40.0}],
        spice={
            "voltage_kv": 4.0,
            "components": [
                {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"},
                {"refdes": "R1", "kind": "res", "value": "4k7", "at": "injection", "config": "series"},
            ],
        },
    )
    restored = Scenario.from_json(scenario.to_json())
    assert restored == scenario
    assert restored.spice["components"][0]["value"] == "100n"
    assert restored.spice["components"][1]["config"] == "series"


def test_multiprobe_scenario_roundtrips_probes_and_differential_pairs() -> None:
    scenario = Scenario(
        name="multiprobe-roundtrip",
        board="examples/testboard/odb/testboard.zip",
        workflow="multi_probe",
        regions=[{"name": "STRIKE", "kind": "injection", "x": 5.0, "y": -10.0}],
        probes=[{"name": "MID_GND", "kind": "probe", "x": 50.0, "y": -40.0}],
        differential_pairs=[
            {
                "name": "U1_SIG1_SIG2",
                "layer": "F.CU",
                "a": {"x": 95.6, "y": -10.0},
                "b": {"x": 95.6, "y": -12.0},
            }
        ],
    )

    restored = Scenario.from_json(scenario.to_json())

    assert restored == scenario
    assert restored.workflow == "multi_probe"
    assert restored.probes[0]["name"] == "MID_GND"
    assert restored.differential_pairs[0]["layer"] == "F.CU"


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


def _touch_board(path) -> None:
    """Create a placeholder board (file or extracted directory) at *path*."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"board")


def test_resolved_board_prefers_working_directory(tmp_path, monkeypatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    _touch_board(work / "odb" / "board.zip")
    _touch_board(scenario_dir / "odb" / "board.zip")
    scenario = Scenario(board="odb/board.zip", parent=scenario_dir)
    monkeypatch.chdir(work)

    assert scenario.resolved_board() == (work / "odb" / "board.zip").resolve()


def test_resolved_board_falls_back_to_scenario_directory(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    board = scenario_dir / "odb" / "board.zip"
    _touch_board(board)
    scenario = Scenario(board="odb/board.zip", parent=scenario_dir)
    monkeypatch.chdir(empty)

    assert scenario.resolved_board() == board.resolve()


def test_resolved_board_falls_back_to_scenario_parent(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    board = tmp_path / "scenarios" / "odb" / "board.zip"
    _touch_board(board)
    scenario = Scenario(board="odb/board.zip", parent=scenario_dir)
    monkeypatch.chdir(empty)

    assert scenario.resolved_board() == board.resolve()


def test_resolved_board_falls_back_to_repo_root(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'test'\n", encoding="utf-8")
    scenario_dir = repo / "examples" / "testboard" / "scenarios"
    board = repo / "examples" / "testboard" / "odb" / "board.zip"
    _touch_board(board)
    scenario = Scenario(
        board="examples/testboard/odb/board.zip",
        parent=scenario_dir,
    )
    monkeypatch.chdir(empty)

    assert scenario.resolved_board() == board.resolve()


def test_resolved_board_falls_back_to_scenario_relative_when_missing(
    tmp_path, monkeypatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    scenario_dir.mkdir(parents=True)
    scenario = Scenario(board="odb/missing.zip", parent=scenario_dir)
    monkeypatch.chdir(empty)

    assert scenario.resolved_board() == (scenario_dir / "odb" / "missing.zip").resolve()


def test_resolved_board_keeps_absolute_paths_untouched(tmp_path) -> None:
    board = tmp_path / "does" / "not" / "exist.zip"
    scenario = Scenario(board=str(board), parent=tmp_path / "scenarios")

    assert scenario.resolved_board() == board


def test_load_remembers_scenario_directory(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    scenario_dir = tmp_path / "scenarios" / "x"
    board = tmp_path / "scenarios" / "odb" / "board.zip"
    _touch_board(board)
    scenario = Scenario(name="loaded", board="odb/board.zip", regions=[{"x": 1.0, "y": 2.0}])
    path = scenario.save(scenario_dir / "scenario.json")

    loaded = Scenario.load(path)
    monkeypatch.chdir(empty)

    assert loaded.parent == scenario_dir.resolve()
    assert loaded == scenario
    assert loaded.resolved_board() == board.resolve()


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
