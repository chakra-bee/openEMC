# openEMC — Architecture

## Principle: deep modularity

The codebase is a set of small subpackages with **one-directional, explicit
dependencies**. Each subpackage owns its external tool; no other module may import
that tool's bindings directly.

```
                 odb/ (ingestion)          <- owns ODB++ format knowledge
                   |
                   v
                 board/ (shared model)     <- simulator-agnostic geometry/materials
                   |            |
                   v            v
       em/ (openEMS)        viewer/ (PyVista+Qt)
                   |            |
                   v            v
              spice/ (ngspice) pipeline/ (orchestrates everything)
                   |
                   v
              analysis/ (pure numerics)
```

### Dependency rules (enforced by convention, later by a lint check)

1. `board/` is the **hub**: it imports nothing above it. Everyone else may import
   `board`.
2. `em/` owns CSXCAD/openEMS. `spice/` owns ngspice. `viewer/` owns PyVista/Qt.
   They **never import each other**.
3. `pipeline/` is the **only** module allowed to import `em`, `spice`, `analysis`,
   `odb` together. The viewer talks to `pipeline` and `board`, never to `em`/`spice`
   internals.
4. `analysis/` is pure numpy/scipy/skrf — no simulator, no GUI.
5. `config.py` is the only place with filesystem/paths/env knowledge.

## Module responsibilities

| Module | Owns | Public surface |
|---|---|---|
| `openemc.odb` | ODB++ parsing | `reader.load(path) -> Board` |
| `openemc.board` | normalized board model, stackup, materials, regions | dataclasses + snapping |
| `openemc.em` | CSXCAD geometry build, mesh, ports, FDTD run | `Runner.run(scenario) -> Results` |
| `openemc.spice` | subcircuit synthesis, sources, netlist, ngspice run, component overlay, fit-artifact guard | `Runner.run(circuit) -> Waveforms`; `build_esd_deck(components=...)`; `detect_fit_artifact` |
| `openemc.analysis` | S-params, spectra, metrics, reports | pure functions |
| `openemc.viewer` | 3D view, picking, plots | Qt app (`openemc-viewer`) |
| `openemc.pipeline` | scenario model, orchestration, caching, project files | `openemc-run` |
| `openemc.cli` | argument parsing / dispatch only | console scripts |

## Data flow of a run

1. `scenario.json` (declarative) + ODB++ path + optional component values.
2. `pipeline.orchestrator` executes stages, caching stage outputs on disk
   (`.openemc/` project dir): imported board → CSX geometry → EM results →
   SPICE waveforms → analysis artifacts.
3. Re-runs skip unchanged stages (input hashes per stage).

## Unit & coordinate policy

- Millimetres everywhere, +z up through the stackup, origin = board profile origin.
- Time in seconds (SI) at sim boundaries; ps only inside config display.
