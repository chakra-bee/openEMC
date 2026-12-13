"""Runner configuration, script generation and subprocess guards."""

from __future__ import annotations

import pytest

from openemc.board import regions_from_points
from openemc.board.stackup import Stackup
from openemc.em.ports import ports_from_differential_pairs, ports_from_regions
from openemc.em.runner import (
    EmRunnerError,
    Runner,
    RunOptions,
    render_runner_script,
)
from openemc.odb.model import Board


def _ports(board: Board, stackup: Stackup):
    regions = regions_from_points(
        board,
        [("SRC", "injection", 5.0, -10.0), ("PROBE", "observation", 50.0, -40.0)],
        stackup=stackup,
    )
    return ports_from_regions(board, stackup, regions)


def test_run_options_derived_values() -> None:
    options = RunOptions(cell_size_mm=2.0, accuracy=2.0, fmax_hz=6e9)
    assert options.effective_cell_mm == pytest.approx(1.0)
    assert options.resolved_f0_hz == pytest.approx(3e9)
    assert options.resolved_fc_hz == pytest.approx(3e9)
    assert options.pulse_length_s == pytest.approx(2.0 / 3e9)
    assert options.resolved_end_time_s == pytest.approx(3.0 * 2.0 / 3e9)
    assert options.resolved_min_cell_mm == pytest.approx(0.05)


def test_run_options_validation() -> None:
    with pytest.raises(ValueError):
        RunOptions(cell_size_mm=0.0)
    with pytest.raises(ValueError):
        RunOptions(padding_mm=0.0)
    with pytest.raises(ValueError):
        RunOptions(fmax_hz=0.0)
    with pytest.raises(ValueError):
        RunOptions(accuracy=0.0)
    with pytest.raises(ValueError):
        RunOptions(nr_ts=0)
    with pytest.raises(ValueError):
        RunOptions(boundary="PEC")
    with pytest.raises(ValueError):
        RunOptions(metal_model="lossy")
    with pytest.raises(ValueError):
        RunOptions(region_mm=(1.0, 0.0, 0.0, 1.0))
    with pytest.raises(ValueError, match="PML_8"):
        RunOptions(cell_size_mm=1.0, padding_mm=5.0, boundary="PML_8")


def test_runner_generates_self_contained_script(
    board: Board, stackup: Stackup, tmp_path
) -> None:
    ports = _ports(board, stackup)
    options = RunOptions(
        cell_size_mm=1.5,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        end_time_s=3e-9,
        num_threads=2,
    )
    runner = Runner(python="/nonexistent/python", scratch_root=tmp_path)
    generated, config, spec, plan = runner.generate(
        board, stackup, ports, options, run_dir=tmp_path / "run"
    )

    assert generated.script_path.is_file()
    source = generated.script_path.read_text(encoding="utf-8")
    assert source == generated.script_source
    assert "from CSXCAD import ContinuousStructure" in source
    assert "from openEMS import openEMS" in source
    assert "SetBoundaryCond" in source
    assert "AddLumpedPort" in source
    assert "SetGaussExcite" in source
    assert "em_result.npz" in source
    assert "Write2XML" in source
    compile(source, str(generated.script_path), "exec")

    assert config["fdtd"]["boundary"] == ["MUR"] * 6
    assert config["fdtd"]["nr_ts"] > 0
    assert config["fdtd"]["max_time_s"] == pytest.approx(3e-9)
    assert [entry["number"] for entry in config["ports"]] == [1, 2]
    assert config["ports"][0]["excite"] == 1.0
    assert config["ports"][1]["excite"] == 0.0
    assert len(config["mesh"]["x"]) == plan.stats.nx + 1
    assert spec.counts["ports"] == 2
    assert plan.stats.n_cells > 0
    assert config["meta"]["region_mm"] == [0.0, -50.0, 55.0, -5.0]


def test_generate_defines_all_observation_ports_in_one_run(
    board: Board, stackup: Stackup, tmp_path
) -> None:
    regions = regions_from_points(
        board,
        [
            ("SRC", "injection", 5.0, -10.0),
            ("PROBE1", "observation", 50.0, -40.0),
            ("PROBE2", "observation", 10.0, -18.0),
        ],
        stackup=stackup,
    )
    ports = ports_from_regions(board, stackup, regions)
    ports.extend(
        ports_from_differential_pairs(
            board,
            stackup,
            [
                {
                    "name": "DIFF",
                    "layer": "F.CU",
                    "a": {"x": 95.6, "y": -10.0},
                    "b": {"x": 95.6, "y": -12.0},
                }
            ],
            start_number=len(ports) + 1,
        )
    )
    options = RunOptions(
        cell_size_mm=2.0,
        region_mm=(0.0, -50.0, 100.0, -5.0),
        end_time_s=3e-9,
    )
    runner = Runner(python="/nonexistent/python", scratch_root=tmp_path)
    _generated, config, spec, _plan = runner.generate(
        board, stackup, ports, options, run_dir=tmp_path / "multi"
    )

    assert [entry["number"] for entry in config["ports"]] == [1, 2, 3, 4]
    assert [entry["excite"] for entry in config["ports"]] == [1.0, 0.0, 0.0, 0.0]
    assert config["ports"][3]["topology"] == "differential"
    assert spec.counts["ports"] == 4


def test_render_runner_script_embeds_json_and_compiles() -> None:
    source = render_runner_script(
        {
            "geometry": {"dielectrics": [], "metal_boxes": [], "metal_polygons": [],
                         "metal_cylinders": []},
            "mesh": {"x": [0.0, 1.0], "y": [0.0, 1.0], "z": [0.0, 1.0]},
            "ports": [],
            "fdtd": {
                "nr_ts": 10,
                "max_time_s": 1e-9,
                "end_criteria": 1e-4,
                "over_sampling": 4,
                "f0_hz": 1e9,
                "fc_hz": 1e9,
                "boundary": ["MUR"] * 6,
                "num_threads": 0,
                "verbose": 1,
                "freq_start_hz": 1e8,
                "freq_stop_hz": 2e9,
                "freq_points": 11,
            },
            "meta": {},
        }
    )
    compile(source, "<generated>", "exec")
    assert '"nr_ts": 10' in source


def test_generate_requires_an_excited_port(board: Board, stackup: Stackup, tmp_path) -> None:
    ports = _ports(board, stackup)
    passive = [port for port in ports if port.kind == "probe"]
    with pytest.raises(ValueError, match="excited"):
        Runner(python="/nonexistent/python", scratch_root=tmp_path).generate(
            board, stackup, passive, RunOptions()
        )


def test_missing_interpreter_raises_clear_error(board: Board, stackup: Stackup) -> None:
    runner = Runner(python="/does/not/exist/python")
    assert not runner.available
    with pytest.raises(EmRunnerError, match="interpreter not found"):
        runner.run(board, stackup, _ports(board, stackup), RunOptions())


def test_estimate_returns_mesh_stats(board: Board, stackup: Stackup) -> None:
    options = RunOptions(
        cell_size_mm=1.5,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        end_time_s=3e-9,
    )
    stats = Runner(python="/nonexistent").estimate(
        board, stackup, _ports(board, stackup), options
    )
    assert stats.n_cells > 0
    assert stats.timesteps > 0
    assert stats.timestep_s > 0.0
