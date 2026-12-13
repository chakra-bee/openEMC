"""Moat / isolation controls: the artifact guard makes the printed metric honest.

The moat board's fitted ``Z21`` develops a late-time oscillation that the raw
FDTD waveform does not contain.  The headline bounce must therefore be the
**first-pulse** value (the task's validation set: -0.0167 V for the moat and
-0.0614 V for the galvanically isolated island at the default 1.5 mm mesh),
with the artifact flagged as a warning.  The plane control (-0.1643 V) has a
physical rebound and must *not* be flagged.

These tests run the full openEMS -> vector fit -> ngspice chain and are marked
like the existing M2 integration tests.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from openemc.config import OpenEMCConfig
from openemc.pipeline import Orchestrator, Scenario
from tests.spice.conftest import requires_ngspice, requires_openems

pytestmark = [
    pytest.mark.m2_integration,
    requires_ngspice,
    requires_openems,
]

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_DIR = REPO_ROOT / "examples" / "testboard" / "scenarios"
MOAT_SCENARIO = SCENARIO_DIR / "control_moat.json"
ISO_SCENARIO = SCENARIO_DIR / "control_isolated.json"


def _board_available(scenario_path: Path) -> bool:
    if not scenario_path.is_file():
        return False
    scenario = Scenario.load(scenario_path)
    return scenario.resolved_board(REPO_ROOT).exists()


@pytest.fixture(scope="module")
def control_results(tmp_path_factory) -> dict[str, object]:
    if not _board_available(MOAT_SCENARIO) or not _board_available(ISO_SCENARIO):
        pytest.skip("moat/isolation ODB++ archives are missing")
    scratch = tmp_path_factory.mktemp("moat_iso_scratch")
    config = replace(OpenEMCConfig(), scratch_dir=scratch)
    results: dict[str, object] = {}
    for label, path in (("moat", MOAT_SCENARIO), ("iso", ISO_SCENARIO)):
        orchestrator = Orchestrator(config=config, disk_cache=True)
        results[label] = orchestrator.run(Scenario.load(path), base_dir=REPO_ROOT)
    return results


def test_moat_metric_is_the_first_pulse_and_artifact_is_flagged(control_results) -> None:
    result = control_results["moat"]
    metrics = result.metrics
    artifact = metrics["fit_artifact"]

    # Headline: the trustworthy first-pulse trough, exactly the documented
    # validation value.
    assert metrics["bounce_peak_v"] == pytest.approx(-0.0167, abs=0.004)
    assert metrics["bounce_peak_time_s"] < 1.0e-9
    # The global minimum is the late fit artifact and is reported separately.
    assert metrics["spice_bounce_raw_global_v"] < -0.04
    assert metrics["spice_bounce_raw_global_time_s"] > 2.0e-9
    assert artifact["flagged"] is True
    assert artifact["late_to_pulse_ratio"] > 1.0
    assert artifact["raw_late_to_pulse_ratio"] < 0.1
    # The flag is mirrored into the saved SPICE provenance.
    assert result.spice_metadata["fit_artifact"]["flagged"] is True
    assert "bounce peak" in result.summary_text()


def test_isolation_control_is_not_flagged_and_matches_the_reference(
    control_results,
) -> None:
    result = control_results["iso"]
    metrics = result.metrics
    assert metrics["bounce_peak_v"] == pytest.approx(-0.0614, abs=0.004)
    assert metrics["bounce_peak_time_s"] < 1.0e-9
    assert metrics["fit_artifact"]["flagged"] is False
    # The global minimum is the physical first pulse, not a late artifact.
    assert metrics["spice_bounce_raw_global_v"] == pytest.approx(
        metrics["bounce_peak_v"], rel=1e-6
    )
