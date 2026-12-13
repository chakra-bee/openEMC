"""Shared fixtures for ODB++ tests.

All fixtures are synthetic and generated in ``tmp_path`` so the tests are
deterministic and do not need network access.  Two optional real archives are
exposed for integration tests:

* ``downloads/designodb_rigidflex.tgz`` (official ODB++ v8.1 sample)
* ``examples/testboard/odb/testboard.zip`` (KiCad 9 exporter dialect)

Integration tests skip cleanly when those files are absent.
"""

from __future__ import annotations

import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_TGZ = REPO_ROOT / "downloads" / "designodb_rigidflex.tgz"
SAMPLE_KICAD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"


DEFAULT_MATRIX = """\
UNITS=MM
STEP {
    COL=1
    NAME=PCB
}
LAYER {
    ROW=1
    CONTEXT=BOARD
    TYPE=COMPONENT
    NAME=COMP_+_TOP
    POLARITY=POSITIVE
    COLOR=0
}
LAYER {
    ROW=2
    CONTEXT=BOARD
    TYPE=SIGNAL
    NAME=F.CU
    POLARITY=POSITIVE
}
LAYER {
    ROW=3
    CONTEXT=BOARD
    TYPE=DIELECTRIC
    NAME=DIELECTRIC_1
    POLARITY=POSITIVE
    DIELECTRIC_TYPE=CORE
    DIELECTRIC=4.4
    THICKNESS=1.6
    MATERIAL=FR4
}
LAYER {
    ROW=4
    CONTEXT=BOARD
    TYPE=SIGNAL
    NAME=B.CU
    POLARITY=POSITIVE
}
LAYER {
    ROW=5
    CONTEXT=BOARD
    TYPE=DRILL
    NAME=DRILL_PLATED_F.CU-B.CU
    POLARITY=POSITIVE
    START_NAME=F.CU
    END_NAME=B.CU
}
LAYER {
    ROW=6
    CONTEXT=BOARD
    TYPE=COMPONENT
    NAME=COMP_+_BOT
    POLARITY=POSITIVE
}
LAYER {
    ROW=7
    CONTEXT=MISC
    TYPE=DOCUMENT
    NAME=ODB_BOARD_OUTLINE
    POLARITY=POSITIVE
}
"""

DEFAULT_PROFILE = """\
UNITS=MM
F 1
S P 0
OB 0 0 I
OS 10 0
OS 10 10
OS 0 10
OS 0 0
OE
SE
"""

DEFAULT_F_CU = """\
UNITS=MM
F 4
$0 r300.0
$1 r1200.0
$2 rect1200.0x1200.0
@0 .pad_usage
&0 via
L 0 0 5 0 0 P 0
P 2 2 1 P 0 8 45.0 ;0=0
P 8 8 2 P 0 0
S P 0
OB 1 1 I
OS 4 1
OS 4 4
OS 1 4
OS 1 1
OE
SE
"""

DEFAULT_NETLIST = """\
UNITS=MM
H optimize n staggered n
$1 GND
$2 SIG
#
#Netlist points
#
1 0.3 2 2 B e c staggered 0 0 0 v
2 0 2 2 T 1.2 1.2 e s
"""

DEFAULT_COMPONENTS = """\
UNITS=MM
@0 .comp_mount_type
&0 smt
# CMP 0
CMP 0 5 5 90 N R1 TESTPKG ;0=1
PRP Value '1k'
TOP 1 4 5 90 N 1 0 1
TOP 2 6 5 90 N 2 0 2
"""

DEFAULT_EDA = """\
UNITS=MM
PKG TESTPKG 2.0 -1 -1 1 1;
PIN 1 S -1 0 0 E S
PIN 2 S 1 0 0 E S
"""


def _default_files() -> dict[str, str]:
    return {
        "steps/pcb/stephdr": "UNITS=MM\n",
        "steps/pcb/profile": DEFAULT_PROFILE,
        "steps/pcb/layers/f.cu/features": DEFAULT_F_CU,
        "steps/pcb/layers/f.cu/attrlist": "UNITS=MM\n.dielectric_constant=1\n",
        "steps/pcb/layers/b.cu/features": "UNITS=MM\nF 0\n",
        "steps/pcb/layers/dielectric_1/features": "UNITS=MM\nF 0\n",
        "steps/pcb/layers/comp_+_top/features": "UNITS=MM\nF 0\n",
        "steps/pcb/layers/comp_+_bot/features": "UNITS=MM\nF 0\n",
        "steps/pcb/layers/drill_plated_f.cu-b.cu/features": (
            "UNITS=MM\nF 1\n$0 r600.0\nP 2 2 0 P 0 0\n"
        ),
        "steps/pcb/layers/drill_plated_f.cu-b.cu/tools": (
            "UNITS=MM\nTOOLS {\n NUM=1\n TYPE=PLATED\n FINISH_SIZE=600.0\n}\n"
        ),
        "steps/pcb/layers/comp_+_top/components": DEFAULT_COMPONENTS,
        "steps/pcb/eda/data": DEFAULT_EDA,
        "steps/pcb/netlists/cadnet/netlist": DEFAULT_NETLIST,
        "misc/info": "JOB_NAME=testjob\nODB_VERSION_MAJOR=8\nODB_VERSION_MINOR=1\nUNITS=MM\n",
        "misc/attrlist": "UNITS=MM\n.board_thickness=1.6\n",
    }


def write_job(
    destination: Path,
    matrix: str = DEFAULT_MATRIX,
    files: dict[str, str] | None = None,
) -> Path:
    """Create an exploded ODB++ job below *destination*."""

    destination.mkdir(parents=True, exist_ok=True)
    (destination / "matrix").mkdir(parents=True, exist_ok=True)
    (destination / "matrix" / "matrix").write_text(matrix, encoding="utf-8")
    for relative, content in (files if files is not None else _default_files()).items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return destination


def zip_job(source: Path, destination: Path) -> Path:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source).as_posix())
    return destination


def tgz_job(source: Path, destination: Path) -> Path:
    with tarfile.open(destination, "w:gz") as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                archive.add(
                    path,
                    arcname=f"{source.name}/{path.relative_to(source).as_posix()}",
                )
    return destination


@pytest.fixture
def job_factory(tmp_path: Path) -> Callable[..., Path]:
    def factory(
        matrix: str = DEFAULT_MATRIX,
        files: dict[str, str] | None = None,
        packaging: str | None = None,
        name: str = "job",
    ) -> Path:
        root = write_job(tmp_path / name, matrix, files)
        if packaging == "zip":
            return zip_job(root, tmp_path / f"{name}.zip")
        if packaging in ("tgz", "tar.gz"):
            return tgz_job(root, tmp_path / f"{name}.tgz")
        return root

    return factory


@pytest.fixture
def job(job_factory: Callable[..., Path]) -> Path:
    return job_factory()
