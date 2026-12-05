"""CRT optics and pointer correction for the visualizer glass."""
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

    def __init__(self, surface):
        super().__init__(surface)
        self.surface = surface
        self._lens_size = None
        self._routing = False
        self._drag_from_surface = False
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
        width, height = self.surface.width(), self.surface.height()
        x = 2 * point.x() / width - 1
        y = 2 * point.y() / height - 1
        sx, sy = self._source_coordinates(x, y)
        return QPointF((sx + 1) * width / 2, (sy + 1) * height / 2)

    def eventFilter(self, window, event):
        kind = event.type()
        if self._routing or not self.isEnabled() or kind not in self.POINTER_EVENTS:
            return False
        pos = event.position()
        dashboard = self.surface.window()
        origin = QPointF(self.surface.mapTo(dashboard, self.surface.rect().topLeft()))
        target = dashboard.childAt(pos.toPoint())
        inside = target is not None and self.surface.isAncestorOf(target)
        press = kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
        if press and event.buttons() == event.button():
            self._drag_from_surface = inside
        hover = kind == QEvent.Type.MouseMove and not event.buttons()
        if kind == QEvent.Type.Wheel or hover:
            route = inside
        else:
            route = self._drag_from_surface
        if kind != QEvent.Type.Wheel and not event.buttons():
            self._drag_from_surface = False
        if not route:
            return False

        # Let Qt route events to the graph's real widgets after undoing the optical warp.
        source = self.source_point(pos - origin)
        if (press or kind == QEvent.Type.Wheel or hover) and not self.surface.rect().contains(source.toPoint()):
            if press:
                self._drag_from_surface = False
            return not hover
        mapped = source + origin
        global_pos = event.globalPosition() + mapped - pos
        if kind == QEvent.Type.Wheel:
            forwarded = QWheelEvent(mapped, global_pos, event.pixelDelta(), event.angleDelta(),
                                    event.buttons(), event.modifiers(), event.phase(), event.inverted(),
                                    event.source(), event.pointingDevice())
        else:
            forwarded = QMouseEvent(kind, mapped, mapped, global_pos, event.button(),
                                    event.buttons(), event.modifiers(), event.source(), event.pointingDevice())
        forwarded.setTimestamp(event.timestamp())
        self._routing = True
        try:
            QApplication.sendEvent(window, forwarded)
        finally:
            self._routing = False
        event.setAccepted(forwarded.isAccepted())
        return True
