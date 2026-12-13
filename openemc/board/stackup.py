"""Physical stackup abstraction built from an ODB++ board.

ODB++ matrix rows are ordered *top to bottom* and often omit thickness and
dielectric properties (KiCad's exporter does).  This module turns those rows
into a small, ordered, z-aware build:

* :class:`MetalLayer` -- copper foils with a z span in millimetres.
* :class:`DielectricLayer` -- cores/prepregs with ``epsilon_r``/``tan_delta``.
* :class:`SolderMaskLayer` -- mask layers (kept separate from the core).
* :class:`Stackup` -- the complete build, with ``z=0`` at the bottom of the
  lowest layer and ``+z`` pointing up.

Coordinates are millimetres.  Dielectric constants are relative and loss
tangents are dimensionless.  Missing data is filled by
:func:`stackup_from_board`; every substitution is recorded in the returned
notes so the caller can surface it to the user.

A 4-metal-layer board whose exporter omitted *all* dielectric thicknesses
would otherwise receive a 1.6 mm dielectric in **each** of its three gaps
(4.8 mm of dielectric).  Instead, gaps without thickness data use
:data:`FOUR_LAYER_PRESET_DIELECTRICS`, a documented JLCPCB-style 1.6 mm
four-layer build (35 um foils, 0.2104 / 1.065 / 0.2104 mm dielectrics).  The
two-layer default path is unchanged.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from openemc.odb.model import Board, Layer, LayerType

from .materials import COPPER, DEFAULT_LIBRARY, SOLDERMASK, MaterialLibrary

#: Fallback thickness for a copper foil (35 um, 1 oz copper).
DEFAULT_COPPER_THICKNESS = 0.035

#: Fallback dielectric thickness of a 2-layer board (1.6 mm FR-4 core).
DEFAULT_DIELECTRIC_THICKNESS = 1.6

#: Fallback solder-mask thickness (10 um per side).
DEFAULT_SOLDER_MASK_THICKNESS = 0.010

#: Dielectric thicknesses (mm, ordered top to bottom) of the standard 1.6 mm
#: 4-layer preset.  These are the JLCPCB ``JLC04161H-7628`` numbers and also
#: the values carried by the HackRF One export: 0.2104 mm prepreg, 1.065 mm
#: core, 0.2104 mm prepreg.  Together with four 35 um foils the copper plus
#: dielectric build is 1.626 mm (1.646 mm including the default 10 um masks),
#: i.e. the customary 1.6 mm nominal finished thickness.
FOUR_LAYER_PRESET_DIELECTRICS = (0.2104, 1.065, 0.2104)


@dataclass(frozen=True)
class MetalLayer:
    """A copper layer with a z span in millimetres."""

    name: str
    zmin: float
    zmax: float
    material: str = "copper"
    conductivity: float = 5.8e7

    @property
    def thickness(self) -> float:
        """Copper thickness in millimetres."""

        return self.zmax - self.zmin

    @property
    def center_z(self) -> float:
        """Mid-plane height in millimetres."""

        return (self.zmin + self.zmax) / 2.0

    @property
    def z_span(self) -> tuple[float, float]:
        """``(zmin, zmax)`` in millimetres."""

        return (self.zmin, self.zmax)


@dataclass(frozen=True)
class DielectricLayer:
    """A dielectric layer (core or prepreg) with a z span in millimetres."""

    name: str
    zmin: float
    zmax: float
    epsilon_r: float = 4.5
    loss_tangent: float = 0.02
    material: str = "FR-4"

    @property
    def er(self) -> float:
        """Alias for :attr:`epsilon_r` (relative permittivity)."""

        return self.epsilon_r

    @property
    def tand(self) -> float:
        """Alias for :attr:`loss_tangent`."""

        return self.loss_tangent

    @property
    def thickness(self) -> float:
        """Dielectric thickness in millimetres."""

        return self.zmax - self.zmin

    @property
    def center_z(self) -> float:
        """Mid-plane height in millimetres."""

        return (self.zmin + self.zmax) / 2.0

    @property
    def z_span(self) -> tuple[float, float]:
        """``(zmin, zmax)`` in millimetres."""

        return (self.zmin, self.zmax)


@dataclass(frozen=True)
class SolderMaskLayer:
    """A solder-mask layer with a z span in millimetres."""

    name: str
    zmin: float
    zmax: float
    epsilon_r: float = 3.5
    loss_tangent: float = 0.02
    material: str = "soldermask"

    @property
    def er(self) -> float:
        """Alias for :attr:`epsilon_r` (relative permittivity)."""

        return self.epsilon_r

    @property
    def tand(self) -> float:
        """Alias for :attr:`loss_tangent`."""

        return self.loss_tangent

    @property
    def thickness(self) -> float:
        """Mask thickness in millimetres."""

        return self.zmax - self.zmin

    @property
    def center_z(self) -> float:
        """Mid-plane height in millimetres."""

        return (self.zmin + self.zmax) / 2.0

    @property
    def z_span(self) -> tuple[float, float]:
        """``(zmin, zmax)`` in millimetres."""

        return (self.zmin, self.zmax)


StackupLayer = MetalLayer | DielectricLayer | SolderMaskLayer


@dataclass(frozen=True)
class Stackup:
    """An ordered, z-aware board build.

    Layers are stored bottom-up (increasing ``z``).  The bottom of the lowest
    layer is ``z=0``; the top of the highest layer is :attr:`total_thickness`.
    """

    metal_layers: tuple[MetalLayer, ...] = ()
    dielectrics: tuple[DielectricLayer, ...] = ()
    soldermasks: tuple[SolderMaskLayer, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def build(self) -> tuple[StackupLayer, ...]:
        """All layers sorted bottom-up by their lower z coordinate."""

        layers: list[StackupLayer] = [
            *self.metal_layers,
            *self.dielectrics,
            *self.soldermasks,
        ]
        return tuple(sorted(layers, key=lambda layer: (layer.zmin, layer.zmax)))

    @property
    def layers(self) -> tuple[StackupLayer, ...]:
        """Alias for :attr:`build` (all layers, bottom-up)."""

        return self.build

    @property
    def copper_layers(self) -> tuple[MetalLayer, ...]:
        """Alias for :attr:`metal_layers` (all conductors are copper here)."""

        return self.metal_layers

    @property
    def total_thickness(self) -> float:
        """Finished board thickness in millimetres (mask inclusive, if present)."""

        layers = self.build
        if not layers:
            return 0.0
        return max(layer.zmax for layer in layers) - min(layer.zmin for layer in layers)

    @property
    def thickness(self) -> float:
        """Alias for :attr:`total_thickness` in millimetres."""

        return self.total_thickness

    @property
    def zmin(self) -> float:
        """Lower z bound of the build in millimetres."""

        layers = self.build
        return min((layer.zmin for layer in layers), default=0.0)

    @property
    def zmax(self) -> float:
        """Upper z bound of the build in millimetres."""

        layers = self.build
        return max((layer.zmax for layer in layers), default=0.0)

    def __iter__(self) -> Iterator[StackupLayer]:
        return iter(self.build)

    def __len__(self) -> int:
        return len(self.build)

    def metal_layer(self, name: str) -> MetalLayer | None:
        """Return the named copper layer, case-insensitively, or ``None``."""

        wanted = name.casefold()
        for layer in self.metal_layers:
            if layer.name.casefold() == wanted:
                return layer
        return None

    def dielectric_at(self, z: float) -> DielectricLayer | None:
        """Return the dielectric containing height *z* in millimetres."""

        for layer in self.dielectrics:
            if layer.zmin <= z <= layer.zmax:
                return layer
        return None

    def dielectrics_at(self, z: float) -> DielectricLayer | None:
        """Alias for :meth:`dielectric_at`."""

        return self.dielectric_at(z)

    def layer(self, name: str) -> StackupLayer | None:
        """Return any named layer (metal, dielectric or mask), case-insensitively."""

        wanted = name.casefold()
        for layer in self.build:
            if layer.name.casefold() == wanted:
                return layer
        return None

    def z_span(self, name: str) -> tuple[float, float] | None:
        """Return the ``(zmin, zmax)`` span of a named layer, or ``None``."""

        layer = self.layer(name)
        if layer is None:
            return None
        return layer.z_span

    def z_center(self, name: str) -> float | None:
        """Return the mid-plane height of a named layer, or ``None``."""

        layer = self.layer(name)
        if layer is None:
            return None
        return layer.center_z


@dataclass(frozen=True)
class StackupDefaults:
    """Values used to fill stackup fields that an exporter omitted.

    All thicknesses are millimetres.  ``dielectric_thickness`` is the *total*
    dielectric thickness used for a gap between two copper layers whose
    dielectric rows carry no thickness; it is split evenly when a gap has more
    than one dielectric row.
    """

    copper_thickness: float = DEFAULT_COPPER_THICKNESS
    dielectric_thickness: float = DEFAULT_DIELECTRIC_THICKNESS
    dielectric_constant: float = 4.5
    loss_tangent: float = 0.02
    solder_mask_thickness: float = DEFAULT_SOLDER_MASK_THICKNESS
    solder_mask_dielectric_constant: float = 3.5
    solder_mask_loss_tangent: float = 0.02
    copper_material: str = "copper"
    dielectric_material: str = "FR-4"
    solder_mask_material: str = "soldermask"
    library: MaterialLibrary = field(default_factory=lambda: DEFAULT_LIBRARY)


@dataclass(frozen=True)
class _LayerSpec:
    """Internal top-down layer description before z coordinates are assigned."""

    kind: str  # "metal" | "dielectric" | "soldermask"
    name: str
    thickness: float
    material: str
    epsilon_r: float | None = None
    loss_tangent: float | None = None
    conductivity: float | None = None


def _default_stackup(defaults: StackupDefaults) -> Stackup:
    """Build a mask-less 2-layer fallback stackup (35 um / 1.6 mm / 35 um)."""

    copper = defaults.copper_thickness
    dielectric = defaults.dielectric_thickness
    copper_material = defaults.library.get(defaults.copper_material) or COPPER
    return Stackup(
        metal_layers=(
            MetalLayer(
                name="B.CU",
                zmin=0.0,
                zmax=copper,
                material=copper_material.name,
                conductivity=copper_material.conductivity,
            ),
            MetalLayer(
                name="F.CU",
                zmin=copper + dielectric,
                zmax=copper + dielectric + copper,
                material=copper_material.name,
                conductivity=copper_material.conductivity,
            ),
        ),
        dielectrics=(
            DielectricLayer(
                name="FR-4",
                zmin=copper,
                zmax=copper + dielectric,
                epsilon_r=defaults.dielectric_constant,
                loss_tangent=defaults.loss_tangent,
                material=defaults.dielectric_material,
            ),
        ),
    )


#: The canonical 2-layer fallback: 35 um copper / 1.6 mm FR-4 / 35 um copper.
DEFAULT_STACKUP = _default_stackup(StackupDefaults())


def _positive(value: float | None) -> float | None:
    """Return *value* if it is a usable positive length/property, else ``None``."""

    if value is None:
        return None
    numeric = float(value)
    return numeric if numeric > 0.0 else None


def _copper_spec(row: Layer, defaults: StackupDefaults, notes: list[str]) -> _LayerSpec:
    thickness = _positive(row.thickness)
    if thickness is None:
        thickness = defaults.copper_thickness
        notes.append(f"copper layer {row.name!r} has no thickness; using {thickness:.3f} mm")

    material_name = row.material or defaults.copper_material
    material = defaults.library.get(material_name, warnings=notes) if row.material else None
    if material is None:
        material = COPPER
    return _LayerSpec(
        kind="metal",
        name=row.name,
        thickness=thickness,
        material=material.name,
        conductivity=material.conductivity,
    )


def _dielectric_specs(
    rows: list[Layer],
    *,
    gap: int,
    top_copper: str,
    bottom_copper: str,
    defaults: StackupDefaults,
    notes: list[str],
    preset_total: float | None = None,
) -> list[_LayerSpec]:
    """Turn the dielectric rows of one copper gap into top-down layer specs.

    *preset_total*, when given, replaces ``defaults.dielectric_thickness`` as
    the total thickness assigned to a gap that carries no thickness data (the
    4-layer preset below).  Known row thicknesses always win.
    """

    fallback_total = preset_total if preset_total is not None else defaults.dielectric_thickness
    if not rows:
        name = f"DIELECTRIC_{gap + 1}"
        notes.append(
            f"no dielectric defined between {top_copper!r} and {bottom_copper!r}; "
            f"inserting {fallback_total:.3f} mm {defaults.dielectric_material}"
        )
        return [
            _LayerSpec(
                kind="dielectric",
                name=name,
                thickness=fallback_total,
                material=defaults.dielectric_material,
                epsilon_r=defaults.dielectric_constant,
                loss_tangent=defaults.loss_tangent,
            )
        ]

    known = [thickness for row in rows if (thickness := _positive(row.thickness)) is not None]
    if not known:
        share = fallback_total / len(rows)
        fallback_thicknesses = [share] * len(rows)
        notes.append(
            f"dielectric gap between {top_copper!r} and {bottom_copper!r} has no "
            f"thickness; splitting {fallback_total:.3f} mm over "
            f"{len(rows)} layer(s)"
        )
    else:
        mean_known = sum(known) / len(known)
        fallback_thicknesses = [
            thickness if (thickness := _positive(row.thickness)) is not None else mean_known
            for row in rows
        ]
        if len(known) != len(rows):
            notes.append(
                f"dielectric gap between {top_copper!r} and {bottom_copper!r} has "
                f"missing thickness; using the mean of known layers ({mean_known:.3f} mm)"
            )

    specs: list[_LayerSpec] = []
    for row, thickness in zip(rows, fallback_thicknesses, strict=True):
        material = defaults.library.get(row.material, warnings=notes) if row.material else None
        if material is None:
            material_name = defaults.dielectric_material
            material_er = defaults.dielectric_constant
            material_tand = defaults.loss_tangent
        else:
            material_name = material.name
            material_er = material.epsilon_r
            material_tand = material.loss_tangent

        epsilon_r = _positive(row.dielectric_constant)
        if epsilon_r is None:
            epsilon_r = material_er
            notes.append(
                f"dielectric layer {row.name!r} has no dielectric constant; "
                f"using {epsilon_r:g} ({material_name})"
            )

        loss_tangent = row.loss_tangent
        if loss_tangent is None:
            loss_tangent = material_tand
            notes.append(
                f"dielectric layer {row.name!r} has no loss tangent; "
                f"using {loss_tangent:g} ({material_name})"
            )

        if row.material is None:
            notes.append(
                f"dielectric layer {row.name!r} has no material; "
                f"assuming {defaults.dielectric_material!r}"
            )

        specs.append(
            _LayerSpec(
                kind="dielectric",
                name=row.name or f"DIELECTRIC_{gap + 1}",
                thickness=thickness,
                material=material_name,
                epsilon_r=float(epsilon_r),
                loss_tangent=float(loss_tangent),
            )
        )
    return specs


def _mask_spec(row: Layer, defaults: StackupDefaults, notes: list[str]) -> _LayerSpec:
    thickness = _positive(row.thickness)
    if thickness is None:
        thickness = defaults.solder_mask_thickness
        notes.append(f"solder-mask layer {row.name!r} has no thickness; using {thickness:.3f} mm")

    epsilon_r = _positive(row.dielectric_constant)
    if epsilon_r is None:
        epsilon_r = defaults.solder_mask_dielectric_constant
        notes.append(
            f"solder-mask layer {row.name!r} has no dielectric constant; using {epsilon_r:g}"
        )

    loss_tangent = row.loss_tangent
    if loss_tangent is None:
        loss_tangent = defaults.solder_mask_loss_tangent
        notes.append(f"solder-mask layer {row.name!r} has no loss tangent; using {loss_tangent:g}")

    if row.material is None:
        notes.append(
            f"solder-mask layer {row.name!r} has no material; "
            f"assuming {defaults.solder_mask_material!r}"
        )

    material_name = row.material or defaults.solder_mask_material
    material = defaults.library.get(material_name, warnings=notes) if row.material else None
    if material is None:
        material = SOLDERMASK
    return _LayerSpec(
        kind="soldermask",
        name=row.name,
        thickness=thickness,
        material=material.name,
        epsilon_r=float(epsilon_r),
        loss_tangent=float(loss_tangent),
    )


def _coerce_defaults(defaults: StackupDefaults | Stackup | None) -> StackupDefaults:
    """Accept either a defaults object or a concrete fallback stackup."""

    if defaults is None:
        return StackupDefaults()
    if isinstance(defaults, StackupDefaults):
        return defaults
    if not isinstance(defaults, Stackup):
        raise TypeError(
            "defaults must be a StackupDefaults, a fallback Stackup, or None "
            f"(got {type(defaults).__name__})"
        )

    base = StackupDefaults()
    metals = defaults.metal_layers
    dielectrics = defaults.dielectrics
    masks = defaults.soldermasks
    copper_thickness = metals[0].thickness if metals else base.copper_thickness
    dielectric_thickness = (
        sum(layer.thickness for layer in dielectrics) if dielectrics else base.dielectric_thickness
    )
    return replace(
        base,
        copper_thickness=copper_thickness,
        dielectric_thickness=dielectric_thickness,
        dielectric_constant=(dielectrics[0].epsilon_r if dielectrics else base.dielectric_constant),
        loss_tangent=(dielectrics[0].loss_tangent if dielectrics else base.loss_tangent),
        solder_mask_thickness=(masks[0].thickness if masks else base.solder_mask_thickness),
        solder_mask_dielectric_constant=(
            masks[0].epsilon_r if masks else base.solder_mask_dielectric_constant
        ),
        solder_mask_loss_tangent=(
            masks[0].loss_tangent if masks else base.solder_mask_loss_tangent
        ),
    )


def stackup_from_board(
    board: Board,
    defaults: StackupDefaults | Stackup | None = None,
) -> tuple[Stackup, list[str]]:
    """Build a :class:`Stackup` from an ODB++ ``Board``.

    The physical matrix rows (``board.stackup``) are collapsed into a simple
    copper/dielectric/mask build.  Unknown thicknesses and dielectric
    properties are filled from *defaults*; every substitution is recorded in
    the returned notes.  The same notes are also stored in
    ``Stackup.notes``.  *defaults* may be a :class:`StackupDefaults` or a
    concrete fallback :class:`Stackup` such as :data:`DEFAULT_STACKUP`.

    Boards with fewer than two copper rows fall back to :data:`DEFAULT_STACKUP`.
    """

    defaults = _coerce_defaults(defaults)
    notes: list[str] = []

    ordered = [
        layer
        for _, layer in sorted(enumerate(board.stackup), key=lambda item: (item[1].row, item[0]))
    ]
    copper_rows = [layer for layer in ordered if layer.is_copper]
    copper_positions = [index for index, layer in enumerate(ordered) if layer.is_copper]

    if len(copper_rows) < 2:
        notes.append(
            "board stackup has fewer than two copper layers; using the default "
            "2-layer build (35 um Cu / 1.6 mm FR-4 / 35 um Cu)"
        )
        fallback = _default_stackup(defaults)
        return Stackup(
            metal_layers=fallback.metal_layers,
            dielectrics=fallback.dielectrics,
            soldermasks=fallback.soldermasks,
            notes=tuple(notes),
        ), notes

    # Dielectric rows belong to the gap between the copper row above and below.
    gap_dielectrics: list[list[Layer]] = [[] for _ in range(len(copper_rows) - 1)]
    for index, layer in enumerate(ordered):
        if not layer.is_dielectric:
            continue
        gap = bisect_left(copper_positions, index) - 1
        if 0 <= gap < len(gap_dielectrics):
            gap_dielectrics[gap].append(layer)
        else:
            notes.append(
                f"dielectric layer {layer.name!r} lies outside the copper build; ignoring it"
            )

    top_masks: list[Layer] = []
    bottom_masks: list[Layer] = []
    for index, layer in enumerate(ordered):
        if layer.type is not LayerType.SOLDER_MASK:
            continue
        if index < copper_positions[0]:
            top_masks.append(layer)
        elif index > copper_positions[-1]:
            bottom_masks.append(layer)
        else:
            notes.append(
                f"solder-mask layer {layer.name!r} lies between copper layers; ignoring it"
            )

    # Build the stack top-down, then assign z from the bottom up.
    top_down: list[_LayerSpec] = []
    top_down.extend(_mask_spec(layer, defaults, notes) for layer in top_masks)

    copper_names = [row.name for row in copper_rows]
    copper_specs = [_copper_spec(row, defaults, notes) for row in copper_rows]

    four_layer = len(copper_rows) == 4
    preset_gaps = [not any(_positive(row.thickness) for row in rows) for rows in gap_dielectrics]
    if four_layer and any(preset_gaps):
        notes.append(
            "4-layer board has missing dielectric thickness; using the standard "
            "1.6 mm 4-layer preset (35 um Cu foils, "
            + " / ".join(f"{value:g} mm" for value in FOUR_LAYER_PRESET_DIELECTRICS)
            + " dielectrics) for gaps without thickness data"
        )

    for position, copper_spec in enumerate(copper_specs):
        top_down.append(copper_spec)
        if position < len(copper_specs) - 1:
            preset_total = (
                FOUR_LAYER_PRESET_DIELECTRICS[position]
                if four_layer and preset_gaps[position]
                else None
            )
            top_down.extend(
                _dielectric_specs(
                    gap_dielectrics[position],
                    gap=position,
                    top_copper=copper_names[position],
                    bottom_copper=copper_names[position + 1],
                    defaults=defaults,
                    notes=notes,
                    preset_total=preset_total,
                )
            )

    top_down.extend(_mask_spec(layer, defaults, notes) for layer in bottom_masks)

    metal_layers: list[MetalLayer] = []
    dielectrics: list[DielectricLayer] = []
    soldermasks: list[SolderMaskLayer] = []
    z = 0.0
    for spec in reversed(top_down):
        zmin, zmax = z, z + spec.thickness
        if spec.kind == "metal":
            metal_layers.append(
                MetalLayer(
                    name=spec.name,
                    zmin=zmin,
                    zmax=zmax,
                    material=spec.material,
                    conductivity=spec.conductivity or COPPER.conductivity,
                )
            )
        elif spec.kind == "dielectric":
            dielectrics.append(
                DielectricLayer(
                    name=spec.name,
                    zmin=zmin,
                    zmax=zmax,
                    epsilon_r=spec.epsilon_r or defaults.dielectric_constant,
                    loss_tangent=spec.loss_tangent or 0.0,
                    material=spec.material,
                )
            )
        else:
            soldermasks.append(
                SolderMaskLayer(
                    name=spec.name,
                    zmin=zmin,
                    zmax=zmax,
                    epsilon_r=spec.epsilon_r or defaults.solder_mask_dielectric_constant,
                    loss_tangent=spec.loss_tangent or 0.0,
                    material=spec.material,
                )
            )
        z = zmax

    stackup = Stackup(
        metal_layers=tuple(metal_layers),
        dielectrics=tuple(dielectrics),
        soldermasks=tuple(soldermasks),
        notes=tuple(notes),
    )
    return stackup, notes


__all__ = [
    "DEFAULT_COPPER_THICKNESS",
    "DEFAULT_DIELECTRIC_THICKNESS",
    "DEFAULT_SOLDER_MASK_THICKNESS",
    "DEFAULT_STACKUP",
    "FOUR_LAYER_PRESET_DIELECTRICS",
    "DielectricLayer",
    "MetalLayer",
    "SolderMaskLayer",
    "Stackup",
    "StackupDefaults",
    "StackupLayer",
    "stackup_from_board",
]
