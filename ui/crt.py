"""CRT optics and pointer correction for the visualizer glass."""
from time import monotonic

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor, QImage, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap,
    QRadialGradient, QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QGraphicsEffect


class CrtDisplay(QGraphicsEffect):
    HORIZONTAL_BOW = .035
    VERTICAL_BOW = .05
    MAX_RASTER_WIDTH = 1280
    MAX_RASTER_HEIGHT = 720
    SWEEP_SECONDS = 5.5
    POINTER_EVENTS = frozenset({
        QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
        QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseMove, QEvent.Type.Wheel,
    })

    def __init__(self, surface):
        super().__init__(surface)
        self.surface = surface
        self.raster_source = None
        self._lens_size = None
        self._routing = False
        self._drag_from_surface = False
        self._scanline_ratio = None
        self._glass = None
        self._optics = None
        self._aperture_bounds = None
        self._raster_key = None
        self._source_image = QImage()
        self._frozen = False
        self._sweep_elapsed = self.SWEEP_SECONDS / 3
        self._sweep_started = None
        self._last_paint = 0.0
        self._sweep_timer = QTimer(self, interval=40)
        self._sweep_timer.timeout.connect(self._advance_sweep)
        self.setEnabled(False)
        self.enabledChanged.connect(self._sync_motion)
        surface.installEventFilter(self)

    def set_frozen(self, frozen):
        self._frozen = frozen
        self._sync_motion()

    def _sync_motion(self):
        moving = self.isEnabled() and self.surface.isVisible() and not self._frozen
        if moving and self._sweep_started is None:
            self._sweep_started = monotonic()
            self._sweep_timer.start()
        elif not moving and self._sweep_started is not None:
            self._sweep_elapsed = self._sweep_time()
            self._sweep_started = None
            self._sweep_timer.stop()
            self.update()

    def _sweep_time(self):
        elapsed = self._sweep_elapsed
        if self._sweep_started is not None:
            elapsed += monotonic() - self._sweep_started
        return elapsed % self.SWEEP_SECONDS

    def _advance_sweep(self):
        # An incoming waveform frame also advances the sweep.
        if monotonic() - self._last_paint >= .035 and not self.surface.window().isMinimized():
            self.update()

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
        self._frame = np.empty((height, width), dtype=np.uint32)
        self._lens_size = (width, height)

    def _build_aperture(self, bounds):
        radius = min(12, bounds.height() / 8, bounds.width() / 8)
        self._recess = QPainterPath()
        self._recess.addRoundedRect(bounds, radius, radius)
        source = QPainterPath()
        source.addRoundedRect(bounds.adjusted(1, 1, -1, -1), radius, radius)
        polygon = source.toFillPolygon()
        aperture = QPainterPath()
        half_width, half_height = bounds.width() / 2, bounds.height() / 2
        for index in range(1, len(polygon)):
            start, end = polygon[index - 1], polygon[index]
            steps = 1 + int((end - start).manhattanLength() / 24)
            for step in range(steps):
                point = start + (end - start) * (step / steps)
                target_x = point.x() / half_width - 1
                target_y = point.y() / half_height - 1
                x, y = target_x, target_y
                # Invert the same lens mapping used by the picture and pointer.
                for _ in range(5):
                    sx, sy = self._source_coordinates(x, y)
                    x += target_x - sx
                    y += target_y - sy
                display = QPointF((x + 1) * half_width, (y + 1) * half_height)
                if aperture.elementCount() == 0:
                    aperture.moveTo(display)
                else:
                    aperture.lineTo(display)
        aperture.closeSubpath()
        self._aperture = aperture
        self._aperture_bounds = bounds
        self._optics = None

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
        # Keep a tight halo around bright phosphor and a wider, dimmer spill in the glass.
        thumbnail = screen.scaled(max(1, screen.width() // 3), max(1, screen.height() // 3),
                                  Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        rgb = np.frombuffer(thumbnail.bits(), dtype=np.uint32)
        red = ((rgb >> 16) & 255).astype(np.int16)
        green = ((rgb >> 8) & 255).astype(np.int16)
        blue = (rgb & 255).astype(np.int16)
        glow = np.clip((green - np.maximum(red, blue) - 9) * 2, 0, 58).astype(np.uint32)
        rgb[:] = 0xff000000 | ((glow // 2) << 16) | (glow << 8) | (glow // 3)
        halo = thumbnail.scaled(max(1, thumbnail.width() // 2), max(1, thumbnail.height() // 2),
                                 Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        spill = halo.scaled(max(1, halo.width() // 3), max(1, halo.height() // 3),
                            Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        return halo, spill

    def _prepare_optics(self, size, bounds):
        ratio = size.height() / bounds.height()
        if ratio != self._scanline_ratio:
            self._build_scanlines(ratio)
        self._optics = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        self._optics.fill(Qt.GlobalColor.transparent)
        self._mask = self._optics.copy()
        self._bezel = self._optics.copy()
        with QPainter(self._optics) as painter:
            painter.scale(size.width() / bounds.width(), ratio)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.drawTiledPixmap(bounds, self._scanlines)
            painter.drawImage(bounds, self._glass)
            painter.strokePath(self._aperture, QPen(QColor(6, 12, 8, 68), 3))
        for image, path, color in (
            (self._mask, self._aperture, Qt.GlobalColor.white),
            (self._bezel, self._recess, QColor("#171d16")),
        ):
            with QPainter(image) as painter:
                painter.scale(size.width() / bounds.width(), ratio)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.fillPath(path, color)

    def _rasterize(self, image, bounds):
        source = image.convertToFormat(QImage.Format.Format_RGB32)
        if source.width() > self.MAX_RASTER_WIDTH or source.height() > self.MAX_RASTER_HEIGHT:
            source = source.scaled(self.MAX_RASTER_WIDTH, self.MAX_RASTER_HEIGHT,
                                   Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        width, height = source.width(), source.height()
        if self._lens_size != (width, height):
            self._build_lens(width, height)
        # All lens indices are bounded. Clip mode avoids NumPy allocating a temporary output.
        np.take(np.frombuffer(source.constBits(), dtype=np.uint32),
                self._lens, out=self._frame, mode="clip")
        warped = QImage(self._frame.data, width, height, width * 4, QImage.Format.Format_RGB32)
        halo, spill = self._phosphor_bloom(warped)
        if self._optics is None or self._optics.size() != source.size():
            self._prepare_optics(source.size(), bounds)
        self._screen = warped.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        raster_bounds = QRectF(0, 0, width, height)
        with QPainter(self._screen) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            painter.drawImage(raster_bounds, halo)
            painter.setOpacity(.48)
            painter.drawImage(raster_bounds, spill)
            painter.setOpacity(1)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.drawImage(0, 0, self._optics)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.drawImage(0, 0, self._mask)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOver)
            painter.drawImage(0, 0, self._bezel)

    def _draw_sweep(self, painter, bounds):
        band = max(6, bounds.height() * .12)
        travel = bounds.height() + 2 * band
        center = self._sweep_time() / self.SWEEP_SECONDS * travel - band
        sweep = QLinearGradient(0, center - band, 0, center + band)
        sweep.setColorAt(0, QColor(0, 0, 0, 0))
        sweep.setColorAt(.33, QColor(0, 0, 0, 26))
        sweep.setColorAt(.55, QColor(145, 218, 161, 30))
        sweep.setColorAt(.64, QColor(133, 205, 153, 12))
        sweep.setColorAt(1, QColor(0, 0, 0, 0))
        painter.fillRect(bounds.intersected(QRectF(0, center - band, bounds.width(), 2 * band)), sweep)

    def draw(self, painter):
        image = self.raster_source() if self.raster_source is not None else None
        if image is None:
            pixmap = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, mode=self.PixmapPadMode.NoPad)
            if pixmap.isNull():
                return
            size = pixmap.deviceIndependentSize()
            key = (False, pixmap.cacheKey())
        else:
            size = self.surface.size()
            key = (True, image.cacheKey())
        bounds = QRectF(0, 0, size.width(), size.height())
        if self._glass is None:
            self._glass = self._build_glass()
        resized = bounds != self._aperture_bounds
        if resized:
            self._build_aperture(bounds)
        # Qt can issue a new pixmap for an unchanged frame during the sweep.
        if resized or key != self._raster_key:
            if image is None:
                image = pixmap.toImage()
            if resized or image != self._source_image:
                self._rasterize(image, bounds)
                self._source_image = image
            self._raster_key = key
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.drawImage(bounds, self._screen)
        painter.setClipPath(self._aperture, Qt.ClipOperation.IntersectClip)
        self._draw_sweep(painter, bounds)
        painter.restore()
        self._last_paint = monotonic()

    def source_point(self, point):
        width, height = self.surface.width(), self.surface.height()
        x = 2 * point.x() / width - 1
        y = 2 * point.y() / height - 1
        sx, sy = self._source_coordinates(x, y)
        return QPointF((sx + 1) * width / 2, (sy + 1) * height / 2)

    def eventFilter(self, window, event):
        kind = event.type()
        if window is self.surface and kind in (QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_motion()
            return False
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
