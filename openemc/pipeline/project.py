"""On-disk project layout for openEMC.

A project is a plain directory (conventionally named ``.openemc``) with three
sibling folders::

    <root>/
      scenarios/        # named Scenario JSON files
      runs/             # one RunResult directory per run
      cache/            # imported-board / stage caches (orchestrator-owned)

The helpers here are intentionally tiny: they only know paths and how to save
or load a scenario.  Simulation artefacts are written by
:class:`openemc.pipeline.orchestrator.RunResult`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from openemc.pipeline.scenario import Scenario

#: Conventional project directory name.
PROJECT_DIR_NAME = ".openemc"

#: Sub-directory names inside a project root.
SCENARIOS_DIR = "scenarios"
RUNS_DIR = "runs"
CACHE_DIR = "cache"

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(name: str) -> str:
    """Return a filesystem-safe slug for a scenario/run name."""

    cleaned = _SAFE_NAME.sub("-", name.strip()).strip("-.")
    return cleaned or "scenario"


@dataclass(frozen=True)
class Project:
    """Paths and helpers for one openEMC project directory.

    Parameters
    ----------
    root:
        Project directory.  It does not need to exist until :meth:`ensure` is
        called (or a save happens).
    """

    root: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser())

    # -- constructors ----------------------------------------------------
    @classmethod
    def open(cls, root: str | Path | None = None) -> Project:
        """Open a project at *root* or the conventional ``./.openemc``."""

        path = Path(root) if root is not None else Path.cwd() / PROJECT_DIR_NAME
        return cls(root=path)

    @classmethod
    def discover(cls, start: str | Path | None = None) -> Project:
        """Find the nearest ``.openemc`` directory at/above *start*.

        Falls back to creating a :class:`Project` for ``start/.openemc`` when no
        existing project directory is found.
        """

        current = Path(start) if start is not None else Path.cwd()
        current = current.expanduser().resolve()
        for candidate in (current, *current.parents):
            project_root = candidate / PROJECT_DIR_NAME
            if project_root.is_dir():
                return cls(root=project_root)
        return cls(root=current / PROJECT_DIR_NAME)

    # -- layout ----------------------------------------------------------
    @property
    def scenarios_dir(self) -> Path:
        """Directory holding scenario JSON files."""

        return self.root / SCENARIOS_DIR

    @property
    def runs_dir(self) -> Path:
        """Directory holding one result directory per run."""

        return self.root / RUNS_DIR

    @property
    def cache_dir(self) -> Path:
        """Directory for imported-board / stage caches."""

        return self.root / CACHE_DIR

    def ensure(self) -> Project:
        """Create the project layout; returns ``self`` for chaining."""

        for directory in (self.root, self.scenarios_dir, self.runs_dir, self.cache_dir):
            directory.mkdir(parents=True, exist_ok=True)
        return self

    # -- scenarios -------------------------------------------------------
    def scenario_path(self, name: str) -> Path:
        """Return the JSON path used for a scenario called *name*."""

        return self.scenarios_dir / f"{_slug(name)}.json"

    def save_scenario(self, scenario: Scenario, name: str | None = None) -> Path:
        """Write *scenario* under ``scenarios/`` and return the file path."""

        self.ensure()
        target = self.scenario_path(name or scenario.name)
        return scenario.save(target)

    def load_scenario(self, name_or_path: str | Path) -> Scenario:
        """Load a scenario by name (from ``scenarios/``) or by explicit path."""

        candidate = Path(name_or_path).expanduser()
        if candidate.is_file():
            return Scenario.load(candidate)
        by_name = self.scenario_path(str(name_or_path))
        if by_name.is_file():
            return Scenario.load(by_name)
        raise FileNotFoundError(f"no scenario {name_or_path!r} in {self.scenarios_dir}")

    def list_scenarios(self) -> list[Path]:
        """Return the scenario JSON files currently stored, sorted by name."""

        if not self.scenarios_dir.is_dir():
            return []
        return sorted(self.scenarios_dir.glob("*.json"))

    # -- runs ------------------------------------------------------------
    def run_dir(self, name: str) -> Path:
        """Return (and create) a run output directory for *name*."""

        target = self.runs_dir / _slug(name)
        target.mkdir(parents=True, exist_ok=True)
        return target


__all__ = [
    "CACHE_DIR",
    "PROJECT_DIR_NAME",
    "RUNS_DIR",
    "SCENARIOS_DIR",
    "Project",
]
