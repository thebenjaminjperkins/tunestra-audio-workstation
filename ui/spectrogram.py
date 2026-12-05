"""Scrolling history of the already measured Raw FFT-bin levels."""
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Signal
from PySide6.QtWidgets import QSizePolicy

from contracts import SpectrumConfig
from ui import theme
from ui.widgets import frequency_text


class SpectrogramView(pg.PlotWidget):
    HISTORY_SECONDS = 12
    COLUMNS_PER_SECOND = 24
    COLUMNS = HISTORY_SECONDS * COLUMNS_PER_SECOND
    FREQUENCIES = 192
    FLOOR_DB = SpectrumConfig().floor_dbfs
    cursor_changed = Signal(str)

    def __init__(self):
        super().__init__(background=theme.SPECTROGRAM_COLORS[0])
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.setMinimumHeight(132)
        self.setAccessibleName("Scrolling spectrogram")
        self.setToolTip("Time runs left to right. Scroll or drag vertically to zoom or pan in frequency.")
        plot = self.getPlotItem()
        plot.setMenuEnabled(False)
        plot.setLabel("left", "Frequency (Hz)")
        plot.setLabel("bottom", "Time relative to latest frame (s)")
        plot.getAxis("bottom").setStyle(hideOverlappingLabels=24)
        plot.getAxis("bottom").setTicks([[
            (second, "Now" if second == 0 else f"−{-second}")
            for second in range(-self.HISTORY_SECONDS, 1, 3)
        ]])
        for side in ("left", "bottom"):
            axis = plot.getAxis(side)
            axis.setSIPrefixEnableRanges(())
            axis.enableAutoSIPrefix(False)
            axis.setPen(theme.CLASSIC.grid)
            axis.setTextPen(theme.CLASSIC.muted)
        plot.getAxis("left").setWidth(64)
        view = self.getViewBox()
        view.setMouseMode(pg.ViewBox.PanMode)
        self._tick_candidates = ()
        view.sigResized.connect(self._refresh_frequency_ticks)
        self.setMouseEnabled(x=False, y=True)
        self.setXRange(-self.HISTORY_SECONDS, 0, padding=0)
        self.image = pg.ImageItem(axisOrder="row-major")
        plot.addItem(self.image, ignoreBounds=True)
        stops = [0, 0.16, 0.32, 0.48, 0.60, 0.74, 0.88, 1]
        self._color_map = pg.ColorMap(stops, theme.SPECTROGRAM_COLORS)
        self._theme_maps = {
            palette: pg.ColorMap(stops, colors) for palette, colors in (
                (theme.RETRO_CRT, theme.CRT_SPECTROGRAM_COLORS), (theme.PRISM, theme.PRISM_SPECTROGRAM_COLORS),
                (theme.SKETCHED, theme.SKETCHED_SPECTROGRAM_COLORS),
            )
        }
        self.colorbar = pg.ColorBarItem(
            values=(-90, 0), colorMap=self._color_map, width=14, label="Level (dBFS)",
            interactive=True, limits=(self.FLOOR_DB, 12), rounding=3,
            pen=theme.CLASSIC.muted, hoverPen=theme.CLASSIC.text, hoverBrush="#ffffff25",
            colorMapMenu=False,
        )
        self.colorbar.setImageItem(self.image, insert_in=plot)
        axis = self.colorbar.getAxis("right")
        axis.setTextPen(theme.CLASSIC.muted)
        axis.setPen(theme.CLASSIC.grid)
        self._cursor = pg.SignalProxy(self.scene().sigMouseMoved, rateLimit=25, slot=self._inspect)
        self.configure(1, (np.log10(20), np.log10(20_000)))

    def set_palette(self, palette):
        self.colorbar.setColorMap(self._theme_maps.get(palette, self._color_map))
        background = {theme.RETRO_CRT: theme.CRT_GLASS, theme.PRISM: theme.PRISM.panel,
                      theme.SKETCHED: None}.get(palette, theme.SPECTROGRAM_COLORS[0])
        theme.apply_plot(self, palette, background=background)
        theme.apply_axis(self.colorbar.getAxis("right"), palette)

    def configure(self, channels, bounds):
        self._bounds = bounds
        self._levels = np.empty((3, channels, self.FREQUENCIES, self.COLUMNS), dtype=np.float32)
        self._valid = np.empty((3, self.COLUMNS), dtype=bool)
        low, high = bounds
        spacing = (high - low) / self.FREQUENCIES
        self._edges = 10 ** np.linspace(low, high, self.FREQUENCIES + 1)
        self._centers = 10 ** (low + spacing * (np.arange(self.FREQUENCIES) + 0.5))
        self._bin_key = None
        self.setLimits(yMin=low, yMax=high, minYRange=0.035)
        self.setYRange(low, high, padding=0)
        self.reset_history()

    def reset_history(self):
        self._levels.fill(self.FLOOR_DB)
        self._valid.fill(False)
        self._next = 0
        self._last_frame = self._last_slot = None
        self._visible_levels = self._visible_valid = None
        self.image.clear()
        self.cursor_changed.emit("— Hz")

    def set_frequency_range(self, low, high, ticks):
        self._tick_candidates = ticks
        self.setYRange(low, high, padding=0)
        self._refresh_frequency_ticks()

    def _refresh_frequency_ticks(self, *_):
        low, high = self.viewRange()[1]
        spacing = 16 * (high - low) / max(1, self.getViewBox().height())
        labels = []
        for tick in self._tick_candidates:
            if not labels or tick[0] - labels[-1][0] >= spacing:
                labels.append(tick)
        self.getAxis("left").setTicks([labels])

    def append(self, display):
        original = display.original
        if original is None:
            return
        frame = display.stamp.start_frame
        if self._last_frame is not None and frame < self._last_frame:
            self.reset_history()
        slot = round(frame * self.COLUMNS_PER_SECOND / display.stamp.sample_rate)
        advance = 1 if self._last_slot is None else min(slot - self._last_slot, self.COLUMNS)
        self._last_frame, self._last_slot = frame, slot

        if advance:
            indices = (self._next + np.arange(advance)) % self.COLUMNS
            self._next = (self._next + advance) % self.COLUMNS
        else:
            indices = np.array([(self._next - 1) % self.COLUMNS])
        self._levels[..., indices] = self.FLOOR_DB
        self._valid[:, indices] = False
        # Hold a short display interval across its time slots. Leave gaps after dropped data.
        if len(indices) > self.COLUMNS_PER_SECOND // 4:
            indices = indices[-1:]
        for index, spectrum in enumerate((original, display.output, display.compensated)):
            if spectrum is not None:
                samples = self._row_levels(spectrum).T
                self._levels[index][..., indices] = samples[..., None]
                self._valid[index, indices] = True

    def _row_levels(self, spectrum):
        # The backend returns a uniform Raw FFT grid. Exclude DC from the logarithmic axis.
        grid = spectrum.frequencies_hz
        key = len(grid), grid[-1]
        if key != self._bin_key:
            right = np.clip(np.searchsorted(grid, self._centers), 1, len(grid) - 1)
            left = np.maximum(1, right - 1)
            self._nearest_bins = np.where(
                self._centers - grid[left] < grid[right] - self._centers, left, right
            )
            self._visible_bins = np.flatnonzero((grid >= self._edges[0]) & (grid <= self._edges[-1]))
            self._bin_rows = np.minimum(
                np.searchsorted(self._edges, grid[self._visible_bins], side="right") - 1,
                self.FREQUENCIES - 1,
            )
            self._occupied_rows = np.unique(self._bin_rows)
            self._bin_key = key
        # A narrow tone can fall between row centers. Preserve the peak of each row.
        values = spectrum.magnitude_dbfs
        levels = values[self._nearest_bins]
        levels[self._occupied_rows] = self.FLOOR_DB
        np.maximum.at(levels, self._bin_rows, values[self._visible_bins])
        return levels

    def show_signal(self, signal, channel):
        valid = self._valid[signal]
        if not valid.any():
            self.image.clear()
            self._visible_levels = self._visible_valid = None
            return False
        levels = self._levels[signal, channel]
        self._visible_levels = np.roll(levels, -self._next, axis=1)
        self._visible_valid = np.roll(valid, -self._next)
        self.image.setImage(self._visible_levels, autoLevels=False)
        low, high = self._bounds
        self.image.setRect(QRectF(-self.HISTORY_SECONDS, low, self.HISTORY_SECONDS, high - low))
        return True

    def _inspect(self, event):
        view = self.getViewBox()
        if not view.sceneBoundingRect().contains(event[0]):
            return
        point = view.mapSceneToView(event[0])
        low, high = self._bounds
        row = int(np.clip((point.y() - low) * self.FREQUENCIES / (high - low), 0, self.FREQUENCIES - 1))
        column = int(np.clip((point.x() + self.HISTORY_SECONDS) * self.COLUMNS_PER_SECOND,
                             0, self.COLUMNS - 1))
        summary = frequency_text(10 ** point.y())
        if self._visible_valid is not None and self._visible_valid[column]:
            level = self._visible_levels[row, column]
            summary += f" · {level:.1f} dBFS"
        self.cursor_changed.emit(summary)
