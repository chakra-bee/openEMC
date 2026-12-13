"""Main Qt window for the openEMC 3D board viewer.

The window composes:

* a PyVista 3D view of the loaded board (:class:`openemc.viewer.board_scene.BoardScene`),
* click-to-region picking (:class:`openemc.viewer.picking.RegionPicker`),
* a waveform panel (:class:`openemc.viewer.plots.WaveformPanel`) fed by the
  pipeline's probe waveforms,
* a region list with undo/clear controls and a **real** "Run simulation"
  button.

Pressing Run captures the current board path + picked regions as a
:class:`openemc.pipeline.scenario.Scenario`, emits :attr:`ViewerApp.run_requested`
for observers and starts an :class:`openemc.pipeline.orchestrator.Orchestrator`
run on a background ``QThreadPool`` worker.  The GUI thread never executes the
FDTD stage; progress arrives through queued signals and is shown in the status
bar.  For the default ``esd_bounce`` workflow the run includes the SPICE gun
transient; on completion the ground-bounce waveform is plotted in nanoseconds
and the bounce/rebound/gun summary is shown in the status bar.  A
``signaling`` run keeps the M1 behaviour and plots the EM probe voltages.
"""

from __future__ import annotations

import logging
import os
import warnings
from contextlib import suppress
from pathlib import Path
from typing import Any

import pyvista as pv
from PySide6 import QtCore, QtGui, QtWidgets

from openemc.odb import load
from openemc.viewer.board_scene import BoardScene
from openemc.viewer.picking import RegionPicker, color_for_kind
from openemc.viewer.plots import WaveformPanel
from openemc.viewer.state import ViewerState

_LOGGER = logging.getLogger(__name__)

#: Window title used before a board is loaded.
APP_TITLE = "openEMC — Board Viewer"
#: File-dialog filter for supported ODB++ containers.
ODB_FILTER = "ODB++ archives (*.tgz *.tar.gz *.zip *.tar);;All files (*)"

#: Default ESD gun precharge built into viewer scenarios; matches the pipeline.
DEFAULT_GUN_VOLTAGE_KV = 4.0


class _PipelineSignals(QtCore.QObject):
    """Qt signal carrier for one background pipeline run.

    ``progress`` emits ``(stage, fraction_or_None, message)``; ``finished``
    emits the :class:`~openemc.pipeline.orchestrator.RunResult` and ``failed``
    emits a human-readable error message.  Because the task runs on a worker
    thread, Qt delivers these via queued connections on the GUI thread.
    """

    progress = QtCore.Signal(str, object, str)
    finished = QtCore.Signal(object)
    failed = QtCore.Signal(str)


class _PipelineTask(QtCore.QRunnable):
    """Run the orchestrator off the GUI thread.

    Parameters
    ----------
    signals:
        Signal carrier owned by the window (kept alive until completion).
    scenario:
        A :class:`~openemc.pipeline.scenario.Scenario` (or scenario mapping).
    orchestrator_factory:
        Optional zero-argument callable returning an orchestrator.  When
        ``None`` the pipeline's default :class:`Orchestrator` is constructed
        inside :meth:`run` (so tests can monkeypatch the class).
    """

    def __init__(
        self,
        signals: _PipelineSignals,
        scenario: Any,
        orchestrator_factory: Any | None = None,
    ) -> None:
        super().__init__()
        self.signals = signals
        self.scenario = scenario
        self._orchestrator_factory = orchestrator_factory

    def _on_progress(self, stage: str, fraction: float | None, message: str) -> None:
        self.signals.progress.emit(stage, fraction, message)

    def run(self) -> None:
        try:
            if self._orchestrator_factory is not None:
                orchestrator = self._orchestrator_factory()
            else:
                # Imported here (worker thread) so the viewer already imported
                # and so tests can monkeypatch the pipeline class.
                from openemc.pipeline.orchestrator import Orchestrator

                orchestrator = Orchestrator()
            result = orchestrator.run(self.scenario, progress=self._on_progress)
        except Exception as exc:  # noqa: BLE001 - reported in the status bar
            self.signals.failed.emit(str(exc))
            return
        self.signals.finished.emit(result)


def _qt_is_offscreen() -> bool:
    """Return ``True`` when the active Qt platform cannot show a real window."""

    if os.environ.get("OPENEMC_VIEWER_OFFSCREEN") == "1":
        return True
    app = QtWidgets.QApplication.instance()
    if app is None:
        return True
    return app.platformName().casefold() in {"offscreen", "minimal"}


def _create_view(parent: QtWidgets.QWidget) -> tuple[QtWidgets.QWidget, Any, bool]:
    """Create the 3D view widget and return ``(widget, plotter, interactive)``.

    PyVista 0.49 moved :class:`QtInteractor` to the optional ``pyvistaqt``
    package.  Prefer it when available, otherwise embed a plain PyVista plotter
    in VTK's Qt widget.  In headless/offscreen sessions a lightweight
    placeholder is returned together with an off-screen plotter, so region
    picking and the rest of the UI remain usable without a GL context.
    """

    if _qt_is_offscreen():
        placeholder = QtWidgets.QLabel(
            "3D view unavailable in off-screen mode.\nRegion picking still works programmatically.",
            parent,
        )
        placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        placeholder.setWordWrap(True)
        return placeholder, pv.Plotter(off_screen=True), False

    try:
        from pyvistaqt import QtInteractor
    except Exception as exc:  # noqa: BLE001 - optional package
        _LOGGER.debug("pyvistaqt is not available: %s", exc)
    else:
        try:
            interactor = QtInteractor(parent)
        except Exception as exc:  # noqa: BLE001 - fall through to raw VTK
            warnings.warn(f"pyvistaqt QtInteractor unavailable: {exc}", stacklevel=2)
        else:
            return interactor, interactor, True

    try:
        from vtkmodules.qt.QVTKRenderWindowInteractor import (
            QVTKRenderWindowInteractor,
        )

        plotter = pv.Plotter(off_screen=False)
        widget = QVTKRenderWindowInteractor(
            parent=parent,
            rw=plotter.render_window,
            iren=plotter.iren.interactor,
        )
        return widget, plotter, True
    except Exception as exc:  # noqa: BLE001 - last-resort placeholder
        warnings.warn(f"could not embed a VTK Qt widget: {exc}", stacklevel=2)
        placeholder = QtWidgets.QLabel(
            "3D view could not be created on this system.\n"
            "Region picking still works programmatically.",
            parent,
        )
        placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        placeholder.setWordWrap(True)
        return placeholder, pv.Plotter(off_screen=True), False


class ViewerApp(QtWidgets.QMainWindow):
    """Interactive board viewer with picking, a waveform panel and a run button.

    Signals
    -------
    run_requested:
        Emitted with ``{"board": <path>, "regions": [<region dict>, ...]}`` when
        a run is requested (kept for scripting/observers).
    simulation_finished:
        Emitted with the :class:`~openemc.pipeline.orchestrator.RunResult` after
        a successful background run.
    simulation_failed:
        Emitted with the error message when a background run fails.
    """

    run_requested = QtCore.Signal(object)
    simulation_finished = QtCore.Signal(object)
    simulation_failed = QtCore.Signal(str)

    def __init__(
        self,
        board_path: str | Path | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.board = None
        self.board_path: Path | None = None
        self.board_scene: BoardScene | None = None
        self.picker: RegionPicker | None = None
        self.plotter: Any | None = None
        self.state = ViewerState()
        self.last_scenario: dict[str, Any] | None = None
        self.last_result: Any | None = None
        self.last_summary: str = ""
        self._view_widget: QtWidgets.QWidget | None = None
        self._interactive = False
        self._pipeline_running = False
        self._pipeline_signals: _PipelineSignals | None = None
        self._pipeline_task: _PipelineTask | None = None
        self._orchestrator_factory: Any | None = None
        self._closing = False
        self._pipeline_pool = QtCore.QThreadPool.globalInstance()

        self.setWindowTitle(APP_TITLE)
        self.resize(1440, 900)
        self._build_ui()
        self._build_status_bar()
        self._build_menus()
        self._connect_actions()
        self._show_empty_state()

        if board_path is not None:
            self.open_board(board_path)

    # -- UI construction -------------------------------------------------

    def _build_ui(self) -> None:
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)
        self.setCentralWidget(splitter)

        # Left: 3D view stack (prompt page + live view page).
        self.view_stack = QtWidgets.QStackedWidget(splitter)
        self.view_stack.addWidget(self._build_prompt_page())
        self.view_host = QtWidgets.QWidget(self.view_stack)
        self.view_host.setLayout(QtWidgets.QVBoxLayout())
        self.view_host.layout().setContentsMargins(0, 0, 0, 0)
        self.view_stack.addWidget(self.view_host)
        splitter.addWidget(self.view_stack)

        # Right: waveforms + regions.
        self.tabs = QtWidgets.QTabWidget(splitter)
        self.waveforms = WaveformPanel(self.tabs)
        self.waveforms.demo()
        self.tabs.addTab(self.waveforms, "Waveforms")
        self.tabs.addTab(self._build_regions_page(), "Regions")
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([950, 490])

    def _build_status_bar(self) -> None:
        """Add the permanent run progress bar to the status bar.

        The bar shows **absolute** run progress (0–1000 = 0–100 %); the
        orchestrator already slices every stage to an absolute fraction, so the
        viewer never rescales.  It is hidden while idle and shown in
        indeterminate mode until the first fraction arrives.
        """

        self.progress_bar = QtWidgets.QProgressBar(self)
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setMinimumWidth(180)
        self.progress_bar.setMaximumWidth(260)
        self.progress_bar.setVisible(False)
        self.statusBar().addPermanentWidget(self.progress_bar)

    def _build_prompt_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self.view_stack)
        layout = QtWidgets.QVBoxLayout(page)
        layout.addStretch(1)
        label = QtWidgets.QLabel("No board loaded", page)
        font = label.font()
        font.setPointSize(max(font.pointSize() + 6, 16))
        label.setFont(font)
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        hint = QtWidgets.QLabel(
            "Open an ODB++ archive (.tgz, .zip, .tar) or an extracted\n"
            "ODB++ directory to view the board in 3D.",
            page,
        )
        hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.open_button = QtWidgets.QPushButton("Open ODB++ file…", page)
        self.open_button.setMaximumWidth(220)
        layout.addWidget(label)
        layout.addWidget(hint)
        layout.addWidget(self.open_button, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(2)
        return page

    def _build_regions_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget(self.tabs)
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)

        caption = QtWidgets.QLabel(
            "Click a pad, trace or plane in the 3D view to add a region.\n"
            "The first pick is an injection; later picks are probes.",
            page,
        )
        caption.setWordWrap(True)
        layout.addWidget(caption)

        self.region_list = QtWidgets.QListWidget(page)
        self.region_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self.region_list, stretch=1)

        buttons = QtWidgets.QHBoxLayout()
        self.undo_button = QtWidgets.QPushButton("Undo pick", page)
        self.clear_button = QtWidgets.QPushButton("Clear picks", page)
        self.run_button = QtWidgets.QPushButton("Run simulation", page)
        self.run_button.setToolTip(
            "Run the full ESD ground-bounce chain: openEMS FDTD (both "
            "excitation directions), board vector fit, and an ngspice "
            "IEC 61000-4-2 transient."
        )
        buttons.addWidget(self.undo_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self.run_button)
        layout.addLayout(buttons)

        gun_row = QtWidgets.QHBoxLayout()
        gun_label = QtWidgets.QLabel("Gun voltage", page)
        self.gun_voltage_spin = QtWidgets.QDoubleSpinBox(page)
        self.gun_voltage_spin.setRange(0.5, 16.0)
        self.gun_voltage_spin.setSingleStep(0.5)
        self.gun_voltage_spin.setDecimals(1)
        self.gun_voltage_spin.setSuffix(" kV")
        self.gun_voltage_spin.setValue(DEFAULT_GUN_VOLTAGE_KV)
        self.gun_voltage_spin.setToolTip(
            "IEC 61000-4-2 contact-discharge precharge used by the SPICE gun "
            "(the board model and FDTD run are voltage-independent)."
        )
        gun_row.addWidget(gun_label)
        gun_row.addWidget(self.gun_voltage_spin)
        gun_row.addStretch(1)
        layout.addLayout(gun_row)

        self.region_hint = QtWidgets.QLabel(
            "Pick an injection region and a probe region to enable the run button.",
            page,
        )
        self.region_hint.setWordWrap(True)
        layout.addWidget(self.region_hint)
        return page

    def _build_menus(self) -> None:
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("&File")

        self.open_action = QtGui.QAction("&Open ODB++ file…", self)
        self.open_action.setShortcut(QtGui.QKeySequence.StandardKey.Open)
        self.open_action.setStatusTip("Open an ODB++ archive (.tgz/.zip/.tar)")
        file_menu.addAction(self.open_action)

        self.open_dir_action = QtGui.QAction("Open ODB++ &directory…", self)
        self.open_dir_action.setStatusTip("Open an extracted ODB++ directory")
        file_menu.addAction(self.open_dir_action)
        file_menu.addSeparator()

        self.export_action = QtGui.QAction("&Export screenshot…", self)
        self.export_action.setShortcut(QtGui.QKeySequence("Ctrl+E"))
        self.export_action.setStatusTip("Save a PNG screenshot of the 3D view")
        file_menu.addAction(self.export_action)
        file_menu.addSeparator()

        self.quit_action = QtGui.QAction("&Quit", self)
        self.quit_action.setShortcut(QtGui.QKeySequence.StandardKey.Quit)
        self.quit_action.setStatusTip("Exit openEMC viewer")
        file_menu.addAction(self.quit_action)

        help_menu = menu_bar.addMenu("&Help")
        self.about_action = QtGui.QAction("&About openEMC", self)
        help_menu.addAction(self.about_action)

    def _connect_actions(self) -> None:
        self.open_action.triggered.connect(self._open_file_dialog)
        self.open_dir_action.triggered.connect(self._open_directory_dialog)
        self.export_action.triggered.connect(lambda: self.export_screenshot())
        self.quit_action.triggered.connect(self.close)
        self.about_action.triggered.connect(self._show_about)
        self.open_button.clicked.connect(self._open_file_dialog)
        self.undo_button.clicked.connect(self.undo_pick)
        self.clear_button.clicked.connect(self.clear_picks)
        self.run_button.clicked.connect(self._on_run_clicked)

    # -- board loading ---------------------------------------------------

    def open_board(self, path: str | Path) -> bool:
        """Load an ODB++ job (archive or directory) and show it.

        Returns ``True`` on success.  Failures are reported in the status bar
        (and a dialog when a GUI session is running) instead of raising.
        """

        source = Path(path)
        try:
            board = load(source)
        except Exception as exc:  # noqa: BLE001 - report any load failure
            self._report_error(f"Could not load {source}: {exc}")
            return False

        self._reset_view()
        self.board = board
        self.board_path = source
        self.state = ViewerState.with_board(board)
        self.board_scene = BoardScene(board)
        self._ensure_view()

        if self.plotter is not None:
            try:
                self.board_scene.to_plotter(plotter=self.plotter)
                self.plotter.view_xy()
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self.plotter.camera.zoom(1.15)
                with suppress(AttributeError, RuntimeError, TypeError, ValueError):
                    self.plotter.add_axes()
            except Exception as exc:  # noqa: BLE001 - keep the rest usable
                warnings.warn(f"3D scene could not be populated: {exc}", stacklevel=2)

        self.picker = RegionPicker(
            board,
            plotter=self.plotter,
            interactive=self._interactive,
        )
        self.picker.region_picked.connect(self._on_region_picked)
        self.picker.pick_failed.connect(self._on_pick_failed)
        self.picker.regions_changed.connect(self._refresh_regions)

        self.view_stack.setCurrentIndex(1)
        self.setWindowTitle(f"{APP_TITLE} — {board.name or source.name}")
        if board.warnings:
            self.statusBar().showMessage(
                f"Loaded {source.name} with {len(board.warnings)} warning(s). "
                "Click copper to pick a region."
            )
        else:
            self.statusBar().showMessage(f"Loaded {source.name}. Click copper to pick a region.")
        self.region_list.clear()
        self._refresh_regions()
        self._render_view()
        return True

    def _reset_view(self) -> None:
        if self.picker is not None:
            self.picker.detach()
            self.picker = None
        if self.plotter is not None:
            try:
                self.plotter.clear()
            except Exception as exc:  # noqa: BLE001 - best effort
                _LOGGER.debug("could not clear the old 3D view: %s", exc)

    def _ensure_view(self) -> None:
        """Create the 3D view widget on first use (lazy, Qt-safe)."""

        if self._view_widget is not None:
            return
        widget, plotter, interactive = _create_view(self.view_host)
        self._view_widget = widget
        self.plotter = plotter
        self._interactive = interactive
        self.view_host.layout().addWidget(widget)
        if interactive:
            # The raw VTK Qt widget forwards mouse events to PyVista's
            # interactor, but the interactor still needs an explicit
            # Initialize() outside pyvistaqt.
            iren = getattr(plotter, "iren", None)
            initialize = getattr(iren, "initialize", None)
            if callable(initialize):
                try:
                    initialize()
                except Exception as exc:  # noqa: BLE001 - best effort
                    _LOGGER.debug("could not initialize the VTK interactor: %s", exc)

    def _render_view(self) -> None:
        """Render the 3D view directly when a real Qt window is attached."""

        if not self._interactive or self.plotter is None:
            return
        window = getattr(self.plotter, "render_window", None)
        if window is None:
            return
        try:
            window.Render()
        except Exception as exc:  # noqa: BLE001 - rendering is best effort
            _LOGGER.debug("could not render the 3D view: %s", exc)

    # -- picking ---------------------------------------------------------

    def _handle_pick_point(
        self,
        x: float,
        y: float,
        *,
        name: str | None = None,
        kind: str | None = None,
        layer: str | None = None,
    ):
        """Internal pick entry point used by the VTK callback and tests."""

        if self.picker is None:
            self.statusBar().showMessage("Open a board before picking a region.", 5000)
            return None
        return self.picker.handle_pick(x, y, name=name, kind=kind, layer=layer)

    def _on_region_picked(self, region: Any) -> None:
        self._refresh_regions()
        self.statusBar().showMessage(
            f"Picked {region.name} ({region.kind}) on net {region.net or 'none'} "
            f"at ({region.x:.3f}, {region.y:.3f}) mm."
        )

    def _on_pick_failed(self, x: float, y: float, message: str) -> None:
        self._refresh_regions()
        self.statusBar().showMessage(
            f"Pick at ({x:.3f}, {y:.3f}) mm ignored: {message}.",
            6000,
        )

    def undo_pick(self):
        """Remove the most recent region; returns it (or ``None``)."""

        if self.picker is None:
            return None
        region = self.picker.undo()
        if region is not None:
            self.statusBar().showMessage(f"Removed region {region.name}.")
        else:
            self.statusBar().showMessage("No picked regions to undo.", 4000)
        return region

    def clear_picks(self) -> list[Any]:
        """Remove every picked region; returns the removed regions."""

        if self.picker is None:
            return []
        removed = self.picker.clear()
        self.statusBar().showMessage(
            f"Cleared {len(removed)} picked region(s)."
            if removed
            else "No picked regions to clear.",
            4000,
        )
        return removed

    def _refresh_regions(self) -> None:
        if not hasattr(self, "region_list"):
            return
        self.region_list.clear()
        regions = self.picker.regions if self.picker is not None else []
        for region in regions:
            item = QtWidgets.QListWidgetItem(
                f"{region.name}  ·  {region.kind}  ·  net {region.net or 'none'}"
                f"  ·  ({region.x:.2f}, {region.y:.2f}) mm"
            )
            item.setToolTip(
                f"layer: {region.layer or 'unknown'}\n"
                f"component/pin: {region.component or '-'}"
                f"{('-' + region.pin) if region.pin else ''}\n"
                f"z hint: {region.z_hint if region.z_hint is not None else 'unknown'} mm\n"
                f"snap distance: {region.distance:.3f} mm"
            )
            item.setForeground(QtGui.QColor.fromRgbF(*color_for_kind(region.kind)))
            self.region_list.addItem(item)

        has_regions = bool(regions)
        self.undo_button.setEnabled(has_regions)
        self.clear_button.setEnabled(has_regions)
        has_injection = any(region.kind == "injection" for region in regions)
        has_probe = any(region.kind in {"probe", "observation"} for region in regions)
        self.run_button.setEnabled(has_injection and has_probe and not self._pipeline_running)
        if self._pipeline_running:
            self.region_hint.setText("Simulation running — see the status bar for progress.")
        elif has_injection and has_probe:
            self.region_hint.setText(
                "Injection and probe regions ready. Run simulation executes the "
                "openEMS FDTD + ngspice ESD ground-bounce chain in the background."
            )
        else:
            self.region_hint.setText(
                "Pick an injection region and a probe region to enable the run button."
            )

    # -- scenario / simulation -------------------------------------------

    def build_scenario(self) -> dict[str, Any]:
        """Return the current viewer scenario as plain data."""

        return {
            "board": str(self.board_path) if self.board_path is not None else None,
            "regions": self.picker.as_dicts() if self.picker is not None else [],
        }

    def build_scenario_model(self) -> Any:
        """Return the current state as a :class:`openemc.pipeline.Scenario`.

        The viewer always requests the ``esd_bounce`` workflow and seeds the
        SPICE stage with the gun voltage selected in the spin box (default
        4 kV IEC 61000-4-2).  Component overlays are CLI/JSON-only for now.
        """

        from openemc.pipeline.scenario import Scenario

        data = self.build_scenario()
        board_name = self.board.name if self.board is not None else Path(data["board"] or "").stem
        data["name"] = f"{board_name or 'board'}-esd"
        data["workflow"] = "esd_bounce"
        data["spice"] = {"voltage_kv": float(self.gun_voltage_spin.value())}
        return Scenario.from_dict(data)

    def run_simulation(self) -> dict[str, Any]:
        """Emit :attr:`run_requested` with the current scenario.

        This only captures/announces the scenario; the button handler
        (:meth:`_on_run_clicked`) additionally starts the background run.
        """

        scenario = self.build_scenario()
        self.last_scenario = scenario
        self.run_requested.emit(scenario)
        return scenario

    def _on_run_clicked(self) -> None:
        """Button handler: capture the scenario and start the pipeline."""

        if self._pipeline_running:
            return
        if self.picker is None or self.board_path is None:
            self.statusBar().showMessage("Open a board and pick regions first.", 5000)
            return
        self.run_simulation()
        try:
            scenario = self.build_scenario_model()
        except Exception as exc:  # noqa: BLE001 - bad region data
            self._report_error(f"Could not build a scenario: {exc}")
            return
        self.start_pipeline(scenario)

    def start_pipeline(self, scenario: Any) -> bool:
        """Run *scenario* on the background pool; returns ``False`` if busy.

        The parameter may be a :class:`~openemc.pipeline.scenario.Scenario` or a
        plain scenario mapping.  Progress and completion are delivered through
        queued Qt signals on the GUI thread.
        """

        if self._pipeline_running:
            self.statusBar().showMessage("A simulation is already running.", 5000)
            return False

        signals = _PipelineSignals(self)
        signals.progress.connect(self._on_pipeline_progress)
        signals.finished.connect(self._on_pipeline_finished)
        signals.failed.connect(self._on_pipeline_failed)

        task = _PipelineTask(signals, scenario, self._orchestrator_factory)
        self._pipeline_signals = signals
        self._pipeline_task = task
        self._pipeline_running = True
        self._set_running_ui(True)
        self.statusBar().showMessage("Starting simulation…")
        self._pipeline_pool.start(task)
        return True

    def _set_running_ui(self, running: bool) -> None:
        if running:
            self.run_button.setEnabled(False)
            self.run_button.setText("Running…")
            # Indeterminate until the orchestrator reports the first fraction.
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setValue(0)
            self.progress_bar.setVisible(True)
            return
        self.progress_bar.setVisible(False)
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.run_button.setText("Run simulation")
        self._refresh_regions()

    def _on_pipeline_progress(self, stage: str, fraction: float | None, message: str) -> None:
        """Show one orchestrator update in the status bar and progress bar.

        *fraction* is already absolute for the whole run (0..1); it is shown
        as-is (``fraction * 1000`` on the 0–1000 bar).  ``None`` switches the
        bar to indeterminate mode.
        """

        if fraction is None:
            self.progress_bar.setRange(0, 0)
            text = f"{stage}: {message}" if message else stage
        else:
            overall = min(max(float(fraction), 0.0), 1.0)
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(round(overall * 1000))
            text = (
                f"{stage}: {message}"
                if message
                else f"{stage} ({overall * 100:.0f}%)"
            )
        self.progress_bar.setVisible(True)
        self.statusBar().showMessage(text)
        if hasattr(self, "region_hint"):
            self.region_hint.setText(text)

    def _on_pipeline_finished(self, result: Any) -> None:
        self._pipeline_running = False
        self.last_result = result
        try:
            self._plot_run_result(result)
            summary = self._summarise_result(result)
        except Exception as exc:  # noqa: BLE001 - plotting must not crash the app
            self._pipeline_task = None
            self._pipeline_signals = None
            self._set_running_ui(False)
            self.simulation_failed.emit(str(exc))
            self._report_error(f"Simulation finished but results could not be shown: {exc}")
            return

        self._pipeline_task = None
        self._pipeline_signals = None
        self._set_running_ui(False)
        self.last_summary = summary
        self.tabs.setCurrentWidget(self.waveforms)
        message = f"Simulation complete — {summary}" if summary else "Simulation complete."
        self.statusBar().showMessage(message, 15000)
        self.simulation_finished.emit(result)

    def _on_pipeline_failed(self, message: str) -> None:
        self._pipeline_running = False
        self._pipeline_task = None
        self._pipeline_signals = None
        self._set_running_ui(False)
        self.simulation_failed.emit(message)
        self._report_error(f"Simulation failed: {message}")

    def _plot_run_result(self, result: Any) -> None:
        """Plot the run's headline waveform against time in nanoseconds.

        For an ``esd_bounce`` run with a SPICE result the ground-bounce
        waveform is the headline (the M2 exit criterion), so it replaces the
        EM coupling curves; the two use very different time bases (150 ns
        transient vs. a few-ns FDTD pulse) and the bounce already contains the
        board response.  Runs without a SPICE result keep the M1 behaviour and
        plot every EM probe voltage.
        """

        self.waveforms.clear()
        self.waveforms.set_axis_labels(
            x_label="time", x_units="ns", y_label="voltage", y_units="V"
        )

        multi_waveforms = getattr(result, "spice_waveforms", None)
        if callable(multi_waveforms):
            curves = list(multi_waveforms())
            if len(curves) > 1:
                for label, time_s, voltage_v in curves:
                    self.waveforms.plot(voltage_v, x=time_s * 1e9, label=label)
                if curves[0][1].size:
                    first_time, first_voltage = curves[0][1], curves[0][2]
                    peak_index = int(abs(first_voltage).argmax())
                    self.waveforms.cursor_at(float(first_time[peak_index]) * 1e9)
                return

        bounce = None
        waveform_method = getattr(result, "spice_waveform", None)
        if callable(waveform_method):
            bounce = waveform_method()
        if bounce is not None:
            time_s, voltage_v = bounce
            em_result = getattr(result, "em_result", None)
            probe = None
            if em_result is not None:
                probes = [
                    port
                    for port in getattr(em_result, "ports", ())
                    if not getattr(port, "is_source", False)
                ]
                probe = probes[0] if probes else None
            name = getattr(probe, "name", None) or "PROBE"
            net = getattr(probe, "net", None) or "no net"
            label = f"ESD bounce @ {name} ({net})"
            self.waveforms.plot(voltage_v, x=time_s * 1e9, label=label)
            if time_s.size:
                peak_index = int(abs(voltage_v).argmax())
                self.waveforms.cursor_at(float(time_s[peak_index]) * 1e9)
            return

        em_result = getattr(result, "em_result", None)
        if em_result is None or not getattr(em_result, "ports", ()):
            raise ValueError("result contains no EM port data")
        probes = [port for port in em_result.ports if not getattr(port, "is_source", False)]
        ports = probes or list(em_result.ports)
        for port in ports:
            label = f"{port.name} ({port.net or 'no net'})"
            self.waveforms.plot(port.voltage_v, x=port.time_s * 1e9, label=label)
        first = ports[0]
        if getattr(first, "time_s", None) is not None and first.time_s.size:
            peak_index = int(abs(first.voltage_v).argmax())
            self.waveforms.cursor_at(float(first.time_s[peak_index]) * 1e9)

    @staticmethod
    def _summarise_result(result: Any) -> str:
        """Return a compact bounce/coupling summary from the run metrics."""

        metrics = getattr(result, "metrics", None) or {}
        bounce = metrics.get("bounce_peak_v")
        if isinstance(bounce, (int, float)):
            parts = [f"bounce peak {float(bounce):.3e} V"]
            bounce_time = metrics.get("bounce_peak_time_s")
            if isinstance(bounce_time, (int, float)):
                parts[0] += f" @ {float(bounce_time) * 1e9:.2f} ns"
            rebound = metrics.get("rebound_v")
            if isinstance(rebound, (int, float)):
                parts.append(f"rebound {float(rebound):.3e} V")
            gun = metrics.get("gun_voltage_v")
            if isinstance(gun, (int, float)):
                parts.append(f"gun {float(gun) / 1e3:.1f} kV")
            return " · ".join(parts)

        parts: list[str] = []
        ratio = metrics.get("coupling_ratio")
        if isinstance(ratio, (int, float)):
            parts.append(f"coupling {float(ratio):.3e}")
        probe_number = metrics.get("probe_port")
        ports = metrics.get("ports") or {}
        entry = ports.get(str(probe_number)) if probe_number is not None else None
        if isinstance(entry, dict):
            peak = entry.get("peak_v")
            if isinstance(peak, (int, float)):
                parts.append(f"probe peak {float(peak):.3e} V")
            net = entry.get("net")
            if net:
                parts.append(f"net {net}")
        delay = metrics.get("delay_s")
        if isinstance(delay, (int, float)):
            parts.append(f"delay {float(delay) * 1e9:.2f} ns")
        return " · ".join(parts)

    # -- dialogs / export ------------------------------------------------

    def _open_file_dialog(self) -> None:
        path, _selected = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Open ODB++ file",
            str(Path.cwd()),
            ODB_FILTER,
        )
        if path:
            self.open_board(path)

    def _open_directory_dialog(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Open extracted ODB++ directory",
            str(Path.cwd()),
        )
        if path:
            self.open_board(path)

    def export_screenshot(self, path: str | Path | None = None) -> bool:
        """Save a screenshot of the 3D view.  Returns ``True`` on success."""

        if self.plotter is None:
            self.statusBar().showMessage("Nothing to export: load a board first.", 5000)
            return False
        if path is None:
            path, _selected = QtWidgets.QFileDialog.getSaveFileName(
                self,
                "Export screenshot",
                str(Path.cwd() / "openemc-view.png"),
                "PNG images (*.png);;All files (*)",
            )
            if not path:
                return False
        try:
            self.plotter.screenshot(str(path), return_img=False)
        except Exception as exc:  # noqa: BLE001 - report, do not crash
            self._report_error(f"Could not export screenshot: {exc}")
            return False
        self.statusBar().showMessage(f"Screenshot saved to {path}.", 5000)
        return True

    def _show_about(self) -> None:
        QtWidgets.QMessageBox.about(
            self,
            "About openEMC",
            "<b>openEMC</b><br>"
            "Open-source ESD/EMC PCB cross-simulation.<br><br>"
            "3D viewer, region picking and an openEMS FDTD run wired end-to-end (M1).",
        )

    def _report_error(self, message: str) -> None:
        self.statusBar().showMessage(message, 8000)
        if not _qt_is_offscreen():
            QtWidgets.QMessageBox.critical(self, "openEMC", message)

    # -- lifecycle -------------------------------------------------------

    def _show_empty_state(self) -> None:
        self.view_stack.setCurrentIndex(0)
        self.region_list.clear()
        self.undo_button.setEnabled(False)
        self.clear_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.statusBar().showMessage("Ready — open an ODB++ file or directory to begin.")

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._closing = True
        if self._pipeline_signals is not None:
            for signal in (
                self._pipeline_signals.progress,
                self._pipeline_signals.finished,
                self._pipeline_signals.failed,
            ):
                with suppress(RuntimeError):
                    signal.disconnect()
            self._pipeline_signals = None
        self._pipeline_pool.clear()
        if self.picker is not None:
            self.picker.detach()
        if self.plotter is not None:
            try:
                self.plotter.close()
            except Exception as exc:  # noqa: BLE001 - best effort
                _LOGGER.debug("could not close the 3D plotter: %s", exc)
        super().closeEvent(event)


__all__ = ["APP_TITLE", "ODB_FILTER", "ViewerApp"]
