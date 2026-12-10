"""Predetermined data and a manually clocked output device for application tests."""
from collections import deque
from dataclasses import replace
from threading import get_ident

import numpy as np

from audio.sources import SourceInfo
from contracts import (
    API_VERSION, DSPValidationError, EngineSnapshot, FilterAnalysis, FilterDesign, LevelResult,
    MusicSpectrumResult, SectionAnalysis, SpectrumResult,
)
from dsp_adapter import SECTIONS


class FakeEngine:
    def __init__(self, rate, channels, settings, *, malformed=False, live=False):
        self.calls = []
        self.blocks = []
        self.owner = get_ident()
        self.malformed = malformed
        self.live = live
        sos = np.array([[1., 0., 0., 1., 0., 0.]] * 3)
        sos.setflags(write=False)
        self.current = EngineSnapshot(0, rate, channels, settings, FilterDesign(SECTIONS, sos), False)

    def _record(self, name):
        assert get_ident() == self.owner
        self.calls.append(name)

    def snapshot(self):
        self._record("snapshot")
        return self.current

    def reset(self):
        self._record("reset")
        self.current = replace(self.current, transition_active=False)

    def configure(self, settings):
        self._record("configure")
        if settings.bass.gain_db == 11:
            raise DSPValidationError("Test settings rejected.")
        if settings != self.current.target_settings:
            self.current = replace(self.current, target_settings=settings,
                                   revision=self.current.revision + 1, transition_active=self.live)
        return self.current

    def process_block(self, samples):
        self._record("process")
        assert not samples.flags.writeable
        self.blocks.append(samples.copy())
        if self.malformed:
            return np.zeros((len(samples),), dtype=np.float64)
        return np.full(samples.shape, 0.125, dtype=np.float64)


class FakeDSP:
    API_VERSION = API_VERSION

    def __init__(self, *capabilities, malformed=False):
        self.declared = frozenset(capabilities)
        self.malformed = malformed
        self.engines = []
        self.measured = []
        self.spectra = []
        self.comparisons = []
        self.music = []
        self.inspected = []
        self.clipping = False

    def capabilities(self):
        return self.declared

    def create_engine(self, sample_rate, channels, settings):
        engine = FakeEngine(sample_rate, channels, settings, malformed=self.malformed,
                            live="live_updates" in self.declared)
        self.engines.append(engine)
        return engine

    def compute_spectrum(self, samples, sample_rate, config):
        self.spectra.append((get_ident(), samples.copy(), sample_rate))
        bins = config.fft_size // 2 + 1
        return SpectrumResult(np.linspace(0, sample_rate / 2, bins),
                              np.full((bins, samples.shape[1]), -15.), "hann", config.fft_size,
                              "one_sided_peak_amplitude_dbfs")

    def compute_master_compensated_spectrum(self, samples, sample_rate, config, master_gain_db):
        self.comparisons.append(master_gain_db)
        result = self.compute_spectrum(samples, sample_rate, config)
        return replace(result, magnitude_dbfs=np.full_like(result.magnitude_dbfs, -8.0))

    def create_music_spectrum_analyzer(self, sample_rate, channels, config):
        analyzer = FakeMusicAnalyzer(config)
        self.music.append(analyzer)
        return analyzer

    def analyze_filter(self, snapshot, frequencies_hz):
        self.inspected.append((get_ident(), snapshot.revision))
        count = len(frequencies_hz)
        response = np.ones(count, dtype=np.complex128)
        magnitude = np.full(count, -2.)
        phase = np.full(count, 0.25)
        roots = np.array([0.1 + 0.25j, 0.1 - 0.25j])
        sections = tuple(SectionAnalysis(name, response, magnitude, phase, roots, roots)
                         for name in SECTIONS)
        return FilterAnalysis(snapshot.revision, frequencies_hz, sections, response, magnitude,
                              phase, response, np.full(count, -12.), np.full(count, 0.1))

    def measure_levels(self, samples):
        self.measured.append((get_ident(), samples.copy()))
        channels = samples.shape[1]
        return LevelResult(np.full(channels, 1.5 if self.clipping else 0.125),
                           np.full(channels, 0.10), np.full(channels, -18.),
                           np.full(channels, -20.), np.full(channels, self.clipping))


class FakeMusicAnalyzer:
    def __init__(self, config):
        self.config = config
        self.calls = []
        self.owner = get_ident()

    def analyze(self, original, output, start_frame, master_gain_db):
        assert get_ident() == self.owner
        assert len(original) == self.config.fft_size and not original.flags.writeable
        self.calls.append((start_frame, master_gain_db))
        centers = np.array([100., 1000., 4000.])
        shape = (len(centers), original.shape[1])
        processed = np.full(shape, -34.) if output is not None else None
        compensated = np.full(shape, -23.) if master_gain_db is not None else None
        return MusicSpectrumResult(centers, np.full(shape, -30.), processed, compensated)


class FakeOutput:
    def __init__(self, info, device, pipe):
        self.info = info
        self.device = device
        self.pipe = pipe
        self.active = False
        self.closed = False
        self.calls = []

    def start(self):
        self.calls.append("start")
        self.active = True

    def stop(self):
        self.calls.append("stop")
        self.active = False

    def abort(self):
        self.calls.append("abort")
        self.active = False

    def close(self):
        self.calls.append("close")
        self.closed = True

    def pump(self, frames, *, underflow=False):
        assert self.active and not self.closed
        block = np.empty((frames, self.info.channels), dtype=np.float32)
        if self.pipe.fill(block, frames, -1, underflow):
            self.active = False
        return block


class FakeSystemAudio:
    def __init__(self, output_factory=None, *, fail=False, loopback=False):
        self.output_factory = output_factory
        self.fail = fail
        self.loopback = loopback
        self.sources = []

    def unavailable_reason(self):
        return "" if self.output_factory else "System audio is unavailable in this test."

    def open(self, device=None):
        if self.fail or not self.output_factory:
            raise OSError("Test capture unavailable.")
        if self.loopback:
            source = FakeLoopbackSource(self.output_factory, device)
        else:
            source = FakeLiveSource(self.output_factory)
        self.sources.append(source)
        return source


class FakeMicrophone:
    def __init__(self, device):
        self.info = SourceInfo(None, 48_000, 1, None, f"Mic {device}")
        self.running = False
        self.closed = False
        self.blocks = deque()

    def start(self):
        assert not self.closed and not self.running
        self.running = True

    def read(self, _frames):
        assert self.running and not self.closed
        samples = self.blocks.popleft() if self.blocks else np.empty((0, 1), dtype=np.float64)
        samples.setflags(write=False)
        return samples

    def stop(self):
        self.running = False
        self.blocks.clear()

    def close(self):
        self.stop()
        self.closed = True


class FakeLiveSource:
    inputs = ()
    input_device = None

    info = SourceInfo(None, 48_000, 2, None, "DSP Equalizer Capture")
    outputs = (("speakers", "Speakers"), ("headphones", "Headphones"))
    default_output = "speakers"

    def __init__(self, output_factory):
        self.output_factory = output_factory
        self.running = False
        self.closed = False
        self.starts = 0
        self.routed_app = None

    def applications(self):
        return (("spotify", "Spotify"), ("firefox", "Firefox"))

    def connect_app(self, app):
        self.routed_app = app

    def disconnect_app(self):
        self.routed_app = None

    def start(self):
        assert not self.closed and not self.running
        self.running = True
        self.starts += 1

    def read(self, frames):
        assert self.running and not self.closed
        samples = np.full((frames, 2), 0.25)
        samples.setflags(write=False)
        return samples

    def open_output(self, device, pipe):
        return self.output_factory(self.info, device, pipe)

    def stop(self):
        self.running = False

    def close(self):
        self.stop()
        self.disconnect_app()
        self.closed = True


class FakeLoopbackSource(FakeLiveSource):
    inputs = ((20, "Speakers"), (21, "Headphones"))
    default_output = None

    def __init__(self, output_factory, device):
        super().__init__(output_factory)
        self.input_device = 20 if device is None else device
        output = (11, "Headphones") if self.input_device == 20 else (10, "Speakers")
        self.outputs = ((None, "Analysis only"), output)

    def close(self):
        self.stop()
        self.closed = True
