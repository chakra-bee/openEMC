"""Forward-only multi-observation board subcircuit (N=3 synthetic data)."""

from __future__ import annotations

import numpy as np

from openemc.em.results import EmResult, PortResult
from openemc.spice import Runner, build_board_subcircuit, fit_multiprobe_models
from openemc.spice.netlist_writer import deck
from tests.spice.conftest import requires_ngspice


def _response(freq: np.ndarray, *, tau_s: float, gain: float) -> np.ndarray:
    omega = 2.0 * np.pi * freq
    return gain * (1j * omega * tau_s) / (1.0 + 1j * omega * tau_s)


def _synthetic_multiprobe_result() -> tuple[EmResult, np.ndarray, np.ndarray, np.ndarray]:
    freq = np.logspace(5, 9, 101)
    omega = 2.0 * np.pi * freq
    z11 = 100.0 + 1000.0 / (1.0 + 1j * omega * 1000.0 * 10e-9)
    z21 = _response(freq, tau_s=1e-9, gain=0.25)
    z31 = _response(freq, tau_s=2e-9, gain=0.10)
    current = np.ones_like(freq, dtype=complex)
    time = np.linspace(0.0, 1e-9, 11)

    def port(number: int, kind: str, voltage: np.ndarray) -> PortResult:
        return PortResult(
            number=number,
            name=f"P{number}",
            kind=kind,
            net=None,
            layer=None,
            reference_ohm=50.0,
            time_s=time,
            voltage_v=np.zeros_like(time),
            current_a=np.zeros_like(time),
            freq_hz=freq,
            voltage_f=voltage,
            current_f=current,
            incident_f=current if kind == "excite" else None,
            reflected_f=np.zeros_like(current) if kind == "excite" else None,
        )

    ports = (
        port(1, "excite", z11),
        port(2, "probe", z21),
        port(3, "probe", z31),
    )
    return EmResult(ports=ports), z11, z21, z31


def test_multiprobe_subcircuit_realises_all_responses() -> None:
    result, _z11, _z21, _z31 = _synthetic_multiprobe_result()

    text, metadata = build_board_subcircuit(result, fmax=1e9, multi_probe=True)

    assert ".SUBCKT OPENEMC_BOARD inj ref prb2 pref2 prb3 pref3" in text
    assert "BZ11" in text
    assert "BZ21 prb2 pref2" in text
    assert "BZ31 prb3 pref3" in text
    assert text.count("Rpref") == 2
    assert metadata["multi_probe"] is True
    assert metadata["source_port"] == 1
    assert metadata["probe_ports"] == [2, 3]
    assert metadata["pins"] == ["inj", "ref", "prb2", "pref2", "prb3", "pref3"]
    assert metadata["z11"]["relative_error_median"] < 1e-6
    assert metadata["transfers"]["Z21"]["relative_error_median"] < 1e-6
    assert metadata["transfers"]["Z31"]["relative_error_median"] < 1e-6


def test_multiprobe_path_is_selected_automatically_for_many_probes() -> None:
    result, *_ = _synthetic_multiprobe_result()

    text, metadata = build_board_subcircuit(result, fmax=1e9)

    assert "prb2 pref2" in text
    assert metadata["multi_probe"] is True


def test_fit_multiprobe_models_returns_one_model_per_probe() -> None:
    result, _z11, _z21, _z31 = _synthetic_multiprobe_result()

    z11_model, probe_models, metadata = fit_multiprobe_models(
        result, fmax_hz=1e9
    )

    assert [number for number, _model in probe_models] == [2, 3]
    probe = np.array([1e6, 1e8])
    omega = 2.0 * np.pi * probe
    expected11 = 100.0 + 1000.0 / (1.0 + 1j * omega * 1000.0 * 10e-9)
    expected21 = _response(probe, tau_s=1e-9, gain=0.25)
    np.testing.assert_allclose(z11_model.evaluate(probe), expected11, rtol=0.05)
    np.testing.assert_allclose(
        probe_models[0][1].evaluate(probe), expected21, rtol=0.05
    )
    assert metadata["dc"]["transfers_ohm"]["Z21"] == 0.0
    assert metadata["passivity"]["transfers"]["Z21"]["checked"] is False


@requires_ngspice
def test_multiprobe_ac_reconstruction(tmp_path) -> None:
    result, _z11, _z21, _z31 = _synthetic_multiprobe_result()
    text, _metadata = build_board_subcircuit(result, fmax=1e9, multi_probe=True)
    body = [
        *text.splitlines(),
        "Iac 0 inj AC 1",
        "Xb inj 0 prb2 0 prb3 0 OPENEMC_BOARD",
        "Rpr2 prb2 0 1e12",
        "Rpr3 prb3 0 1e12",
    ]
    ac_deck = deck(
        title="multi-probe AC reconstruction",
        body_lines=body,
        controls=[
            "set filetype=ascii",
            "ac dec 20 1e5 1e9",
            "write ac.vraw v(inj) v(prb2) v(prb3)",
        ],
    )

    measured = Runner().run(ac_deck, tmp_path)
    target_freq = measured.time_s
    omega = 2.0 * np.pi * target_freq
    expected11 = 100.0 + 1000.0 / (1.0 + 1j * omega * 1000.0 * 10e-9)
    expected21 = _response(target_freq, tau_s=1e-9, gain=0.25)
    expected31 = _response(target_freq, tau_s=2e-9, gain=0.10)

    for node, expected in (
        ("inj", expected11),
        ("prb2", expected21),
        ("prb3", expected31),
    ):
        measured_values = measured.voltage(node)
        error = np.abs(measured_values - expected) / np.maximum(np.abs(expected), 1e-9)
        assert float(np.median(error)) < 0.01
        assert float(np.max(error)) < 0.10
