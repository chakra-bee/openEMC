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


def test_placeholder_entry_points_exit_2(capsys) -> None:
    assert main_run([]) == 2
    assert "not implemented yet" in capsys.readouterr().err
    assert main_import([]) == 2
    assert "not implemented yet" in capsys.readouterr().err
