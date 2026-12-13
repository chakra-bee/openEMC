"""M2 end-to-end integration: ESD gun -> board subcircuit -> ground bounce.

The FDTD stage is run twice (port 1 driven, then port 2 driven) so the full
2-port S matrix is available; a single excitation would leave S12/S22 unknown
and make the S->Z conversion ill-conditioned because the probe port is nearly
open.  The combined network is then vector-fitted and simulated in ngspice.

The cross-check is deliberately independent of the ngspice board realisation:
the analytic R-L-C gun current is loaded by the fitted Z11, multiplied by the
fitted Z21 and inverse-transformed with NumPy.
"""

from __future__ import annotations

import math
import os
from dataclasses import replace

import numpy as np
import pytest
import skrf

from openemc.board import regions_from_points
from openemc.board.stackup import stackup_from_board
from openemc.config import OpenEMCConfig
from openemc.em.ports import ports_from_regions
from openemc.em.runner import Runner as EmRunner
from openemc.em.runner import RunOptions as EmRunOptions
from openemc.odb import load
from openemc.spice import (
    EsdDeckOptions,
    Gun,
    Runner,
    as_network,
    build_board_subcircuit,
    build_esd_deck,
    probe_waveform,
)
from tests.spice.conftest import requires_ngspice, requires_openems

pytestmark = [
    pytest.mark.m2_integration,
    requires_ngspice,
    requires_openems,
]


@pytest.fixture(scope="session")
def m2_network(tmp_path_factory) -> dict[str, object]:
    """Run both FDTD excitation directions and return the combined 2-port."""

    from tests.spice.conftest import TESTBOARD_ZIP

    if not TESTBOARD_ZIP.exists():
        pytest.skip(f"test board missing: {TESTBOARD_ZIP}")
    board_obj = load(TESTBOARD_ZIP)
    stackup_obj, _ = stackup_from_board(board_obj)
    regions = regions_from_points(
        board_obj,
        [("SRC", "injection", 5.0, -10.0), ("PROBE", "observation", 50.0, -40.0)],
        stackup=stackup_obj,
    )
    ports = ports_from_regions(board_obj, stackup_obj, regions)
    options = EmRunOptions(
        cell_size_mm=1.5,
        padding_mm=5.0,
        fmax_hz=10e9,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        end_time_s=5e-9,
        num_threads=min(4, os.cpu_count() or 1),
        timeout_s=900.0,
        verbose=2,
    )
    root = tmp_path_factory.mktemp("m2_fdtd")
    runner = EmRunner(config=replace(OpenEMCConfig(), scratch_dir=root))

    forward = runner.run(
        board_obj, stackup_obj, ports, options, run_dir=root / "forward"
    )
    reverse_ports = [
        replace(ports[0], kind="probe"),
        replace(ports[1], kind="excite"),
    ]
    reverse = runner.run(
        board_obj, stackup_obj, reverse_ports, options, run_dir=root / "reverse"
    )

    network = as_network((forward, reverse))
    return {
        "network": network,
        "forward_wall_s": forward.wall_time_s,
        "reverse_wall_s": reverse.wall_time_s,
        "root": root,
    }


def _crosscheck(
    time_s: np.ndarray,
    probe_v: np.ndarray,
    gun: Gun,
    z11_model,
    z21_model,
    *,
    dt_s: float = 1e-12,
) -> dict[str, float]:
    """Compare SPICE to the analytic gun + fitted Z21 convolution."""

    dt = float(dt_s)
    uniform_t = np.arange(0.0, float(time_s[-1]) + dt / 2.0, dt)
    analytic = gun.short_circuit_waveform(duration_s=float(time_s[-1]), dt_s=dt)
    short_current = np.interp(uniform_t, analytic.t_s, analytic.current_a)
    probe = np.interp(uniform_t, time_s, probe_v)

    count = 1 << math.ceil(math.log2(uniform_t.size * 2))
    frequency = np.fft.rfftfreq(count, d=dt)
    omega = 2.0 * np.pi * frequency
    # Z_gun = R + jwL + 1/(jwC); the switch resistance is negligible.
    with np.errstate(divide="ignore", invalid="ignore"):
        gun_impedance = (
            gun.resistance_ohm
            + 1j * omega * gun.inductance_h
            + np.where(omega > 0.0, 1.0 / (1j * omega * gun.capacitance_f), 1e30)
        )
    z11 = z11_model.evaluate(frequency)
    z21 = z21_model.evaluate(frequency)
    load_current = (
        np.fft.rfft(short_current, n=count) * gun_impedance / (gun_impedance + z11)
    )
    convolved = np.fft.irfft(load_current * z21, n=count)[: uniform_t.size]

    peak_spice = float(np.max(np.abs(probe)))
    peak_conv = float(np.max(np.abs(convolved)))
    positive_spice = float(np.max(probe))
    positive_conv = float(np.max(convolved))
    tail = (uniform_t >= 5e-9) & (uniform_t <= 50e-9)
    tail_rms = float(np.sqrt(np.mean((convolved[tail] - probe[tail]) ** 2)))
    return {
        "peak_abs_spice_v": peak_spice,
        "peak_abs_conv_v": peak_conv,
        "peak_abs_rel_error": abs(peak_conv - peak_spice) / peak_spice,
        "positive_peak_spice_v": positive_spice,
        "positive_peak_conv_v": positive_conv,
        "positive_peak_rel_error": abs(positive_conv - positive_spice)
        / max(abs(positive_spice), 1e-15),
        "tail_rms_over_peak": tail_rms / peak_spice,
    }


def test_m2_esd_ground_bounce_chain(m2_network, tmp_path):
    network = m2_network["network"]
    assert isinstance(network, skrf.Network)

    text, metadata = build_board_subcircuit(network, fmax=10e9, out_dir=tmp_path)
    assert ".SUBCKT OPENEMC_BOARD inj ref prb pref" in text
    # Fit quality against the FDTD data.
    assert metadata["z11"]["relative_error_median"] < 0.05
    assert metadata["z21"]["relative_error_median"] < 0.05
    assert metadata["z21"]["relative_error_p90"] < 0.25

    gun = Gun(v0_v=4000.0)
    deck = build_esd_deck(
        text,
        gun=gun,
        options=EsdDeckOptions(tstop_s=150e-9, tstep_s=20e-12),
    )
    result = Runner().run(deck, tmp_path / "spice")
    time_s, probe_v = probe_waveform(result)

    assert time_s.size > 1000
    assert np.all(np.isfinite(probe_v))
    peak_index = int(np.argmax(np.abs(probe_v)))
    peak = float(probe_v[peak_index])
    peak_time = float(time_s[peak_index])
    assert 1e-3 < abs(peak) < 5.0, f"implausible ground bounce {peak:.3e} V"
    assert peak_time < 2e-9, f"initial bounce peaks too late at {peak_time:.3e} s"

    # ESD character: a fast initial spike followed by a slow tail.
    tail_50 = float(np.interp(50e-9, time_s, probe_v))
    tail_100 = float(np.interp(100e-9, time_s, probe_v))
    assert 0.005 * abs(peak) < abs(tail_100) < 0.5 * abs(peak)
    assert abs(tail_100) < abs(tail_50) < abs(peak)

    crosscheck = _crosscheck(
        time_s,
        probe_v,
        gun,
        metadata["z11_model"],
        metadata["z21_model"],
    )
    # The dominant slow bounce and the positive rebound must agree closely;
    # the sub-100 ps initial spike is limited by the 10 GHz FDTD bandwidth
    # and by low-frequency noise in the raw Z21, so it gets the wider 20% envelope.
    assert crosscheck["positive_peak_rel_error"] < 0.10
    assert crosscheck["peak_abs_rel_error"] < 0.20
    assert crosscheck["tail_rms_over_peak"] < 0.05

    print(
        "\n[m2_integration] "
        f"FDTD forward={m2_network['forward_wall_s']:.2f} s, "
        f"reverse={m2_network['reverse_wall_s']:.2f} s, "
        f"SPICE={result.wall_time_s:.3f} s, "
        f"bounce peak={peak:.4g} V at {peak_time * 1e9:.2f} ns, "
        f"tail(50/100 ns)={tail_50:.4g}/{tail_100:.4g} V, "
        f"conv peak={crosscheck['peak_abs_conv_v']:.4g} V "
        f"(rel err {crosscheck['peak_abs_rel_error']:.2%}), "
        f"positive peak={crosscheck['positive_peak_spice_v']:.4g} V "
        f"(rel err {crosscheck['positive_peak_rel_error']:.2%}), "
        f"tail RMS/peak={crosscheck['tail_rms_over_peak']:.2%}"
    )
