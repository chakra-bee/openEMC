"""Real multi-observation integration: one strike, two probes, one FDTD run.

The scenario strikes SIG1 at J1 and observes (a) the mid-board ground plane and
(b) a differential U1 pin pair on F.CU.  All three ports are defined in the
same openEMS run; the forward-only response map is fitted once and simulated by
one ngspice transient.  The heavy test is marked like the other M2 integrations.
"""

from __future__ import annotations

import os
from dataclasses import replace

import numpy as np
import pytest

from openemc.config import OpenEMCConfig
from openemc.pipeline import Orchestrator, RunResult, Scenario
from tests.pipeline.helpers import NGSPICE_AVAILABLE, NGSPICE_BIN, OPENEMS_PYTHON

pytestmark = [
    pytest.mark.m2_integration,
    pytest.mark.skipif(
        not (OPENEMS_PYTHON.is_file() and os.access(OPENEMS_PYTHON, os.X_OK)),
        reason=f"openEMS Python interpreter missing at {OPENEMS_PYTHON}",
    ),
    pytest.mark.skipif(
        not NGSPICE_AVAILABLE,
        reason=f"ngspice executable missing at {NGSPICE_BIN}",
    ),
]


def test_testboard_strike_with_two_observations_in_one_fdtd_run(
    testboard_path, tmp_path
) -> None:
    scenario = Scenario(
        name="multiprobe-integration",
        board=str(testboard_path),
        workflow="multi_probe",
        regions=[
            {"name": "STRIKE", "kind": "injection", "x": 5.0, "y": -10.0},
        ],
        probes=[
            {"name": "MID_GND", "kind": "probe", "x": 50.0, "y": -40.0},
        ],
        differential_pairs=[
            {
                "name": "U1_SIG1_SIG2",
                "layer": "F.CU",
                "a": {"x": 95.6, "y": -10.0},
                "b": {"x": 95.6, "y": -12.0},
            }
        ],
        em={
            "cell_size_mm": 2.0,
            "padding_mm": 5.0,
            "fmax_hz": 5.0e9,
            "region_mm": [0.0, -50.0, 100.0, -5.0],
            "end_time_s": 3.0e-9,
            "num_threads": min(4, os.cpu_count() or 1),
            "timeout_s": 600.0,
            "verbose": 2,
        },
        spice={"voltage_kv": 4.0},
    )
    config = replace(OpenEMCConfig(), scratch_dir=tmp_path)
    orchestrator = Orchestrator(config=config, disk_cache=False)

    result = orchestrator.run(scenario)

    assert isinstance(result, RunResult)
    # One FDTD run produced all observations; the reverse run is not used.
    assert result.metrics["fdtd_runs"] == 1
    assert result.spice_metadata["multi_probe"]["fdtd_runs"] == 1
    assert result.em_result_reverse is None
    assert result.stage_times_s["em"] < 30.0

    ports = result.em_result.ports
    assert len(ports) == 3
    assert [port.kind for port in ports] == ["excite", "probe", "probe"]
    assert ports[1].name == "MID_GND"
    assert ports[2].name == "U1_SIG1_SIG2"
    assert ports[2].net == "SIG1-SIG2"
    for port in ports[1:]:
        assert np.all(np.isfinite(port.voltage_v))
        assert np.all(np.isfinite(port.current_a))
        assert float(np.ptp(port.voltage_v)) > 0.0

    # One SPICE run with one fitted response per probe.
    assert result.spice_result is not None
    assert "prb2 pref2 prb3 pref3" in result.spice_subcircuit_text
    curves = result.spice_waveforms()
    assert len(curves) == 2
    for _label, time_s, voltage_v in curves:
        assert time_s.size > 1000
        assert np.all(np.isfinite(voltage_v))
    assert set(result.metrics["probe_bounce"]) == {"2", "3"}
    for entry in result.metrics["probe_bounce"].values():
        assert np.isfinite(float(entry["bounce_peak_v"]))
    assert "probe bounce" in result.summary_text()

    print(
        f"\n[multiprobe_integration] wall={result.wall_time_s:.2f} s, "
        f"em={result.stage_times_s['em']:.2f} s, "
        f"spice={result.stage_times_s['spice']:.2f} s, "
        f"fdtd_runs={result.metrics['fdtd_runs']}, "
        f"probe_bounce={ {key: round(float(value['bounce_peak_v']), 4) for key, value in result.metrics['probe_bounce'].items()} }"
    )
