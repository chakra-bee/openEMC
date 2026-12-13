"""Shared fixtures for the SPICE (ngspice) stage tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openemc.board.stackup import Stackup, stackup_from_board
from openemc.config import OpenEMCConfig
from openemc.odb import load
from openemc.odb.model import Board

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"

_CONFIG = OpenEMCConfig()
NGSPICE_BIN = _CONFIG.ngspice_bin
OPENEMS_PYTHON = _CONFIG.resolved_openems_python

NGSPICE_AVAILABLE = bool(
    NGSPICE_BIN is not None
    and Path(NGSPICE_BIN).is_file()
    and os.access(Path(NGSPICE_BIN), os.X_OK)
)
OPENEMS_AVAILABLE = bool(
    OPENEMS_PYTHON.is_file() and os.access(OPENEMS_PYTHON, os.X_OK)
)

requires_ngspice = pytest.mark.skipif(
    not NGSPICE_AVAILABLE,
    reason=f"ngspice executable missing at {NGSPICE_BIN}",
)
requires_openems = pytest.mark.skipif(
    not OPENEMS_AVAILABLE,
    reason=f"openEMS Python interpreter missing at {OPENEMS_PYTHON}",
)


def pytest_configure(config: pytest.Config) -> None:
    """Register the SPICE integration markers without touching pyproject."""

    config.addinivalue_line(
        "markers",
        "spice_integration: runs a real ngspice deck (needs the ngspice binary)",
    )
    config.addinivalue_line(
        "markers",
        "m2_integration: full M2 ESD chain (needs ngspice and the openEMS venv)",
    )


@pytest.fixture(scope="session")
def testboard_path() -> Path:
    """Path to the synthetic 2-layer test board archive."""

    return TESTBOARD_ZIP


@pytest.fixture(scope="session")
def board(testboard_path: Path) -> Board:
    """Parsed synthetic test board (session scope: parsing is pure and reused)."""

    if not testboard_path.exists():
        pytest.skip(f"test board missing: {testboard_path}")
    return load(testboard_path)


@pytest.fixture(scope="session")
def stackup(board: Board) -> Stackup:
    """Stackup derived from the test board."""

    result, _notes = stackup_from_board(board)
    return result
