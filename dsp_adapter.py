"""Validate contract data and delegate to the explicit, side-effect-free backend."""
import importlib
from math import isfinite
from numbers import Real

import numpy as np

from contracts import (
    API_VERSION, BAND_NAMES, BandSettings, DSPNotImplementedError, DSPProcessingError,
    DSPValidationError, EngineSnapshot, EqualizerSettings, FilterAnalysis,
    FilterDesign, LevelResult, MusicSpectrumResult, SectionAnalysis, SpectrumResult, validate_bands,
)

SECTIONS = BAND_NAMES
METHODS = {
    "eq": "create_engine",
    "spectrum": "compute_spectrum",
    "music_spectrum": "create_music_spectrum_analyzer",
    "master_compensated_spectrum": "compute_master_compensated_spectrum",
    "filter_analysis": "analyze_filter",
    "levels": "measure_levels",
}


def require(condition, message, exception=DSPProcessingError):
    if not condition:
        raise exception(message)


def array(value, dtype, shape, field, *, contiguous=False):
    require(isinstance(value, np.ndarray) and value.dtype == dtype and value.shape == shape,
            f"{field} must be a {np.dtype(dtype)} array of shape {shape}.")
    require(not contiguous or value.flags.c_contiguous, f"{field} must be C-contiguous.")
    # Also accepts a disk-backed export without allocating a full-size boolean array.
    for start in range(0, len(value), 65536):
        require(np.isfinite(value[start:start + 65536]).all(),
                f"{field} contains nonfinite values.")
    return value


def audio_block(value, channels):
    require(isinstance(value, np.ndarray) and value.ndim == 2 and len(value) > 0,
            "Audio must contain a nonempty frame-by-channel array.")
    return array(value, np.float64, (len(value), channels), "Audio", contiguous=True)


def validate_settings(settings, rate):
    require(type(rate) is int and rate > 0, "Sample rate must be a positive integer.",
            DSPValidationError)
    require(isinstance(settings, EqualizerSettings), "Invalid equalizer settings.",
            DSPValidationError)
    require(type(settings.bypass) is bool and isinstance(settings.master_gain_db, Real)
            and -24 <= settings.master_gain_db <= 0,
            "Master gain must be between −24 and 0 dB.", DSPValidationError)
    if settings.bands is not None:
        validate_bands(settings.bands, rate)
        return
    defaults = EqualizerSettings()
    for name in SECTIONS:
        band = getattr(settings, name)
        require(isinstance(band, BandSettings) and isinstance(band.gain_db, Real)
                and -12 <= band.gain_db <= 12,
                f"{name.title()} gain must be between −12 and +12 dB.", DSPValidationError)
        require(band.frequency_hz == getattr(defaults, name).frequency_hz,
                f"{name.title()} frequency is fixed in version 1.", DSPValidationError)
        require(0 < band.frequency_hz < rate / 2,
                f"{name.title()} frequency ({band.frequency_hz:g} Hz) must be below Nyquist "
                f"at {rate:,} Hz. Choose original-only playback or a higher-rate file.",
                DSPValidationError)
        valid_q = (isinstance(band.q, Real) and 0.25 <= band.q <= 4) if name == "mid" else band.q is None
        require(valid_q, f"Invalid {name} Q.", DSPValidationError)


class EngineAdapter:
    def __init__(self, engine, sample_rate, channels):
        self.engine = engine
        self.rate = sample_rate
        self.channels = channels
        for method in ("configure", "process_block", "reset", "snapshot"):
            require(callable(getattr(engine, method, None)), f"Engine is missing {method}().")

    def _checked_snapshot(self, value):
        require(isinstance(value, EngineSnapshot), "Engine must return an EngineSnapshot.")
        require(type(value.sample_rate) is int and type(value.channels) is int
                and value.sample_rate == self.rate and value.channels == self.channels,
                "Snapshot audio format differs from the engine format.")
        require(type(value.revision) is int and value.revision >= 0
                and type(value.transition_active) is bool, "Invalid snapshot revision or transition.")
        validate_settings(value.target_settings, self.rate)
        design = value.target_design
        require(isinstance(design, FilterDesign), "Expected a FilterDesign.")
        require(type(design.latency_frames) is int and design.latency_frames >= 0,
                "Filter latency must be a nonnegative frame count.")
        settings = value.target_settings
        bands = settings.named_bands()
        require(design.section_names == tuple(name for name, _ in bands),
                "Filter design bands must match the target settings in order.")
        if settings.bands is None:
            require(not design.sos_counts and not design.fir_taps and design.latency_frames == 0,
                    "Legacy bands require one SOS per band and zero latency.")
            count = len(SECTIONS)
        else:
            counts = []
            latency = 0
            require(isinstance(design.fir_taps, tuple) and len(design.fir_taps) == len(bands),
                    "Expected one FIR coefficient entry per band.")
            for (name, band), taps in zip(bands, design.fir_taps):
                if band.enabled and band.kind.startswith("fir_"):
                    array(taps, np.float64, (band.taps,), f"{name} FIR coefficients")
                    counts.append(0)
                    latency += (band.taps - 1) // 2
                else:
                    require(taps is None, f"{name} does not use FIR coefficients.")
                    counts.append(((band.order + 1) // 2 if band.kind.startswith("butter_") else 1)
                                  if band.enabled else 0)
            require(design.sos_counts == tuple(counts)
                    and design.latency_frames == (0 if settings.bypass else latency),
                    "Unexpected SOS layout or FIR latency.")
            count = sum(counts)
        sos = array(design.sos, np.float64, (count, 6), "SOS")
        require((sos[:, 3] == 1).all(), "SOS a0 must be normalized to 1.")
        return value

    def configure(self, settings):
        validate_settings(settings, self.rate)
        before = self.snapshot()
        value = self._checked_snapshot(self.engine.configure(settings))
        require(value.target_settings == settings
                and value.revision == before.revision + (before.target_settings != settings),
                "Configure returned unexpected target settings or revision.")
        return value

    def reset(self):
        before = self.snapshot()
        require(self.engine.reset() is None, "Engine reset must return None.")
        after = self.snapshot()
        require(after.revision == before.revision and after.target_settings == before.target_settings
                and not after.transition_active, "Reset must preserve revision and settle the target.")

    def snapshot(self):
        return self._checked_snapshot(self.engine.snapshot())

    def process_block(self, samples):
        audio_block(samples, self.channels)
        result = self.engine.process_block(samples)
        return array(result, np.float64, samples.shape, "Processed audio", contiguous=True)


class Backend:
    def __init__(self, module=None):
        self.module = module
        self.capabilities = frozenset()
        if module is None:
            return
        require(getattr(module, "API_VERSION", None) == API_VERSION,
                f"Student DSP must declare API_VERSION = {API_VERSION!r}.")
        require(callable(getattr(module, "capabilities", None)),
                "Student DSP must expose capabilities().")
        declared = module.capabilities()
        require(isinstance(declared, frozenset) and declared <= {
            *METHODS, "live_updates", "configurable_bands", "configurable_music",
        },
                "Student DSP declared invalid capabilities.")
        require("live_updates" not in declared or "eq" in declared, "Live updates require EQ.")
        require("configurable_bands" not in declared or "eq" in declared,
                "Configurable bands require EQ.")
        require("configurable_music" not in declared or "music_spectrum" in declared,
                "Configurable Music requires Music spectrum.")
        require("master_compensated_spectrum" not in declared or {"eq", "spectrum"} <= declared,
                "Master-compensated spectrum requires EQ and Raw spectrum.")
        for capability in declared.intersection(METHODS):
            method = METHODS[capability]
            require(callable(getattr(module, method, None)),
                    f"Student DSP declares {capability} but is missing {method}().")
        self.capabilities = declared

    @classmethod
    def discover(cls):
        try:
            module = importlib.import_module("student_dsp")
        except ModuleNotFoundError as exc:
            if exc.name != "student_dsp":
                raise
            return cls()
        return cls(module)

    def _method(self, capability):
        if capability not in self.capabilities:
            raise DSPNotImplementedError(f"Student DSP capability {capability} is pending.")
        return getattr(self.module, METHODS[capability])

    def create_engine(self, sample_rate, channels, settings):
        require(type(channels) is int and channels in (1, 2), "Select mono or stereo audio.",
                DSPValidationError)
        validate_settings(settings, sample_rate)
        require(settings.bands is None or "configurable_bands" in self.capabilities,
                "This DSP backend does not support configurable bands.", DSPValidationError)
        engine = EngineAdapter(self._method("eq")(sample_rate, channels, settings),
                               sample_rate, channels)
        snapshot = engine.snapshot()
        require(snapshot.revision == 0 and snapshot.target_settings == settings
                and not snapshot.transition_active, "New engine must start at revision 0 and rest.")
        return engine

    @staticmethod
    def _spectrum_input(samples, sample_rate, config):
        require(isinstance(samples, np.ndarray) and samples.ndim == 2
                and samples.shape[1] in (1, 2), "Invalid spectrum channel count.")
        audio_block(samples, samples.shape[1])
        require(type(sample_rate) is int and sample_rate > 0 and type(config.fft_size) is int
                and config.fft_size > 0 and config.fft_size % 2 == 0
                and config.window == "hann" and isfinite(config.floor_dbfs)
                and len(samples) == config.fft_size, "Invalid FFT input or configuration.")

    @staticmethod
    def _spectrum_result(value, channels, sample_rate, config):
        require(isinstance(value, SpectrumResult) and value.fft_size == config.fft_size
                and value.window == config.window
                and value.scaling == "one_sided_peak_amplitude_dbfs",
                "Unexpected spectrum metadata.")
        bins = config.fft_size // 2 + 1
        freq = array(value.frequencies_hz, np.float64, (bins,), "Spectrum frequencies")
        require(freq[0] == 0 and freq[-1] == sample_rate / 2 and (freq[1:] > freq[:-1]).all(),
                "Spectrum frequencies must increase from DC to Nyquist.")
        array(value.magnitude_dbfs, np.float64, (bins, channels), "Spectrum magnitude")
        return value

    def compute_spectrum(self, samples, sample_rate, config):
        self._spectrum_input(samples, sample_rate, config)
        value = self._method("spectrum")(samples, sample_rate, config)
        return self._spectrum_result(value, samples.shape[1], sample_rate, config)

    def compute_master_compensated_spectrum(self, samples, sample_rate, config, master_gain_db):
        self._spectrum_input(samples, sample_rate, config)
        value = self._method("master_compensated_spectrum")(
            samples, sample_rate, config, master_gain_db,
        )
        return self._spectrum_result(value, samples.shape[1], sample_rate, config)

    def create_music_spectrum_analyzer(self, sample_rate, channels, config):
        analyzer = self._method("music_spectrum")(sample_rate, channels, config)
        require(callable(getattr(analyzer, "analyze", None)), "Music analyzer is missing analyze().")
        return analyzer

    @staticmethod
    def analyze_music_spectrum(analyzer, original, output, rate, start_frame, master_gain_db):
        value = analyzer.analyze(original, output, start_frame, master_gain_db)
        require(isinstance(value, MusicSpectrumResult)
                and value.scaling == "summed_band_power_db_re_full_scale_sine",
                "Music spectrum must report summed band power relative to a full-scale sine.")
        frequencies = value.frequencies_hz
        require(isinstance(frequencies, np.ndarray) and frequencies.ndim == 1 and frequencies.size,
                "Music spectrum must have a nonempty frequency grid.")
        array(frequencies, np.float64, frequencies.shape, "Music frequencies")
        require(frequencies[0] > 0 and frequencies[-1] <= rate / 2
                and (frequencies[1:] > frequencies[:-1]).all(),
                "Music frequencies must increase within (0, Nyquist].")
        shape = (len(frequencies), original.shape[1])
        array(value.original_db, np.float64, shape, "Original band power")
        if output is None:
            require(value.output_db is None, "Music spectrum has no processed input.")
        else:
            array(value.output_db, np.float64, shape, "Processed band power")
        if master_gain_db is not None:
            array(value.master_compensated_db, np.float64, shape, "Master-compensated band power")
        else:
            require(value.master_compensated_db is None, "Music master gain varies or is unavailable.")
        return value

    def analyze_filter(self, snapshot, frequencies_hz):
        size = len(frequencies_hz)
        freq = array(frequencies_hz, np.float64, (size,), "Requested frequencies")
        require(size and freq[0] >= 0 and freq[-1] <= snapshot.sample_rate / 2
                and (freq[1:] > freq[:-1]).all(), "Invalid analysis frequency grid.")
        value = self._method("filter_analysis")(snapshot, freq)
        require(isinstance(value, FilterAnalysis) and value.revision == snapshot.revision,
                "Filter analysis revision does not match its snapshot.")
        returned = array(value.frequencies_hz, np.float64, (size,), "Response frequencies")
        require(np.array_equal(returned, freq), "Response did not use the requested frequencies.")
        design = snapshot.target_design
        names = design.section_names
        require(isinstance(value.sections, tuple) and len(value.sections) == len(names),
                "Filter analysis must cover all ordered bands.")
        for name, section in zip(names, value.sections):
            require(isinstance(section, SectionAnalysis) and section.name == name,
                    f"Expected {name} section analysis.")
            array(section.response, np.complex128, (size,), f"{name} response")
            array(section.magnitude_db, np.float64, (size,), f"{name} magnitude")
            array(section.phase_rad, np.float64, (size,), f"{name} phase")
            for roots, label in ((section.zeros, "zeros"), (section.poles, "poles")):
                require(isinstance(roots, np.ndarray) and roots.ndim == 1,
                        f"{name} {label} must be a one-dimensional array.")
                shape = (2,) if snapshot.target_settings.bands is None else roots.shape
                array(roots, np.complex128, shape, f"{name} {label}")
            if section.group_delay_ms is not None:
                array(section.group_delay_ms, np.float64, (size,), f"{name} group delay")
        for prefix in ("eq", "effective"):
            for suffix, dtype in (("response", np.complex128), ("magnitude_db", np.float64),
                                  ("phase_rad", np.float64)):
                field = f"{prefix}_{suffix}"
                array(getattr(value, field), dtype, (size,), field)
            delay = getattr(value, f"{prefix}_group_delay_ms")
            if delay is not None:
                array(delay, np.float64, (size,), f"{prefix} group delay")
        return value

    def measure_levels(self, samples):
        require(isinstance(samples, np.ndarray) and samples.ndim == 2
                and samples.shape[1] in (1, 2), "Invalid level channel count.")
        channels = samples.shape[1]
        audio_block(samples, channels)
        value = self._method("levels")(samples)
        require(isinstance(value, LevelResult), "Expected a LevelResult.")
        for field in ("peak", "rms", "peak_dbfs", "rms_dbfs"):
            array(getattr(value, field), np.float64, (channels,), field)
        array(value.over_full_scale, np.bool_, (channels,), "Clipping flags")
        return value
