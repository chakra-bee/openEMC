# openEMC — Setup (Linux / Ubuntu)

## 1. System packages (apt)

```bash
sudo apt-get update
sudo apt-get install -y ngspice kicad build-essential cmake python3-venv
```

- `ngspice` — transient circuit simulator (verify `ngspice --version`; the
  `Efref` frequency-table element is used in M2 — check the manual page `efref`).
- `kicad` (9+) — test-board authoring and `kicad-cli pcb export odb`.

## 2. openEMS (build from source)

openEMS is not packaged for current Ubuntu releases; the documented route is:

```bash
bash scripts/install_openems.sh          # builds into ~/opt/openEMS (~15–30 min)
export PATH="$HOME/opt/openEMS/bin:$PATH"  # add to ~/.bashrc
```

The script installs the required dev libraries (hdf5, vtk, qt5, boost, cgal…)
itself. If you prefer to inspect first, see
<https://docs.openems.de/en/stable/install/clone-build-install.html>.

## 3. Python environment

```bash
python3 -m venv venv
venv/bin/pip install -e .[dev]
```

Runtime Python deps (installed automatically): numpy, scipy, scikit-rf,
pyvista, pyqtgraph, matplotlib.

## 4. Verify

```bash
bash scripts/check_env.sh
```

## 5. Test assets (optional but recommended)

```bash
bash scripts/fetch_sample_odbpp.sh   # official ODB++ v8.1 sample -> downloads/
bash scripts/fetch_realboards.sh     # HackRF One ODB++ -> external/agni-samples/
```

Downloads are gitignored (ODB++ sample redistribution is restricted).
