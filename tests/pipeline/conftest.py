"""Fixtures for the pipeline (orchestration) tests."""

from __future__ import annotations

import os

import pytest

from openemc.pipeline import Scenario
from tests.pipeline.helpers import TESTBOARD_ZIP, FakeRunner, make_fake_em_result


def pytest_configure(config: pytest.Config) -> None:
    """Register the slow integration markers for this directory."""

    config.addinivalue_line(
        "markers",
        "em_integration: runs a real openEMS FDTD simulation (needs the openEMS venv)",
    )
    config.addinivalue_line(
        "markers",
        "m2_integration: full M2 ESD chain (needs ngspice and the openEMS venv)",
    )


@pytest.fixture(scope="session")
def testboard_path():
    if not TESTBOARD_ZIP.is_file():
        pytest.skip(f"test board missing: {TESTBOARD_ZIP}")
    return TESTBOARD_ZIP


@pytest.fixture
def fake_runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def testboard_scenario(testboard_path) -> Scenario:
    return Scenario(
        name="fake-testboard",
        board=str(testboard_path),
        workflow="signaling",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        em={
            "cell_size_mm": 1.5,
            "region_mm": [0.0, -50.0, 55.0, -5.0],
            "end_time_s": 3.0e-9,
            "num_threads": min(4, os.cpu_count() or 1),
        },
    )


__all__ = ["FakeRunner", "make_fake_em_result"]
