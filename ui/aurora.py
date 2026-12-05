"""An audio-reactive aurora landscape driven by the measured spectrum."""
from math import exp, expm1
from time import monotonic

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget


class AuroraView(QWidget):
    WIDTH = 384
    HEIGHT = 168
    FRAME_MS = 16
    ATTACK_SECONDS = 0.028
    RELEASE_SECONDS = 0.22
    FOLD_BANDS = 18

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Audio-reactive aurora over a night landscape")
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)

        self.x = np.linspace(0, 1, self.WIDTH, dtype=np.float32)[None, :]
        self.y = np.linspace(0, 1, self.HEIGHT, dtype=np.float32)[:, None]
        self.layers = (
            # Height at the horizon, sweep, width, horizontal center, and colors at bottom and top.
            (.66, .23, .51, .45, (45, 236, 139), (94, 114, 224)),
            (.78, .34, .39, .76, (81, 250, 202), (66, 147, 236)),
            (.60, .19, .35, .22, (114, 148, 247), (184, 104, 232)),
        )
        self._stars = np.random.default_rng(6067).random((270, 4))
        self._phase = 0.0
        self._target = np.zeros(3, dtype=np.float32)
        self._energy = np.zeros_like(self._target)
        self._fold_edges = np.geomspace(20, 20_001, self.FOLD_BANDS + 1)
        self._fold_centers = (np.arange(self.FOLD_BANDS) + .5) / self.FOLD_BANDS
        self._fold_target = np.zeros(self.FOLD_BANDS, dtype=np.float32)
        self._fold_energy = np.zeros_like(self._fold_target)
        self._pulse = 0.0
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
        # Average stereo in linear power. Broad bands drive motion and smaller bands light up local folds.
        powers = np.mean(10 ** (np.clip(levels, -120, 24) / 10), axis=1)
        if spectrum is not None and spectrum.window == "hann":
            powers /= 1.5  # Periodic Hann equivalent noise bandwidth in FFT bins.
            powers[-1] *= 2  # Nyquist has no negative-frequency partner in the amplitude spectrum.
        for index, (low, high) in enumerate(((20, 250), (250, 2500), (2500, 20_001))):
            power = float(powers[(frequency >= low) & (frequency < high)].sum())
            db = 10 * np.log10(max(1e-12, power))
            self._target[index] = np.clip((db + 62) / 53, 0, 1)
        folded, _ = np.histogram(frequency, bins=self._fold_edges, weights=powers)
        next_folds = np.clip((10 * np.log10(np.maximum(1e-12, folded)) + 65) / 55, 0, 1)
        rise = np.maximum(0, next_folds - self._fold_target)
        self._pulse = max(self._pulse, min(1, 1.55 * float(rise.max()) + 2.4 * float(rise.mean())))
        self._fold_target[:] = next_folds
        self._last_input = monotonic()

    def reset_audio(self):
        needs_redraw = self._energy.any() or self._fold_energy.any() or self._pulse
        self._target.fill(0)
        self._energy.fill(0)
        self._fold_target.fill(0)
        self._fold_energy.fill(0)
        self._pulse = 0.0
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
        active = now - self._last_input < 0.17
        target = self._target if active else 0
        folds = self._fold_target if active else 0
        attack = -expm1(-elapsed / self.ATTACK_SECONDS)
        release = -expm1(-elapsed / self.RELEASE_SECONDS)
        self._energy += np.where(target > self._energy, attack, release) * (target - self._energy)
        self._fold_energy += np.where(folds > self._fold_energy, attack, release) * (folds - self._fold_energy)
        self._pulse *= exp(-elapsed / .17)
        bass, mids, _ = self._energy
        self._phase += elapsed * (.65 + 1.9 * bass + .9 * mids + 2.1 * self._pulse)
        self._compose()
        self.update()

    def _compose(self):
        bass, mids, treble = self._energy
        total = np.zeros((self.HEIGHT, self.WIDTH), dtype=np.float32)
        rgb = np.zeros((3, self.HEIGHT, self.WIDTH), dtype=np.float32)
        x, y = self.x, self.y
        pulse = self._pulse
        local = np.interp(x[0], self._fold_centers, self._fold_energy).astype(np.float32)[None, :]
        for index, (base, sweep, width, center, bottom_color, top_color) in enumerate(self.layers):
            flow = self._phase * (1 + .16 * index) + index * 1.85
            crest = (base - sweep * x + (.080 + .075 * bass + .055 * pulse) * np.sin(6.5 * x + flow)
                     + (.046 + .028 * mids) * np.sin(14 * x - .65 * flow + index))
            offset = y - crest
            height = .30 + .18 * mids + .10 * bass + .085 * local + .13 * pulse
            upper = np.maximum(-offset, 0) / height
            lower = np.maximum(offset, 0) / .125
            veil = np.square(np.maximum(0, 1 - lower)) * np.maximum(0, 1 - upper)
            haze = np.square(np.maximum(0, 1 - np.abs(offset + .10) / (.34 + .12 * pulse)))
            tilt = .14 + .025 * index + .05 * np.sin(5.6 * x + .58 * flow)
            strands = x + tilt * offset + .12 * np.square(offset)
            wave = np.sin(strands * (88 + 17 * index) + 2.7 * np.sin(9 * x + flow) - 1.6 * flow)
            glints = np.sin(245 * strands + 2.8 * flow)
            folds = .57 + .27 * wave + (.07 + .14 * treble) * glints
            envelope = np.exp(-((x - (center + .09 * np.sin(.53 * flow))) / width) ** 4)
            strength = (.12 + .50 * mids + .37 * bass + .16 * treble + .43 * pulse) * (1 - .10 * index)
            density = strength * envelope * (.30 * haze + veil * (.20 + .77 * folds + .55 * local))
            tint = density * np.clip(upper * 1.5 + .12 * index, 0, 1)
            for channel, (low, high) in enumerate(zip(bottom_color, top_color)):
                rgb[channel] += density * low + tint * (high - low)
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
