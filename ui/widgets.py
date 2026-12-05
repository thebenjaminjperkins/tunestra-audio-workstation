"""Small reusable controls with stable values and accessible text."""
from math import log10

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QSlider, QVBoxLayout, QWidget,
)

from contracts import FILTER_TYPES, GAIN_FILTERS, MAX_BANDS


def label(text, kind=None):
    item = QLabel(text)
    if kind:
        item.setProperty(kind, True)
    return item


def frequency_text(hz):
    return f"{hz / 1000:.3g} kHz" if hz >= 1000 else f"{hz:.3g} Hz"


def ordered_filters(settings):
    """Return display positions without changing the engine's band identities."""
    bands = settings.named_bands()
    order = sorted(range(len(bands)), key=lambda index: bands[index][1].frequency_hz)
    return tuple((index, bands[index][1].label, bands[index][1]) for index in order)


def next_band_label(labels):
    numbers = tuple(range(1, MAX_BANDS + 1))
    start = len(labels)
    return next(f"Band {number}" for number in numbers[start:] + numbers[:start] if f"Band {number}" not in labels)


def set_band_color(widget, index):
    value = str(index)
    if widget.property("bandIndex") != value:
        widget.setProperty("bandIndex", value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def fit_response_y(graph, traces, minimum_span):
    low = min((0.0, *(float(trace.min()) for trace in traces)))
    high = max((0.0, *(float(trace.max()) for trace in traces)))
    center = (high + low) / 2
    half_span = max(minimum_span, (high - low) * 1.12) / 2
    graph.setYRange(center - half_span, center + half_span, padding=0)


def save_path(parent, title, initial, file_filter, suffix):
    dialog = QFileDialog(parent, title, initial, file_filter)
    dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
    dialog.setDefaultSuffix(suffix)
    if dialog.exec():
        return dialog.selectedFiles()[0]
    return None


class Panel(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty("panel", True)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 9, 12, 9)
        self.body.setSpacing(6)


class ElidedLabel(QLabel):
    def __init__(self, text):
        super().__init__()
        self.full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def set_full_text(self, text, tooltip=None):
        self.full_text = text
        self.setToolTip(tooltip or text)
        self.setAccessibleName(text)
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideMiddle,
                                                  self.contentsRect().width()))


class GainSlider(QSlider):
    def __init__(self, default):
        super().__init__(Qt.Orientation.Vertical)
        self.default = default
        self.setFixedWidth(36)
        self.setMinimumHeight(78)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setValue(self.default)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class Gain(Panel):
    changed = Signal()

    def __init__(self, name, subtitle, minimum, maximum, default, band_index=None):
        super().__init__()
        self.title = label(name.upper(), "caption")
        if band_index is None:
            self.title.setProperty("masterGain", True)
        else:
            self.title.setProperty("bandIndex", str(band_index))
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle = ElidedLabel(subtitle)
        self.subtitle.setProperty("muted", True)
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.slider = GainSlider(round(default * 2))
        self.slider.setAccessibleName(f"{name} gain slider")
        self.slider.setRange(round(minimum * 2), round(maximum * 2))
        self.slider.setToolTip("Double-click to restore the default gain.")
        self.spin = QDoubleSpinBox()
        self.spin.setRange(minimum, maximum)
        self.spin.setDecimals(1)
        self.spin.setSingleStep(0.5)
        self.spin.setSuffix(" dB")
        self.spin.setKeyboardTracking(False)
        self.spin.setAccessibleName(f"{name} gain in decibels")
        self.set_value(default)
        self.slider.valueChanged.connect(self._slide)
        self.spin.valueChanged.connect(self._spin)
        self.body.addWidget(self.title)
        self.body.addWidget(self.subtitle)
        self.body.addWidget(self.slider, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.body.addWidget(self.spin, alignment=Qt.AlignmentFlag.AlignHCenter)

    def value(self):
        return self.spin.value()

    def set_value(self, value):
        with QSignalBlocker(self.slider), QSignalBlocker(self.spin):
            self.slider.setValue(round(value * 2))
            self.spin.setValue(value)

    def _slide(self, value):
        self.set_value(value / 2)
        self.changed.emit()

    def _spin(self, value):
        self.set_value(round(value * 2) / 2)
        self.changed.emit()


class FilterFader(Gain):
    kind_changed = Signal(str)
    frequency_changed = Signal(float)
    SHORT_TYPES = {"butter_lowpass": "Butter. LP", "butter_highpass": "Butter. HP"}

    def __init__(self, name, band_index):
        self.adjusts_gain = True
        super().__init__(name, "", -12, 12, 0, band_index)
        self.body.setContentsMargins(5, 9, 5, 9)
        self.body.setSpacing(3)
        self.slider.setMinimumHeight(65)
        self.spin.setStyleSheet("QDoubleSpinBox { padding: 4px 3px; }")
        self.specs = QWidget()
        row = QHBoxLayout(self.specs)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.kind = QComboBox()
        self.kind.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.kind.setMinimumWidth(91)
        self.kind.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.kind.setStyleSheet("QComboBox { padding: 4px 4px; }")
        for value, title in FILTER_TYPES.items():
            self.kind.addItem(self.SHORT_TYPES.get(value, title), value)
            self.kind.setItemData(self.kind.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
        self.kind.view().setMinimumWidth(self.kind.view().sizeHintForColumn(0) + 24)
        self.kind.currentIndexChanged.connect(lambda _: self.kind_changed.emit(self.kind.currentData()))
        self.frequency = QDoubleSpinBox()
        self.frequency.setDecimals(2)
        self.frequency.setSuffix(" Hz")
        self.frequency.setRange(0.01, 23_999.99)
        self.frequency.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.frequency.setKeyboardTracking(False)
        self.frequency.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.frequency.setStyleSheet("QDoubleSpinBox { padding: 4px 4px; }")
        self.frequency.valueChanged.connect(self.frequency_changed)
        row.addWidget(self.kind, 1)
        row.addWidget(self.frequency)
        self.body.insertWidget(2, self.specs)
        self.specs.hide()
        self.details = QPushButton("Details…")
        self.body.addWidget(self.details)

    def set_band(self, name, band, rate, *, configurable, editable, latency_locked):
        self.title.setText(name.upper())
        self.subtitle.set_full_text(f"{FILTER_TYPES[band.kind]} · {frequency_text(band.frequency_hz)}")
        self.details.setAccessibleName(f"{name} filter details")
        self.adjusts_gain = band.kind in GAIN_FILTERS
        self.subtitle.setVisible(not configurable)
        self.specs.setVisible(configurable)
        self.kind.setEnabled(editable)
        self.kind.setAccessibleName(f"{name} filter type")
        self.kind.setToolTip(FILTER_TYPES[band.kind] + (" · Pause to change FIR latency." if latency_locked else ""))
        self.frequency.setVisible(self.adjusts_gain)
        self.frequency.setEnabled(editable)
        self.frequency.setAccessibleName(f"{name} center frequency")
        self.frequency.setToolTip("Center or shelf frequency in hertz.")
        with QSignalBlocker(self.kind), QSignalBlocker(self.frequency):
            for index, kind in enumerate(FILTER_TYPES):
                changes_latency = kind.startswith("fir_") != band.kind.startswith("fir_")
                self.kind.model().item(index).setEnabled(not (latency_locked and band.enabled and changes_latency))
            self.kind.setCurrentIndex(self.kind.findData(band.kind))
            self.frequency.setMaximum(max(band.frequency_hz, rate / 2 - 0.01))
            self.frequency.setValue(band.frequency_hz)
        quantity = "gain" if self.adjusts_gain else "frequency"
        self.slider.setAccessibleName(f"{name} {quantity} slider")
        self.spin.setAccessibleName(f"{name} {quantity}")
        self.slider.setToolTip("Double-click to reset gain." if self.adjusts_gain
                               else "Adjust cutoff frequency on a logarithmic scale.")
        self.low_hz = min(20.0, rate / 4, band.frequency_hz)
        self.high_hz = max(self.low_hz * 1.01, min(20_000.0, rate / 2 - 0.01))
        value = band.gain_db if self.adjusts_gain else band.frequency_hz
        with QSignalBlocker(self.slider), QSignalBlocker(self.spin):
            self.spin.setDecimals(1 if self.adjusts_gain else 2)
            self.spin.setSuffix(" dB" if self.adjusts_gain else " Hz")
            self.spin.setSingleStep(0.5 if self.adjusts_gain else 10)
            self.spin.setRange(-12 if self.adjusts_gain else 0.01,
                               12 if self.adjusts_gain else max(value, rate / 2 - 0.01))
            self.slider.setRange(-24 if self.adjusts_gain else 0, 24 if self.adjusts_gain else 240)
            self.slider.default = 0 if self.adjusts_gain else self._frequency_position(band.frequency_hz)
            self.set_value(value)

    def _frequency_position(self, hz):
        return round(240 * log10(hz / self.low_hz) / log10(self.high_hz / self.low_hz))

    def set_value(self, value):
        if self.adjusts_gain:
            super().set_value(value)
        else:
            with QSignalBlocker(self.slider), QSignalBlocker(self.spin):
                self.slider.setValue(self._frequency_position(value))
                self.spin.setValue(value)

    def _slide(self, value):
        if self.adjusts_gain:
            super()._slide(value)
        else:
            self.set_value(self.low_hz * (self.high_hz / self.low_hz) ** (value / 240))
            self.changed.emit()

    def _spin(self, value):
        if self.adjusts_gain:
            super()._spin(value)
        else:
            self.set_value(value)
            self.changed.emit()
