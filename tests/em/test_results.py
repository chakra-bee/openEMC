"""EmResult persistence, coupling math, FFT and Touchstone export."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.em.results import EmResult, PortResult


def _synthetic_result() -> EmResult:
    t = np.linspace(0.0, 1e-9, 101)
    pulse = np.exp(-(((t - 0.5e-9) / 0.2e-9) ** 2))
    freq = np.linspace(1e9, 5e9, 9)
    source_f = (1.0 + 0.1j) * np.ones_like(freq)
    source = PortResult(
        number=1,
        name="SRC",
        kind="excite",
        net="SIG1",
        layer="F.CU",
        reference_ohm=50.0,
        time_s=t,
        voltage_v=pulse,
        current_a=pulse / 50.0,
        freq_hz=freq,
        voltage_f=source_f,
        current_f=source_f / 50.0,
        incident_f=source_f,
        reflected_f=source_f * 0.2,
    )
    probe = PortResult(
        number=2,
        name="PROBE",
        kind="probe",
        net="GND",
        layer="B.CU",
        reference_ohm=50.0,
        time_s=t,
        voltage_v=1e-3 * pulse,
        current_a=1e-3 * pulse / 50.0,
        freq_hz=freq,
        voltage_f=1e-3 * source_f,
        current_f=1e-3 * source_f / 50.0,
        incident_f=np.zeros_like(source_f),
        reflected_f=np.zeros_like(source_f),
    )
    return EmResult(
        ports=(source, probe),
        metadata={"board": "testboard"},
        options={"cell_size_mm": 1.5},
        spec_summary={"counts": {"vias": 6}},
        mesh={"n_cells": 1234},
        wall_time_s=1.25,
    )


def test_coupling_ratio_time_and_frequency() -> None:
    result = _synthetic_result()
    assert result.coupling_ratio() == pytest.approx(1e-3)
    assert result.coupling_ratio(use="freq") == pytest.approx(1e-3)
    assert result.coupling_ratio(probe=2, source=1) == pytest.approx(1e-3)
    assert result.sources[0].number == 1
    assert result.probes[0].number == 2


def test_transfer_and_s_parameters() -> None:
    result = _synthetic_result()
    assert np.allclose(result.transfer(), 1e-3)
    measured = result.s_parameters()
    assert set(measured) == {(1, 1), (2, 1)}
    assert np.allclose(measured[(1, 1)], 0.2)
    assert np.allclose(measured[(2, 1)], 1e-3)
    assert np.allclose(result.s_ij(2, 1), measured[(2, 1)])
    with pytest.raises(KeyError):
        result.s_ij(1, 2)
    with pytest.raises(KeyError):
        result.port(99)


def test_save_and_load_roundtrip(tmp_path) -> None:
    result = _synthetic_result()
    target = result.save(tmp_path / "result")
    assert (target / "em_result.npz").is_file()
    assert (target / "result.json").is_file()

    loaded = EmResult.load(target)
    assert loaded.wall_time_s == pytest.approx(1.25)
    assert [port.number for port in loaded.ports] == [1, 2]
    assert np.allclose(loaded.port(1).voltage_v, result.port(1).voltage_v)
    assert np.allclose(loaded.port(2).voltage_f, result.port(2).voltage_f)
    assert loaded.metadata["board"] == "testboard"
    assert loaded.options["cell_size_mm"] == 1.5
    assert loaded.summary()["coupling_ratios"]["2<-1"] == pytest.approx(1e-3)


def test_load_missing_directory_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        EmResult.load(tmp_path / "does-not-exist")


def test_spectrum_shape_and_peak() -> None:
    result = _synthetic_result()
    freq, spectrum = result.port(1).spectrum(nfft=1024)
    assert freq.shape == spectrum.shape
    assert freq[0] == 0.0
    assert abs(spectrum[0]) > 0.0
    assert np.max(np.abs(spectrum[1:])) > 0.0
    # A baseband Gaussian naturally peaks at DC.
    assert np.argmax(np.abs(spectrum)) == 0


def test_touchstone_export_roundtrip(tmp_path) -> None:
    skrf = pytest.importorskip("skrf")
    result = _synthetic_result()
    path = result.to_touchstone(tmp_path / "coupling.s2p")
    assert path.is_file()
    network = skrf.Network(str(path))
    assert network.nports == 2
    assert network.f.shape == (9,)
    assert np.allclose(network.s[:, 1, 0], result.s_ij(2, 1))
    assert np.allclose(network.s[:, 0, 0], result.s_ij(1, 1))
    assert np.allclose(network.s[:, 0, 1], 0.0)


def test_touchstone_requires_excitation(tmp_path) -> None:
    result = _synthetic_result()
    passive_only = EmResult(ports=(result.ports[1],))
    with pytest.raises(ValueError, match="no S-parameter"):
        passive_only.to_touchstone(tmp_path / "x.s1p")
