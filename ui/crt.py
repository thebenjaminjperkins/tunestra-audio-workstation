"""CRT optics and pointer correction for the main dashboard."""
import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsEffect


class CrtDisplay(QGraphicsEffect):
    HORIZONTAL_BOW = .035
    VERTICAL_BOW = .05
    MAX_RASTER_WIDTH = 2560
    MAX_RASTER_HEIGHT = 1440
    POINTER_EVENTS = frozenset({
        QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
        QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseMove, QEvent.Type.Wheel,
    })

    def __init__(self, dashboard):
        super().__init__(dashboard)
        self.dashboard = dashboard
        self._lens_size = None
        self._routing = False
        self._scanlines = QPixmap(1, 4)
        self._scanlines.fill(Qt.GlobalColor.transparent)
        with QPainter(self._scanlines) as painter:
            painter.fillRect(0, 3, 1, 1, QColor(0, 0, 0, 34))
        self.setEnabled(False)

    def _source_coordinates(self, x, y):
        return x * (1 + self.HORIZONTAL_BOW * y ** 2), y * (1 + self.VERTICAL_BOW * x ** 2)

    def _build_lens(self, width, height):
        # Normalize pixel centers the same way as the logical pointer coordinates.
        x = (2 * (np.arange(width, dtype=np.float32) + .5) / width - 1)[None, :]
        y = (2 * (np.arange(height, dtype=np.float32) + .5) / height - 1)[:, None]
        sx, sy = self._source_coordinates(x, y)
        col = np.clip(((sx + 1) * (.5 * width)).astype(np.int32), 0, width - 1)
        row = np.clip(((sy + 1) * (.5 * height)).astype(np.int32), 0, height - 1)
        self._lens = (row * width + col).astype(np.intp)
        self._lens[(np.abs(sx) >= 1) | (np.abs(sy) >= 1)] = width * height
        self._source = np.empty(width * height + 1, dtype=np.uint32)
        self._source[-1] = 0xff0c100d
        self._frame = np.empty((height, width), dtype=np.uint32)
        self._lens_size = (width, height)

    def draw(self, painter):
        pixmap = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, mode=self.PixmapPadMode.NoPad)
        if pixmap.isNull():
            return
        size = pixmap.deviceIndependentSize()
        bounds = QRectF(0, 0, size.width(), size.height())
        source = pixmap.toImage().convertToFormat(QImage.Format.Format_RGB32)
        if source.width() > self.MAX_RASTER_WIDTH or source.height() > self.MAX_RASTER_HEIGHT:
            source = source.scaled(self.MAX_RASTER_WIDTH, self.MAX_RASTER_HEIGHT,
                                   Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        width, height = source.width(), source.height()
        if self._lens_size != (width, height):
            self._build_lens(width, height)
        self._source[:-1] = np.frombuffer(source.constBits(), dtype=np.uint32)
        # All lens indices are bounded. Clip mode avoids NumPy allocating a temporary output.
        np.take(self._source, self._lens, out=self._frame, mode="clip")
        screen = QImage(self._frame.data, width, height, width * 4, QImage.Format.Format_RGB32)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(bounds, screen)
        painter.drawTiledPixmap(bounds, self._scanlines)
        reflection = QLinearGradient(bounds.topLeft(), QPointF(bounds.width() * .62, bounds.height() * .73))
        reflection.setColorAt(0, QColor(184, 218, 151, 24))
        reflection.setColorAt(.6, QColor(184, 218, 151, 0))
        painter.fillRect(bounds, reflection)
        painter.restore()

    def source_point(self, point):
        width, height = self.dashboard.width(), self.dashboard.height()
        x = 2 * point.x() / width - 1
        y = 2 * point.y() / height - 1
        sx, sy = self._source_coordinates(x, y)
        return QPointF((sx + 1) * width / 2, (sy + 1) * height / 2)

    def eventFilter(self, window, event):
        # Remap before Qt hit-tests the dashboard so sliders, scroll areas, and plots
        # receive normal widget events at the point underneath the curved display.
        if self._routing or not self.isEnabled() or event.type() not in self.POINTER_EVENTS:
            return False
        pos = event.position()
        origin = QPointF(self.dashboard.mapTo(self.dashboard.window(), self.dashboard.rect().topLeft()))
        mapped = self.source_point(pos - origin) + origin
        global_pos = event.globalPosition() + mapped - pos
        if event.type() == QEvent.Type.Wheel:
            forwarded = QWheelEvent(mapped, global_pos, event.pixelDelta(), event.angleDelta(),
                                    event.buttons(), event.modifiers(), event.phase(), event.inverted(),
                                    event.source(), event.pointingDevice())
        else:
            forwarded = QMouseEvent(event.type(), mapped, mapped, global_pos, event.button(),
                                    event.buttons(), event.modifiers(), event.source(), event.pointingDevice())
        forwarded.setTimestamp(event.timestamp())
        self._routing = True
        try:
            QApplication.sendEvent(window, forwarded)
        finally:
            self._routing = False
        event.setAccepted(forwarded.isAccepted())
        return True
