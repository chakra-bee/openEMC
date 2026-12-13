"""End-to-end integration: scenario -> orchestrator -> real openEMS FDTD.

Skipped automatically when the openEMS virtualenv is unavailable.  Mirrors the
``tests/em`` integration run (same synthetic board, region and options) but
goes through the pipeline stage machinery and checks the analysis metrics.
"""

from __future__ import annotations

import math
import os
from dataclasses import replace

import numpy as np
import pytest

from openemc.config import OpenEMCConfig
from openemc.pipeline import Orchestrator, RunResult, Scenario
from tests.pipeline.helpers import OPENEMS_PYTHON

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
        workflow="esd_bounce",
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
