"""Minimal viewer session state (no Qt dependency).

The Qt application is a later milestone.  This module only holds the pieces the
3D view and picking will need, with plain ``dict`` (de)serialization so project
files can persist camera/visibility choices later.  Region picking itself is
implemented in :mod:`openemc.viewer.picking` (wave 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openemc.odb.model import Board, Point

#: Accepted camera hint keys.  Values are deliberately free-form floats/lists so
#: the Qt layer can store PyVista camera positions without importing PyVista here.
CameraHint = dict[str, Any]


@dataclass
class ViewerState:
    """Session state for the board viewer.

    Attributes
    ----------
    board:
        Currently loaded normalized board, if any.
    visible_layers:
        Names of copper/stackup layers currently shown.  Defaults to all copper
        layer names when a board is attached.
    selected_regions:
        Picked region points in board millimetres.  Empty until picking lands.
    camera:
        Opaque camera hint (e.g. ``{"position": [...], "focal_point": [...]}``)
        so a later Qt app can restore the view.
    """

    board: Board | None = None
    visible_layers: set[str] = field(default_factory=set)
    selected_regions: list[Point] = field(default_factory=list)
    camera: CameraHint = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.board is not None and not self.visible_layers:
            self.visible_layers = set(self.board.copper_layers)

    @classmethod
    def with_board(cls, board: Board) -> ViewerState:
        """Create state with *board* attached and all copper layers visible."""

        return cls(board=board, visible_layers=set(board.copper_layers))

    def set_board(self, board: Board) -> None:
        """Attach/replace the board and reset visibility to all copper layers."""

        self.board = board
        self.visible_layers = set(board.copper_layers)

    def is_visible(self, layer_name: str) -> bool:
        """Case-insensitive membership test for layer visibility."""

        wanted = layer_name.casefold()
        return any(name.casefold() == wanted for name in self.visible_layers)

    def set_visible(self, layer_name: str, visible: bool = True) -> None:
        """Show or hide *layer_name*, preserving the layer's original spelling."""

        wanted = layer_name.casefold()
        if visible:
            if not self.is_visible(layer_name):
                self.visible_layers.add(layer_name)
            return
        self.visible_layers = {name for name in self.visible_layers if name.casefold() != wanted}

    def to_dict(self) -> dict[str, Any]:
        """Serialize to plain, JSON-friendly data (board geometry excluded)."""

        return {
            "board_name": self.board.name if self.board is not None else None,
            "board_source": self.board.source if self.board is not None else None,
            "visible_layers": sorted(self.visible_layers),
            "selected_regions": [
                {"x": float(point.x), "y": float(point.y)} for point in self.selected_regions
            ],
            "camera": dict(self.camera),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], board: Board | None = None) -> ViewerState:
        """Recreate state from :meth:`to_dict` output.

        The board itself is never serialized; pass the loaded *board* back in to
        restore a fully usable state.  When omitted, geometry is unavailable and
        only the visibility/region/camera hints are restored.
        """

        regions = [
            Point(float(item["x"]), float(item["y"]))
            for item in data.get("selected_regions", [])
            if isinstance(item, dict) and "x" in item and "y" in item
        ]
        state = cls(
            board=board,
            visible_layers={str(name) for name in data.get("visible_layers", [])},
            selected_regions=regions,
            camera=dict(data.get("camera") or {}),
        )
        if board is not None and not state.visible_layers:
            state.visible_layers = set(board.copper_layers)
        return state
