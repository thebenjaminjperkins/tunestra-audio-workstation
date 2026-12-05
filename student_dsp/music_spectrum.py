"""Stateful band-power analysis for the Music display."""

from math import ceil, floor, log2

import numpy as np
from numpy.typing import NDArray

from contracts import DSPProcessingError, DSPValidationError, MusicSpectrumConfig, MusicSpectrumResult


# This Music spectrum analyzer was AI-generated.
class BandPowerAnalyzer:
    def __init__(self, sample_rate: int, channels: int, config: MusicSpectrumConfig):
        size = config.fft_size
        if (type(sample_rate) is not int or sample_rate <= 40
                or type(channels) is not int or channels not in (1, 2)):
            raise DSPValidationError("Music spectrum requires mono or stereo audio with Nyquist above 20 Hz.")
        if (type(size) is not int or size <= 0 or size % 2 or config.window != "hann"
                or type(config.bands_per_octave) is not int or config.bands_per_octave <= 0
                or not np.isfinite(config.smoothing_ms) or config.smoothing_ms < 0
                or not np.isfinite(config.floor_db)):
            raise DSPValidationError("Invalid Music spectrum configuration.")

        self._config = config
        self._shape = (size, channels)
        self._sample_rate = sample_rate
        self._last_start = None
        self._history = (None, None, None)

        window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)
        # Normalize for Hann window power, with a full-scale sine (mean square 0.5) as reference.
        self._window = window / np.sqrt(size * np.dot(window, window) * 0.5)

        low, high = 20.0, min(20_000.0, sample_rate / 2)
        bands = config.bands_per_octave
        first = floor(bands * log2(low / 1000) + 0.5)
        last = ceil(bands * log2(high / 1000) + 0.5)
        edges = 1000 * np.exp2((np.arange(first, last + 1) - 0.5) / bands)
        edges = np.unique(np.clip(edges, low, high))
        self._centers = np.sqrt(edges[:-1] * edges[1:])
        self._centers.setflags(write=False)

        bins = np.linspace(0, sample_rate / 2, size // 2 + 1)
        bin_edges = np.r_[0.0, (bins[:-1] + bins[1:]) / 2, bins[-1]]
        # Split bin power by frequency coverage when an octave edge crosses a bin.
        self._edge_bins = np.searchsorted(bin_edges, edges, side="right") - 1
        self._edge_bins = np.minimum(self._edge_bins, len(bins) - 1)
        left = bin_edges[self._edge_bins]
        right = bin_edges[self._edge_bins + 1]
        self._edge_fraction = ((edges - left) / (right - left))[:, None]

    def analyze(
        self, original: NDArray[np.float64], output: NDArray[np.float64] | None,
        start_frame: int, master_gain_db: float | None,
    ) -> MusicSpectrumResult:
        if (type(start_frame) is not int or start_frame < 0
                or (self._last_start is not None and start_frame <= self._last_start)):
            raise DSPValidationError("Music spectrum windows must advance in source frames.")
        if master_gain_db is not None and (output is None or not -24 <= master_gain_db <= 0):
            raise DSPValidationError("Master comparison requires processed audio and a valid gain.")

        original_power = self._band_power(original)
        output_power = self._band_power(output) if output is not None else None
        compensated_power = (output_power * 10 ** (-master_gain_db / 10)
                             if master_gain_db is not None else None)
        alpha = 1.0
        if self._last_start is not None and self._config.smoothing_ms > 0:
            elapsed_ms = 1000 * (start_frame - self._last_start) / self._sample_rate
            alpha = -np.expm1(-elapsed_ms / self._config.smoothing_ms)
        history = tuple(
            (1 - alpha) * previous + alpha * power if previous is not None and power is not None else power
            for previous, power in zip(self._history, (original_power, output_power, compensated_power))
        )
        with np.errstate(divide="ignore"):
            magnitudes = tuple(
                np.maximum(10 * np.log10(power), self._config.floor_db) if power is not None else None
                for power in history
            )
        if any(magnitude is not None and not np.isfinite(magnitude).all() for magnitude in magnitudes):
            raise DSPProcessingError("Music spectrum produced nonfinite band levels.")
        self._history = history
        self._last_start = start_frame
        return MusicSpectrumResult(self._centers, *magnitudes)

    def _band_power(self, samples: NDArray[np.float64]) -> NDArray[np.float64]:
        if (not isinstance(samples, np.ndarray) or samples.shape != self._shape
                or samples.dtype != np.float64 or not np.isfinite(samples).all()):
            raise DSPValidationError("Music spectrum requires a finite float64 audio window.")
        spectrum = np.fft.rfft(samples * self._window[:, None], axis=0)
        with np.errstate(over="ignore", invalid="ignore"):
            power = np.abs(spectrum) ** 2
            power[1:-1] *= 2
            cumulative = np.cumsum(power, axis=0)
        if not np.isfinite(cumulative).all():
            raise DSPProcessingError("Music spectrum produced nonfinite power.")
        prefix = np.vstack((np.zeros((1, self._shape[1])), cumulative[:-1]))
        integrated = prefix[self._edge_bins] + self._edge_fraction * power[self._edge_bins]
        return np.maximum(np.diff(integrated, axis=0), 0)
