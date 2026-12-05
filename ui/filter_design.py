"""Shared filter controls for the designer and individual filter inspection."""
from dataclasses import replace

from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QPushButton, QSpinBox, QVBoxLayout,
)

from contracts import BandSettings, DSPValidationError, FILTER_TYPES, GAIN_FILTERS, Q_FILTERS, validate_bands
from ui.widgets import Panel, label


class FilterSettings(Panel):
    apply_band = Signal(object)
    remove_band = Signal()

    def __init__(self, *, designing=False):
        super().__init__()
        self.band = None
        self.rate = 48_000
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
        self.apply = QPushButton("Add filter" if designing else "Apply filter")
        self.remove = QPushButton("Cancel" if designing else "Remove")
        self.apply.clicked.connect(self._apply)
        self.remove.clicked.connect(self.remove_band)
        self.kind.currentIndexChanged.connect(self._update_fields)
        self.fields = {}
        controls = QFormLayout() if designing else QHBoxLayout()
        for text, field in (("Type", self.kind), ("Frequency", self.frequency),
                            ("Gain", self.gain), ("Q", self.q),
                            ("Order", self.order), ("Taps", self.taps)):
            caption = label(text, "muted")
            field.setAccessibleName(text)
            self.fields[field] = caption
            if designing:
                controls.addRow(caption, field)
            else:
                controls.addWidget(caption)
                controls.addWidget(field)
        buttons = QHBoxLayout() if designing else controls
        buttons.addWidget(self.enabled)
        buttons.addStretch()
        buttons.addWidget(self.remove)
        buttons.addWidget(self.apply)
        self.body.addLayout(controls)
        if designing:
            self.body.addLayout(buttons)
        self.notice = label("", "muted")
        self.notice.setWordWrap(True)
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

    def set_context(self, rate, editable, latency_locked):
        self.rate = rate
        self.latency_locked = latency_locked
        self.apply.setEnabled(editable)
        for field in (*self.fields, self.enabled):
            field.setEnabled(editable)
        self.frequency.setMaximum(max(self.frequency.value(), rate / 2 - 0.01))

    def set_band(self, band, rate, editable, latency_locked):
        self.set_context(rate, editable, latency_locked)
        self.remove.setEnabled(editable and not (latency_locked and self._delay(band)))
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
        try:
            validate_bands((updated,), self.rate)
            if self.latency_locked and self._delay(self.band) != self._delay(updated):
                raise DSPValidationError("Pause playback to change FIR latency.")
        except DSPValidationError as exc:
            self.notice.setText(str(exc))
            self.notice.show()
            return
        self.notice.hide()
        self.apply_band.emit(updated)

    @staticmethod
    def _delay(band):
        return (band.taps - 1) // 2 if band.enabled and band.kind.startswith("fir_") else 0


class FilterDesigner(QDialog):
    filter_added = Signal(object)

    def __init__(self, parent, rate, *, latency_locked=False):
        super().__init__(parent)
        self.setWindowTitle("Add Filter")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumWidth(380)
        self.fields = FilterSettings(designing=True)
        self.fields.set_band(BandSettings(0, min(1000, rate / 4), 1), rate, True, latency_locked)
        self.fields.apply.setDefault(True)
        self.fields.apply_band.connect(self._add)
        self.fields.remove_band.connect(self.reject)
        QVBoxLayout(self).addWidget(self.fields)
        self.fields.frequency.setFocus()
        self.fields.frequency.selectAll()

    def _add(self, band):
        self.filter_added.emit(band)
        self.accept()
