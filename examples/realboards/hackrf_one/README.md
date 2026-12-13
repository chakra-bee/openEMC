# HackRF One — USB ESD into the inner ground plane

End-to-end `esd_bounce` run on a real, openly licensed 4-layer board: a 4 kV
IEC 61000-4-2 strike on the micro-USB **D+** pad, observing the solid inner
GND plane 56 mm away.

## Provenance and licence

| | |
|---|---|
| Design | HackRF One, Great Scott Gadgets |
| Upstream | <https://github.com/greatscottgadgets/hackrf>, `hardware/hackrf-one/`, commit `468c5d93` |
| Licence | **CERN-OHL-P v2** (permissive); © 2012–2022 Great Scott Gadgets |
| ODB++ dialect | KiCad 10.0.6 `kicad-cli pcb export odb` (ODB++ 8.1) |
| Distribution of the job | agni-samples v0.1.22, `odb/kicad/hackrf-one.odb.tgz` |
| Local copy | `external/agni-samples/` — **gitignored, not redistributed here** |

`external/agni-samples/README.md` records the exact download URL, release
checksums and regeneration steps. Fetch that first; this repository contains
only the scenario and this note, never the board data.

## The board as parsed

- Outline 120 mm × 75 mm (x 60…180, y −175…−100 mm), one island.
- 4 copper layers: `C1F` (top), `C2`, `C3`, `C4B` (bottom).
- Stackup from the job itself (no fallback assumptions needed):
  35 µm `C1F` / 0.2104 mm prepreg / 15.2 µm `C2` / 1.065 mm core /
  15.2 µm `C3` / 0.2104 mm prepreg / 35 µm `C4B`, plus 12.7 µm LPI mask
  each side — 1.6116 mm finished thickness.
- 380 nets, 795 plated vias, 437 placed component records (418 design
  components plus 17 mask-only test points and two mechanical parts).
- `C2` is one solid ground plane (7663 mm², net GND); `C3` is split into
  `VAA` and `VCC` planes.

## What is injected, what is observed, and why

| Region | Pick | Layer / net | Role |
|---|---|---|---|
| `ESD_USB_DPLUS` | (175.975, −124.0) mm | `C1F` / `Net-(J1-Pad3)` | micro-USB J1 pad 3, **D+** |
| `GND_MIDBOARD` | (120.0, −140.0) mm | `C2` / `GND` | solid inner ground plane, board centre |

The connector J1 sits on the right board edge at x = 180 mm. Its shell pads
(TOP pins 0–11) are on `USB_SHIELD`; pad 3 (TOP pin 14) is the D+ contact at
(175.975, −124.0) mm. Striking that pad models a person touching the USB plug:
the ESD current enters the D+ pin and must return through the board's ground
system. The port's return conductor at that point is `C2` (the GND plane
0.21 mm below the top copper), so the injection is a true pin-to-plane
discharge.

The probe sits on the same solid `C2` GND plane at the board centre, 56 mm
from the connector and in a different region of the board. Its reference
conductor is `C3`, where the ground plane faces the split `VAA` power plane
(the 1.065 mm core). The measured quantity is therefore **GND-plane potential
against a quiet power plane**: a ground/power-plane bounce, not a re-pick of
the USB net. Both `C2` and `C3` are continuous under the probe, so the port
does not depend on a local, possibly disconnected pour.

The experiment answers: *how much of a 4 kV USB data-pin strike reaches the
board's reference plane 56 mm away, and how does that plane bounce against
the power distribution network?* A small bounce means the connector-to-plane
return path is short and the plane is well stitched; a large one would point
at a bottleneck between the USB shell/ground and the inner plane.

## Run configuration

```json
"cell_size_mm": 1.5, "padding_mm": 5.0,
"region_mm": [112.0, -150.0, 180.0, -114.0],
"fmax_hz": 1e10, "end_time_s": 5e-9,
"refine_thin_features": false, "refine_vias": false
```

`region_mm` is the coupling window: it covers the USB connector, the probe and
the 56 mm return path, and nothing else. At 1.5 mm cells it is
21,384 cells (54 × 33 × 12), timestep 4.09e-13 s, 12,221 timesteps. The two
refinement switches are essential on a dense real board: refining every
sub-cell pad/trace/via edge produced a 3M-cell mesh with a 1e-7 mm sliver and
a 4e-19 s timestep. With them off, sub-cell copper is rasterised onto the base
grid, while the port footprints are still resolved exactly.

## Result (4 kV contact discharge, 150 pF / 330 Ω)

| Quantity | Value |
|---|---|
| FDTD wall time, forward / reverse | 5.73 s / 5.43 s |
| SPICE (ngspice) wall time | 1.3 s |
| Total pipeline wall time | **27.4 s** (38.7 s on a loaded rerun) |
| Ground bounce trough (SPICE probe) | **−1.53 mV** at 0.42 ns |
| Rebound peak | +6.86 mV at 1.92 ns |
| FDTD probe peak / peak-to-peak | 1.71 µV / 3.29 µV |
| FDTD source peak | 1.90 mV (0.208 A into 50 Ω) |
| Coupling ratio (probe / source) | 8.97 × 10⁻⁴ |
| Propagation delay | 0.29 ns |

Interpretation: the plane-to-plane coupling is ~0.09 % in amplitude, so the
inner ground plane is a low-impedance reference at 56 mm. The SPICE bounce is
larger than the FDTD probe waveform because it is the full-board vector-fitted
response driven by the ESD gun, not the single Gaussian FDTD excitation; the
two numbers serve different purposes (ratio/transport from FDTD, gun-waveform
bounce from SPICE).

The FDTD numbers are deterministic. The SPICE bounce value depends on the
current vector-fit implementation; a second run against the in-flight
vector-fit rework gave −5.55 mV / +6.33 mV with otherwise identical FDTD
metrics. Re-run the scenario after that change lands and record the number
from the committed implementation.

## Regenerate

```bash
# 1. Board data (gitignored); see external/agni-samples/README.md
cd external/agni-samples
curl -sSLO https://github.com/panyam/agni-samples/releases/download/v0.1.22/odb-kicad-v0.1.22.tar.gz
tar xzf odb-kicad-v0.1.22.tar.gz odb/kicad/hackrf-one.odb.tgz
tar xzf odb/kicad/hackrf-one.odb.tgz

# 2. Reproduce the simulation from the repository root
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd.json
```

Artifacts (`run_result.json`, Touchstone, SPICE deck/waveforms) are written to
`examples/realboards/hackrf_one/scenario_usb_esd_run/`, which is gitignored by
the `runs/`/`*_run` conventions.

## Known limitations

- The mesh does not resolve every sub-cell pad/via; this is a coarse
  board-level ESD study (1.5 mm cells), not a connector-launch S-parameter
  extraction.
- Components are not geometrically modelled (M1 limitation); the USB
  connector body, ESD protection and decoupling capacitors enter only through
  the board copper and the 50 Ω port reference.
- The probe measures `C2`–`C3`; on this board that is GND against `VAA`. A
  probe over the `VCC` half of `C3` would measure the other rail.
