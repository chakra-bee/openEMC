"""Full-wave (openEMS/CSXCAD) subpackage.

This is the only package allowed to know about CSXCAD/openEMS.  The project
virtualenv does not contain the bindings: :class:`openemc.em.runner.Runner`
generates a self-contained script and executes it with
``<openems_dir>/venv/bin/python``.

Typical use::

    from openemc.odb import load
    from openemc.board import stackup_from_board, regions_from_points
    from openemc.em import Runner, RunOptions, ports_from_regions

    board = load("board.zip")
    stackup, _notes = stackup_from_board(board)
    regions = regions_from_points(board, [(5, -10), (50, -40)], stackup=stackup)
    ports = ports_from_regions(board, stackup, regions)
    result = Runner().run(board, stackup, ports, RunOptions(cell_size_mm=1.5))
"""

from .csx import (
    DEFAULT_CELL_SIZE_MM,
    DEFAULT_PADDING_MM,
    CsxSpec,
    SimBounds,
    build_csx,
    csx_spec,
)
from .excitation import (
    Waveform,
    derivative_gaussian,
    gaussian_pulse,
    iec_esd_pulse,
)
from .mesh import MeshOptions, MeshPlan, MeshStats, apply_mesh, mesh_for, stability_timestep_s
from .ports import (
    Patch,
    Port,
    ports_from_differential_pairs,
    ports_from_points,
    ports_from_regions,
)
from .results import EmResult, PortResult
from .runner import (
    EmRunnerError,
    GeneratedRun,
    Runner,
    RunOptions,
    render_runner_script,
)

__all__ = [
    "DEFAULT_CELL_SIZE_MM",
    "DEFAULT_PADDING_MM",
    "CsxSpec",
    "EmResult",
    "EmRunnerError",
    "GeneratedRun",
    "MeshOptions",
    "MeshPlan",
    "MeshStats",
    "Patch",
    "Port",
    "PortResult",
    "RunOptions",
    "Runner",
    "SimBounds",
    "Waveform",
    "apply_mesh",
    "build_csx",
    "csx_spec",
    "derivative_gaussian",
    "gaussian_pulse",
    "iec_esd_pulse",
    "mesh_for",
    "ports_from_differential_pairs",
    "ports_from_points",
    "ports_from_regions",
    "render_runner_script",
    "stability_timestep_s",
]
