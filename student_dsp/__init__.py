from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from contracts import (
    API_VERSION as API_VERSION,
    BandSettings,
    validate_bands,
    EngineSnapshot,
    EqualizerEngine,
    EqualizerSettings,
    FilterAnalysis,
    LevelResult,
    MusicSpectrumAnalyzer,
    MusicSpectrumConfig,
    SectionAnalysis,
    SpectrumConfig,
    SpectrumResult,
    FilterDesign,
    DSPValidationError,
    DSPProcessingError
)
from .music_spectrum import BandPowerAnalyzer


def capabilities() -> frozenset[str]:

    return frozenset({
        "eq", "live_updates", "spectrum", "filter_analysis", "music_spectrum",
        "configurable_bands", "configurable_music", "master_compensated_spectrum", "levels",
    })

# This function takes in the sample rate, center freq, and gain in db and
# returns the second order sections (SOS) for the low shelf filter
def design_biquad_low_shelf(sample_rate, center_freq, gain_db):
    omega_0 = 2 * np.pi * center_freq / sample_rate
    A = 10 ** (gain_db / 40)
    alpha = np.sin(omega_0) / np.sqrt(2)
    c = np.cos(omega_0)
    beta = 2 * np.sqrt(A) * alpha

    # input weights
    b_0 = A * ((A+1) - (A-1) * c + beta)
    b_1 = 2 * A * ((A-1) - (A+1) * c)
    b_2 = A * ((A+1) - (A-1) * c - beta)

    # feedback weights
    a_0 = (A+1) + (A-1) * c + beta
    a_1 = -2 * ((A-1) + (A+1) * c)
    a_2 = (A+1) + (A-1) * c - beta

    sos = np.array([[b_0, b_1, b_2, a_0, a_1, a_2]]) / a_0
    return sos

# This function takes in the sample rate, center freq, and gain in db and
# returns the second order sections (SOS) for the midrange peaking filter
def design_biquad_peaking(sample_rate, center_freq, gain_db, q):
    omega_0 = 2 * np.pi * center_freq / sample_rate
    A = 10**(gain_db/40)
    alpha = np.sin(omega_0)/(2*q)

    b_0 = 1 + alpha * A
    b_1 = -2 * np.cos(omega_0)
    b_2 = 1 - alpha * A

    a_0 = 1 + alpha/A
    a_1 = -2 * np.cos(omega_0)
    a_2 = 1 - alpha/A

    sos = np.array([[b_0, b_1, b_2, a_0, a_1, a_2]]) / a_0
    return sos

# This function takes in the sample rate, center freq, and gain in db and
# returns the second order sections (SOS) for the high shelf filter
def design_biquad_high_shelf(sample_rate, frequency, gain_db):
    omega_0 = 2 * np.pi * frequency / sample_rate
    A = 10 ** (gain_db / 40)
    alpha = np.sin(omega_0) / np.sqrt(2)
    c = np.cos(omega_0)
    beta = 2 * np.sqrt(A) * alpha

    b_0 = A * ((A + 1) + (A - 1) * c + beta)
    b_1 = -2 * A * ((A - 1) + (A + 1) * c)
    b_2 = A * ((A + 1) + (A - 1) * c - beta)

    a_0 = (A + 1) - (A - 1) * c + beta
    a_1 = 2 * ((A - 1) - (A + 1) * c)
    a_2 = (A + 1) - (A - 1) * c - beta

    return np.array([[b_0, b_1, b_2, a_0, a_1, a_2]]) / a_0

# This function validates the rules of the settings 
def validate_settings(sample_rate, settings):
    if not -24 <= settings.master_gain_db <= 0:
        raise DSPValidationError("Master gain must be between -24 dB and 0 dB")

    if settings.bands is not None:
        validate_bands(settings.bands, sample_rate)
        return

    if settings.mid.q is None:
        raise DSPValidationError("Mid Q is required")

    if not (0.25 <= settings.mid.q <= 4.0):
        raise DSPValidationError(
            "Mid Q must be between 0.25 and 4"
        )

    # Validate the center frequency settings
    if not (0 < settings.bass.frequency_hz < sample_rate/2):
        raise DSPValidationError(
            "Bass frequency must be positive and less than half of the sample rate"
        )

    if not (0 < settings.mid.frequency_hz < sample_rate/2):
        raise DSPValidationError(
            "Mid frequency must be positive and less than half of the sample rate"
        )

    if not (0 < settings.treble.frequency_hz < sample_rate/2):
        raise DSPValidationError(
            "Treble frequency must be positive and less than half of the sample rate"
        )

    # Validate the gain settings
    if not (-12 <= settings.bass.gain_db <= 12):
        raise DSPValidationError(
            "Bass gain must be between -12 db and 12 db"
        )
    
    if not (-12 <= settings.mid.gain_db <= 12):
        raise DSPValidationError(
            "Mid gain must be between -12 db and 12 db"
        )
    
    if not (-12 <= settings.treble.gain_db <= 12):
        raise DSPValidationError(
            "Treble gain must be between -12 db and 12 db"
        )


def _design_band(rate: int, band: BandSettings) -> tuple[np.ndarray, np.ndarray | None]:
    empty = np.empty((0, 6), dtype=np.float64)
    if not band.enabled:
        return empty, None

    kind, frequency = band.kind, band.frequency_hz
    if kind == "low_shelf":
        return design_biquad_low_shelf(rate, frequency, band.gain_db), None
    if kind == "bell":
        return design_biquad_peaking(rate, frequency, band.gain_db, band.q), None
    if kind == "high_shelf":
        return design_biquad_high_shelf(rate, frequency, band.gain_db), None
    if kind.startswith("fir_"):
        taps = signal.firwin(band.taps, frequency, pass_zero=kind == "fir_lowpass", fs=rate)
        return empty, taps
    if kind.startswith("butter_"):
        return signal.butter(band.order, frequency, btype=kind.removeprefix("butter_"),
                             fs=rate, output="sos"), None
    if kind == "notch":
        b, a = signal.iirnotch(frequency, band.q, fs=rate)
    else:
        omega = 2 * np.pi * frequency / rate
        cosine = np.cos(omega)
        alpha = np.sin(omega) / (2 * band.q)
        a = np.array([1 + alpha, -2 * cosine, 1 - alpha])
        b = (np.array([1, 2, 1]) * (1 - cosine) / 2 if kind == "lowpass"
             else np.array([1, -2, 1]) * (1 + cosine) / 2)
    return np.array([np.r_[b, a] / a[0]]), None


@dataclass
class _FilterBank:
    settings: EqualizerSettings
    design: FilterDesign
    sos_zi: NDArray[np.float64]
    fir_zi: list[NDArray[np.float64]]


class AudioEqualizerEngine:
    """Own the filter design, settings, and histories for one playback or export job."""

    def __init__(
        self, sample_rate: int, channels: int, settings: EqualizerSettings,
    ) -> None:
        if channels not in (1, 2):
            raise DSPValidationError("Only 1 and 2 channels are supported")

        if type(sample_rate) is not int or sample_rate <= 0:
            raise DSPValidationError("Sample rate must be a positive integer")

        self.sample_rate = sample_rate
        self.channels = channels
        self.revision = 0
        self._active = self._make_bank(settings)
        self._incoming: _FilterBank | None = None
        self._queued: _FilterBank | None = None
        self._fade_frames = max(2, round(0.020 * sample_rate))
        self._fade_progress = 0

    def _make_bank(self, settings: EqualizerSettings) -> _FilterBank:
        validate_settings(self.sample_rate, settings)
        bands = settings.named_bands()
        designs = [_design_band(self.sample_rate, band) for _, band in bands]
        sos = np.concatenate([rows for rows, _ in designs]) if designs else np.empty((0, 6))
        taps = tuple(coefficients for _, coefficients in designs)
        fir_zi = [np.zeros((len(coefficients) - 1, self.channels))
                  for coefficients in taps if coefficients is not None]
        delay = 0 if settings.bypass else sum(len(history) // 2 for history in fir_zi)
        design = FilterDesign(
            tuple(name for name, _ in bands), sos,
            tuple(len(rows) for rows, _ in designs) if settings.bands is not None else (),
            taps if settings.bands is not None else (), delay,
        )
        return _FilterBank(settings, design, np.zeros((len(sos), 2, self.channels)), fir_zi)

    def _target_bank(self) -> _FilterBank:
        return self._queued or self._incoming or self._active

    def configure(self, settings: EqualizerSettings) -> EngineSnapshot:
        if settings == self._target_bank().settings:
            return self.snapshot()

        if self._incoming is not None and settings == self._incoming.settings:
            self._queued = None
        else:
            bank = self._make_bank(settings)
            if bank.design.latency_frames != self._active.design.latency_frames:
                self._active = bank
                self._incoming = self._queued = None
                self._fade_progress = 0
            elif self._incoming is None:
                self._incoming = bank
            else:
                self._queued = bank

        self.revision += 1
        return self.snapshot()

    def _run_bank(
        self, bank: _FilterBank, samples: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        output = samples
        if not bank.settings.bypass:
            if len(bank.design.sos):
                output, bank.sos_zi = signal.sosfilt(
                    bank.design.sos, output, axis=0, zi=bank.sos_zi,
                )
            taps = (coefficients for coefficients in bank.design.fir_taps if coefficients is not None)
            for index, coefficients in enumerate(taps):
                output, bank.fir_zi[index] = signal.lfilter(
                    coefficients, [1.0], output, axis=0, zi=bank.fir_zi[index],
                )
        output = 10 ** (bank.settings.master_gain_db / 20) * output

        if (not np.isfinite(output).all() or not np.isfinite(bank.sos_zi).all()
                or any(not np.isfinite(history).all() for history in bank.fir_zi)):
            raise DSPProcessingError("Audio processing produced nonfinite samples or filter state")
        return output

    def process_block(self, samples: NDArray[np.float64]) -> NDArray[np.float64]:
        if not isinstance(samples, np.ndarray):
            raise DSPValidationError("Audio samples must be a NumPy array")

        if not samples.ndim == 2:
            raise DSPValidationError(
                "Audio must have shape (frames, channels)"
            )

        if not samples.shape[1] == self.channels:
            raise DSPValidationError(
                "Block's channel count must match the engine"
            )

        if samples.shape[0] == 0:
            raise DSPValidationError(
                "Audio block must contain at least one frame"
            )

        if samples.dtype != np.float64:
            raise DSPValidationError("Audio samples must use float64")
        
        if not np.isfinite(samples).all():
            raise DSPValidationError(
                "Audio samples must be finite"
            )

        if self._incoming is None:
            return np.ascontiguousarray(self._run_bank(self._active, samples))

        output = np.empty(samples.shape, dtype=np.float64)
        offset = 0
        while offset < len(samples) and self._incoming is not None:
            incoming = self._incoming
            count = min(len(samples) - offset, self._fade_frames - self._fade_progress)
            end = offset + count
            chunk = samples[offset:end]
            old = self._run_bank(self._active, chunk)
            new = self._run_bank(incoming, chunk)
            progress = self._fade_progress + count
            weight = np.arange(self._fade_progress, progress)[:, None] / (self._fade_frames - 1)
            output[offset:end] = (1 - weight) * old + weight * new
            offset = end
            self._fade_progress = progress

            if self._fade_progress == self._fade_frames:
                self._active = incoming
                self._incoming, self._queued = self._queued, None
                self._fade_progress = 0

        if offset < len(samples):
            output[offset:] = self._run_bank(self._active, samples[offset:])
        return output

    def reset(self) -> None:
        self._active = self._target_bank()
        self._active.sos_zi.fill(0)
        for history in self._active.fir_zi:
            history.fill(0)
        self._incoming = self._queued = None
        self._fade_progress = 0

    def snapshot(self) -> EngineSnapshot:
        target = self._target_bank()
        design = target.design
        design = FilterDesign(
            design.section_names, design.sos.copy(), design.sos_counts,
            tuple(taps.copy() if taps is not None else None for taps in design.fir_taps),
            design.latency_frames,
        )
        return EngineSnapshot(
            self.revision, self.sample_rate, self.channels, target.settings, design,
            self._incoming is not None,
        )


def create_engine(
    sample_rate: int, channels: int, settings: EqualizerSettings,
) -> EqualizerEngine:
    """Create a fresh engine with independent histories for one job."""
    return AudioEqualizerEngine(sample_rate, channels, settings)


def compute_spectrum(
    samples: NDArray[np.float64], sample_rate: int, config: SpectrumConfig,
) -> SpectrumResult:
    """Return per-channel one-sided amplitude spectra in dBFS for one exact FFT window."""
    size = config.fft_size
    if (type(size) is not int or size <= 0 or size % 2 or config.window != "hann"
            or not np.isfinite(config.floor_dbfs)):
        raise DSPValidationError("Spectrum requires an even FFT size and a periodic Hann window.")
    if type(sample_rate) is not int or sample_rate <= 0:
        raise DSPValidationError("Sample rate must be a positive integer.")
    if (not isinstance(samples, np.ndarray) or samples.ndim != 2
            or samples.shape[0] != size or samples.shape[1] not in (1, 2)
            or samples.dtype != np.float64 or not samples.flags.c_contiguous
            or not np.isfinite(samples).all()):
        raise DSPValidationError("Spectrum input must be one finite float64 mono or stereo window.")

    window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)
    weights = window / window.sum()
    amplitude = np.abs(np.fft.rfft(samples * weights[:, None], axis=0))
    with np.errstate(divide="ignore"):
        magnitude_dbfs = 20 * np.log10(amplitude)
    # The interior bins account for their negative-frequency partners.
    magnitude_dbfs[1:-1] += 20 * np.log10(2)
    np.maximum(magnitude_dbfs, config.floor_dbfs, out=magnitude_dbfs)
    if not np.isfinite(magnitude_dbfs).all():
        raise DSPProcessingError("Spectrum calculation produced nonfinite magnitudes.")
    frequencies = np.linspace(0, sample_rate / 2, size // 2 + 1)
    return SpectrumResult(frequencies, magnitude_dbfs, config.window, size,
                          "one_sided_peak_amplitude_dbfs")


def compute_master_compensated_spectrum(
    samples: NDArray[np.float64], sample_rate: int, config: SpectrumConfig, master_gain_db: float,
) -> SpectrumResult:
    """Analyze a processed Raw window with its known master gain removed."""
    if not -24 <= master_gain_db <= 0:
        raise DSPValidationError("Master gain must be between −24 and 0 dB.")
    dry_level = np.ascontiguousarray(samples * 10 ** (-master_gain_db / 20))
    return compute_spectrum(dry_level, sample_rate, config)


def create_music_spectrum_analyzer(
    sample_rate: int, channels: int, config: MusicSpectrumConfig,
) -> MusicSpectrumAnalyzer:
    """Create the analyzer that owns Music grouping, smoothing, and comparison."""
    return BandPowerAnalyzer(sample_rate, channels, config)


def analyze_filter(
    snapshot: EngineSnapshot, frequencies_hz: NDArray[np.float64],
) -> FilterAnalysis:
    """Return target response and section roots for the supplied revision and frequency grid."""
    rate = snapshot.sample_rate
    if (type(rate) is not int or rate <= 0 or not isinstance(frequencies_hz, np.ndarray)
            or frequencies_hz.ndim != 1 or frequencies_hz.dtype != np.float64
            or not frequencies_hz.size or not np.isfinite(frequencies_hz).all()
            or frequencies_hz[0] < 0 or frequencies_hz[-1] > rate / 2
            or not (frequencies_hz[1:] > frequencies_hz[:-1]).all()):
        raise DSPValidationError("Filter analysis requires an increasing float64 grid from DC to Nyquist.")
    design = snapshot.target_design
    counts = design.sos_counts or (1,) * len(design.section_names)
    fir_taps = design.fir_taps or (None,) * len(design.section_names)
    omega = 2 * np.pi * frequencies_hz / rate
    z = np.exp(-1j * omega)
    sections = []
    offset = 0
    for name, count, taps in zip(design.section_names, counts, fir_taps):
        response = np.ones_like(z)
        phase = np.zeros_like(omega)
        group_delay = np.zeros_like(omega)
        zeros, poles = [], []
        for coefficients in design.sos[offset:offset + count]:
            b, a = coefficients[:3], coefficients[3:]
            numerator = b[0] + z * (b[1] + z * b[2])
            denominator = a[0] + z * (a[1] + z * a[2])
            component = numerator / denominator
            response *= component
            phase += np.unwrap(np.angle(component))
            group_delay += _polynomial_delay(b, z, numerator) - _polynomial_delay(a, z, denominator)
            zeros.extend(np.roots(b))
            poles.extend(np.roots(a))
        offset += count
        if taps is not None:
            delay = (len(taps) - 1) // 2
            _, response = signal.freqz(taps, worN=omega)
            # The zero-phase response is real, with a π phase change at each sign change.
            zero_phase = (response * np.exp(1j * omega * delay)).real
            phase = np.where(zero_phase < 0, np.pi, 0) - omega * delay
            group_delay.fill(delay)
            zeros.extend(np.roots(taps))
        sections.append(SectionAnalysis(
            name, response, _magnitude_db(response), phase,
            np.asarray(zeros, dtype=np.complex128), np.asarray(poles, dtype=np.complex128),
            group_delay * (1000 / rate),
        ))
    eq = np.ones_like(z)
    eq_phase = np.zeros_like(omega)
    eq_delay = np.zeros_like(omega)
    for section in sections:
        eq *= section.response
        eq_phase += section.phase_rad
        eq_delay += section.group_delay_ms
    target = snapshot.target_settings
    master = 10 ** (target.master_gain_db / 20)
    effective = np.full_like(eq, master) if target.bypass else eq * master
    effective_phase = np.zeros_like(eq_phase) if target.bypass else eq_phase.copy()
    effective_delay = np.zeros_like(eq_delay) if target.bypass else eq_delay.copy()
    return FilterAnalysis(
        snapshot.revision, frequencies_hz.copy(), tuple(sections), eq, _magnitude_db(eq),
        eq_phase, effective, _magnitude_db(effective), effective_phase, eq_delay, effective_delay,
    )


def _polynomial_delay(coefficients, z, response):
    numerator = z * (coefficients[1] + 2 * z * coefficients[2])
    return np.divide(numerator, response, out=np.zeros_like(z),
                     where=np.abs(response) > 1e-12).real


def _magnitude_db(response: NDArray[np.complex128]) -> NDArray[np.float64]:
    if not np.isfinite(response).all():
        raise DSPProcessingError("Filter evaluation produced a nonfinite response.")
    return 20 * np.log10(np.maximum(np.abs(response), 1e-6))


def measure_levels(samples: NDArray[np.float64]) -> LevelResult:
    """Return per-channel peak and RMS in linear units and dBFS, plus clipping flags."""
    if (not isinstance(samples, np.ndarray) or samples.ndim != 2 or not len(samples)
            or samples.shape[1] not in (1, 2) or samples.dtype != np.float64):
        raise DSPValidationError("Level measurement requires nonempty float64 mono or stereo audio.")
    # Export can pass an entire disk-backed render. Bound temporary memory per chunk.
    chunk_size = 65536
    peak = np.zeros(samples.shape[1])
    for start in range(0, len(samples), chunk_size):
        chunk = samples[start:start + chunk_size]
        if not np.isfinite(chunk).all():
            raise DSPValidationError("Level measurement requires finite samples.")
        np.maximum(peak, np.max(np.abs(chunk), axis=0), out=peak)

    scale = np.where(peak > 0, peak, 1)
    sums = np.zeros_like(peak)
    for start in range(0, len(samples), chunk_size):
        normalized = samples[start:start + chunk_size] / scale
        sums += np.sum(np.square(normalized), axis=0)
    rms = peak * np.sqrt(sums / len(samples))
    floor = 1e-6
    return LevelResult(peak, rms, 20 * np.log10(np.maximum(peak, floor)),
                       20 * np.log10(np.maximum(rms, floor)), peak > 1.0)
