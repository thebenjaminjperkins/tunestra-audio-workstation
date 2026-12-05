"""Persistent, named band configurations for repeatable listening comparisons."""
from dataclasses import asdict, dataclass, replace
import json

from PySide6.QtCore import QSettings

from contracts import BandSettings, DSPValidationError, validate_bands

@dataclass(frozen=True)
class FactoryPreset:
    description: str
    bands: tuple[BandSettings, ...]

    def for_sample_rate(self, rate):
        return tuple(replace(band, enabled=False) if band.enabled and band.frequency_hz >= rate / 2 else band
                     for band in self.bands)


# Common listening bands with shelves at the ends and broad bells in between.
_MUSIC_LAYOUT = (
    (80, "low_shelf", None),
    (160, "bell", 1.0),
    (350, "bell", 1.0),
    (1000, "bell", 1.0),
    (2500, "bell", 1.0),
    (5000, "bell", 1.0),
    (10_000, "high_shelf", None),
)


def _music_preset(description, gains):
    return FactoryPreset(description, tuple(
        BandSettings(gain, frequency, q, kind)
        for gain, (frequency, kind, q) in zip(gains, _MUSIC_LAYOUT, strict=True)
    ))


MUSIC_PRESETS = {
    "Flat": _music_preset("Seven neutral bands to build your own EQ.", (0, 0, 0, 0, 0, 0, 0)),
    "Spoken Word": _music_preset("Reduce low rumble and bring speech forward.", (-5, -2, -1.5, 1, 2.5, 0.5, 0)),
    "Bass Booster": _music_preset("Lift deep bass and add some low-end weight.", (4, 2, -0.5, 0, 0, 0, 0)),
    "Bass Reducer": _music_preset("Rein in heavy bass and low-mid buildup.", (-4, -2, -0.5, 0, 0, 0, 0)),
    "Vocal Clarity": _music_preset("Ease low-mid masking and emphasize vocals.", (-1.5, -1, -2, 0.5, 2.5, 1, 0)),
    "Warm": _music_preset("Add body and soften the upper end.", (1.5, 1, 1, 0, -0.5, -1, -2)),
    "Bright": _music_preset("Add definition and treble air.", (0, 0, -1, 0, 1, 1.5, 2.5)),
    "Loudness": _music_preset("Lift bass and treble for quiet listening.", (3, 1.5, 0, -0.5, 0, 1, 2)),
}
UTILITY_PRESETS = {
    "60 Hz Notch": FactoryPreset("Cut a narrow band around 60 Hz mains hum.",
                                (BandSettings(0, 60, 12, "notch"),)),
}
FACTORY_NAMES = frozenset(name.casefold() for name in (*MUSIC_PRESETS, *UTILITY_PRESETS))


class PresetStore:
    def __init__(self, settings=None):
        self.settings = QSettings("DSP Equalizer", "DSP Equalizer") if settings is None else settings

    def named(self):
        raw = self.settings.value("named_presets", "{}")
        try:
            saved = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if not isinstance(saved, dict):
            return {}
        presets = {}
        for name, entries in saved.items():
            try:
                bands = tuple(BandSettings(**entry) for entry in entries)
                # Presets can be opened at another sample rate. Actual Nyquist validation
                # happens in the playback engine when the preset is applied.
                validate_bands(bands, 768_000)
            except (DSPValidationError, TypeError, ValueError):
                continue
            presets[name] = bands
        return presets

    def save(self, name, bands):
        presets = self.named()
        presets[name] = bands
        self.settings.setValue("named_presets", json.dumps({
            title: [asdict(band) for band in entries] for title, entries in presets.items()
        }))
        self.settings.sync()
        return self.settings.status() == QSettings.Status.NoError
