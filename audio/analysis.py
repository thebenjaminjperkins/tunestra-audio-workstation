"""Analyze matching, consumed audio and immutable engine snapshots off the audio path."""
from collections import deque
from dataclasses import dataclass
from threading import Event, Thread

import numpy as np

from audio.streams import Stamp
from contracts import (
    FilterAnalysis, LevelResult, MusicSpectrumConfig, MusicSpectrumResult, SpectrumConfig,
    SpectrumResult,
)


def grouped_music_spectrum(result, floor_db):
    """Combine four adjacent Music bands in linear power for the bar display."""
    frequencies = result.frequencies_hz
    starts = np.arange(0, len(frequencies), 4)
    ends = np.minimum(starts + 3, len(frequencies) - 1)
    centers = np.sqrt(frequencies[starts] * frequencies[ends])
    floor_power = 10 ** (floor_db / 10)

    def combine(values):
        if values is None:
            return None
        power = np.where(values > floor_db, 10 ** (values / 10), 0)
        return 10 * np.log10(np.maximum(np.add.reduceat(power, starts, axis=0), floor_power))

    return MusicSpectrumResult(centers, combine(result.original_db), combine(result.output_db),
                               combine(result.master_compensated_db))


@dataclass(frozen=True)
class Display:
    stamp: Stamp
    original: SpectrumResult | None
    output: SpectrumResult | None
    levels: LevelResult | None
    transition: bool
    error: str = ""
    compensated: SpectrumResult | None = None
    music: MusicSpectrumResult | None = None
    music_transition: bool = False
    comparison_error: str = ""
    music_error: str = ""
    music_config: MusicSpectrumConfig = MusicSpectrumConfig()
    scope: np.ndarray | None = None


@dataclass(frozen=True)
class Inspection:
    generation: int
    revision: int
    analysis: FilterAnalysis | None
    error: str = ""


class AnalysisWorker:
    def __init__(self, backend):
        self.backend = backend
        self.config = SpectrumConfig()
        self.music_config = MusicSpectrumConfig()
        self.scope_enabled = False
        self._music_analyzer = None
        self.audio = deque(maxlen=24)
        self.request = None
        self.active_generation = -1
        self.display = None
        self.inspection = None
        self.wake = Event()
        self.closed = Event()
        self.thread = Thread(target=self._run, name="DSP analysis")
        self.thread.start()

    def configure_music(self, config):
        self.music_config = config

    def invalidate(self, generation):
        self.active_generation = generation
        self.audio.clear()
        self.request = None
        self.display = None
        self.inspection = None

    def consume(self, notice):
        if self.scope_enabled or self.backend.capabilities.intersection(("levels", "spectrum", "music_spectrum")):
            self.audio.append(notice)
            self.wake.set()

    def inspect(self, generation, snapshot, engine_serial):
        if "filter_analysis" in self.backend.capabilities:
            self.request = (generation, snapshot, engine_serial)
            self.wake.set()

    def close(self):
        self.closed.set()
        self.wake.set()
        self.thread.join()

    def _run(self):
        history = deque()
        length = 0
        last = None
        last_display = None
        showed_spectrum = False
        showed_music = False
        last_inspection = None
        cached_key = cached_result = None
        has_spectrum = "spectrum" in self.backend.capabilities
        has_music = "music_spectrum" in self.backend.capabilities
        has_levels = "levels" in self.backend.capabilities
        history_size = 32768 if has_music else self.config.fft_size
        music_config = self.music_config
        while not self.closed.is_set():
            self.wake.wait()
            self.wake.clear()
            if self.closed.is_set():
                break
            request = self.request
            if request is not None and request is not last_inspection:
                last_inspection = request
                generation, snapshot, engine_serial = request
                key = (engine_serial, snapshot.revision)
                if key != cached_key:
                    cached_result = self._inspect(generation, snapshot)
                    cached_key = key
                if generation == self.active_generation:
                    self.inspection = Inspection(generation, snapshot.revision,
                                                 cached_result.analysis, cached_result.error)
            while not self.closed.is_set():
                try:
                    notice = self.audio.popleft()
                except IndexError:
                    break
                block = notice.block
                stamp = block.stamp
                if stamp.generation != self.active_generation:
                    continue
                if self.music_config != music_config:
                    music_config = self.music_config
                    showed_music = False
                    self._music_analyzer = None
                start = stamp.start_frame + notice.start
                end = stamp.start_frame + notice.end
                key = (stamp.generation, stamp.revision)
                if last != (*key, start):
                    history.clear()
                    length = 0
                    last_display = None
                    showed_spectrum = False
                    showed_music = False
                    self._music_analyzer = None
                last = (*key, end)
                history.append(notice)
                length += notice.end - notice.start
                while length - (history[0].end - history[0].start) >= history_size:
                    dropped = history.popleft()
                    length -= dropped.end - dropped.start
                scope_enabled = self.scope_enabled
                spectrum_ready = not scope_enabled and has_spectrum and length >= self.config.fft_size
                music_ready = not scope_enabled and has_music and length >= music_config.fft_size
                refresh_rate = 50 if scope_enabled else 24
                refresh_due = last_display is None or end - last_display >= stamp.sample_rate / refresh_rate
                # Publish the first full window even if a partial level update just ran.
                first_window = (spectrum_ready and not showed_spectrum) or (music_ready and not showed_music)
                if first_window or (refresh_due and (spectrum_ready or music_ready or has_levels or scope_enabled)):
                    self._display(history, length, end, spectrum_ready, music_ready, music_config)
                    last_display = end
                    showed_spectrum = spectrum_ready
                    showed_music = music_ready

    def _inspect(self, generation, snapshot):
        try:
            high = min(20_000, snapshot.sample_rate / 2)
            low = min(20, high / 2)
            centers = [band.frequency_hz for _, band in snapshot.target_settings.named_bands()
                       if band.enabled and low <= band.frequency_hz <= high]
            grid = np.unique(np.r_[np.geomspace(low, high, 1024), centers])
            grid.setflags(write=False)
            analysis = self.backend.analyze_filter(snapshot, grid)
            result = Inspection(generation, snapshot.revision, analysis)
        except Exception as exc:
            result = Inspection(generation, snapshot.revision, None, str(exc))
        return result

    def _display(self, history, length, end, spectrum_due, music_due, music_config):
        block = history[-1].block
        size = min(length, self.config.fft_size)
        stamp = Stamp(block.stamp.generation, block.stamp.revision, end - size,
                      block.stamp.sample_rate)
        capability = self.backend.capabilities
        original = output = levels = compensated = music = None
        errors = []
        comparison_error = music_error = ""
        music_transition = False
        compare = "master_compensated_spectrum" in capability
        transition, master = self._window_settings(history, size)
        wet = None
        if spectrum_due:
            try:
                dry = self._collect(history, size, "original")
                original = self.backend.compute_spectrum(dry, stamp.sample_rate, self.config)
                if block.processed:
                    wet = self._collect(history, size, "output")
                    output = self.backend.compute_spectrum(wet, stamp.sample_rate, self.config)
            except Exception as exc:
                errors.append(f"Spectrum: {exc}")
        if wet is not None and compare and master is not None:
            try:
                compensated = self.backend.compute_master_compensated_spectrum(
                    wet, stamp.sample_rate, self.config, master,
                )
            except Exception as exc:
                comparison_error = f"Master comparison unavailable. {exc}"
        if music_due:
            music_size = music_config.fft_size
            music_transition, music_master = self._window_settings(history, music_size)
            try:
                music = self._music_display(history, block, end, music_master if compare else None,
                                            music_config)
            except Exception as exc:
                music_error = f"Music spectrum unavailable. {exc}"
        if "levels" in capability:
            try:
                samples = self._collect(history, size, "playback")
                levels = self.backend.measure_levels(samples)
            except Exception as exc:
                errors.append(f"Levels: {exc}")
        scope = None
        if self.scope_enabled:
            scope_size = min(size, max(1, round(stamp.sample_rate * .04)))
            scope = self._collect(history, scope_size, "playback")
        if stamp.generation == self.active_generation:
            self.display = Display(
                stamp, original, output, levels, transition, " · ".join(errors),
                compensated=compensated, music=music, music_transition=music_transition,
                comparison_error=comparison_error, music_error=music_error, music_config=music_config,
                scope=scope,
            )

    def _music_display(self, history, block, end, master_gain_db, config):
        rate = block.stamp.sample_rate
        size = config.fft_size
        dry = self._collect(history, size, "original")
        wet = self._collect(history, size, "output") if block.processed else None
        if self._music_analyzer is None:
            self._music_analyzer = self.backend.create_music_spectrum_analyzer(
                rate, dry.shape[1], config,
            )
        return self.backend.analyze_music_spectrum(
            self._music_analyzer, dry, wet, rate, end - size, master_gain_db,
        )

    @staticmethod
    def _window_settings(history, size):
        gains = set()
        transition = False
        for notice in reversed(history):
            transition |= notice.block.transition
            gains.add(notice.block.master_gain_db)
            size -= notice.end - notice.start
            if size <= 0:
                break
        return transition, gains.pop() if len(gains) == 1 and not transition else None

    @staticmethod
    def _collect(history, size, field):
        pieces = []
        for item in reversed(history):
            start = max(item.start, item.end - size)
            pieces.append(getattr(item.block, field)[start:item.end])
            size -= item.end - start
            if not size:
                break
        samples = np.concatenate(pieces[::-1])
        samples.setflags(write=False)
        return samples
