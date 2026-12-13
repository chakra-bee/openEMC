"""Small material library for the simulator-agnostic board model.

The registry deliberately stores *only* data: no simulator units, no mesh logic.
Everything downstream (openEMS, viewers, reports) asks this module for the
electromagnetic constants of a named material.

Conductivity is in siemens per metre (S/m), permittivity is relative, and the
loss tangent is dimensionless.  Dielectric constants are quoted at
:attr:`Material.reference_frequency` (1 GHz by default), which is the frequency
the test board's data sheet uses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

#: Canonical material kinds.  Free-form strings are accepted as well.
CONDUCTOR = "conductor"
DIELECTRIC = "dielectric"
SOLDER_MASK = "soldermask"
AIR_KIND = "air"


@dataclass(frozen=True)
class Material:
    """Electromagnetic properties of a homogeneous material.

    Attributes
    ----------
    name:
        Human-readable, unique within a :class:`MaterialLibrary`.
    kind:
        ``"conductor"``, ``"dielectric"``, ``"soldermask"`` or ``"air"``.
    epsilon_r:
        Relative permittivity (dimensionless).
    loss_tangent:
        Dielectric loss tangent (dimensionless).
    conductivity:
        Electrical conductivity in S/m.  Non-zero only for conductors.
    permeability_r:
        Relative permeability (dimensionless); 1.0 for non-magnetic materials.
    reference_frequency:
        Frequency in Hz at which ``epsilon_r``/``loss_tangent`` are quoted.
        ``None`` means frequency independent / not specified.
    """

    name: str
    kind: str = DIELECTRIC
    epsilon_r: float = 1.0
    loss_tangent: float = 0.0
    conductivity: float = 0.0
    permeability_r: float = 1.0
    reference_frequency: float | None = None

    @property
    def is_conductor(self) -> bool:
        """True when the material is modelled as a conductor."""

        return self.kind == CONDUCTOR or self.conductivity > 0.0

    @property
    def er(self) -> float:
        """Alias for :attr:`epsilon_r` (relative permittivity)."""

        return self.epsilon_r

    @property
    def tand(self) -> float:
        """Alias for :attr:`loss_tangent`."""

        return self.loss_tangent

    @property
    def sigma(self) -> float:
        """Alias for :attr:`conductivity` in S/m."""

        return self.conductivity

    @property
    def mu_r(self) -> float:
        """Alias for :attr:`permeability_r`."""

        return self.permeability_r


#: A normalised key: casefolded and stripped of separators/units.
_NORMALIZE_RE = re.compile(r"[\s._\-]+")


def normalize_material_name(name: str) -> str:
    """Return a forgiving lookup key for *name*.

    ``"FR-4"``, ``"fr4"``, ``"FR 4"`` and ``"FR_4"`` all become ``"fr4"``.
    """

    return _NORMALIZE_RE.sub("", name.strip().casefold())


class MaterialLibrary:
    """A mutable, ordered registry of :class:`Material` objects.

    Lookup is intentionally forgiving: an exact name match wins, then a
    case-insensitive/separator-insensitive match.  The fallback match can append
    a warning to a caller-provided list so ingestion can report dialect quirks
    without aborting.
    """

    def __init__(self, materials: Iterable[Material] = ()) -> None:
        self._materials: dict[str, Material] = {}
        for material in materials:
            self.add(material)

    def add(self, material: Material) -> None:
        """Register *material*, replacing an existing material of the same name."""

        self._materials[material.name] = material

    def __iter__(self) -> Iterator[Material]:
        return iter(self._materials.values())

    def __len__(self) -> int:
        return len(self._materials)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self.get(name) is not None

    @property
    def names(self) -> tuple[str, ...]:
        """Registered names in insertion order."""

        return tuple(self._materials)

    def get(self, name: str | None, *, warnings: list[str] | None = None) -> Material | None:
        """Look up a material by name, or return ``None``.

        Exact matches are silent.  If only a normalised match succeeds, a note is
        appended to *warnings* (when supplied).  Unknown names also produce a
        warning and return ``None`` so callers can apply their own defaults.
        """

        if name is None:
            return None
        cleaned = name.strip()
        if not cleaned:
            return None

        exact = self._materials.get(cleaned)
        if exact is not None:
            return exact

        wanted = normalize_material_name(cleaned)
        for candidate_name, material in self._materials.items():
            if normalize_material_name(candidate_name) == wanted:
                if warnings is not None:
                    warnings.append(
                        f"material {cleaned!r} matched {candidate_name!r} case-insensitively"
                    )
                return material

        if warnings is not None:
            warnings.append(f"unknown material {cleaned!r}")
        return None

    def lookup(self, name: str | None, *, warnings: list[str] | None = None) -> Material | None:
        """Alias for :meth:`get`."""

        return self.get(name, warnings=warnings)

    def __getitem__(self, name: str) -> Material:
        material = self.get(name)
        if material is None:
            raise KeyError(name)
        return material


#: Default electromagnetic constants used when a PCB file does not specify them.
COPPER = Material(
    name="copper",
    kind=CONDUCTOR,
    epsilon_r=1.0,
    loss_tangent=0.0,
    conductivity=5.8e7,
)
FR4 = Material(
    name="FR-4",
    kind=DIELECTRIC,
    epsilon_r=4.5,
    loss_tangent=0.02,
    conductivity=0.0,
    reference_frequency=1.0e9,
)
PREPREG = Material(
    name="prepreg",
    kind=DIELECTRIC,
    epsilon_r=4.5,
    loss_tangent=0.02,
    conductivity=0.0,
    reference_frequency=1.0e9,
)
AIR = Material(name="air", kind=AIR_KIND, epsilon_r=1.0, loss_tangent=0.0)
SOLDERMASK = Material(
    name="soldermask",
    kind=SOLDER_MASK,
    epsilon_r=3.5,
    loss_tangent=0.02,
    conductivity=0.0,
    reference_frequency=1.0e9,
)

#: The library used by the stackup builder and by default downstream.
DEFAULT_LIBRARY = MaterialLibrary((COPPER, FR4, PREPREG, AIR, SOLDERMASK))

#: Alias used by callers that prefer an explicit "all materials" name.
DEFAULT_MATERIALS = DEFAULT_LIBRARY


def get_material(
    name: str | None,
    *,
    library: MaterialLibrary = DEFAULT_LIBRARY,
    default: Material | None = None,
    warnings: list[str] | None = None,
) -> Material | None:
    """Look up *name* in *library*, falling back to *default*.

    This is the convenience entry point for callers that do not want to carry a
    library around.  ``get_material("FR4")`` returns :data:`FR4`; an unknown
    name returns *default* (usually ``None``).
    """

    material = library.get(name, warnings=warnings)
    return material if material is not None else default


#: Alias used by callers that prefer the word "registry".
MaterialRegistry = MaterialLibrary

#: Alias for :func:`get_material`.
lookup_material = get_material

__all__ = [
    "AIR",
    "CONDUCTOR",
    "COPPER",
    "DEFAULT_LIBRARY",
    "DEFAULT_MATERIALS",
    "DIELECTRIC",
    "FR4",
    "PREPREG",
    "SOLDERMASK",
    "Material",
    "MaterialLibrary",
    "MaterialRegistry",
    "get_material",
    "lookup_material",
    "normalize_material_name",
]
