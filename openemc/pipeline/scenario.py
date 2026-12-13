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
``resistance_ohm`` and ``inductance_nh`` overrides; unknown keys are ignored
with a warning.  The ``signaling`` workflow leaves ``spice`` unused.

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
WORKFLOWS = ("esd_bounce", "signaling")

Workflow = Literal["esd_bounce", "signaling"]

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


@dataclass(frozen=True)
class Scenario:
    """One end-to-end simulation request.

    Attributes
    ----------
    board:
        Path to an ODB++ archive or extracted directory.  Relative paths are
        resolved against the process working directory (or an explicit base
        passed to :meth:`resolved_board`).
    regions:
        Region dictionaries produced by the viewer (``name``, ``kind``,
        ``x``, ``y`` in mm plus optional layer/net/radius/... metadata).
    workflow:
        ``"esd_bounce"`` (M1/M2: source/probe transient coupling) or
        ``"signaling"`` (M4: driver/EMI workflow).  Only the ESD/signaling
        distinction is declared now; workflow-specific plumbing lands with M2/M4.
    em:
        Sparse :class:`openemc.em.runner.RunOptions` overrides (millimetres,
        hertz, seconds where applicable).
    spice:
        Sparse ``esd_bounce`` SPICE options (gun voltage/component overrides);
        see the module docstring for the recognised keys.
    name, notes:
        Human-readable identification and free-form notes.
    """

    board: str = ""
    regions: list[dict[str, Any]] = field(default_factory=list)
    workflow: Workflow = "esd_bounce"
    em: dict[str, Any] = field(default_factory=dict)
    spice: dict[str, Any] = field(default_factory=dict)
    name: str = "scenario"
    notes: str = ""
    version: int = SCENARIO_VERSION

    def __post_init__(self) -> None:
        if self.workflow not in WORKFLOWS:
            raise ValueError(f"workflow must be one of {WORKFLOWS}, got {self.workflow!r}")
        for index, region in enumerate(self.regions):
            if not isinstance(region, dict):
                raise TypeError(f"region {index} must be a dictionary, got {type(region).__name__}")
            if "x" not in region or "y" not in region:
                raise ValueError(f"region {index} is missing required x/y coordinates")

    # -- paths -----------------------------------------------------------
    def resolved_board(self, base: str | Path | None = None) -> Path:
        """Return the board path expanded and resolved against *base*.

        ``base`` defaults to the current working directory.  The path is not
        checked for existence here.
        """

        path = Path(self.board).expanduser()
        if path.is_absolute():
            return path
        root = Path(base) if base is not None else Path.cwd()
        return (root / path).resolve()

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
        if not isinstance(regions, list):
            raise TypeError("scenario regions must be a list")
        return cls(
            board=str(board),
            regions=[dict(region) for region in regions],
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
        """Load a scenario JSON file."""

        source = Path(path).expanduser()
        return cls.from_json(source.read_text(encoding="utf-8"))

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
