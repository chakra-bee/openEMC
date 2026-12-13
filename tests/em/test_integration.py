"""Real mini-FDTD integration test: time-domain port-to-port coupling.

This is the M1 exit criterion.  It runs a coarse but genuine openEMS FDTD
simulation on the synthetic test board, exciting SIG1 near J1 and observing a
local probe on the B.CU ground plane near (50, -40) mm.

The full 100 x 80 mm board at this resolution is unnecessary for a coupling
check, so :attr:`RunOptions.region_mm` restricts the simulated region to
``x in [0, 55] mm`` and ``y in [-50, -5] mm`` (plus 5 mm free-space padding).
The same mechanism becomes the "coupling region" feature later.
"""

from __future__ import annotations

import math
import os
from dataclasses import replace

import numpy as np
import pytest

from openemc.board import regions_from_points
from openemc.board.stackup import Stackup
from openemc.config import OpenEMCConfig
from openemc.em.ports import ports_from_regions
from openemc.em.runner import Runner, RunOptions
from openemc.odb.model import Board

_INTERPRETER = OpenEMCConfig().resolved_openems_python
pytestmark = [
    pytest.mark.em_integration,
    pytest.mark.skipif(
        not (_INTERPRETER.is_file() and os.access(_INTERPRETER, os.X_OK)),
        reason=f"openEMS Python interpreter missing at {_INTERPRETER}",
    ),
]


def test_testboard_sig1_to_ground_plane_coupling(
    board: Board, stackup: Stackup, tmp_path
) -> None:
    regions = regions_from_points(
        board,
        [("SRC", "injection", 5.0, -10.0), ("PROBE", "observation", 50.0, -40.0)],
        stackup=stackup,
    )
    ports = ports_from_regions(board, stackup, regions)
    options = RunOptions(
        cell_size_mm=1.5,
        padding_mm=5.0,
        fmax_hz=5e9,
        region_mm=(0.0, -50.0, 55.0, -5.0),
        end_time_s=3e-9,
        num_threads=min(4, os.cpu_count() or 1),
        timeout_s=600.0,
        verbose=2,
    )
    config = replace(OpenEMCConfig(), scratch_dir=tmp_path)
    runner = Runner(config=config)

    progress_calls: list[tuple[float, str]] = []
    result = runner.run(
        board,
        stackup,
        ports,
        options,
        progress=lambda fraction, message: progress_calls.append((fraction, message)),
    )

    # --- live progress -----------------------------------------------------
    assert progress_calls
    assert progress_calls[0] == (0.0, "FDTD: operator build...")
    fractions = [fraction for fraction, _message in progress_calls]
    assert fractions == sorted(fractions), "live progress fractions must not go backwards"
    assert all(0.0 <= fraction <= 1.0 for fraction in fractions)
    assert any(
        message.startswith("FDTD: ") and "timestep" in message
        for _fraction, message in progress_calls
    )

    # --- result files -----------------------------------------------------
    assert result.scratch_dir is not None
    sim_dir = result.scratch_dir / "sim"
    assert (sim_dir / "em_result.npz").is_file()
    assert (sim_dir / "result.json").is_file()
    assert (sim_dir / "model.xml").is_file()

    # --- time-domain port data -------------------------------------------
    source = result.port(1)
    probe = result.port(2)
    assert source.kind == "excite"
    assert probe.kind == "probe"
    assert source.time_s.size == probe.time_s.size
    assert np.all(np.isfinite(source.voltage_v))
    assert np.all(np.isfinite(probe.voltage_v))
    assert np.all(np.isfinite(source.current_a))
    assert np.all(np.isfinite(probe.current_a))
    assert source.peak_voltage_v > 0.0
    assert probe.peak_voltage_v > 0.0
    assert source.duration_s > 1e-9

    # --- coupling ratio ---------------------------------------------------
    ratio = result.coupling_ratio()
    assert math.isfinite(ratio)
    assert 1e-8 < ratio < 1.0, f"implausible coupling ratio {ratio:.3e}"

    s21 = result.s_ij(2, 1)
    assert np.all(np.isfinite(s21))
    assert 0.0 < float(np.max(np.abs(s21))) < 1.0

    # --- Touchstone export (single-excitation estimate) -------------------
    touchstone = result.to_touchstone(tmp_path / "coupling.s2p")
    assert touchstone.is_file()
    assert touchstone.stat().st_size > 0

    # --- estimates vs. reality -------------------------------------------
    assert result.mesh["n_cells"] > 0
    assert result.wall_time_s > 0.0
    print(
        f"\n[em_integration] wall={result.wall_time_s:.2f} s, "
        f"cells={result.mesh['n_cells']}, timesteps={result.mesh['timesteps']}, "
        f"coupling={ratio:.3e}, max|S21|={float(np.max(np.abs(s21))):.3e}"
    )
