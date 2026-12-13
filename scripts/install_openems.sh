#!/usr/bin/env bash
# Build openEMS (+ CSXCAD, python bindings) from source into ~/opt/openEMS.
# Official documented route: https://docs.openems.de/en/stable/install/clone-build-install.html
#
# Requires sudo for apt dependencies. Run from anywhere:
#   bash scripts/install_openems.sh
#
set -euo pipefail

DEST="${1:-$HOME/opt/openEMS}"

echo "==> Installing build dependencies (needs sudo)"
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    git wget build-essential cmake pkg-config \
    libx11-dev \
    libhdf5-dev \
    libboost-all-dev libcgal-dev libtinyxml-dev \
    qtbase5-dev \
    gengetopt help2man groff pod2pdf bison flex libhpdf-dev libtool \
    libvtk9-dev libvtk9-qt-dev \
    python3-dev cython3 python3-setuptools

echo "==> Cloning openEMS-Project (recursive submodules)"
SRC="$HOME/src/openEMS-Project"
mkdir -p "$HOME/src"
if [ -d "$SRC" ]; then
    git -C "$SRC" pull --recurse-submodules
else
    git clone --recursive https://github.com/thliebig/openEMS-Project.git "$SRC"
fi

echo "==> Building + installing to $DEST (this takes a while)"
cd "$SRC"
./update_openEMS.sh "$DEST" --python

echo "==> Done. Add to your shell profile:"
echo '    export PATH="'"$DEST"'/bin:$PATH"'
echo "    (openemc/config.py expects the install dir there or in \$OPENEMS_DIR)"
