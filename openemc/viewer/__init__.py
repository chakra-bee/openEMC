"""OpenEMC viewer: 3D board rendering, interactive picking and waveform plots.

The public GUI surface is :class:`~openemc.viewer.app.ViewerApp` together with
the reusable :class:`~openemc.viewer.picking.RegionPicker` and
:class:`~openemc.viewer.plots.WaveformPanel` widgets.  GUI reads models and
emits intents; no simulation logic lives here.
"""

from __future__ import annotations

from openemc.viewer.app import ViewerApp
from openemc.viewer.board_scene import BoardScene
from openemc.viewer.picking import RegionPicker
from openemc.viewer.plots import WaveformPanel
from openemc.viewer.render import render_board
from openemc.viewer.state import ViewerState

__all__ = [
    "BoardScene",
    "RegionPicker",
    "ViewerApp",
    "ViewerState",
    "WaveformPanel",
    "render_board",
]
