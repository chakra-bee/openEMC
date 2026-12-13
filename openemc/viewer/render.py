"""Z-mapping and convenience rendering for the 3D board view.

Since M0 wave 2, the authoritative z positions come from
:mod:`openemc.board.stackup` (built from the ODB++ matrix rows plus documented
defaults).  This module calls into it first and keeps a tiny self-contained
**2-layer fallback** for the degenerate cases where the board package is
unavailable or produces no usable metal layers:

* board midplane is ``z = 0`` (the ODB++ x/y plane),
* total board thickness is ``Board.board_thickness`` when the exporter
  supplied it, otherwise :data:`DEFAULT_BOARD_THICKNESS_MM` (1.67 mm,
  i.e. a 1.6 mm core plus two 35 um copper foils),
* the top/bottom copper layers sit at ``z = +/- (dielectric / 2 + cu / 2)``,
  which is ``+/- 0.8175 mm`` for the default stackup.

All coordinates are millimetres.

Orientation: ODB++ native x/y are mapped directly to VTK x/y with z = height.
ODB++ has +y up, so a screen view with +y down (the usual VTK/CAD feel) will
show the board vertically mirrored.  This is acceptable for M0; the native
coordinate system is preserved for picking and EM export.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass

from openemc.odb.model import Board

#: Fallback total board thickness when the ODB++ matrix omitted thickness data.
DEFAULT_BOARD_THICKNESS_MM = 1.67
#: Default dielectric core thickness for the fallback stackup.
DEFAULT_DIELECTRIC_THICKNESS_MM = 1.6
#: Default finished copper thickness (one foil).
DEFAULT_COPPER_THICKNESS_MM = 0.035
#: Default trace width when a feature/pad has no usable dimension.
DEFAULT_TRACE_WIDTH_MM = 0.2
#: Default via drill diameter when the drill tool is unknown.
DEFAULT_VIA_DIAMETER_MM = 0.3


@dataclass(frozen=True)
class ZProfile:
    """Vertical extents of the temporary default stackup, in millimetres."""

    board_thickness: float
    copper_thickness: float
    top_z: float
    bottom_z: float

    @property
    def board_top(self) -> float:
        """Outer surface of the top copper foil."""

        return self.top_z + self.copper_thickness / 2.0

    @property
    def board_bottom(self) -> float:
        """Outer surface of the bottom copper foil."""

        return self.bottom_z - self.copper_thickness / 2.0

    @property
    def dielectric_thickness(self) -> float:
        return max(self.board_thickness - 2.0 * self.copper_thickness, 0.0)


def default_z_profile(board: Board) -> ZProfile:
    """Return the temporary stackup z-profile for *board*.

    Uses reported thickness when available; otherwise falls back to the
    standard 1.67 mm / 1.6 mm-core default.  The returned profile is always
    symmetric about ``z = 0``.
    """

    thickness = board.board_thickness
    if not thickness or thickness <= 0.0:
        thickness = DEFAULT_BOARD_THICKNESS_MM
    copper = DEFAULT_COPPER_THICKNESS_MM
    if thickness <= 2.0 * copper:
        # Absurdly thin (or unknown) board: keep copper centred on the midplane.
        copper = thickness / 4.0 if thickness > 0.0 else copper
    dielectric = thickness - 2.0 * copper
    half = dielectric / 2.0 + copper / 2.0
    return ZProfile(
        board_thickness=thickness,
        copper_thickness=copper,
        top_z=half,
        bottom_z=-half,
    )


def _copper_names_in_stackup_order(board: Board) -> list[str]:
    """Copper layer names, ordered top-to-bottom, as spelled in the board."""

    actual = {name.casefold(): name for name in board.copper_layers}
    ordered: list[str] = []
    seen: set[str] = set()
    for layer in board.stackup:
        if not layer.is_copper:
            continue
        name = actual.get(layer.name.casefold())
        if name is not None and name not in seen:
            ordered.append(name)
            seen.add(name)
    # Tolerate copper layers that the matrix did not list.
    for name in board.copper_layers:
        if name not in seen:
            ordered.append(name)
            seen.add(name)
    return ordered


def _stackup_z_map(board: Board) -> dict[str, float]:
    """Authoritative copper z positions (midplane-centred) from openemc.board.

    Returns an empty dict when the board package is unavailable or yields no
    metal layers, so callers can fall back to the legacy shim below.  The
    board package stores layers bottom-up with ``z = 0`` at the bottom; the
    viewer convention is the board midplane at ``z = 0``, hence the re-center.
    """

    try:
        from openemc.board.stackup import stackup_from_board
    except ImportError:  # pragma: no cover - board package always present
        return {}
    try:
        stackup, _notes = stackup_from_board(board)
    except Exception:  # noqa: BLE001 - any stackup failure falls back
        return {}
    metal = stackup.metal_layers
    if not metal:
        return {}
    center = (stackup.zmin + stackup.zmax) / 2.0
    return {layer.name: layer.center_z - center for layer in metal}


def copper_z_map(board: Board, profile: ZProfile | None = None) -> dict[str, float]:
    """Map each copper layer name to its z position in millimetres.

    Prefers the authoritative :mod:`openemc.board` stackup; falls back to an
    even distribution between the top and bottom shim positions (exact for the
    2-layer default, still reasonable for 4/6-layer boards).
    """

    real = _stackup_z_map(board) if board.copper_layers else {}
    if real:
        return real
    profile = profile or default_z_profile(board)
    names = _copper_names_in_stackup_order(board)
    if not names:
        return {}
    if len(names) == 1:
        return {names[0]: 0.0}
    step = (profile.top_z - profile.bottom_z) / (len(names) - 1)
    return {name: profile.top_z - index * step for index, name in enumerate(names)}


def layer_z(board: Board, layer_name: str, profile: ZProfile | None = None) -> float:
    """Return the z position for a copper *layer_name* in millimetres.

    Delegates to :func:`copper_z_map` (authoritative stackup first).  Unknown
    names get a sensible guess from common suffix conventions as a last
    resort.
    """

    positions = copper_z_map(board, profile)
    wanted = layer_name.casefold()
    for name, z in positions.items():
        if name.casefold() == wanted:
            return z
    profile = profile or default_z_profile(board)
    if wanted.startswith(("f.", "f_", "top")) or wanted in {"l1", "outer_top"}:
        return profile.top_z
    if wanted.startswith(("b.", "b_", "bot")) or wanted in {"l2", "outer_bottom"}:
        return profile.bottom_z
    return 0.0


def render_board(
    board: Board,
    *,
    show: bool = True,
    off_screen: bool = False,
    add_labels: bool = False,
    plotter=None,
    **scene_kwargs,
):
    """Open a PyVista window showing *board* in a top-down 3D view.

    Parameters
    ----------
    board:
        Normalized board returned by :func:`openemc.odb.load`.
    show:
        Call ``Plotter.show()`` before returning.  Set ``False`` (together
        with ``off_screen=True``) for tests / image export.
    off_screen:
        Create an off-screen plotter.  Ignored when *plotter* is supplied.
    add_labels:
        Draw component reference designators.
    plotter:
        Optional existing ``pyvista.Plotter`` to populate.
    **scene_kwargs:
        Forwarded to :class:`openemc.viewer.board_scene.BoardScene`
        (colors, opacities, ``max_triangles`` ...).

    Returns
    -------
    pyvista.Plotter
        The populated plotter (still open when ``show=False``).
    """

    # Imported lazily to keep the z-helpers importable without a GL context and
    # to avoid a module-level cycle (board_scene imports this module).
    from openemc.viewer.board_scene import BoardScene

    scene = BoardScene(board, **scene_kwargs)
    plotter = scene.to_plotter(plotter=plotter, add_labels=add_labels, off_screen=off_screen)
    plotter.view_xy()
    with suppress(AttributeError, RuntimeError, ValueError):
        plotter.camera.zoom(1.15)
    with suppress(AttributeError, RuntimeError, ValueError):
        plotter.add_axes()
    if show:
        plotter.show()
    return plotter
