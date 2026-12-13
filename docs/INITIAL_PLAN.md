# openEMC — Initial Plan

*Written at project start (Dec 2026). Captures the original intent, decisions made,
and the milestone roadmap. Architecture details live in
[`architecture.md`](architecture.md); environment setup in [`setup.md`](setup.md).*

## 1. Vision

Provide an **ODB++ PCB file** (plus optional component values) to a tool that
cross-simulates **ESD and EMC** using **SPICE and openEMS** — all built on free and
open-source software.

End goals:

1. View the PCB in a **3D CAD-like view**, select a **region** to strike with an ESD
   pulse, and observe another region to see whether it experiences **ground bounce**.
2. Drive high-speed signalling at the start of one set of traces and observe the
   simulated **EMI coupling** at an observer point.

## 2. Core technical approach — hybrid EM + circuit co-simulation

A whole-board transient FDTD run at circuit-relevant bandwidth is too slow, and pure
SPICE cannot capture board-level EM coupling. Commercial tools solve this with the
same topology we replicate with FOSS parts:

```
ODB++ ──► geometry/stackup builder ──► openEMS (FDTD full-wave, 3D)
                                             │
                                             ▼
                              S-parameters (Touchstone) / time-domain port data
                                             │
                                             ▼
                              SPICE subcircuit (Efref table or vector-fitted)
                                             │
                        ESD source (IEC 61000-4-2) or PRBS driver ──► ngspice transient
                                             │
                                             ▼
                              probe waveforms (ground bounce / EMI) + spectra
```

- **openEMS** (FDTD) captures the physical board coupling: copper polygons, planes,
  vias, SMD bodies over the dielectric stackup. Ports are placed at the user-picked
  injection and observation regions. openEMS runs the transient excitation and dumps
  port voltages/currents; it also exports Touchstone S-parameters.
- **scikit-rf** handles S-parameter math and **Vector Fitting** when a SPICE-native
  representation is needed.
- **ngspice** does the circuit-domain transient: ESD source (150 pF / 330 Ω per
  IEC 61000-4-2), user component values (resistors, decoupling), IC pin stubs, and
  the board subcircuit (bridge option A: ngspice `Efref` frequency-table element;
  option B: vector-fitted passive RLC/Cauer synthesis).
- **PyVista** renders the board in 3D and supports click-to-pick; picks snap to the
  nearest pad/pin/net to define FDTD ports.

## 3. Decisions made at project start

| Question | Decision |
|---|---|
| Sample board data | Build a synthetic barebones board first; also use the **official ODB++ v8.1 sample** from odbplusplus.com and openly-licensed real boards (agni-samples repo: HackRF One, Cynthion, Glasgow…) as needed |
| Board authoring | **KiCad 9+** (`kicad-cli pcb export odb`) — controlled exporter dialect for tests |
| 3D viewer | **PyVista desktop app** (VTK picking + pyqtgraph waveform panels in one window) |
| First end-to-end workflow | **ESD ground bounce** (signaling/EMI comes second) |
| ESD model | **IEC 61000-4-2** contact discharge (150 pF / 330 Ω, ~0.7–1 ns rise); HBM/CDM later |
| Platform | **Linux** (Ubuntu), everything native |
| Key toolchain findings | openEMS not in Ubuntu repos → build from source via `openEMS-Project` + `update_openEMS.sh --python`; ngspice 45.2 and KiCad 9.0.8 available via apt; Python ODB++ parsers exist as references (sjgallagher2/ODBplusplus-Parser GPL, Delta-Proto/delta-odbpp MIT as reference) |

## 4. Milestones

### M0 — Ingest & render *(riskiest first)*
- Parse ODB++: archive, matrix/stackup, features (lines/arcs/pads/surfaces),
  netlist, components, profile/outline.
- Build the normalized `Board` model (units in mm).
- Render copper/stackup/components in 3D in PyVista.
- Author the synthetic 2-layer KiCad test board; export via `kicad-cli`.
- **Exit criteria**: official ODB++ sample + synthetic board both render in 3D.

### M1 — Ports & first FDTD run
- Click two regions in the viewer → snap to nets/pads → openEMS FDTD ports.
- Transient run with a Gaussian pulse → time-domain voltage/current at probe.
- Touchstone export.
- **Exit criteria**: waveform of port-to-port coupling plotted in the viewer.

### M2 — ESD ground bounce end-to-end
- IEC 61000-4-2 source at the injection port (FDTD excitation and/or SPICE source).
- Board S-params → SPICE subcircuit; **verify ngspice `Efref`** behavior with our
  ngspice version (planned checkpoint; fallback: scikit-rf VectorFitting → RLC).
- **Exit criteria**: ground-bounce waveform at the observation region.

### M3 — Hybrid circuitry
- Add user component values, decoupling nets, IC pin stubs in SPICE.
- Combine extracted board model with circuit detail.
- **Exit criteria**: scenario where decoupling changes the observed bounce.

*Status (Dec 2026).* Landed: `Scenario.spice.components` overlay (shunt/series
R/C/L at the injection or probe port, values like `100n`/`4k7`), overlay-aware
deck assembly + cache key, opt-in reliability-weighted fitting with
DC/passivity checks, and a late-time fit-artifact guard that makes the printed
bounce the first-pulse value (flags unsupported excursions). **Exit check:** a
100 nF injection decap measurably changes the testboard bounce. Deferred: a
component GUI editor, net-aware placement, probe-port loading beyond the
open-circuit model.

### M3.5 — Rail disturbance under ESD *(Dec 2026)*
Rail-observation scenarios on the HackRF One repeat the 4 kV USB-shield strike
and probe the raw VBUS node (5 V), an LPC4320 VCC pin (3.3 V) and the VAA plane
(3.3 V assumed): the connector-adjacent VBUS pad sees −2.2/+5.4 V, while the
on-board rails see ~10–17 mV peak-to-peak (0.2–0.3 % of nominal). This exposed
the key modelling gap: the 2-port chain's probe is an ideal voltage-sense port,
so a linear decap overlay at the probe cannot load the rail; the bare numbers
are upper bounds. Populating the board's DNP shield-to-GND pads (100 nF) at the
*injection* port does collapse the first pulse, but its late ring is fit-flagged.
A "will it reset" verdict was deliberately not shipped; loaded-probe (Z22) or
3-port extraction is the prerequisite for quantifying rail decap.

### M3.6 — Multi-observation extraction & differential pin pairs *(Dec 2026)*
One strike now returns the response at **many** observation points in a single
FDTD run.  The EM stage defines one excitation port plus N probe ports and
records u/i at all of them; the SPICE stage fits `Z11` once and one forward
transfer (`Z21` … `ZN1`) per probe, realises them as parallel state-space blocks
in one subcircuit and runs the ESD gun once.  New horizontal **differential
pin-pair** ports sit between two pads on the same copper layer (same-layer
validation, 0.3–15 mm pad-centre distance, orientation along the dominant axis)
and measure `V(pin_a) - V(pin_b)` directly.  Scenarios opt in with
`workflow: "multi_probe"`, `probes: [...]` and `differential_pairs: [...]`;
the component overlay accepts `at_probe: <name>` for shunts at a named probe.
The reverse excitation / `Z22` is intentionally **not** run: as in the existing
2-port model the probe is an ideal voltage sense, so the loading seen by the gun
is the single fitted `Z11` and the response map is the forward transfer only.
Viewer/CLI output plots and summarises one curve/bounce per probe.

### M4 — Signaling / EMI workflow
- PRBS-style driver on one trace set → coupled EMI waveform + spectrum at the
  observer point; rise-time degradation metrics.
- **Exit criteria**: spectrum plot + metric readout for the signaling scenario.

## 5. Known risks & mitigations

1. **ODB++ dialect variance** (Altium / Cadence / KiCad exporters differ). Mitigate:
   test against KiCad exports first (controlled), then the official sample, then
   broaden; degrade gracefully with warnings, never crash.
2. **FDTD runtime vs. fidelity.** Full-board FDTD is expensive. Mitigate: mesh the
   stackup faithfully but restrict the full-wave region to the coupling volume
   between the picked ports; homogenize dielectrics; expose accuracy/runtime knobs
   in the scenario config.
3. **ngspice `Efref` convolution stability/units.** Early spike in M2; fallback is
   Vector Fitting → passive network synthesis.
4. **ODB++ licensing caveat**: ODB++ files are freely viewable/parseable, but
   redistribution of sample boards is restricted — downloads are gitignored;
   synthetic test boards are generated by us.

## 6. Licensing note

**Decision (Dec 2026): MIT.** openEMC is licensed under the MIT License (see
`LICENSE`), following the analysis in `docs/licensing.md`. Third-party notices
are in `THIRD_PARTY_NOTICES.md`. Three invariants keep MIT viable: (1) never
import `openEMS`/`CSXCAD` in-process — they stay separate subprocesses in their
own venv; (2) never copy GPL code into `openemc/`; (3) never bundle GPL binaries
(openEMS, ngspice, KiCad) into an MIT-only distribution — ship them as separate
aggregate downloads and label them. The process boundary is enforced by
`tests/test_license_boundary.py`.
