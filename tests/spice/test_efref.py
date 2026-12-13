"""Empirical ngspice Efref / ``E ... FREQ`` checkpoint.

These tests pin the findings documented in :mod:`openemc.spice.subckt`:
the element works for AC analysis but **not** for transient analysis on
ngspice 45.2.  They are real ngspice runs (skipped when ngspice is absent).
"""

from __future__ import annotations

import numpy as np
import pytest

from openemc.spice import Runner
from openemc.spice.netlist_writer import deck
from tests.spice.conftest import requires_ngspice

FC_HZ = 100e6


def _rc_table() -> str:
    frequencies = [
        0,
        1e6,
        1e7,
        3e7,
        5e7,
        7e7,
        1e8,
        1.5e8,
        2e8,
        3e8,
        5e8,
        7e8,
        1e9,
        2e9,
        5e9,
        1e10,
    ]
    rows = []
    for index, frequency in enumerate(frequencies):
        # The first frequency must be a single-digit integer literal on 45.2.
        text_frequency = str(int(frequency)) if index == 0 else f"{frequency:.6g}"
        response = 1.0 / (1.0 + 1j * float(frequency) / FC_HZ)
        rows.append(f"({text_frequency}, {response.real:.15g}, {response.imag:.15g})")
    return " ".join(rows)


@requires_ngspice
def test_efref_ac_response_matches_rc_lowpass(tmp_path):
    body = [
        "Vin in 0 AC 1",
        f"Eout out 0 FREQ {{V(in)}} = R_I {_rc_table()}",
    ]
    text = deck(
        title="Efref RC AC checkpoint",
        body_lines=body,
        controls=[
            "set filetype=ascii",
            "ac dec 20 1e5 1e9",
            "write ac.vraw v(out)",
        ],
    )
    result = Runner().run(text, tmp_path)
    frequency = result.time_s
    measured = result.voltage("out")
    expected = 1.0 / (1.0 + 1j * frequency / FC_HZ)
    relative = np.abs(measured - expected) / np.abs(expected)
    # Piecewise-linear table interpolation is used; away from the table knots
    # the error is small with this dense table.
    assert np.median(relative) < 0.02
    assert np.max(relative) < 0.20


@requires_ngspice
def test_efref_transient_is_unsupported(tmp_path):
    body = [
        "Vin in 0 PWL(0 0 1n 1)",
        f"Eout out 0 FREQ {{V(in)}} = R_I {_rc_table()}",
    ]
    text = deck(
        title="Efref RC transient checkpoint",
        body_lines=body,
        analyses=[".tran 10p 20n"],
        controls=["set filetype=ascii", "run", "write tran.vraw v(out) v(in)"],
    )
    result = Runner().run(text, tmp_path)
    log = result.log_tail.lower()
    assert "does not support transient analysis" in log
    output = result.voltage("out")
    # The xfer model acts as a constant gain equal to its DC/first-table value
    # instead of convolving with the frequency table.  H(0)=1 for this RC table,
    # so the output simply follows the input ramp rather than the exponential.
    np.testing.assert_allclose(output, result.voltage("in"), rtol=1e-6, atol=1e-9)
    assert np.ptp(output) > 0.5


def test_efref_strategy_is_rejected():
    from openemc.spice import EfrefUnsupportedError, build_board_subcircuit

    with pytest.raises(EfrefUnsupportedError, match="transient"):
        build_board_subcircuit(None, strategy="efref")
