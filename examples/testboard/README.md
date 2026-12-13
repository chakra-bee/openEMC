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
| `generate_board.py` | Deterministic, stdlib-only generator for the `.kicad_pcb` and `.kicad_pro` files |
| `testboard.kicad_pcb` | KiCad 9 PCB (version `20241229`) |
| `testboard.kicad_pro` | Minimal KiCad 9 project file (netclass defaults, board settings) |
| `odb/testboard.zip` | Regenerable ODB++ v8.1 export (gitignored) |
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

## Regenerating

From the repository root, using the project venv:

```bash
venv/bin/python examples/testboard/generate_board.py
```

The script is deterministic: it uses UUIDv5 names derived from stable strings,
so repeated runs produce byte-identical UUIDs and coordinates.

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
