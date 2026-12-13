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
from openemc.pipeline.spice_stage import SpiceStageResult, gun_from_options
from openemc.spice import SpiceResult

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTBOARD_ZIP = REPO_ROOT / "examples" / "testboard" / "odb" / "testboard.zip"

#: openEMS interpreter used by the integration test (skip when absent).
OPENEMS_PYTHON = OpenEMCConfig().resolved_openems_python

#: ngspice executable used by the ESD integration test (skip when absent).
NGSPICE_BIN = OpenEMCConfig().ngspice_bin
NGSPICE_AVAILABLE = bool(
    NGSPICE_BIN is not None
    and Path(NGSPICE_BIN).is_file()
    and bool(Path(NGSPICE_BIN).stat().st_mode & 0o111)
)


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


def make_fake_multi_em_result(
    *,
    probe_count: int = 2,
    source_peak_v: float = 1.0,
    probe_peak_v: float = 1.0e-3,
    duration_s: float = 12.0e-9,
    samples: int = 1201,
) -> EmResult:
    """Build a one-excitation, many-observation synthetic :class:`EmResult`."""

    time = np.linspace(0.0, duration_s, samples)
    source = source_peak_v * np.exp(-(((time - 2.0e-9) / 0.5e-9) ** 2))
    freq = np.linspace(1.0e6, 5.0e9, 101)
    source_spectrum = np.ones_like(freq, dtype=complex)
    ports = [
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
            voltage_f=source_spectrum,
            current_f=source_spectrum / 50.0,
            incident_f=source_spectrum,
            reflected_f=np.zeros_like(source_spectrum),
        )
    ]
    for index in range(probe_count):
        number = index + 2
        voltage = probe_peak_v * np.exp(
            -(((time - 2.0e-9 - 1.0e-9 * (index + 1)) / 1.0e-9) ** 2)
        )
        spectrum = source_spectrum * (probe_peak_v * (index + 1))
        ports.append(
            PortResult(
                number=number,
                name=f"PROBE{index + 1}",
                kind="probe",
                net="GND" if index == 0 else "SIG2",
                layer="B.CU" if index == 0 else "F.CU",
                reference_ohm=50.0,
                time_s=time,
                voltage_v=voltage,
                current_a=voltage / 50.0,
                freq_hz=freq,
                voltage_f=spectrum,
                current_f=spectrum / 50.0,
            )
        )
    return EmResult(ports=tuple(ports), metadata={"fake": True}, wall_time_s=0.01)


def make_fake_spice_result(
    *,
    bounce_peak_v: float = -2.5e-1,
    bounce_time_s: float = 1.2e-9,
    rebound_v: float = 2.0e-2,
    amplitude_decay_s: float = 30.0e-9,
    duration_s: float = 150.0e-9,
    samples: int = 1501,
) -> SpiceResult:
    """Build a synthetic ngspice bounce waveform (seconds, volts).

    The probe voltage is a fast negative Gaussian trough followed by a slow
    positive relaxation, matching the M2 ground-bounce shape.
    """

    time = np.linspace(0.0, duration_s, samples)
    trough = bounce_peak_v * np.exp(-(((time - bounce_time_s) / 0.35e-9) ** 2))
    relaxation = rebound_v * np.exp(-time / amplitude_decay_s)
    voltage = trough + relaxation
    return SpiceResult(
        time_s=time,
        variables={
            "v(prb)": voltage,
            "v(inj)": relaxation,
            "i(vgsense)": np.zeros_like(time),
        },
        metadata={"fake": True},
        plotname="Transient Analysis",
        scale_name="time",
        wall_time_s=0.02,
    )


def make_fake_spice_stage_result(
    options: dict | None = None,
    *,
    directory: Path | None = None,
) -> SpiceStageResult:
    """Build a :class:`SpiceStageResult` without running skrf or ngspice."""

    spice_options = dict(options or {})
    gun, gun_metadata = gun_from_options(spice_options)
    target = Path(directory) if directory is not None else Path("fake_spice")
    return SpiceStageResult(
        result=make_fake_spice_result(),
        gun=gun,
        gun_metadata=gun_metadata,
        deck_text="* fake ESD deck\n.tran 20p 150n uic\n",
        subcircuit_text=".SUBCKT OPENEMC_BOARD inj ref prb pref\n.ENDS\n",
        subcircuit_metadata={"strategy": "vectorfit"},
        touchstone_text="# fake 2-port Touchstone\n",
        touchstone_path=target / "board.s2p",
        directory=target,
        metadata={"gun": gun_metadata, "subcircuit": {"strategy": "vectorfit"}},
    )


def make_fake_multiprobe_spice_stage_result(
    em_result: EmResult,
    options: dict | None = None,
    *,
    directory: Path | None = None,
) -> SpiceStageResult:
    """Build a multi-observation :class:`SpiceStageResult` without ngspice."""

    spice_options = dict(options or {})
    gun, gun_metadata = gun_from_options(spice_options)
    target = Path(directory) if directory is not None else Path("fake_multiprobe_spice")
    time = np.linspace(0.0, 150.0e-9, 1501)
    variables: dict[str, np.ndarray] = {
        "v(inj)": np.exp(-time / 30.0e-9),
        "i(vgsense)": np.zeros_like(time),
    }
    probe_entries = []
    for port in em_result.ports:
        if port.is_source:
            continue
        node = f"prb{port.number}"
        amplitude = -0.2 / (port.number - 1)
        variables[f"v({node})"] = amplitude * np.exp(
            -(((time - 1.2e-9) / 0.35e-9) ** 2)
        ) + 0.01 * np.exp(-time / 30.0e-9)
        probe_entries.append(
            {
                "port": int(port.number),
                "name": port.name,
                "net": port.net,
                "node": node,
                "probe_key": port.name,
            }
        )
    result = SpiceResult(
        time_s=time,
        variables=variables,
        metadata={"fake": True},
        plotname="Transient Analysis",
        scale_name="time",
        wall_time_s=0.02,
    )
    return SpiceStageResult(
        result=result,
        gun=gun,
        gun_metadata=gun_metadata,
        deck_text="* fake multi-probe ESD deck\n.tran 20p 150n uic\n",
        subcircuit_text=".SUBCKT OPENEMC_BOARD inj ref prb2 pref2 prb3 pref3\n.ENDS\n",
        subcircuit_metadata={"strategy": "vectorfit", "multi_probe": True},
        touchstone_text="# fake 3-port Touchstone\n",
        touchstone_path=target / "board.s3p",
        directory=target,
        metadata={
            "gun": gun_metadata,
            "subcircuit": {"strategy": "vectorfit", "multi_probe": True},
            "multi_probe": {
                "probe_count": len(probe_entries),
                "fdtd_runs": 1,
                "probe_nodes": probe_entries,
            },
        },
    )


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


class EmittingRunner(FakeRunner):
    """Fake runner that emits run-local FDTD progress fractions."""

    def __init__(self, fractions: tuple[float, ...] = (0.0, 0.5, 1.0), **kwargs) -> None:
        super().__init__(**kwargs)
        self.fractions = fractions
        self.progress_calls = 0

    def run(self, board, stackup, ports, options, *, progress=None, **_kwargs) -> EmResult:
        if progress is not None:
            for fraction in self.fractions:
                self.progress_calls += 1
                progress(fraction, f"FDTD: {fraction * 100:.0f}%")
        return super().run(board, stackup, ports, options)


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
