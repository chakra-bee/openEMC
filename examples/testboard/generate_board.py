#!/usr/bin/env python3
"""Generate the openEMC synthetic two-layer test board.

This script writes, deterministically and using only the Python standard
library, the KiCad 9 project and board files in this directory:

    testboard.kicad_pro
    testboard.kicad_pcb
    testboard_iso.kicad_pro        (isolation-control variant)
    testboard_iso.kicad_pcb
    testboard_moat.kicad_pro       (true-null variant: plane moat under the island)
    testboard_moat.kicad_pcb

The default board is intentionally simple so that it can be simulated
end-to-end: four straight top-layer traces run over a solid bottom-layer
ground plane, with a handful of stitching vias, an 8-pad SOIC-like load at the
far end and a small 2-pad termination resistor at the near end.

The ``_iso`` variant is identical except for an unconnected 6 x 6 mm F.Cu
copper island at (70, -55) ODB++ coordinates (KiCad y = 55).  The island has
no net, no via and no path to the ground plane, so it is the observation probe
of the isolation null-control experiment.

The ``_moat`` variant keeps that island *and* removes the B.Cu ground plane
from under and around it: a 14 x 14 mm opening (the 6 x 6 mm island plus a
4 mm margin on every side) is cut out of the plane.  The island therefore
floats over bare FR-4, and the only remaining coupling path is fringe field to
the distant plane edge.  That makes it the true near-zero null control.

Run with the project venv:

    venv/bin/python examples/testboard/generate_board.py

Then export ODB++ with:

    kicad-cli pcb export odb examples/testboard/testboard.kicad_pcb \
        -o examples/testboard/odb/testboard.zip
    kicad-cli pcb export odb examples/testboard/testboard_iso.kicad_pcb \
        -o examples/testboard/odb/testboard_iso.zip
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

# ---------------------------------------------------------------------------
# Board parameters (all lengths in millimetres)
# ---------------------------------------------------------------------------

BOARD_W = 100.0
BOARD_H = 80.0
BOARD_THICKNESS = 1.69  # 1.60 mm FR-4 core + 2 x 35 um Cu + 2 x 10 um mask

COPPER_THICKNESS = 0.035
DIELECTRIC_THICKNESS = 1.60
MASK_THICKNESS = 0.010

# The brief gives both "0.5 mm pitch" and y = 10, 12, 14, 16 mm.  Those are
# inconsistent (the listed coordinates are 2.0 mm apart), so the explicit
# coordinates win here.  To regenerate the tight-coupling variant, just set
# TRACE_YS = (10.0, 10.5, 11.0, 11.5); pad rows, pad heights, outlines and
# via positions are all derived from it.
TRACE_YS = (10.0, 12.0, 14.0, 16.0)
TRACE_PITCH = TRACE_YS[1] - TRACE_YS[0]
TRACE_X0 = 5.0
TRACE_X1 = 95.0
TRACE_WIDTH = 0.2
TRACE_NETS = ("SIG1", "SIG2", "SIG3", "SIG4")

# Left-end connector footprint (J1): four 0.6 x 0.3 mm SMD pads.
J1_X = 4.7
J1_Y = (TRACE_YS[0] + TRACE_YS[-1]) / 2.0
J1_PAD_SIZE = (0.6, 0.3)
J1_PAD_X = 0.0
J1_PAD_YS = tuple(y - J1_Y for y in TRACE_YS)

# Right-end SOIC-like footprint (U1): 2 rows of four 1.2 x 0.6 mm pads.
U1_X = 96.6
U1_Y = (TRACE_YS[0] + TRACE_YS[-1]) / 2.0
U1_PAD_SIZE = (1.2, min(0.6, 0.6 * TRACE_PITCH))
U1_ROW_DX = 1.0
U1_PAD_YS = tuple(y - U1_Y for y in TRACE_YS)

# Left-end termination resistor (R1): 2 pads, SIG4 to GND.
R1_X = 2.5
R1_Y = TRACE_YS[-1]
R1_PAD_SIZE = (0.8, 0.6)

# Stitching vias.
VIA_SIZE = 0.8
VIA_DRILL = 0.4
VIA_POSITIONS = (
    (7.0, 6.0),
    (10.0, 6.0),
    (7.0, 18.0),
    (10.0, 18.0),
    (98.8, TRACE_YS[0]),
    (98.8, TRACE_YS[-1]),
)

# Bottom ground plane inset from the board edge.
PLANE_INSET = 0.3

# Isolation-control variant: a floating, netless F.Cu copper island used as the
# observation probe of the null-control experiment.  Coordinates here are KiCad
# (y down); the ODB++ export places it at (70, -55).
ISO_CENTER = (70.0, 55.0)
ISO_SIZE = 6.0

# Moat variant: cut the B.Cu plane away under/around the island.  The opening is
# the island plus a 4 mm margin on every edge (a 14 x 14 mm square centred on
# the same point).  The moat spans x = 63..77, y = 48..62 in KiCad coordinates,
# well clear of the traces (which end at y = 16) and the board edge (0.3 mm
# inset), so the traces' return path is untouched.
MOAT_MARGIN = 4.0
MOAT_HALF = ISO_SIZE / 2.0 + MOAT_MARGIN
MOAT_CENTER = ISO_CENTER

NET_GND = 1
NET_SIG = {name: 2 + i for i, name in enumerate(TRACE_NETS)}

UUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "openemc/testboard")


# ---------------------------------------------------------------------------
# Small s-expression helpers
# ---------------------------------------------------------------------------


def uid(tag: str) -> str:
    """Deterministic UUID for a feature, so repeated runs produce identical files."""
    return str(uuid.uuid5(UUID_NAMESPACE, tag))


def num(value: float) -> str:
    """Format a number the way KiCad does: no trailing zeros."""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def indent(text: str, levels: int = 1) -> str:
    prefix = "\t" * levels
    return "\n".join(prefix + line if line else line for line in text.splitlines())


def pad(
    number: str,
    at: tuple[float, float],
    size: tuple[float, float],
    net: int,
    net_name: str,
    tag: str,
) -> str:
    """Emit one SMD rectangular pad (coordinates relative to its footprint)."""
    return "\n".join(
        [
            f'(pad "{number}" smd rect',
            indent(f"(at {num(at[0])} {num(at[1])})", 1),
            indent(f"(size {num(size[0])} {num(size[1])})", 1),
            indent('(layers "F.Cu" "F.Mask" "F.Paste")', 1),
            indent(f'(net {net} "{net_name}")', 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


def fp_rect(
    start: tuple[float, float],
    end: tuple[float, float],
    layer: str,
    tag: str,
    width: float = 0.12,
) -> str:
    return "\n".join(
        [
            "(fp_rect",
            indent(f"(start {num(start[0])} {num(start[1])})", 1),
            indent(f"(end {num(end[0])} {num(end[1])})", 1),
            indent("(stroke", 1),
            indent(f"(width {num(width)})", 2),
            indent("(type default)", 2),
            indent(")", 1),
            indent("(fill no)", 1),
            indent(f'(layer "{layer}")', 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


def footprint(
    ref: str,
    value: str,
    at: tuple[float, float],
    pads: list[str],
    silk: str | None = None,
    description: str = "",
    ref_at: tuple[float, float] = (0.0, -4.4),
    value_at: tuple[float, float] = (0.0, 4.4),
) -> str:
    """Emit a footprint with Reference/Value/Datasheet/Description properties."""
    lines = [
        f'(footprint "openEMC:{value}"',
        indent('(layer "F.Cu")', 1),
        indent(f'(uuid "{uid(ref + "-footprint")}")', 1),
        indent(f"(at {num(at[0])} {num(at[1])})", 1),
        indent("(attr smd)", 1),
    ]
    if description:
        lines.append(indent(f'(descr "{description}")', 1))

    lines.extend(
        [
            indent('(property "Reference" "' + ref + '"', 1),
            indent(f"(at {num(ref_at[0])} {num(ref_at[1])} 0)", 2),
            indent('(layer "F.SilkS")', 2),
            indent(f'(uuid "{uid(ref + "-ref")}")', 2),
            indent("(effects", 2),
            indent("(font", 3),
            indent("(size 1 1)", 4),
            indent("(thickness 0.15)", 4),
            indent(")", 3),
            indent(")", 2),
            indent(")", 1),
            indent('(property "Value" "' + value + '"', 1),
            indent(f"(at {num(value_at[0])} {num(value_at[1])} 0)", 2),
            indent('(layer "F.Fab")', 2),
            indent("(hide yes)", 2),
            indent(f'(uuid "{uid(ref + "-value")}")', 2),
            indent("(effects", 2),
            indent("(font", 3),
            indent("(size 1 1)", 4),
            indent("(thickness 0.15)", 4),
            indent(")", 3),
            indent(")", 2),
            indent(")", 1),
            indent('(property "Datasheet" ""', 1),
            indent("(at 0 0 0)", 2),
            indent("(unlocked yes)", 2),
            indent('(layer "F.Fab")', 2),
            indent("(hide yes)", 2),
            indent(f'(uuid "{uid(ref + "-datasheet")}")', 2),
            indent("(effects", 2),
            indent("(font", 3),
            indent("(size 1.27 1.27)", 4),
            indent("(thickness 0.15)", 4),
            indent(")", 3),
            indent(")", 2),
            indent(")", 1),
            indent('(property "Description" ""', 1),
            indent("(at 0 0 0)", 2),
            indent("(unlocked yes)", 2),
            indent('(layer "F.Fab")', 2),
            indent("(hide yes)", 2),
            indent(f'(uuid "{uid(ref + "-description")}")', 2),
            indent("(effects", 2),
            indent("(font", 3),
            indent("(size 1.27 1.27)", 4),
            indent("(thickness 0.15)", 4),
            indent(")", 3),
            indent(")", 2),
            indent(")", 1),
        ]
    )
    if silk is not None:
        lines.append(indent(silk, 1))
    for pad_text in pads:
        lines.append(indent(pad_text, 1))
    lines.append(indent("(embedded_fonts no)", 1))
    lines.append(")")
    return "\n".join(lines)


def segment(
    start: tuple[float, float],
    end: tuple[float, float],
    net: int,
    tag: str,
    width: float = TRACE_WIDTH,
) -> str:
    return "\n".join(
        [
            "(segment",
            indent(f"(start {num(start[0])} {num(start[1])})", 1),
            indent(f"(end {num(end[0])} {num(end[1])})", 1),
            indent(f"(width {num(width)})", 1),
            indent('(layer "F.Cu")', 1),
            indent(f"(net {net})", 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


def via(at: tuple[float, float], tag: str) -> str:
    return "\n".join(
        [
            "(via",
            indent(f"(at {num(at[0])} {num(at[1])})", 1),
            indent(f"(size {num(VIA_SIZE)})", 1),
            indent(f"(drill {num(VIA_DRILL)})", 1),
            indent('(layers "F.Cu" "B.Cu")', 1),
            indent(f"(net {NET_GND})", 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


def gr_poly_rect(
    start: tuple[float, float],
    end: tuple[float, float],
    layer: str,
    tag: str,
) -> str:
    """Emit a filled graphic rectangle (solid copper when *layer* is copper)."""
    return "\n".join(
        [
            "(gr_poly",
            indent("(pts", 1),
            indent(
                f"(xy {num(start[0])} {num(start[1])}) "
                f"(xy {num(end[0])} {num(start[1])}) "
                f"(xy {num(end[0])} {num(end[1])}) "
                f"(xy {num(start[0])} {num(end[1])})",
                2,
            ),
            indent(")", 1),
            indent("(stroke", 1),
            indent("(width 0)", 2),
            indent("(type default)", 2),
            indent(")", 1),
            indent("(fill yes)", 1),
            indent(f'(layer "{layer}")', 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


def ground_zone_rect(
    start: tuple[float, float],
    end: tuple[float, float],
    tag: str,
    priority: int | None = None,
) -> str:
    """Emit one solid B.Cu GND zone covering the rectangle *start*-*end*."""
    pts = (
        f"(xy {num(start[0])} {num(start[1])}) "
        f"(xy {num(end[0])} {num(start[1])}) "
        f"(xy {num(end[0])} {num(end[1])}) "
        f"(xy {num(start[0])} {num(end[1])})"
    )
    header = [
        "(zone",
        indent(f"(net {NET_GND})", 1),
        indent('(net_name "GND")', 1),
        indent('(layer "B.Cu")', 1),
        indent(f'(uuid "{uid(tag)}")', 1),
        indent("(hatch edge 0.5)", 1),
    ]
    if priority is not None:
        header.append(indent(f"(priority {priority})", 1))
    return "\n".join(
        [
            *header,
            indent("(connect_pads", 1),
            indent("(clearance 0.5)", 2),
            indent(")", 1),
            indent("(min_thickness 0.25)", 1),
            indent("(filled_areas_thickness no)", 1),
            indent("(fill yes", 1),
            indent("(thermal_gap 0.5)", 2),
            indent("(thermal_bridge_width 0.5)", 2),
            indent(")", 1),
            indent("(polygon", 1),
            indent("(pts", 2),
            indent(f"{pts}", 3),
            indent(")", 2),
            indent(")", 1),
            indent("(filled_polygon", 1),
            indent('(layer "B.Cu")', 2),
            indent("(pts", 2),
            indent(f"{pts}", 3),
            indent(")", 2),
            indent(")", 1),
            ")",
        ]
    )


def edge_line(
    start: tuple[float, float],
    end: tuple[float, float],
    tag: str,
) -> str:
    return "\n".join(
        [
            "(gr_line",
            indent(f"(start {num(start[0])} {num(start[1])})", 1),
            indent(f"(end {num(end[0])} {num(end[1])})", 1),
            indent("(stroke", 1),
            indent("(width 0.05)", 2),
            indent("(type default)", 2),
            indent(")", 1),
            indent('(layer "Edge.Cuts")', 1),
            indent(f'(uuid "{uid(tag)}")', 1),
            ")",
        ]
    )


# ---------------------------------------------------------------------------
# Board construction
# ---------------------------------------------------------------------------


def build_pcb(iso: bool = False, moat: bool = False) -> str:
    # --- footprints -------------------------------------------------------
    j1_pads = [
        pad(
            str(i + 1),
            (J1_PAD_X, J1_PAD_YS[i]),
            J1_PAD_SIZE,
            NET_SIG[TRACE_NETS[i]],
            TRACE_NETS[i],
            f"J1-pad{i + 1}",
        )
        for i in range(4)
    ]
    j1_silk = fp_rect(
        (-0.5, J1_PAD_YS[0] - 0.35),
        (0.5, J1_PAD_YS[-1] + 0.35),
        "F.SilkS",
        "J1-silk",
    )
    j1 = footprint(
        "J1",
        "Conn_01x04_Test",
        (J1_X, J1_Y),
        j1_pads,
        j1_silk,
        f"Four 0.6 x 0.3 mm SMD launch pads on {TRACE_PITCH:.1f} mm pitch",
    )

    u1_pads = []
    for i in range(4):
        u1_pads.append(
            pad(
                str(i + 1),
                (-U1_ROW_DX, U1_PAD_YS[i]),
                U1_PAD_SIZE,
                NET_SIG[TRACE_NETS[i]],
                TRACE_NETS[i],
                f"U1-pad{i + 1}",
            )
        )
    for i in range(4):
        u1_pads.append(
            pad(
                str(i + 5),
                (U1_ROW_DX, U1_PAD_YS[i]),
                U1_PAD_SIZE,
                NET_GND,
                "GND",
                f"U1-pad{i + 5}",
            )
        )
    u1_silk = fp_rect(
        (-0.3, U1_PAD_YS[0] - 0.8),
        (0.3, U1_PAD_YS[-1] + 0.8),
        "F.SilkS",
        "U1-silk",
    )
    u1 = footprint(
        "U1",
        "SOIC-8_Test",
        (U1_X, U1_Y),
        u1_pads,
        u1_silk,
        "Manual SOIC-8-like load: four signal pads left, four GND pads right",
    )

    r1_pads = [
        pad("1", (-0.6, 0.0), R1_PAD_SIZE, NET_GND, "GND", "R1-pad1"),
        pad("2", (0.6, 0.0), R1_PAD_SIZE, NET_SIG["SIG4"], "SIG4", "R1-pad2"),
    ]
    r1_silk = fp_rect(
        (-0.15, -0.25),
        (0.15, 0.25),
        "F.SilkS",
        "R1-silk",
        0.1,
    )
    r1 = footprint(
        "R1",
        "R_Termination_Test",
        (R1_X, R1_Y),
        r1_pads,
        r1_silk,
        "Optional SIG4-to-GND termination resistor",
        ref_at=(0.0, -1.2),
        value_at=(0.0, 1.2),
    )

    # --- top-layer routing ------------------------------------------------
    segments: list[str] = []
    for i, y in enumerate(TRACE_YS):
        segments.append(
            segment(
                (TRACE_X0, y),
                (TRACE_X1, y),
                NET_SIG[TRACE_NETS[i]],
                f"trace-{TRACE_NETS[i]}",
            )
        )
    # SIG4 continues from R1 pad 2 to the J1 launch pad.
    segments.append(
        segment(
            (3.5, R1_Y), (4.4, R1_Y), NET_SIG["SIG4"], "trace-SIG4-R1-stub"
        )
    )
    # GND return/stitching copper on the top layer.
    gnd_segments = [
        segment((1.9, R1_Y + 0.3), (1.9, 18.0), NET_GND, "gnd-R1-down"),
        segment((1.9, 18.0), (10.0, 18.0), NET_GND, "gnd-rail-y18"),
        segment((7.0, 6.0), (10.0, 6.0), NET_GND, "gnd-rail-y6"),
    ]
    for i, y in enumerate(TRACE_YS):
        gnd_segments.append(
            segment((98.2, y), (98.8, y), NET_GND, f"gnd-U1-{i + 1}")
        )
    gnd_segments.append(
        segment(
            (98.8, TRACE_YS[0]),
            (98.8, TRACE_YS[-1]),
            NET_GND,
            "gnd-rail-U1",
        )
    )
    segments.extend(gnd_segments)

    # --- vias -------------------------------------------------------------
    vias = [
        via(pos, f"via-{i + 1}") for i, pos in enumerate(VIA_POSITIONS)
    ]

    # --- edge cuts --------------------------------------------------------
    edge_cuts = [
        edge_line((0.0, 0.0), (BOARD_W, 0.0), "edge-top"),
        edge_line((BOARD_W, 0.0), (BOARD_W, BOARD_H), "edge-right"),
        edge_line((BOARD_W, BOARD_H), (0.0, BOARD_H), "edge-bottom"),
        edge_line((0.0, BOARD_H), (0.0, 0.0), "edge-left"),
    ]

    # --- bottom ground plane zone ----------------------------------------
    x0 = PLANE_INSET
    y0 = PLANE_INSET
    x1 = BOARD_W - PLANE_INSET
    y1 = BOARD_H - PLANE_INSET
    # The default/iso board has one solid plane.  The moat variant splits it
    # into four abutting GND zones that tile the same rectangle except for a
    # 14 x 14 mm opening centred on the island.  Splitting (rather than relying
    # on a zone cutout) is deliberate: KiCad exports a cutout as one *fractured*
    # contour with a zero-width slit, and openEMC's EM extraction drops
    # explicitly-marked holes inside a surface.  Four simple rectangular
    # surfaces survive the ODB++ -> EM path unambiguously.
    if moat:
        mx0 = MOAT_CENTER[0] - MOAT_HALF
        mx1 = MOAT_CENTER[0] + MOAT_HALF
        my0 = MOAT_CENTER[1] - MOAT_HALF
        my1 = MOAT_CENTER[1] + MOAT_HALF
        # Distinct priorities keep KiCad DRC happy about the abutting zone
        # boundaries (same-priority intersecting zones are an error).
        zones = [
            ground_zone_rect((x0, y0), (x1, my0), "gnd-plane-top", 4),
            ground_zone_rect((x0, my1), (x1, y1), "gnd-plane-bottom", 3),
            ground_zone_rect((x0, my0), (mx0, my1), "gnd-plane-left", 1),
            ground_zone_rect((mx1, my0), (x1, my1), "gnd-plane-right", 2),
        ]
    else:
        zones = [ground_zone_rect((x0, y0), (x1, y1), "gnd-plane")]

    # --- assemble ---------------------------------------------------------
    nets = "\n".join(
        [
            f'(net {NET_GND} "GND")',
            *[f'(net {NET_SIG[name]} "{name}")' for name in TRACE_NETS],
        ]
    )

    stackup = "\n".join(
        [
            "(stackup",
            indent('(layer "F.SilkS"', 1),
            indent('(type "Top Silk Screen")', 2),
            indent(")", 1),
            indent('(layer "F.Paste"', 1),
            indent('(type "Top Solder Paste")', 2),
            indent(")", 1),
            indent('(layer "F.Mask"', 1),
            indent('(type "Top Solder Mask")', 2),
            indent('(color "Green")', 2),
            indent(f"(thickness {num(MASK_THICKNESS)})", 2),
            indent(")", 1),
            indent('(layer "F.Cu"', 1),
            indent('(type "copper")', 2),
            indent(f"(thickness {num(COPPER_THICKNESS)})", 2),
            indent(")", 1),
            indent('(layer "dielectric 1"', 1),
            indent('(type "core")', 2),
            indent(f"(thickness {num(DIELECTRIC_THICKNESS)})", 2),
            indent('(material "FR4")', 2),
            indent("(epsilon_r 4.5)", 2),
            indent("(loss_tangent 0.02)", 2),
            indent(")", 1),
            indent('(layer "B.Cu"', 1),
            indent('(type "copper")', 2),
            indent(f"(thickness {num(COPPER_THICKNESS)})", 2),
            indent(")", 1),
            indent('(layer "B.Mask"', 1),
            indent('(type "Bottom Solder Mask")', 2),
            indent('(color "Green")', 2),
            indent(f"(thickness {num(MASK_THICKNESS)})", 2),
            indent(")", 1),
            indent('(layer "B.Paste"', 1),
            indent('(type "Bottom Solder Paste")', 2),
            indent(")", 1),
            indent('(layer "B.SilkS"', 1),
            indent('(type "Bottom Silk Screen")', 2),
            indent(")", 1),
            indent('(copper_finish "None")', 1),
            indent("(dielectric_constraints no)", 1),
            ")",
        ]
    )

    layers = "\n".join(
        [
            "(layers",
            indent('(0 "F.Cu" signal)', 1),
            indent('(2 "B.Cu" signal)', 1),
            indent('(13 "F.Paste" user)', 1),
            indent('(15 "B.Paste" user)', 1),
            indent('(5 "F.SilkS" user "F.Silkscreen")', 1),
            indent('(7 "B.SilkS" user "B.Silkscreen")', 1),
            indent('(1 "F.Mask" user)', 1),
            indent('(3 "B.Mask" user)', 1),
            indent('(25 "Edge.Cuts" user)', 1),
            indent('(31 "F.CrtYd" user "F.Courtyard")', 1),
            indent('(29 "B.CrtYd" user "B.Courtyard")', 1),
            indent('(35 "F.Fab" user)', 1),
            indent('(33 "B.Fab" user)', 1),
            ")",
        ]
    )

    title_block = "\n".join(
        [
            "(title_block",
            indent('(title "openEMC synthetic 2-layer test board")', 1),
            indent('(date "2026-12-13")', 1),
            indent('(rev "M0")', 1),
            indent('(company "openEMC")', 1),
            indent('(comment 1 "Four straight 0.2 mm traces over a solid B.Cu GND plane")', 1),
            indent(
                '(comment 2 "Stitching vias near the launch end; optional SIG4 termination")',
                1,
            ),
            ")",
        ]
    )

    extra_copper: list[str] = []
    if iso or moat:
        half = ISO_SIZE / 2.0
        extra_copper.append(
            gr_poly_rect(
                (ISO_CENTER[0] - half, ISO_CENTER[1] - half),
                (ISO_CENTER[0] + half, ISO_CENTER[1] + half),
                "F.Cu",
                "iso-island",
            )
        )

    body = "\n\n".join(
        [
            title_block,
            layers,
            "\n".join(
                [
                    "(setup",
                    indent(stackup, 1),
                    indent("(pad_to_mask_clearance 0)", 1),
                    indent("(allow_soldermask_bridges_in_footprints no)", 1),
                    indent("(tenting front back)", 1),
                    ")",
                ]
            ),
            '(net 0 "")',
            nets,
            j1,
            u1,
            r1,
            *edge_cuts,
            *vias,
            *segments,
            *extra_copper,
            *zones,
        ]
    )

    return "\n".join(
        [
            "(kicad_pcb",
            indent("(version 20241229)", 1),
            indent('(generator "openemc-generate_board.py")', 1),
            indent('(generator_version "9.0")', 1),
            indent("(general", 1),
            indent(f"(thickness {num(BOARD_THICKNESS)})", 2),
            indent("(legacy_teardrops no)", 2),
            indent(")", 1),
            indent('(paper "A4")', 1),
            indent(body, 1),
            indent("(embedded_fonts no)", 1),
            ")",
            "",
        ]
    )


def build_project(filename: str = "testboard.kicad_pro") -> dict:
    return {
        "board": {
            "3dviewports": [],
            "design_settings": {
                "defaults": {
                    "board_outline_line_width": 0.05,
                    "copper_line_width": 0.2,
                    "silk_line_width": 0.12,
                    "silk_text_size_h": 1.0,
                    "silk_text_size_v": 1.0,
                    "silk_text_thickness": 0.15,
                    "zones": {"45_degree_only": True, "min_clearance": 0.0},
                },
                "meta": {"version": 2},
                "rule_severities": {},
            },
            "layer_presets": [],
            "viewports": [],
        },
        "libraries": {"pinned_footprint_libs": [], "pinned_symbol_libs": []},
        "meta": {"filename": filename, "version": 1},
        "net_settings": {
            "classes": [
                {
                    "bus_width": 12,
                    "clearance": 0.2,
                    "diff_pair_gap": 0.25,
                    "diff_pair_via_gap": 0.25,
                    "diff_pair_width": 0.2,
                    "line_style": 0,
                    "microvia_diameter": 0.3,
                    "microvia_drill": 0.1,
                    "name": "Default",
                    "pcb_color": "rgba(0, 0, 0, 0.000)",
                    "priority": 2147483647,
                    "schematic_color": "rgba(0, 0, 0, 0.000)",
                    "track_width": 0.2,
                    "via_diameter": 0.8,
                    "via_drill": 0.4,
                    "wire_width": 6,
                }
            ],
            "meta": {"version": 3},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": [],
        },
        "sheets": [],
        "text_variables": {},
    }


def main() -> None:
    here = Path(__file__).resolve().parent
    pcb_path = here / "testboard.kicad_pcb"
    pro_path = here / "testboard.kicad_pro"
    iso_pcb_path = here / "testboard_iso.kicad_pcb"
    iso_pro_path = here / "testboard_iso.kicad_pro"
    moat_pcb_path = here / "testboard_moat.kicad_pcb"
    moat_pro_path = here / "testboard_moat.kicad_pro"

    pcb_path.write_text(build_pcb(), encoding="utf-8")
    pro_path.write_text(
        json.dumps(build_project(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {pcb_path}")
    print(f"wrote {pro_path}")

    iso_pcb_path.write_text(build_pcb(iso=True), encoding="utf-8")
    iso_pro_path.write_text(
        json.dumps(build_project("testboard_iso.kicad_pro"), indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {iso_pcb_path}")
    print(f"wrote {iso_pro_path}")

    moat_pcb_path.write_text(build_pcb(moat=True), encoding="utf-8")
    moat_pro_path.write_text(
        json.dumps(build_project("testboard_moat.kicad_pro"), indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {moat_pcb_path}")
    print(f"wrote {moat_pro_path}")


if __name__ == "__main__":
    main()
