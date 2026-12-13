"""Minimal configuration loading: environment defaults and optional TOML."""

from __future__ import annotations

from pathlib import Path

import pytest

from openemc.config import (
    OpenEMCConfig,
    default_ngspice_bin,
    default_openems_dir,
    default_scratch_dir,
    load,
)


def test_environment_overrides_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENEMS_DIR", str(tmp_path / "openEMS"))
    monkeypatch.setenv("OPENEMC_SCRATCH", str(tmp_path / "scratch"))
    monkeypatch.setenv("NGSPICE_BIN", str(tmp_path / "ngspice"))

    assert default_openems_dir() == tmp_path / "openEMS"
    assert default_scratch_dir() == tmp_path / "scratch"
    assert default_ngspice_bin() == tmp_path / "ngspice"

    config = OpenEMCConfig()
    assert config.openems_dir == tmp_path / "openEMS"
    assert config.scratch_dir == tmp_path / "scratch"
    assert config.ngspice_bin == tmp_path / "ngspice"
    assert config.ngspice == config.ngspice_bin
    assert config.openems_python_dir == tmp_path / "openEMS" / "python"


def test_missing_default_config_returns_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENEMC_CONFIG", str(tmp_path / "does-not-exist.toml"))
    config = OpenEMCConfig.load()
    assert isinstance(config, OpenEMCConfig)
    assert config.length_unit == "mm"
    assert config.time_unit == "ps"


def test_explicit_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        OpenEMCConfig.load(tmp_path / "missing.toml")


def test_toml_paths_and_units(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        """
openems_dir = "~/opt/custom-openEMS"
scratch_dir = "/tmp/openemc-test"

[paths]
ngspice_bin = "/usr/local/bin/ngspice"

[units]
length = "mm"
time = "ns"
""",
        encoding="utf-8",
    )

    config = load(config_file)
    assert config.openems_dir == Path("~/opt/custom-openEMS").expanduser()
    assert config.ngspice_bin == Path("/usr/local/bin/ngspice")
    assert config.scratch_dir == Path("/tmp/openemc-test")
    assert config.time_unit == "ns"
    assert config.config_path == config_file
