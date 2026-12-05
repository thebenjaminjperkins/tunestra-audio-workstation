"""Shared records. Arrays transferred across owners are treated as immutable."""
from dataclasses import dataclass, replace
from numbers import Real
from typing import Literal, Protocol

import numpy as np
from numpy.typing import NDArray

API_VERSION = "1.0"
MAX_BANDS = 7
BAND_NAMES = ("bass", "mid", "treble")
FILTER_TYPES = {
    "low_shelf": "Low shelf",
    "bell": "Bell",
    "high_shelf": "High shelf",
    "lowpass": "Low-pass",
    "highpass": "High-pass",
    "notch": "Notch",
    "butter_lowpass": "Butterworth low-pass",
    "butter_highpass": "Butterworth high-pass",
    "fir_lowpass": "FIR low-pass",
    "fir_highpass": "FIR high-pass",
}
GAIN_FILTERS = frozenset({"low_shelf", "bell", "high_shelf"})
Q_FILTERS = frozenset({"bell", "lowpass", "highpass", "notch"})


@dataclass(frozen=True)
class BandSettings:
    gain_db: float
    frequency_hz: float
    q: float | None
    kind: str = "bell"
    enabled: bool = True
    order: int = 4
    taps: int = 65
    label: str | None = None


@dataclass(frozen=True)
class EqualizerSettings:
    bass: BandSettings = BandSettings(0.0, 250.0, None)
    mid: BandSettings = BandSettings(0.0, 1000.0, 1.0)
    treble: BandSettings = BandSettings(0.0, 4000.0, None)
    master_gain_db: float = -12.0
    bypass: bool = False
    bands: tuple[BandSettings, ...] | None = None

    def named_bands(self) -> tuple[tuple[str, BandSettings], ...]:
        if self.bands is None:
            kinds = ("low_shelf", "bell", "high_shelf")
            return tuple((name, replace(getattr(self, name), kind=kind, enabled=True, label=name.title()))
                         for name, kind in zip(BAND_NAMES, kinds))
        bands = ((f"Band {number}", band) for number, band in enumerate(self.bands, 1))
        return tuple((name, band if band.label is not None else replace(band, label=name)) for name, band in bands)


@dataclass(frozen=True)
class FilterDesign:
    section_names: tuple[str, ...]
    sos: NDArray[np.float64]
    sos_counts: tuple[int, ...] = ()
    fir_taps: tuple[NDArray[np.float64] | None, ...] = ()
    latency_frames: int = 0


@dataclass(frozen=True)
class EngineSnapshot:
    revision: int
    sample_rate: int
    channels: int
    target_settings: EqualizerSettings
    target_design: FilterDesign
    transition_active: bool


@dataclass(frozen=True)
class SpectrumConfig:
    fft_size: int = 4096
    window: Literal["hann"] = "hann"
    floor_dbfs: float = -120.0


@dataclass(frozen=True)
class SpectrumResult:
    frequencies_hz: NDArray[np.float64]
    magnitude_dbfs: NDArray[np.float64]
    window: str
    fft_size: int
    scaling: Literal["one_sided_peak_amplitude_dbfs"]


@dataclass(frozen=True)
class MusicSpectrumConfig:
    fft_size: int = 8192
    window: Literal["hann"] = "hann"
    bands_per_octave: int = 12
    smoothing_ms: float = 150.0
    floor_db: float = -120.0


@dataclass(frozen=True)
class MusicSpectrumResult:
    frequencies_hz: NDArray[np.float64]
    original_db: NDArray[np.float64]
    output_db: NDArray[np.float64] | None
    master_compensated_db: NDArray[np.float64] | None = None
    scaling: Literal["summed_band_power_db_re_full_scale_sine"] = (
        "summed_band_power_db_re_full_scale_sine"
    )


class MusicSpectrumAnalyzer(Protocol):
    def analyze(
        self, original: NDArray[np.float64], output: NDArray[np.float64] | None,
        start_frame: int, master_gain_db: float | None,
    ) -> MusicSpectrumResult: ...


@dataclass(frozen=True)
class SectionAnalysis:
    name: str
    response: NDArray[np.complex128]
    magnitude_db: NDArray[np.float64]
    phase_rad: NDArray[np.float64]
    zeros: NDArray[np.complex128]
    poles: NDArray[np.complex128]
    group_delay_ms: NDArray[np.float64] | None = None


@dataclass(frozen=True)
class FilterAnalysis:
    revision: int
    frequencies_hz: NDArray[np.float64]
    sections: tuple[SectionAnalysis, ...]
    eq_response: NDArray[np.complex128]
    eq_magnitude_db: NDArray[np.float64]
    eq_phase_rad: NDArray[np.float64]
    effective_response: NDArray[np.complex128]
    effective_magnitude_db: NDArray[np.float64]
    effective_phase_rad: NDArray[np.float64]
    eq_group_delay_ms: NDArray[np.float64] | None = None
    effective_group_delay_ms: NDArray[np.float64] | None = None


@dataclass(frozen=True)
class LevelResult:
    peak: NDArray[np.float64]
    rms: NDArray[np.float64]
    peak_dbfs: NDArray[np.float64]
    rms_dbfs: NDArray[np.float64]
    over_full_scale: NDArray[np.bool_]


class DSPNotImplementedError(NotImplementedError):
    pass


class DSPValidationError(ValueError):
    pass


class DSPProcessingError(RuntimeError):
    pass


def validate_bands(bands: tuple[BandSettings, ...], sample_rate: int) -> None:
    if not isinstance(bands, tuple) or len(bands) > MAX_BANDS:
        raise DSPValidationError(f"Choose up to {MAX_BANDS} bands.")
    for number, band in enumerate(bands, 1):
        prefix = f"Band {number}"
        if (not isinstance(band, BandSettings) or not isinstance(band.kind, str)
                or band.kind not in FILTER_TYPES or type(band.enabled) is not bool):
            raise DSPValidationError(f"{prefix} has invalid filter settings.")
        if band.label is not None and (not isinstance(band.label, str) or not band.label.strip()):
            raise DSPValidationError(f"{prefix} has an invalid label.")
        if (not isinstance(band.frequency_hz, Real) or not 0 < band.frequency_hz
                or (band.enabled and not band.frequency_hz < sample_rate / 2)
                or not np.isfinite(band.frequency_hz)):
            raise DSPValidationError(f"{prefix} frequency must be positive and, when enabled, "
                                     f"below Nyquist ({sample_rate / 2:g} Hz).")
        if band.kind in GAIN_FILTERS and (not isinstance(band.gain_db, Real)
                                         or not -12 <= band.gain_db <= 12):
            raise DSPValidationError(f"{prefix} gain must be between −12 and +12 dB.")
        if band.kind in Q_FILTERS and (not isinstance(band.q, Real) or not 0.25 <= band.q <= 12):
            raise DSPValidationError(f"{prefix} Q must be between 0.25 and 12.")
        if band.kind.startswith("butter_") and (type(band.order) is not int or not 1 <= band.order <= 8):
            raise DSPValidationError(f"{prefix} Butterworth order must be between 1 and 8.")
        if band.kind.startswith("fir_") and (type(band.taps) is not int
                                           or not 15 <= band.taps <= 129 or band.taps % 2 == 0):
            raise DSPValidationError(f"{prefix} FIR tap count must be odd and between 15 and 129.")


class EqualizerEngine(Protocol):
    def configure(self, settings: EqualizerSettings) -> EngineSnapshot: ...
    def process_block(self, samples: NDArray[np.float64]) -> NDArray[np.float64]: ...
    def reset(self) -> None: ...
    def snapshot(self) -> EngineSnapshot: ...


class DSPBackend(Protocol):
    API_VERSION: str

    def capabilities(self) -> frozenset[str]: ...
    def create_engine(
        self, sample_rate: int, channels: int, settings: EqualizerSettings,
    ) -> EqualizerEngine: ...
    def compute_spectrum(
        self, samples: NDArray[np.float64], sample_rate: int, config: SpectrumConfig,
    ) -> SpectrumResult: ...
    def compute_master_compensated_spectrum(
        self, samples: NDArray[np.float64], sample_rate: int, config: SpectrumConfig,
        master_gain_db: float,
    ) -> SpectrumResult: ...
    def create_music_spectrum_analyzer(
        self, sample_rate: int, channels: int, config: MusicSpectrumConfig,
    ) -> MusicSpectrumAnalyzer: ...
    def analyze_filter(
        self, snapshot: EngineSnapshot, frequencies_hz: NDArray[np.float64],
    ) -> FilterAnalysis: ...
    def measure_levels(self, samples: NDArray[np.float64]) -> LevelResult: ...
