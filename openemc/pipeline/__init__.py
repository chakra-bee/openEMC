"""Orchestration subpackage: the only place that knows about every other
subpackage.  Keeps modules decoupled from each other.

Public surface::

    from openemc.pipeline import Orchestrator, Scenario, RunResult, PipelineError

    scenario = Scenario.load("scenario.json")
    result = Orchestrator().run(scenario, progress=print)
    result.save("out/")
"""

from .orchestrator import (
    CACHE_DIR_NAME,
    DEFAULT_SNAP_TOLERANCE_MM,
    STAGES,
    Orchestrator,
    PipelineError,
    ProgressCallback,
    RunResult,
)
from .project import Project
from .scenario import SCENARIO_VERSION, WORKFLOWS, Scenario

__all__ = [
    "CACHE_DIR_NAME",
    "DEFAULT_SNAP_TOLERANCE_MM",
    "SCENARIO_VERSION",
    "STAGES",
    "WORKFLOWS",
    "Orchestrator",
    "PipelineError",
    "ProgressCallback",
    "Project",
    "RunResult",
    "Scenario",
]
