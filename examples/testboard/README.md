# Synthetic 2-layer KiCad test board

This directory is the canonical openEMC test board for M0: a deliberately
simple, ground-bounce-friendly 100 mm x 80 mm two-layer PCB that is authored
programmatically in KiCad 9 format and exported to ODB++ with `kicad-cli`.

The board is a board-only KiCad project (no schematic).  The netlist is encoded
directly in the `.kicad_pcb` file: J1/U1 pads, R1 pads, tracks, vias and the
bottom-plane zone all carry explicit net names.

## Files

| File | Purpose |
|---|---|
| `generate_board.py` | Deterministic, stdlib-only generator for both board variants |
| `testboard.kicad_pcb` | KiCad 9 PCB (version `20241229`) |
| `testboard.kicad_pro` | Minimal KiCad 9 project file (netclass defaults, board settings) |
| `testboard_iso.kicad_pcb` | Isolation-control variant: default board plus a floating, netless `F.Cu` island |
| `testboard_iso.kicad_pro` | Project file for the isolation variant |
| `scenarios/control_plane.json` | CONTROL A scenario: ESD at J1/SIG1, probe on the mid-board GND plane |
| `scenarios/control_isolated.json` | CONTROL B scenario: identical ESD, probe on the floating island |
| `odb/testboard.zip` | Regenerable ODB++ v8.1 export (gitignored) |
| `odb/testboard_iso.zip` | Regenerable ODB++ export of the isolation variant (gitignored) |
| `README.md` | This document |

## Board geometry

```
(0,0)                                                 (100,0)
  +------------------------------------------------------+
  |  R1   J1                                             |
  |  ##   ####==== SIG1 ==============================####|  U1
  |       ####==== SIG2 ==============================####|  ####
  |       ####==== SIG3 ==============================####|  ####
  |       ####==== SIG4 ==============================####|  ####
  |                                                      |
  |                 solid B.Cu GND plane                 |
  +------------------------------------------------------+
(0,80)                                              (100,80)
```

- Outline: 100.0 mm x 80.0 mm rectangle on `Edge.Cuts`.
- Four straight `F.Cu` traces, 0.2 mm wide, from x = 5.0 mm to x = 95.0 mm
  (90 mm copper length), at y = 10, 12, 14 and 16 mm.
- Nets: `SIG1`, `SIG2`, `SIG3`, `SIG4` and `GND`.  The signal nets are not
  directly connected to `GND`; the only signal-to-ground component is the
  optional termination resistor R1 on `SIG4`.
- Left end: J1, four 0.6 mm x 0.3 mm SMD launch pads on the trace endpoints.
- Right end: U1, a hand-drawn SOIC-8-like footprint.  Pads 1-4 (left row) are
  on `SIG1`-`SIG4`; pads 5-8 (right row) are on `GND`.
- R1: two-pad 0805-like termination footprint at the left end, pad 1 on `GND`,
  pad 2 on `SIG4`.  The part is optional; it gives the SPICE stage a simple
  termination entry point.
- Six GND stitching vias (0.8 mm diameter, 0.4 mm drill): four around the
  launch end at (7,6), (10,6), (7,18), (10,18), and two beside U1 at
  (98.8,10), (98.8,16).  The launch-end vias are tied together by short top-side
  GND rails; the U1 vias are tied to pads 5-8 by a short GND rail.
- Bottom `B.Cu`: one solid `GND` zone covering the whole outline, inset 0.3 mm.
  Its filled polygon is written explicitly so the board is usable without
  opening the KiCad GUI and refilling zones.

### Stackup

| Layer | Material | Thickness |
|---|---|---|
| F.Mask | solder mask | 10 µm |
| F.Cu | copper | 35 µm |
| dielectric 1 | FR-4, εr 4.5, tan δ 0.02 | 1.60 mm |
| B.Cu | copper | 35 µm |
| B.Mask | solder mask | 10 µm |

Finished board thickness in `general/thickness` is 1.69 mm (1.60 mm FR-4 core
plus two 35 µm copper foils and two 10 µm mask layers).  There is no soldermask
artwork requirement for simulation; the default KiCad mask layers are kept so
the export matches a normal fabrication stackup.

### A note on the requested trace pitch

The task brief asked for both a **0.5 mm trace-to-trace pitch** and traces at
**y = 10, 12, 14, 16 mm**.  Those are mutually inconsistent: the listed
coordinates are 2.0 mm apart.  This board honors the explicit coordinates
(2.0 mm pitch) so the traces line up with the J1 and U1 pads and the geometry is
easy to inspect.  To generate the tight-coupling variant, change

```python
TRACE_YS = (10.0, 12.0, 14.0, 16.0)
```

to

```python
TRACE_YS = (10.0, 10.5, 11.0, 11.5)
```

Everything else (pad rows, U1 pad height, U1/J1 body outlines, via positions,
and the R1 anchor) is derived from `TRACE_YS`; the left-end J1 pads are already
0.3 mm high, so they also work at 0.5 mm pitch.

## Isolation-control variant (`testboard_iso`)

`testboard_iso` exists to be a **null control** for the M2 ground-bounce chain:
the injection point and the observation point have no galvanic path between
them, so the toolchain cannot "invent" a connection and any observed voltage
must be field coupling.

The variant is the default board plus one filled graphic polygon on `F.Cu`:

- 6.0 mm x 6.0 mm, centred at ODB++ `(70, -55)` mm (KiCad y = 55), i.e. far
  from all four traces and all six stitching vias;
- a `gr_poly` with `(fill yes)` and `(stroke (width 0))`, not a footprint pad;
- **no net, no via, no netlist entry, no component**.  It is one extra
  `SurfaceFeature` on `F.CU` (34 features instead of 33).

The shape was chosen over a footprint with an unassigned pad because KiCad 9
exports an unassigned pad into net `$0 $NONE$` and emits a component (`ISO1`);
a filled graphic polygon is exported as a genuine netless surface with no
netlist point at all.  Both work with the parser, but the polygon is the cleaner
"absolutely no net" representation.

### Regenerating and exporting

```bash
venv/bin/python examples/testboard/generate_board.py
kicad-cli pcb export odb examples/testboard/testboard_iso.kicad_pcb \
    -o examples/testboard/odb/testboard_iso.zip
```

The generator writes the default board first and then the `_iso` board; the
default `testboard.kicad_pcb` / `.kicad_pro` output is byte-identical to before.
KiCad DRC on the isolation board reports 0 violations and 0 unconnected items.

### What the ODB++ export contains

- `steps/pcb/netlists/cadnet/netlist`: only `GND`, `SIG1`-`SIG4`; there is **no**
  `$NONE$` net and no netlist point for the island.
- `steps/pcb/layers/comp_+_top/components`: only `J1`, `U1`, `R1`; the island is
  not a component.
- `steps/pcb/layers/f.cu/features`: `F 34` (33 default features + one surface
  `S P 0` covering `(67,-58)`-`(73,-52)`, area 36 mm^2).
- `openemc.odb.load(...)` gives `board.copper_layer("F.CU").surfaces` with
  exactly that 36 mm^2 surface and `len(board.nets) == 5`.

### Snap and port derivation

No changes to `openemc/board/` or `openemc/em/` were needed: netless copper is
handled gracefully.

```python
from openemc.board.regions import snap_point, regions_from_points
from openemc.board.stackup import stackup_from_board
from openemc.em.ports import ports_from_regions
from openemc.odb import load

board = load("examples/testboard/odb/testboard_iso.zip")
stackup, _ = stackup_from_board(board)

snap_point(board, 70.0, -55.0)
# SnapResult(x=70, y=-55, distance=0.0, layer='F.CU', net=None,
#            kind='surface', z=None, label='area=36.000 mm^2')

region = regions_from_points(
    board, [("ISO", "observation", 70.0, -55.0)], stackup=stackup
)[0]
# Region(... layer='F.Cu', net=None, snapped=True ...)

port = ports_from_regions(board, stackup, [region])[0]
# Port(number=1, name='ISO', kind='probe',
#      start_mm=(69.5, -55.5, 1.6625), stop_mm=(70.5, -54.5, 0.0275),
#      net=None, layer='F.CU', reference_layer='B.CU', patch=None)
```

The island -> plane vertical lumped port is derived exactly like the M2 probe:
`_reference_choice` sees the `B.CU` plane under the island, so the 50 ohm port
spans the 1.6 mm dielectric with no synthetic patch.  Because the island is a
surface and not a trace, the port footprint comes from the region radius
(1.0 mm) rather than a trace width.  A pick without a `layer` filter also lands
on `F.CU`; the scenario files pin `layer` explicitly for robustness.

### Verification run (4 kV IEC 61000-4-2)

Both scenarios use the same injection region (J1/SIG1 launch pad at
`(5, -10)` mm), `cell_size_mm=1.5`, `padding_mm=5.0`, `fmax_hz=10 GHz`,
`end_time_s=5 ns`, `num_threads=4`, MUR boundaries and the same
`esd_bounce` 2-port chain as the M2 tests (forward + reverse FDTD, vector fit,
ngspice gun).  The only difference is the observation region:

| | CONTROL A `control_plane.json` | CONTROL B `control_isolated.json` |
|---|---|---|
| observation region | `B.CU` plane at `(50, -40)` | netless `F.CU` island at `(70, -55)` |
| coupling region `region_mm` | `(0, -50, 55, -5)` | `(0, -60, 75, -5)` |
| mesh (cells) | 56 x 60 x 10 = 33 600 | 69 x 67 x 10 = 46 230 |
| FDTD wall time (fwd + rev) | 12.05 s + 10.39 s = 22.45 s | 14.10 s + 14.57 s = 28.68 s |
| orchestrator wall time | 23.55 s | 29.52 s |
| FDTD probe peak (fwd) | 2.52 uV | 3.58 uV |
| SPICE bounce peak (4 kV gun) | **-0.1643 V** @ 0.443 ns | **-0.0614 V** @ 0.359 ns |
| SPICE rebound | +0.1474 V | +0.0589 V |
| bounce / gun voltage | 4.11e-5 | 1.53e-5 |
| orchestrator `coupling_ratio` (FDTD) | 1.026e-3 | 1.398e-3 |
| \|Z21\| at 50 MHz | 4.74e-2 ohm | 7.10e-3 ohm |
| \|Z22\| at 50 MHz | 1.34e4 ohm | 9.03e2 ohm |

CONTROL A reproduces the M2 reference bounce (-0.164 V peak), which validates
the variant board itself.  CONTROL B does **not** reach zero: the island still
sees -0.0614 V, 37 % of the plane bounce (6.7x lower in low-frequency
\|Z21\|).  The residual is dominated by real capacitive coupling rather than a
netlist/connectivity error, although its absolute magnitude is mesh- and
fit-sensitive (see the caveat below):

- The island is a 36 mm^2 plate 1.6 mm above a solid plane.  Its parallel-plate
  capacitance is ~0.9 pF (a few pF with fringing; the port's low-frequency Z22
  is consistent with that).  The ~0.4 ns ESD edge therefore drives it through
  the plane even though there is no copper path.
- A 1 mm^2 M2-style probe patch at the *same* location on the default board
  sees 2.67 uV in FDTD, versus 3.58 uV for the 36 mm^2 island: the island is
  simply a larger antenna, not a shielded one.
- Re-running the probe as a `B.CU` region at `(70, -55)` reproduces the island
  port voltage to every digit (3.58295596925e-6 V), because the port then uses
  the island itself as its `F.CU` reference.  The number is deterministic, not
  noise.
- The FDTD probe waveform is a smooth pulse (peak at 0.67 ns) and its
  post-pulse numerical residual is ~1e-8 V, so the 3.6 uV island pickup is
  roughly 200x above the solver floor.

**What this proves.**  The ODB++ netlist, the snap result and the derived port
prove that the island is *galvanically* isolated: it has no net, no via and no
component, and the port carries `net=None`.  The ESD spike is not conducted into
the island through board copper (the 50 ohm lumped port is the measurement
reference, not a board connection).  But a floating conductor over a solid
return plane is not an electromagnetic null: the island picks up the local plane
bounce through a few picofarads, and the broadband ESD edge keeps ~37 % of the
plane-probe peak.
"Absolutely isolated (no conductive path)" must not be read as "zero coupling".
A true near-zero EM control would need either a hole in the reference plane
under the observation conductor or a genuinely differential probe between two
isolated conductors; both are outside this variant because the default plane,
traces and components are kept identical.

**Mesh / fit caveat.**  The headline numbers use the M2-compatible 1.5 mm cell
(46 230 cells, 1.49e-13 s timestep).  A 1.0 mm diagnostic (113 176 cells,
~57 s for both FDTD directions) raised the raw FDTD island pickup from 3.58 uV
to 7.82 uV and the island bounce from -0.0614 V to -0.0761 V, so the 1.5 mm
island peak is a lower bound.  At 1.0 mm the plane-probe vector fit produced a
late-time peak at 4.7 ns that is not present in the raw FDTD waveform (whose
probe peak is still at 0.56 ns): that is a low-frequency vector-fit artifact
when the fitted coupling is close to the S-parameter numerical error, and it is
worth tracking separately from the isolation question.  The qualitative
conclusion is unchanged at both mesh sizes: the island is galvanically
isolated, but not an electromagnetic null.

The toolchain exposure is clean: no `openemc/board/` or `openemc/em/` changes
were required.  `snap_point` binds a netless surface, `_infer_surface_net`
returns `None`, and `ports_from_regions` builds a valid probe port with
`net=None`.  The only caveat is that a region on `B.CU` directly under the
island now uses the island as its reference conductor instead of synthesising a
patch; that is correct behaviour, but it means the island is a shared conductor
for any port nearby.

### Running the verification scenarios

The two scenario JSON files are self-contained; the board path is relative to
the repository root.

```bash
venv/bin/python - <<'PY'
from pathlib import Path
from openemc.pipeline import Orchestrator, Scenario

for name in ("control_plane", "control_isolated"):
    scenario = Scenario.load(f"examples/testboard/scenarios/{name}.json")
    result = Orchestrator().run(scenario, base_dir=Path.cwd())
    print(name, result.summary_text())
PY
```

The FDTD results are cached below `config.scratch_dir/openemc_cache`, so a
repeat run reuses both excitation directions and re-runs only the fast SPICE
stage.

## Regenerating

From the repository root, using the project venv:

```bash
venv/bin/python examples/testboard/generate_board.py
```

The script is deterministic: it uses UUIDv5 names derived from stable strings,
so repeated runs produce byte-identical UUIDs and coordinates.  It writes both
`testboard.*` (default) and `testboard_iso.*` (isolation variant).

Sanity checks:

```bash
# KiCad parser + connectivity check (uses the system pcbnew Python module)
/usr/bin/python3 - <<'PY'
import pcbnew
b = pcbnew.LoadBoard('examples/testboard/testboard.kicad_pcb')
print(len(b.GetFootprints()), 'footprints')
print([n.GetNetname() for n in b.GetNetInfo().NetsByNetcode().values()])
PY

# DRC: 0 errors and 0 unconnected pads; the only warnings are expected
# "footprint library 'openEMC' is not in the configuration" notices for the
# three inline custom footprints.
kicad-cli pcb drc examples/testboard/testboard.kicad_pcb --severity-error
```

## Exporting ODB++

`kicad-cli` 9.0.8 writes a zip archive by default (`--compression zip`), and
`-o` takes a **file path**, not a directory:

```bash
mkdir -p examples/testboard/odb
kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb \
    -o examples/testboard/odb/testboard.zip
kicad-cli pcb export odb examples/testboard/testboard_iso.kicad_pcb \
    -o examples/testboard/odb/testboard_iso.zip
```

A directory tree is also possible for debugging:

```bash
kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb \
    -o /tmp/testboard-odb --compression none
```

The generated `odb/` directory is gitignored because it is a build artifact.

## What the ODB++ export contains (KiCad 9.0.8)

Top-level directories in `testboard.zip`:

```
fonts/  input/  matrix/  misc/  steps/  symbols/  user/  wheels/
```

Key files:

```
matrix/matrix                              layer stackup/order (no matrix.dat)
misc/info                                  ODB++ 8.1, source app, creation date
steps/pcb/stephdr                          step units/origin
steps/pcb/profile                          board outline (100 x 80 mm)
steps/pcb/layers/f.cu/features             33 features: 13 lines + 20 pads/vias
                                            (testboard_iso: 34, +1 netless island surface)
steps/pcb/layers/b.cu/features              7 features: 6 via pads + 1 plane surface
steps/pcb/layers/f.mask/features           14 pad openings
steps/pcb/layers/f.paste/features          14 paste openings
steps/pcb/layers/edge.cuts/features         4 outline lines
steps/pcb/layers/drill_plated_f.cu-b.cu/    6 plated through vias
steps/pcb/layers/comp_+_top/components      J1, U1, R1
steps/pcb/netlists/cadnet/netlist          GND, SIG1, SIG2, SIG3, SIG4
steps/pcb/eda/data                         net/package mapping used by the exporter
```

The board outline in `steps/pcb/profile` is a single surface:

```
OB 100.0 0.0 ...
OS 100.0 -80.0
OS 0.0 -80.0
OS 0.0 0.0
```

The four signal traces are ODB++ `L` (line) features on `f.cu`, for example:

```
L 5.0 -10.0 95.0 -10.0 0 P 0
L 5.0 -12.0 95.0 -12.0 0 P 0
L 5.0 -14.0 95.0 -14.0 0 P 0
L 5.0 -16.0 95.0 -16.0 0 P 0
```

The bottom plane is a surface (`S`/`OB`/`OS`/`OE`/`SE`) spanning the inset
outline.  Vias appear as `P` features on both `f.cu` and `b.cu` and in the
`drill_plated_f.cu-b.cu` drill layer.

## ODB++ format lessons for the parser

These are the things that matter when writing `openemc.odb`:

1. **The stackup file is `matrix/matrix`, not `matrix/matrix.dat`.**
   KiCad 9.0.8 emits `matrix/matrix`.  A robust reader should accept both names
   (older/other exporters may use `matrix.dat`).
2. **The matrix carries layer order and type, but not dielectric thickness.**
   `matrix/matrix` has `ROW`, `CONTEXT=BOARD`, `TYPE=SIGNAL/DIELECTRIC/
   SOLDER_MASK/SOLDER_PASTE/SILK_SCREEN/COMPONENT/DRILL`, and
   `DIELECTRIC_TYPE=CORE`, but the 1.6 mm thickness and εr/tan δ are not present
   in this export.  The board model must either default them (e.g. 1.6 mm FR-4)
   or read the source KiCad stackup; do not assume they are in the ODB++.
3. **ODB++ y coordinates are inverted relative to KiCad.**  A KiCad trace at
   y = 10 mm appears at ODB++ y = -10 mm.  The profile runs from (0,0) to
   (100,-80) in ODB++ coordinates.
4. **Layer directory names are lowercase and use dots**, e.g.
   `steps/pcb/layers/f.cu/`, `b.cu/`, `f.mask/`, `f.paste/`,
   `f.silkscreen/`, `edge.cuts/`, `drill_plated_f.cu-b.cu/`.  The matrix uses
   uppercase names (`F.CU`, `B.CU`, ...).
5. **Feature types are compact single-letter records.**  Copper layers use
   `L` (line), `P` (pad), `S` (surface), `A` (arc) and `T` (text).
   Surfaces use `OB` (outer boundary), `OS` (outer segment), `OE` (outer end),
   and `SE` (surface end).  The parser should treat a surface as one feature
   with a contour, not count each `OS` as a separate feature.
6. **The netlist is at `steps/pcb/netlists/cadnet/netlist`.**  Net names are
   `$<n> <name>` lines; each netlist point is `<netnum> <...>` with `T`/`B`
   for top/bottom SMD pads and `v` for vias.  Use `steps/pcb/eda/data` for the
   exporter's own net/package mapping if the cadnet file is too terse.
7. **Components are in `steps/pcb/layers/comp_+_top/components`.**  Each `CMP`
   line has refdes, footprint name and placement; `TOP` lines bind pads to
   nets (the net number in the fifth field).
8. **The board outline is in `steps/pcb/profile`**, not in `edge.cuts/features`
   alone.  `edge.cuts/features` gives the four edge lines; `profile` gives the
   closed surface used for the board shape.
9. **The archive is a plain zip**; `unzip -l` and `unzip -p` are enough for
   development.  `--compression none` produces the same tree as a directory.

## Reproducing the verification

```bash
unzip -l examples/testboard/odb/testboard.zip | head
unzip -p examples/testboard/odb/testboard.zip steps/pcb/netlists/cadnet/netlist
unzip -p examples/testboard/odb/testboard.zip steps/pcb/layers/f.cu/features
```
