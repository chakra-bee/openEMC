"""Fixtures for viewer tests.

The synthetic KiCad testboard archive is the reference board for M0.  Tests
skip cleanly when it has not been generated (see ``examples/testboard``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openemc.odb import load

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"


@pytest.fixture(scope="session")
def testboard_path() -> Path:
    if not TESTBOARD_ZIP.is_file():
        pytest.skip(
            "examples/testboard/odb/testboard.zip is missing; regenerate with:\n"
            "  kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb "
            "-o examples/testboard/odb/testboard.zip"
        )
    return TESTBOARD_ZIP


@pytest.fixture(scope="session")
def testboard(testboard_path: Path):
    return load(testboard_path)
