# GUI subpackage: PyVista 3D board view + pyqtgraph waveform panels.
# GUI reads models and emits intents; no simulation logic lives here.
"""OpenEMC viewer: 3D board rendering and (later) interactive picking/plots."""

from __future__ import annotations

from openemc.viewer.board_scene import BoardScene
from openemc.viewer.render import render_board
from openemc.viewer.state import ViewerState

__all__ = ["BoardScene", "ViewerState", "render_board"]
