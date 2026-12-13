# openEMC

openEMC cross-simulates ESD and EMC on printed circuit boards: load an ODB++
board, pick injection and observation regions in a 3D view, and simulate with
openEMS (FDTD, full-wave board coupling) and ngspice (transient circuit).

**Status:** M0–M3 (plus M3.5 rail observation) working: ODB++ ingest, 3D viewer with click picking, the ESD ground-bounce chain (openEMS → vector fit → ngspice), component/TVS overlay, fit-artifact guard, HackRF One real-board runs including VBUS/VCC/VAA rail-disturbance probes, live progress bar. M4 signaling/EMI is planned.

## Design philosophy

**Hybrid core: FDTD for geometry, SPICE for circuits.** The board is treated as
a linear passive system. openEMS FDTD computes the physical electromagnetic
response of the copper, stackup and vias; circuit-level detail (sources, loads,
protection, nonlinear devices) lives in ngspice on top of that extracted model.
FDTD keeps geometric fidelity; SPICE keeps nonlinearity and scenario flexibility.

```
ODB++ -> openEMS FDTD -> S-parameters -> vector fit (Z11/Z21) -> ngspice
         geometry        2-port          state-space model      gun / drivers
```

The S-parameter result is vector-fitted into a state-space subcircuit with
pole-stability and input-passivity checks. EM extraction is cached: one board
model serves many circuit scenarios.

**ESD, implemented.** The source is a physical IEC 61000-4-2 contact-discharge
gun (precharged 150 pF, 330 Ω, tip inductance, switch), not a canned current
waveform, so it interacts with the board's extracted input impedance. Pins,
shields and planes can be struck. Linear R/C/L overlays attach at the injection
or probe port; `tvs` adds a single-sided nonlinear diode clamp there. Fitted
results are checked for late-time fit artifacts against the raw FDTD trace.

**ESD, intended.** Two-sided and arbitrary-pin TVS clamps, IC pin / ESD-cell
models (IBIS-style), air-discharge arcs and CDM, and connector-level geometry
fidelity.

**Calibration culture.** Synthetic null controls (netless island, plane moat)
with analytic estimates; independent cross-checks (ngspice transient vs analytic
convolution of the gun and fitted response). A number is distrusted until a null
control or independent path confirms it.

**EMC/signaling, planned (M4).** PRBS/data-pattern drivers with realistic edge
rates as SPICE sources on one trace set; coupled crosstalk/EMI observed at
another port; FFT spectra against limit lines; rise-time degradation. The same
cached board model serves both workflows. Beyond M4: n-port extraction,
differential pairs, IBIS drivers, near-field/far-field export.

**Honesty rules.** Documented limitations beat silent optimism: probe reference
planes, mesh fidelity and low-frequency FDTD noise are stated with results, and
every headline number must trace to raw simulation data.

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
