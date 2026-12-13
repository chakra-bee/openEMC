"""Shared fakes and fixtures for pipeline tests.

The real FDTD stage is slow; unit tests inject a runner returning a synthetic
:class:`~openemc.em.results.EmResult` with a Gaussian source pulse and a much
smaller, delayed probe pulse.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import numpy as np

from openemc.config import OpenEMCConfig
from openemc.em.results import EmResult, PortResult
from openemc.pipeline import RunResult, Scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"

#: openEMS interpreter used by the integration test (skip when absent).
OPENEMS_PYTHON = OpenEMCConfig().resolved_openems_python


def make_fake_em_result(
    *,
    source_peak_v: float = 1.0,
    probe_peak_v: float = 1.0e-3,
    delay_s: float = 3.0e-9,
    duration_s: float = 12.0e-9,
    samples: int = 1201,
) -> EmResult:
    """Build a two-port synthetic :class:`EmResult` (source + probe)."""

    time = np.linspace(0.0, duration_s, samples)
    source = source_peak_v * np.exp(-(((time - 2.0e-9) / 0.5e-9) ** 2))
    probe = probe_peak_v * np.exp(-(((time - 2.0e-9 - delay_s) / 1.0e-9) ** 2))
    freq = np.linspace(1.0e6, 5.0e9, 101)
    spectra = np.ones_like(freq, dtype=complex)
    ports = (
        PortResult(
            number=1,
            name="INJ1",
            kind="excite",
            net="SIG1",
            layer="F.CU",
            reference_ohm=50.0,
            time_s=time,
            voltage_v=source,
            current_a=source / 50.0,
            freq_hz=freq,
            voltage_f=spectra,
            current_f=spectra / 50.0,
            incident_f=spectra,
            reflected_f=np.zeros_like(spectra),
        ),
        PortResult(
            number=2,
            name="PROBE1",
            kind="probe",
            net="GND",
            layer="B.CU",
            reference_ohm=50.0,
            time_s=time,
            voltage_v=probe,
            current_a=probe / 50.0,
            freq_hz=freq,
            voltage_f=spectra * 1.0e-3,
            current_f=spectra * 2.0e-5,
        ),
    )
    return EmResult(ports=ports, metadata={"fake": True}, wall_time_s=0.01)


class FakeRunner:
    """Stand-in for :class:`openemc.em.runner.Runner` with call accounting."""

    def __init__(self, result: EmResult | None = None, error: Exception | None = None) -> None:
        self.result = result or make_fake_em_result()
        self.error = error
        self.calls = 0
        self.options: list[object] = []

    def run(self, board, stackup, ports, options, **_kwargs) -> EmResult:
        self.calls += 1
        self.options.append(options)
        if self.error is not None:
            raise self.error
        return self.result


class FakeOrchestrator:
    """Fast orchestrator used by the viewer wiring test."""

    instances: ClassVar[list[FakeOrchestrator]] = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.calls = 0
        FakeOrchestrator.instances.append(self)

    def run(self, scenario, *, progress=None, base_dir=None) -> RunResult:
        self.calls += 1
        if progress is not None:
            progress("em", 0.5, "fake FDTD")
        if not isinstance(scenario, Scenario):
            scenario = Scenario.from_dict(dict(scenario))
        metrics = {
            "workflow": scenario.workflow,
            "source_port": 1,
            "probe_port": 2,
            "coupling_ratio": 1.0e-3,
            "delay_s": 3.0e-9,
            "ports": {
                "1": {"name": "INJ1", "kind": "excite", "net": "SIG1", "peak_v": 1.0},
                "2": {
                    "name": "PROBE1",
                    "kind": "probe",
                    "net": "GND",
                    "peak_v": 1.0e-3,
                },
            },
        }
        return RunResult(
            scenario=scenario,
            em_result=make_fake_em_result(),
            metrics=metrics,
            log=["fake run"],
            wall_time_s=0.01,
        )
