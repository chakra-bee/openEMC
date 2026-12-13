"""Reader façade tests: synthetic jobs, degraded inputs and real archives."""

from __future__ import annotations

import pytest

from openemc.odb import Board, load
from openemc.odb.model import LayerType
from tests.odb.conftest import (
    DEFAULT_MATRIX,
    SAMPLE_KICAD_ZIP,
    SAMPLE_TGZ,
    _default_files,
    write_job,
)


def test_synthetic_job_is_fully_normalized(job) -> None:
    board = load(job)
    assert isinstance(board, Board)
    assert board.name == "testjob"
    assert board.step == "PCB"
    assert board.step_directory == "pcb"
    assert board.units == "mm"
    assert board.odb_version == "8.1"
    assert [layer.name for layer in board.stackup] == [
        "COMP_+_TOP",
        "F.CU",
        "DIELECTRIC_1",
        "B.CU",
        "DRILL_PLATED_F.CU-B.CU",
        "COMP_+_BOT",
    ]
    dielectric = board.layer("DIELECTRIC_1")
    assert dielectric is not None
    assert dielectric.type is LayerType.DIELECTRIC
    assert dielectric.thickness == pytest.approx(1.6)
    assert dielectric.dielectric_constant == pytest.approx(4.4)
    assert dielectric.material == "FR4"

    copper = board.copper_layer("F.CU")
    assert copper is not None
    assert len(copper.lines) == 1
    assert len(copper.pads) == 2
    assert len(copper.surfaces) == 1

    assert board.outline is not None
    assert board.outline.bbox.width == pytest.approx(10.0)
    assert board.outline.bbox.height == pytest.approx(10.0)
    assert board.bounds.width == pytest.approx(10.0)

    gnd = board.net("GND")
    assert gnd is not None
    assert gnd.index == 1
    assert [pin.name for pin in gnd.pins] == ["R1-1"]

    assert [component.refdes for component in board.components] == ["R1"]
    component = board.component("r1")
    assert component is not None
    assert component.package == "TESTPKG"
    assert component.side == "top"
    assert component.package_bounds is not None

    assert len(board.vias) == 1
    via = board.vias[0]
    assert via.diameter == pytest.approx(0.6)
    assert via.from_layer == "F.CU"
    assert via.to_layer == "B.CU"
    assert via.plated is True
    assert via.net == "GND"


def test_component_pins_follow_eda_net_order_not_cadnet_serial(job) -> None:
    """KiCad lists extra nets in eda/data; TOP indices use that order."""

    files = _default_files()
    files["steps/pcb/eda/data"] = (
        "UNITS=MM\n"
        "NET $NONE$\n"
        "NET PWR\n"
        "NET GND\n"
        "NET SIG\n"
        "PKG TESTPKG 2.0 -1 -1 1 1;\n"
        "PIN 1 S -1 0 0 E S\n"
        "PIN 2 S 1 0 0 E S\n"
    )
    files["steps/pcb/netlists/cadnet/netlist"] = (
        "UNITS=MM\nH optimize n staggered n\n$1 GND\n$2 SIG\n"
        "1 0.3 2 2 B e c staggered 0 0 0 v\n"
        "2 0 2 2 T 1.2 1.2 e s\n"
    )
    files["steps/pcb/layers/comp_+_top/components"] = (
        "UNITS=MM\n"
        "CMP 0 5 5 90 N R1 TESTPKG\n"
        "TOP 1 4 5 90 N 2 0 1\n"
        "TOP 2 6 5 90 N 3 0 2\n"
    )
    path = write_job(job.parent / "remap", files=files)
    board = load(path)

    assert board.nets[0].name == "GND"
    assert board.nets[0].pin_names == ["R1-1"]
    assert board.nets[1].name == "SIG"
    assert board.nets[1].pin_names == ["R1-2"]
    assert any("remapped 2 component pin" in warning for warning in board.warnings)


def test_reader_accepts_str_and_path_and_step_selection(job) -> None:
    assert load(str(job)).step == "PCB"
    assert load(job, step="pcb").step == "PCB"
    board = load(job, step="does-not-exist")
    assert board.step == "does-not-exist"
    assert any("not found" in warning for warning in board.warnings)


def test_missing_matrix_and_files_degrade_with_warnings(tmp_path) -> None:
    root = write_job(tmp_path / "job", files={"steps/pcb/stephdr": "UNITS=MM\n"})
    (root / "matrix" / "matrix").unlink()
    board = load(root)
    assert board.stackup == []
    assert board.copper_layers == {}
    assert any("matrix" in warning for warning in board.warnings)
    assert any("outline" in warning for warning in board.warnings)


def test_empty_layer_is_kept_without_error(tmp_path) -> None:
    files = _default_files()
    files["steps/pcb/layers/f.cu/features"] = "UNITS=MM\nF 0\n"
    root = write_job(tmp_path / "job", files=files)
    board = load(root)
    copper = board.copper_layer("F.CU")
    assert copper is not None
    assert copper.features == []


def test_unknown_layer_directory_warns(tmp_path) -> None:
    files = _default_files()
    del files["steps/pcb/layers/f.cu/features"]
    root = write_job(tmp_path / "job", files=files)
    board = load(root)
    assert board.copper_layer("F.CU") is not None
    assert any("features" in warning for warning in board.warnings)


def test_matrix_without_steps_uses_step_directory(tmp_path) -> None:
    matrix = DEFAULT_MATRIX.replace(
        "STEP {\n    COL=1\n    NAME=PCB\n}", "STEP { COL=1 NAME=OTHER }"
    )
    root = write_job(tmp_path / "job", matrix=matrix)
    board = load(root)
    assert board.step == "pcb"  # step directory is the fallback


@pytest.mark.skipif(not SAMPLE_KICAD_ZIP.exists(), reason="KiCad example archive missing")
def test_kicad_testboard_integration() -> None:
    board = load(SAMPLE_KICAD_ZIP)
    assert len(board.stackup) > 0
    assert any(layer.type is LayerType.SIGNAL for layer in board.stackup)
    assert board.outline is not None
    assert board.outline.bbox.width == pytest.approx(100.0)
    assert board.outline.bbox.height == pytest.approx(80.0)
    assert len(board.nets) >= 1
    assert board.net("GND") is not None
    assert board.copper_layer("F.CU") is not None
    assert board.copper_layer("F.CU").features
    assert [component.refdes for component in board.components] == ["J1", "U1", "R1"]
    # Translation of the ODB++ native coordinate system: y is negative.
    assert board.bounds.ymax == pytest.approx(0.0)
    assert board.bounds.ymin == pytest.approx(-80.0)
    # KiCad does not export stackup thickness; this must be explicit, not invented.
    assert not board.has_thickness_data
    assert any("thickness" in warning for warning in board.warnings)


@pytest.mark.skipif(not SAMPLE_TGZ.exists(), reason="official ODB++ sample not downloaded")
def test_official_sample_integration() -> None:
    board = load(SAMPLE_TGZ)
    assert len(board.stackup) > 0
    assert board.outline is not None
    assert board.outline.bbox.width > 0
    assert len(board.nets) > 1
    assert board.net("GND") is not None
    assert len(board.components) > 0
    assert len(board.vias) > 0
    assert len(board.copper_layers) >= 2
    assert any(dielectric.thickness for dielectric in board.stackup if dielectric.is_dielectric)
    assert board.odb_version == "8.1"
