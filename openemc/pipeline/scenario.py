"""Declarative, serializable simulation scenarios.

A :class:`Scenario` is the single source of truth handed to the orchestrator,
the CLI and the viewer.  It deliberately stores *plain data* (region
dictionaries exactly as :meth:`openemc.viewer.picking.RegionCollection.as_dicts`
produces them) so a scenario captured in the GUI round-trips through JSON
without Qt or a loaded board.

Layouts (JSON)::

    {
      "version": 1,
      "name": "esd-testboard",
      "notes": "",
      "board": "/abs/path/testboard.zip",
      "workflow": "esd_bounce",
      "regions": [{"name": "INJ1", "kind": "injection", "x": 5.0, "y": -10.0, ...}],
      "em": {"cell_size_mm": 1.5, "region_mm": [0, -50, 55, -5]},
      "spice": {}
    }

``em`` is a sparse override dictionary for
:class:`openemc.em.runner.RunOptions`: only keys present are overridden, absent
keys keep the solver defaults.  ``spice`` carries the ``esd_bounce`` gun
parameters: ``voltage_kv`` (default 4), optional ``capacitance_pf``,
``resistance_ohm`` and ``inductance_nh`` overrides, plus an optional
``components`` overlay list (M3).  A component is::

    {"refdes": "C1", "kind": "cap", "value": "100n",
     "at": "injection" | "probe", "config": "shunt" | "series", "net": "GND"}

``kind`` is ``res`` / ``cap`` / ``ind``; ``value`` uses engineering notation
(``100n``, ``4k7``, ``1n5``, ``2.2uF``, ``330R``).  Shunt elements sit across
the selected port, series elements are inserted in its signal path.  The
optional ``fit_weighted`` boolean opts into reliability-weighted vector
fitting (useful on very low-coupling boards; off by default).  Unknown keys
are ignored with a warning.  The ``signaling`` workflow leaves ``spice``
unused.

Coordinates are millimetres, times seconds, frequencies hertz (see the EM
options documentation for the individual keys).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

#: Scenario schema version written by :meth:`Scenario.to_dict`.
SCENARIO_VERSION = 1

#: Supported end-to-end workflows.
WORKFLOWS = ("esd_bounce", "signaling", "multi_probe")

Workflow = Literal["esd_bounce", "signaling", "multi_probe"]

#: JSON file suffix used by :meth:`Scenario.save`.
SCENARIO_SUFFIX = ".json"


def _json_default(value: Any) -> Any:
    """Fallback JSON encoder for NumPy scalars/arrays (without importing NumPy)."""

    item = getattr(value, "item", None)
    if callable(item):
        try:
            return item()
        except (TypeError, ValueError):
            pass
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        return tolist()
    raise TypeError(f"object of type {type(value).__name__} is not JSON serializable")


def _find_repo_root(start: Path) -> Path | None:
    """Return the nearest ancestor of *start* containing pyproject.toml or .git."""

    for candidate in (start, *start.parents):
        if (candidate / "pyproject.toml").is_file() or (candidate / ".git").exists():
            return candidate
    return None


@dataclass(frozen=True)
class Scenario:
    """One end-to-end simulation request.

    Attributes
    ----------
    board:
        Path to an ODB++ archive or extracted directory.  Relative paths are
        resolved robustly by :meth:`resolved_board` (working directory, then
        the scenario file's directory, its parent, and finally the repository
        root discovered above the scenario file).
    regions:
        Region dictionaries produced by the viewer (``name``, ``kind``,
        ``x``, ``y`` in mm plus optional layer/net/radius/... metadata).
    probes:
        Additional probe-region dictionaries for the ``multi_probe`` workflow.
        They are appended to :attr:`regions` when ports are derived, so a
        multi-observation scenario can keep its strike in ``regions`` and list
        many observations here.
    differential_pairs:
        Same-layer pad pairs turned into horizontal differential ports for the
        ``multi_probe`` workflow.  Each entry is a mapping with ``name``,
        optional ``kind`` (default ``probe``), optional ``layer`` and two
        endpoints (``a``/``b`` or ``pins``); see
        :func:`openemc.em.ports.ports_from_differential_pairs`.
    workflow:
        ``"esd_bounce"`` (M1/M2: source/probe transient coupling),
        ``"signaling"`` (M4: driver/EMI workflow) or ``"multi_probe"`` (M3.6:
        one strike, many observations / differential pin pairs in one FDTD run).
    em:
        Sparse :class:`openemc.em.runner.RunOptions` overrides (millimetres,
        hertz, seconds where applicable).
    spice:
        Sparse ``esd_bounce``/``multi_probe`` SPICE options: gun voltage, IEC
        overrides and the optional M3 ``components`` overlay; see the module
        docstring.
    name, notes:
        Human-readable identification and free-form notes.
    """

    board: str = ""
    regions: list[dict[str, Any]] = field(default_factory=list)
    probes: list[dict[str, Any]] = field(default_factory=list)
    differential_pairs: list[dict[str, Any]] = field(default_factory=list)
    workflow: Workflow = "esd_bounce"
    em: dict[str, Any] = field(default_factory=dict)
    spice: dict[str, Any] = field(default_factory=dict)
    name: str = "scenario"
    notes: str = ""
    version: int = SCENARIO_VERSION
    #: Directory containing the scenario file, filled in by :meth:`load`.
    #: Excluded from serialization/equality; ``None`` for in-memory scenarios.
    parent: Path | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.parent is not None:
            object.__setattr__(
                self, "parent", Path(self.parent).expanduser().resolve()
            )
        if self.workflow not in WORKFLOWS:
            raise ValueError(f"workflow must be one of {WORKFLOWS}, got {self.workflow!r}")
        for label, collection in (("region", self.regions), ("probe", self.probes)):
            for index, region in enumerate(collection):
                if not isinstance(region, dict):
                    raise TypeError(
                        f"{label} {index} must be a dictionary, got {type(region).__name__}"
                    )
                if "x" not in region or "y" not in region:
                    raise ValueError(f"{label} {index} is missing required x/y coordinates")
        for index, pair in enumerate(self.differential_pairs):
            if not isinstance(pair, dict):
                raise TypeError(
                    f"differential pair {index} must be a dictionary, got "
                    f"{type(pair).__name__}"
                )

    # -- paths -----------------------------------------------------------
    def resolved_board(self, base: str | Path | None = None) -> Path:
        """Return the board path resolved against the most plausible root.

        Absolute paths (after ``~`` expansion) are returned untouched.  For a
        relative path the following candidates are tried in order and the
        first existing one wins:

        1. *base* joined with the path; *base* defaults to the current working
           directory.
        2. The scenario file's directory joined with the path.
        3. The scenario file's directory's parent joined with the path (the
           common ``<repo>/examples/<board>/scenarios`` + ``odb`` layout).
        4. The repository root joined with the path, where the repository root
           is found by walking up from the scenario file until a
           ``pyproject.toml`` or ``.git`` entry is found.

        When none of the candidates exists the scenario-directory-relative
        path is returned (or the *base*-relative path when the scenario has no
        known file location), so the caller's error message still points at
        the expected location.  Existence is not otherwise enforced here.
        """

        path = Path(self.board).expanduser()
        if path.is_absolute():
            return path
        root = Path(base).expanduser() if base is not None else Path.cwd()

        scenario_dir = self.parent
        candidates = [root / path]
        if scenario_dir is not None:
            candidates.append(scenario_dir / path)
            candidates.append(scenario_dir.parent / path)
            repo_root = _find_repo_root(scenario_dir)
            if repo_root is not None:
                candidates.append(repo_root / path)
            fallback = scenario_dir / path
        else:
            fallback = root / path

        seen: set[Path] = set()
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            if resolved.exists():
                return resolved
        return fallback.resolve()

    # -- serialization ---------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly mapping (deep-copied plain data)."""

        return {
            "version": int(self.version),
            "name": self.name,
            "notes": self.notes,
            "board": self.board,
            "workflow": self.workflow,
            "regions": json.loads(json.dumps(self.regions, default=_json_default)),
            "probes": json.loads(json.dumps(self.probes, default=_json_default)),
            "differential_pairs": json.loads(
                json.dumps(self.differential_pairs, default=_json_default)
            ),
            "em": json.loads(json.dumps(self.em, default=_json_default)),
            "spice": json.loads(json.dumps(self.spice, default=_json_default)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Scenario:
        """Build a scenario from :meth:`to_dict` output or a viewer payload.

        A viewer payload (``{"board": ..., "regions": [...]}``) is accepted:
        every absent option falls back to its default.  Unknown keys are
        ignored so newer project files stay loadable.
        """

        if not isinstance(data, dict):
            raise TypeError("scenario data must be a mapping")
        board = data.get("board") or ""
        regions = data.get("regions") or []
        probes = data.get("probes") or []
        differential_pairs = data.get("differential_pairs") or []
        if not isinstance(regions, list):
            raise TypeError("scenario regions must be a list")
        if not isinstance(probes, list):
            raise TypeError("scenario probes must be a list")
        if not isinstance(differential_pairs, list):
            raise TypeError("scenario differential_pairs must be a list")
        return cls(
            board=str(board),
            regions=[dict(region) for region in regions],
            probes=[dict(probe) for probe in probes],
            differential_pairs=[dict(pair) for pair in differential_pairs],
            workflow=str(data.get("workflow") or "esd_bounce"),  # type: ignore[arg-type]
            em=dict(data.get("em") or {}),
            spice=dict(data.get("spice") or {}),
            name=str(data.get("name") or "scenario"),
            notes=str(data.get("notes") or ""),
            version=int(data.get("version") or SCENARIO_VERSION),
        )

    def to_json(self, *, indent: int = 2) -> str:
        """Serialize to a JSON string."""

        return json.dumps(self.to_dict(), indent=indent, default=_json_default)

    @classmethod
    def from_json(cls, text: str) -> Scenario:
        """Parse a JSON string produced by :meth:`to_json`."""

        return cls.from_dict(json.loads(text))

    def save(self, path: str | Path) -> Path:
        """Write the scenario as JSON; returns the written path.

        A ``.json`` suffix is appended when the path has none.
        """

        target = Path(path).expanduser()
        if not target.suffix:
            target = target.with_suffix(SCENARIO_SUFFIX)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json() + "\n", encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> Scenario:
        """Load a scenario JSON file.

        The file's directory is remembered (as :attr:`parent`) so relative
        board paths can later be resolved robustly by :meth:`resolved_board`.
        """

        source = Path(path).expanduser()
        scenario = cls.from_json(source.read_text(encoding="utf-8"))
        return replace(scenario, parent=source.parent)

    # -- editing helpers -------------------------------------------------
    def with_updates(self, **changes: Any) -> Scenario:
        """Return a copy with dataclass fields replaced (``replace`` wrapper)."""

        return replace(self, **changes)

    def with_em(self, **overrides: Any) -> Scenario:
        """Return a copy with EM option *overrides* merged in."""

        merged = dict(self.em)
        merged.update(overrides)
        return replace(self, em=merged)

    def with_board(self, board: str | Path) -> Scenario:
        """Return a copy pointing at *board*."""

        return replace(self, board=str(board))


__all__ = [
    "SCENARIO_SUFFIX",
    "SCENARIO_VERSION",
    "WORKFLOWS",
    "Scenario",
    "Workflow",
]
