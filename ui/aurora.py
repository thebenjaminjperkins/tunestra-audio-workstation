"""An audio-reactive aurora landscape driven by the measured spectrum."""
from math import expm1
from time import monotonic

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget


class AuroraView(QWidget):
    WIDTH = 384
    HEIGHT = 168
    FRAME_MS = 20
    ATTACK_SECONDS = 0.045
    RELEASE_SECONDS = 0.18

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Audio-reactive aurora over a night landscape")
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)

        self.x = np.linspace(0, 1, self.WIDTH, dtype=np.float32)[None, :]
        self.y = np.linspace(0, 1, self.HEIGHT, dtype=np.float32)[:, None]
        self.layers = (
            # Sweep, height at the horizon, rise, width, horizontal position, and colors.
            (2.0, .81, .64, .50, .56, (13, 247, 155), (68, 115, 245)),
            (3.1, .92, .57, .35, .76, (61, 218, 242), (142, 76, 247)),
            (1.4, .78, .38, .39, .19, (123, 92, 244), (94, 115, 245)),
        )
        self._stars = np.random.default_rng(6067).random((270, 4))
        self._phase = 0.0
        self._target = np.zeros(3, dtype=np.float32)
        self._energy = np.zeros_like(self._target)
        self._last_input = 0.0
        self._last_frame = monotonic()
        self._frozen = False
        self._scene_size = None
        self._sky = self._horizon = None
        self._pixels = np.zeros((self.HEIGHT, self.WIDTH, 4), dtype=np.uint8)
        self._image = QImage(self._pixels.data, self.WIDTH, self.HEIGHT,
                             self.WIDTH * 4, QImage.Format.Format_RGBA8888_Premultiplied)
        self.timer = QTimer(self, interval=self.FRAME_MS, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._advance)
        self._compose()

    def feed(self, display, processed):
        if self._frozen:
            return
        music = display.music
        spectrum = display.output if processed else display.original
        music_levels = (music.output_db if processed else music.original_db) if music is not None else None
        if spectrum is None and music_levels is None:
            spectrum = display.original
            music_levels = music.original_db if music is not None else None
        # Raw FFT frames arrive sooner and avoid the Music view's time averaging.
        if spectrum is not None:
            frequency, levels = spectrum.frequencies_hz, spectrum.magnitude_dbfs
        elif music_levels is not None:
            frequency = music.frequencies_hz
            levels = music_levels
        else:
            return
        # Collapse both channels in linear power. The three regions drive separate visual features.
        powers = np.mean(10 ** (np.clip(levels, -120, 24) / 10), axis=1)
        if spectrum is not None and spectrum.window == "hann":
            powers /= 1.5  # Periodic Hann equivalent noise bandwidth in FFT bins.
            powers[-1] *= 2  # Nyquist has no negative-frequency partner in the amplitude spectrum.
        for index, (low, high) in enumerate(((20, 250), (250, 2500), (2500, 20_001))):
            power = float(powers[(frequency >= low) & (frequency < high)].sum())
            db = 10 * np.log10(max(1e-12, power))
            self._target[index] = np.clip((db + 68) / 62, 0, 1)
        self._last_input = monotonic()

    def reset_audio(self):
        needs_redraw = self._energy.any()
        self._target.fill(0)
        self._energy.fill(0)
        self._last_input = 0.0
        if needs_redraw:
            self._compose()
            self.update()

    def set_frozen(self, frozen):
        self._frozen = frozen
        if frozen:
            self.timer.stop()
        elif self.isVisible():
            self._last_frame = monotonic()
            self.timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._frozen:
            self._last_frame = monotonic()
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _advance(self):
        now = monotonic()
        elapsed = min(now - self._last_frame, 0.10)
        self._last_frame = now
        target = self._target if now - self._last_input < 0.20 else 0
        attack = -expm1(-elapsed / self.ATTACK_SECONDS)
        release = -expm1(-elapsed / self.RELEASE_SECONDS)
        self._energy += np.where(target > self._energy, attack, release) * (target - self._energy)
        self._phase += elapsed * (0.45 + 0.80 * self._energy[0])
        self._compose()
        self.update()

    def _compose(self):
        bass, mids, treble = self._energy
        total = np.zeros((self.HEIGHT, self.WIDTH), dtype=np.float32)
        rgb = np.zeros((3, self.HEIGHT, self.WIDTH), dtype=np.float32)
        x, y = self.x, self.y
        for index, (curve, base, rise, width, center, edge, sky) in enumerate(self.layers):
            flow = self._phase * (1 + 0.17 * index) + index * 1.65
            crest = (base - rise * x ** curve + (.039 + .042 * bass) * np.sin(9 * x + flow)
                     + .021 * np.sin(20 * x - 1.2 * flow))
            offset = y - crest
            spread = .10 + .105 * mids
            veil = np.exp(-np.maximum(offset, 0) / .022 - np.maximum(-offset, 0) / spread)
            fringe = np.exp(-np.square(offset / .022))
            haze = np.exp(-np.square(offset / (.12 + .025 * bass)))
            strand_x = x + (0.14 + .03 * index) * offset
            wave = np.sin(strand_x * (97 + 14 * index) + 3 * np.sin(10 * x + flow) - flow)
            detail = np.sin(strand_x * 229 + flow * 1.8)
            folds = (.53 + .32 * wave + (.07 + .12 * treble) * detail)
            envelope = np.exp(-((x - (center + .04 * np.sin(flow))) / width) ** 4)
            strength = (.17 + .50 * mids + .33 * bass) * (1 - .12 * index)
            density = strength * envelope * (.19 * haze + veil * (.18 + .68 * folds) + .37 * fringe)
            tint = density * np.clip(-offset * 4.8 + .17 * index, 0, 1)
            for channel, (edge_color, sky_color) in enumerate(zip(edge, sky)):
                rgb[channel] += density * edge_color + tint * (sky_color - edge_color)
            total += density
        alpha = np.minimum(-np.expm1(-1.65 * total), 242 / 255)
        # Store premultiplied pixels so Qt can blend the curtains directly over the sky.
        scale = alpha / np.maximum(total, 1e-6)
        for channel in range(3):
            self._pixels[..., channel] = rgb[channel] * scale
        self._pixels[..., 3] = 255 * alpha

    def _rebuild_landscape(self):
        self._scene_size = self.size()
        self._sky = QPixmap(self.size())
        self._horizon = QPixmap(self.size())
        self._horizon.fill(Qt.GlobalColor.transparent)
        width, height = self.width(), self.height()
        with QPainter(self._sky) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            sky = QLinearGradient(0, 0, 0, height)
            sky.setColorAt(0, QColor("#06091b"))
            sky.setColorAt(.56, QColor("#111931"))
            sky.setColorAt(1, QColor("#203b44"))
            painter.fillRect(self.rect(), sky)
            glow = QRadialGradient(width * .74, height * 1.08, width * .65)
            glow.setColorAt(0, QColor(52, 155, 171, 55))
            glow.setColorAt(1, QColor(52, 155, 171, 0))
            painter.fillRect(self.rect(), glow)
            painter.setPen(Qt.PenStyle.NoPen)
            for x, y, brightness, size in self._stars:
                if y > .86:
                    continue
                radius = .35 + .66 * size ** 3
                painter.setBrush(QColor(211, 228, 255, int(25 + 133 * brightness ** 3)))
                painter.drawEllipse(QPointF(x * width, y * height), radius, radius)

        with QPainter(self._horizon) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            for elevation, color, offset in ((.92, "#10192b", .9), (.977, "#080e1b", 1.7)):
                ridge = []
                for i in range(141):
                    x = i / 140
                    peak = .028 * abs(np.sin(x * 21 + offset)) + .021 * np.sin(x * 6 + offset)
                    peak += .014 * np.sin(x * 45 + offset) + .004 * np.sin(x * 190)
                    ridge.append(QPointF(x * width, (elevation - peak) * height))
                painter.setBrush(QColor(color))
                painter.drawPolygon(QPolygonF([*ridge, QPointF(width, height), QPointF(0, height)]))
            painter.setBrush(QColor("#080e1b"))
            for x, y, size, variation in self._stars[::3]:
                if y < .22:
                    continue
                tree_height = height * (.025 + .062 * size ** 3)
                base = height * (.976 + .035 * variation)
                center = x * width
                for fraction in (0, .23, .48):
                    tip = base - tree_height * (1 - fraction)
                    spread = tree_height * (.12 + .16 * fraction)
                    foot = tip + .55 * tree_height
                    painter.drawPolygon(QPolygonF([
                        QPointF(center, tip), QPointF(center + spread, foot),
                        QPointF(center - spread, foot),
                    ]))
                painter.drawRect(QRectF(center - .045 * tree_height, base - .44 * tree_height,
                                        .09 * tree_height, .5 * tree_height))

    def paintEvent(self, event):
        if self._scene_size != self.size():
            self._rebuild_landscape()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(0, 0, self._sky)
            painter.drawImage(self.rect(), self._image)
            painter.drawPixmap(0, 0, self._horizon)
