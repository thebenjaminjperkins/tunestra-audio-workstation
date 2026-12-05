"""Quick and detailed filter views backed by the current engine snapshot."""
from dataclasses import replace
from math import log10

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QPushButton, QSpinBox, QWidget,
)

from contracts import FILTER_TYPES, GAIN_FILTERS, MAX_BANDS, Q_FILTERS
from ui import theme
from ui.plots import frequency_range, plot
from ui.widgets import ElidedLabel, Panel, frequency_text, label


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
        self.curve = self.summary.plot(pen=pg.mkPen(theme.CYAN, width=2))
        self.body.addWidget(self.summary, 1)
        self.rows = []
        for index, color in enumerate(theme.BAND_COLORS):
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            name = label("", "caption")
            name.setStyleSheet(f"color: {color}")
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

    def set_bands(self, named_bands):
        if named_bands == self._bands:
            return
        self._bands = named_bands
        self.count.setText(f"{len(named_bands)} / {MAX_BANDS}")
        for index, (row, name, readout, button) in enumerate(self.rows):
            visible = index < len(named_bands)
            row.setVisible(visible)
            if visible:
                title, band = named_bands[index]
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


class FilterSettings(Panel):
    apply_band = Signal(object)
    remove_band = Signal()

    def __init__(self):
        super().__init__()
        self.band = None
        self.latency_locked = False
        self.kind = QComboBox()
        for name, caption in FILTER_TYPES.items():
            self.kind.addItem(caption, name)
        self.frequency = self._decimal(0.01, 384_000, 2, " Hz")
        self.gain = self._decimal(-12, 12, 1, " dB")
        self.q = self._decimal(0.25, 12, 2)
        self.order = QSpinBox()
        self.order.setRange(1, 8)
        self.taps = QSpinBox()
        self.taps.setRange(15, 129)
        self.taps.setSingleStep(2)
        self.enabled = QCheckBox("Enabled")
        self.apply = QPushButton("Apply filter")
        self.remove = QPushButton("Remove")
        self.apply.clicked.connect(self._apply)
        self.remove.clicked.connect(self.remove_band)
        self.kind.currentIndexChanged.connect(self._update_fields)
        self.fields = {}
        row = QHBoxLayout()
        for text, field in (("Type", self.kind), ("Frequency", self.frequency),
                            ("Gain", self.gain), ("Q", self.q),
                            ("Order", self.order), ("Taps", self.taps)):
            caption = label(text, "muted")
            field.setAccessibleName(text)
            self.fields[field] = caption
            row.addWidget(caption)
            row.addWidget(field)
        row.addWidget(self.enabled)
        row.addStretch()
        row.addWidget(self.remove)
        row.addWidget(self.apply)
        self.body.addLayout(row)
        self.notice = label("Pause playback to change FIR latency.", "muted")
        self.notice.hide()
        self.body.addWidget(self.notice)

    @staticmethod
    def _decimal(low, high, decimals, suffix=""):
        control = QDoubleSpinBox()
        control.setDecimals(decimals)
        control.setRange(low, high)
        control.setSuffix(suffix)
        control.setKeyboardTracking(False)
        return control

    def _update_fields(self, *_):
        kind = self.kind.currentData()
        for field, visible in ((self.gain, kind in GAIN_FILTERS), (self.q, kind in Q_FILTERS),
                               (self.order, kind.startswith("butter_")),
                               (self.taps, kind.startswith("fir_"))):
            field.setVisible(visible)
            self.fields[field].setVisible(visible)

    def set_band(self, band, rate, editable, latency_locked):
        self.latency_locked = latency_locked
        if not latency_locked:
            self.notice.hide()
        self.setEnabled(editable)
        self.remove.setEnabled(not (latency_locked and self._delay(band)))
        if band != self.band:
            self.band = band
            with QSignalBlocker(self.kind):
                self.kind.setCurrentIndex(self.kind.findData(band.kind))
            self.frequency.setMaximum(max(band.frequency_hz, rate / 2 - 0.01))
            self.frequency.setValue(band.frequency_hz)
            self.gain.setValue(band.gain_db)
            self.q.setValue(band.q if band.q is not None else 1)
            self.order.setValue(band.order)
            self.taps.setValue(band.taps)
            self.enabled.setChecked(band.enabled)
        else:
            self.frequency.setMaximum(max(band.frequency_hz, self.frequency.value(), rate / 2 - 0.01))
        self._update_fields()

    def _apply(self):
        if self.band is None:
            return
        kind = self.kind.currentData()
        updated = replace(
            self.band, kind=kind, frequency_hz=self.frequency.value(),
            gain_db=self.gain.value() if kind in GAIN_FILTERS else 0,
            q=self.q.value() if kind in Q_FILTERS else None, enabled=self.enabled.isChecked(),
            order=self.order.value(), taps=self.taps.value() | 1,
        )
        blocked = self.latency_locked and self._delay(self.band) != self._delay(updated)
        self.notice.setVisible(blocked)
        if not blocked:
            self.apply_band.emit(updated)

    @staticmethod
    def _delay(band):
        return (band.taps - 1) // 2 if band.enabled and band.kind.startswith("fir_") else 0
