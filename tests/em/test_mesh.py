"""Mesh sizing, thin-feature refinement and CFL stability estimates."""

from __future__ import annotations

import math

import numpy as np
import pytest

from openemc.em.csx import CsxSpec, MetalPolygon, SimBounds
from openemc.em.mesh import (
    C0_M_S,
    MeshOptions,
    apply_mesh,
    mesh_for,
    stability_timestep_s,
)
from openemc.em.ports import Port


def _empty_spec(
    bounds: SimBounds | None = None,
    *,
    polygons: tuple[MetalPolygon, ...] = (),
) -> CsxSpec:
    return CsxSpec(
        bounds=bounds or SimBounds(0.0, 0.0, 0.0, 10.0, 10.0, 2.0),
        board_bounds_mm=(0.0, 0.0, 10.0, 10.0),
        dielectrics=(),
        metal_boxes=(),
        metal_polygons=polygons,
        metal_cylinders=(),
    )


def test_uniform_mesh_has_expected_cell_counts() -> None:
    plan = mesh_for(_empty_spec(), options=MeshOptions(cell_size_mm=1.0))
    assert len(plan.x_mm) == 11
    assert len(plan.y_mm) == 11
    assert len(plan.z_mm) == 3
    assert plan.stats.nx == 10
    assert plan.stats.ny == 10
    assert plan.stats.nz == 2
    assert plan.stats.n_cells == 200
    assert plan.stats.min_dx_mm == pytest.approx(1.0)
    assert plan.stats.timestep_s == pytest.approx(stability_timestep_s(1.0, 1.0, 1.0))


def test_mesh_is_sorted_unique_and_within_bounds() -> None:
    plan = mesh_for(_empty_spec(), options=MeshOptions(cell_size_mm=0.7))
    for lines, low, high in (
        (plan.x_mm, 0.0, 10.0),
        (plan.y_mm, 0.0, 10.0),
        (plan.z_mm, 0.0, 2.0),
    ):
        values = np.asarray(lines)
        assert values[0] == pytest.approx(low)
        assert values[-1] == pytest.approx(high)
        assert np.all(np.diff(values) > 0.0)
        assert np.all(np.diff(values) <= 0.7 + 1e-9)


def test_thin_trace_is_one_cell_and_not_split_by_base_grid() -> None:
    trace = MetalPolygon(
        name="CU_F.CU",
        points_mm=((0.0, 4.9), (10.0, 4.9), (10.0, 5.1), (0.0, 5.1)),
        z_mm=1.0,
    )
    plan = mesh_for(_empty_spec(polygons=(trace,)), options=MeshOptions(cell_size_mm=1.0))
    assert 4.9 in [round(value, 6) for value in plan.y_mm]
    assert 5.1 in [round(value, 6) for value in plan.y_mm]
    # The uniform grid line at y=5.0 would create a 0.1/0.1 mm sliver pair.
    assert not any(4.9 + 1e-6 < value < 5.1 - 1e-6 for value in plan.y_mm)
    assert 1.0 in [round(value, 6) for value in plan.z_mm]


def test_thin_feature_refinement_can_be_disabled_for_dense_boards() -> None:
    trace = MetalPolygon(
        name="CU_F.CU",
        points_mm=((0.0, 4.9), (10.0, 4.9), (10.0, 5.1), (0.0, 5.1)),
        z_mm=1.0,
    )
    plan = mesh_for(
        _empty_spec(polygons=(trace,)),
        options=MeshOptions(cell_size_mm=1.0, refine_thin_features=False),
    )
    # No mandatory y lines at the 0.2 mm ribbon edges: the base grid stays
    # uniform and openEMS rasterises the sub-cell copper itself.
    assert len(plan.y_mm) == 11
    assert plan.stats.min_dy_mm == pytest.approx(1.0)
    # A port footprint is still resolved exactly.
    port = Port(
        number=1,
        name="P1",
        kind="excite",
        start_mm=(3.9, 4.9, 1.0),
        stop_mm=(4.1, 5.1, 0.0),
    )
    plan = mesh_for(
        _empty_spec(polygons=(trace,)),
        (port,),
        options=MeshOptions(cell_size_mm=1.0, refine_thin_features=False),
    )
    for expected in (3.9, 4.1):
        assert expected in [round(value, 6) for value in plan.x_mm]
    for expected in (4.9, 5.1):
        assert expected in [round(value, 6) for value in plan.y_mm]


def test_port_footprint_lines_are_exact() -> None:
    port = Port(
        number=1,
        name="P1",
        kind="excite",
        start_mm=(3.9, 4.9, 1.0),
        stop_mm=(4.1, 5.1, 0.0),
    )
    plan = mesh_for(_empty_spec(), (port,), options=MeshOptions(cell_size_mm=1.0))
    for expected in (3.9, 4.1):
        assert expected in [round(value, 6) for value in plan.x_mm]
    for expected in (4.9, 5.1):
        assert expected in [round(value, 6) for value in plan.y_mm]
    for expected in (0.0, 1.0):
        assert expected in [round(value, 6) for value in plan.z_mm]
    assert not any(3.9 + 1e-6 < value < 4.1 - 1e-6 for value in plan.x_mm)


def test_min_cell_drops_nearby_base_lines() -> None:
    trace = MetalPolygon(
        name="CU",
        points_mm=((0.0, 4.88), (10.0, 4.92), (10.0, 5.12), (0.0, 5.08)),
        z_mm=1.0,
    )
    plan = mesh_for(
        _empty_spec(polygons=(trace,)),
        options=MeshOptions(cell_size_mm=1.0, min_cell_mm=0.3),
    )
    # The 0.24 mm ribbon is a single cell; the uniform y=5.0 line is removed.
    assert 4.88 in [round(value, 6) for value in plan.y_mm]
    assert 5.12 in [round(value, 6) for value in plan.y_mm]
    assert not any(4.88 + 1e-6 < value < 5.12 - 1e-6 for value in plan.y_mm)
    # Base lines within min_cell of a mandatory line are dropped too.
    assert not any(4.88 - 0.3 < value < 4.88 - 1e-6 for value in plan.y_mm)


def test_stability_estimate_matches_cfl_formula() -> None:
    dx, dy, dz = 0.2, 0.5, 1.0
    expected = 1.0 / (
        C0_M_S * math.sqrt(1.0 / (dx * 1e-3) ** 2 + 1.0 / (dy * 1e-3) ** 2 + 1.0 / (dz * 1e-3) ** 2)
    )
    assert stability_timestep_s(dx, dy, dz) == pytest.approx(expected)


def test_runtime_estimate_counts_timesteps() -> None:
    plan = mesh_for(
        _empty_spec(),
        options=MeshOptions(cell_size_mm=1.0),
        end_time_s=1e-9,
        throughput_mcells_s=100.0,
    )
    assert plan.stats.timesteps == math.ceil(1e-9 / plan.stats.timestep_s)
    expected_wall = plan.stats.n_cells * plan.stats.timesteps / 100e6
    assert plan.stats.estimated_wall_s == pytest.approx(expected_wall)
    assert plan.stats.as_dict()["n_cells"] == plan.stats.n_cells


def test_mesh_plan_lines_are_in_metres() -> None:
    plan = mesh_for(_empty_spec(), options=MeshOptions(cell_size_mm=1.0))
    lines = plan.lines_m
    assert lines["x"][-1] == pytest.approx(10e-3)
    assert lines["z"][1] == pytest.approx(1e-3)


def test_apply_mesh_calls_csxcad_grid() -> None:
    class FakeGrid:
        def __init__(self) -> None:
            self.calls: list[tuple[str, np.ndarray]] = []
            self.unit: float | None = None

        def SetDeltaUnit(self, value: float) -> None:
            self.unit = value

        def SetLines(self, axis: str, values: np.ndarray) -> None:
            self.calls.append((axis, values))

    class FakeCSX:
        def __init__(self) -> None:
            self.grid = FakeGrid()

        def GetGrid(self) -> FakeGrid:
            return self.grid

    csx = FakeCSX()
    plan = mesh_for(_empty_spec(), options=MeshOptions(cell_size_mm=1.0))
    apply_mesh(csx, plan)
    assert csx.grid.unit == 1.0
    assert [axis for axis, _values in csx.grid.calls] == ["x", "y", "z"]
    assert csx.grid.calls[0][1][-1] == pytest.approx(10e-3)


def test_invalid_mesh_options_are_rejected() -> None:
    with pytest.raises(ValueError):
        MeshOptions(cell_size_mm=0.0)
    with pytest.raises(ValueError):
        MeshOptions(min_cell_mm=0.0)
    with pytest.raises(ValueError):
        MeshOptions(cell_size_mm=0.5, min_cell_mm=1.0)
