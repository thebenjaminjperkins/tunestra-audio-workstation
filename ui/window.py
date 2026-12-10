"""Native Qt Widgets application and capability-aware presentation."""
from dataclasses import replace
from pathlib import Path
from queue import Empty

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog, QMainWindow,
    QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget, QWidgetAction,
)

from audio.transport import Transport
from contracts import BAND_NAMES, GAIN_FILTERS, MAX_BANDS, Q_FILTERS
from ui import theme
from ui.filter_design import FilterDesigner, FilterSettings
from ui.filter_views import FilterSidebar
from ui.plots import FilterPanel, SpectrumPanel
from ui.presets import FACTORY_NAMES, MUSIC_PRESETS, UTILITY_PRESETS, PresetStore
from ui.visualizer_window import VisualizerWindow
from ui.widgets import (
    ElidedLabel, FaderStrip, FilterFader, Gain, Panel, label, next_band_label, ordered_filters, save_path, set_band_color,
)

MAX_SLIDER = 1_000_000


def clock(frame, rate):
    hours, rest = divmod(frame // rate, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


class MainWindow(QMainWindow):
    def __init__(self, transport=None, *, preset_settings=None):
        super().__init__()
        self.previous = None
        self.last_display = None
        self._display_error = ""
        self.last_inspection = None
        self.closing = False
        self.loop_markers = (0, 0)
        self._bands = ()
        self._displayed_bands = {}
        self._filter_order = ()
        self._band_edit_token = 0
        self._filter_key = None
        self.band_windows = {}
        self.filter_designer = None
        self.preset_store = PresetStore(preset_settings)
        self.peak_clipped = False
        self.palette_spec = theme.CLASSIC
        self.palette_actions = {}
        self.visualizer_window = None
        self._fullscreen_from_dock = False
        self._visualizer_was_maximized = False

        self.setWindowTitle("DSP Equalizer")
        self.resize(1200, 800)
        self.setMinimumSize(960, 640)
        self.setStyleSheet(theme.stylesheet(self.palette_spec))

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(15, 13, 15, 11)
        layout.setSpacing(8)
        self.setCentralWidget(page)
        layout.addWidget(self._source_row())
        layout.addWidget(self._transport_row())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll, 1)
        playback_panel = QWidget()
        scroll.setWidget(playback_panel)
        stack = QVBoxLayout(playback_panel)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(8)
        self.spectrum = SpectrumPanel()
        self.spectrum.pop_out.clicked.connect(self._toggle_visualizer_dock)
        self.spectrum.fullscreen.clicked.connect(self._toggle_visualizer_fullscreen)
        self._attach_music_transport()
        self.content_layout = QHBoxLayout()
        self.content_layout.addWidget(self._visualizer_dock(), 1)
        self.sidebar = FilterSidebar()
        self.sidebar.open_band.connect(self._open_displayed_band)
        self.sidebar.pop_out.connect(self._pop_out_sidebar)
        self.content_layout.addWidget(self.sidebar)
        self.sidebar.hide()
        stack.addLayout(self.content_layout, 1)
        layout.addWidget(self._eq_row())
        layout.addWidget(self._status_row())

        self.analysis_window = QDialog(self, Qt.WindowType.Window)
        self.analysis_window.setWindowTitle("Filter Analysis")
        self.analysis_window.resize(1220, 720)
        self.inspection = FilterPanel()
        self.analysis_layout = QHBoxLayout(self.analysis_window)
        self.analysis_layout.addWidget(self.inspection, 1)
        self.analysis_window.finished.connect(self._restore_sidebar)
        self.inspection.band_editor.apply_bands.connect(self._apply_bands)
        self.spectrum.music_config_changed.connect(lambda config: self.transport.send("music_config", config))
        self.spectrum.scope_requested.connect(self._scope_requested)

        self.settings_timer = QTimer(self, singleShot=True, interval=45)
        self.settings_timer.timeout.connect(self._send_settings)
        self.band_timer = QTimer(self, singleShot=True, interval=50)
        self.band_timer.timeout.connect(self._send_band_edit)
        self.gains["master"].changed.connect(self.settings_timer.start)
        self.bypass.toggled.connect(lambda _: self.settings_timer.start())
        self.inspection.q.valueChanged.connect(lambda _: self.settings_timer.start())

        for window in (self, self.analysis_window):
            QShortcut(QKeySequence.StandardKey.Open, window, activated=self._open_file)
            QShortcut(QKeySequence("Ctrl+Space"), window, activated=self._play_pause)
        QShortcut(QKeySequence.StandardKey.Copy, self.inspection.table,
                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
                  activated=lambda: self.inspection.copy_coefficients(selected_only=True))
        self.timer = QTimer(self, interval=25, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._poll)
        self.transport = transport if transport is not None else Transport(prefer_system_audio=True)
        saved_theme = self.preset_store.settings.value("appearance/theme", "classic")
        self._select_theme(saved_theme if saved_theme in theme.PALETTES else "classic", save=False)
        self._poll()
        self.timer.start()

    def _source_row(self):
        panel = Panel()
        self.source_grid = QGridLayout()
        self.source_grid.setColumnStretch(1, 1)
        self._inline_source = None
        devices = QWidget()
        row = QHBoxLayout(devices)
        row.setContentsMargins(0, 0, 0, 0)
        self.theme_button = QPushButton("Theme")
        self.theme_button.setToolTip("Choose an appearance for the whole equalizer.")
        theme_menu = QMenu(self.theme_button)
        for key, palette in theme.PALETTES.items():
            action = theme_menu.addAction(palette.name)
            action.setCheckable(True)
            action.triggered.connect(lambda _, selected=key: self._select_theme(selected))
            self.palette_actions[key] = action
        self.theme_button.setMenu(theme_menu)
        self.source = QComboBox()
        self.source.setAccessibleName("Audio source")
        self.source.setToolTip("Choose an audio source for the equalizer.")
        self.source.addItems(["File", "System audio", "Sine sweep", "Pink noise", "Microphone"])
        self.source.currentIndexChanged.connect(self._choose_source)
        self.output = QComboBox()
        self.output.setAccessibleName("Output device")
        self.output.setMinimumWidth(190)
        self.output.setMaximumWidth(300)
        self.output.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.output.currentIndexChanged.connect(self._choose_device)
        row.addWidget(label("Source", "muted"))
        row.addWidget(self.source)
        row.addWidget(label("Output", "muted"))
        row.addWidget(self.output)
        self.source_grid.addWidget(devices, 0, 0)
        self.source_grid.addWidget(self.theme_button, 0, 2, Qt.AlignmentFlag.AlignRight)
        panel.body.addLayout(self.source_grid)

        self.source_actions = QWidget()
        actions = QVBoxLayout(self.source_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.live_controls = self._live_route_controls()
        actions.addWidget(self.live_controls)
        self.live_controls.hide()
        self.loopback_controls = self._loopback_controls()
        actions.addWidget(self.loopback_controls)
        self.loopback_controls.hide()
        self.microphone_controls = self._microphone_controls()
        actions.addWidget(self.microphone_controls)
        self.microphone_controls.hide()
        self.source_details = QWidget()
        details = QHBoxLayout(self.source_details)
        details.setContentsMargins(0, 0, 0, 0)
        self.open = QPushButton("Open File…")
        self.open.setToolTip("Open an audio file (Ctrl+O)")
        self.open.clicked.connect(self._open_file)
        self.filename = ElidedLabel("No file open")
        self.export = QPushButton("Export…")
        self.export.clicked.connect(self._export_file)
        details.addWidget(self.open)
        details.addWidget(self.filename, 1)
        details.addWidget(self.export)
        actions.addWidget(self.source_details)
        self._fit_source_controls(live=False)
        return panel

    def _fit_source_controls(self, live):
        inline = not live or self.width() >= 1150
        if inline != self._inline_source:
            self._inline_source = inline
            self.source_grid.removeWidget(self.source_actions)
            if inline:
                self.source_grid.addWidget(self.source_actions, 0, 1)
            else:
                self.source_grid.addWidget(self.source_actions, 1, 0, 1, 3)

    def _select_theme(self, key, *, save=True):
        self.palette_spec = theme.PALETTES[key]
        for name, action in self.palette_actions.items():
            action.setChecked(name == key)
        self.setStyleSheet(theme.stylesheet(self.palette_spec))
        if self.visualizer_window is not None:
            self.visualizer_window.setStyleSheet(self.styleSheet())
        self.spectrum.set_palette(self.palette_spec)
        for fader in self.faders:
            fader.set_palette(self.palette_spec)
        self._show_music_transport(self.transport.state)
        self.sidebar.set_palette(self.palette_spec)
        self.inspection.set_palette(self.palette_spec)
        for _, _, panel in self.band_windows.values():
            panel.set_palette(self.palette_spec)
        self._style_status(self.transport.state)
        if save:
            self.preset_store.settings.setValue("appearance/theme", key)

    def _style_status(self, state):
        color = self.palette_spec.muted
        if state.error or state.backend_error:
            color = self.palette_spec.error
        elif self._display_error:
            color = self.palette_spec.heading
        self.backend.setStyleSheet(f"color: {color}")
        if self.peak_clipped:
            self.peak.setStyleSheet(f"color: {self.palette_spec.error}")

    def _fill_preset_menu(self):
        self.preset_menu.clear()
        state = self.transport.state
        rate = state.info.sample_rate if state.info else 48_000
        can_apply_factory = self.reset.isEnabled()
        for section, presets in (("Music & speech", MUSIC_PRESETS), ("Utility", UTILITY_PRESETS)):
            self._preset_section(section)
            for title, preset in presets.items():
                action = self.preset_menu.addAction(title)
                action.triggered.connect(lambda _, selected=preset: self._apply_factory_preset(selected))
                action.setEnabled(can_apply_factory)
                tooltip = preset.description
                if not can_apply_factory:
                    tooltip += " Pause playback to change FIR latency."
                elif preset.for_sample_rate(rate) != preset.bands:
                    tooltip += " Bands at or above Nyquist are disabled for this source."
                action.setToolTip(tooltip)

        self._preset_section("Saved presets")
        custom = self.preset_store.named()
        for title, bands in sorted(custom.items(), key=lambda item: item[0].casefold()):
            action = self.preset_menu.addAction(title.replace("&", "&&"))
            action.triggered.connect(lambda _, selected=bands: self._apply_bands(selected))
        self.preset_menu.addAction("Save current bands…", self._save_preset)

    def _preset_section(self, name):
        heading = label(name, "caption")
        heading.setContentsMargins(12, 6, 12, 2)
        section = QWidgetAction(self.preset_menu)
        section.setDefaultWidget(heading)
        section.setEnabled(False)
        self.preset_menu.addAction(section)

    def _apply_factory_preset(self, preset):
        info = self.transport.state.info
        self._apply_bands(preset.for_sample_rate(info.sample_rate if info else 48_000))

    def _save_preset(self):
        name, accepted = QInputDialog.getText(self, "Save EQ preset", "Preset name")
        name = name.strip()
        if not accepted or not name:
            return
        existing = next((title for title in self.preset_store.named()
                         if title.casefold() == name.casefold()), None)
        if existing is None and name.casefold() in FACTORY_NAMES:
            QMessageBox.information(self, "Save EQ preset", "Choose a name other than a built-in preset.")
            return
        if existing is not None:
            answer = QMessageBox.question(self, "Replace EQ preset", f"Replace “{existing}”?")
            if answer != QMessageBox.StandardButton.Yes:
                return
            name = existing
        if not self.preset_store.save(name, self._bands):
            QMessageBox.warning(self, "Save EQ preset", "Could not write the preset to app settings.")

    def _live_route_controls(self):
        controls = QWidget()
        row = QHBoxLayout(controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.live_app_picker = QComboBox()
        self.live_app_picker.setAccessibleName("Playing app")
        self.live_app_picker.setMinimumWidth(185)
        self.live_app_picker.setMaximumWidth(300)
        self.live_app_picker.currentIndexChanged.connect(lambda: self._update_play_actions(self.transport.state))
        self.refresh_apps = QPushButton("Refresh")
        self.refresh_apps.setToolTip("Refresh the list of apps with audio streams.")
        self.refresh_apps.clicked.connect(lambda: self.transport.send("live_apps"))
        self.connect_app = QPushButton("Connect and Play")
        self.connect_app.setProperty("transportAccent", True)
        self.connect_app.clicked.connect(self._connect_or_disconnect)
        self.route_hint = ElidedLabel("")
        self.route_hint.setProperty("muted", True)
        row.addWidget(label("Playing app", "muted"))
        row.addWidget(self.live_app_picker)
        row.addWidget(self.connect_app)
        row.addWidget(self.refresh_apps)
        row.addWidget(self.route_hint, 1)
        return controls

    def _update_play_actions(self, state):
        routes_apps = state.system_live and not state.system_loopback
        app_selected = routes_apps and self.live_app_picker.currentData() is not None
        self.connect_app.setEnabled(state.system_live and (state.live_app is not None or app_selected))
        self.play.setEnabled(state.info is not None and
                             (state.running or (not app_selected and not state.live_requires_app)))
        if state.microphone:
            self.play.setToolTip("Start or pause microphone capture (Ctrl+Space).")
        elif state.system_loopback:
            self.play.setToolTip("Start or pause Windows system audio capture (Ctrl+Space).")
        else:
            needs_connection = not state.running and (app_selected or state.live_requires_app)
            self.play.setToolTip("Use Connect and Play to route the selected app."
                                 if needs_connection else "Play or pause (Ctrl+Space)")

    def _connect_or_disconnect(self):
        self._flush_settings()
        if self.transport.state.live_app is not None:
            self.transport.send("disconnect_app")
        else:
            self.transport.send("connect_app", self.live_app_picker.currentData())

    def _sync_live_route(self, state, old):
        if (old is not None and (state.system_live, state.system_loopback, state.running, state.live_app, state.live_apps)
                == (old.system_live, old.system_loopback, old.running, old.live_app, old.live_apps)):
            return
        routes_apps = state.system_live and not state.system_loopback
        self.live_controls.setVisible(routes_apps)
        if not routes_apps:
            return
        if old is None or not old.system_live or state.live_apps != old.live_apps:
            previous = self.live_app_picker.currentData()
            with QSignalBlocker(self.live_app_picker):
                self.live_app_picker.clear()
                self.live_app_picker.addItem("Choose a playing app…" if state.live_apps else "No playing apps", None)
                for key, name in state.live_apps:
                    self.live_app_picker.addItem(name, key)
                selected = self.live_app_picker.findData(state.live_app or previous)
                if selected <= 0 and len(state.live_apps) == 1:
                    selected = 1
                self.live_app_picker.setCurrentIndex(max(0, selected))
        self.live_app_picker.setEnabled(state.live_app is None and bool(state.live_apps))
        self.refresh_apps.setEnabled(not state.running)
        self.connect_app.setText("Disconnect" if state.live_app else "Connect and Play")
        connected = dict(state.live_apps).get(state.live_app)
        if connected:
            self.route_hint.set_full_text(f"{connected} → DSP Equalizer → Output")
        elif not state.live_apps:
            self.route_hint.set_full_text("Start playback in an app, then click Refresh.")
        else:
            self.route_hint.set_full_text("Select an app to connect.")

    def _loopback_controls(self):
        controls = QWidget()
        row = QHBoxLayout(controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.loopback_input = QComboBox()
        self.loopback_input.setAccessibleName("Capture from")
        self.loopback_input.setMinimumWidth(185)
        self.loopback_input.setMaximumWidth(300)
        self.loopback_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.loopback_input.currentIndexChanged.connect(self._choose_loopback_input)
        row.addWidget(label("Capture from", "muted"))
        row.addWidget(self.loopback_input, 1)
        return controls

    def _choose_loopback_input(self, index):
        if index >= 0:
            self._flush_settings()
            self.transport.send("live_input", self.loopback_input.itemData(index))

    def _sync_loopback(self, state, old):
        if old is None or state.system_loopback != old.system_loopback:
            self.loopback_controls.setVisible(state.system_loopback)
        if not state.system_loopback:
            return
        with QSignalBlocker(self.loopback_input):
            if old is None or state.live_inputs != old.live_inputs:
                self.loopback_input.clear()
                for device, name in state.live_inputs:
                    self.loopback_input.addItem(name, device)
            self.loopback_input.setCurrentIndex(self.loopback_input.findData(state.live_input))

    def _microphone_controls(self):
        controls = QWidget()
        row = QHBoxLayout(controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.microphone_input = QComboBox()
        self.microphone_input.setAccessibleName("Microphone input device")
        self.microphone_input.setMinimumWidth(185)
        self.microphone_input.setMaximumWidth(300)
        self.microphone_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.microphone_input.currentIndexChanged.connect(
            lambda index: self.transport.send("input_device", self.microphone_input.itemData(index))
        )
        self.microphone_monitor = QCheckBox("Monitor through output")
        self.microphone_monitor.setToolTip("Hear the captured signal on the selected output. Use headphones.")
        self.microphone_monitor.toggled.connect(lambda checked: self.transport.send("microphone_monitor", checked))
        row.addWidget(label("Input", "muted"))
        row.addWidget(self.microphone_input)
        row.addWidget(self.microphone_monitor)
        row.addStretch()
        return controls

    def _sync_microphone(self, state, old):
        if old is None or state.microphone != old.microphone:
            self.microphone_controls.setVisible(state.microphone)
        if not state.microphone:
            return
        if (old is None or state.input_devices != old.input_devices or state.input_device != old.input_device
                or (state.error and (not old.error or state.message != old.message))):
            with QSignalBlocker(self.microphone_input):
                self.microphone_input.clear()
                for index, name in state.input_devices:
                    self.microphone_input.addItem(name, index)
                self.microphone_input.setCurrentIndex(self.microphone_input.findData(state.input_device))
        if (old is None or not old.microphone or state.input_device != old.input_device
                or state.monitor != old.monitor or state.error):
            with QSignalBlocker(self.microphone_monitor):
                self.microphone_monitor.setChecked(state.monitor)

    def _transport_row(self):
        panel = Panel()
        row = QHBoxLayout()
        self.play = QPushButton("Play")
        self.play.setProperty("transportAccent", True)
        self.play.setMinimumWidth(76)
        self.play.setToolTip("Play or pause (Ctrl+Space)")
        self.play.clicked.connect(self._play_pause)
        self.stop = QPushButton("Stop")
        self.stop.clicked.connect(lambda: self.transport.send("stop"))
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setProperty("transportAccent", True)
        self.seek.setAccessibleName("File position")
        self.seek.setRange(0, MAX_SLIDER)
        self.seek.setSingleStep(MAX_SLIDER // 1000)
        self.seek.setPageStep(MAX_SLIDER // 20)
        self.seek.sliderMoved.connect(self._seek_preview)
        self.seek.sliderReleased.connect(lambda: self._send_seek(self.seek.value()))
        self.seek.valueChanged.connect(self._seek_step)
        self.time = label("00:00 / 00:00", "readout")
        self.time.setMinimumWidth(122)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Playback signal")
        self.mode.currentIndexChanged.connect(self._choose_mode)
        row.addWidget(self.play)
        row.addWidget(self.stop)
        row.addWidget(self.seek, 1)
        row.addWidget(self.time)
        row.addWidget(label("Signal", "muted"))
        row.addWidget(self.mode)
        row.addStretch()
        panel.body.addLayout(row)
        return panel

    def _eq_row(self):
        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.eq_controls = self._eq_toolbar()
        layout.addWidget(self.eq_controls)
        row = QHBoxLayout()
        row.setSpacing(8)
        layout.addLayout(row)
        channels = QWidget()
        fader_row = QHBoxLayout(channels)
        fader_row.setContentsMargins(0, 0, 0, 0)
        fader_row.setSpacing(row.spacing())
        self.fader_strip = FaderStrip(channels)
        row.addWidget(self.fader_strip, 1)
        self.gains = {}
        self.faders = []
        for index in range(MAX_BANDS):
            name = ("bass", "mid", "treble")[index] if index < 3 else f"band {index + 1}"
            control = FilterFader(name.title(), index)
            control.changed.connect(lambda i=index: self._fader_changed(i))
            control.kind_changed.connect(lambda kind, i=index: self._fader_kind_changed(i, kind))
            control.frequency_changed.connect(lambda hz, i=index: self._fader_frequency_changed(i, hz))
            control.parameter_changed.connect(lambda key, value, i=index: self._fader_parameter_changed(i, key, value))
            control.interaction_finished.connect(self._finish_fader_drag)
            control.details.clicked.connect(lambda _, i=index: self._open_displayed_band(i))
            self.faders.append(control)
            self.gains[name] = control
            fader_row.addWidget(control, 1)
        master = Gain("Master", "", -24, 0, -12)
        master.subtitle.hide()
        master.setAccessibleName("Master output attenuation")
        master.setFixedWidth(144)
        master.body.setContentsMargins(8, 6, 8, 6)
        self.gains["master"] = master
        row.addWidget(master)
        return group

    def _eq_toolbar(self):
        actions = Panel()
        row = QHBoxLayout()
        self.presets = QPushButton("Presets")
        self.preset_menu = QMenu(self.presets)
        self.preset_menu.setToolTipsVisible(True)
        self.preset_menu.aboutToShow.connect(self._fill_preset_menu)
        self.presets.setMenu(self.preset_menu)
        self.bypass = QCheckBox("Bypass EQ")
        self.bypass.setToolTip("Skip the EQ bands and keep master attenuation.")
        self.reset = QPushButton("Reset EQ")
        self.reset.clicked.connect(self._reset_eq)
        self.edit_bands = QPushButton("Band table…")
        self.edit_bands.setToolTip("Open the full band table in Filter Analysis.")
        self.edit_bands.clicked.connect(self._open_band_editor)
        self.add_band = QPushButton("+ Band")
        self.add_band.setToolTip(f"Design a filter and add it to the equalizer, up to {MAX_BANDS}.")
        self.add_band.clicked.connect(self._add_band)
        self.sidebar_toggle = QPushButton("Filters", checkable=True)
        self.sidebar_toggle.setToolTip("Show or hide the filter sidebar.")
        self.sidebar_toggle.toggled.connect(self._toggle_sidebar)
        self.open_analysis = QPushButton("Filter Analysis")
        self.open_analysis.clicked.connect(self._open_analysis_window)
        self.eq_hint = ElidedLabel("")
        self.eq_hint.setProperty("muted", True)
        self.eq_hint.setMinimumWidth(82)
        row.addWidget(label("EQUALIZER", "caption"))
        row.addWidget(self.eq_hint, 1)
        for control in (self.add_band, self.presets, self.bypass, self.reset,
                        self.edit_bands, self.sidebar_toggle, self.open_analysis):
            row.addWidget(control)
        actions.body.addLayout(row)
        return actions

    def _attach_music_transport(self):
        self.listening_tools = QPushButton("Loop / A–B", checkable=True)
        self.listening_tools.setToolTip("Show loop markers and the original/processed listening switch.")
        self.listening_tools.toggled.connect(lambda _: self._show_music_transport(self.transport.state))
        self.spectrum.music_tools_layout.insertWidget(1, self.listening_tools)
        self.music_transport = QWidget()
        row = QHBoxLayout(self.music_transport)
        row.setContentsMargins(0, 0, 0, 0)
        self.loop_start = QPushButton("Set loop start")
        self.loop_end = QPushButton("Set loop end")
        self.loop_start.clicked.connect(lambda: self._mark_loop(0))
        self.loop_end.clicked.connect(lambda: self._mark_loop(1))
        self.loop_toggle = QPushButton("Loop", checkable=True)
        self.loop_toggle.toggled.connect(self._toggle_loop)
        self.loop_time = label("", "readout")
        self.audition = QComboBox()
        self.audition.setAccessibleName("A/B audition signal")
        self.audition.setToolTip("Compare the same passage while both spectra remain visible.")
        self.audition.addItems(["B · Processed", "A · Original"])
        self.audition.currentIndexChanged.connect(
            lambda index: self.transport.send("audition", index == 1)
        )
        self.level_match = QCheckBox("Match levels")
        self.level_match.setToolTip("Match A/B listening levels by attenuating the louder signal.")
        self.level_match.toggled.connect(lambda checked: self.transport.send("match_audition", checked))
        for control in (self.loop_start, self.loop_end, self.loop_toggle, self.loop_time):
            row.addWidget(control)
        row.addStretch()
        row.addWidget(self.level_match)
        row.addWidget(label("Listen to"))
        row.addWidget(self.audition)
        self.spectrum.body.insertWidget(2, self.music_transport)
        self.spectrum.mode.currentTextChanged.connect(
            lambda _: self._show_music_transport(self.transport.state)
        )
        self.music_transport.hide()

    def _show_music_transport(self, state):
        available = not self.spectrum.is_signature and (
            self.spectrum.is_music or state.loop is not None
            or state.audition_original or state.match_audition or state.live
        )
        self.listening_tools.setText("A–B" if state.live else "Loop / A–B")
        self.listening_tools.setVisible(available)
        self.music_transport.setVisible(available and self.listening_tools.isChecked())

    def _mark_loop(self, index):
        state = self.transport.state
        if state.info is None or state.live:
            return
        markers = list(self.loop_markers)
        markers[index] = state.position
        self.loop_markers = tuple(markers)
        self._show_loop_time(state.info)
        if state.loop:
            self.transport.send("loop", self.loop_markers)

    def _show_loop_time(self, info):
        if not info or info.live:
            self.loop_time.clear()
            return
        times = (f"{clock(frame, info.sample_rate)}.{frame % info.sample_rate * 10 // info.sample_rate}"
                 for frame in self.loop_markers)
        self.loop_time.setText(" – ".join(times))

    def _toggle_loop(self, enabled):
        self.transport.send("loop", self.loop_markers if enabled else None)

    def _status_row(self):
        panel = Panel()
        panel.setObjectName("statusPanel")
        row = QHBoxLayout()
        self.audio_format = label("— Hz    — channels", "readout")
        self.status = label("Empty", "readout")
        self.status.setMinimumWidth(68)
        self.backend = ElidedLabel("")
        self.peak = label("Sample peak —", "readout")
        self.peak_meter = QProgressBar()
        self.peak_meter.setAccessibleName("Output sample peak in dBFS")
        self.peak_meter.setFixedSize(86, 9)
        self.peak_meter.setRange(-60, 0)
        self.peak_meter.setValue(-60)
        self.peak_meter.setTextVisible(False)
        self.peak_meter.setProperty("peakMeter", True)
        self.clip = QPushButton("CLIP")
        self.clip.setToolTip("Output exceeded full scale. Click to clear the clipping indicator.")
        self.clip.setProperty("clipIndicator", True)
        self.clip.clicked.connect(self._clear_clip)
        self.clip.hide()
        row.addWidget(self.audio_format)
        row.addWidget(self.status)
        row.addWidget(self.backend, 1)
        row.addWidget(self.peak)
        row.addWidget(self.peak_meter)
        row.addWidget(self.clip)
        panel.body.addLayout(row)
        return panel

    def _clear_clip(self):
        self.peak_clipped = False
        self.clip.hide()
        self.peak.setStyleSheet("")

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open audio file", "",
                                              "Audio (*.wav *.wave *.mp3 *.flac *.aif *.aiff *.ogg);;"
                                              "All files (*)")
        if path:
            self.transport.send("load", path)

    def _play_pause(self):
        state = self.transport.state
        if state.info is not None and self.play.isEnabled():
            self._flush_settings()
            self.transport.send("pause" if state.running else "play")

    def _choose_source(self, index):
        if index >= 0:
            self._flush_settings()
            if index < 2:
                self.transport.send("system_audio" if index == 1 else "file_source")
            elif index == 4:
                self.transport.send("microphone")
            else:
                self.transport.send("test_signal", "sweep" if index == 2 else "pink")

    def _choose_device(self, index):
        if index >= 0:
            command = "live_device" if self.transport.state.system_live else "device"
            self.transport.send(command, self.output.itemData(index))

    def _choose_mode(self, index):
        if index >= 0:
            self._flush_settings()
            self.transport.send("processed", bool(self.mode.itemData(index)))

    def _scope_requested(self, enabled):
        self.timer.setInterval(16 if enabled else 25)
        self.transport.send("scope", enabled)

    def _open_analysis_window(self):
        if self.analysis_window.isMinimized():
            self.analysis_window.showNormal()
        else:
            self.analysis_window.show()
        self.analysis_window.raise_()
        self.analysis_window.activateWindow()

    def _open_band_editor(self):
        self.inspection.tabs.setCurrentIndex(self.inspection.band_tab)
        self._open_analysis_window()

    def _open_displayed_band(self, position):
        if position < len(self._filter_order):
            self._open_band(self._filter_order[position])

    def _toggle_sidebar(self, visible):
        if self.sidebar.parentWidget() is self.analysis_window:
            if visible:
                self._open_analysis_window()
            else:
                self._restore_sidebar()
        else:
            self.sidebar.setVisible(visible)
        self._fit_spectrum_controls()

    def _pop_out_sidebar(self):
        if self.sidebar.parentWidget() is self.analysis_window:
            self._restore_sidebar()
            return
        self.analysis_layout.insertWidget(0, self.sidebar)
        self.sidebar.expand.setText("Dock")
        self.sidebar.show()
        self._fit_spectrum_controls()
        self.analysis_window.resize(1280, 760)
        self.inspection.tabs.setCurrentIndex(0)
        self._open_analysis_window()

    def _restore_sidebar(self, *_):
        if self.sidebar.parentWidget() is self.analysis_window:
            self.content_layout.addWidget(self.sidebar)
            self.sidebar.expand.setText("Pop out")
            self.sidebar.setVisible(self.sidebar_toggle.isChecked())
            self._fit_spectrum_controls()

    def _visualizer_dock(self):
        dock = QWidget()
        self.visualizer_layout = QVBoxLayout(dock)
        self.visualizer_layout.setContentsMargins(0, 0, 0, 0)
        self.visualizer_layout.addWidget(self.spectrum)
        self.visualizer_placeholder = Panel()
        self.visualizer_placeholder.body.addStretch()
        self.visualizer_placeholder.body.addWidget(label("Visualizer is in a separate window.", "muted"),
                                                   alignment=Qt.AlignmentFlag.AlignHCenter)
        buttons = QHBoxLayout()
        buttons.addStretch()
        show = QPushButton("Show window")
        show.clicked.connect(self._show_visualizer_window)
        buttons.addWidget(show)
        dock_button = QPushButton("Dock visualizer")
        dock_button.clicked.connect(self._dock_visualizer)
        buttons.addWidget(dock_button)
        buttons.addStretch()
        self.visualizer_placeholder.body.addLayout(buttons)
        self.visualizer_placeholder.body.addStretch()
        self.visualizer_layout.addWidget(self.visualizer_placeholder)
        self.visualizer_placeholder.hide()
        return dock

    def _visualizer_is_detached(self):
        return self.visualizer_window is not None and self.spectrum.parentWidget() is self.visualizer_window

    def _detach_visualizer(self):
        if self.visualizer_window is None:
            self.visualizer_window = VisualizerWindow(self, self.spectrum)
            self.visualizer_window.setStyleSheet(self.styleSheet())
            self.visualizer_window.closing.connect(self._dock_visualizer)
            self.visualizer_window.layout_changed.connect(self._fit_spectrum_controls)
            QShortcut(QKeySequence(Qt.Key.Key_Escape), self.visualizer_window,
                      activated=self._exit_visualizer_fullscreen)
            QShortcut(QKeySequence("Ctrl+Space"), self.visualizer_window, activated=self._play_pause)
        window = self.visualizer_window
        if not self._visualizer_is_detached():
            if window.screen() is not self.screen():
                window.setScreen(self.screen())
            window.layout().addWidget(self.spectrum)
            self.visualizer_placeholder.show()
            self.spectrum.show()
        return window

    def _show_visualizer_window(self):
        if self._visualizer_is_detached():
            window = self.visualizer_window
            if window.isMinimized():
                window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()

    def _dock_visualizer(self):
        if not self._visualizer_is_detached():
            return
        self.visualizer_window.hide()
        self.visualizer_layout.insertWidget(0, self.spectrum)
        self.visualizer_window.setWindowState(Qt.WindowState.WindowNoState)
        self.visualizer_placeholder.hide()
        self.spectrum.show()
        self._fullscreen_from_dock = False
        self._fit_spectrum_controls()

    def _toggle_visualizer_dock(self):
        if self._visualizer_is_detached():
            self._dock_visualizer()
        else:
            self._detach_visualizer().showNormal()
            self._fit_spectrum_controls()
            self._show_visualizer_window()

    def _toggle_visualizer_fullscreen(self):
        if self._visualizer_is_detached() and self.visualizer_window.isFullScreen():
            self._exit_visualizer_fullscreen()
            return
        self._fullscreen_from_dock = not self._visualizer_is_detached()
        window = self._detach_visualizer()
        self._visualizer_was_maximized = not self._fullscreen_from_dock and window.isMaximized()
        window.showFullScreen()
        self._fit_spectrum_controls()
        self._show_visualizer_window()

    def _exit_visualizer_fullscreen(self):
        if self._visualizer_is_detached() and self.visualizer_window.isFullScreen():
            if self._fullscreen_from_dock:
                self._dock_visualizer()
            elif self._visualizer_was_maximized:
                self.visualizer_window.showMaximized()
            else:
                self.visualizer_window.showNormal()

    def _fit_spectrum_controls(self):
        detached = self._visualizer_is_detached()
        if detached:
            compact = self.visualizer_window.width() < 920
        else:
            sidebar_docked = self.sidebar.parentWidget() is not self.analysis_window and self.sidebar_toggle.isChecked()
            compact = self.width() < (1160 if sidebar_docked else 920)
        self.spectrum.compact_controls(compact)
        self.spectrum.set_window_controls(detached=detached,
                                          fullscreen=detached and self.visualizer_window.isFullScreen())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "transport"):
            self._fit_source_controls(self.transport.state.live)
        if hasattr(self, "analysis_window"):
            self._fit_spectrum_controls()

    def showEvent(self, event):
        super().showEvent(event)
        self.windowHandle().installEventFilter(self.spectrum.crt_display)

    def _open_band(self, index):
        if index not in self._displayed_bands:
            return
        if index not in self.band_windows:
            window = QDialog(self, Qt.WindowType.Window)
            window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            window.resize(950, 700)
            layout = QVBoxLayout(window)
            fields = FilterSettings()
            fields.apply_band.connect(lambda band: self._change_band(index, band, immediate=True))
            fields.remove_band.connect(lambda: self._remove_band(index))
            panel = FilterPanel(band_index=index)
            panel.set_palette(self.palette_spec)
            QShortcut(QKeySequence.StandardKey.Copy, panel.table,
                      context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
                      activated=lambda: panel.copy_coefficients(selected_only=True))
            layout.addWidget(fields)
            layout.addWidget(panel, 1)
            self.band_windows[index] = window, fields, panel
            window.finished.connect(lambda: self.band_windows.pop(index, None))
        window, fields, panel = self.band_windows[index]
        state = self.transport.state
        self._sync_band_window(index, window, fields, state)
        panel.update_data(state.snapshot, self._current_inspection(state), state.capabilities)
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()

    def _sync_band_window(self, index, window, fields, state):
        name, band = self._displayed_bands[index]
        window.setWindowTitle(f"{name.title()} Filter")
        rate = state.info.sample_rate if state.info else 48_000
        editable = ("configurable_bands" in state.capabilities and state.processed
                    and (not state.running or "live_updates" in state.capabilities))
        fields.set_band(band, rate, editable, state.running and not state.settings.bypass)

    def _seek_preview(self, value):
        info = self.transport.state.info
        if info and info.frames:
            self._set_time(round(value * info.frames / MAX_SLIDER), info)

    def _seek_step(self, value):
        if not self.seek.isSliderDown():
            self._send_seek(value)

    def _send_seek(self, value):
        info = self.transport.state.info
        if info and info.frames:
            self.transport.send("seek", round(value * info.frames / MAX_SLIDER))

    def _set_time(self, frame, info):
        self.time.setText(f"{clock(frame, info.sample_rate)} / {clock(info.frames, info.sample_rate)}")

    def _sync_settings(self, settings):
        self.gains["master"].set_value(settings.master_gain_db)
        with QSignalBlocker(self.bypass), QSignalBlocker(self.inspection.q):
            self.bypass.setChecked(settings.bypass)
            self.inspection.q.setValue(settings.mid.q if settings.mid.q is not None else 1.0)

    def _settings_from_controls(self):
        current = self.transport.state.settings
        if current.bands is not None:
            return replace(current, master_gain_db=self.gains["master"].value(),
                           bypass=self.bypass.isChecked())
        return replace(
            current,
            bass=replace(current.bass, gain_db=self.gains["bass"].value()),
            mid=replace(current.mid, gain_db=self.gains["mid"].value(), q=self.inspection.q.value()),
            treble=replace(current.treble, gain_db=self.gains["treble"].value()),
            master_gain_db=self.gains["master"].value(), bypass=self.bypass.isChecked(),
        )

    def _send_settings(self):
        if "configurable_bands" in self.transport.state.capabilities:
            self.transport.send("output_settings", self.gains["master"].value(), self.bypass.isChecked())
        else:
            self.transport.send("settings", self._settings_from_controls())

    def _apply_bands(self, bands):
        self.band_timer.stop()
        if bands is not None:
            self._bands = bands
        if self.settings_timer.isActive():
            self.settings_timer.stop()
            self._send_settings()
        self._band_edit_token += 1
        self.transport.send("edit_bands", bands, self._band_edit_token)

    def _send_band_edit(self):
        self._apply_bands(self._bands)

    def _change_band(self, index, band, *, immediate=False):
        if index < len(self._bands):
            self._bands = self._bands[:index] + (band,) + self._bands[index + 1:]
            if immediate:
                self._send_band_edit()
            else:
                self.band_timer.start()

    def _fader_changed(self, position):
        if "configurable_bands" not in self.transport.state.capabilities:
            self.settings_timer.start()
            return
        if position < len(self._filter_order):
            index = self._filter_order[position]
            band = self._bands[index]
            if band.kind in GAIN_FILTERS:
                self._change_band(index, replace(band, gain_db=self.faders[position].value()))

    def _fader_kind_changed(self, position, kind):
        if position < len(self._filter_order):
            index = self._filter_order[position]
            band = self._bands[index]
            updated = replace(band, kind=kind, gain_db=band.gain_db if kind in GAIN_FILTERS else 0,
                              q=(band.q if band.q is not None else 1) if kind in Q_FILTERS else None)
            self._change_band(index, updated, immediate=True)

    def _fader_frequency_changed(self, position, frequency):
        if position < len(self._filter_order):
            index = self._filter_order[position]
            self._change_band(index, replace(self._bands[index], frequency_hz=frequency))

    def _fader_parameter_changed(self, position, key, value):
        if position < len(self._filter_order):
            index = self._filter_order[position]
            self._change_band(index, replace(self._bands[index], **{key: value}))

    def _finish_fader_drag(self):
        state = self.transport.state
        if self.band_timer.isActive():
            self._send_band_edit()
        adjustable = state.processed and (not state.running or "live_updates" in state.capabilities)
        self._update_filters(state, adjustable)

    def _add_band(self):
        if len(self._bands) >= MAX_BANDS:
            return
        if self.filter_designer is None:
            state = self.transport.state
            rate = state.info.sample_rate if state.info else 48_000
            designer = FilterDesigner(self, rate, latency_locked=state.running and not state.settings.bypass)
            designer.filter_added.connect(self._accept_new_band)
            designer.finished.connect(self._close_filter_designer)
            self.filter_designer = designer
        self.filter_designer.show()
        self.filter_designer.raise_()
        self.filter_designer.activateWindow()

    def _accept_new_band(self, band):
        if len(self._bands) < MAX_BANDS:
            name = next_band_label({current.label for current in self._bands})
            self._apply_bands(self._bands + (replace(band, label=name),))

    def _close_filter_designer(self, *_):
        self.filter_designer = None

    def _remove_band(self, index):
        if index < len(self._bands):
            self._apply_bands(self._bands[:index] + self._bands[index + 1:])

    def _flush_settings(self):
        if self.settings_timer.isActive():
            self.settings_timer.stop()
            self._send_settings()
        if self.band_timer.isActive():
            self._send_band_edit()

    def _reset_eq(self):
        if "configurable_bands" in self.transport.state.capabilities:
            self._apply_bands(None)
            return
        for name in BAND_NAMES:
            self.gains[name].set_value(0)
        with QSignalBlocker(self.inspection.q):
            self.inspection.q.setValue(1.0)
        self.settings_timer.stop()
        self._send_settings()

    def _export_file(self):
        info = self.transport.state.info
        if info is None or info.path is None:
            return
        default = str(info.path.with_name(f"{info.path.stem}-equalized.wav"))
        path = save_path(self, "Export equalized WAV", default, "24-bit PCM WAV (*.wav)", "wav")
        if path:
            self._flush_settings()
            self.transport.send("export", Path(path))

    def _report_export(self, result):
        if result.error:
            QMessageBox.warning(self, "Export", f"Export failed. {result.error}")
        elif result.clipping:
            current = result.request.settings.master_gain_db
            if current <= -24:
                QMessageBox.warning(self, "Export", "Sample peaks exceed full scale at −24 dB master. "
                                    "Export cancelled. Adjust the EQ and try again.")
                return
            lower, accepted = QInputDialog.getDouble(
                self, "Sample peaks exceed full scale",
                "Choose a lower master gain in dB to render again, or cancel.",
                max(-24, current - 3), -24, current - 0.5, 1, step=0.5,
            )
            lower = round(lower * 2) / 2
            if accepted:
                request = replace(result.request, settings=replace(result.request.settings,
                                                                   master_gain_db=lower))
                self.transport.send("export_request", request)
        else:
            QMessageBox.information(self, "Export complete",
                                    f"Saved 24-bit PCM WAV to\n{result.request.destination}")

    def _state_changed(self, state, old):
        info = state.info
        caps = state.capabilities
        self._sync_live_route(state, old)
        self._sync_loopback(state, old)
        self._sync_microphone(state, old)
        if old is None or old.live != state.live:
            self.source_details.setVisible(not state.live)
            self._fit_source_controls(state.live)
        if old is None or info != old.info:
            file_source = info is None or info.path is not None
            self.open.setVisible(file_source)
            self.export.setVisible(file_source)
            self.sidebar.set_analysis(None, info.sample_rate if info else 48_000)
            self.loop_markers = (0, info.frames) if info and not info.live else (0, 0)
            self._show_loop_time(info)
            if info:
                if state.system_live and not state.system_loopback:
                    self.filename.set_full_text(info.name, f"Route a playing app to {info.name}.")
                elif state.live:
                    self.filename.set_full_text(info.name)
                elif info.path is not None:
                    self.filename.set_full_text(info.path.name, str(info.path))
                else:
                    self.filename.set_full_text(info.name, "Repeatable test signal at −12 dBFS peak.")
                self.spectrum.format(info.sample_rate, info.channels)
                channels = "Mono" if info.channels == 1 else "Stereo"
                self.audio_format.setText(f"{info.sample_rate:,} Hz    {channels}")
            else:
                self.filename.set_full_text("No file open")
                self.audio_format.setText("— Hz    — channels")
                self.time.setText("00:00 / 00:00")
                self.spectrum.format(48_000, 1)
                with QSignalBlocker(self.seek):
                    self.seek.setValue(0)
        if old is None or state.system_audio_reason != old.system_audio_reason:
            item = self.source.model().item(1)
            item.setEnabled(not state.system_audio_reason)
            item.setToolTip(state.system_audio_reason or "Capture audio from other apps.")
        if old is None or info != old.info or state.microphone != old.microphone or state.error:
            index = 4 if state.microphone else 1 if state.system_live else 0
            if info and not info.live and info.path is None:
                index = 2 if info.name == "Sine sweep" else 3
            with QSignalBlocker(self.source):
                self.source.setCurrentIndex(index)
        if old is None or state.generation != old.generation:
            self.spectrum.clear()
            self._display_error = ""
            self.peak.setText("Sample peak —")
            self.peak_meter.setValue(-60)
            self._clear_clip()
            self.last_display = None
        self.peak_meter.setVisible("levels" in caps)
        outputs, selected = self._output_choices(state)
        if (old is None or (outputs, selected) != self._output_choices(old)
                or state.error and self.output.currentData() != selected):
            with QSignalBlocker(self.output):
                self.output.clear()
                for index, name in outputs:
                    self.output.addItem(name, index)
                self.output.setCurrentIndex(max(0, self.output.findData(selected)))
        if (old is None or caps != old.capabilities or state.processed != old.processed
                or state.backend_error != old.backend_error):
            with QSignalBlocker(self.mode):
                self.mode.clear()
                if "eq" in caps:
                    self.mode.addItem("Processed EQ", True)
                    self.mode.addItem("Original only", False)
                elif state.backend_error:
                    self.mode.addItem("Original — DSP unavailable", False)
                else:
                    self.mode.addItem("Original — DSP pending", False)
            self.mode.setEnabled("eq" in caps)
            self.mode.setToolTip(state.backend_error)
        if (old is None or state.live != old.live or caps != old.capabilities
                or state.processed != old.processed or state.audition_original != old.audition_original
                or state.backend_error != old.backend_error):
            processed = state.processed and not (state.live and state.audition_original)
            with QSignalBlocker(self.mode):
                self.mode.setCurrentIndex(max(0, self.mode.findData(processed)))
        if (old is None or info != old.info or caps != old.capabilities
                or state.processed != old.processed):
            self.spectrum.capabilities(caps, state.processed)
        playing = state.running
        if state.microphone or state.system_loopback:
            self.play.setText("Pause Capture" if playing else "Start Capture")
        else:
            self.play.setText("Pause" if playing else "Play")
        self._update_play_actions(state)
        self.stop.setEnabled(info is not None)
        self.seek.setVisible(not state.live)
        self.seek.setEnabled(bool(info and info.frames))
        seekable = bool(info and not state.live)
        for control in (self.loop_start, self.loop_end, self.loop_toggle):
            control.setVisible(not state.live)
            control.setEnabled(seekable)
        self.loop_time.setVisible(not state.live)
        self.audition.setEnabled(bool(info and state.processed))
        self.level_match.setEnabled(bool(info and state.processed))
        with QSignalBlocker(self.loop_toggle), QSignalBlocker(self.audition), QSignalBlocker(self.level_match):
            self.loop_toggle.setChecked(state.loop is not None)
            self.loop_toggle.setText("Loop on" if state.loop is not None else "Loop")
            self.audition.setCurrentIndex(int(state.audition_original))
            self.level_match.setChecked(state.match_audition)
        self._show_music_transport(state)
        self._update_position(state)
        if not self.settings_timer.isActive() and (
            old is None or state.settings != old.settings
            or (state.error and (state.message != old.message or not old.error))
        ):
            self._sync_settings(state.settings)

        adjustable = state.processed and (not playing or "live_updates" in caps)
        self._update_filters(state, adjustable)
        if self.filter_designer is not None:
            rate = info.sample_rate if info else 48_000
            self.filter_designer.fields.set_context(
                rate, adjustable and len(self._bands) < MAX_BANDS, playing and not state.settings.bypass,
            )
        self.gains["master"].setEnabled(adjustable)
        fir = any(band.enabled and band.kind.startswith("fir_") for _, band in state.settings.named_bands())
        self.bypass.setEnabled(adjustable and not (fir and playing))
        configurable = "configurable_bands" in caps
        self.presets.setEnabled(configurable and adjustable)
        reset_requires_pause = (fir and not state.settings.bypass if configurable
                                else self.inspection.q.value() != 1.0)
        can_reset = not playing or not reset_requires_pause
        self.reset.setEnabled(adjustable and can_reset)
        self.reset.setToolTip("" if can_reset else "Pause playback to reset the EQ.")
        self.inspection.q.setVisible(not configurable)
        self.inspection.q.setEnabled(state.processed and not playing and not configurable)
        self.edit_bands.setVisible(configurable)
        editor = self.inspection.band_editor
        editor.sync(state.settings, info.sample_rate if info else 48_000)
        editor.setEnabled(state.processed and not playing)
        if state.backend_error:
            self.eq_hint.set_full_text("DSP unavailable.", state.backend_error)
        elif not state.processed:
            self.eq_hint.set_full_text("Original only" if "eq" in caps else "DSP pending")
        elif not adjustable:
            self.eq_hint.set_full_text("Pause to adjust EQ.")
        else:
            self.eq_hint.set_full_text(f"{len(self._displayed_bands)} of {MAX_BANDS} filters"
                                       if configurable else "Bypass keeps master gain.")

        missing = sorted({"eq", "levels"} - caps)
        self.export.setEnabled(bool(info and info.path and not missing and not state.exporting))
        self.export.setText("Exporting…" if state.exporting else "Export…")
        self.export.setToolTip(f"Export pending · requires {', '.join(missing)}."
                               if missing else "Render 24-bit PCM WAV with current EQ settings.")
        if info and info.path is None:
            self.export.setToolTip("WAV export is available for files.")
        self.status.setText(state.mode)
        self._show_backend_status(state)

    def _update_position(self, state):
        info = state.info
        if state.live:
            self.time.setText(f"LIVE · {clock(state.position, info.sample_rate)}")
        elif info and not self.seek.isSliderDown():
            with QSignalBlocker(self.seek):
                self.seek.setValue(round(state.position * MAX_SLIDER / info.frames))
            self._set_time(state.position, info)

    def _show_backend_status(self, state):
        capability_names = {"eq": "EQ", "live_updates": "live EQ", "filter_analysis": "filter analysis",
                            "levels": "levels", "spectrum": "spectrum", "music_spectrum": "Music spectrum",
                            "master_compensated_spectrum": "master comparison",
                            "configurable_bands": "band editor", "configurable_music": "Music controls"}
        capability = "DSP ready · " + ", ".join(capability_names[name] for name in sorted(state.capabilities))
        if state.backend_error:
            capability = ""
        elif not state.capabilities:
            capability = "Student DSP pending"
        routing = "" if state.live else state.device_message
        notes = [text for text in (state.backend_error, state.message, routing, capability) if text]
        self.backend.set_full_text(self._display_error or " · ".join(notes))
        self._style_status(state)

    def _update_filters(self, state, adjustable):
        rate = state.info.sample_rate if state.info else 48_000
        named = state.settings.named_bands()
        configurable = "configurable_bands" in state.capabilities
        dragging = any(fader.interacting for fader in self.faders)
        key = (named, rate, adjustable, configurable, state.running, state.band_edit,
               state.error, state.message, state.settings.bypass, state.capabilities, dragging)
        if key == self._filter_key:
            return
        if configurable and (state.band_edit != self._band_edit_token or self.band_timer.isActive()):
            return
        self._filter_key = key
        if len(named) < len(self._displayed_bands):
            for window, _, _ in tuple(self.band_windows.values()):
                window.close()
        ordered = ordered_filters(state.settings)
        previous_order = self._filter_order
        if not dragging or len(self._filter_order) != len(named):
            self._filter_order = tuple(index for index, _, _ in ordered)
        focused_fader = next(
            ((source, control) for position, source in enumerate(previous_order)
             for control in ("slider", "spin", "frequency", "frequency_value", "frequency_multiplier", "kind", "parameter")
             if getattr(self.faders[position], control).hasFocus()), None
        ) if self._filter_order != previous_order else None
        self._displayed_bands = {index: (name, band) for index, name, band in ordered}
        self._bands = tuple(band for _, band in named)
        self.add_band.setVisible(configurable)
        self.add_band.setEnabled(configurable and adjustable and len(self._bands) < MAX_BANDS)
        self.sidebar_toggle.setEnabled("eq" in state.capabilities)
        self.sidebar.set_bands(tuple((index, *self._displayed_bands[index]) for index in self._filter_order))
        self.fader_strip.setVisible(bool(named))
        for index, fader in enumerate(self.faders):
            visible = index < len(named)
            fader.setVisible(visible)
            fader.setEnabled(adjustable or configurable)
            fader.details.setVisible("eq" in state.capabilities)
            if visible:
                source = self._filter_order[index]
                set_band_color(fader.title, source)
                fader.set_band(*self._displayed_bands[source], rate, configurable=configurable,
                               editable=configurable and adjustable,
                               latency_locked=state.running and not state.settings.bypass)
                fader.slider.setEnabled(adjustable and fader.adjusts_gain)
                fader.spin.setEnabled(adjustable and fader.adjusts_gain)
        if focused_fader is not None:
            source, control = focused_fader
            if source in self._filter_order:
                fader = self.faders[self._filter_order.index(source)]
                getattr(fader, control).setFocus()
                self.fader_strip.ensureWidgetVisible(fader, 8, 0)
        for index, (window, fields, _) in tuple(self.band_windows.items()):
            self._sync_band_window(index, window, fields, state)

    @staticmethod
    def _output_choices(state):
        if state.system_live:
            return state.live_outputs, state.live_device
        return ((None, "System default"), *state.devices), state.device

    def _current_inspection(self, state):
        worker = self.transport.analysis
        inspection = worker.inspection if worker else None
        if (inspection is not None and state.snapshot is not None
                and inspection.generation == state.generation
                and inspection.revision == state.snapshot.revision):
            return inspection
        return None

    def _poll(self):
        if self.closing:
            if not self.transport.thread.is_alive():
                self.close()
            return
        state = self.transport.state
        old = self.previous
        if state is not old:
            # The audio cursor advances much more often than the dashboard controls change.
            if (old is not None and old.snapshot is state.snapshot
                    and replace(state, position=old.position, audible_revision=old.audible_revision) == old):
                if state.position != old.position:
                    self._update_position(state)
            else:
                self._state_changed(state, old)
            self.previous = state
        worker = self.transport.analysis
        inspection = self._current_inspection(state)
        inspection_changed = (inspection is not self.last_inspection or old is None
                              or state.snapshot is not old.snapshot or state.capabilities != old.capabilities)
        if (inspection_changed or state.info != old.info or state.processed != old.processed
                or state.audition_original != old.audition_original):
            self.spectrum.response_preview.update_response(
                inspection.analysis if inspection else None,
                state.info.sample_rate if state.info else 48_000,
                original=state.audition_original or ("eq" in state.capabilities and not state.processed),
                bypass=state.settings.bypass,
                available="filter_analysis" in state.capabilities,
                has_source=state.info is not None,
            )
        if inspection_changed:
            self.inspection.update_data(state.snapshot, inspection, state.capabilities)
            self.sidebar.set_analysis(inspection.analysis if inspection else None,
                                      state.info.sample_rate if state.info else 48_000)
            for _, _, panel in tuple(self.band_windows.values()):
                panel.update_data(state.snapshot, inspection, state.capabilities)
            self.last_inspection = inspection

        display = worker.display if worker else None
        if (display is not None and display is not self.last_display
                and display.stamp.generation == state.generation
                and display.stamp.revision == state.audible_revision
                and state.mode in ("Playing", "Ended")):
            self.last_display = display
            self.spectrum.update_display(display)
            if display.levels:
                db = max(display.levels.peak_dbfs)
                self.peak.setText(f"Sample peak {db:+.1f} dBFS")
                self.peak_meter.setValue(round(max(-60, min(0, db))))
                if not self.peak_clipped and display.levels.over_full_scale.any():
                    self.peak_clipped = True
                    self.clip.show()
                    self.peak.setStyleSheet(f"color: {self.palette_spec.error}")
            if display.error != self._display_error:
                self._display_error = display.error
                self._show_backend_status(state)
        try:
            result = self.transport.export_results.get_nowait()
        except Empty:
            return
        self._report_export(result)

    def closeEvent(self, event):
        self._dock_visualizer()
        for window, _, _ in tuple(self.band_windows.values()):
            window.close()
        if self.analysis_window.isVisible():
            self.analysis_window.close()
        if self.transport.thread.is_alive():
            self.closing = True
            self.centralWidget().setEnabled(False)
            self.status.setText("Closing")
            self.transport.close()
            event.ignore()
        else:
            event.accept()
