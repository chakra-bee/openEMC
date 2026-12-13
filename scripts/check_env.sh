#!/usr/bin/env bash
# Verify the openEMC toolchain is present and print versions.
# Exits non-zero listing anything missing.
set -uo pipefail

fail=0
check() { # name, command
    if command -v "$2" >/dev/null 2>&1; then
        printf '  [ok]   %-14s %s\n' "$1" "$("$2" --version 2>&1 | head -1)"
    else
        printf '  [MISS] %-14s not found (%s)\n' "$1" "$3"
        fail=1
    fi
}

echo "== System tools =="
check ngspice   ngspice    "apt install ngspice"
check kicad-cli kicad-cli  "apt install kicad (9+ provides ODB++ export)"
check git       git        "apt install git"
check cmake     cmake      "apt install cmake"

echo "== openEMS =="
OPENEMS_BIN="${OPENEMS_DIR:-$HOME/opt/openEMS}/bin/openEMS"
if [ -x "$OPENEMS_BIN" ]; then
    printf '  [ok]   openEMS        %s\n' "$("$OPENEMS_BIN" 2>&1 | head -1)"
else
    printf '  [MISS] openEMS        run scripts/install_openems.sh\n'
    fail=1
fi

echo "== Python (project venv) =="
PY=venv/bin/python
if [ -x "$PY" ]; then
    "$PY" - <<'EOF' || fail=1
mods = ["numpy", "scipy", "skrf", "pyvista", "pyqtgraph", "matplotlib"]
missing = []
for m in mods:
    try:
        mod = __import__(m)
        print(f"  [ok]   {m:<14} {getattr(mod, '__version__', '?')}")
    except ImportError:
        missing.append(m)
        print(f"  [MISS] {m}")
if missing:
    raise SystemExit(1)
EOF
else
    printf '  [MISS] venv           run: python3 -m venv venv && venv/bin/pip install -e .[dev]\n'
    fail=1
fi

exit $fail
