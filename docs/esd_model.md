# ESD model: IEC 61000-4-2 gun and the TVS overlay

This note documents the circuit-side ESD model used by the `esd_bounce`
workflow: the gun that injects the strike, the nonlinear TVS overlay that can
protect a port, and the HackRF One comparison that motivated the work.

## The gun: what 4 kV actually means

`openemc.spice.sources.Gun` is a physical R-C-L-switch contact-discharge
network, not a prescribed current waveform:

| Element | Value |
|---|---|
| Precharged capacitor | 150 pF, `IC = V0` (4 kV for level 2 in these runs) |
| Series resistor | 330 Ω |
| Tip/lead inductance | 150 nH (models the ~0.9 ns IEC edge) |
| Switch | closes at `t = 0`, 1 mΩ on / 1 TΩ off |
| Transient | `.tran 20 ps 150 ns uic` |

`uic` is required: it honours the capacitor's `IC=` precharge instead of
solving a DC operating point. The gun interacts with the board, so the board's
input impedance is part of the discharge.

**The precharge is not the node voltage.** At 4 kV the short-circuit current is
`V0/R = 12.1 A`; into the HackRF One D+ pad the first current peak is 11.71 A
at 2.18 ns. The pad itself sees only **+6.78 V** at 0.079 ns (and −1.07 V at
1.88 ns). The board presents a low, inductive input impedance at the connector
(`Z11 ≈ 0.09 Ω` at 50 MHz, `≈ 1.4 Ω` at 1 GHz in the fitted 2-port model), so
the fast `L di/dt` of the strike is what appears across the port, not the 4 kV
capacitor voltage. The injected current decays to 10 % of its peak at
**115.6 ns** (a 10 %-decay interval of 113 ns after the peak); the >5 V part of
the node voltage lasts only **0.18 ns**.

So the two time scales are different: the *current* is a ~100 ns RC/L tail,
while the *node voltage* is a sub-nanosecond inductive kick plus a low-level
ring. A TVS must act on the latter.

## The TVS overlay

The overlay is part of `Scenario.spice.components` (see
`openemc/spice/components.py`). A TVS is always a shunt to the port reference:

```json
{
  "refdes": "U15",
  "kind": "tvs",
  "value": "7.9V",
  "at": "injection",
  "config": "shunt",
  "cap_pf": 1.2,
  "esd_r_on": 0.92
}
```

| Key | Meaning | Default |
|---|---|---|
| `value` | reverse breakdown voltage `BV` (accepts `5V`, `7.9V`, `5.5volt`) | required |
| `cap_pf` | off-state capacitance in pF | 1.0 pF |
| `esd_r_on` | dynamic on-resistance `RS` in Ω | 1.0 Ω |
| `at` | `injection` or `probe` | required |
| `config` | must be `shunt`; a series clamp is rejected | `shunt` |

The netlist fragment is

```
DU15 0 inj DU15_TVSMOD          ; anode at reference, cathode at signal node
CDU15 inj 0 1.2e-12             ; off-state parasitic capacitance
.model DU15_TVSMOD D(BV=7.9 IBV=0.001 RS=0.92 CJO=0)
```

The diode is reverse-biased in normal operation and avalanches when
`v(node) − v(ref) > BV`; `RS` gives the dynamic clamp
`V_clamp ≈ BV + I·RS`. `IBV = 1 mA` is the datasheet's `VBR` test current.
`CJO = 0` because the off-state capacitance is the explicit capacitor, so it is
not counted twice. The TVS branch current is saved as `@du15[id]` (the deck
gets a `.save` line only when a TVS is present); the injection node `v(inj)` is
already saved in every deck.

The default *parasitics* (`cap_pf`, `esd_r_on`) are a USBLC6-class part; `BV`
is always taken from `value`, so a board-specific part must supply it. For the
HackRF One the real part's datasheet values are used (below).

### Assumptions and limits

- **Single clamp.** The diode clamps positive excursions at `+BV` and negative
  excursions at its forward drop (~0.7 V). A real bidirectional USB TVS also
  has a steering diode to VBUS; that is not modelled (the 2-port overlay has no
  VBUS rail). On a powered board the steering path clamps a positive strike at
  roughly `VBUS + VF ≈ 5.7–6.5 V`, i.e. between the "real U15" and "5 V
  what-if" rows below.
- **Port-side only.** The overlay sits at the injection/probe port. It cannot
  represent a TVS inside the board's 2-port network or protect a downstream pin
  separately; the board model is linear.
- **No package parasitics** beyond `cap_pf` and `esd_r_on`.
- A TVS at the **probe** port is supported by the schema but is not used in
  these runs: the probe is an observation point, and a clamp there would load
  the measurement. Because the model is single-ended, negative probe
  excursions are forward-clamped at −0.7 V if a probe TVS is added.

With no components the overlay is empty and the deck is byte-for-byte the
pre-existing M2 deck (no `.save`, no extra nodes).

## HackRF One: the real USB protection

The HackRF One design data contains a real USB ESD array:

| Ref | Part | Package | Pins used |
|---|---|---|---|
| **U15** | Vishay **VBUS54CV-HSF-G4-08** (`TVS DIODE 5.5V 22V LLP75-6L`) | LLP75-6L | 1 = D+ (`Net-(J1-Pad3)`, J1-14), 3 = D− (`Net-(J1-Pad2)`, J1-13), 5 = VBUS, 2 = GND; 4, 6 NC |
| D1, D3, D9 | Murata **LXES15AAA1-100** (0.05 pF, 15 kV, 0402) | 0402 | GND to C64 / CLKIN / CLKOUT (other signals, not USB) |

U15 sits on the connector side of the 0 Ω links R57/R58 (D+/D− to the MCU), so
the D+ strike node *is* the TVS-protected node. Datasheet values:
`VBR = 7.9 V` typ at 1 mA (min 7.0, max 8.6), `VC = 18 V` typ / 22 V max at
11 A, `CD = 1.2 pF`. That maps to `BV = 7.9 V`, `RS = (18 − 7.9)/11 ≈ 0.92 Ω`,
`cap_pf = 1.2` — the "real U15" row.

The **USB shield is not protected**: the `USB_SHIELD` net contains the J1 shell
pads, P80 (a 2-pin header) and C155/R35 to GND, but **C155 and R35 are DNP**.
There is no populated 0 Ω, capacitor or TVS from the shield to GND. The shield
strike therefore exercises an unprotected net; the shield TVS row is a
deliberate what-if.

## Same strike, with and without a TVS

All rows use the same 4 kV / 150 pF / 330 Ω / 150 nH gun, the same FDTD 2-port
data and the same probe (`GND_MIDBOARD`, 120/−140 mm, C2 vs C3). Only the SPICE
overlay changes, so the FDTD coupling ratios are identical within a strike.

| Strike | TVS | v(inj) peak | v(inj) min | v(inj) >5 V | Probe trough | Probe rebound | TVS I peak | Artifact |
|---|---|---|---|---|---|---|---|---|
| USB D+ | none | **+6.78 V** @ 0.079 ns | −1.07 V @ 1.88 ns | 0.18 ns | **−1.53 mV** @ 0.42 ns | **+6.86 mV** @ 1.92 ns | — | no |
| USB D+ | real U15: BV 7.9 V, RS 0.92 Ω, 1.2 pF | +7.45 V @ 0.089 ns | −0.84 V @ 0.86 ns | 0.23 ns | −1.73 mV @ 0.42 ns | +6.64 mV @ 0.51 ns | 0.075 A | no |
| USB D+ | 5 V what-if: BV 5.0 V, RS 1.0 Ω, 1.2 pF | +5.59 V @ 0.094 ns | −0.53 V @ 1.87 ns | 0.17 ns | −0.98 mV @ 0.26 ns | +5.42 mV @ 0.74 ns | 0.431 A | no |
| USB shield | none | **+11.86 V** @ 0.071 ns | −2.39 V @ 2.05 ns | 0.38 ns | **−8.35 mV** @ 0.43 ns | **+8.78 mV** @ 0.51 ns | — | no |
| USB shield | 5 V what-if: BV 5.0 V, RS 1.0 Ω, 1.2 pF | +6.09 V @ 0.077 ns | −0.76 V @ 2.12 ns | 0.40 ns | −2.89 mV @ 0.39 ns | +3.33 mV @ 0.33 ns | 0.911 A | no |

Every run injects the same charge (5.72 × 10⁻⁷ C by 150 ns); the gun current
peak is 11.71 A at 2.17–2.18 ns and its 10 % decay is 115.6 ns in all cases.
The node voltage is the quantity the TVS can change.

**Reading the table.**

- The **real U15 does not clamp this strike.** Its breakdown is 7.9 V typ
  (7.0 V min); the D+ pad only reaches ~6.8 V, so the positive avalanche never
  fires. The only branch current (0.075 A) is the forward clamp of the −0.84 V
  negative excursion. The +0.67 V change in the node peak and the +0.2 mV probe
  trough are the **1.2 pF off-capacitance** interacting with the board's input
  inductance (a parallel resonance on the fast edge), not conduction.
- A **lower-clamp 5 V-class part** does change the result: on D+ the node peak
  drops 18 %, the probe trough 36 % and the rebound 21 %. This is the
  sensitivity the maintainer asked for; it is a what-if, not U15.
- The **shield is the case where a TVS matters**: with no populated protection
  the shield node reaches ~11.9 V and the probe ~8.3 mV; a 5 V clamp reduces
  those by 49 % / 65 % (rebound 62 %). The real board has no shield TVS, so this
  is a what-if. C155/R35 (DNP) would be the intended shield-to-GND parts.
- The U15's **VBUS steering path is not in the 2-port model**. On a powered
  board, D+ positive transients would be steered to VBUS and clamped near
  `VBUS + VF ≈ 5.7–6.5 V`, so the real behavior is between the U15 and 5 V
  rows. This is the main deferred modelling item.

## Reproduce

```bash
# baseline D+ and shield (FDTD cached from the committed runs)
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_shield_esd.json

# TVS variants (SPICE-only rerun; same FDTD ports/options)
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd_tvs_u15.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_esd_tvs_5v.json
venv/bin/openemc-run examples/realboards/hackrf_one/scenario_usb_shield_esd_tvs_5v.json
```

## Disturbance sources beyond contact ESD

A contact ESD event is a single 0.6 µC charge transfer with a nanosecond
edge.  Mains surges and EFT bursts are **energy-rich**: they deliver
millicoulombs or repeated microcoulomb pulses over microseconds to
milliseconds, which is the regime where a decoupling capacitor can move a rail
by volts rather than millivolts.  The SPICE stage now has all three source
models:

| Standard | Event | API | Physical model | Time/charge scale |
|---|---|---|---|---|
| IEC 61000-4-2 | contact ESD | `Gun` | 150 pF / 330 Ω / 150 nH switch | ns; 0.6 µC |
| IEC 61000-4-5 | 1.2/50–8/20 surge | `Surge`, `surge_source` | R-L-C combination wave generator (CWG) | µs–ms; mC |
| IEC 61000-4-4 | EFT/burst | `EftBurst`, `eft_burst_source` | 50 Ω Thevenin PWL pulse train | 5/50 ns pulses; µC per pulse |

All three compose with `build_esd_deck(board_text, source=...)`: the board
subcircuit, probe and component overlay are unchanged, and the source's own
current-sense vector is saved.  `source="esd_gun"` remains the default and the
emitted deck is byte-identical to the pre-surge M2 deck (a regression test
hashes it).

### IEC 61000-4-5: the combination wave generator

`Surge` is not a prescribed voltage source.  It is the standard's simplified
R-L-C generator, so the load impedance is part of the discharge:

```
             Rs1 (shunt)          Rm            Lr
  node A o---+---/\/\/---+--/\/\/---UUUU---o OUT o--- R3 (shunt) ---o ref
              |           |                 |
             Cc          (R2)              (Rs2)
              |                             |
             ref                           ref
  Cc precharged to E at t = 0; OUT is the generator terminal (across R3)
```

| Element | Value | Role |
|---|---|---|
| `Cc` | 5.93 µF | precharged energy storage |
| `Rs1` | 20.2 Ω | shunt impulse-duration resistor at the storage node |
| `Rm` | 0.814 Ω | series impedance-matching resistor |
| `Lr` | 10.9 µH | rise-time shaping inductor |
| `Rs2` | 26.1 Ω | shunt output resistor (open-circuit voltage is across it) |
| `E` | 1060.6 V at 1 kV level | calibrated so the open-circuit peak is the test level |
| `Rext` | 10 Ω (line-ground only) | 2 Ω CWG + 10 Ω = nominal 12 Ω source |

These are the closed-form Carobbi et al. values (*IEEE EMC Magazine* 2(4),
2013).  The alternative Hesterman set optimises the IEC 60469 10–90 % rise
time; it gives a 1.47 µs *virtual* front (+22 %), outside the ±20 % envelope
used by the validation tests here (though still inside the standard's ±30 %
window), so the Carobbi set is used.  The achieved ngspice waveforms are:

| Metric | IEC 61000-4-5 target | Achieved (ngspice) | Error |
|---|---|---|---|
| Open-circuit voltage front `T1 = 1.67 (t90−t30)` | 1.2 µs ±30 % | **1.211 µs** | +0.9 % |
| Open-circuit voltage time to half `T2` | 50 µs ±20 % | **50.038 µs** | +0.08 % |
| Short-circuit current front `T1 = 1.25 (t90−t10)` | 8 µs ±20 % | **8.012 µs** | +0.15 % |
| Short-circuit current time to half `T2` | 20 µs ±20 % | **20.026 µs** | +0.13 % |
| Effective output impedance `Vp/Ip` | 2 Ω | **2.001 Ω** | +0.05 % |
| Short-circuit peak at 2 kV | 1000 A | **999.3 A** | −0.07 % |
| Short-circuit current undershoot | no 61000-4-5 limit; Hesterman target ≤30 % | **33.7 %** | reported |

The 33.7 % reverse-current ring is inherent to the ideal R-L-C network; a
practical generator uses a unidirectional switch or a different network.  It
is exposed in the metadata and not hidden.

`level_kv` is the **open-circuit peak** (1 kV default for signal lines, 2 kV
for power ports); `polarity` may be ±1.  `coupling="line_ground"` inserts the
standard 10 Ω coupling resistor.  The resistor sits in parallel with `Rs2` at
the output node, so the load current is the `Rs2/(Rs2+Rext) = 72.3 %` fraction
of the inductor current.  At 1 kV the measured short-circuit peak is 85.5 A
and the effective impedance is **11.70 Ω** (nominal 12 Ω).  Its current
waveshape is slower than 8/20 (≈2.8/29 µs) because the same 2 Ω network is
loaded by 10 Ω; a genuinely redesigned 12 Ω CWG is deferred (see below).

### IEC 61000-4-4: EFT/burst

`EftBurst` emits a PWL train through an ideal 50 Ω Thevenin source:

| Parameter | Value |
|---|---|
| Amplitude | 0.25–4 kV open-circuit (1 kV default) |
| Pulse | 5 ns 10–90 % rise, 50 ns 50 % width |
| Repetition | 5 kHz or 100 kHz |
| Burst | 15 ms standard; default **shortened to 75 pulses** (0.75 ms at 100 kHz) |
| Burst period | 300 ms (metadata only; one burst is simulated) |
| Source impedance | 50 Ω |
| Charge | 1 µC/pulse into a short, 0.5 µC into a matched 50 Ω load |

The trapezoid is generated with a 6.25 ns linear ramp and a 43.75 ns flat top
so that the *10–90 % rise* is 5 ns and the *50 % width* is 50 ns, matching the
standard's definitions rather than a literal 5 ns/50 ns rectangle.  Measured
at 1 kV into 50 Ω: 500 V peak, 5.00 ns rise, 49.93 ns width, 10.000 µs
spacing, 5/5 pulses detected for a 5-pulse burst, 1.000 µC per pulse into a
short.

**Deviations.**  The full CDN (33 nF coupling clamp, 50 Ω/decoupling network)
is not modelled; the ideal Thevenin source is the right abstraction for a
board-level deck.  Only one shortened burst is simulated, not the 300 ms
repetition (a 15 ms/100 kHz burst is 1500 pulses; pass `n_pulses` or
`burst_ms` and a matching `tstop_s` if a full burst is needed).

### Charge scale: why a decap sees volts, not millivolts

| Event | Charge per event | Relative to 0.6 µC ESD |
|---|---|---|
| IEC 61000-4-2, 4 kV / 150 pF | 0.6 µC (0.572 µC delivered by 150 ns) | 1× |
| IEC 61000-4-5, 1 kV / 2 Ω | **8.1 mC** first lobe | ≈ 1.4 × 10⁴ |
| IEC 61000-4-5, 2 kV / 2 Ω | **16.2 mC** first lobe | ≈ 2.7 × 10⁴ |
| IEC 61000-4-5, 1 kV / 12 Ω line-ground | **3.25 mC** | ≈ 5.4 × 10³ |
| IEC 61000-4-4, 1 kV | 1 µC/pulse; 75 µC per 75-pulse burst | 1.7× per pulse; 125× per burst |

The surge charge is millicoulomb-scale, not tens of microcoulombs: the
standard's 1 kV/2 Ω source is a 500 A, 8/20 µs current pulse, and the R-L-C
ring delivers about 8 mC before the current reverses.  Even the first-lobe
figure is ~10⁴× the ESD event.  That is the headroom the maintainer was
missing.

The rail excursion is the usual capacitor equation.  Neglecting source/rail
impedance and the fraction of charge that reaches the capacitor:

| Decoupling capacitor | ESD 0.6 µC | Surge 2 kV 16.2 mC | EFT 1 kV, one pulse |
|---|---|---|---|
| 100 nF | 6 V | 162 kV | 10 V |
| 1 µF | 0.6 V | 16.2 kV | 1 V |
| 10 µF | 60 mV | 1.62 kV | 0.1 V |
| 100 µF | 6 mV | 162 V | 10 mV |

A 3.3 V rail browns out when the excursion approaches a volt or so.  On a
10 µF rail that takes roughly 10–30 µC: contact ESD is 20–50× short, a
single surge is ~1000× over, and an EFT burst accumulates pulse by pulse.

### Measured decap demonstration

The vector-fitted board subcircuit drives the probe from an ideal voltage
source (the probe port is open, `Zout = 0`), so a shunt capacitor at the probe
alone cannot move that node.  The demo therefore wraps the fitted board with a
50 Ω synthetic rail impedance between the fitted probe source and the
capacitor; this is a test fixture, not a claim about a particular PCB.

With a 10 µF capacitor on that rail:

| Source | Probe excursion | Effective charge | Note |
|---|---|---|---|
| IEC 61000-4-5, 2 kV line-line | **64.5 V** at 150.7 µs | 645 µC through the rail | volts-scale |
| IEC 61000-4-2, 4 kV gun | **52.6 mV** | ≈ 0.53 µC | `Q/C = 60 mV` |

The ratio is ~1200×.  This is the brown-out mechanism in one table: the ESD
event is a millivolt ripple on the decap, the surge is a volts-scale rail
excursion.  (The absolute surge value is set by the synthetic 50 Ω rail
impedance; the order of magnitude, not the exact number, is the point.)

### API

```python
from openemc.spice import (
    EsdDeckOptions, build_esd_deck, eft_burst_source, surge_source,
)

surge = surge_source(level_kv=2.0, coupling="line_line", polarity=+1)
print(surge.metadata["expected_charge_c"])          # 0.0162 C
print(surge.metadata["expected_peak_current_a"])    # ≈ 1000 A

deck = build_esd_deck(
    board_text,
    source="surge",
    source_params={"level_kv": 2.0, "coupling": "line_line"},
    options=EsdDeckOptions(tstop_s=300e-6, tstep_s=5e-9),
)

deck = build_esd_deck(
    board_text,
    source="eft",
    source_params={"level_kv": 1.0, "rep_rate_khz": 100.0, "n_pulses": 75},
)
```

`tstop_s`/`tstep_s` can also be passed directly to `build_esd_deck` to
override the `.tran` span without rebuilding `EsdDeckOptions`.  When `options`
is omitted, the surge path defaults to 300 µs/5 ns and the EFT path to the
burst duration plus 1 µs at 1 ns.

The validation tests are in `tests/spice/test_disturbance_sources.py`
(`venv/bin/python -m pytest tests/spice/test_disturbance_sources.py -q -s`).

### Deferred

- **Coupling/decoupling networks.**  No 18 µF line-line capacitor, no
  line-ground 9 µF/10 Ω CDN, and no EFT 33 nF clamp.  The generator terminals
  are connected directly to the board port.
- **Ground-referenced surge on a real board.**  Which connector pin is the
  surge injection port and which is the return path is a scenario/port-mapping
  question; the board-level scenario wiring is a follow-up wave.
- **A truly 12 Ω line-ground CWG.**  The current implementation is the
  standard 2 Ω generator plus the 10 Ω coupling resistor, so its current
  waveshape is not 8/20.  A redesigned network (smaller `Cc`, larger `Lr`/
  `Rs2`) would preserve 8/20 at 12 Ω.
- **Repetitive surge.**  IEC 61000-4-5 is a single event (at most one per
  minute), not a burst; no repetition is modelled.
- **Surge-rated protection dynamics.**  The existing TVS overlay works, but a
  real MOV/GDT's high-current nonlinearity and a bidirectional steering path
  are not modelled.

