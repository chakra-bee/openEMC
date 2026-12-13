"""Waveform plot panel for the openEMC Qt viewer.

The panel is a thin, reusable wrapper around :class:`pyqtgraph.PlotWidget`:

* :meth:`WaveformPanel.plot` adds a named curve (with an optional explicit
  x-axis and colour),
* :meth:`WaveformPanel.clear` removes every curve,
* :meth:`WaveformPanel.cursor_at` (and moving the mouse over the plot) shows a
  crosshair plus a per-curve value readout,
* :meth:`WaveformPanel.demo` draws a synthetic damped sine so the layout can be
  exercised before the simulation pipeline exists.

No simulation code lives here; wave 4 will feed real time-domain data into
:meth:`plot`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

#: Default curve colours, cycled when the caller does not supply one.
DEFAULT_COLORS = (
    "#1f77b4",
    "#d62728",
    "#2ca02c",
    "#ff7f0e",
    "#9467bd",
    "#8c564b",
)

#: Crosshair colour.
CURSOR_COLOR = "#555555"
#: Crosshair line width.
CURSOR_WIDTH = 1.0


@dataclass
class Curve:
    """One plotted curve and the data behind it."""

    x: np.ndarray
    y: np.ndarray
    label: str
    color: Any
    item: pg.PlotDataItem


class WaveformPanel(QtWidgets.QWidget):
    """pyqtgraph panel with multiple curves, a legend and a cursor readout.

    Parameters
    ----------
    parent:
        Optional Qt parent widget.
    title:
        Plot title shown above the curves.
    x_label, x_units:
        Bottom-axis label and unit suffix.
    y_label, y_units:
        Left-axis label and unit suffix.
    """

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        *,
        title: str = "Waveforms",
        x_label: str = "time",
        x_units: str = "s",
        y_label: str = "voltage",
        y_units: str = "V",
    ) -> None:
        super().__init__(parent)
        self._x_label = x_label
        self._x_units = x_units
        self._y_label = y_label
        self._y_units = y_units
        self._curves: list[Curve] = []

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.plot_widget = pg.PlotWidget(self, background="w")
        self._plot = self.plot_widget.getPlotItem()
        self._plot.showGrid(x=True, y=True, alpha=0.25)
        self._plot.setTitle(title)
        self._apply_axis_labels()
        self._legend = self._plot.addLegend(offset=(10, 10))

        self._vline = pg.InfiniteLine(
            angle=90, movable=False, pen=pg.mkPen(CURSOR_COLOR, width=CURSOR_WIDTH)
        )
        self._hline = pg.InfiniteLine(
            angle=0, movable=False, pen=pg.mkPen(CURSOR_COLOR, width=CURSOR_WIDTH)
        )
        for line in (self._vline, self._hline):
            line.setVisible(False)
            line.setZValue(10)
            self._plot.addItem(line, ignoreBounds=True)

        self._readout = QtWidgets.QLabel(self._hint_text(), self)
        self._readout.setStyleSheet("font-family: monospace;")
        self._readout.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        layout.addWidget(self.plot_widget, stretch=1)
        layout.addWidget(self._readout)

        self.plot_widget.scene().sigMouseMoved.connect(self._on_mouse_moved)

    # -- public API ------------------------------------------------------

    @property
    def curves(self) -> list[Curve]:
        """Plotted curves, in insertion order."""

        return list(self._curves)

    @property
    def readout_text(self) -> str:
        """Current cursor-readout text."""

        return self._readout.text()

    def plot(
        self,
        data: Any,
        x: Any | None = None,
        label: str | None = None,
        color: Any | None = None,
        *,
        clear: bool = False,
        pen_width: float = 1.6,
    ) -> pg.PlotDataItem:
        """Add one curve and return its pyqtgraph item.

        Parameters
        ----------
        data:
            1-D sequence of y samples.
        x:
            Optional matching x samples.  Defaults to sample indices.
        label:
            Legend label.  Defaults to ``"curve N"``.
        color:
            Any pyqtgraph colour value; defaults to the next palette colour.
        clear:
            Remove existing curves before adding this one.
        pen_width:
            Curve line width in pixels.
        """

        if clear:
            self.clear()

        y = np.asarray(data, dtype=float).reshape(-1)
        if x is None:
            x_values = np.arange(y.size, dtype=float)
        else:
            x_values = np.asarray(x, dtype=float).reshape(-1)
        if x_values.size != y.size:
            raise ValueError(
                f"x and data must have matching lengths (got {x_values.size} and {y.size})"
            )
        if label is None:
            label = f"curve {len(self._curves) + 1}"
        if color is None:
            color = DEFAULT_COLORS[len(self._curves) % len(DEFAULT_COLORS)]

        item = self._plot.plot(x_values, y, pen=pg.mkPen(color, width=pen_width), name=label)
        self._curves.append(Curve(x=x_values, y=y, label=label, color=color, item=item))
        self._plot.enableAutoRange()
        return item

    def clear(self) -> None:
        """Remove all curves, legend entries and cursor feedback."""

        for curve in self._curves:
            self._plot.removeItem(curve.item)
        self._curves.clear()
        if self._legend is not None:
            self._legend.clear()
        self._hide_cursor()
        self._readout.setText(self._hint_text())

    def cursor_at(self, x: float) -> str:
        """Place the crosshair at *x* and update the value readout.

        Returns the new readout text.  When no curves are present the crosshair
        is hidden and the hint text is returned instead.
        """

        if not self._curves:
            self._hide_cursor()
            self._readout.setText(self._hint_text())
            return self._readout.text()

        x_value = float(x)
        self._vline.setPos(x_value)
        self._vline.setVisible(True)

        parts = [f"x = {x_value:.6g} {self._x_units}"]
        first_y: float | None = None
        for curve in self._curves:
            if curve.x.size == 0:
                continue
            y_value = float(np.interp(x_value, curve.x, curve.y))
            parts.append(f"{curve.label}: {y_value:.6g} {self._y_units}")
            if first_y is None:
                first_y = y_value

        if first_y is not None:
            self._hline.setPos(first_y)
            self._hline.setVisible(True)
        text = "   ".join(parts)
        self._readout.setText(text)
        return text

    def set_axis_labels(
        self,
        *,
        x_label: str | None = None,
        x_units: str | None = None,
        y_label: str | None = None,
        y_units: str | None = None,
    ) -> None:
        """Update one or more axis labels/units."""

        if x_label is not None:
            self._x_label = x_label
        if x_units is not None:
            self._x_units = x_units
        if y_label is not None:
            self._y_label = y_label
        if y_units is not None:
            self._y_units = y_units
        self._apply_axis_labels()

    def demo(self) -> pg.PlotDataItem:
        """Plot a synthetic damped sine and return its curve item.

        This is a layout/demo helper only; no simulation is involved.
        """

        self.clear()
        self.set_axis_labels(x_label="time", x_units="s", y_label="voltage", y_units="V")
        time = np.linspace(0.0, 10.0e-9, 501)
        envelope = np.exp(-time / 3.0e-9)
        waveform = envelope * np.sin(2.0 * np.pi * 250.0e6 * time)
        item = self.plot(waveform, x=time, label="demo damped sine", color=DEFAULT_COLORS[0])
        self.cursor_at(2.5e-9)
        return item

    # -- internals -------------------------------------------------------

    def _apply_axis_labels(self) -> None:
        self._plot.setLabel("bottom", self._x_label, units=self._x_units)
        self._plot.setLabel("left", self._y_label, units=self._y_units)

    def _hint_text(self) -> str:
        return "Move the cursor over the plot for a value readout."

    def _hide_cursor(self) -> None:
        self._vline.setVisible(False)
        self._hline.setVisible(False)

    def _on_mouse_moved(self, position: QtCore.QPointF) -> None:
        if not self._curves:
            return
        scene = self.plot_widget.scene()
        if scene is None or not scene.sceneRect().contains(position):
            self._hide_cursor()
            return
        view_point = self._plot.vb.mapSceneToView(position)
        self.cursor_at(view_point.x())


__all__ = ["DEFAULT_COLORS", "Curve", "WaveformPanel"]
