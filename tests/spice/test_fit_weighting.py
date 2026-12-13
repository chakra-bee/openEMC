"""Weighted vector fitting suppresses the low-frequency noise artifact.

The synthetic 2-port below mimics the moat/isolation boards: a smooth physical
``Z21`` (a capacitive-ish transfer that is tiny at low frequency) plus a
low-frequency numerical wobble in the first decades of the band.  The plain
least-squares fit turns that wobble into spurious low-frequency poles, whose
late-time ringing is larger than the physical first pulse.  Reliability
weighting (``weighted=True``) thins the noise-dominated samples and removes
the late excursion.

No FDTD and no ngspice are involved: the probe transient is the analytic
IEC 61000-4-2 current loaded by the fitted ``Z11`` and multiplied by the
fitted ``Z21`` in the frequency domain (the same cross-check the M2
integration test uses).
"""

from __future__ import annotations

import math

import numpy as np
import pytest
import skrf

from openemc.spice import Gun, fit_z_models


def _synthetic_network(
    *,
    seed: int = 1,
    noise_amplitude: float = 0.8,
    noise_fmax: float = 150e6,
) -> skrf.Network:
    freq = np.linspace(50e6, 10e9, 401)
    omega = 2.0 * np.pi * freq
    shunt = 1000.0 / (1.0 + 1j * omega * 1000.0 * 10e-12)
    z11 = 100.0 + shunt
    tau = 1.0 / (2.0 * np.pi * 1e9)
    z21 = 0.25 * (1j * omega * tau) / (1.0 + 1j * omega * tau) + 0.004

    # Deterministic broadband wobble confined to the noisy low-frequency end.
    rng = np.random.default_rng(seed)
    wobble = noise_amplitude * np.exp(
        1j * rng.uniform(0.0, 2.0 * np.pi, freq.size)
    )
    z21 = z21 + np.where(freq < noise_fmax, wobble, 0.0)

    z = np.zeros((freq.size, 2, 2), dtype=complex)
    z[:, 0, 0] = z11
    z[:, 1, 1] = shunt
    z[:, 0, 1] = z21
    z[:, 1, 0] = z21
    identity = np.eye(2, dtype=complex)
    z0 = 50.0
    s = np.empty_like(z)
    for index in range(freq.size):
        s[index] = (z[index] - z0 * identity) @ np.linalg.inv(z[index] + z0 * identity)
    return skrf.Network(
        frequency=skrf.Frequency.from_f(freq, unit="hz"), s=s, z0=z0
    )


def _gun_probe_transient(
    z11_model,
    z21_model,
    *,
    gun: Gun | None = None,
    tstop_s: float = 150e-9,
    dt_s: float = 5e-12,
) -> tuple[np.ndarray, np.ndarray]:
    gun = gun or Gun(v0_v=4000.0)
    time = np.arange(0.0, tstop_s + dt_s / 2.0, dt_s)
    analytic = gun.short_circuit_waveform(duration_s=tstop_s, dt_s=dt_s)
    short_current = np.interp(time, analytic.t_s, analytic.current_a)
    count = 1 << math.ceil(math.log2(time.size * 2))
    frequency = np.fft.rfftfreq(count, d=dt_s)
    omega = 2.0 * np.pi * frequency
    with np.errstate(divide="ignore", invalid="ignore"):
        gun_impedance = (
            gun.resistance_ohm
            + 1j * omega * gun.inductance_h
            + np.where(omega > 0.0, 1.0 / (1j * omega * gun.capacitance_f), 1e30)
        )
    load_current = (
        np.fft.rfft(short_current, n=count)
        * gun_impedance
        / (gun_impedance + z11_model.evaluate(frequency))
    )
    probe = np.fft.irfft(load_current * z21_model.evaluate(frequency), n=count)
    return time, probe[: time.size]


def _pulse_and_late(
    time: np.ndarray,
    values: np.ndarray,
    *,
    window_s: float = 2.0e-9,
) -> tuple[float, float, float]:
    window = time <= window_s
    late = time >= window_s
    pulse = float(np.max(np.abs(values[window])))
    late_peak = float(np.max(np.abs(values[late]))) if np.any(late) else 0.0
    return pulse, late_peak, late_peak / max(pulse, 1e-15)


def test_weighted_fit_removes_the_late_time_artifact() -> None:
    network = _synthetic_network()
    z11_plain, z21_plain, metadata_plain = fit_z_models(
        network, fmax_hz=10e9, weighted=False
    )
    z11_weighted, z21_weighted, metadata_weighted = fit_z_models(
        network, fmax_hz=10e9, weighted=True
    )

    time, probe_plain = _gun_probe_transient(z11_plain, z21_plain)
    _, probe_weighted = _gun_probe_transient(z11_weighted, z21_weighted)
    pulse_plain, late_plain, ratio_plain = _pulse_and_late(time, probe_plain)
    pulse_weighted, late_weighted, ratio_weighted = _pulse_and_late(
        time, probe_weighted
    )

    # The unweighted fit manufactures a late excursion larger than the pulse.
    assert ratio_plain > 1.5, f"expected an artifact, got ratio {ratio_plain:.2f}"
    # Weighting removes it while keeping the physical first pulse.
    assert ratio_weighted < 0.8, f"weighted late ratio {ratio_weighted:.2f}"
    assert late_weighted < 0.5 * late_plain
    assert pulse_weighted == pytest.approx(pulse_plain, rel=0.5)

    assert metadata_plain["weighting"]["enabled"] is False
    assert metadata_weighted["weighting"]["enabled"] is True
    assert metadata_weighted["weighting"]["floor"] == pytest.approx(0.05)
    assert "weighted fit used" in " ".join(metadata_weighted["z21"]["fit_warnings"])


def test_weighted_fit_reports_dc_and_passivity_metadata() -> None:
    network = _synthetic_network()
    _z11, _z21, metadata = fit_z_models(network, fmax_hz=10e9, weighted=True)

    assert metadata["dc"]["z21_ohm"] == 0.0
    assert "z21_ohm" in metadata["dc_model"]
    # The physical target is a small DC transfer relative to the band maximum.
    dc_magnitude = float(np.hypot(*metadata["dc_model"]["z21_ohm"]))
    assert dc_magnitude < 0.1
    assert metadata["passivity"]["z11"]["passive"] is True
    assert metadata["passivity"]["z11"]["skrf_is_passive"] is True
    assert metadata["passivity"]["z21"]["note"]


def test_passivity_check_rescales_a_negative_real_input_impedance() -> None:
    # A one-port-like response with a negative real part over part of the band.
    freq = np.logspace(5, 9, 120)
    omega = 2.0 * np.pi * freq
    z11 = -5.0 + 1.0 / (1j * omega * 1e-12) + 1j * omega * 50e-9
    z21 = np.full(freq.size, 1e-3, dtype=complex)
    z = np.zeros((freq.size, 2, 2), dtype=complex)
    z[:, 0, 0] = z11
    z[:, 1, 1] = 100.0
    z[:, 0, 1] = z21
    z[:, 1, 0] = z21
    identity = np.eye(2, dtype=complex)
    z0 = 50.0
    s = np.empty_like(z)
    for index in range(freq.size):
        s[index] = (z[index] - z0 * identity) @ np.linalg.inv(z[index] + z0 * identity)
    network = skrf.Network(
        frequency=skrf.Frequency.from_f(freq, unit="hz"), s=s, z0=z0
    )

    _z11_model, _z21_model, metadata = fit_z_models(network, fmax_hz=1e9)
    passivity = metadata["passivity"]["z11"]
    assert passivity["passive"] is True
    assert passivity.get("rescaled_by_ohm", 0.0) > 0.0
    assert any("non-passive" in warning for warning in metadata["warnings"])
