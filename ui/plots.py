"""Render student-supplied data and the z-plane reference geometry."""
from math import ceil, floor, log10

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
    QGraphicsEllipseItem, QGraphicsView, QHBoxLayout, QHeaderView, QMessageBox, QPushButton, QSizePolicy, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
import pyqtgraph as pg
from PySide6.QtGui import QColor, QImage, QPainter

from ui import theme
from ui.bands import BandEditor
from audio.analysis import grouped_music_spectrum
from ui.aurora import AuroraView
from ui.crt import CrtDisplay
from ui.spectrogram import SpectrogramView
from ui.signature_views import ContourStudy, PhosphorScope
from ui.widgets import ElidedLabel, Panel, fit_response_y, frequency_text, label, ordered_filters, save_path
from contracts import EqualizerSettings, FILTER_TYPES, GAIN_FILTERS, MusicSpectrumConfig, SpectrumConfig


def plot(y_title, y_units=None, *, frequency=False, legend=True):
    widget = pg.PlotWidget(background=theme.CLASSIC.panel)
    widget.setMinimumHeight(100)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    item = widget.getPlotItem()
    item.setLabel("left", f"{y_title} ({y_units})" if y_units else y_title)
    item.setLabel("bottom", "Frequency (Hz)" if frequency else "Real")
    item.setLogMode(x=frequency, y=False)
    item.showGrid(x=True, y=True, alpha=0.35)
    item.setMenuEnabled(False)
    for side in ("left", "bottom"):
        axis = item.getAxis(side)
        axis.setSIPrefixEnableRanges(())
        axis.enableAutoSIPrefix(False)
        axis.setPen(theme.CLASSIC.grid)
        axis.setTextPen(theme.CLASSIC.muted)
    if legend:
        item.addLegend(offset=(10, 8), labelTextColor=theme.CLASSIC.text)
    return widget


def frequency_bounds(rate):
    high = min(20_000, rate / 2)
    low = min(20, rate / 4)
    return log10(low), log10(high)


def frequency_ticks(lower, upper):
    low, high = 10 ** lower, 10 ** upper
    if upper - lower >= 1.2:
        bins = (1, 2, 5) if upper - lower >= 2 else (1, 2, 3, 5, 7)
        values = [multiple * 10 ** decade for decade in range(floor(lower), ceil(upper) + 1)
                  for multiple in bins]
        values = [hz for hz in values if low * 0.99999 <= hz <= high * 1.00001]
    else:
        target = (high - low) / 5
        scale = 10 ** floor(log10(target))
        step = min((1, 2, 2.5, 5, 10), key=lambda multiple: abs(multiple * scale - target)) * scale
        values = [i * step for i in range(ceil(low / step - 1e-8), floor(high / step + 1e-8) + 1)]
    return [(log10(hz), frequency_text(hz).replace(" Hz", "").replace(" kHz", "k"))
            for hz in values]


def frequency_range(widget, rate, *, fixed=False):
    lower, upper = frequency_bounds(rate)
    widget.getAxis("bottom").setTicks([frequency_ticks(lower, upper)])
    widget.setLimits(xMin=lower, xMax=upper, minXRange=0.05)
    widget.setXRange(lower, upper, padding=0)
    if fixed:
        widget.setMouseEnabled(x=False, y=False)


class DisplayScreen(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("visualizerBezel")
        self.frame = QVBoxLayout(self)
        self.glass = QWidget()
        self.glass.setObjectName("visualizerGlass")
        self.glass.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.body = QHBoxLayout(self.glass)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(6)
        self.crt = CrtDisplay(self.glass)
        self.glass.setGraphicsEffect(self.crt)
        self.frame.addWidget(self.glass)

    def style_glass(self, palette, graphs):
        retro = palette is theme.RETRO_CRT
        self.crt.setEnabled(retro)
        self.frame.setContentsMargins(*(10, 8, 10, 8) if retro else (4, 4, 4, 4))
        # A warped cursor can paint outside the source plot's narrow dirty rectangles.
        update = (QGraphicsView.ViewportUpdateMode.FullViewportUpdate if retro
                  else QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        background = None if palette is theme.SKETCHED else theme.DISPLAY_SURFACES[palette]
        for graph in graphs:
            graph.setViewportUpdateMode(update)
            theme.apply_plot(graph, palette, background=background)


class ResponsePreview(QWidget):
    """Show the combined transfer magnitude of the selected playback signal."""

    def __init__(self):
        super().__init__()
        self._raster = None
        self.setObjectName("responsePreview")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 9, 12, 9)
        self.body.setSpacing(3)
        self.body.addWidget(label("EQ RESPONSE", "caption"))
        self.graph = plot("Gain", "dB", frequency=True, legend=False)
        self.graph.setAccessibleName("Combined equalizer magnitude response")
        self.graph.getPlotItem().hideButtons()
        self.baseline = pg.InfiniteLine(angle=0)
        self.graph.addItem(self.baseline, ignoreBounds=True)
        self.curve = self.graph.plot()
        self.body.addWidget(self.graph, 1)
        self.status = ElidedLabel("")
        self.status.setProperty("muted", True)
        self.body.addWidget(self.status)
        self.setFixedWidth(180)
        self.set_palette(theme.CLASSIC)

    def set_palette(self, palette):
        self._raster = None
        self.curve.setPen(pg.mkPen(palette.accent, width=2))
        self.baseline.setPen(pg.mkPen(palette.muted, style=Qt.PenStyle.DotLine))

    def update_response(self, analysis, rate, *, original, bypass, available, has_source):
        self._raster = None
        lower, upper = frequency_bounds(rate)
        self.graph.setMouseEnabled(x=False, y=False)
        self.graph.setXRange(lower, upper, padding=0)
        ticks = frequency_ticks(lower, upper)
        self.graph.getAxis("bottom").setTicks([[tick for tick in ticks
                                                if tick[1] in ("20", "100", "1k", "10k")]
                                               or ticks])
        traces = []
        if original:
            gain = np.zeros(2)
            self.curve.setData([10 ** lower, 10 ** upper], gain)
            traces.append(gain)
            status = "Original signal"
        elif analysis is not None:
            gain = analysis.effective_magnitude_db
            self.curve.setData(analysis.frequencies_hz, gain)
            traces.append(gain)
            status = "Bypassed · master only" if bypass else "Includes master gain"
        else:
            self.curve.clear()
            status = ("Response unavailable" if not available else
                      "Select an audio source" if not has_source else "Waiting for response")
        fit_response_y(self.graph, traces, 24)
        self.status.set_full_text(status)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._raster = None

    def raster_frame(self):
        if self._raster is None:
            self._raster = self.grab().toImage()
        return self._raster


class SpectrumPanel(Panel):
    MIN_DB = -120
    MAX_DB = 12
    music_config_changed = Signal(object)
    scope_requested = Signal(bool)
    SIGNATURES = {theme.NORTHERN_LIGHTS: "Aurora", theme.RETRO_CRT: "Phosphor Scope", theme.SKETCHED: "Contour Study"}
    FREQUENCY_VIEWS = (
        ("Full range", None), ("Bass", (20, 250)), ("Mids", (250, 4000)),
        ("Treble", (4000, 20_000)), ("Custom", None),
    )

    def __init__(self):
        super().__init__()
        self.palette_spec = theme.CLASSIC
        self._prior_mode = "Raw"
        bar = QHBoxLayout()
        self.display_heading = label("SPECTRUM", "caption")
        bar.addWidget(self.display_heading)
        bar.addStretch()
        self.mode = QComboBox()
        self.mode.setAccessibleName("Spectrum display mode")
        self.mode.addItems(("Raw", "Music", "Music Bars", "Spectrogram"))
        self.original = QCheckBox("Original")
        self.original.setChecked(True)
        self.processed = QCheckBox("Processed")
        self.processed.setChecked(True)
        self.freeze = QCheckBox("Freeze")
        self.freeze.setToolTip("Hold the current display while playback continues.")
        self.scope_trails = QCheckBox("Trails")
        self.scope_trails.setToolTip("Blend recent scope traces for a phosphor afterglow.")
        self.compensate = QCheckBox("Compensate Master")
        self.channel = QComboBox()
        self.channel.setAccessibleName("Spectrum channel")
        self.trace_controls = QWidget()
        trace_layout = QHBoxLayout(self.trace_controls)
        trace_layout.setContentsMargins(0, 0, 0, 0)
        for control in (self.original, self.processed, self.compensate, self.channel):
            trace_layout.addWidget(control)
        self.pop_out = QPushButton("Pop out")
        self.fullscreen = QPushButton("Fullscreen")
        self.response_toggle = QPushButton("EQ Response", checkable=True)
        self.response_toggle.setToolTip("Show the combined EQ response beside the visualizer.")
        self.set_window_controls(detached=False, fullscreen=False)
        for control in (self.mode, self.trace_controls, self.scope_trails, self.freeze,
                        self.response_toggle, self.pop_out, self.fullscreen):
            bar.addWidget(control)
        self.header_bar = bar
        self.header = QVBoxLayout()
        self.header.setSpacing(4)
        self.header.addLayout(bar)
        self.body.addLayout(self.header)
        self.frequency_tools = QWidget()
        tools = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.frequency_tools)
        self.frequency_tools_layout = tools
        tools.setContentsMargins(0, 0, 0, 0)
        self.music_tools_row = QWidget()
        self.music_tools_layout = QHBoxLayout(self.music_tools_row)
        self.music_tools_layout.setContentsMargins(0, 0, 0, 0)
        self.music_controls = QWidget()
        controls = QHBoxLayout(self.music_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        self.fft_size = QComboBox()
        self.fft_size.setAccessibleName("Music FFT window")
        for size in (8192, 16384, 32768):
            self.fft_size.addItem(f"{size:,} frames", size)
        self.averaging = QComboBox()
        self.averaging.setAccessibleName("Music time averaging")
        for caption, ms in (("Off", 0), ("150 ms", 150), ("500 ms", 500), ("2 s", 2000)):
            self.averaging.addItem(caption, ms)
        self.averaging.setCurrentIndex(1)
        self.difference = QCheckBox("EQ difference")
        self.difference.setToolTip("Processed minus original, using the displayed master setting.")
        controls.addWidget(label("FFT"))
        controls.addWidget(self.fft_size)
        controls.addWidget(label("Averaging"))
        controls.addWidget(self.averaging)
        controls.addWidget(self.difference)
        self.music_tools_layout.addWidget(self.music_controls)
        self.spectrogram_controls = QWidget()
        spectrogram_controls = QHBoxLayout(self.spectrogram_controls)
        spectrogram_controls.setContentsMargins(0, 0, 0, 0)
        self.spectrogram_signal = QComboBox()
        self.spectrogram_signal.setAccessibleName("Spectrogram signal")
        self.spectrogram_signal.addItems(("Original", "Processed"))
        spectrogram_controls.addWidget(label("Signal", "muted"))
        spectrogram_controls.addWidget(self.spectrogram_signal)
        self.music_tools_layout.addWidget(self.spectrogram_controls)
        self.music_tools_layout.addStretch()
        tools.addWidget(self.music_tools_row, 1)
        zoom_tools = QWidget()
        zoom_row = QHBoxLayout(zoom_tools)
        zoom_row.setContentsMargins(0, 0, 0, 0)
        zoom_row.addStretch()
        self.frequency_cursor = label("— Hz", "readout")
        self.frequency_cursor.setMinimumWidth(78)
        self.zoom = QComboBox()
        self.zoom.setAccessibleName("Frequency zoom range")
        self.zoom.setToolTip("Choose a range, scroll over the plot to zoom, or drag to pan.")
        for name, limits in self.FREQUENCY_VIEWS:
            self.zoom.addItem(name, limits)
        self.zoom.model().item(self.zoom.count() - 1).setEnabled(False)
        zoom_row.addWidget(self.frequency_cursor)
        zoom_row.addWidget(label("Zoom", "muted"))
        zoom_row.addWidget(self.zoom)
        tools.addWidget(zoom_tools)
        self.body.addWidget(self.frequency_tools)
        self.main_display = DisplayScreen()
        self.screen = self.main_display.glass
        self.crt_display = self.main_display.crt
        self.visualizer_pane = QWidget()
        screen_layout = QVBoxLayout(self.visualizer_pane)
        screen_layout.setContentsMargins(0, 0, 0, 0)
        screen_layout.setSpacing(6)
        self.main_display.body.addWidget(self.visualizer_pane, 1)
        self.response_preview = ResponsePreview()
        self.main_display.body.addWidget(self.response_preview)
        self.response_preview.hide()
        self.response_toggle.toggled.connect(self._show_response)
        self.screen.installEventFilter(self)
        self.body.addWidget(self.main_display, 1)
        self.graph = plot("Amplitude", "dBFS", frequency=True)
        self.graph.setMinimumHeight(132)
        self.graph.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.graph.setYRange(self.MIN_DB, self.MAX_DB, padding=0)
        self.graph.setLimits(yMin=self.MIN_DB, yMax=self.MAX_DB)
        self.dry = self.graph.plot(pen=pg.mkPen(self.palette_spec.original, width=2,
                                              style=Qt.PenStyle.DashLine), name="Original")
        self.wet = self.graph.plot(pen=pg.mkPen(self.palette_spec.accent, width=2), name="Processed")
        self.dry_bars = pg.BarGraphItem(x=[], height=[], width=0.04,
                                       brush=self.palette_spec.original, pen=None)
        self.wet_bars = pg.BarGraphItem(x=[], height=[], width=0.04, brush=self.palette_spec.accent, pen=None)
        for bars in (self.dry_bars, self.wet_bars):
            self.graph.addItem(bars)
            bars.hide()
        screen_layout.addWidget(self.graph, 1)
        self.spectrogram = SpectrogramView()
        screen_layout.addWidget(self.spectrogram, 1)
        self.spectrogram.cursor_changed.connect(self.frequency_cursor.setText)
        self.aurora = AuroraView()
        screen_layout.addWidget(self.aurora, 1)
        self.scope = PhosphorScope()
        self._scope_composite = None
        self._scope_composite_key = None
        self.crt_display.raster_source = self._scope_raster
        self.scope_trails.toggled.connect(self.scope.set_trails)
        screen_layout.addWidget(self.scope, 1)
        self.contour = ContourStudy()
        screen_layout.addWidget(self.contour, 1)
        self.delta_graph = plot("Processed − original", "dB", frequency=True, legend=False)
        self.delta_graph.setFixedHeight(132)
        self.delta_graph.setYRange(-24, 24, padding=0)
        self.delta_zero = pg.InfiniteLine(pos=0, angle=0, pen=self.palette_spec.muted)
        self.delta_graph.addItem(self.delta_zero)
        self.delta = self.delta_graph.plot(pen=pg.mkPen(self.palette_spec.heading, width=2))
        screen_layout.addWidget(self.delta_graph)
        self.frequency_plots = (self.graph, self.delta_graph)
        self.cursors = []
        self.cursor_connections = []
        self._setting_range = False
        self._range = None
        for graph in self.frequency_plots:
            graph.getAxis("left").setWidth(64)
            graph.getViewBox().setMouseMode(pg.ViewBox.PanMode)
            graph.getViewBox().sigXRangeChanged.connect(self._frequency_changed)
            cursor = pg.InfiniteLine(angle=90, pen=pg.mkPen(self.palette_spec.muted, width=1))
            graph.addItem(cursor, ignoreBounds=True)
            cursor.hide()
            self.cursors.append(cursor)
            self.cursor_connections.append(pg.SignalProxy(
                graph.scene().sigMouseMoved, rateLimit=30,
                slot=lambda event, source=graph: self._inspect_frequency(source, event[0]),
            ))
        self.zoom.currentIndexChanged.connect(self._zoom_to_preset)
        self.spectrogram.getViewBox().sigYRangeChanged.connect(self._frequency_changed)
        footer = QHBoxLayout()
        self.caption = ElidedLabel("")
        self.caption.setProperty("muted", True)
        self.detail = label("", "muted")
        footer.addWidget(self.caption, 1)
        footer.addWidget(self.detail)
        self.body.addLayout(footer)
        self.original.toggled.connect(self._redraw)
        self.processed.toggled.connect(self._redraw)
        self.compensate.toggled.connect(self._redraw)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.channel.currentIndexChanged.connect(self._redraw)
        self.spectrogram_signal.currentIndexChanged.connect(self._spectrogram_signal_changed)
        self.freeze.toggled.connect(self._freeze)
        self.freeze.toggled.connect(self.crt_display.set_frozen)
        self.difference.toggled.connect(self._redraw)
        self.fft_size.currentIndexChanged.connect(self._music_changed)
        self.averaging.currentIndexChanged.connect(self._music_changed)
        self.result = None
        self.shown = None
        self._group_input = self._group_output = None
        self._capabilities = frozenset()
        self._processed_available = False
        self.music_config = MusicSpectrumConfig()
        self.format(48_000, 1)
        self._mode_changed()

    def _show_response(self, visible):
        if visible:
            self._fit_response_preview(self.screen.size())
        self.response_preview.setVisible(visible)

    def _scope_raster(self):
        if not self.is_scope or not self.scope.isVisible():
            return None
        scope_size = self.scope.size()
        glass_size = self.screen.size()
        if scope_size.height() != glass_size.height():
            return None
        frame = self.scope.raster_frame()
        if not self.response_preview.isVisible():
            return frame if scope_size == glass_size else None

        response_rect = self.response_preview.geometry()
        if response_rect.right() != self.screen.rect().right():
            return None
        response = self.response_preview.raster_frame()
        key = (frame.cacheKey(), response.cacheKey(), response_rect, glass_size)
        if key != self._scope_composite_key:
            size = self.scope.raster_size(glass_size)
            image = QImage(size, QImage.Format.Format_RGB32)
            image.fill(QColor(theme.DISPLAY_SURFACES[self.palette_spec]))
            with QPainter(image) as painter:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.scale(size.width() / glass_size.width(), size.height() / glass_size.height())
                scope_rect = self.scope.rect().translated(self.scope.mapTo(self.screen, QPoint()))
                painter.drawImage(QRectF(scope_rect), frame)
                painter.drawImage(QRectF(response_rect), response)
            self._scope_composite = image
            self._scope_composite_key = key
        return self._scope_composite

    def _fit_response_preview(self, size):
        width = max(180, min(size.width() * 29 // 100, size.height()))
        self.response_preview.setFixedWidth(width)

    def eventFilter(self, watched, event):
        if (watched is self.screen and event.type() == QEvent.Type.Resize
                and self.response_toggle.isChecked()):
            self._fit_response_preview(event.size())
        return super().eventFilter(watched, event)

    def format(self, rate, channels):
        self.scope.set_channels(channels)
        self.channel.blockSignals(True)
        self.channel.clear()
        self.channel.addItems(["Mono"] if channels == 1 else ["Left", "Right"])
        self.channel.blockSignals(False)
        self._update_availability()
        bounds = frequency_bounds(rate)
        self._setting_range = True
        try:
            self.spectrogram.configure(channels, bounds)
            if bounds == self._range:
                limits = self.graph.viewRange()[0]
                self.spectrogram.set_frequency_range(*limits, frequency_ticks(*limits))
        finally:
            self._setting_range = False
        if bounds != self._range:
            self._range = bounds
            self._setting_range = True
            for graph in self.frequency_plots:
                graph.setLimits(xMin=bounds[0], xMax=bounds[1], minXRange=0.035)
                graph.setMouseEnabled(x=True, y=False)
            self._setting_range = False
            self._apply_frequency_range(*bounds, preset=0)
            self.frequency_cursor.setText("— Hz")
            for cursor in self.cursors:
                cursor.hide()
        self.clear()

    def _zoom_to_preset(self, index):
        if index < 0 or index == self.zoom.count() - 1:
            return
        limits = self.zoom.itemData(index)
        low, high = self._range if limits is None else (
            max(self._range[0], log10(limits[0])), min(self._range[1], log10(limits[1]))
        )
        if high - low < 0.035:
            low, high = self._range
            index = 0
        self._apply_frequency_range(low, high, preset=index)

    def _frequency_changed(self, _, limits):
        if not self._setting_range:
            self._apply_frequency_range(*limits, preset=self.zoom.count() - 1)

    def _apply_frequency_range(self, low, high, *, preset):
        with QSignalBlocker(self.zoom):
            self.zoom.setCurrentIndex(preset)
        self._setting_range = True
        try:
            ticks = frequency_ticks(low, high)
            for graph in self.frequency_plots:
                graph.setXRange(low, high, padding=0)
                graph.getAxis("bottom").setTicks([ticks])
            self.spectrogram.set_frequency_range(low, high, ticks)
        finally:
            self._setting_range = False

    def _inspect_frequency(self, graph, point):
        view = graph.getViewBox()
        if view.sceneBoundingRect().contains(point):
            x = view.mapSceneToView(point).x()
            self.frequency_cursor.setText(frequency_text(10 ** x))
            for cursor in self.cursors:
                cursor.setValue(x)
                cursor.show()

    def compact_controls(self, compact):
        direction = QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        if direction != self.frequency_tools_layout.direction():
            self.frequency_tools_layout.setDirection(direction)
            self.compensate.setText("Compensate" if compact else "Compensate Master")
            if compact:
                self.header_bar.removeWidget(self.trace_controls)
                self.header.addWidget(self.trace_controls, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self.header.removeWidget(self.trace_controls)
                self.header_bar.insertWidget(3, self.trace_controls)

    def set_window_controls(self, *, detached, fullscreen):
        self.pop_out.setText("Dock" if detached else "Pop out")
        self.pop_out.setToolTip("Return the visualizer to the dashboard." if detached
                                else "Move the visualizer to a separate window.")
        self.fullscreen.setText("Exit fullscreen" if fullscreen else "Fullscreen")
        self.fullscreen.setToolTip("Exit fullscreen (Esc)." if fullscreen else "Fill the display with the visualizer.")

    def clear(self):
        self.result = self.shown = None
        self._group_input = self._group_output = None
        self.spectrogram.reset_history()
        self.aurora.reset_audio()
        self.scope.clear()
        self.contour.clear()
        self._redraw()

    def update_display(self, result):
        if result.original is not None or result.music is not None or result.music_error or result.scope is not None:
            self.result = result
            if not self.freeze.isChecked():
                self.spectrogram.append(result)
                self._feed_signature(result)
            self._redraw()

    def _feed_signature(self, result):
        if self.is_aurora:
            self.aurora.feed(result, self._processed_available)
        elif self.is_scope and result.scope is not None:
            self.scope.feed(result.scope)
        elif self.is_contour:
            self.contour.feed(result, self._processed_available)

    def capabilities(self, caps, processed):
        if processed != self._processed_available:
            with QSignalBlocker(self.spectrogram_signal):
                self.spectrogram_signal.setCurrentIndex(int(processed))
        self._capabilities = caps
        self._processed_available = processed
        self._update_availability()
        self._redraw()

    def _update_availability(self):
        capability = "music_spectrum" if self.is_music else "spectrum"
        available = capability in self._capabilities
        processed = available and self._processed_available
        compare = "master_compensated_spectrum" in self._capabilities
        self.original.setEnabled(available)
        self.processed.setEnabled(processed)
        self.freeze.setEnabled(available or self.is_scope or (self.is_signature and "music_spectrum" in self._capabilities))
        self.channel.setEnabled(available and self.channel.count() > 1)
        self.spectrogram_signal.model().item(1).setEnabled(processed)
        self.spectrogram_signal.setEnabled(self.is_spectrogram and processed)
        self.compensate.setEnabled(processed and compare and (
            not self.is_spectrogram or self.spectrogram_signal.currentIndex() == 1
        ))
        configurable = "configurable_music" in self._capabilities
        self.fft_size.setEnabled(configurable)
        self.averaging.setEnabled(configurable)
        self.difference.setEnabled(processed and capability == "music_spectrum")
        self.compensate.setToolTip(
            "Remove master attenuation from the displayed processed trace only."
            if compare else "Master comparison requires analyzer support."
        )

    def _mode_changed(self, *_):
        music = self.is_music
        if not self.is_signature:
            self._prior_mode = self.mode.currentText()
        self.music_controls.setVisible(music)
        self.spectrogram_controls.setVisible(self.is_spectrogram)
        analytical = not self.is_signature
        self.display_heading.setText("SPECTRUM" if analytical else "VISUALIZER")
        self.frequency_tools.setVisible(analytical)
        self.graph.setVisible(analytical and not self.is_spectrogram)
        self.spectrogram.setVisible(self.is_spectrogram)
        self.aurora.setVisible(self.is_aurora)
        self.scope.setVisible(self.is_scope)
        self.scope_trails.setVisible(self.is_scope)
        self.contour.setVisible(self.is_contour)
        self.scope_requested.emit(self.is_scope)
        self.trace_controls.setVisible(analytical)
        self.original.setVisible(analytical and not self.is_spectrogram)
        self.processed.setVisible(analytical and not self.is_spectrogram)
        self.compensate.setVisible(analytical)
        self.channel.setVisible(analytical)
        if self.result is not None and not self.freeze.isChecked():
            self._feed_signature(self.result)
        self.frequency_cursor.setText("— Hz")
        self.graph.setLabel("left", "Band power (dB)" if music else "Amplitude (dBFS)")
        raw_crt = not music and self.palette_spec is theme.RETRO_CRT
        self.dry.setPen(pg.mkPen(self.palette_spec.original, width=1 if music or raw_crt else 2,
                                style=Qt.PenStyle.SolidLine if music else Qt.PenStyle.DashLine))
        self.wet.setPen(pg.mkPen(self.palette_spec.accent, width=1 if raw_crt else 2))
        fill = QColor(self.palette_spec.accent)
        fill.setAlpha(24 if self.palette_spec is theme.SKETCHED else 35)
        self.wet.setFillBrush(pg.mkBrush(fill))
        self.wet.setFillLevel(self.MIN_DB if music else None)
        self._update_availability()
        self._redraw()

    def set_palette(self, palette):
        previous = self.palette_spec
        self.palette_spec = palette
        self.response_preview.set_palette(palette)
        self.main_display.style_glass(palette, (*self.frequency_plots, self.spectrogram, self.response_preview.graph))
        self.spectrogram.set_palette(palette)
        self.dry_bars.setOpts(brush=palette.original)
        self.wet_bars.setOpts(brush=palette.accent)
        self.delta.setPen(pg.mkPen(palette.heading, width=2))
        self.delta_zero.setPen(palette.muted)
        for cursor in self.cursors:
            cursor.setPen(palette.muted)

        signature = self.SIGNATURES.get(palette)
        old_signature = self.SIGNATURES.get(previous)
        with QSignalBlocker(self.mode):
            if old_signature and old_signature != signature:
                if self.mode.currentText() == old_signature:
                    self.mode.setCurrentText(self._prior_mode)
                self.mode.removeItem(self.mode.findText(old_signature))
            if signature and self.mode.findText(signature) < 0:
                self.mode.addItem(signature)
                if palette is theme.NORTHERN_LIGHTS:
                    self.mode.setCurrentText(signature)
        self._mode_changed()

    def _freeze(self, enabled):
        self.aurora.set_frozen(enabled)
        if not enabled and self.result is not None:
            self._feed_signature(self.result)
        self._redraw()

    @property
    def is_music(self):
        return self.mode.currentIndex() in (1, 2)

    @property
    def is_spectrogram(self):
        return self.mode.currentText() == "Spectrogram"

    @property
    def is_aurora(self):
        return self.mode.currentText() == "Aurora"

    @property
    def is_scope(self):
        return self.mode.currentText() == "Phosphor Scope"

    @property
    def is_contour(self):
        return self.mode.currentText() == "Contour Study"

    @property
    def is_signature(self):
        return self.mode.currentText() in self.SIGNATURES.values()

    def _spectrogram_signal_changed(self, *_):
        self._update_availability()
        self._redraw()

    def _music_changed(self, *_):
        self.music_config = MusicSpectrumConfig(fft_size=self.fft_size.currentData(),
                                                smoothing_ms=self.averaging.currentData())
        self.freeze.setChecked(False)
        self.music_config_changed.emit(self.music_config)
        self._redraw()

    def _redraw(self, *_):
        if not self.freeze.isChecked():
            self.shown = self.result
        display = self.shown
        if self.is_aurora:
            self.delta_graph.hide()
            self.caption.set_full_text("Bass moves the curtains · Mids lift the glow · Treble lights the folds")
            self.detail.clear()
            return
        if self.is_scope or self.is_contour:
            self.delta_graph.hide()
            if self.is_scope:
                self.caption.set_full_text("Stereo X–Y · Left × Right · Auto scale" if self.scope.channels == 2
                                           else "Mono waveform · Up to 40 ms · Auto scale")
                ready = bool(self.scope.traces)
            else:
                self.caption.set_full_text("Spectrum history · Bass to treble, left to right · Newest ridge in front")
                ready = bool(self.contour.ridges)
            self.detail.setText("" if ready else "Waiting for audio")
            self.detail.setToolTip("")
            if self.detail.styleSheet():
                self.detail.setStyleSheet("")
            return
        if self.is_spectrogram:
            self._redraw_spectrogram(display)
            return
        music_mode = self.is_music
        bars_mode = self.mode.currentIndex() == 2
        compensate = self.compensate.isEnabled() and self.compensate.isChecked()
        master_label = ("Master compensation affects this display only." if compensate
                        else "Output includes master gain.")
        cfg = self.music_config if music_mode else SpectrumConfig()
        caption = f"{cfg.fft_size} FFT · Hann"
        if music_mode:
            caption += f" · 1/{cfg.bands_per_octave} octave · {cfg.smoothing_ms:g} ms · dB re full-scale sine"
            if bars_mode:
                caption += " · 4 bands per bar"
        else:
            caption += " · peak amplitude dBFS"
        self.caption.set_full_text(f"{caption} · {master_label}")
        wet_label = self.graph.getPlotItem().legend.getLabel(self.wet)
        legend_text = "Processed (master compensated)" if compensate else "Processed"
        if wet_label.text != legend_text:
            wet_label.setText(legend_text)

        details = []
        error = ""
        transition = False
        if music_mode:
            compatible = display and display.music_config == cfg
            music = display.music if compatible else None
            if bars_mode and music is not None:
                if self._group_input is not music:
                    self._group_input = music
                    self._group_output = grouped_music_spectrum(music, cfg.floor_db)
                music = self._group_output
            dry = (music.frequencies_hz, music.original_db) if music else None
            values = (music.master_compensated_db if compensate else music.output_db) if music else None
            wet = (music.frequencies_hz, values) if values is not None else None
            if compatible:
                error, transition = display.music_error, display.music_transition
        else:
            dry = self._raw_trace(display.original) if display else None
            wet = self._raw_trace(display.compensated if compensate else display.output) if display else None
            if display:
                error = display.comparison_error if compensate else ""
                transition = display.transition

        if not self.original.isEnabled():
            details.append("Music analyzer pending" if music_mode else "Spectrum DSP pending")
        elif error:
            details.append(error.split(". ", 1)[0])
        elif dry is None:
            details.append(f"Waiting for {cfg.fft_size} playback frames")
        elif compensate and wet is None and self.processed.isChecked():
            details.append("Master comparison waiting for steady gain" if transition
                           else "Master comparison unavailable")

        channel = max(0, self.channel.currentIndex())
        show_delta = music_mode and self.difference.isEnabled() and self.difference.isChecked()
        antialias = self.palette_spec is theme.SKETCHED or (music_mode and self.palette_spec is theme.RETRO_CRT)
        self.delta_graph.setVisible(show_delta)
        if show_delta and dry is not None and wet is not None and not transition:
            original_db, output_db = dry[1][:, channel], wet[1][:, channel]
            measurable = (original_db > cfg.floor_db + 20) & (output_db > cfg.floor_db)
            difference = np.where(measurable, output_db - original_db, np.nan)
            self.delta.setData(dry[0], difference, connect="finite", antialias=antialias)
            bound = max(24, float(np.max(np.abs(difference[measurable]), initial=0)) + 1)
            self.delta_graph.setYRange(-bound, bound, padding=0)
        elif self.delta.xData is not None:
            self.delta.clear()
        over = False
        side_by_side = (dry is not None and wet is not None
                        and self.original.isChecked() and self.processed.isChecked())
        for item, bars, trace, toggle, side in (
            (self.dry, self.dry_bars, dry, self.original, -1),
            (self.wet, self.wet_bars, wet, self.processed, 1),
        ):
            visible = trace is not None and toggle.isEnabled() and toggle.isChecked()
            bars.setVisible(visible and bars_mode)
            if not visible or bars_mode:
                if item.xData is not None:
                    item.clear()
            if not visible:
                continue
            frequencies, magnitudes = trace
            values = magnitudes[:, channel]
            if bars_mode:
                width = 3.2 * log10(2) / cfg.bands_per_octave
                offset = side * width / 4 if side_by_side else 0
                bars.setOpts(x=np.log10(frequencies) + offset, y0=self.MIN_DB,
                             width=width * (0.47 if side_by_side else 1),
                             height=np.maximum(0, values - self.MIN_DB))
            else:
                item.setData(frequencies, values, antialias=antialias)
            over |= bool((values > self.MAX_DB).any() or (values < self.MIN_DB).any())
        if over:
            details.append("Spectrum exceeds plot range")
        if transition and not compensate:
            details.append("Transition")
        self.detail.setText(" · ".join(details))
        self.detail.setToolTip(error or self.detail.text())
        self._set_detail_color(error or over)

    def _set_detail_color(self, highlighted):
        color = self.palette_spec.heading if highlighted else self.palette_spec.muted
        style = f"color: {color}"
        if self.detail.styleSheet() != style:
            self.detail.setStyleSheet(style)

    def _redraw_spectrogram(self, display):
        self.delta_graph.hide()
        self.delta.clear()
        compensated = self.compensate.isEnabled() and self.compensate.isChecked()
        signal = 2 if compensated else max(0, self.spectrogram_signal.currentIndex())
        channel = max(0, self.channel.currentIndex())
        ready = self.spectrogram.show_signal(signal, channel)
        self.caption.set_full_text(
            f"{self.spectrogram.HISTORY_SECONDS} s history · {SpectrumConfig().fft_size:,}-point Hann FFT"
            + (" · Master compensated" if compensated else "")
        )
        error = display.comparison_error if compensated and display else ""
        if "spectrum" not in self._capabilities:
            detail = "Spectrum DSP pending"
        elif error:
            detail = "Master comparison unavailable"
        elif signal == 2 and display and display.original is not None and display.compensated is None:
            detail = "Waiting for steady master gain"
        else:
            detail = "" if ready else f"Waiting for {SpectrumConfig().fft_size:,} playback frames"
        self.detail.setText(detail)
        self.detail.setToolTip(error or detail)
        self._set_detail_color(error)

    @staticmethod
    def _raw_trace(result):
        if result is not None:
            return result.frequencies_hz[1:], result.magnitude_dbfs[1:]


class FilterPanel(Panel):
    HEADERS = ("Section", "b0", "b1", "b2", "a0", "a1", "a2")
    WIDE_RESPONSE_WIDTH = 1120

    def __init__(self, band_index=None):
        super().__init__()
        self.palette_spec = theme.CLASSIC
        self.band_index = band_index
        self._filters = ()
        self._changing_response_range = False
        self.snapshot = None
        self.analysis = None
        self.has_analysis = False
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        self.body.addWidget(self.status)
        self.tabs = QTabWidget()
        self.body.addWidget(self.tabs, 1)
        self._response_tab()
        self._roots_tab()
        self._coefficients_tab()
        self._parameters_tab()
        if band_index is None:
            self.band_editor = BandEditor(plot("Magnitude", "dB", frequency=True))
            self.band_tab = self.tabs.addTab(self.band_editor, "Band Editor")
        row = QHBoxLayout()
        self.save = QPushButton("Save Figure")
        self.copy = QPushButton("Copy Coefficients")
        self.save.clicked.connect(self._save_figure)
        self.copy.clicked.connect(self.copy_coefficients)
        row.addStretch()
        row.addWidget(self.save)
        row.addWidget(self.copy)
        self.body.addLayout(row)
        self.tabs.currentChanged.connect(self._actions)
        self.update_data(None, None, frozenset())

    def _response_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.response_controls = QWidget()
        row = QHBoxLayout(self.response_controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.band_toggles = QHBoxLayout()
        row.addLayout(self.band_toggles)
        self.visibility = []
        row.addStretch()
        self.delay_mode = QComboBox()
        self.delay_mode.setAccessibleName("Response phase or group delay")
        self.delay_mode.addItems(("Phase", "Group delay"))
        self.delay_mode.currentIndexChanged.connect(self._draw_response)
        row.addWidget(self.delay_mode)
        self.reset_zoom = QPushButton("Reset zoom")
        self.reset_zoom.clicked.connect(self._reset_response_range)
        row.addWidget(self.reset_zoom)
        self.master = QCheckBox("Include Master")
        self.master.toggled.connect(self._draw_response)
        row.addWidget(self.master)
        self.master.setVisible(self.band_index is None)
        layout.addWidget(self.response_controls)
        self.response_fig = QWidget()
        self.response_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self.response_fig)
        self.response_layout.setContentsMargins(0, 0, 0, 0)
        self.response_layout.setSpacing(12)
        self.magnitude = plot("Magnitude", "dB", frequency=True)
        self.phase = plot("Phase", "rad", frequency=True)
        self.phase.setToolTip("Unwrapped phase in radians")
        self.response_lines = []
        for graph in (self.magnitude, self.phase):
            self.response_lines.append([])
            graph.getAxis("left").setWidth(62)
            graph.setMouseEnabled(x=True, y=False)
            graph.getViewBox().sigXRangeChanged.connect(self._sync_response_range)
            graph.setMinimumHeight(155)
            self.response_layout.addWidget(graph, 1)
        layout.addWidget(self.response_fig, 1)
        self.response_note = label("", "muted")
        self.response_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.response_note.setWordWrap(True)
        layout.addWidget(self.response_note, 1)
        self.tabs.addTab(tab, "Response")
        self.response_series = None

    def _reset_response_range(self):
        if self.snapshot is not None:
            self._sync_response_range(None, frequency_bounds(self.snapshot.sample_rate))

    def _sync_response_range(self, source, limits):
        if self._changing_response_range:
            return
        self._changing_response_range = True
        try:
            ticks = frequency_ticks(*limits)
            for graph in (self.magnitude, self.phase):
                if graph.getViewBox() is not source:
                    graph.setXRange(*limits, padding=0)
                graph.getAxis("bottom").setTicks([ticks])
        finally:
            self._changing_response_range = False

    def _set_response_bands(self):
        series = tuple((name, color) for _, name, _, color in self._filters)
        if self.band_index is None:
            series += (("Combined", self.palette_spec.accent),)
        if series == self.response_series:
            return
        if self.response_series and [name for name, _ in series] == [
                name for name, _ in self.response_series
        ]:
            for lines in self.response_lines:
                for line, (_, color) in zip(lines, series):
                    line.setPen(pg.mkPen(color, width=2))
            self.response_series = series
            return
        self.response_series = series
        while self.band_toggles.count():
            self.band_toggles.takeAt(0).widget().deleteLater()
        self.visibility.clear()
        for graph, lines in zip((self.magnitude, self.phase), self.response_lines):
            for line in lines:
                graph.removeItem(line)
            lines.clear()
        for name, color in series:
            title = name.title()
            toggle = QCheckBox(title)
            toggle.setChecked(True)
            toggle.toggled.connect(self._draw_response)
            self.visibility.append(toggle)
            self.band_toggles.addWidget(toggle)
            for graph, lines in zip((self.magnitude, self.phase), self.response_lines):
                lines.append(graph.plot(pen=pg.mkPen(color, width=2), name=title))
        with QSignalBlocker(self.sections):
            self.sections.clear()
            self.sections.addItems(["All bands", *(name for _, name, _, _ in self._filters)])

    def _roots_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.roots_controls = QWidget()
        row = QHBoxLayout(self.roots_controls)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(label("Sections"))
        self.sections = QComboBox()
        self.sections.setAccessibleName("Pole and zero sections")
        self.sections.currentIndexChanged.connect(self._draw_roots)
        row.addWidget(self.sections)
        row.addStretch()
        layout.addWidget(self.roots_controls)
        self.roots = plot("Imaginary")
        self.roots.setAspectLocked(True)
        self.unit_circle = QGraphicsEllipseItem(-1, -1, 2, 2)
        self.roots.addItem(self.unit_circle)
        self.unit_circle.setPen(pg.mkPen(self.palette_spec.muted, style=Qt.PenStyle.DashLine))
        self.poles = self.roots.plot(pen=None, symbol="x", symbolSize=11,
                                    symbolBrush=self.palette_spec.error, name="Poles (×)")
        self.zeros = self.roots.plot(pen=None, symbol="o", symbolSize=9,
                                    symbolBrush=None, symbolPen=self.palette_spec.accent, name="Zeros (○)")
        self.roots.setRange(xRange=(-1.2, 1.2), yRange=(-1.2, 1.2), padding=0)
        layout.addWidget(self.roots, 1)
        self.roots_note = label("", "muted")
        self.roots_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.roots_note.setWordWrap(True)
        layout.addWidget(self.roots_note, 1)
        self.tabs.addTab(tab, "Poles && Zeros")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = (QBoxLayout.Direction.LeftToRight
                     if event.size().width() >= self.WIDE_RESPONSE_WIDTH
                     else QBoxLayout.Direction.TopToBottom)
        if self.response_layout.direction() != direction:
            self.response_layout.setDirection(direction)

    def _coefficients_tab(self):
        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.tabs.addTab(self.table, "Coefficients")

    def _parameters_tab(self):
        tab = QWidget()
        form = QFormLayout(tab)
        self.parameters = label("Waiting for an engine snapshot")
        self.parameters.setWordWrap(True)
        self.parameters.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.q = QDoubleSpinBox()
        self.q.setAccessibleName("Mid-band Q")
        self.q.setRange(0.25, 4.0)
        self.q.setDecimals(2)
        self.q.setSingleStep(0.05)
        self.q.setValue(1.0)
        self.q.setKeyboardTracking(False)
        if self.band_index is None:
            form.addRow("Mid Q", self.q)
        form.addRow("Engine target", self.parameters)
        self.tabs.addTab(tab, "Parameters")

    def set_palette(self, palette):
        self.palette_spec = palette
        for graph in (self.magnitude, self.phase, self.roots):
            theme.apply_plot(graph, palette)
        self.unit_circle.setPen(pg.mkPen(palette.muted, style=Qt.PenStyle.DashLine))
        self.poles.setSymbolBrush(palette.error)
        self.zeros.setSymbolPen(palette.accent)
        if self.band_index is None:
            self.band_editor.set_palette(palette)
        self._refresh_filter_colors()

    def _refresh_filter_colors(self):
        settings = self.snapshot.target_settings if self.snapshot else EqualizerSettings()
        self._filters = tuple(
            (index, name, band, self.palette_spec.bands[index])
            for index, name, band in ordered_filters(settings)
            if self.band_index is None or self.band_index == index
        )
        self._set_response_bands()

    def update_data(self, snapshot, inspection, caps):
        old_rate = self.snapshot.sample_rate if self.snapshot else None
        snapshot_changed = self.snapshot is not snapshot
        analysis = inspection.analysis if inspection else None
        analysis_changed = self.analysis is not analysis
        self.snapshot = snapshot
        self.analysis = analysis
        self.has_analysis = "filter_analysis" in caps
        self._refresh_filter_colors()
        if self.band_index is None:
            self.tabs.setTabEnabled(self.band_tab, "configurable_bands" in caps)
        if snapshot is None:
            self.magnitude.setTitle(None)
            self.status.setText("Waiting for an EQ engine snapshot." if "eq" in caps
                                else "EQ engine pending · Filter inspection needs an engine snapshot.")
            message = "An engine snapshot is required to display this plot."
        else:
            heading = "Target response · Transition active" if snapshot.transition_active else "Target filters"
            self.magnitude.setTitle("Target response" if snapshot.transition_active else None,
                                    color=self.palette_spec.muted, size="11pt")
            count = len(self._filters)
            self.status.setText(f"{heading} · {count} {'filter' if count == 1 else 'filters'} · "
                                f"{'EQ bypassed' if snapshot.target_settings.bypass else 'EQ active'}")
            if not self.has_analysis:
                message = "Plots will appear when the DSP backend provides filter analysis."
            elif inspection and inspection.error:
                message = f"Filter analysis failed. {inspection.error}"
            else:
                message = "Waiting for filter analysis data…"
            if old_rate != snapshot.sample_rate:
                low, high = frequency_bounds(snapshot.sample_rate)
                self._changing_response_range = True
                try:
                    for graph in (self.magnitude, self.phase):
                        graph.setLimits(xMin=low, xMax=high, minXRange=0.05)
                finally:
                    self._changing_response_range = False
                self._reset_response_range()
                if self.band_index is None:
                    frequency_range(self.band_editor.graph, snapshot.sample_rate)
        ready = analysis is not None
        for controls, graph, note in (
            (self.response_controls, self.response_fig, self.response_note),
            (self.roots_controls, self.roots, self.roots_note),
        ):
            controls.setVisible(ready and (controls is not self.roots_controls or self.band_index is None))
            graph.setVisible(ready)
            note.setText(message)
            note.setVisible(not ready)
        if snapshot_changed:
            self._fill_table()
        if analysis_changed:
            self._draw_response()
            self._draw_roots()
            if self.band_index is None:
                self.band_editor.update_preview(analysis)
        self._actions()

    def _fill_table(self):
        snapshot = self.snapshot
        self.table.setRowCount(0)
        if snapshot is None:
            self.parameters.setText("Waiting for an engine snapshot")
            return
        design = snapshot.target_design
        counts = design.sos_counts or (1,) * len(design.section_names)
        fir_taps = design.fir_taps or (None,) * len(design.section_names)
        rows = []
        offsets = np.cumsum((0, *counts))
        for source, name, _, _ in self._filters:
            count = counts[source]
            start, end = offsets[source:source + 2]
            for index, values in enumerate(design.sos[start:end], 1):
                section = name if count == 1 else f"{name} SOS {index}"
                rows.append((section, *(format(value, ".17g") for value in values)))
            taps = fir_taps[source]
            if taps is not None:
                rows.extend((f"{name} FIR tap {index}", format(value, ".17g"), "", "", "", "", "")
                            for index, value in enumerate(taps))
        self.table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
        target = snapshot.target_settings
        bands = []
        for _, name, band, _ in self._filters:
            q = f", Q {band.q:g}" if band.q is not None else ""
            gain = f", {band.gain_db:+g} dB" if band.kind in GAIN_FILTERS else ""
            disabled = "" if band.enabled else " · disabled"
            bands.append(f"{name.title()} · {FILTER_TYPES[band.kind]} at "
                         f"{band.frequency_hz:g} Hz{gain}{q}{disabled}")
        latency = design.latency_frames
        if self.band_index is None:
            bands.extend((f"Master {target.master_gain_db:+g} dB",
                          f"Added FIR delay {latency} frames ({1000 * latency / snapshot.sample_rate:.2f} ms)"))
        bands.extend((f"{snapshot.sample_rate:,} Hz · Revision {snapshot.revision}",
                      "Transition active" if snapshot.transition_active else "Settled"))
        self.parameters.setText("\n".join(bands))

    def _actions(self, *_):
        self.save.setEnabled(self.analysis is not None and self.tabs.currentIndex() in (0, 1))
        self.copy.setEnabled(self.snapshot is not None)
        self.master.setEnabled(self.analysis is not None)
        self.sections.setEnabled(self.analysis is not None)
        self.delay_mode.setEnabled(self.analysis is not None
                                   and self.analysis.eq_group_delay_ms is not None)
        for toggle in self.visibility:
            toggle.setEnabled(self.analysis is not None)

    def _draw_response(self, *_):
        data = self.analysis
        for lines in self.response_lines:
            for line in lines:
                line.clear()
        if data is None:
            return
        prefix = "effective" if self.master.isChecked() else "eq"
        delay = self.delay_mode.currentIndex() == 1 and data.eq_group_delay_ms is not None
        self.phase.setLabel("left", "Group delay (ms)" if delay else "Phase (rad)")
        self.phase.setToolTip("Group delay in milliseconds" if delay else "Unwrapped phase in radians")
        positive = data.frequencies_hz > 0
        unit2 = "group_delay_ms" if delay else "phase_rad"
        for graph, lines, unit, span in (
            (self.magnitude, self.response_lines[0], "magnitude_db", 12),
            (self.phase, self.response_lines[1], unit2, 1),
        ):
            arrays = [getattr(data.sections[source], unit) for source, _, _, _ in self._filters]
            if self.band_index is None:
                arrays.append(getattr(data, f"{prefix}_{unit}"))
            visible_traces = []
            for line, values, toggle in zip(lines, arrays, self.visibility):
                if toggle.isChecked() and values is not None and positive.any():
                    trace = values[positive]
                    trace = np.where(np.abs(trace) < 1e-12, 0, trace)
                    visible_traces.append(trace)
                    line.setData(data.frequencies_hz[positive], trace)
            fit_response_y(graph, visible_traces, span)

    def _draw_roots(self, *_):
        self.poles.clear()
        self.zeros.clear()
        if self.analysis is None:
            return
        index = self.sections.currentIndex()
        sections = tuple(self.analysis.sections[source] for source, _, _, _ in self._filters)
        if index:
            sections = sections[index - 1:index]
        for item, field in ((self.poles, "poles"), (self.zeros, "zeros")):
            values = [point for section in sections for point in getattr(section, field)]
            item.setData([point.real for point in values], [point.imag for point in values])
        extent = max((1.2, *(abs(component) * 1.1 for section in sections
                           for root in (*section.poles, *section.zeros)
                           for component in (root.real, root.imag))))
        self.roots.setRange(xRange=(-extent, extent), yRange=(-extent, extent), padding=0)

    def copy_coefficients(self, *, selected_only=False):
        if self.snapshot is None:
            return
        selection = self.table.selectedIndexes() if selected_only else []
        if selection:
            min_row = min(index.row() for index in selection)
            max_row = max(index.row() for index in selection)
            min_col = min(index.column() for index in selection)
            max_col = max(index.column() for index in selection)
            cells = {(index.row(), index.column()) for index in selection}
            rows = ["\t".join(self.table.item(row, col).text() if (row, col) in cells else ""
                              for col in range(min_col, max_col + 1))
                    for row in range(min_row, max_row + 1)]
        else:
            rows = ["\t".join(self.HEADERS)]
            rows.extend("\t".join(self.table.item(row, col).text()
                                  for col in range(self.table.columnCount()))
                        for row in range(self.table.rowCount()))
        QApplication.clipboard().setText("\n".join(rows))

    def _save_figure(self):
        if self.analysis is None:
            return
        figure = self.response_fig if self.tabs.currentIndex() == 0 else self.roots
        path = save_path(self, "Save Figure", "filter-analysis.png", "PNG image (*.png)", "png")
        if path:
            if not figure.grab().save(path, "PNG"):
                QMessageBox.warning(self, "Save Figure", "Could not save the figure.")
