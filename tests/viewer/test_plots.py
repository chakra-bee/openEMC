"""Headless tests for the pyqtgraph waveform panel."""

from __future__ import annotations

import numpy as np
import pytest

from openemc.viewer.plots import DEFAULT_COLORS, WaveformPanel


def test_plot_single_curve_with_explicit_axes(qapp) -> None:
    panel = WaveformPanel()
    x = np.array([0.0, 1.0, 2.0])
    y = np.array([0.0, 2.0, 4.0])

    item = panel.plot(y, x=x, label="probe 1", color="#123456")

    assert item is not None
    assert len(panel.curves) == 1
    curve = panel.curves[0]
    assert curve.label == "probe 1"
    np.testing.assert_allclose(curve.x, x)
    np.testing.assert_allclose(curve.y, y)


def test_plot_defaults_to_indices_and_palette(qapp) -> None:
    panel = WaveformPanel()
    panel.plot([1.0, 2.0, 3.0])

    assert len(panel.curves) == 1
    curve = panel.curves[0]
    assert curve.label == "curve 1"
    np.testing.assert_allclose(curve.x, [0.0, 1.0, 2.0])
    assert curve.color == DEFAULT_COLORS[0]


def test_multiple_curves_and_clear(qapp) -> None:
    panel = WaveformPanel()
    panel.plot([0.0, 1.0, 0.0], label="A")
    panel.plot([1.0, 0.0, 1.0], label="B")

    assert [curve.label for curve in panel.curves] == ["A", "B"]
    assert panel.curves[0].color != panel.curves[1].color

    panel.clear()
    assert panel.curves == []
    assert panel.readout_text.startswith("Move the cursor")


def test_cursor_readout_interpolates_values(qapp) -> None:
    panel = WaveformPanel()
    panel.plot([0.0, 1.0, 2.0, 3.0], x=[0.0, 1.0, 2.0, 3.0], label="sig")

    text = panel.cursor_at(1.5)

    assert "x = 1.5" in text
    assert "sig: 1.5" in text


def test_cursor_without_curves_is_hint(qapp) -> None:
    panel = WaveformPanel()
    text = panel.cursor_at(1.0)
    assert text.startswith("Move the cursor")


def test_clear_flag_replaces_existing_curves(qapp) -> None:
    panel = WaveformPanel()
    panel.plot([1.0], label="old")
    panel.plot([2.0], label="new", clear=True)

    assert [curve.label for curve in panel.curves] == ["new"]


def test_mismatched_x_is_rejected(qapp) -> None:
    panel = WaveformPanel()
    with pytest.raises(ValueError, match="matching lengths"):
        panel.plot([1.0, 2.0], x=[0.0])


def test_demo_plots_damped_sine(qapp) -> None:
    panel = WaveformPanel()
    item = panel.demo()

    assert item is not None
    assert len(panel.curves) == 1
    curve = panel.curves[0]
    assert curve.label == "demo damped sine"
    assert curve.x.size > 100
    assert np.max(np.abs(curve.y)) > 0.5
    assert "x = 2.5e-09 s" in panel.readout_text
