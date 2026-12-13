"""Central filesystem/path configuration for openEMC.

Only this module knows about environment variables and default install
locations.  All other packages receive an :class:`OpenEMCConfig` (or a path
from one) instead of hard-coding absolute paths.

Configuration precedence, lowest to highest:

1. Built-in defaults (``~/opt/openEMS``, ``shutil.which("ngspice")``, a scratch
   directory under the system temp dir).
2. Values read from TOML by :meth:`OpenEMCConfig.load`.

The TOML file may use top-level keys or a ``[paths]``/``[units]`` section::

    openems_dir = "/opt/openEMS"
    ngspice_bin = "/usr/bin/ngspice"
    scratch_dir = "/tmp/openemc"

    [units]
    length = "mm"
    time = "ps"
"""

from __future__ import annotations

import os
import shutil
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

#: Environment variable overriding the openEMS installation directory.
ENV_OPENEMS_DIR = "OPENEMS_DIR"

#: Environment variable overriding the Python interpreter that can import
#: ``openEMS``/``CSXCAD`` (normally ``<openems_dir>/venv/bin/python``).
ENV_OPENEMS_PYTHON = "OPENEMS_PYTHON"

#: Environment variable overriding the ngspice executable.
ENV_NGSPICE_BIN = "NGSPICE_BIN"

#: Environment variable overriding the scratch directory.
ENV_SCRATCH_DIR = "OPENEMC_SCRATCH"

#: Environment variable pointing at an explicit TOML configuration file.
ENV_CONFIG = "OPENEMC_CONFIG"


def default_openems_dir() -> Path:
    """Return ``$OPENEMS_DIR`` or ``~/opt/openEMS``."""

    value = os.environ.get(ENV_OPENEMS_DIR)
    return Path(value).expanduser() if value else Path.home() / "opt" / "openEMS"


def default_openems_python(openems_dir: Path | None = None) -> Path:
    """Return the interpreter expected to import ``openEMS``/``CSXCAD``.

    Resolution order: ``$OPENEMS_PYTHON``, then
    ``<openems_dir>/venv/bin/python``.  The returned path is **not** checked
    for existence here; :meth:`OpenEMCConfig.resolved_openems_python` does not
    check either, and callers report a missing interpreter with context.
    """

    value = os.environ.get(ENV_OPENEMS_PYTHON)
    if value:
        return Path(value).expanduser()
    return (openems_dir or default_openems_dir()) / "venv" / "bin" / "python"


def default_ngspice_bin() -> Path | None:
    """Return ``$NGSPICE_BIN``/``$NGSPICE`` or the first ``ngspice`` on ``PATH``."""

    value = os.environ.get(ENV_NGSPICE_BIN) or os.environ.get("NGSPICE")
    if value:
        return Path(value).expanduser()
    found = shutil.which("ngspice")
    return Path(found) if found else None


def default_scratch_dir() -> Path:
    """Return ``$OPENEMC_SCRATCH`` or ``<system-temp>/openemc``."""

    value = os.environ.get(ENV_SCRATCH_DIR)
    return Path(value).expanduser() if value else Path(tempfile.gettempdir()) / "openemc"


def default_config_path() -> Path:
    """Return ``$OPENEMC_CONFIG`` or ``$XDG_CONFIG_HOME/openemc/config.toml``."""

    value = os.environ.get(ENV_CONFIG)
    if value:
        return Path(value).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "openemc" / "config.toml"


@dataclass(frozen=True)
class OpenEMCConfig:
    """File-system locations and display-unit policy.

    Absolute paths are intentionally not created here; callers decide when to
    materialise directories.

    Attributes
    ----------
    openems_dir:
        openEMS installation prefix (contains ``python/`` and ``bin/``).
    openems_python:
        Python interpreter that can import the ``openEMS``/``CSXCAD``
        bindings.  ``None`` falls back to ``<openems_dir>/venv/bin/python``.
    ngspice_bin:
        ngspice executable, or ``None`` when it is not installed.
    scratch_dir:
        Directory for temporary simulation files.
    length_unit, time_unit:
        Units used for *display only*; simulation boundaries stay SI/mm.
    config_path:
        TOML file this config was loaded from, if any.
    """

    openems_dir: Path = field(default_factory=default_openems_dir)
    openems_python: Path | None = field(default_factory=default_openems_python)
    ngspice_bin: Path | None = field(default_factory=default_ngspice_bin)
    scratch_dir: Path = field(default_factory=default_scratch_dir)
    length_unit: str = "mm"
    time_unit: str = "ps"
    config_path: Path | None = None

    @classmethod
    def from_env(cls) -> OpenEMCConfig:
        """Build a config from environment variables and built-in defaults."""

        return cls()

    @property
    def ngspice(self) -> Path | None:
        """Alias for :attr:`ngspice_bin`."""

        return self.ngspice_bin

    @property
    def resolved_openems_python(self) -> Path:
        """Interpreter used to run openEMS, never ``None``.

        An explicit :attr:`openems_python` wins; otherwise the conventional
        ``<openems_dir>/venv/bin/python`` is returned (without checking that
        it exists).
        """

        return self.openems_python or self.openems_dir / "venv" / "bin" / "python"

    @property
    def openems_python_dir(self) -> Path:
        """Conventional ``<openems_dir>/python`` path."""

        return self.openems_dir / "python"

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        config_path: Path | None = None,
    ) -> OpenEMCConfig:
        """Build a config from a parsed TOML mapping.

        Top-level keys win over the matching ``[paths]``/``[units]`` entries.
        """

        base = cls()
        paths = data.get("paths")
        paths = paths if isinstance(paths, Mapping) else {}
        units = data.get("units")
        units = units if isinstance(units, Mapping) else {}

        updates: dict[str, Any] = {"config_path": config_path}

        for key in ("openems_dir", "scratch_dir"):
            value = data.get(key, paths.get(key))
            if value:
                updates[key] = Path(str(value)).expanduser()

        openems_python = data.get("openems_python", paths.get("openems_python"))
        if openems_python:
            updates["openems_python"] = Path(str(openems_python)).expanduser()
        elif "openems_dir" in updates and not os.environ.get(ENV_OPENEMS_PYTHON):
            updates["openems_python"] = updates["openems_dir"] / "venv" / "bin" / "python"

        ngspice = data.get(
            "ngspice_bin",
            paths.get("ngspice_bin", data.get("ngspice", paths.get("ngspice"))),
        )
        if ngspice:
            updates["ngspice_bin"] = Path(str(ngspice)).expanduser()

        for key, section in (("length_unit", "length"), ("time_unit", "time")):
            value = data.get(key, units.get(section))
            if value:
                updates[key] = str(value)

        return replace(base, **updates)

    @classmethod
    def load(cls, path: str | Path | None = None) -> OpenEMCConfig:
        """Load configuration from *path* or the default config file.

        A missing default file is not an error: built-in defaults are returned.
        An explicitly requested file that does not exist raises
        :class:`FileNotFoundError`.
        """

        if path is not None:
            config_path = Path(path).expanduser()
            explicit = True
        else:
            config_path = default_config_path()
            explicit = False
        if not config_path.is_file():
            if explicit:
                raise FileNotFoundError(config_path)
            return cls()

        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
        return cls.from_dict(data, config_path=config_path)


def load(path: str | Path | None = None) -> OpenEMCConfig:
    """Module-level convenience wrapper for :meth:`OpenEMCConfig.load`."""

    return OpenEMCConfig.load(path)


def load_config(path: str | Path | None = None) -> OpenEMCConfig:
    """Alias for :func:`load`."""

    return load(path)


__all__ = [
    "ENV_CONFIG",
    "ENV_NGSPICE_BIN",
    "ENV_OPENEMS_DIR",
    "ENV_OPENEMS_PYTHON",
    "ENV_SCRATCH_DIR",
    "OpenEMCConfig",
    "default_config_path",
    "default_ngspice_bin",
    "default_openems_dir",
    "default_openems_python",
    "default_scratch_dir",
    "load",
    "load_config",
]
