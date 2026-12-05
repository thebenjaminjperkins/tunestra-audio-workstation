"""Small reusable controls with stable values and accessible text."""
from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from contracts import FILTER_TYPES, GAIN_FILTERS, MAX_BANDS, Q_FILTERS
from ui import theme
from ui.frequency_controls import FrequencyControls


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

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.palette().windowText().color() != QColor(theme.SKETCHED.text):
            return
        bounds = QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5)
        x, y, right, bottom = bounds.left(), bounds.top(), bounds.right(), bounds.bottom()
        outline = QPainterPath(QPointF(x, y + .8))
        outline.quadTo(x + bounds.width() * .52, y - 1.35, right - .5, y + .1)
        outline.quadTo(right + 1, y + bounds.height() * .48, right, bottom - .6)
        outline.quadTo(x + bounds.width() * .56, bottom + .85, x + .25, bottom)
        outline.quadTo(x - .9, y + bounds.height() * .56, x, y + .8)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.drawTiledPixmap(bounds, theme.paper_texture(transparent=True))
            painter.setPen(QPen(QColor(100, 88, 75, 52), .8))
            painter.drawPath(outline)
            painter.setPen(QPen(QColor(100, 88, 75, 34), .8))
            for offset in (0, 3, 6, 9):
                painter.drawLine(QPointF(right - 6 - offset, bottom - 1),
                                 QPointF(right - 1 - offset, bottom - 5))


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


class FaderStrip(QScrollArea):
    """Fit the visible faders vertically and scroll horizontally when needed."""

    def __init__(self, channels):
        super().__init__()
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setWidget(channels)

    def sizeHint(self):
        minimum = self.widget().minimumSizeHint()
        frame = 2 * self.frameWidth()
        height = minimum.height() + frame
        if minimum.width() + frame > self.width():
            height += self.horizontalScrollBar().sizeHint().height()
        return QSize(minimum.width() + frame, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()

    def eventFilter(self, watched, event):
        if watched is self.widget() and event.type() == QEvent.Type.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(watched, event)


class FilterFader(Gain):
    kind_changed = Signal(str)
    frequency_changed = Signal(float)
    parameter_changed = Signal(str, object)
    interaction_finished = Signal()
    SHORT_TYPES = {"butter_lowpass": "Butter. LP", "butter_highpass": "Butter. HP",
                   "fir_lowpass": "FIR LP", "fir_highpass": "FIR HP"}

    def __init__(self, name, band_index):
        super().__init__(name, "", -12, 12, 0, band_index)
        self.adjusts_gain = True
        self._parameter = None
        self._control_scale = 0
        self._palette = theme.CLASSIC
        self.body.setContentsMargins(8, 6, 8, 6)
        self.body.setSpacing(4)
        for widget in (self.title, self.subtitle, self.slider, self.spin):
            self.body.removeWidget(widget)

        header = QHBoxLayout()
        header.setSpacing(5)
        header.addWidget(self.title)
        header.addStretch()
        self.kind = QComboBox()
        self.kind.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.kind.setMinimumWidth(96)
        self.kind.setStyleSheet("QComboBox { padding: 4px 5px; }")
        for value, title in FILTER_TYPES.items():
            self.kind.addItem(self.SHORT_TYPES.get(value, title), value)
            self.kind.setItemData(self.kind.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
        self.kind.view().setMinimumWidth(self.kind.view().sizeHintForColumn(0) + 24)
        self.kind.currentIndexChanged.connect(lambda _: self.kind_changed.emit(self.kind.currentData()))
        header.addWidget(self.kind)
        self.details = QPushButton("Details")
        self.details.setStyleSheet("QPushButton { padding: 4px 6px; }")
        header.addWidget(self.details)
        self.body.addLayout(header)
        self.body.addWidget(self.subtitle)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.gain_area = QWidget()
        self.gain_area.setMaximumWidth(118)
        fader = QVBoxLayout(self.gain_area)
        fader.setContentsMargins(0, 0, 0, 0)
        fader.setSpacing(4)
        rail = QHBoxLayout()
        rail.setSpacing(0)
        self.slider.setFixedSize(34, 82)
        self.slider.setToolTip("Drag or scroll to adjust gain. Double-click to reset.")
        self.slider.sliderReleased.connect(self.interaction_finished)
        scale = QWidget()
        scale.setFixedWidth(24)
        marks = QVBoxLayout(scale)
        marks.setContentsMargins(0, 5, 1, 5)
        for index, value in enumerate(("+12", "0", "−12")):
            if index:
                marks.addStretch()
            marker = label(value, "muted")
            marker.setAlignment(Qt.AlignmentFlag.AlignRight)
            marks.addWidget(marker)
        rail.addStretch()
        rail.addWidget(scale)
        rail.addWidget(self.slider)
        rail.addSpacing(scale.width())
        rail.addStretch()
        fader.addLayout(rail)
        self.spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setFixedWidth(76)
        self.spin.setStyleSheet("QDoubleSpinBox { padding: 4px 3px; }")
        self.gain_missing = label("— dB", "muted")
        fader.addWidget(self.spin, alignment=Qt.AlignmentFlag.AlignHCenter)
        fader.addWidget(self.gain_missing, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.gain_missing.hide()
        fader.addStretch()
        controls.addWidget(self.gain_area, 1)

        self.specs_area = QWidget()
        self.specs_area.setMaximumWidth(300)
        specs = QVBoxLayout(self.specs_area)
        specs.setContentsMargins(0, 0, 0, 0)
        specs.setSpacing(3)
        self.frequency_controls = FrequencyControls()
        self.frequency = self.frequency_controls.readout
        self.frequency_value = self.frequency_controls.value_dial
        self.frequency_multiplier = self.frequency_controls.multiplier_dial
        self.frequency_controls.changed.connect(self.frequency_changed)
        self.frequency_controls.interaction_finished.connect(self.interaction_finished)
        specs.addWidget(self.frequency_controls)
        self.parameter_row = QWidget()
        self.parameter_row.setMaximumWidth(158)
        extra = QHBoxLayout(self.parameter_row)
        extra.setContentsMargins(0, 0, 0, 0)
        self.parameter_caption = label("", "muted")
        self.parameter = QDoubleSpinBox()
        self.parameter.setKeyboardTracking(False)
        self.parameter.setStyleSheet("QDoubleSpinBox { padding: 3px 4px; }")
        self.parameter.valueChanged.connect(self._change_parameter)
        extra.addWidget(self.parameter_caption)
        extra.addWidget(self.parameter, 1)
        self.parameter_row.hide()
        specs.addWidget(self.parameter_row, alignment=Qt.AlignmentFlag.AlignRight)
        specs.addStretch()
        controls.addWidget(self.specs_area, 2)
        self.body.addLayout(controls)
        self.body.addStretch()
        self.kind.hide()
        self.frequency_controls.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        step = max(0, min(4, (event.size().width() - 280) // 50))
        if step == self._control_scale:
            return
        self._control_scale = step
        self.gain_area.setMaximumWidth(118 + 12 * step)
        self.specs_area.setMaximumWidth(300 + 24 * step)
        self.slider.setFixedSize(34 + 4 * step, 82 + 10 * step)
        # Keep the theme's face and change the physical size of the fader cap.
        self._size_fader_cap()
        self.spin.setFixedWidth(76 + 7 * step)
        self.spin.setStyleSheet(f"QDoubleSpinBox {{ padding: 4px 3px; font-size: {13 + step}px; }}")
        self.kind.setMinimumWidth(96 + 8 * step)
        self.kind.setStyleSheet(f"QComboBox {{ padding: 4px 5px; font-size: {13 + step}px; }}")
        self.details.setStyleSheet(f"QPushButton {{ padding: 4px {6 + step}px; font-size: {13 + step}px; }}")
        self.parameter_row.setMaximumWidth(158 + 15 * step)
        self.parameter.setStyleSheet(f"QDoubleSpinBox {{ padding: 3px 4px; font-size: {13 + step}px; }}")
        self.frequency_controls.set_control_scale(step)

    def _size_fader_cap(self):
        step = self._control_scale
        height, edge = (13, 9) if self._palette is theme.RETRO_CRT else (9, 6)
        self.slider.setStyleSheet(f"QSlider::handle:vertical {{ height: {height + step}px;"
                                  f" margin: 0 -{edge + step}px; }}")

    @property
    def interacting(self):
        return self.slider.isSliderDown() or self.frequency_controls.interacting

    def set_palette(self, palette):
        self._palette = palette
        self.frequency_controls.set_palette(palette)
        self._size_fader_cap()

    def set_band(self, name, band, rate, *, configurable, editable, latency_locked):
        self.title.setText(name.upper())
        self.subtitle.set_full_text(f"{FILTER_TYPES[band.kind]} · {frequency_text(band.frequency_hz)}")
        self.subtitle.setVisible(not configurable)
        self.details.setAccessibleName(f"{name} filter details")
        self.details.setToolTip("Open filter response, poles, zeros, and full settings.")
        self.adjusts_gain = band.kind in GAIN_FILTERS
        self.slider.setAccessibleName(f"{name} gain slider")
        self.spin.setAccessibleName(f"{name} gain in decibels")
        self.spin.setVisible(self.adjusts_gain)
        self.gain_missing.setVisible(not self.adjusts_gain)
        self.set_value(band.gain_db if self.adjusts_gain else 0)

        self.kind.setVisible(configurable)
        self.kind.setEnabled(editable)
        self.kind.setAccessibleName(f"{name} filter type")
        self.kind.setToolTip(FILTER_TYPES[band.kind] + (" · Pause to change FIR latency." if latency_locked else ""))
        with QSignalBlocker(self.kind):
            for index, kind in enumerate(FILTER_TYPES):
                changes_latency = kind.startswith("fir_") != band.kind.startswith("fir_")
                self.kind.model().item(index).setEnabled(not (latency_locked and band.enabled and changes_latency))
            self.kind.setCurrentIndex(self.kind.findData(band.kind))
        self.frequency_controls.setVisible(configurable)
        self.frequency_controls.setEnabled(editable)
        self.frequency_controls.set_names(name)
        self.frequency_controls.set_frequency(band.frequency_hz, max(band.frequency_hz, rate / 2 - 0.01))
        if configurable:
            self._set_parameter(name, band, editable=editable, latency_locked=latency_locked and band.enabled)
        else:
            self.parameter_row.hide()

    def _set_parameter(self, name, band, *, editable, latency_locked):
        if band.kind in Q_FILTERS:
            key, title, decimals, low, high, step = "q", "Q", 2, 0.25, 12, 0.05
        elif band.kind.startswith("butter_"):
            key, title, decimals, low, high, step = "order", "Order", 0, 1, 8, 1
        elif band.kind.startswith("fir_"):
            key, title, decimals, low, high, step = "taps", "Taps", 0, 15, 129, 2
        else:
            self._parameter = None
            self.parameter_row.hide()
            return
        self._parameter = key
        self.parameter_caption.setText(title)
        self.parameter.setAccessibleName(f"{name} {title}")
        self.parameter.setEnabled(editable and not (key == "taps" and latency_locked))
        self.parameter.setToolTip("Pause playback to change FIR latency." if key == "taps" and latency_locked else "")
        with QSignalBlocker(self.parameter):
            self.parameter.setDecimals(decimals)
            self.parameter.setRange(low, high)
            self.parameter.setSingleStep(step)
            self.parameter.setValue(getattr(band, key))
        self.parameter_row.show()

    def _change_parameter(self, value):
        if self._parameter == "taps":
            value = int(value) | 1
        elif self._parameter == "order":
            value = int(value)
        self.parameter_changed.emit(self._parameter, value)
