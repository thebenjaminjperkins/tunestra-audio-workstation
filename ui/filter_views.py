"""Quick and detailed filter views backed by the current engine snapshot."""
from math import log10

import pyqtgraph as pg
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QPushButton, QWidget,
)

from contracts import FILTER_TYPES, GAIN_FILTERS, MAX_BANDS
from ui import theme
from ui.plots import frequency_range, plot
from ui.widgets import ElidedLabel, Panel, frequency_text, label, set_band_color


class FilterSidebar(Panel):
    open_band = Signal(int)
    pop_out = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedWidth(238)
        self.body.setSpacing(4)
        header = QHBoxLayout()
        header.addWidget(label("FILTERS", "caption"))
        self.count = label("", "muted")
        header.addWidget(self.count)
        header.addStretch()
        self.expand = QPushButton("Pop out")
        self.expand.setToolTip("Open the full-system filter response and inspection tools.")
        self.expand.clicked.connect(self.pop_out)
        header.addWidget(self.expand)
        self.body.addLayout(header)
        self.summary = plot("EQ", "dB", frequency=True, legend=False)
        self.summary.setMinimumHeight(100)
        self.summary.setMouseEnabled(x=False, y=False)
        self.summary.setYRange(-24, 18, padding=0)
        self.summary.setLimits(yMin=-24, yMax=18)
        self.summary.getAxis("bottom").showLabel(False)
        self.summary.getAxis("left").setWidth(48)
        self.curve = self.summary.plot(pen=pg.mkPen(theme.CLASSIC.accent, width=2))
        self.body.addWidget(self.summary, 1)
        self.rows = []
        for index in range(MAX_BANDS):
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            name = label("", "caption")
            name.setProperty("bandIndex", str(index))
            readout = ElidedLabel("")
            button = QPushButton("↗")
            button.setFixedSize(29, 25)
            button.setStyleSheet("QPushButton { padding: 0 3px; }")
            button.clicked.connect(lambda _, i=index: self.open_band.emit(i))
            layout.addWidget(name)
            layout.addWidget(readout, 1)
            layout.addWidget(button)
            self.body.addWidget(row)
            self.rows.append((row, name, readout, button))
        self._rate = None
        self._bands = None

    def set_palette(self, palette):
        theme.apply_plot(self.summary, palette)
        self.curve.setPen(pg.mkPen(palette.accent, width=2))

    def set_bands(self, named_bands):
        if named_bands == self._bands:
            return
        self._bands = named_bands
        self.count.setText(f"{len(named_bands)} / {MAX_BANDS}")
        for index, (row, name, readout, button) in enumerate(self.rows):
            visible = index < len(named_bands)
            row.setVisible(visible)
            if visible:
                source, title, band = named_bands[index]
                set_band_color(name, source)
                name.setText(title.title())
                kind = FILTER_TYPES[band.kind]
                value = f"{band.gain_db:+g} dB" if band.kind in GAIN_FILTERS else kind
                if not band.enabled:
                    value = "Off"
                freq = frequency_text(band.frequency_hz)
                readout.set_full_text(f"{freq} · {value}", f"{kind} · {freq} · {value}")
                button.setAccessibleName(f"Open {title} filter details")
                button.setToolTip(button.accessibleName())

    def set_analysis(self, analysis, rate):
        if rate != self._rate:
            self._rate = rate
            frequency_range(self.summary, rate, fixed=True)
            ticks = [hz for hz in (20, 100, 1000, 10000) if hz <= rate / 2]
            self.summary.getAxis("bottom").setTicks(
                [[(log10(hz), f"{hz // 1000}k" if hz >= 1000 else str(hz)) for hz in ticks]]
            )
        if analysis is None:
            self.curve.clear()
        else:
            positive = analysis.frequencies_hz > 0
            self.curve.setData(analysis.frequencies_hz[positive], analysis.eq_magnitude_db[positive])
