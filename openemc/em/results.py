"""Result containers for the openEMS FDTD stage.

The generated runner script writes a self-describing directory::

    em_result.npz     # one t/u/i and f/uf/if array set per port
    result.json       # scalar metadata (wall time, port peaks, bounds, ...)

:class:`EmResult` loads that layout, exposes time- and frequency-domain
accessors, computes port-to-port coupling ratios and can export a Touchstone
file.  All quantities are SI: seconds, volts, amperes, hertz, ohms.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

#: Default reference impedance used for S-parameters / Touchstone, in ohms.
DEFAULT_REFERENCE_OHM = 50.0


def _as_1d(values: Any, *, name: str) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if array.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional, got shape {array.shape}")
    return array


@dataclass(frozen=True)
class PortResult:
    """Time- and frequency-domain data recorded at one port."""

    number: int
    name: str
    kind: str
    net: str | None
    layer: str | None
    reference_ohm: float
    time_s: np.ndarray
    voltage_v: np.ndarray
    current_a: np.ndarray
    freq_hz: np.ndarray
    voltage_f: np.ndarray
    current_f: np.ndarray
    incident_f: np.ndarray | None = None
    reflected_f: np.ndarray | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "time_s", _as_1d(self.time_s, name="time_s"))
        object.__setattr__(self, "voltage_v", _as_1d(self.voltage_v, name="voltage_v"))
        object.__setattr__(self, "current_a", _as_1d(self.current_a, name="current_a"))
        object.__setattr__(self, "freq_hz", _as_1d(self.freq_hz, name="freq_hz"))
        object.__setattr__(
            self,
            "voltage_f",
            np.asarray(self.voltage_f, dtype=complex).reshape(-1),
        )
        object.__setattr__(
            self,
            "current_f",
            np.asarray(self.current_f, dtype=complex).reshape(-1),
        )
        if self.incident_f is not None:
            object.__setattr__(
                self,
                "incident_f",
                np.asarray(self.incident_f, dtype=complex).reshape(-1),
            )
        if self.reflected_f is not None:
            object.__setattr__(
                self,
                "reflected_f",
                np.asarray(self.reflected_f, dtype=complex).reshape(-1),
            )
        if not (
            self.time_s.size == self.voltage_v.size == self.current_a.size
        ):
            raise ValueError("time, voltage and current arrays must have equal length")
        if not (self.freq_hz.size == self.voltage_f.size == self.current_f.size):
            raise ValueError("frequency, voltage and current spectra must have equal length")
        for name in ("incident_f", "reflected_f"):
            values = getattr(self, name)
            if values is not None and values.size != self.freq_hz.size:
                raise ValueError(f"{name} must match freq_hz length")

    @property
    def is_source(self) -> bool:
        """True when this port was driven."""

        return self.kind == "excite"

    @property
    def peak_voltage_v(self) -> float:
        """Largest absolute port voltage in volts."""

        return float(np.max(np.abs(self.voltage_v)))

    @property
    def peak_current_a(self) -> float:
        """Largest absolute port current in amperes."""

        return float(np.max(np.abs(self.current_a)))

    @property
    def duration_s(self) -> float:
        """Recorded time span in seconds."""

        return float(self.time_s[-1] - self.time_s[0])

    def spectrum(self, *, nfft: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Return a one-sided FFT of the port voltage ``(freq_hz, amplitude)``."""

        samples = self.voltage_v.astype(float, copy=False)
        dt = float(self.time_s[1] - self.time_s[0])
        if nfft is None:
            nfft = 1 << int(np.ceil(np.log2(max(samples.size, 2))))
        spectrum = np.fft.rfft(samples, n=nfft)
        return np.fft.rfftfreq(nfft, d=dt), spectrum

    def as_metadata(self) -> dict[str, Any]:
        """Return the scalar metadata for :attr:`result.json`."""

        return {
            "number": self.number,
            "name": self.name,
            "kind": self.kind,
            "net": self.net,
            "layer": self.layer,
            "reference_ohm": self.reference_ohm,
            "peak_voltage_v": self.peak_voltage_v,
            "peak_current_a": self.peak_current_a,
            "duration_s": self.duration_s,
            "samples": int(self.time_s.size),
            "freq_points": int(self.freq_hz.size),
        }


@dataclass(frozen=True)
class EmResult:
    """Outcome of one FDTD run (port time/frequency data + metadata)."""

    ports: tuple[PortResult, ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)
    options: Mapping[str, Any] = field(default_factory=dict)
    spec_summary: Mapping[str, Any] = field(default_factory=dict)
    mesh: Mapping[str, Any] = field(default_factory=dict)
    scratch_dir: Path | None = None
    wall_time_s: float = 0.0

    # -- port access ------------------------------------------------------
    def port(self, number: int) -> PortResult:
        """Return the port with *number* or raise :class:`KeyError`."""

        for port in self.ports:
            if port.number == number:
                return port
        raise KeyError(f"no port {number}; available: {[port.number for port in self.ports]}")

    @property
    def sources(self) -> tuple[PortResult, ...]:
        """Driven ports."""

        return tuple(port for port in self.ports if port.is_source)

    @property
    def probes(self) -> tuple[PortResult, ...]:
        """Passive probe ports."""

        return tuple(port for port in self.ports if not port.is_source)

    def _resolve(self, port: int | PortResult | None, *, default_kind: str) -> PortResult:
        if isinstance(port, PortResult):
            return port
        if port is not None:
            return self.port(port)
        candidates = self.sources if default_kind == "source" else self.probes
        if not candidates:
            candidates = self.ports
        if not candidates:
            raise ValueError("result has no ports")
        return candidates[0]

    # -- coupling ---------------------------------------------------------
    def coupling_ratio(
        self,
        probe: int | PortResult | None = None,
        source: int | PortResult | None = None,
        *,
        use: str = "time",
    ) -> float:
        """Return ``|probe| / |source|`` peak ratio.

        ``use="time"`` compares peak absolute time-domain voltages;
        ``use="freq"`` compares the largest magnitude of the total voltage
        spectra.
        """

        source_port = self._resolve(source, default_kind="source")
        probe_port = self._resolve(probe, default_kind="probe")
        if use == "time":
            denominator = source_port.peak_voltage_v
            numerator = probe_port.peak_voltage_v
        elif use == "freq":
            denominator = float(np.max(np.abs(source_port.voltage_f)))
            numerator = float(np.max(np.abs(probe_port.voltage_f)))
        else:
            raise ValueError("use must be 'time' or 'freq'")
        if denominator <= 0.0:
            raise ZeroDivisionError("source port voltage is zero; cannot compute a coupling ratio")
        return numerator / denominator

    def transfer(
        self,
        probe: int | PortResult | None = None,
        source: int | PortResult | None = None,
    ) -> np.ndarray:
        """Return ``U_probe(f) / U_incident_source(f)`` (complex, per frequency)."""

        source_port = self._resolve(source, default_kind="source")
        probe_port = self._resolve(probe, default_kind="probe")
        if source_port.incident_f is None:
            raise ValueError("source port has no incident-wave data")
        return probe_port.voltage_f / source_port.incident_f

    def s_parameters(self) -> dict[tuple[int, int], np.ndarray]:
        """Return measured S-parameters keyed by ``(output, input)``.

        M1 runs excite one port only.  The returned entries are the reflection
        at every driven port and the transmission from each driven port to all
        passive ports.  Unmeasured terms are absent (not silently zero).
        """

        measured: dict[tuple[int, int], np.ndarray] = {}
        for source in self.ports:
            if source.incident_f is None or np.max(np.abs(source.incident_f)) <= 0.0:
                continue
            j = source.number
            for output in self.ports:
                i = output.number
                if i == j:
                    if source.reflected_f is None:
                        continue
                    measured[(i, j)] = source.reflected_f / source.incident_f
                else:
                    measured[(i, j)] = output.voltage_f / source.incident_f
        return measured

    def s_ij(self, i: int, j: int) -> np.ndarray:
        """Return one measured S-parameter or raise :class:`KeyError`."""

        measured = self.s_parameters()
        try:
            return measured[(i, j)]
        except KeyError as exc:
            raise KeyError(
                f"S{i}{j} was not measured; available: {sorted(measured)}"
            ) from exc

    def to_touchstone(
        self,
        path: str | Path,
        *,
        reference_ohm: float = DEFAULT_REFERENCE_OHM,
        comment: str | None = None,
    ) -> Path:
        """Write the measured S-parameters as a Touchstone file.

        The file is a full ``N``-port Touchstone v1 network.  Terms that were
        not measured (all columns except the driven ports) are written as
        zero and flagged in the comment header; M1 data is single-excitation.
        """

        measured = self.s_parameters()
        if not measured:
            raise ValueError("no S-parameter data available (no driven port)")
        try:
            import skrf
        except ImportError as exc:  # pragma: no cover - dependency is in pyproject
            raise ImportError("scikit-rf is required for Touchstone export") from exc

        ports = sorted(self.ports, key=lambda port: port.number)
        freq = ports[0].freq_hz
        count = len(ports)
        s = np.zeros((len(freq), count, count), dtype=complex)
        for (i, j), values in measured.items():
            s[:, i - 1, j - 1] = values
        network = skrf.Network(
            frequency=skrf.Frequency.from_f(freq, unit="hz"),
            s=s,
            z0=reference_ohm,
        )
        header = comment or (
            "openEMC M1 single-excitation FDTD result; unmeasured S columns are zero"
        )
        network.comments = header
        target = Path(path)
        if target.suffix.lower() not in (".s1p", ".s2p", ".s3p", ".s4p") and not target.suffix:
            target = target.with_suffix(f".s{count}p")
        network.write_touchstone(str(target))
        return target

    # -- persistence ------------------------------------------------------
    def save(self, directory: str | Path) -> Path:
        """Save the result in the runner's directory layout; return the directory."""

        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        arrays: dict[str, np.ndarray] = {}
        for port in self.ports:
            prefix = f"port{port.number}"
            arrays[f"{prefix}_t"] = port.time_s
            arrays[f"{prefix}_u"] = port.voltage_v
            arrays[f"{prefix}_i"] = port.current_a
            arrays[f"{prefix}_f"] = port.freq_hz
            arrays[f"{prefix}_uf"] = port.voltage_f
            arrays[f"{prefix}_if"] = port.current_f
            if port.incident_f is not None:
                arrays[f"{prefix}_uf_inc"] = port.incident_f
            if port.reflected_f is not None:
                arrays[f"{prefix}_uf_ref"] = port.reflected_f
        np.savez_compressed(target / "em_result.npz", **arrays)
        document = {
            "wall_time_s": self.wall_time_s,
            "ports": [port.as_metadata() for port in self.ports],
            "metadata": _jsonable(self.metadata),
            "options": _jsonable(self.options),
            "spec": _jsonable(self.spec_summary),
            "mesh": _jsonable(self.mesh),
        }
        (target / "result.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, directory: str | Path) -> EmResult:
        """Load a result directory written by the runner or by :meth:`save`."""

        root = Path(directory)
        npz_path = root / "em_result.npz"
        json_path = root / "result.json"
        if not npz_path.is_file() or not json_path.is_file():
            raise FileNotFoundError(
                f"{root} does not contain em_result.npz and result.json"
            )
        document = json.loads(json_path.read_text(encoding="utf-8"))
        with np.load(npz_path, allow_pickle=False) as data:
            containers = {name: data[name] for name in data.files}
        ports: list[PortResult] = []
        for entry in document.get("ports", []):
            number = int(entry["number"])
            prefix = f"port{number}"
            ports.append(
                PortResult(
                    number=number,
                    name=str(entry.get("name", f"P{number}")),
                    kind=str(entry.get("kind", "probe")),
                    net=entry.get("net"),
                    layer=entry.get("layer"),
                    reference_ohm=float(entry.get("reference_ohm", DEFAULT_REFERENCE_OHM)),
                    time_s=containers[f"{prefix}_t"],
                    voltage_v=containers[f"{prefix}_u"],
                    current_a=containers[f"{prefix}_i"],
                    freq_hz=containers[f"{prefix}_f"],
                    voltage_f=containers[f"{prefix}_uf"],
                    current_f=containers[f"{prefix}_if"],
                    incident_f=containers.get(f"{prefix}_uf_inc"),
                    reflected_f=containers.get(f"{prefix}_uf_ref"),
                )
            )
        ports.sort(key=lambda port: port.number)
        return cls(
            ports=tuple(ports),
            metadata=document.get("metadata", {}),
            options=document.get("options", {}),
            spec_summary=document.get("spec", {}),
            mesh=document.get("mesh", {}),
            scratch_dir=root,
            wall_time_s=float(document.get("wall_time_s", 0.0)),
        )

    def summary(self) -> dict[str, Any]:
        """Return a compact summary suitable for logs and reports."""

        return {
            "wall_time_s": self.wall_time_s,
            "ports": [
                {
                    "number": port.number,
                    "name": port.name,
                    "kind": port.kind,
                    "net": port.net,
                    "peak_voltage_v": port.peak_voltage_v,
                    "peak_current_a": port.peak_current_a,
                    "duration_s": port.duration_s,
                }
                for port in self.ports
            ],
            "coupling_ratios": {
                f"{probe.number}<-{source.number}": self.coupling_ratio(probe, source)
                for source in self.sources
                for probe in self.probes
            },
        }


def _jsonable(value: Any) -> Any:
    """Best-effort conversion of numpy scalars/arrays to JSON-friendly values."""

    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


__all__ = [
    "DEFAULT_REFERENCE_OHM",
    "EmResult",
    "PortResult",
]
