"""CRT optics and pointer correction for the visualizer glass."""
import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QMouseEvent, QPainter, QPixmap, QRadialGradient, QWheelEvent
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
        self._scanline_ratio = None
        self._glass = None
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

    def _build_scanlines(self, ratio):
        # Build the beam pattern at device resolution to keep lines even at fractional display scales.
        width, height = max(3, round(3 * ratio)), max(3, round(4 * ratio))
        tile = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        phase = (np.arange(height) + .5) / height
        beam_shadow = 3 + 39 * np.exp(-.5 * ((phase - .77) / .13) ** 2)
        aperture_shadow = 4 * (np.arange(width) * 3 // width == 2)
        pixels = np.frombuffer(tile.bits(), dtype=np.uint32).reshape(height, width)
        pixels[:] = (beam_shadow[:, None] + aperture_shadow).astype(np.uint32) << 24
        self._scanlines = QPixmap.fromImage(tile)
        self._scanlines.setDevicePixelRatio(ratio)
        self._scanline_ratio = ratio

    @staticmethod
    def _build_glass():
        glass = QImage(320, 160, QImage.Format.Format_ARGB32_Premultiplied)
        glass.fill(Qt.GlobalColor.transparent)
        bounds = QRectF(-1, -1, 2, 2)
        with QPainter(glass) as painter:
            painter.translate(glass.width() / 2, glass.height() / 2)
            painter.scale(glass.width() / 2, glass.height() / 2)
            falloff = QRadialGradient(QPointF(0, 0), 1.4)
            falloff.setColorAt(.47, QColor(0, 0, 0, 0))
            falloff.setColorAt(.78, QColor(0, 0, 0, 24))
            falloff.setColorAt(1, QColor(0, 0, 0, 96))
            painter.fillRect(bounds, falloff)
            reflection = QLinearGradient(-1, -1, .24, .80)
            reflection.setColorAt(0, QColor(211, 220, 183, 30))
            reflection.setColorAt(.22, QColor(183, 209, 171, 13))
            reflection.setColorAt(.63, QColor(183, 209, 171, 0))
            reflection.setColorAt(1, QColor(183, 209, 171, 0))
            painter.fillRect(bounds, reflection)
        return glass

    @staticmethod
    def _phosphor_bloom(screen):
        # Pick out the green phosphor in a small buffer, leaving neutral rulers and text sharp.
        thumbnail = screen.scaled(max(1, screen.width() // 3), max(1, screen.height() // 3),
                                  Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        rgb = np.frombuffer(thumbnail.bits(), dtype=np.uint32)
        red = ((rgb >> 16) & 255).astype(np.int16)
        green = ((rgb >> 8) & 255).astype(np.int16)
        blue = (rgb & 255).astype(np.int16)
        glow = np.clip(green - np.maximum(red, blue) - 8, 0, 38).astype(np.uint32)
        rgb[:] = 0xff000000 | ((glow // 2) << 16) | (glow << 8) | (glow // 3)
        return thumbnail.scaled(max(1, thumbnail.width() // 2), max(1, thumbnail.height() // 2),
                                Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)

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
        ratio = pixmap.devicePixelRatio()
        if ratio != self._scanline_ratio:
            self._build_scanlines(ratio)
        if self._glass is None:
            self._glass = self._build_glass()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(bounds, screen)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        painter.drawImage(bounds, self._phosphor_bloom(screen))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.drawTiledPixmap(bounds, self._scanlines)
        painter.drawImage(bounds, self._glass)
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
        if dashboard.windowHandle() is not window:
            return False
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
