"""End-to-end integration: scenario -> orchestrator -> real openEMS FDTD.

Skipped automatically when the openEMS virtualenv is unavailable.  Mirrors the
``tests/em`` integration run (same synthetic board, region and options) but
goes through the pipeline stage machinery and checks the analysis metrics.
The default ``esd_bounce`` chain (adds the SPICE stage) is covered separately
below when ngspice is available too.
"""

from __future__ import annotations

import math
import os
from dataclasses import replace

import numpy as np
import pytest

from openemc.config import OpenEMCConfig
from openemc.pipeline import Orchestrator, RunResult, Scenario
from tests.pipeline.helpers import NGSPICE_AVAILABLE, NGSPICE_BIN, OPENEMS_PYTHON

pytestmark = [
    pytest.mark.em_integration,
    pytest.mark.skipif(
        not (OPENEMS_PYTHON.is_file() and os.access(OPENEMS_PYTHON, os.X_OK)),
        reason=f"openEMS Python interpreter missing at {OPENEMS_PYTHON}",
    ),
]


def test_testboard_scenario_end_to_end(testboard_path, tmp_path) -> None:
    scenario = Scenario(
        name="integration-testboard",
        board=str(testboard_path),
        workflow="signaling",
        regions=[
            {"name": "SRC", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE", "kind": "observation", "x": 50.0, "y": -40.0},
        ],
        em={
            "cell_size_mm": 1.5,
            "padding_mm": 5.0,
            "fmax_hz": 5.0e9,
            "region_mm": [0.0, -50.0, 55.0, -5.0],
            "end_time_s": 3.0e-9,
            "num_threads": min(4, os.cpu_count() or 1),
            "timeout_s": 600.0,
            "verbose": 2,
        },
    )
    config = replace(OpenEMCConfig(), scratch_dir=tmp_path)
    orchestrator = Orchestrator(config=config, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(scenario, progress=lambda *event: events.append(event))

    # --- pipeline result --------------------------------------------------
    assert isinstance(result, RunResult)
    assert result.metrics["coupling_ratio"] is not None
    ratio = float(result.metrics["coupling_ratio"])
    assert math.isfinite(ratio)
    assert 1e-8 < ratio < 1.0, f"implausible coupling ratio {ratio:.3e}"
    assert result.metrics["ports"]["2"]["peak_v"] > 0.0
    assert result.metrics["ports"]["2"]["peak_freqs_hz"]
    assert result.stage_times_s["em"] > 0.0
    assert events[-1][0] == "done"

    # --- EM data through the result --------------------------------------
    ports = result.em_result.ports
    assert len(ports) == 2
    source = result.em_result.port(1)
    probe = result.em_result.port(2)
    assert source.kind == "excite"
    assert probe.kind == "probe"
    assert probe.time_s.size > 10
    assert np.all(np.isfinite(probe.voltage_v))
    assert float(np.ptp(probe.voltage_v)) > 0.0

    # --- persistence ------------------------------------------------------
    target = result.save(tmp_path / "artifacts")
    restored = RunResult.load(target)
    assert restored.metrics["coupling_ratio"] == pytest.approx(ratio)
    assert restored.em_result.port(2).name == "PROBE"

    print(
        f"\n[pipeline em_integration] wall={result.wall_time_s:.2f} s, "
        f"em={result.stage_times_s['em']:.2f} s, "
        f"coupling={ratio:.3e}, "
        f"probe_peak={result.metrics['ports']['2']['peak_v']:.3e} V"
    )


@pytest.mark.m2_integration
@pytest.mark.skipif(
    not NGSPICE_AVAILABLE,
    reason=f"ngspice executable missing at {NGSPICE_BIN}",
)
def test_esd_bounce_chain_matches_standalone_m2(testboard_path, tmp_path) -> None:
    """Full M2 chain through the orchestrator: two FDTDs + SPICE bounce.

    Uses the same board, picks and EM options as
    ``tests/spice/test_m2_integration.py`` (10 GHz FDTD content) so the
    bounce amplitude can be checked against the standalone recipe.
    """

    scenario = Scenario(
        name="m2-orchestrator",
        board=str(testboard_path),
        workflow="esd_bounce",
        regions=[
            {"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0},
            {"name": "PROBE1", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        em={
            "cell_size_mm": 1.5,
            "padding_mm": 5.0,
            "fmax_hz": 10.0e9,
            "region_mm": [0.0, -50.0, 55.0, -5.0],
            "end_time_s": 5.0e-9,
            "num_threads": min(4, os.cpu_count() or 1),
            "timeout_s": 900.0,
            "verbose": 2,
        },
        spice={"voltage_kv": 4.0},
    )
    config = replace(OpenEMCConfig(), scratch_dir=tmp_path / "scratch")
    orchestrator = Orchestrator(config=config, disk_cache=False)
    events: list[tuple[str, float | None, str]] = []

    result = orchestrator.run(scenario, progress=lambda *event: events.append(event))

    # --- stage wiring -----------------------------------------------------
    stages = [stage for stage, _fraction, _message in events]
    for stage in ("em", "spice", "analysis"):
        assert stage in stages
    assert result.em_result_reverse is not None
    assert result.spice_result is not None
    assert result.stage_times_s["em"] > 0.0
    assert result.stage_times_s["spice"] > 0.0

    # --- ground bounce ----------------------------------------------------
    waveform = result.spice_waveform()
    assert waveform is not None
    time_s, probe_v = waveform
    assert time_s.size > 1000
    assert np.all(np.isfinite(probe_v))
    bounce = float(result.metrics["bounce_peak_v"])
    bounce_time = float(result.metrics["bounce_peak_time_s"])
    rebound = float(result.metrics["rebound_v"])
    # Same plausibility envelope as the standalone M2 integration test.
    assert 1e-3 < abs(bounce) < 5.0, f"implausible ground bounce {bounce:.3e} V"
    assert bounce < 0.0
    assert 0.0 <= bounce_time < 2e-9, f"initial bounce peaks too late at {bounce_time:.3e} s"
    assert rebound > 0.0
    assert result.metrics["coupling_ratio"] is not None
    assert result.metrics["gun_voltage_v"] == pytest.approx(4000.0)

    # --- artifacts --------------------------------------------------------
    target = result.save(tmp_path / "artifacts")
    assert (target / "spice" / "deck.cir").is_file()
    assert (target / "spice" / "OPENEMC_BOARD.sp").is_file()
    assert (target / "spice" / "board.s2p").is_file()
    assert (target / "em_reverse" / "em_result.npz").is_file()
    restored = RunResult.load(target)
    assert restored.spice_result is not None
    assert restored.metrics["bounce_peak_v"] == pytest.approx(bounce)
    assert restored.em_result_reverse is not None

    print(
        f"\n[pipeline m2_integration] wall={result.wall_time_s:.2f} s, "
        f"em={result.stage_times_s['em']:.2f} s, "
        f"spice={result.stage_times_s['spice']:.2f} s, "
        f"bounce={bounce:.4g} V at {bounce_time * 1e9:.2f} ns, "
        f"rebound={rebound:.4g} V"
    )

