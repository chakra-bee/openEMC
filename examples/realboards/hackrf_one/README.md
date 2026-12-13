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

### USB ESD protection in the design

The ODB++ design data does contain USB ESD protection, and it is on the data
lines and VBUS:

| Ref | Part (from the component properties) | Connections |
|---|---|---|
| **U15** | Vishay **VBUS54CV-HSF-G4-08**, `TVS DIODE 5.5V 22V LLP75-6L` | pin 1 → `Net-(J1-Pad3)` = **D+** (J1-14); pin 3 → `Net-(J1-Pad2)` = **D−** (J1-13); pin 5 → `/mcu/usb/power/VBUS`; pin 2 → `GND`; pins 4, 6 NC |
| D1, D3, D9 | Murata **LXES15AAA1-100**, `TVS DIODE ESD .05PF 15KV 0402` | GND ↔ `Net-(C64-Pad2)` / `CLKIN` / `CLKOUT` (other signals, not USB) |

U15 is a four-line USB ESD array and sits on the connector side of the 0 Ω
links R57/R58 (D+/D− to the LPC4320), so the D+ strike node is exactly its
pin 1. Its datasheet values are `VBR = 7.9 V` typ at 1 mA (min 7.0, max 8.6),
`VC = 18 V` typ at 11 A and `CD = 1.2 pF`.

The **USB shield is not protected**. The `USB_SHIELD` net contains the J1 shell
pads (0–11), the P80 2-pin header, and C155/R35 to GND — but **C155 and R35 are
DNP**. There is no populated 0 Ω, capacitor or TVS from the shield to GND, so a
shield strike is a genuinely unprotected chassis-net discharge.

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

## Strike comparison

Two further 4 kV strikes use the same probe region and the same `em` options, so
their numbers are directly comparable: the micro-USB **shield** (chassis path)
and an MCU **GND** pin (direct plane injection). The HackRF One BOM places
**U23 = LPC4320FBD144** in a 144-lead LQFP (not the LPC4321 sometimes cited);
pin 134 is a GND pin on its package edge.

| Strike | Injection point | Layer / net / pin | Probe distance | FDTD coupling | SPICE trough | SPICE rebound | FDTD delay | Cells | Wall (cold) |
|---|---|---|---|---|---|---|---|---|---|
| USB **D+** | (175.975, −124.000) mm | `C1F` / `Net-(J1-Pad3)` / J1-14 | 58.2 mm | 8.97 × 10⁻⁴ | −1.53 mV @ 0.42 ns | +6.86 mV @ 1.92 ns | 0.29 ns | 21,384 | 27.4 s |
| USB **shield** | (178.850, −123.062) mm | `C1F` / `USB_SHIELD` / J1-6 | 61.2 mm | **1.06 × 10⁻³** | **−8.35 mV @ 0.43 ns** | +8.78 mV @ 0.51 ns | 0.29 ns | 22,440 | 44.9 s |
| **MCU GND** | (160.031, −144.918) mm | `C1F` / `GND` / U23-134 | 40.3 mm | 5.68 × 10⁻⁴ | −3.89 mV @ 2.87 ns | **+20.15 mV @ 2.17 ns** | 1.05 ns | 22,440 | 42.9 s |

Wall times are whole cold runs (board import, both FDTD directions and ngspice);
the two new scenarios include a full port/mesh build. The cell count differs
slightly from the D+ run because the openEMS mesh is seeded from the port
footprint (J1-3 is a 0.20 mm pad, J1-6 a 1.0 mm shell tab, U23-134 a 0.25 mm
lead). All three strikes sit well inside the same coupling window; the probe at
(120, −140) mm is 40–61 mm away.

**What each strike exercises.**

- **D+ (data pin):** a signal pad over the `C2` plane, i.e. a true pin-to-plane
  discharge. None of the strike current has a local ground return at the
  connector, so it is forced through the board's ground system before it can
  spread — a local launch plus plane transport.
- **Shield (chassis coupling):** a shell tab on `USB_SHIELD` at the board edge,
  again 0.21 mm above the `C2` plane. This is the largest injected current
  (source peak 3.09 mV vs 1.90 mV for D+) and the largest FDTD coupling: the
  wide tab launches a broader plane wave. The connector body itself is not
  modelled (M1), so this is the shield-net-to-plane path, not a full chassis
  model.
- **MCU GND (direct plane injection):** a ground lead of the digital core
  stitched straight into the plane network. The single-Gaussian FDTD coupling
  *ratio* is the *lowest* of the three because a GND pin is locally shunted —
  the closest `C1F`–`C4B` ground via is only 1.5 mm from U23-134 — so the strike
  current returns locally instead of being funnelled toward mid-board. (The
  ratio is not the transfer impedance; see *GND-pin strike: where the current
  goes* below.) The full-board ngspice response tells the complementary story:
  the MCU strike has the largest late rebound (+20.15 mV), a low-impedance
  direct drive of the plane near the digital core. Note the different waveform
  ordering (rebound at 2.17 ns precedes the −3.89 mV trough at 2.87 ns): the
  "2 ns" is the time of an envelope maximum of a ~5 GHz ring, not a 2 ns
  period (analysis below).

The two views answer different questions: the FDTD ratio is a voltage ratio
for one port excitation, while the SPICE bounce ranks how the full-board
network rings under the gun waveform. Because the three FDTD ports inject
different currents, the ratio is not a cross-strike transfer metric — the
`Z11`/`Z21` table below is. The shield is the strongest single-frequency
launcher per unit voltage; the MCU ground is the strongest plane drive per amp
but also the most inductive at its own port.

## GND-pin strike: where the current goes

The U23-134 strike is the only one of the three that is *galvanically* tied to
the reference plane: the pad is a 1.5 mm × 0.29 mm LQFP lead on `C1F`, sitting
0.236 mm above the solid `C2` ground plane, and it is routed by a short trace to
a through via. Everything below is read from the ODB++ design data (no
simulation) or from the cached forward/reverse FDTD port data.

### Current exit map

The eight U23 `GND` pins are **3, 18, 22, 39, 75, 108, 134, 137**. For all
eight, the copper below the pad is the same: `C2` = solid `GND`, `C3` = the
`VCC` pour (the `VAA` pour ends at x ≈ 121 mm, well left of U23), `C4B` = no
`GND` pour under the package. The table gives the local fanout; trace widths
are 0.20–0.25 mm and every via is a `C1F`→`C4B` through via.

| Pin | Nearest GND via | Routed trace to it | GND vias ≤1 / 2 / 5 mm |
|---|---|---|---|
| 3 | 1.541 mm | 1.615 mm | 0 / 1 / 4 |
| 18 | 1.628 mm | 1.623 mm | 0 / 1 / 3 |
| 22 | 1.629 mm | 1.593 mm | 0 / 1 / 2 |
| 39 | 1.628 mm | 1.618 mm | 0 / 1 / 3 |
| 75 | 2.238 mm | 2.361 mm | 0 / 0 / 5 |
| 108 | 1.629 mm | 1.729 mm | 0 / 1 / 2 |
| **134** | **1.476 mm** | **1.468 mm** | 0 / 1 / 2 |
| 137 | 2.110 mm (same via as 134) | 2.563 mm | 0 / 0 / 3 |

- **The primary shunt** is the via 1.476 mm from U23-134 at
  (158.982, −143.880) mm: net `GND`, 0.51 mm drill hole / 0.94 mm copper pad
  (ODB `.geometry` = `VIA_ROUNDD939800`), spanning `C1F`→`C4B`. It is also
  the exit for pin 137 (a 2.56 mm two-segment trace), so the 134/137 pair share
  one via. Pin 134 alone reaches it with a 1.47 mm, 0.25 mm-wide trace. The six
  single-pin neighbours use 0.635 mm / 1.07 mm vias, so the shared via is the
  smallest of the local GND fanout.
- **The via taps `C2` almost immediately.** The pad-to-`C2` distance is
  0.236 mm; the barrel then continues another 1.08 mm to `C3` and 0.236 mm to
  `C4B`. `C3` has an anti-pad at the via (it is `VCC`, not `GND`), and `C4B`
  has only an isolated 0.94 mm pad and no pour, so the lower 1.08 mm of the
  via is a **stub**, not a second exit. Electrically the current leaves the
  strike into `C2` within ~1.5 mm.
- **The other six GND pins are parallel local shunts on the board** — each has
  its own via at 1.54–2.24 mm — but they are *not* shorted to pin 134 on
  `C1F`. They are tied only through the die's internal `VSS` network, which the
  EM model does not contain. The FDTD therefore shunts the strike through the
  pin-134 via alone; the real package can divide some current into the other
  seven fanouts.
- **The plane is the sink.** `C2` is one continuous 7663 mm² `GND` pour with
  406 `GND` vias board-wide. Around the strike there are 2 `GND` vias within
  5 mm, 9 within 10 mm and 20 within 15 mm (~2.6–2.8 per cm²); seven `GND`
  vias lie inside the 23.5 mm package footprint. The plane spreads the
  current radially; there is no split to cross.
- **Coupling to the VCC rail is local and geometric.** Pin 134 is flanked by
  pin 133 (`GPIO3_14`) at 0.50 mm and pin 135 (**`VCC`**) at 0.50 mm; pin 132
  (`GPIO3_13`) is at 1.00 mm, pin 136 (**`VCC`**) at 1.01 mm and pin 137
  (`GND`) at 1.50 mm. The nearest non-GND vias are two **`VCC`** vias at
  1.94 mm and 2.68 mm, plus a `/mcu/usb/power/RESET` via at 2.90 mm. The `C3`
  `VCC` plane is only 1.08 mm below `C2`. That is the path by which a *ground*
  strike becomes a *rail* disturbance.

An openEMS current-density/field dump would show the spreading directly, but
the current runner does not expose it without a custom post-processing step;
that is deferred, and the exit map above is reconstructed from the ODB geometry
plus the port impedances.

### Plane and package geometry

Under the 23.5 mm × 23.5 mm LQFP144 body, `C2` is 86.0 % copper with 34 void
components, the largest 6.5 mm²; the voids are via/pad anti-pad clearances, not
a plane split — the largest is a cluster around four non-GND vias (I2C1_SDA,
RESET, RX_MIX_BP, TX_AMP) — and ≈85 % is also the plane's coverage of the full
board bounding box, so the package is typical rather than a void. `C3` under U23
is the 4585 mm² `VCC` pour (the 2428 mm² `VAA` pour
does not reach the package), and `C4B` is 0 % `GND` there. The 14 × 100 nF
`VCC` ring (C128–C142, no C136) has
its `GND` pads 3.2–10.3 mm from the nearest U23 `GND` pin (median 4.2 mm), each
about 1.0 mm from a `GND` via. C138 is the only other component within 3 mm of
pin 134 (its `VCC` pad is 2.85 mm away; its `GND` pad is 3.87 mm away). The next
closest `GND` pads to pin 134 are C137 (4.25 mm) and C139 (4.79 mm).

### How well is the strike shunted? |Z11| and |Z21|

`Z11` is the input impedance at the injection port with the probe open;
`Z21` is the open-circuit transfer impedance to the fixed mid-board probe
(40–61 mm from the three strike points). Both come from the full 2 × 2 `Z`
matrix built from the cached forward and reverse FDTD runs. The 50 MHz–1 GHz
columns are the nearest stored bins (50.0, 99.75, 497.75 and 995.25 MHz); the
10 MHz column is below the 50 MHz FDTD band and uses the vector-fit
low-frequency extrapolation, so treat it as indicative.

| Strike | \|Z11\| 10 MHz* | 50 MHz | 100 MHz | 500 MHz | 1 GHz | L_eff (50–225 MHz) |
|---|---|---|---|---|---|---|
| USB D+ (J1-14) | 0.014 Ω | **0.087 Ω** | 0.18 Ω | 0.53 Ω | 1.44 Ω | 0.38 nH |
| USB shield (J1-6) | 0.020 Ω | **0.058 Ω** | 0.22 Ω | 0.87 Ω | 2.17 Ω | 0.47 nH |
| MCU GND (U23-134) | 0.058 Ω | **0.33 Ω** | 0.58 Ω | 2.88 Ω | 5.78 Ω | 0.85 nH |

These are very low impedances: `S11` is within about 0.1–0.6 % of unity
(`1−S11 ~ 1e-3`), so each value is a small difference of large numbers. The fits
flag mild non-passivity on the D+/shield runs near 100 MHz (Re `Z11` ≈
−0.15 Ω), which is extraction noise; read the table as a ranking (the 3–6×
separation is robust) and the 50 MHz D+ value as the anchor that reproduces the
earlier ~0.09 Ω result, not as a calibrated ±5 % impedance.

**The expected ranking is inverted.** The MCU GND strike has the *highest*
`|Z11|` of the three, not the lowest — 3.8× the D+ strike and 5.7× the shield
strike at 50 MHz. The reason is visible in the exit map: the D+ pad and shield
tab sit directly over `C2` (0.21 mm gap, no via in the launch), while the MCU
pin is behind a 1.47 mm trace and a 0.51 mm through via, i.e. ~0.85 nH of
series fanout. The via is a very good *local shunt* — it dumps the current into
`C2` 1.5 mm from the pin — but it cannot make the *port* look like a short at
low frequency; at 1 GHz the fanout is 5.8 Ω.

The low FDTD **coupling ratio** (5.68 × 10⁻⁴) is therefore not evidence that
the MCU strike is better shunted. The three FDTD runs do not inject the same
current: their source-current peaks are 0.208 mA (D+), 0.169 mA (shield) and
0.041 mA (MCU GND), and their incident-wave amplitudes at 50 MHz differ by
~3×. The ratio divides by a port voltage that is itself set by the port
geometry. The apples-to-apples quantity is `|Z21|`: at 50 MHz it is
**3.81 mΩ for the MCU GND strike**, 1.45 mΩ for D+ and 0.79 mΩ for the shield
(at 1 GHz: 3.01 / 1.14 / 0.69 mΩ). The MCU GND strike is the **strongest**
plane drive per amp, because it is a galvanic via launch into `C2`; the
connector strikes are capacitively coupled across the 0.21 mm gap. The
same-gun SPICE result agrees: the MCU strike has the largest SPICE rebound
(20.15 mV vs 6.86 mV for D+ and 8.78 mV for the shield) and a late trough. The
local via confines the current, but the compact galvanic launch is the most
efficient coupler into the plane mode.

### What the "2 ns ring" is

The +20.15 mV feature at 2.17 ns is **not a 2 ns oscillation period**. The
MCU GND probe waveform rings at ~5.0 GHz — local peaks are ~0.20 ns apart and
the FFT peak is 5.04 GHz — the same 5 GHz band as the FDTD Gaussian source
(peak frequencies 4.6–5.8 GHz) and the fitted poles (5–10 GHz). The 2.17 ns
number is the time of an *envelope maximum* of that 5 GHz ring, not a round-trip
time. A board-scale cavity would ring at 0.5–0.9 GHz (period 1.1–2.0 ns for
the 120 mm × 75 mm board), and the 68 mm × 36 mm coupling window would ring at
~1.1–2.2 GHz; neither matches the 0.20 ns carrier. At 0.15–0.2 mm/ps, 0.20 ns
is a ~30–40 mm round trip — the LQFP package (23.5 mm) plus fanout scale, not a
300–400 mm board round trip. So the late feature is a launch/package-scale
5 GHz oscillation whose amplitude peaks at 2.17 ns; the slow part of the
response is the gun's ~26 MHz / tens-of-ns RC tail. It sits at the upper edge
of the FDTD band and should be read as a port/fit feature, not as a board
cavity resonance (the fit-artifact guard does not flag it: the raw FDTD
supports a late feature at 0.78 of the first-pulse magnitude, but the 5 ns FDTD
record cannot separate a physical 5 GHz ring from the excitation spectrum).

### The three protection layers

**(a) Board copper topology — what the simulation models.** Every GND pin is
via-fanned into `C2` within 1.5–2.2 mm (seven vias for eight pins; 134/137
share one), through 0.20–0.25 mm traces. `C2` is a continuous 7663 mm² plane
0.236 mm below the pad, stitched by 406 GND vias; under U23 it has only
anti-pad perforation, no split. The pin-to-plane path is ~0.85 nH, giving
`|Z11|` = 0.33 Ω at 50 MHz and 5.8 Ω at 1 GHz. The 14 × 100 nF decap ring ties
`VCC` to the same local ground at 3.2–10.3 mm. This is the entire protection
that the EM model sees: a short, local, low-inductance fanout into a solid
plane.

**(b) What the model does NOT include.** The LQFP package internals (bond
wires, die, internal `VSS`/`VDD` distribution, pin-to-pin coupling inside the
package); the LPC4320's on-die ESD/protection cells; the fact that the die ties
all eight `GND` pins together (the EM model shunts the strike through pin 134's
via alone); components as geometry (the 14 decaps are one SPICE shunt with no
ESR/ESL/placement, the TVS is an overlay, there is no regulator, DC operating
point or load — the board is unpowered); probe loading (the 2-port chain
realises the probe as an ideal voltage sense, `Z22` is not fitted, so probe-side
decaps cannot load the rail); and mesh detail (1.5 mm cells, no via/thin-feature
refinement, sub-cell copper rasterised).

**(c) Real-world context — general knowledge, not simulation.** A strike into
a `GND` pin is the most benign single-pin ESD event *for the IC itself*: the
whole ground system absorbs it, the pin is not a signal input, and the on-die
cell sees a common-mode event rather than a signal-pin clamp. The real hazards
are different: (i) the `VDD`−`VSS` differential across the die when the local
ground lifts under the strike current (the pin/via inductance plus the die's
`VSS` network); (ii) coupling into adjacent pins — here `VCC` at 0.50 mm and
1.01 mm, `GPIO3_14`/`GPIO3_13` at 0.50/1.00 mm, and a `VCC` via at 1.94 mm;
(iii) system-level brown-out through the rail disturbance. For the brown-out
chase this is the important inversion: a `GND`-pin strike is the benign case
for the pin's own ESD cell but the *worst* case for the local reference/rail,
because it galvanically drives the plane. The dangerous mechanism is ground
lift across the die / rail disturbance, not the pin clamp.

### The MCU VCC rail during the same GND strike

The same 4 kV strike is repeated with the probe moved to the U23-4 `VCC` pad
((161.799, −137.138) mm, `C1F`/`VCC`, 7.9 mm from the strike) — the identical
probe used in the shield→VCC rail rows above, so the numbers are directly
comparable. The decap variant declares the 1.4 µF ring as one shunt at the
probe.

| Strike | Decap overlay | Dip | Spike | Peak-to-peak | % of 3.3 V | Fit artifact |
|---|---|---|---|---|---|---|
| USB shield | none | −5.71 mV @ 1.19 ns | +9.22 mV @ 1.11 ns | 14.9 mV | 0.45 % | no |
| USB shield | 1.4 µF at probe | −6.00 mV @ 1.19 ns | +9.42 mV @ 2.16 ns | 15.4 mV | 0.47 % | no |
| **MCU GND** | none | **−104.0 mV @ 1.33 ns** | **+62.7 mV @ 1.23 ns** | **166.7 mV** | **5.05 %** | no |
| **MCU GND** | 1.4 µF at probe | **−102.9 mV @ 1.09 ns** | **+66.5 mV @ 1.19 ns** | **169.4 mV** | **5.13 %** | no |

The bare rows are `scenario_mcu_gnd_vcc.json`; the 1.4 µF rows are
`scenario_mcu_gnd_vcc_nodecap.json`. The `_nodecap` suffix here means
"probe-node capacitor" (the variant requested for this wave), which is the
opposite of the shield scenarios' `_nodecap` baseline naming — the file notes
say so explicitly.

Ground-point injection at the MCU is **much worse for the local rail**: about
11× the shield strike's peak-to-peak and 18× its dip. The FDTD voltage ratio
rises only 1.9× (8.94 × 10⁻⁴ → 1.69 × 10⁻³) because the FDTD Gaussian is a
5 GHz-band probe and the source currents differ; the SPICE gun is the
same 4 kV / 11.7 A apples-to-apples comparison. The MCU row's ring envelope also
decays more slowly than the shield row's: the minimum in the 5–10 ns window is
−43.6 mV, −24.8 mV at 10–20 ns, −14.7 mV at 20–40 ns, −9.4 mV at 40–80 ns
(the shield row's slow tail is +1 to +3 mV). That ~100 ns decay is the
brown-out-relevant timescale; the 100 mV fast ring is the 5 GHz port feature
discussed above. The probe-side 1.4 µF overlay changes the result by only
1–6 %, in both directions: as documented for the shield rows, the present
ideal-voltage-sense probe model cannot be loaded, so the bare row is an
**upper bound** on the decapped differential. No MCU row is flagged by the
fit-artifact guard; separately, the Z21 rational fit has 27.5 % median / 110 %
p90 error, so the "11×" is an order-of-magnitude result, not a calibrated
prediction.

**What this can and cannot see (brown-out mechanism).** When the strike
current enters the MCU ground pin, the local reference — the `C2` plane under
U23 plus the GND-pin fanout — lifts by `L di/dt` across the ~0.85 nH
pin-to-via path (of order a few volts at the ESD edge), while the 14 × 100 nF
ring ties `VCC` to that same local reference. The 40 mm transfer impedance is
only 3.8 mΩ (≈45 mV at 12 A), so the local reference moves by volts while the
board-wide plane moves by tens of mV; that ratio is the ground lift across the
die. The decaps therefore hold
`VCC`−`VSS_local` together: both ride up in common mode, and a single-ended
`VCC`-vs-local-plane probe sees only the residual differential — the 5 % p-p
above is the *unloaded* upper bound, not the decapped die differential. What
the probe cannot see is the common-mode lift of the whole local reference
against the regulator and other ICs, and the die-internal `VSS`/`VDD`
distribution; that `VCC`−`VSS`-at-the-die versus distant-ground differential is
the quantity that can brown out the core. In general (not simulation), the
`GND`-pin strike is the benign case for the IC's own ESD cell and the dangerous
case for the reference system: the model bounds the local `VCC`−`C2`
disturbance at a few percent of 3.3 V and shows it is ~11× the shield strike,
but it does not measure the common-mode ground lift or the die-internal
differential that the brown-out mechanism actually depends on.

Reproduce the two new runs (the first is the bare baseline and reuses the
cached MCU GND FDTD extraction; the second adds the probe capacitor and is
SPICE-only):

```bash
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_mcu_gnd_vcc.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_mcu_gnd_vcc_nodecap.json
```

## TVS comparison: what the real part changes

The SPICE overlay can now add a nonlinear TVS clamp at a port
(`kind: "tvs"`, see `docs/esd_model.md`). The EM extraction is unchanged, so
the FDTD coupling ratios above are identical; only the ngspice run differs.

The real U15 is modelled from its datasheet as a single line-to-GND avalanche
clamp: `BV = 7.9 V` (typ at 1 mA), `RS = (18 − 7.9)/11 ≈ 0.92 Ω`, `CD = 1.2 pF`.
A generic 5 V-class part (`BV = 5.0 V`, `RS = 1.0 Ω`, `CD = 1.2 pF`) is used as
a lower-clamp **what-if**; the same part is used on the shield, where the real
board has no TVS at all.

| Strike | TVS | v(inj) peak | v(inj) min | v(inj) >5 V | Probe trough | Probe rebound | TVS I peak |
|---|---|---|---|---|---|---|---|
| USB D+ | none | **+6.78 V** @ 0.079 ns | −1.07 V @ 1.88 ns | 0.18 ns | **−1.53 mV** @ 0.42 ns | **+6.86 mV** @ 1.92 ns | — |
| USB D+ | real U15 (BV 7.9 V, 0.92 Ω, 1.2 pF) | +7.45 V @ 0.089 ns | −0.84 V @ 0.86 ns | 0.23 ns | −1.73 mV @ 0.42 ns | +6.64 mV @ 0.51 ns | 0.075 A |
| USB D+ | 5 V what-if (BV 5.0 V, 1.0 Ω, 1.2 pF) | +5.59 V @ 0.094 ns | −0.53 V @ 1.87 ns | 0.17 ns | −0.98 mV @ 0.26 ns | +5.42 mV @ 0.74 ns | 0.431 A |
| USB shield | none | **+11.86 V** @ 0.071 ns | −2.39 V @ 2.05 ns | 0.38 ns | **−8.35 mV** @ 0.43 ns | **+8.78 mV** @ 0.51 ns | — |
| USB shield | 5 V what-if (BV 5.0 V, 1.0 Ω, 1.2 pF) | +6.09 V @ 0.077 ns | −0.76 V @ 2.12 ns | 0.40 ns | −2.89 mV @ 0.39 ns | +3.33 mV @ 0.33 ns | 0.911 A |

All rows use the same 4 kV / 150 pF / 330 Ω / 150 nH gun and the same probe.
No run is flagged by the fit-artifact check.

**What 4 kV means at the pad.** The precharge is not the node voltage. The
short-circuit current is `4000/330 = 12.1 A`; the D+ strike's first current
peak is **11.71 A at 2.18 ns**, decaying to 10 % at **115.6 ns** (a 10 %-decay
interval of 113 ns after the peak).
The board's input impedance at the connector is only ~0.09 Ω at 50 MHz rising
to ~1.4 Ω at 1 GHz, so the pad sees a **+6.78 V, 0.079 ns inductive kick**
(>5 V for 0.18 ns), then −1.07 V at 1.88 ns and a few-mV ring. The probe
sees mV because it is 56 mm away.

**Reading the TVS rows.** The real U15 **does not clamp this strike**: the D+
pad only reaches ~6.8 V, below U15's 7.9 V typ breakdown (7.0 V min), so the
positive avalanche never fires. The only branch current (0.075 A) is the
forward clamp of the −0.84 V negative excursion. The +0.67 V node-peak and
+0.2 mV probe-trough changes are the 1.2 pF off-capacitance resonating with the
board's input inductance, not conduction. A lower-clamp 5 V part does change
the result (node peak −18 %, trough −36 %, rebound −21 % on D+), and the shield
is where protection matters most (node peak −49 %, trough −65 %, rebound
−62 %) — but the shield row is a what-if, because C155/R35 are DNP. U15's
steering path to VBUS is not in the 2-port model; on a powered board it would
clamp near `VBUS + VF ≈ 5.7–6.5 V`, between the U15 and 5 V rows.

Regenerate the two new scenarios (board data first, as below):

```bash
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_shield_esd.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_mcu_gnd_esd.json
```

The TVS comparison rows are SPICE-only reruns against the same FDTD data
(`scenario_usb_esd_tvs_u15.json`, `scenario_usb_esd_tvs_5v.json`,
`scenario_usb_shield_esd_tvs_5v.json`); see `docs/esd_model.md`.

## Rail response under ESD

The same 4 kV contact discharge on the micro-USB **shield** tab (J1-6,
(178.850, −123.062) mm) is repeated with the probe moved from a ground plane to
three supply rails. The injection region, `em` options and gun are identical to
`scenario_usb_shield_esd.json`, so the rail numbers are directly comparable.
Each probe needs its own 2-port FDTD extraction (forward + reverse); the decap
variants reuse that extraction and are SPICE-only reruns.

### Where each rail is measured

| Rail | Probe | Layer | Net | Probe reference | Nominal | Distance from strike |
|---|---|---|---|---|---|---|
| **VBUS** — raw USB input | J1-12 pad, (175.975, −122.700) mm | `C1F` | `Net-(FB1-Pad1)` | `C2` GND, 0.21 mm below | 5.0 V (unregulated) | 2.9 mm |
| **VCC** — 3.3 V digital | U23-4 (LPC4320) pad, (161.799, −137.138) mm | `C1F` | `VCC` | `C2` GND, 0.21 mm below | 3.3 V | 22.1 mm |
| **VAA** — analog | `C3` plane, (120.0, −140.0) mm | `C3` | `VAA` | `C2` GND, 1.08 mm core | 3.3 V (assumed) | 61.2 mm |

- **VBUS:** J1-12 is the connector-side VBUS contact; ferrite **FB1** feeds the
  `/mcu/usb/power/VBUS` net on the far side. J1-12 is therefore the raw
  incoming 5 V node where a cable/battery-input strike lands. There are **no
  populated capacitors on this connector-side node** in the BOM; U15's VBUS
  clamp (pin 5) is on the far side of FB1, so this run sees the unprotected raw
  node.
- **VCC:** the probe is an LPC4320 VCC pin pad. The MCU's local decoupling bank
  is the fourteen 100 nF 0402 capacitors ringing U23 within 17 mm of the
  package centre (C128–C142, no C136) → **1.4 µF equivalent** (design-data
  count; ESR/ESL not modelled). No local bulk capacitor is placed at U23 in the
  BOM.
- **VAA:** the probe is the analog power plane ~10 mm from the MAX2837 RF
  transceiver (U17). Its local decoupling bank is the five VAA-to-GND ceramics
  within 17 mm of the probe (C87, C89, C91, C92, C93: 4 × 10 nF + 100 nF) →
  **140 nF equivalent**; the pF-scale RF bypass parts add < 0.2 nF.
- Nominal voltages are **not** carried by the ODB++ data. VBUS = 5 V is the USB
  input; VCC = 3.3 V is the board's digital rail; VAA = 3.3 V is an assumption
  (the design data shows the switched/filtered analog companion of VCC through
  Q1/Q2/Q4 and L2/L3, but no rail voltages).
- The SPICE quantity is the **transient disturbance around the nominal DC
  level**, not an absolute node voltage: the board model is linear and has no
  regulator, load or DC operating point. "Dip 6 mV on the 3.3 V rail" means the
  rail would sit at 3.294 V at that instant.

### Measured response

All rows: same 4 kV / 150 pF / 330 Ω / 150 nH gun and the same strike. Dip and
spike are the negative and positive extrema of the probe waveform; percentages
are relative to the nominal rail voltage.

| Rail | Decap overlay | Dip | Spike | Peak-to-peak | FDTD coupling | Fit artifact |
|---|---|---|---|---|---|---|
| **VBUS** | none (no caps on this node) | **−2.225 V** @ 1.19 ns (−44.5 %) | **+5.431 V** @ 0.07 ns (+108.6 %) | **7.66 V** | 5.94 × 10⁻¹ | no |
| **VCC** | none (baseline) | −5.71 mV @ 1.19 ns (−0.17 %) | +9.22 mV @ 1.11 ns (+0.28 %) | 14.9 mV | 8.94 × 10⁻⁴ | no |
| **VCC** | 1.4 µF at probe (MCU bank) | −6.00 mV @ 0.97 ns (−0.18 %) | +9.42 mV @ 2.16 ns (+0.29 %) | 15.4 mV | 8.94 × 10⁻⁴ | no |
| **VAA** | none (baseline) | −8.78 mV @ 0.51 ns (−0.27 %) | +8.35 mV @ 0.43 ns (+0.25 %) | 17.1 mV | 1.06 × 10⁻³ | no |
| **VAA** | 140 nF at probe (analog bank) | −8.34 mV @ 0.49 ns (−0.25 %) | +8.68 mV @ 0.41 ns (+0.26 %) | 17.0 mV | 1.06 × 10⁻³ | no |
| **VCC** (what-if) | 100 nF **at the strike** (populate DNP C155) | −3.6 µV @ 0.66 ns (first pulse) | +44.8 µV @ 1.98 ns (first pulse) | 0.048 mV | 8.94 × 10⁻⁴ | **flagged** |

Cold wall times: VBUS 34.7 s, VCC 37.2 s, VAA 33.2 s; the SPICE-only variants
(VCC/VAA nodecap, entry cap) are 16–19 s each because the FDTD data is cached.

### Reading the table

- **The connector-adjacent VBUS node is the only rail that moves by volts.**
  The probe is 2.9 mm from the shield tab on the same connector, and the raw
  node has no clamp on that side of FB1, so the strike couples almost directly
  (peak coupling ratio 0.59). This is **near-field connector coupling**,
  not PDN transport: with a 5 V DC input the rail would momentarily reach
  ~10.4 V and sag to ~2.8 V. In a real product a USB ESD array at the connector
  (before the ferrite) would clamp this; the HackRF design places U15's VBUS
  clamp after FB1.
- **The on-board VCC and VAA rails see ~10–17 mV peak-to-peak**, i.e. 0.2–0.3 %
  of a 3.3 V rail. In DC terms the VCC rail would stay between 3.294 V and
  3.309 V, and VAA between 3.291 V and 3.309 V. On this strike and this model
  there is no rail-collapse margin issue at the MCU pin or the analog plane.
  This is consistent with the earlier ground-plane result: the shield strike is
  strongly launched at the connector but weakly transported 22–61 mm into the
  board.
- **The probe-side decap overlay does not physically change the rail voltage in
  the current model.** The 2-port chain realises the probe as an **ideal
  voltage-sense port** (only `Z11` and `Z21` are vector-fitted; the probe
  self-impedance `Z22` is not realised). A linear shunt at the probe therefore
  sits across an ideal source and cannot load it. The 4–5 % differences between
  the `_nodecap` and overlay rows are solver/timestep-level, not a physical
  stiffening (they move in both directions). Consequently the **bare rail
  numbers above are an upper bound**: a real decap bank can only reduce them,
  and the tool cannot yet quantify by how much. This is the main modelling gap
  exposed by this wave (see `tests/spice/test_components.py::test_probe_overlay_is_recorded_but_open_circuit_probe_is_ideal`).
- **The entry-cap what-if is where decoupling is modelled.** A shunt at the
  *injection* port sees the gun's finite source impedance, so it changes the
  strike current. Populating one of the DNP shield-to-GND 0805 pads (C155/R35,
  no value in the BOM) with 100 nF collapses the VCC **first pulse** from
  −5.7/+9.2 mV to −3.6/+44.8 µV (>99 %). The fitted model also produces a late
  ~17 ns ring (+3.96 mV) that the fit-artifact guard flags as unsupported by
  the raw FDTD trace; treat that late ring as **unvalidated**, not as a
  predicted rail resonance. The honest summary is: entry decoupling clearly
  changes the fast rail response, but the verification of any late-time effect
  needs a denser/validated model.

### How to apply this to your own board

1. Export the board to ODB++ and load it (`openemc-viewer` or
   `openemc-import`).
2. **Strike where the EMC event enters** — a connector shell/pin, a cable
   entry, a chassis tab — with the IEC gun parameters that match your test
   (the scenario `em`/`spice` blocks are the whole configuration).
3. **Probe the rail at the point that matters** — the MCU supply pin, the
   regulator output, or the analog plane. Pick a pad/trace/plane with solid
   copper on the reference layer so the port has a clean return. Use the design
   data to sum the local decap bank and declare it as one shunt at the probe
   (or, while the probe model remains a voltage sense, at the strike).
4. Read the **dip/spike relative to the rail's nominal voltage** (the table
   above shows the format). A few mV is not a collapse; a volt-scale excursion
   at a connector-adjacent node is a placement/TVS question, not a PDN
   question.
5. Treat the bare rail number as an **upper bound** until the probe-loading
   model is available, and cross-check any late-time feature against the raw
   FDTD probe (the fit-artifact flag).

### Reproduce

```bash
# Rail observation (one FDTD extraction per probe; ~35 s cold each)
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vbus.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vcc.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vaa.json

# Decap comparison (same FDTD, SPICE-only; ~16-19 s each)
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vcc_nodecap.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vaa_nodecap.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_shield_vcc_entrycap.json
```

## USB-GND strike, multi-probe map

**Field event being mapped.** An ESD gun contacts the USB **ground/shield
connection point** of a board whose shield is bonded to ground, with **no USB
cable inserted** (a floating board). The maintainer suspects a brown-out on many
components. On HackRF One the literal mapping is not available: the parsed
ODB++ has **no J1 pins on net `GND`** — all twelve shell pads are net
`/mcu/usb/power/USB_SHIELD`, and the optional shell-to-ground bond parts **R35
and C155 are DNP** (see the entry-cap discussion above). The strike therefore
uses **R35 pin 1, (176.284, −115.600) mm, net `GND`, layer `C1F`** — the
ground-side pad of the USB-shield bond at the connector, i.e. the point where a
bonded-shield variant would dump the gun current into board ground. It is a
*different* strike from the committed shield-tab scenarios (J1-6), so amplitudes
are comparable but not identical. "Floating board" is the model default: no
cable, MUR absorbing boundaries, no chassis.

**One extraction, five observations.** The scenario is
`scenario_usb_gnd_multiprobe.json` (`workflow: "multi_probe"`). A single forward
FDTD run records the strike and every probe; the forward-only `Z11` + `Zk1`
model is fitted once and one ngspice transient produces all five waveforms.
`em` options are identical to the shield scenarios (1.5 mm base cell, 5 mm
padding, 10 GHz, 5 ns), with the coupling region tightened to the bounding box
of strike + probes: `[120.0, −144.918, 178.316, −115.6]` mm (58.3 × 29.3 mm;
22,680 cells, 0.335 ps timestep, 14,935 steps).

| # | Port | Topology / kind | Orientation | Span | Net |
|---|---|---|---|---|---|
| 1 | `ESD_USB_GND` | single-ended / excite | z (`C1F`→`C2`) | 0.236 mm | `GND` |
| 2 | `VBUS_RAIL` | single-ended / probe | z (`C1F`→`C2`) | 0.236 mm | `Net-(FB1-Pad1)` |
| 3 | `VCC_RAIL_U23` | single-ended / probe | z (`C1F`→`C2`) | 0.236 mm | `VCC` |
| 4 | `VAA_RAIL_PLANE` | single-ended / probe | z (`C3`→`C2`) | 1.080 mm | `VAA` |
| 5 | `GND_MIDBOARD` | single-ended / probe | z (`C2`→`C3`) | 1.080 mm | `GND` |
| 6 | `U23_diff` | **differential** / probe | x (`C1F`, pins 135→134) | **0.500 mm** | `VCC-GND` |

The differential pair is U23 **VCC pin 135** (160.385, −144.564) mm against the
adjacent **GND pin 134** (160.031, −144.918) mm — the 0.50 mm neighbours found
in the package forensics (pin 136 is the 1.01 mm VCC neighbour). The pad-centre
vector is 45°; its dominant axis is x, so the port is a 0.354 × 0.354 mm
horizontal lumped element on `C1F`, measuring `V(pin 135) − V(pin 134)`.
Its `net` is auto-derived as `VCC-GND`.

**Measured response** (4 kV / 150 pF / 330 Ω / 150 nH; dip and spike are the
negative/positive extrema of the SPICE probe waveform; percentages relative to
the nominal rail):

| Probe | Dip | Spike | Peak-to-peak | % of nominal | Fit artifact |
|---|---|---|---|---|---|
| **VBUS** (5 V) | **−0.691 V** @ 1.57 ns (−13.8 %) | **+1.208 V** @ 0.11 ns (+24.2 %) | **1.899 V** | 38.0 % | no |
| **VCC** (3.3 V) | −0.305 mV @ 0.45 ns (−0.009 %) | +8.271 mV @ 1.33 ns (+0.251 %) | 8.576 mV | 0.26 % | no |
| **VAA** (3.3 V) | −2.006 mV @ 1.87 ns (−0.061 %) | +3.786 mV @ 2.05 ns (+0.115 %) | 5.792 mV | 0.176 % | no |
| **GND mid-board** | −3.786 mV @ 2.05 ns | +2.006 mV @ 1.87 ns | 5.792 mV | — | no |
| **U23 differential** (VCC−GND) | **−10.839 mV** @ 1.25 ns | +2.792 mV @ 0.17 ns | **13.631 mV** | 0.413 % | no |

The `VAA_RAIL_PLANE` and `GND_MIDBOARD` waveforms are **exact negatives of each
other** (`max|VAA + GND| = 0`): they are the same `C2`↔`C3` gap observed from
opposite sides. This is the cleanest consistency check on the single-run
extraction — the multi-probe fit reproduces the reciprocity that previously
required two separate 2-port runs.

**Wall-time comparison** (cold, whole orchestrations):

| Approach | FDTD extractions | Wall time |
|---|---|---|
| Old: one scenario per probe | 4 | 34.7 (VBUS) + 37.2 (VCC) + 33.2 (VAA) + 44.9 (GND) ≈ **150 s** (~135 s if the GND probe is counted at ~30 s) |
| **New: one `multi_probe` run** | **1** | **40.4 s** (import 2.4 s, ports 29.9 s, EM 5.9 s, SPICE 2.3 s) |

The new run is ~3.7× faster than the four committed cold runs (3.3× against the
~135 s estimate) and produces five probe waveforms, including the differential
one, from a single 22,680-cell FDTD map. The EM solver itself took 5.9 s; most
of the remaining time is the one-time board/port build.

**Consistency with the committed shield-tab strike** (different strike, so
different amplitudes — same order expected):

| Probe | Shield tab J1-6 (committed) | USB-GND bond (new) | Ratio |
|---|---|---|---|
| VBUS p-p | 7.656 V | 1.899 V | 25 % |
| VCC p-p | 15.4 mV | 8.58 mV | 56 % |
| VAA p-p | 17.0 mV | 5.79 mV | 34 % |
| GND mid-board p-p | 17.1 mV | 5.79 mV | 34 % |

All four are smaller under the GND-bond strike than under the wide shell tab,
which is plausible: the shell tab launches a broader plane wave, while the
bond pad is a small via-scale contact ~7.9 mm away on the same connector. The
VAA↔GND mirror remains exact.

**What the differential result says about the brown-out hypothesis.** In the
same run, the local `VCC−VSS` pair at U23 moves **13.63 mV p-p**, **1.59× the
single-ended VCC-vs-plane excursion (8.58 mV p-p)** measured at U23 pin 4. That
direction supports the common-mode-lift idea: a single-ended probe referenced to
a distant plane under-observes what the die's own local `VDD−VSS` pair sees.
But the absolute number is **small**: 0.41 % of 3.3 V, and **12× below the
166.7 mV p-p** that the single-ended VCC probe recorded under the *MCU GND-pin
strike* (`scenario_mcu_gnd_vcc.json`). That earlier number is not a like-for-like
comparison: the gun struck U23 pin 134 itself, 0.5 mm from the differential
pair, whereas this field-mapped strike is at the connector ~60 mm away. The
honest reading is therefore: **the differential port confirms that local
VCC−VSS sees more than a distant-plane single-ended probe, but at a
connector-GND strike it does not reproduce a brown-out-scale excursion.**
Reasons to expect the model to under-report a real die-level event: the 0.5 mm
pair averages a very local differential and is sensitive to mesh resolution; the
LQFP package internals (die-to-lead bond wire, leadframe, on-die `VDD/VSS` grid)
are **not modelled**; the regulator, powered DC operating point and load are
absent; and HackRF's shield bond is DNP, so the real board's bonding topology
(a populated 0 Ω/ferrite or a chassis connection) is not represented. The
brown-out mechanism in the field may also involve cable/chassis current and
multiple connector strikes, neither of which is in a single floating-board run.

Reproduce (one cold run, ~40 s):

```bash
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_gnd_multiprobe.json
```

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
  connector body and decoupling capacitors enter only through the board copper
  and the 50 Ω port reference. ESD protection is now available as a SPICE
  overlay (`kind: "tvs"`), not as board geometry.
- The TVS overlay is a single line-to-reference clamp. It does not model the
  U15 VBUS steering rail, the internal 190 pF VBUS clamp, or package parasitics
  beyond `cap_pf`/`esd_r_on`; a probe-side TVS is supported but not used.
- The "rebound" metric is the global maximum in the pulse window; for the
  TVS runs the largest peak can be an early ring rather than the ~1.9 ns
  feature of the bare run.
- The original `GND_MIDBOARD` probe measures `C2`–`C3`; on this board that is
  GND against `VAA`. The rail scenarios above instead put the signal conductor
  on `VCC` (`C1F` pad) or `VAA` (`C3` plane) against the `C2` ground plane.
- **Linear probe-side overlays cannot load the measured rail.** The 2-port
  chain vector-fits `Z11`/`Z21` and realises the probe as an ideal
  voltage-sense source, so a shunt R/C/L at the probe is across an ideal
  source. The rail-observation numbers are therefore open-circuit/upper-bound;
  quantifying a rail's own decap bank needs a loaded-probe (Z22) or 3-port
  model, which is not implemented yet. Nonlinear probe clamps (TVS) do act
  because they draw current from the ideal source.
- Rail voltages are not in the ODB++ data: VBUS = 5 V (USB), VCC = 3.3 V, VAA
  = 3.3 V (assumption). The SPICE waveform is a linear disturbance around that
  DC level, not an absolute rail voltage with a regulator/load.
