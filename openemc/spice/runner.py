"""Run ngspice in batch mode and parse its ASCII raw output.

The public surface is :class:`Runner` and :class:`SpiceResult`.  ngspice is a
system dependency (see ``docs/setup.md``); this module never imports openEMS or
any other simulator.  All returned arrays are SI: seconds and the variable's
native unit (volts for node voltages, amperes for branch currents).

ASCII raw format (``set filetype=ascii``) is used because it is trivial to
inspect and parse.  Binary raw files are detected and rejected with a clear
message rather than guessed at.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from openemc.config import OpenEMCConfig

_NUMBER = re.compile(r"[-+]?(?:(?:\d+\.?\d*)|(?:\.\d+))(?:[eE][-+]?\d+)?")

#: Default subprocess timeout for one ngspice deck, in seconds.
DEFAULT_TIMEOUT_S = 600.0

#: Fatal patterns that make a zero-exit-code run still unusable.
_FATAL_PATTERNS = (
    "fatal error",
    "singular matrix",
    "no such vector",
    "no such function",
    "no writable vector",
    "incomplete or empty netlist",
    "unknown subckt",
    "undefined parameter",
    "cannot compute substitute",
    "doanalyses: iteration limit reached",
)


class SpiceError(RuntimeError):
    """Base class for ngspice invocation/parsing failures."""


class NgspiceNotFoundError(SpiceError):
    """Raised when the configured ngspice executable is missing."""


class SpiceRunError(SpiceError):
    """Raised when ngspice exits unsuccessfully or produces no usable data."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        log_path: Path | None = None,
        log_tail: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.log_path = log_path
        self.log_tail = log_tail


class SpiceTimeoutError(SpiceRunError):
    """Raised when a deck exceeds its wall-clock budget."""


class RawFormatError(SpiceError):
    """Raised when an ngspice raw file cannot be parsed."""


@dataclass(frozen=True)
class RawData:
    """One parsed ngspice raw plot.

    Attributes
    ----------
    plotname:
        ngspice plot name (``Transient Analysis``, ``AC Analysis`` ...).
    flags:
        ``real`` or ``complex``.
    scale_name:
        Name of the independent variable (``time``, ``frequency`` ...).
    scale:
        Independent-variable samples (real, SI seconds or hertz).
    variables:
        Every vector in the plot, keyed by ngspice name (``v(out)``).  The
        scale vector is included under :attr:`scale_name`.
    """

    plotname: str
    flags: str
    scale_name: str
    scale: np.ndarray
    variables: Mapping[str, np.ndarray]

    @property
    def is_complex(self) -> bool:
        """True for AC/complex plots."""

        return self.flags == "complex"


def _tail(path: Path, *, lines: int = 40) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(text[-lines:])


def _header_value(header: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}\s*:\s*(.+)$", header, re.MULTILINE)
    return match.group(1).strip() if match else None


def parse_ascii_raw_text(text: str) -> RawData:
    """Parse the text of an ASCII ngspice raw file."""

    header, separator, body = text.partition("Values:")
    if not separator:
        if "\x00" in text:
            raise RawFormatError(
                "binary ngspice raw data is not supported; write ASCII raw with "
                "`set filetype=ascii`"
            )
        raise RawFormatError("not an ngspice raw file: missing 'Values:' section")

    plotname = _header_value(header, "Plotname") or ""
    flags = (_header_value(header, "Flags") or "real").lower()
    if flags not in ("real", "complex"):
        raise RawFormatError(f"unsupported raw flags {flags!r}")
    try:
        n_variables = int(_header_value(header, "No. Variables") or "0")
        n_points = int(_header_value(header, "No. Points") or "0")
    except ValueError as exc:
        raise RawFormatError("invalid No. Variables/No. Points header") from exc
    if n_variables <= 0 or n_points <= 0:
        raise RawFormatError("raw file declares no variables or no points")

    variable_match = re.search(r"^Variables:\s*$", header, re.MULTILINE)
    if variable_match is None:
        raise RawFormatError("raw file missing 'Variables:' header")
    var_lines = [
        line.strip()
        for line in header[variable_match.end() :].splitlines()
        if line.strip() and not line.lstrip().startswith("+")
    ]
    if len(var_lines) < n_variables:
        raise RawFormatError(
            f"raw file declares {n_variables} variables but lists {len(var_lines)}"
        )
    names: list[str] = []
    for line in var_lines[:n_variables]:
        parts = line.split()
        if len(parts) < 2:
            raise RawFormatError(f"malformed variable line {line!r}")
        names.append(parts[1])

    tokens = _NUMBER.findall(body)
    components = 2 if flags == "complex" else 1
    expected = n_points * (1 + n_variables * components)
    if len(tokens) != expected:
        raise RawFormatError(
            f"raw data has {len(tokens)} numeric values, expected {expected} "
            f"({n_points} points x {n_variables} variables, {flags})"
        )
    values = np.asarray(tokens, dtype=float).reshape(
        n_points, 1 + n_variables * components
    )
    # The first numeric field of each record is the point index, not a value.
    data = values[:, 1:].reshape(n_points, n_variables, components)
    if components == 2:
        complex_values = data[:, :, 0] + 1j * data[:, :, 1]
        mapping = {name: complex_values[:, index] for index, name in enumerate(names)}
        scale = np.asarray(np.real(mapping[names[0]]), dtype=float)
    else:
        real_values = data[:, :, 0]
        mapping = {name: real_values[:, index] for index, name in enumerate(names)}
        scale = np.asarray(real_values[:, 0], dtype=float)
    return RawData(
        plotname=plotname,
        flags=flags,
        scale_name=names[0],
        scale=scale,
        variables=mapping,
    )


def parse_ascii_raw(path: str | Path) -> RawData:
    """Load and parse an ASCII ngspice raw file from disk."""

    target = Path(path)
    try:
        payload = target.read_bytes()
    except OSError as exc:
        raise RawFormatError(f"cannot read raw file {target}: {exc}") from exc
    if b"\x00" in payload[:4096]:
        raise RawFormatError(
            f"{target} looks like a binary raw file; regenerate it with "
            "`set filetype=ascii` in the .control block"
        )
    return parse_ascii_raw_text(payload.decode("utf-8", errors="replace"))


def write_ascii_raw(
    path: str | Path,
    *,
    scale_name: str,
    scale: np.ndarray,
    variables: Mapping[str, np.ndarray],
    plotname: str = "Transient Analysis",
    flags: str = "real",
    title: str = "openEMC synthetic raw",
) -> Path:
    """Write a minimal ASCII ngspice raw file (used by parser tests).

    This mirrors ngspice's layout closely enough that
    :func:`parse_ascii_raw` can round-trip it.
    """

    target = Path(path)
    scale_array = np.asarray(scale, dtype=float)
    if scale_array.ndim != 1:
        raise RawFormatError("scale must be one-dimensional")
    count = scale_array.size
    names = [scale_name, *variables.keys()]
    columns: list[np.ndarray] = []
    complex_data = flags == "complex"
    for name in names:
        if name == scale_name:
            values = scale_array.astype(complex if complex_data else float)
        else:
            values = np.asarray(variables[name])
            if values.shape != scale_array.shape:
                raise RawFormatError(f"variable {name!r} does not match the scale length")
            if not complex_data:
                if np.iscomplexobj(values):
                    raise RawFormatError(f"variable {name!r} is complex but flags='real'")
                values = values.astype(float)
            else:
                values = values.astype(complex)
        columns.append(values)

    lines = [
        f"Title: {title}",
        "Date: synthetic",
        "Command: openemc.spice.runner.write_ascii_raw",
        f"Plotname: {plotname}",
        f"Flags: {flags}",
        f"No. Variables: {len(names)}",
        f"No. Points: {count}",
        "Variables:",
    ]
    for index, name in enumerate(names):
        kind = "time" if name == scale_name and not complex_data else "voltage"
        lines.append(f"\t{index}\t{name}\t{kind}")
    lines.append("Values:")
    for point in range(count):
        if complex_data:
            first = columns[0][point]
            lines.append(f" {point}\t{first.real:.15e},{first.imag:.15e}")
            for column in columns[1:]:
                value = column[point]
                lines.append(f"\t{value.real:.15e},{value.imag:.15e}")
        else:
            lines.append(f" {point}\t{columns[0][point]:.15e}")
            for column in columns[1:]:
                lines.append(f"\t{column[point]:.15e}")
        lines.append("")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


@dataclass(frozen=True)
class SpiceResult:
    """Waveforms and provenance from one ngspice batch run."""

    time_s: np.ndarray
    variables: Mapping[str, np.ndarray]
    metadata: Mapping[str, Any] = field(default_factory=dict)
    plotname: str = "Transient Analysis"
    scale_name: str = "time"
    log_path: Path | None = None
    raw_paths: tuple[Path, ...] = ()
    log_tail: str = ""
    wall_time_s: float = 0.0
    returncode: int = 0

    def vector(self, name: str) -> np.ndarray:
        """Return a vector by ngspice name (``v(probe)``) or bare node name."""

        if name in self.variables:
            return self.variables[name]
        alternative = f"v({name})"
        if alternative in self.variables:
            return self.variables[alternative]
        # Semiconductor branch currents requested as ``@d1[id]`` are written to
        # the raw file as ``i(@d1[id])``.
        if name.startswith("@"):
            current = f"i({name})"
            if current in self.variables:
                return self.variables[current]
        # ngspice lower-cases raw vector names; accept any case on input.
        folded = {key.casefold(): key for key in self.variables}
        for candidate in (name, alternative):
            actual = folded.get(candidate.casefold())
            if actual is not None:
                return self.variables[actual]
        raise KeyError(
            f"vector {name!r} not found; available: {sorted(self.variables)}"
        )

    def voltage(self, node: str) -> np.ndarray:
        """Return a node-voltage waveform in volts."""

        return self.vector(node if node.startswith("v(") else f"v({node})")

    @property
    def duration_s(self) -> float:
        """Length of the recorded time span, in seconds."""

        return float(self.time_s[-1] - self.time_s[0]) if self.time_s.size else 0.0


class Runner:
    """Invoke ngspice in batch mode and load its ASCII raw output."""

    def __init__(
        self,
        config: OpenEMCConfig | None = None,
        *,
        ngspice_bin: str | Path | None = None,
        scratch_root: str | Path | None = None,
    ) -> None:
        self.config = config or OpenEMCConfig()
        configured = ngspice_bin if ngspice_bin is not None else self.config.ngspice_bin
        self.ngspice_bin = Path(configured).expanduser() if configured is not None else None
        self.scratch_root = (
            Path(scratch_root).expanduser()
            if scratch_root is not None
            else Path(self.config.scratch_dir).expanduser()
        )

    @property
    def available(self) -> bool:
        """True when the configured ngspice executable exists and is executable."""

        return (
            self.ngspice_bin is not None
            and self.ngspice_bin.is_file()
            and bool(self.ngspice_bin.stat().st_mode & 0o111)
        )

    def run(
        self,
        deck_text: str,
        out_dir: str | Path,
        *,
        filename: str = "circuit.cir",
        raw_glob: str = "*.vraw",
        timeout_s: float | None = None,
    ) -> SpiceResult:
        """Write *deck_text*, run ngspice, and parse the raw file(s).

        Parameters
        ----------
        deck_text:
            Complete flat netlist, including any ``.control`` block that writes
            ASCII raw data.
        out_dir:
            Directory (created if needed) for the deck, log and raw files.
        filename:
            Deck filename inside *out_dir*.
        raw_glob:
            Glob matched inside *out_dir* after the run.
        timeout_s:
            Wall-clock limit in seconds; ``None`` uses
            :data:`DEFAULT_TIMEOUT_S`.

        Raises
        ------
        NgspiceNotFoundError
            If the executable is unavailable.
        SpiceTimeoutError, SpiceRunError
            On timeout, non-zero exit, fatal log text, or missing raw output.
        """

        if not self.available:
            raise NgspiceNotFoundError(
                f"ngspice executable not found or not executable: {self.ngspice_bin}. "
                "Install ngspice or set NGSPICE_BIN / OpenEMCConfig.ngspice_bin."
            )
        assert self.ngspice_bin is not None

        target = Path(out_dir).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        deck_path = target / filename
        log_path = target / f"{Path(filename).stem}.log"
        deck_path.write_text(deck_text, encoding="utf-8")

        command = [str(self.ngspice_bin), "-b", str(deck_path), "-o", str(log_path)]
        started = time.monotonic()
        try:
            completed = subprocess.run(
                command,
                cwd=target,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout_s if timeout_s is not None else DEFAULT_TIMEOUT_S,
                check=False,
                text=True,
            )
        except subprocess.TimeoutExpired as exc:
            tail = _tail(log_path)
            raise SpiceTimeoutError(
                f"ngspice exceeded the {timeout_s or DEFAULT_TIMEOUT_S:.0f} s timeout; "
                f"see {log_path}",
                log_path=log_path,
                log_tail=tail,
            ) from exc
        wall_time = time.monotonic() - started
        log_tail = _tail(log_path)
        stdout = completed.stdout or ""
        combined = f"{stdout}\n{log_tail}".lower()

        if completed.returncode != 0:
            raise SpiceRunError(
                f"ngspice exited with code {completed.returncode}; see {log_path}",
                returncode=completed.returncode,
                log_path=log_path,
                log_tail=log_tail or stdout[-4000:],
            )
        fatal = next((pattern for pattern in _FATAL_PATTERNS if pattern in combined), None)
        if fatal is not None:
            raise SpiceRunError(
                f"ngspice reported a fatal condition ({fatal!r}); see {log_path}",
                returncode=completed.returncode,
                log_path=log_path,
                log_tail=log_tail or stdout[-4000:],
            )

        raw_paths = sorted(target.glob(raw_glob))
        if not raw_paths:
            raise SpiceRunError(
                f"ngspice finished but no raw file matching {raw_glob!r} was written; "
                f"see {log_path}",
                returncode=completed.returncode,
                log_path=log_path,
                log_tail=log_tail or stdout[-4000:],
            )

        parsed: list[tuple[Path, RawData]] = []
        for raw_path in raw_paths:
            parsed.append((raw_path, parse_ascii_raw(raw_path)))
        _primary_path, primary = parsed[0]
        # Merge variables from additional raw files when they share the scale.
        variables: dict[str, np.ndarray] = dict(primary.variables)
        for other_path, other in parsed[1:]:
            if other.scale.size != primary.scale.size:
                raise SpiceRunError(
                    f"raw file {other_path} has {other.scale.size} points, expected "
                    f"{primary.scale.size}",
                    log_path=log_path,
                    log_tail=log_tail,
                )
            for name, values in other.variables.items():
                variables.setdefault(name, values)

        metadata = {
            "runner": "openemc.spice.runner",
            "command": command,
            "deck_path": str(deck_path),
            "log_path": str(log_path),
            "raw_paths": [str(path) for path, _ in parsed],
            "plotname": primary.plotname,
            "flags": primary.flags,
        }
        return SpiceResult(
            time_s=primary.scale,
            variables=variables,
            metadata=metadata,
            plotname=primary.plotname,
            scale_name=primary.scale_name,
            log_path=log_path,
            raw_paths=tuple(path for path, _ in parsed),
            log_tail=log_tail,
            wall_time_s=wall_time,
            returncode=completed.returncode,
        )

    def run_file(
        self,
        deck_path: str | Path,
        out_dir: str | Path | None = None,
        **kwargs: Any,
    ) -> SpiceResult:
        """Run an existing deck file (copied into *out_dir* when given)."""

        source = Path(deck_path)
        target = Path(out_dir) if out_dir is not None else self.scratch_root
        return self.run(source.read_text(encoding="utf-8"), target, filename=source.name, **kwargs)


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "NgspiceNotFoundError",
    "RawData",
    "RawFormatError",
    "Runner",
    "SpiceError",
    "SpiceResult",
    "SpiceRunError",
    "SpiceTimeoutError",
    "parse_ascii_raw",
    "parse_ascii_raw_text",
    "write_ascii_raw",
]
