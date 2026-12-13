"""openEMS interpreter configuration (paths only, no bindings)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from openemc.config import (
    OpenEMCConfig,
    default_openems_python,
    load,
)


def test_env_override_selects_openems_python(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    interpreter = tmp_path / "venv" / "bin" / "python"
    monkeypatch.setenv("OPENEMS_PYTHON", str(interpreter))
    monkeypatch.delenv("OPENEMS_DIR", raising=False)

    assert default_openems_python() == interpreter
    config = OpenEMCConfig()
    assert config.openems_python == interpreter
    assert config.resolved_openems_python == interpreter


def test_resolved_python_follows_openems_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENEMS_PYTHON", raising=False)
    config = OpenEMCConfig(openems_dir=tmp_path / "openEMS", openems_python=None)
    assert config.resolved_openems_python == tmp_path / "openEMS" / "venv" / "bin" / "python"


def test_toml_openems_dir_updates_default_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENEMS_PYTHON", raising=False)
    monkeypatch.delenv("OPENEMS_DIR", raising=False)
    config_file = tmp_path / "config.toml"
    config_file.write_text('openems_dir = "/opt/custom-openEMS"\n', encoding="utf-8")

    config = load(config_file)
    assert config.openems_dir == Path("/opt/custom-openEMS")
    assert config.resolved_openems_python == Path("/opt/custom-openEMS/venv/bin/python")


def test_toml_explicit_interpreter_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENEMS_PYTHON", raising=False)
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        'openems_dir = "/opt/custom-openEMS"\nopenems_python = "/venv/bin/python3"\n',
        encoding="utf-8",
    )
    config = load(config_file)
    assert config.openems_python == Path("/venv/bin/python3")
    assert config.resolved_openems_python == Path("/venv/bin/python3")


def test_explicit_python_can_be_cleared(tmp_path: Path) -> None:
    config = OpenEMCConfig(openems_dir=tmp_path / "openEMS")
    fallback = replace(config, openems_python=None)
    assert fallback.resolved_openems_python == tmp_path / "openEMS" / "venv" / "bin" / "python"
