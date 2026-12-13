# openEMC

openEMC cross-simulates ESD and EMC on printed circuit boards: load an ODB++
board, pick injection and observation regions in a 3D view, and simulate with
openEMS (FDTD, full-wave board coupling) and ngspice (transient circuit).

**Status:** M0–M2 working: ODB++ ingest, 3D viewer with click picking, the ESD ground-bounce chain (openEMS → ngspice), live progress bar. In progress: component-value overlay, real-board (HackRF) support.

## Setup (Linux/Ubuntu, Python ≥ 3.12)

```bash
sudo apt-get update
sudo apt-get install -y ngspice kicad build-essential cmake python3-venv   # kicad: export only
bash scripts/install_openems.sh             # build openEMS into ~/opt/openEMS, 15-30 min
export PATH="$HOME/opt/openEMS/bin:$PATH"   # add to ~/.bashrc
```

```bash
python3 -m venv venv
venv/bin/pip install -e '.[dev]'
bash scripts/check_env.sh                   # verify the toolchain
```

## Run

The zips under `examples/testboard/odb/` are gitignored exports; regenerate with
`kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb -o examples/testboard/odb/testboard.zip`
(`testboard_iso`, `testboard_moat` likewise).

Viewer: click injection and probe, press Run; live status-bar progress, bounce
waveform in the Waveforms tab.

```bash
venv/bin/openemc-viewer examples/testboard/odb/testboard.zip
```

Headless scenario: import, FDTD both directions, vector fit, ngspice ESD gun.

```bash
venv/bin/openemc-run examples/testboard/scenarios/control_plane.json
venv/bin/openemc-run examples/testboard/scenarios/control_isolated.json
venv/bin/openemc-run examples/testboard/scenarios/control_moat.json
```

First-pulse bounce (4 kV gun): `control_plane` -0.164 V on the solid B.Cu plane,
`control_isolated` -0.061 V on the netless F.Cu island, `control_moat` -0.017 V
on the same island over a 14 mm plane opening (`control_moat_plane` repeats
`control_plane` on the moat board, return-path check).

```bash
venv/bin/openemc-import examples/testboard/odb/testboard.zip   # --json: machine-readable
```

### Real boards

`bash scripts/fetch_realboards.sh` fetches the openly licensed HackRF One
ODB++ job into gitignored `external/agni-samples/` (pinned SHA-256, idempotent).
Then run the real-board scenario:

```bash
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd.json
```

## Repo layout

```
openemc/
  odb/         ODB++ ingest          board/      board model, stackup, snapping
  em/          openEMS FDTD          spice/      ngspice subcircuits, ESD source
  analysis/    S-params, metrics     pipeline/   scenarios, orchestration, cache
  viewer/      PyVista/Qt viewer     cli.py      openemc-* entry points
tests/  examples/  scripts/  docs/   # pytest · boards/scenarios · helpers · docs
```

## Docs

- `docs/INITIAL_PLAN.md` — goals, decisions, M0–M4 roadmap.
- `docs/architecture.md` — module boundaries and data flow.
- `docs/setup.md` — full Linux setup and test assets.
- `docs/licensing.md` — MIT/GPL boundary analysis.

## License

MIT — see [LICENSE](LICENSE); third-party notices in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). GPL simulators (notably openEMS)
are never imported in-process: openEMC runs them as separate subprocesses, so they
remain independent programs under their own licenses.

## Testing

```bash
venv/bin/python -m pytest -q
```
