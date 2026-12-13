"""Command-line entry points for openEMC.

Only argument parsing and dispatch live here; the actual work belongs to the
viewer and (later) the pipeline.  The console scripts are declared in
``pyproject.toml``:

* ``openemc-viewer``  -> :func:`main_viewer`
* ``openemc-run``     -> :func:`main_run`
* ``openemc-import``  -> :func:`main_import`
"""

from __future__ import annotations

import argparse
import sys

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


def main_run(argv: list[str] | None = None) -> int:
    """Headless scenario runner (placeholder until the pipeline lands)."""

    del argv
    print("openemc-run: not implemented yet", file=sys.stderr)
    return 2


def main_import(argv: list[str] | None = None) -> int:
    """ODB++ import sanity checker (placeholder until the pipeline lands)."""

    del argv
    print("openemc-import: not implemented yet", file=sys.stderr)
    return 2


__all__ = [
    "main_import",
    "main_run",
    "main_viewer",
    "viewer_parser",
]
