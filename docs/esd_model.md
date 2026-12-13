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
