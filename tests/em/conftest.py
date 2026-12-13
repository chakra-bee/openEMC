"""Shared fixtures for the EM (openEMS) stage tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from openemc.board.stackup import Stackup, stackup_from_board
from openemc.odb import load
from openemc.odb.model import Board

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"


def pytest_configure(config: pytest.Config) -> None:
    """Register the slow integration marker without touching pyproject."""

    config.addinivalue_line(
        "markers",
        "em_integration: runs a real openEMS FDTD simulation (needs the openEMS venv)",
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
