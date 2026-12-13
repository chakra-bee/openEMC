"""Tests for the ngspice runner and ASCII raw parser."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.spice import (
    NgspiceNotFoundError,
    RawFormatError,
    Runner,
    SpiceRunError,
    parse_ascii_raw,
    parse_ascii_raw_text,
    write_ascii_raw,
)
from openemc.spice.netlist_writer import control_block, deck, element, fmt, subcircuit
from tests.spice.conftest import requires_ngspice


def test_ascii_raw_real_round_trip(tmp_path):
    t = np.linspace(0.0, 10e-9, 51)
    voltage = np.sin(2 * np.pi * 1e8 * t)
    raw_path = write_ascii_raw(
        tmp_path / "probe.vraw",
        scale_name="time",
        scale=t,
        variables={"v(probe)": voltage},
    )
    parsed = parse_ascii_raw(raw_path)
    assert parsed.flags == "real"
    assert parsed.scale_name == "time"
    np.testing.assert_allclose(parsed.scale, t)
    np.testing.assert_allclose(parsed.variables["v(probe)"], voltage)


def test_ascii_raw_complex_round_trip(tmp_path):
    f = np.logspace(3, 9, 21)
    values = (1.0 / (1.0 + 1j * f / 1e6)).astype(complex)
    raw_path = write_ascii_raw(
        tmp_path / "ac.vraw",
        scale_name="frequency",
        scale=f,
        variables={"v(out)": values},
        plotname="AC Analysis",
        flags="complex",
    )
    parsed = parse_ascii_raw(raw_path)
    assert parsed.flags == "complex"
    assert parsed.is_complex
    np.testing.assert_allclose(parsed.scale, f)
    np.testing.assert_allclose(parsed.variables["v(out)"], values)


def test_ascii_raw_rejects_binary(tmp_path):
    path = tmp_path / "binary.vraw"
    path.write_bytes(b"Title: x\n\x00\x01\x02Values:\x00")
    with pytest.raises(RawFormatError, match="binary"):
        parse_ascii_raw(path)


def test_ascii_raw_rejects_malformed_text():
    with pytest.raises(RawFormatError):
        parse_ascii_raw_text("Title: x\nNo. Variables: 2\nValues:\n")


def test_runner_missing_executable(tmp_path):
    runner = Runner(ngspice_bin=tmp_path / "not-ngspice")
    assert not runner.available
    with pytest.raises(NgspiceNotFoundError):
        runner.run("* empty\n.end\n", tmp_path)


@requires_ngspice
def test_runner_simple_rc_deck(tmp_path):
    body = [
        "V1 in 0 PWL(0 0 1n 1)",
        "R1 in out 1k",
        "C1 out 0 1n",
    ]
    text = deck(
        title="simple RC",
        body_lines=body,
        analyses=[".tran 1n 20u"],
        controls=["set filetype=ascii", "run", "write out.vraw v(out)"],
    )
    result = Runner().run(text, tmp_path)
    assert result.time_s.size > 10
    assert result.plotname.startswith("Transient")
    voltage = result.voltage("out")
    assert np.all(np.isfinite(voltage))
    # 1 kohm / 1 nF => 1 us time constant; after 20 us the node is at 1 V.
    assert voltage[-1] == pytest.approx(1.0, rel=1e-4)
    # And partway through the rise it is between 0 and 1.
    mid = result.time_s.size // 2
    assert 0.0 < voltage[mid] < 1.0
    assert result.log_path is not None and result.log_path.is_file()


@requires_ngspice
def test_runner_reports_fatal_log(tmp_path):
    text = "* bad\nV1 in 0 1\nR1 in nowhere 1k\n.end\n"
    with pytest.raises(SpiceRunError):
        Runner().run(text, tmp_path)


def test_netlist_writer_helpers():
    assert fmt(1e-9) == "1e-09"
    assert element("R", "1", ("a", "b"), 50.0) == "R1 a b 50"
    text = subcircuit("X", ("a", "b"), ["R1 a b 1"], comment="demo")
    assert text.startswith("* demo")
    assert ".SUBCKT X a b" in text
    block = control_block(["set filetype=ascii", "write out.vraw v(a)"])
    assert block.splitlines()[0] == ".control"
    assert block.splitlines()[-1] == ".endc"
