"""Argument-parsing tests for the console entry points."""

from __future__ import annotations

import pytest

from openemc.cli import main_import, main_run, main_viewer, viewer_parser


def test_viewer_parser_accepts_path() -> None:
    args = viewer_parser().parse_args(["examples/testboard/odb/testboard.zip"])
    assert args.path == "examples/testboard/odb/testboard.zip"


def test_viewer_parser_path_is_optional() -> None:
    assert viewer_parser().parse_args([]).path is None


def test_viewer_parser_rejects_unknown_option() -> None:
    with pytest.raises(SystemExit):
        viewer_parser().parse_args(["--not-an-option"])


def test_viewer_help_does_not_import_qt(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main_viewer(["--help"])
    assert excinfo.value.code == 0
    assert "openemc-viewer" in capsys.readouterr().out


def test_cli_entry_points_require_a_scenario_or_board() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main_run([])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        main_import([])
    assert excinfo.value.code == 2
