"""Guard the process boundary that keeps openEMC's MIT license viable.

openEMC is MIT-licensed (see ``docs/licensing.md``): openEMS
(GPL-3.0-or-later) and CSXCAD (LGPL-3.0-or-later) are separate programs that
openEMC runs as subprocesses. Importing either one into the openEMC interpreter
— or ``ctypes``-loading its shared library — would make the distributed
program a combined work with GPL/LGPL code and break the MIT-only claim
(``docs/licensing.md`` §2.4 and §7.2 rule 1).

This test AST-scans every ``openemc/**/*.py`` file and asserts that no
Import/ImportFrom node names openEMS or CSXCAD. The ``from CSXCAD import ...``
/ ``from openEMS import ...`` lines inside ``openemc/em/runner.py`` live in the
``_SCRIPT_TEMPLATE`` string: they are generated *text* executed later in the
openEMS virtualenv's own interpreter, so they produce no AST Import nodes here.
That is exactly the distinction this test protects.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPO_ROOT / "openemc"
BANNED_MODULES = {"openems", "csxcad"}
BANNED_LIBRARIES = ("libopenEMS", "libCSXCAD")


def _python_sources() -> list[Path]:
    return sorted(PACKAGE_ROOT.rglob("*.py"))


def test_package_has_sources() -> None:
    # Guard against a vacuous scan (e.g. wrong path after a refactor).
    assert _python_sources()


def test_no_in_process_openems_or_csxcad_imports() -> None:
    violations: list[str] = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                if module.split(".")[0].lower() in BANNED_MODULES:
                    rel = path.relative_to(REPO_ROOT)
                    violations.append(f"{rel}:{node.lineno} imports {module}")
    assert not violations, (
        "openEMS/CSXCAD must stay across the subprocess boundary (MIT viability, "
        "docs/licensing.md §2.4):\n" + "\n".join(violations)
    )


def test_no_ctypes_loads_of_gpl_libraries() -> None:
    violations: list[str] = []
    for path in _python_sources():
        text = path.read_text(encoding="utf-8")
        for library in BANNED_LIBRARIES:
            if library in text:
                rel = path.relative_to(REPO_ROOT)
                violations.append(f"{rel} references {library}")
    assert not violations, (
        "openEMS/CSXCAD shared libraries must never be loaded in-process "
        "(MIT viability, docs/licensing.md §2.4):\n" + "\n".join(violations)
    )
