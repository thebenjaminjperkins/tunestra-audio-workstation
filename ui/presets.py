"""Persistent, named band configurations for repeatable listening comparisons."""
from dataclasses import asdict
import json

from PySide6.QtCore import QSettings

from contracts import BandSettings, DSPValidationError, validate_bands

BUILT_IN_PRESETS = {
    "Flat": None,
    "Vocal Clarity": (
        BandSettings(-2, 180, None, "low_shelf"),
        BandSettings(-2, 350, 1),
        BandSettings(2.5, 2700, 1),
    ),
    "60 Hz Notch": (BandSettings(0, 60, 12, "notch"),),
}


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
