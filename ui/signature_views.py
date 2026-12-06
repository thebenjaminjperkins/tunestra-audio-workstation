"""Theme-specific views of the audible waveform and recent spectrum."""
from collections import deque

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget
from pyqtgraph.functions import arrayToQPolygonF

from ui import theme


class PhosphorScope(QWidget):
    RASTER_LIMIT = QSize(1024, 576)

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Phosphor scope")
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.traces = deque(maxlen=4)
        self.channels = 1
        self.trails = False
        self._frame = None
        self._background = None

    def set_trails(self, enabled):
        self.trails = enabled
        self._frame = None
        self.update()

    def set_channels(self, channels):
        if channels != self.channels:
            self.channels = channels
            self._background = None
            self.clear()

    def clear(self):
        self.traces.clear()
        self._frame = None
        self.update()

    def feed(self, samples):
        if self.traces and self.traces[-1] is samples:
            return
        self.traces.append(samples)
        self._frame = None
        self.update()

    def paintEvent(self, event):
        frame = self.raster_frame()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.rect(), frame)

    @classmethod
    def raster_size(cls, size):
        if size.width() <= cls.RASTER_LIMIT.width() and size.height() <= cls.RASTER_LIMIT.height():
            return size
        return size.scaled(cls.RASTER_LIMIT, Qt.AspectRatioMode.KeepAspectRatio)

    def raster_frame(self):
        size = self.raster_size(self.size())
        if self._frame is None or self._frame.size() != size:
            self._render_frame(size)
        return self._frame

    def _draw_background(self, size, bounds, center, area, stereo):
        self._background = QImage(size, QImage.Format.Format_RGB32)
        with QPainter(self._background) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            glow = QRadialGradient(center, max(bounds.height(), bounds.width() * .48))
            glow.setColorAt(0, QColor("#1A3020"))
            glow.setColorAt(1, QColor("#0B1510"))
            painter.fillRect(bounds, glow)
            painter.setPen(QPen(QColor("#3B5941"), 1))
            painter.drawRect(area)
            for division in (.25, .5, .75):
                x = area.left() + area.width() * division
                y = area.top() + area.height() * division
                painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            if stereo:
                guide = QPen(QColor("#709470"), 1, Qt.PenStyle.DotLine)
                painter.setPen(guide)
                painter.drawLine(area.bottomLeft(), area.topRight())
                painter.drawLine(area.topLeft(), area.bottomRight())
                painter.setPen(QColor("#A9BC92"))
                painter.drawText(QPointF(area.right() + 6, center.y() + 4), "L")
                painter.drawText(QPointF(center.x() + 4, area.top() - 4), "R")

    def _render_frame(self, size):
        w, h = size.width(), size.height()
        bounds = QRectF(0, 0, w, h)
        center = bounds.center()
        stereo = self.channels == 2
        if stereo:
            side = max(1, min(w, h) - 44)
            area = QRectF(center.x() - side / 2, center.y() - side / 2, side, side)
        else:
            area = bounds.adjusted(26, 24, -26, -24)
        if self._background is None or self._background.size() != size:
            self._draw_background(size, bounds, center, area, stereo)
        self._frame = QImage(self._background)
        if not self.traces:
            return
        with QPainter(self._frame) as painter:
            painter.setClipRect(area)
            traces = tuple(self.traces) if self.trails else tuple(self.traces)[-1:]
            scale = max(.25, max((float(np.max(np.abs(trace))) for trace in self.traces), default=0))
            for index, trace in enumerate(traces):
                fresh = index == len(traces) - 1
                samples = trace if fresh else trace[::2]
                x = center.x() + samples[:, 0] * (area.width() * .48 / scale) if stereo else (
                    np.linspace(area.left(), area.right(), len(samples))
                )
                y = center.y() - samples[:, 1 if stereo else 0] * (area.height() * .48 / scale)
                # The CRT glass adds bloom to the bright beam. Older passes use a thinner, faded stroke.
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, fresh)
                pen = QPen(QColor(208, 255, 163, 244 if fresh else (index + 1) * 14))
                pen.setCosmetic(True)
                painter.setPen(pen)
                if stereo:
                    # A large step between samples is a beam jump. Leave that part blank.
                    steps = np.diff(samples, axis=0)
                    connect = np.hypot(steps[:, 0], steps[:, 1]) < .24 * scale
                    # Independent cosmetic lines avoid stroking a large, self-intersecting path.
                    painter.drawLines([QLineF(a, b, c, d) for a, b, c, d in
                                       zip(x[:-1][connect], y[:-1][connect], x[1:][connect], y[1:][connect])])
                    isolated = ~(np.r_[False, connect] | np.r_[connect, False])
                    if isolated.any():
                        painter.drawPoints(arrayToQPolygonF(x[isolated], y[isolated]))
                else:
                    painter.drawPolyline(arrayToQPolygonF(x, y))


class ContourStudy(QWidget):
    HISTORY_SECONDS = 6
    ROWS_PER_SECOND = 7

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Contour study of recent spectrum history")
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.ridges = deque(maxlen=self.HISTORY_SECONDS * self.ROWS_PER_SECOND)
        self._last_frame = None
        self._sample_rate = 48_000
        self._x = np.linspace(0, 1, 100)
        self._frequencies = np.geomspace(20, 20_000, len(self._x))
        self._grain = np.random.default_rng(207).normal(0, .005, (6, len(self._x)))

    def clear(self):
        self.ridges.clear()
        self._last_frame = None
        self.update()

    def feed(self, display, processed):
        spectrum = (display.output if processed else None) or display.original
        music = display.music
        if spectrum is not None:
            frequency, levels = spectrum.frequencies_hz, spectrum.magnitude_dbfs
        elif music is not None:
            frequency = music.frequencies_hz
            levels = music.output_db if processed and music.output_db is not None else music.original_db
        else:
            return
        frame = display.stamp.start_frame
        rate = display.stamp.sample_rate
        step = max(1, rate // self.ROWS_PER_SECOND)
        if self._last_frame is not None:
            if frame < self._last_frame or rate != self._sample_rate:
                self.clear()
            elif frame // step == self._last_frame // step:
                return
        self._last_frame = frame
        self._sample_rate = rate
        while self.ridges and frame - self.ridges[0][0] >= rate * self.HISTORY_SECONDS:
            self.ridges.popleft()
        db = 10 * np.log10(np.mean(10 ** (np.clip(levels, -120, 24) / 10), axis=1))
        profile = np.interp(self._frequencies, frequency, db, left=-100, right=-100)
        relief = np.clip((profile + 90) / 80, 0, 1)
        relief = np.convolve(np.pad(relief, 2, mode="edge"), (1, 2, 3, 2, 1), mode="valid") / 9
        self.ridges.append((frame, relief))
        self.update()

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor(theme.SKETCHED.panel))
            painter.drawTiledPixmap(QRectF(self.rect()), theme.paper_texture(transparent=True))
            step = max(1, self._sample_rate // self.ROWS_PER_SECOND)
            for frame, profile in self.ridges:
                depth = 1 - (self._last_frame - frame) / (self._sample_rate * self.HISTORY_SECONDS)
                margin = .12 - .07 * depth
                x = w * (margin + self._x * (1 - 2 * margin))
                ground = h * (.32 + .56 * depth)
                grain = self._grain[frame // step % len(self._grain)]
                ridge = ground - h * (profile * (.16 + .13 * depth) + grain)
                points = [QPointF(a, b) for a, b in zip(x, ridge)]
                outline = QPainterPath(points[0])
                for point in points[1:]:
                    outline.lineTo(point)
                shape = QPainterPath(outline)
                shape.lineTo(x[-1], ground + 8)
                shape.lineTo(x[0], ground + 8)
                shape.closeSubpath()
                wash = QLinearGradient(0, ground - h * .24, 0, ground + 8)
                wash.setColorAt(0, QColor(171, 154, 131, round(15 + 34 * depth)))
                wash.setColorAt(1, QColor(250, 247, 240, round(75 + 74 * depth)))
                painter.fillPath(shape, wash)
                painter.setPen(QPen(QColor(92, 81, 69, round(22 + 100 * depth)), .65 + .6 * depth))
                painter.drawPath(outline)
