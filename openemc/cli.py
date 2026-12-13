"""Command-line entry points for openEMC.

Only argument parsing and dispatch live here; the actual work belongs to the
viewer and the pipeline.  The console scripts are declared in
``pyproject.toml``:

* ``openemc-viewer``  -> :func:`main_viewer`
* ``openemc-run``     -> :func:`main_run`
* ``openemc-import``  -> :func:`main_import`

Exit codes follow the usual convention: ``0`` success, ``2`` for invalid usage
or a failed import/run (the same code argparse uses for bad arguments).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

#: Version reported by ``--version`` (kept in sync with pyproject.toml).
__version__ = "0.0.1"


def viewer_parser() -> argparse.ArgumentParser:
    """Return the ``openemc-viewer`` argument parser."""

    parser = argparse.ArgumentParser(
        prog="openemc-viewer",
        description=(
            "Open-source ESD/EMC PCB cross-simulation viewer. "
            "Load an ODB++ archive or directory and pick injection/probe regions."
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        metavar="ODB++",
        help="ODB++ archive (.tgz/.zip/.tar) or extracted directory to open",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"openemc-viewer {__version__}",
    )
    return parser


def run_parser() -> argparse.ArgumentParser:
    """Return the ``openemc-run`` argument parser."""

    parser = argparse.ArgumentParser(
        prog="openemc-run",
        description=(
            "Run a declarative openEMC scenario headlessly: import the ODB++ "
            "board, build ports, run openEMS FDTD and write metrics/artifacts."
        ),
    )
    parser.add_argument(
        "scenario",
        metavar="SCENARIO.json",
        help="scenario JSON file (see openemc.pipeline.scenario.Scenario)",
    )
    parser.add_argument(
        "-o",
        "--outdir",
        metavar="DIR",
        help="output directory for artifacts (default: <scenario>_run)",
    )
    parser.add_argument(
        "--cell-size",
        type=float,
        metavar="MM",
        help="override the FDTD base cell size in millimetres",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="ignore in-memory and on-disk EM result caches",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress per-stage progress lines on stderr",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"openemc-run {__version__}",
    )
    return parser


def import_parser() -> argparse.ArgumentParser:
    """Return the ``openemc-import`` argument parser."""

    parser = argparse.ArgumentParser(
        prog="openemc-import",
        description="Import an ODB++ job and print a stackup/net/component summary.",
    )
    parser.add_argument(
        "board",
        metavar="ODB++",
        help="ODB++ archive (.tgz/.zip/.tar) or extracted directory",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="print the summary as JSON instead of text",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"openemc-import {__version__}",
    )
    return parser


def main_viewer(argv: list[str] | None = None) -> int:
    """Launch the Qt viewer, optionally opening *argv*'s ODB++ path."""

    args = viewer_parser().parse_args(argv)

    # Imported lazily so CLI parsing (and --help/--version) works without Qt.
    from PySide6 import QtWidgets

    from openemc.viewer.app import ViewerApp

    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv[:1])
    window = ViewerApp(args.path)
    window.show()
    return app.exec()


def _progress_to_stderr(stage: str, fraction: float | None, message: str) -> None:
    """Print one progress line to stderr (keeps stdout for results)."""

    marker = f"{fraction * 100:5.1f}%" if fraction is not None else "  ..."
    print(f"[{marker}] {stage}: {message}", file=sys.stderr, flush=True)


def main_run(argv: list[str] | None = None) -> int:
    """Headless scenario runner (``openemc-run``).

    Returns ``0`` on success and ``2`` on a scenario/load/run failure.
    """

    args = run_parser().parse_args(argv)

    from openemc.config import OpenEMCConfig
    from openemc.pipeline.orchestrator import Orchestrator, PipelineError
    from openemc.pipeline.scenario import Scenario

    scenario_path = Path(args.scenario).expanduser()
    try:
        scenario = Scenario.load(scenario_path)
    except (OSError, ValueError, TypeError) as exc:
        print(f"openemc-run: cannot read scenario {scenario_path}: {exc}", file=sys.stderr)
        return 2

    if args.cell_size is not None:
        scenario = scenario.with_em(cell_size_mm=args.cell_size)

    outdir = (
        Path(args.outdir).expanduser()
        if args.outdir
        else scenario_path.parent / f"{scenario_path.stem}_run"
    )
    progress = None if args.quiet else _progress_to_stderr

    try:
        orchestrator = Orchestrator(
            config=OpenEMCConfig(),
            disk_cache=not args.no_cache,
        )
        result = orchestrator.run(scenario, progress=progress, base_dir=scenario_path.parent)
        result.save(outdir)
    except PipelineError as exc:
        print(f"openemc-run: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"openemc-run: {exc}", file=sys.stderr)
        return 2

    print(f"openEMC run: {result.scenario.name} ({result.scenario.workflow})")
    print(f"board: {result.scenario.board}")
    print(f"wall time: {result.wall_time_s:.2f} s")
    print(f"metrics: {result.summary_text()}")
    print(f"artifacts: {outdir}")
    return 0


def _board_summary(board: Any, stackup: Any, notes: list[str]) -> dict[str, Any]:
    """Build the JSON-friendly import summary for one loaded board."""

    bounds = board.bounds
    return {
        "name": board.name,
        "source": board.source,
        "steps": list(board.steps),
        "bounds_mm": {
            "xmin": bounds.xmin,
            "ymin": bounds.ymin,
            "xmax": bounds.xmax,
            "ymax": bounds.ymax,
        },
        "copper_layers": list(board.copper_layers),
        "stackup": [
            {
                "name": layer.name,
                "kind": type(layer).__name__,
                "zmin_mm": layer.zmin,
                "zmax_mm": layer.zmax,
                "epsilon_r": getattr(layer, "epsilon_r", None),
                "loss_tangent": getattr(layer, "loss_tangent", None),
            }
            for layer in stackup
        ],
        "nets": [net.name for net in board.nets],
        "components": [
            {"refdes": component.refdes, "pins": len(component.pins)}
            for component in board.components
        ],
        "vias": len(board.vias),
        "warnings": list(board.warnings),
        "stackup_notes": list(notes),
    }


def _print_board_summary(summary: dict[str, Any]) -> None:
    bounds = summary["bounds_mm"]
    print(f"Board: {summary['name'] or '(unnamed)'}")
    print(f"Source: {summary['source'] or '(unknown)'}")
    print(
        "Bounds: "
        f"x [{bounds['xmin']:.3f}, {bounds['xmax']:.3f}] mm, "
        f"y [{bounds['ymin']:.3f}, {bounds['ymax']:.3f}] mm"
    )
    print(
        f"Copper layers ({len(summary['copper_layers'])}): "
        f"{', '.join(summary['copper_layers']) or '-'}"
    )
    print(f"Stackup ({len(summary['stackup'])} rows, bottom-up):")
    for layer in summary["stackup"]:
        extra = ""
        if layer.get("epsilon_r") is not None:
            extra = f" er={layer['epsilon_r']:.2f}"
            if layer.get("loss_tangent") is not None:
                extra += f" tand={layer['loss_tangent']:.3f}"
        print(
            f"  {layer['name']:<16} {layer['kind']:<16} "
            f"z [{layer['zmin_mm']:.3f}, {layer['zmax_mm']:.3f}] mm{extra}"
        )
    print(f"Nets ({len(summary['nets'])}): {', '.join(summary['nets']) or '-'}")
    components = ", ".join(f"{item['refdes']}({item['pins']})" for item in summary["components"])
    print(f"Components ({len(summary['components'])}): {components or '-'}")
    print(f"Vias: {summary['vias']}")
    warnings = summary["warnings"] + summary["stackup_notes"]
    print(f"Warnings ({len(warnings)}):")
    for warning in warnings:
        print(f"  - {warning}")


def main_import(argv: list[str] | None = None) -> int:
    """Import an ODB++ job and print a summary (``openemc-import``)."""

    args = import_parser().parse_args(argv)

    from openemc.board import stackup_from_board
    from openemc.odb import load

    path = Path(args.board).expanduser()
    try:
        board = load(path)
        stackup, notes = stackup_from_board(board)
    except Exception as exc:  # noqa: BLE001 - any import failure maps to exit 2
        print(f"openemc-import: cannot import {path}: {exc}", file=sys.stderr)
        return 2

    summary = _board_summary(board, stackup, notes)
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        _print_board_summary(summary)
    return 0


__all__ = [
    "import_parser",
    "main_import",
    "main_run",
    "main_viewer",
    "run_parser",
    "viewer_parser",
]
