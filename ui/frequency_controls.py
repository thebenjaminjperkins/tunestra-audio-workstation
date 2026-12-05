"""Frequency entry with separate value and decade encoders."""
from math import cos, floor, log10, radians, sin

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QDial, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ui import theme


class RelativeDial(QDial):
    turned = Signal(int)
    wheel_turned = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(44, 44)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self._palette = theme.CLASSIC
        self._drag_y = 0.0
        self._wheel_delta = 0

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._drag_y = event.globalPosition().y()
            self.setSliderDown(True)
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            steps = int((self._drag_y - event.globalPosition().y()) / 3)
            if steps:
                self._drag_y -= 3 * steps
                self.turned.emit(steps)
            event.accept()
        else:
            event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            event.accept()
        else:
            event.ignore()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self._wheel_delta += delta
            steps = int(self._wheel_delta / 120)
            self._wheel_delta -= steps * 120
        else:
            pixels = event.pixelDelta().y()
            steps = (1 if pixels > 0 else -1) if pixels else 0
        if steps:
            self.wheel_turned.emit()
            self.turned.emit(steps)
        event.accept()

    def keyPressEvent(self, event):
        steps = {
            Qt.Key.Key_Up: 1, Qt.Key.Key_Right: 1, Qt.Key.Key_Down: -1, Qt.Key.Key_Left: -1,
            Qt.Key.Key_PageUp: 10, Qt.Key.Key_PageDown: -10,
        }.get(event.key())
        if steps is None:
            super().keyPressEvent(event)
        else:
            self.turned.emit(steps)
            event.accept()

    def paintEvent(self, event):
        palette = self._palette
        enabled = self.isEnabled()
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = self.width() / 2 - 8
        span = max(1, self.maximum() - self.minimum())
        fraction = (self.value() - self.minimum()) / span
        retro = palette is theme.RETRO_CRT
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(palette.muted), 1))
            for tick in range(7):
                angle = radians(135 + tick * 45)
                direction = QPointF(cos(angle), sin(angle))
                painter.drawLine(center + direction * (radius + 3), center + direction * (radius + 6))
            cap = QLinearGradient(0, center.y() - radius, 0, center.y() + radius)
            cap.setColorAt(0, QColor("#8B8069" if retro else palette.raised))
            cap.setColorAt(.52, QColor("#575344" if retro else palette.panel))
            cap.setColorAt(1, QColor("#35342B" if retro else palette.background))
            outline = palette.action if self.hasFocus() else palette.grid
            painter.setPen(QPen(QColor(outline), 1.5))
            painter.setBrush(cap)
            painter.drawEllipse(QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius))
            angle = radians(135 + 270 * fraction)
            direction = QPointF(cos(angle), sin(angle))
            painter.setPen(QPen(QColor(palette.accent if enabled else palette.disabled), 2.3,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(center + direction * 4, center + direction * (radius - 3))


class FrequencyControls(QWidget):
    changed = Signal(float)
    interaction_finished = Signal()

    def __init__(self):
        super().__init__()
        # Keep the compact minimum when the exact entry moves beside the dials.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(118)
        self.value_dial = RelativeDial()
        self.multiplier_dial = RelativeDial()
        self.value_dial.setRange(100, 999)
        self.multiplier_dial.setRange(-2, 4)
        self.value_dial.setToolTip("Frequency value. Drag vertically or scroll to adjust.")
        self.multiplier_dial.setToolTip("Frequency multiplier. Drag vertically or scroll to change decade.")
        self.value_text = QLabel()
        self.multiplier_text = QLabel()
        self.readout = QDoubleSpinBox()
        self.readout.setDecimals(2)
        self.readout.setRange(0.01, 23_999.99)
        self.readout.setSuffix(" Hz")
        self.readout.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.readout.setKeyboardTracking(False)
        self.readout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.readout.valueChanged.connect(self._value_changed)
        self.readout.setToolTip("Enter an exact frequency in hertz.")
        self._wheel_timer = QTimer(self, singleShot=True, interval=200)
        self._wheel_timer.timeout.connect(self.interaction_finished)
        self.value_dial.turned.connect(self._turn_value)
        self.multiplier_dial.turned.connect(self._turn_multiplier)
        self.value_dial.valueChanged.connect(self._set_dials_frequency)
        self.multiplier_dial.valueChanged.connect(self._set_dials_frequency)

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(2)
        layout.setColumnStretch(0, 1)
        self.caption = QLabel("FREQUENCY")
        self.caption.setProperty("caption", True)
        self.knobs = QWidget()
        knobs = QHBoxLayout(self.knobs)
        knobs.setContentsMargins(0, 0, 0, 0)
        knobs.setSpacing(8)
        for dial, text in ((self.value_dial, self.value_text), (self.multiplier_dial, self.multiplier_text)):
            dial.sliderReleased.connect(self.interaction_finished)
            dial.wheel_turned.connect(self._wheel_timer.start)
            text.setProperty("readout", True)
            text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            column = QVBoxLayout()
            column.setSpacing(0)
            column.addWidget(dial, alignment=Qt.AlignmentFlag.AlignHCenter)
            column.addWidget(text)
            knobs.addLayout(column)
        self._wide = None
        self._wide_breakpoint = 236
        self._arrange(False)
        self.set_frequency(1000, 23_999.99)

    def _arrange(self, wide):
        if wide == self._wide:
            return
        self._wide = wide
        layout = self.layout()
        for widget in (self.caption, self.knobs, self.readout):
            layout.removeWidget(widget)
        layout.addWidget(self.caption, 0, 0, 1, 2 if wide else 1,
                         alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.knobs, 1, 0)
        if wide:
            layout.addWidget(self.readout, 1, 1, alignment=Qt.AlignmentFlag.AlignVCenter)
        else:
            layout.addWidget(self.readout, 2, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange(event.size().width() >= self._wide_breakpoint)

    def set_control_scale(self, step):
        self._wide_breakpoint = 236 + 11 * step
        side = 44 + 7 * step
        for dial in (self.value_dial, self.multiplier_dial):
            dial.setFixedSize(side, side)
        for text in (self.caption, self.value_text, self.multiplier_text):
            text.setStyleSheet(f"font-size: {13 + step}px;")
        self.readout.setMinimumHeight(34 + 3 * step)
        self.readout.setStyleSheet(f"font-size: {13 + step}px;")
        self._arrange(self.width() >= self._wide_breakpoint)

    @property
    def interacting(self):
        return self.value_dial.isSliderDown() or self.multiplier_dial.isSliderDown() or self._wheel_timer.isActive()

    def set_palette(self, palette):
        self.value_dial.set_palette(palette)
        self.multiplier_dial.set_palette(palette)

    def set_names(self, name):
        self.value_dial.setAccessibleName(f"{name} frequency value")
        self.multiplier_dial.setAccessibleName(f"{name} frequency multiplier")
        self.readout.setAccessibleName(f"{name} exact frequency in hertz")

    def set_frequency(self, frequency, maximum):
        with QSignalBlocker(self.readout), QSignalBlocker(self.multiplier_dial):
            self.readout.setMaximum(maximum)
            self.readout.setValue(frequency)
            self.multiplier_dial.setMaximum(floor(log10(maximum)))
        self._sync_dials()

    def _value_changed(self, value):
        self._sync_dials()
        self.changed.emit(value)

    def _sync_dials(self):
        frequency = self.readout.value()
        exponent = floor(log10(frequency))
        mantissa = min(999, round(100 * frequency / 10 ** exponent))
        with QSignalBlocker(self.value_dial), QSignalBlocker(self.multiplier_dial):
            self.value_dial.setValue(mantissa)
            self.multiplier_dial.setValue(exponent)
        self.value_text.setText(f"{mantissa / 100:.2f}")
        factor = f"{10 ** exponent:,}" if exponent >= 0 else f"{10 ** exponent:g}"
        self.multiplier_text.setText(f"×{factor}")

    def _set_dials_frequency(self, *_):
        self.readout.setValue(self.value_dial.value() * 10 ** self.multiplier_dial.value() / 100)
        self._sync_dials()

    def _turn_value(self, steps):
        cents = round(100 * self.readout.value())
        minimum = round(100 * self.readout.minimum())
        maximum = round(100 * self.readout.maximum())
        for _ in range(abs(steps)):
            # Looking just below a decade boundary on a downstep makes 1.00 × 1000 go to 9.99 × 100.
            probe = max(1, cents - (steps < 0))
            quantum = 10 ** max(0, floor(log10(probe / 100)))
            cents = ((cents // quantum + 1) * quantum if steps > 0
                     else (cents - 1) // quantum * quantum)
            if cents <= minimum or cents >= maximum:
                break
        self.readout.setValue(max(minimum, min(maximum, cents)) / 100)

    def _turn_multiplier(self, steps):
        exponent = self.multiplier_dial.value()
        target = max(self.multiplier_dial.minimum(), min(exponent + steps, self.multiplier_dial.maximum()))
        self.readout.setValue(self.readout.value() * 10 ** (target - exponent))
