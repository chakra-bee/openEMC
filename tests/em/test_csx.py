"""Pure-Python CSX spec extraction and duck-typed CSXCAD application."""

from __future__ import annotations

import json

import pytest

from openemc.board import regions_from_points
from openemc.board.stackup import Stackup
from openemc.em.csx import (
    MetalBox,
    MetalPolygon,
    SimBounds,
    build_csx,
    csx_spec,
)
from openemc.em.ports import ports_from_regions
from openemc.odb.model import Board


def _ports(board: Board, stackup: Stackup):
    regions = regions_from_points(
        board,
        [("SRC", "injection", 5.0, -10.0), ("PROBE", "observation", 50.0, -40.0)],
        stackup=stackup,
    )
    return ports_from_regions(board, stackup, regions)


def test_spec_counts_board_features(board: Board, stackup: Stackup) -> None:
    ports = _ports(board, stackup)
    spec = csx_spec(
        board,
        stackup,
        ports=ports,
        padding_mm=5.0,
        loss_frequency_hz=2.5e9,
    )

    assert spec.counts["dielectric_blocks"] == 1
    assert spec.counts["trace_segments"] == 13
    assert spec.counts["surfaces"] == 1
    assert spec.counts["pads"] == 26
    assert spec.counts["vias"] == 6
    assert spec.counts["patches"] == 1
    assert spec.counts["ports"] == 2
    assert spec.counts["holes_ignored"] == 0
    assert len(spec.dielectrics) == 1
    assert len(spec.metal_cylinders) == 6
    assert len(spec.metal_boxes) == 1
    assert len(spec.metal_polygons) == spec.counts["trace_segments"] + 1 + 26


def test_region_clipping_drops_copper_outside_the_simulation_box(
    board: Board, stackup: Stackup
) -> None:
    spec = csx_spec(
        board,
        stackup,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        clip_to_bounds=True,
    )
    assert spec.counts["metal_polygons_dropped"] > 0
    assert spec.counts["metal_cylinders_dropped"] == 2
    assert len(spec.metal_cylinders) == 4
    assert any("outside the simulated region" in warning for warning in spec.warnings)

    unclipped = csx_spec(
        board,
        stackup,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        clip_to_bounds=False,
    )
    assert len(unclipped.metal_cylinders) == 6


def test_spec_bounds_include_padding_and_port_sheet_heights(
    board: Board, stackup: Stackup
) -> None:
    ports = _ports(board, stackup)
    spec = csx_spec(
        board,
        stackup,
        ports=ports,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        padding_mm=5.0,
    )
    assert spec.bounds.xmin == pytest.approx(-5.0)
    assert spec.bounds.ymin == pytest.approx(-55.0)
    assert spec.bounds.xmax == pytest.approx(60.0)
    assert spec.bounds.ymax == pytest.approx(0.0)
    assert spec.bounds.zmin == pytest.approx(stackup.zmin - 5.0)
    assert spec.bounds.zmax == pytest.approx(stackup.zmax + 5.0)
    assert spec.layer_sheets_mm["F.CU"] == pytest.approx(1.6625)
    assert spec.layer_sheets_mm["B.CU"] == pytest.approx(0.0275)


def test_dielectric_block_is_homogenised_and_lossy(stackup: Stackup) -> None:
    # Build a spec-independent check via a fresh local import path.
    from openemc.em.csx import _gap_dielectric

    er, tand, kappa, count = _gap_dielectric(stackup, 0.0275, 1.6625, loss_frequency_hz=1e9)
    assert count == 1
    assert er == pytest.approx(4.5)
    assert tand == pytest.approx(0.02)
    assert kappa > 0.0


def test_spec_is_json_serialisable(board: Board, stackup: Stackup) -> None:
    ports = _ports(board, stackup)
    spec = csx_spec(board, stackup, ports=ports)
    document = spec.as_dict()
    encoded = json.dumps(document)
    assert "metal_polygons" in encoded
    assert document["metal_model"] == "pec"
    assert document["bounds_mm"]["xmin"] == pytest.approx(0.0 - 5.0)
    assert spec.summary()["counts"]["vias"] == 6


def test_board_outline_is_used_for_dielectric_extent(board: Board, stackup: Stackup) -> None:
    spec = csx_spec(board, stackup, region_mm=(0.0, -50.0, 55.0, -5.0))
    block = spec.dielectrics[0]
    assert block.start_mm[0] == pytest.approx(0.0)
    assert block.start_mm[1] == pytest.approx(-80.0)
    assert block.stop_mm[0] == pytest.approx(100.0)
    assert block.stop_mm[1] == pytest.approx(0.0)


def test_sim_bounds_validation() -> None:
    with pytest.raises(ValueError):
        SimBounds(0.0, 0.0, 0.0, -1.0, 1.0, 1.0)
    bounds = SimBounds(0.0, -2.0, -3.0, 4.0, 5.0, 6.0)
    assert bounds.width == pytest.approx(4.0)
    assert bounds.height == pytest.approx(7.0)
    assert bounds.depth == pytest.approx(9.0)
    assert bounds.contains_xy(1.0, 1.0)
    assert not bounds.contains_xy(10.0, 1.0)


class _FakePrimitive:
    def __init__(self) -> None:
        self.boxes: list[tuple] = []
        self.polygons: list[tuple] = []
        self.cylinders: list[tuple] = []

    def AddBox(self, start, stop, priority: int = 0):
        self.boxes.append((tuple(start), tuple(stop), priority))

    def AddPolygon(self, points, norm_dir, elevation, priority: int = 0):
        self.polygons.append((points, norm_dir, elevation, priority))

    def AddCylinder(self, start, stop, radius, priority: int = 0):
        self.cylinders.append((tuple(start), tuple(stop), radius, priority))


class _FakeCSX:
    def __init__(self) -> None:
        self.materials: dict[str, _FakePrimitive] = {}
        self.metals: dict[str, _FakePrimitive] = {}

    def AddMaterial(self, name: str, **kwargs) -> _FakePrimitive:
        primitive = _FakePrimitive()
        primitive.kwargs = kwargs
        self.materials[name] = primitive
        return primitive

    def AddMetal(self, name: str, **kwargs) -> _FakePrimitive:
        primitive = _FakePrimitive()
        self.metals[name] = primitive
        return primitive


def test_build_csx_applies_all_primitives(board: Board, stackup: Stackup) -> None:
    ports = _ports(board, stackup)
    spec = csx_spec(board, stackup, ports=ports)
    csx = _FakeCSX()

    summary = build_csx(csx, spec)

    assert summary.dielectric_blocks == len(spec.dielectrics)
    assert summary.metal_primitives == len(spec.metal_primitives)
    assert summary.metal_properties == spec.metal_property_names
    assert set(csx.metals) == set(spec.metal_property_names)
    assert sum(len(prop.boxes) for prop in csx.metals.values()) == len(spec.metal_boxes)
    assert sum(len(prop.polygons) for prop in csx.metals.values()) == len(spec.metal_polygons)
    assert sum(len(prop.cylinders) for prop in csx.metals.values()) == len(
        spec.metal_cylinders
    )
    assert all(polygon[1] == 2 for prop in csx.metals.values() for polygon in prop.polygons)
    assert csx.materials[spec.dielectrics[0].name].kwargs["epsilon"] == pytest.approx(4.5)


def test_build_csx_supports_lossy_copper_model(board: Board, stackup: Stackup) -> None:
    spec = csx_spec(board, stackup, metal_model="copper")
    csx = _FakeCSX()
    summary = build_csx(csx, spec)
    assert summary.metal_properties == spec.metal_property_names
    assert all(name in csx.materials for name in spec.metal_property_names)
    assert not csx.metals
    first = next(iter(spec.metal_property_names))
    assert csx.materials[first].kwargs["kappa"] == pytest.approx(5.8e7)


def test_metal_polygon_bbox_and_box_kind() -> None:
    polygon = MetalPolygon(
        name="CU",
        points_mm=((0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)),
        z_mm=0.5,
    )
    assert polygon.bbox_mm == (0.0, 0.0, 2.0, 1.0)
    assert polygon.kind == "polygon"
    box = MetalBox(name="P", start_mm=(0, 0, 1), stop_mm=(1, 1, 1))
    assert box.kind == "box"


def test_empty_board_is_rejected() -> None:
    from openemc.odb.model import Board as EmptyBoard

    with pytest.raises(ValueError, match="no outline or copper geometry"):
        csx_spec(EmptyBoard(), stackup=Stackup())
