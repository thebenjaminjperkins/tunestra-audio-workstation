"""Live phosphor spectrum rendered through a curved CRT faceplate."""
from math import log10

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient,
)
from PySide6.QtWidgets import QSizePolicy, QWidget


class CrtSpectrum(QWidget):
    WIDTH, HEIGHT = 768, 320
    LEFT, RIGHT, TOP, BOTTOM = 63, 715, 31, 269
    MIN_DB, MAX_DB = -96, 12
    MIN_HZ, MAX_HZ = 20, 20_000

    def __init__(self):
        super().__init__()
        self.setAccessibleName("CRT spectrum display")
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self._display = None
        self._glass = None
        self._levels = self._afterglow = None
        self._stamp = None
        self.signal = ""
        self._columns = np.arange(self.LEFT, self.RIGHT + 1)
        self._log_grid = np.linspace(log10(self.MIN_HZ), log10(self.MAX_HZ), len(self._columns))

    def feed(self, display, processed):
        spectrum = display.output if processed and display.output is not None else display.original
        if spectrum is None:
            return
        signal = "Processed" if spectrum is display.output and processed else "Original"
        stamp = display.stamp
        if stamp == self._stamp and signal == self.signal:
            return
        frequency = spectrum.frequencies_hz[1:]
        power = np.mean(10 ** (spectrum.magnitude_dbfs[1:] / 10), axis=1)
        levels = 10 * np.log10(power)
        log_hz = np.log10(frequency)
        # Interpolate sparse bass bins and keep narrow peaks where several bins share a screen column.
        trace = np.interp(self._log_grid, log_hz, levels, left=self.MIN_DB, right=self.MIN_DB)
        inside = (frequency >= self.MIN_HZ) & (frequency <= self.MAX_HZ)
        columns = np.rint(self._x(log_hz[inside])).astype(int) - self.LEFT
        np.maximum.at(trace, columns, levels[inside])
        np.clip(trace, self.MIN_DB, self.MAX_DB, out=trace)
        elapsed = ((stamp.start_frame - self._stamp.start_frame) / stamp.sample_rate
                   if self._stamp is not None and stamp.generation == self._stamp.generation else 0)
        if signal == self.signal and 0 < elapsed < 0.3:
            self._afterglow = np.maximum(trace, self._afterglow - elapsed * 105)
        else:
            self._afterglow = trace
        self._stamp, self.signal, self._levels = stamp, signal, trace
        self._display = None
        self.update()

    def clear(self):
        self._display = None
        self._levels = self._afterglow = None
        self._stamp = None
        self.signal = ""
        self.update()

    def _x(self, log_hz):
        fraction = (log_hz - self._log_grid[0]) / (self._log_grid[-1] - self._log_grid[0])
        return self.LEFT + fraction * (self.RIGHT - self.LEFT)

    def _y(self, db):
        return self.BOTTOM - (db - self.MIN_DB) * (self.BOTTOM - self.TOP) / (self.MAX_DB - self.MIN_DB)

    def _build_glass(self):
        width, height = self.WIDTH, self.HEIGHT
        self._glass = QImage(width, height, QImage.Format.Format_RGB32)
        with QPainter(self._glass) as painter:
            glow = QRadialGradient(width * .49, height * .46, width * .57)
            glow.setColorAt(0, QColor("#153524"))
            glow.setColorAt(.55, QColor("#0D2519"))
            glow.setColorAt(1, QColor("#050F0B"))
            painter.fillRect(self._glass.rect(), glow)
            painter.setFont(QFont("monospace", 10))
            for hz, label in ((20, "20"), (50, "50"), (100, "100"), (200, "200"), (500, "500"),
                              (1000, "1k"), (2000, "2k"), (5000, "5k"), (10_000, "10k"), (20_000, "20k")):
                x = self._x(log10(hz))
                painter.setPen(QColor("#315C41"))
                painter.drawLine(QPointF(x, self.TOP), QPointF(x, self.BOTTOM))
                painter.setPen(QColor("#A3BD9A"))
                painter.drawText(QRectF(x - 22, self.BOTTOM + 6, 44, 18), Qt.AlignmentFlag.AlignCenter, label)
            for db in range(-96, 13, 12):
                y = self._y(db)
                painter.setPen(QColor("#497353" if db == 0 else "#315C41"))
                painter.drawLine(QPointF(self.LEFT, y), QPointF(self.RIGHT, y))
                painter.setPen(QColor("#A3BD9A"))
                painter.drawText(QRectF(22, y - 8, 32, 16), Qt.AlignmentFlag.AlignRight, str(db))
            painter.drawText(QPointF(self.LEFT, 23), "dBFS")
            painter.drawText(QPointF(self.RIGHT + 18, self.BOTTOM + 20), "Hz")

        # Sample farther from the center at each edge to bow the picture towards the bezel.
        # Cache the lens map and reflection so a new audio frame only needs one pixel lookup.
        x = np.linspace(-1, 1, width)[None, :]
        y = np.linspace(-1, 1, height)[:, None]
        warped_x, warped_y = x * (1 + .075 * y ** 2), y * (1 + .11 * x ** 2)
        col = np.rint((warped_x + 1) * (width - 1) / 2).astype(int).clip(0, width - 1)
        row = np.rint((warped_y + 1) * (height - 1) / 2).astype(int).clip(0, height - 1)
        self._lens = row * width + col
        outside = (np.abs(warped_x) > 1) | (np.abs(warped_y) > 1)
        self._lens[outside] = width * height

        self._reflection = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        self._reflection.fill(Qt.GlobalColor.transparent)
        with QPainter(self._reflection) as painter:
            tint = QLinearGradient(0, 0, width * .37, height * .64)
            tint.setColorAt(0, QColor(195, 226, 175, 29))
            tint.setColorAt(.62, QColor(195, 226, 175, 0))
            painter.fillRect(self._reflection.rect(), tint)
            painter.setPen(QColor(0, 0, 0, 42))
            for line in range(1, height, 3):
                painter.drawLine(0, line, width, line)

    def _render_screen(self):
        screen = self._glass.copy()
        if self._levels is not None:
            phosphor = QImage(self.WIDTH, self.HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
            phosphor.fill(Qt.GlobalColor.transparent)
            with QPainter(phosphor) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor("#D8FFB3"), 1.4))
                painter.drawPolyline(self._trace_line(self._levels))
            bloom = phosphor.scaled(self.WIDTH // 4, self.HEIGHT // 4,
                                    Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            with QPainter(screen) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.setPen(QPen(QColor(125, 247, 126, 88), 1.2))
                painter.drawPolyline(self._trace_line(self._afterglow))
                painter.drawImage(screen.rect(), bloom)
                painter.drawImage(0, 0, phosphor)
        pixels = np.empty(self.WIDTH * self.HEIGHT + 1, dtype=np.uint32)
        pixels[:-1] = np.frombuffer(screen.constBits(), dtype=np.uint32)
        pixels[-1] = 0xff080d09
        self._warped = pixels[self._lens]
        self._display = QImage(self._warped.data, self.WIDTH, self.HEIGHT,
                               self.WIDTH * 4, QImage.Format.Format_RGB32)

    def _trace_line(self, levels):
        return QPolygonF([QPointF(x, y) for x, y in zip(self._columns, self._y(levels))])

    def paintEvent(self, event):
        if self._glass is None:
            self._build_glass()
        if self._display is None:
            self._render_screen()
        case = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        face = case.adjusted(10, 8, -10, -8)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            bezel = QLinearGradient(case.topLeft(), case.bottomLeft())
            bezel.setColorAt(0, QColor("#333B30"))
            bezel.setColorAt(.46, QColor("#151B16"))
            bezel.setColorAt(1, QColor("#0E1410"))
            painter.setPen(QColor("#495345"))
            painter.setBrush(bezel)
            painter.drawRoundedRect(case, 14, 14)
            clip = QPainterPath()
            clip.addRoundedRect(face, 10, 10)
            painter.setClipPath(clip)
            painter.drawImage(face, self._display)
            painter.drawImage(face, self._reflection)
