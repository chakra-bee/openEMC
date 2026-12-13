"""Incremental openEMS progress parsing and stream tee-ing.

The sample lines are copied verbatim from a real ``runner.log`` produced by
the openEMS 0.37 engine (see the M2 run log) so the parser is exercised
against the exact console formats, including the ``\r``-separated variant some
terminals receive.
"""

from __future__ import annotations

import io

from openemc.em.runner import (
    FdtdProgressParser,
    _drain_stream,
    estimate_total_steps,
)

#: Live progress line from a real run.
LIVE_LINE = (
    "[@   41s] Timestep:   15982 || Speed:   85.5 MC/s (  365 TS/s) "
    "|| Energy: ~1.94e-13 (-12.02dB)"
)
#: Another live line with a minutes-scale elapsed time.
LIVE_LINE_MINUTES = (
    "[@     1m02s] Timestep:        20862 || Speed:   45.9 MC/s (  196 TS/s) "
    "|| Energy: ~1.24e-13 (-13.97dB)"
)
#: The very first report uses a signed-zero energy.
LIVE_LINE_ZERO_ENERGY = (
    "[@        4s] Timestep:         1098 || Speed:   58.5 MC/s (  250 TS/s) "
    "|| Energy: ~0.00e+00 (- 0.00dB)"
)
DT_HEADER = "Timestep (s)\t\t: 8.16499e-14"
DT_ALT = "FDTD timestep is: 8.16499e-14 s; Nyquist rate: 1224 timesteps @5.00303e+09 Hz"
MAX_STEPS = "Max. number of timesteps: 29393 ( --> 2.09426 * Excitation signal length)"


class _Chunks(io.BytesIO):
    """Byte stream that returns one small chunk per ``read1`` call."""

    def __init__(self, chunks: list[bytes]) -> None:
        super().__init__(b"")
        self._chunks = chunks

    def read1(self, size: int = -1) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


def _parser(
    *,
    nr_ts: int = 40_000,
    timestep_s: float = 8.0e-14,
    max_time_s: float | None = 2.4e-9,
):
    events: list[tuple[float, str]] = []
    parser = FdtdProgressParser(
        nr_ts=nr_ts,
        timestep_s=timestep_s,
        max_time_s=max_time_s,
        callback=lambda fraction, message: events.append((fraction, message)),
    )
    return parser, events


def test_parser_extracts_fraction_speed_energy_and_eta() -> None:
    parser, events = _parser()
    parser.feed(DT_HEADER)
    parser.feed(MAX_STEPS)

    parser.feed(LIVE_LINE)

    assert parser.started is True
    assert parser.total_steps == 29393
    assert parser.total_is_estimate is False
    (fraction, message), = events
    assert fraction == 15982 / 29393
    assert message.startswith("FDTD: 54% (")
    assert "timestep 15982/29393" in message
    assert "365 TS/s" in message
    assert "energy -12.0dB" in message
    # (29393 - 15982) / 365 = 36.7 s -> "37s"
    assert "ETA ~37s" in message

    parser.feed(LIVE_LINE_MINUTES)
    assert events[-1][1].startswith("FDTD: 71% (")
    assert "196 TS/s" in events[-1][1]
    assert "energy -14.0dB" in events[-1][1]
    assert "ETA ~" in events[-1][1]


def test_parser_actual_timestep_and_engine_total_override_estimate() -> None:
    # Estimate: min(nr_ts=40_000, ceil(2e-9 / 1e-13)) = 20_000.
    parser, events = _parser(nr_ts=40_000, timestep_s=1.0e-13, max_time_s=2.0e-9)
    assert parser.total_steps == 20_000
    assert parser.total_is_estimate is True

    # The engine's real dt is smaller: ceil(2e-9 / 2e-13) = 10_000.
    parser.feed("Timestep (s)\t\t: 2.0e-13")
    assert parser.total_steps == 10_000
    assert parser.total_is_estimate is True
    assert events == []

    # The engine's own step total is exact; the "~" is dropped.
    parser.feed("Max. number of timesteps: 9000 ( --> 2.09 * Excitation signal length)")
    assert parser.total_steps == 9000
    assert parser.total_is_estimate is False

    parser.feed("[@ 1s] Timestep: 4500 || Speed: 10 MC/s (20 TS/s) || Energy: ~1e-13 (-6.00dB)")
    assert events[-1][0] == 0.5
    assert "timestep 4500/9000" in events[-1][1]
    assert "ETA ~3m45s" in events[-1][1]  # (9000 - 4500) / 20 = 225 s


def test_parser_alternative_timestep_header() -> None:
    parser, _events = _parser(nr_ts=40_000, timestep_s=1.0e-13, max_time_s=2.0e-9)
    parser.feed(DT_ALT)
    assert parser.timestep_s == 8.16499e-14
    assert parser.total_steps == 24_495  # ceil(2e-9 / 8.16499e-14)


def test_parser_clamps_fraction_to_unit_interval() -> None:
    parser, events = _parser(nr_ts=100, timestep_s=1.0, max_time_s=0.0)
    assert parser.total_steps == 100

    parser.feed("[@ 9s] Timestep: 500 || Speed: 1 MC/s (1 TS/s) || Energy: ~0 (-0.00dB)")
    assert events[-1][0] == 1.0
    assert events[-1][1].startswith("FDTD: 100% (")

    parser.feed("[@ 9s] Timestep: 0 || Speed: 1 MC/s (1 TS/s) || Energy: ~0 (-0.00dB)")
    assert events[-1][0] == 0.0


def test_parser_omits_eta_when_speed_is_unavailable() -> None:
    parser, events = _parser(nr_ts=100, timestep_s=1.0, max_time_s=0.0)
    parser.feed("[@ 9s] Timestep: 25")
    (fraction, message), = events
    assert fraction == 0.25
    assert message == "FDTD: 25% (timestep 25/~100)"


def test_parser_normalises_signed_zero_energy() -> None:
    parser, events = _parser(nr_ts=40_000)
    parser.feed(MAX_STEPS)
    parser.feed(LIVE_LINE_ZERO_ENERGY)
    assert "energy 0.0dB" in events[-1][1]
    assert "ETA ~" in events[-1][1]


def test_parser_ignores_unrelated_startup_lines() -> None:
    parser, events = _parser()
    for line in (
        "Compressing the FDTD operator... this may take a while...",
        "Nyquist criteria (TS)\t: 1224",
        "Multithreaded Engine: Best performance found using 4 threads.",
        "",
    ):
        parser.feed(line)
    assert events == []
    assert parser.started is False


def test_estimate_total_steps_fallbacks() -> None:
    assert estimate_total_steps(30_000, 8.0e-14, 2.4e-9) == 30_000
    assert estimate_total_steps(1_000, 1.0e-13, 1.0e-11) == 100
    assert estimate_total_steps(1_000, 1.0e-13, 1.0e-7) == 1_000
    assert estimate_total_steps(1_000, 1.0e-13, None) == 1_000
    assert estimate_total_steps(1_000, 0.0, 1.0e-9) == 1_000
    assert estimate_total_steps(0, 1.0e-13, None) == 1


def test_drain_stream_handles_cr_chunks_and_keeps_log_tee() -> None:
    body = (
        "Create FDTD operator\r"
        + LIVE_LINE_ZERO_ENERGY
        + "\r"
        + LIVE_LINE
        + "\n"
    )
    # Split mid-`\r\n`, mid-line and inside the progress line so the increment
    # logic is exercised at hostile chunk boundaries.
    chunks = [
        body.encode()[:40],
        body.encode()[40:160],
        body.encode()[160:],
    ]
    log = io.StringIO()
    parser, events = _parser(nr_ts=40_000, timestep_s=8.0e-14, max_time_s=2.4e-9)
    parser.feed(DT_HEADER)
    parser.feed(MAX_STEPS)

    _drain_stream(_Chunks(chunks), log, parser)

    assert log.getvalue() == body
    fractions = [fraction for fraction, _message in events]
    assert fractions == [1098 / 29393, 15982 / 29393]
    assert fractions == sorted(fractions)
    assert events[-1][1].startswith("FDTD: 54% (")
