#!/usr/bin/env bash
# Fetch open-source test assets:
#   1. Official ODB++ v8.1 sample archive from odbplusplus.com
#   2. (optional) agni-samples repo with openly-licensed real-board ODB++ jobs
# Files land in ./downloads/ (gitignored).
set -euo pipefail

mkdir -p downloads
cd "$(dirname "$0")/.."

echo "==> Downloading official ODB++ sample (rigid-flex example)"
# URL mirrors the example referenced from https://odbplusplus.com/design/our-resources/
wget -nc -P downloads \
    "https://odbplusplus.com/wp-content/resource-docs/designodb_rigidflex.tgz" || \
    echo "WARNING: download failed - grab the sample manually from odbplusplus.com"

echo "==> Optional: real boards (HackRF, Cynthion, Glasgow... as ODB++/KiCad, open licenses)"
echo "    clone https://github.com/panyam/agni-samples if wanted (not cloned by default)"

echo "==> Done: $(ls -la downloads 2>/dev/null | tail -n +2 || echo '(empty)')"
