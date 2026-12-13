"""Board frequency-data -> subcircuit synthesis tests."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
import skrf

from openemc.spice import (
    BoardModelError,
    RationalModel,
    Runner,
    as_network,
    build_board_subcircuit,
    fit_z_models,
)
from openemc.spice.netlist_writer import deck
from tests.spice.conftest import requires_ngspice


def _network_from_z(freq: np.ndarray, z: np.ndarray, z0: float = 50.0) -> skrf.Network:
    identity = np.eye(2, dtype=complex)
    s = np.empty_like(z)
    for index in range(freq.size):
        s[index] = (z[index] - z0 * identity) @ np.linalg.inv(z[index] + z0 * identity)
    return skrf.Network(frequency=skrf.Frequency.from_f(freq, unit="hz"), s=s, z0=z0)


def _resistive_divider_network(freq: np.ndarray, r_series: float = 100.0, r_shunt: float = 50.0):
    z = np.zeros((freq.size, 2, 2), dtype=complex)
    z[:, 0, 0] = r_series + r_shunt
    z[:, 0, 1] = r_shunt
    z[:, 1, 0] = r_shunt
    z[:, 1, 1] = r_shunt
    return _network_from_z(freq, z), z


def _rc_network(
    freq: np.ndarray,
    resistance: float = 100.0,
    capacitance: float = 10e-12,
    shunt_resistance: float = 1000.0,
):
    # Series R followed by a parallel R-C to ground at port 2.  The shunt
    # resistor bounds the low-frequency impedance and keeps the synthetic
    # network as well conditioned as a real board port.
    w = 2.0 * np.pi * freq
    shunt = shunt_resistance / (1.0 + 1j * w * shunt_resistance * capacitance)
    z = np.zeros((freq.size, 2, 2), dtype=complex)
    z[:, 0, 0] = resistance + shunt
    z[:, 0, 1] = shunt
    z[:, 1, 0] = shunt
    z[:, 1, 1] = shunt
    return _network_from_z(freq, z), z


def _ac_deck(board_text: str, *, fstart: float = 1e5, fstop: float = 1e9) -> str:
    body = [*board_text.splitlines(), "Iac 0 inj AC 1", "Xb inj 0 prb 0 OPENEMC_BOARD", "Rpr prb 0 1e12"]
    return deck(
        title="board AC reconstruction",
        body_lines=body,
        controls=[
            "set filetype=ascii",
            f"ac dec 20 {fstart:.6g} {fstop:.6g}",
            "write ac.vraw v(inj) v(prb)",
        ],
    )


def test_series_resistor_divider_subcircuit_dc_gain():
    freq = np.logspace(4, 9, 101)
    network, _z = _resistive_divider_network(freq)
    text, metadata = build_board_subcircuit(network)
    assert ".SUBCKT OPENEMC_BOARD inj ref prb pref" in text
    assert "BZ11" in text and "BZ21" in text
    assert metadata["z11"]["relative_error_median"] < 1e-3
    assert metadata["z21"]["relative_error_median"] < 1e-3
    assert metadata["dc"]["z11_ohm"] == pytest.approx(150.0, rel=0.02)


@requires_ngspice
def test_resistive_divider_ac_reconstruction(tmp_path):
    freq = np.logspace(4, 9, 101)
    network, _z = _resistive_divider_network(freq)
    text, _ = build_board_subcircuit(network)
    result = Runner().run(_ac_deck(text), tmp_path)
    v1 = result.voltage("inj")
    v2 = result.voltage("prb")
    np.testing.assert_allclose(v1, 150.0, rtol=0.01, atol=0.1)
    np.testing.assert_allclose(v2, 50.0, rtol=0.01, atol=0.1)


@requires_ngspice
def test_rc_lowpass_ac_reconstruction(tmp_path):
    freq = np.logspace(5, 9, 200)
    network, _z = _rc_network(freq)
    text, metadata = build_board_subcircuit(network, fmax=1e9)
    assert metadata["z11"]["relative_error_median"] < 0.01
    assert metadata["z21"]["relative_error_median"] < 0.01
    result = Runner().run(_ac_deck(text, fstart=1e5, fstop=1e9), tmp_path)
    measured_freq = result.time_s
    w = 2.0 * np.pi * measured_freq
    shunt = 1000.0 / (1.0 + 1j * w * 1000.0 * 10e-12)
    expected11 = 100.0 + shunt
    expected21 = shunt
    measured11 = result.voltage("inj")
    measured21 = result.voltage("prb")
    error11 = np.abs(measured11 - expected11) / np.abs(expected11)
    error21 = np.abs(measured21 - expected21) / np.abs(expected21)
    assert np.median(error11) < 0.01
    assert np.median(error21) < 0.01
    assert np.max(error11) < 0.10
    assert np.max(error21) < 0.10


def test_build_board_subcircuit_writes_files(tmp_path):
    freq = np.logspace(4, 9, 51)
    network, _ = _resistive_divider_network(freq)
    _text, metadata = build_board_subcircuit(network, out_dir=tmp_path)
    assert (tmp_path / "OPENEMC_BOARD.sp").is_file()
    assert (tmp_path / "OPENEMC_BOARD.json").is_file()
    assert metadata["subcircuit_path"].endswith("OPENEMC_BOARD.sp")


def test_as_network_accepts_mapping_and_touchstone(tmp_path):
    freq = np.logspace(4, 9, 31)
    network, z = _resistive_divider_network(freq)
    from_mapping = as_network({"freq_hz": freq, "s": network.s, "z0": 50.0})
    np.testing.assert_allclose(from_mapping.z[:, 0, 0], z[:, 0, 0])
    path = tmp_path / "divider.s2p"
    network.write_touchstone(str(path))
    from_file = as_network(path)
    np.testing.assert_allclose(from_file.s, network.s, rtol=1e-6, atol=1e-10)


def _fake_em_result(freq, kinds, terms):
    ports = [
        SimpleNamespace(
            number=index + 1,
            kind=kind,
            freq_hz=freq,
            reference_ohm=50.0,
        )
        for index, kind in enumerate(kinds)
    ]
    return SimpleNamespace(ports=ports, s_parameters=lambda: terms)


def test_as_network_rejects_single_excitation_even_with_noise_terms():
    freq = np.linspace(1e6, 1e9, 10)
    s11 = np.full_like(freq, 0.1, dtype=complex)
    s21 = np.full_like(freq, 0.01, dtype=complex)
    bogus = np.full_like(freq, 99.0, dtype=complex)
    fake = _fake_em_result(
        freq,
        ("excite", "probe"),
        {(1, 1): s11, (2, 1): s21, (1, 2): bogus, (2, 2): bogus},
    )
    # The passive port's "measured" entries are noise, not real S12/S22.
    with pytest.raises(BoardModelError, match="full 2-port"):
        as_network(fake)


def test_as_network_combines_two_excitations():
    freq = np.linspace(1e6, 1e9, 10)
    s11 = np.full_like(freq, 0.1, dtype=complex)
    s21 = np.full_like(freq, 0.01, dtype=complex)
    s12 = np.full_like(freq, 0.02, dtype=complex)
    s22 = np.full_like(freq, 0.3, dtype=complex)
    forward = _fake_em_result(
        freq, ("excite", "probe"), {(1, 1): s11, (2, 1): s21}
    )
    reverse = _fake_em_result(
        freq, ("probe", "excite"), {(1, 2): s12, (2, 2): s22}
    )
    network = as_network((forward, reverse))
    np.testing.assert_allclose(network.s[:, 0, 0], s11)
    np.testing.assert_allclose(network.s[:, 1, 0], s21)
    np.testing.assert_allclose(network.s[:, 0, 1], s12)
    np.testing.assert_allclose(network.s[:, 1, 1], s22)


def test_fit_z_models_returns_reconstruction_errors():
    freq = np.logspace(5, 9, 100)
    network, _ = _rc_network(freq)
    z11, z21, metadata = fit_z_models(network, fmax_hz=1e9)
    assert isinstance(z11, RationalModel)
    assert isinstance(z21, RationalModel)
    assert metadata["n_points"] == freq.size
    assert z11.relative_error_median < 0.05
    assert z21.relative_error_median < 0.05
    # Evaluated model must be finite and close to the analytic values.
    probe = np.array([1e6, 1e8])
    w = 2.0 * np.pi * probe
    expected = 1000.0 / (1.0 + 1j * w * 1000.0 * 10e-12)
    np.testing.assert_allclose(z21.evaluate(probe), expected, rtol=0.05)
