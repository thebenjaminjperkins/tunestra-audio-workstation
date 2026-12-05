"""Audio source metadata and seekable file decoding."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from dsp_adapter import audio_block


@dataclass(frozen=True)
class SourceInfo:
    path: Path | None
    sample_rate: int
    channels: int
    frames: int | None
    name: str = ""

    @property
    def live(self) -> bool:
        return self.frames is None


class AudioSource(Protocol):
    info: SourceInfo

    def read(self, frames: int) -> np.ndarray: ...
    def close(self) -> None: ...


class FileSource:
    def __init__(self, path):
        import soundfile as sf

        path = Path(path).resolve()
        self.file = sf.SoundFile(path)
        self.info = SourceInfo(path, self.file.samplerate, self.file.channels, self.file.frames)
        if self.info.channels not in (1, 2) or self.info.sample_rate <= 0 or self.info.frames <= 0:
            self.close()
            raise ValueError("Select a nonempty mono or stereo audio file with a valid sample rate.")

    def read(self, frames):
        samples = self.file.read(frames, dtype="float64", always_2d=True)
        if len(samples):
            audio_block(samples, self.info.channels)
            samples.setflags(write=False)
        return samples

    def seek(self, frame):
        self.file.seek(frame)

    def close(self):
        self.file.close()


class TestSignalSource:
    """Repeatable, seekable mono reference at a fixed level and sample rate."""

    NAMES = {"sweep": "Sine sweep", "pink": "Pink noise"}

    def __init__(self, kind):
        name = self.NAMES[kind]
        rate = 48_000
        frames = rate * 16
        if kind == "sweep":
            from scipy.signal import chirp

            time = np.arange(frames) / rate
            signal = chirp(time, 20, frames / rate, 20_000, method="logarithmic")
        else:
            noise = np.random.default_rng(0).standard_normal(frames)
            spectrum = np.fft.rfft(noise)
            spectrum[0] = 0
            spectrum[1:] /= np.sqrt(np.arange(1, len(spectrum)))
            signal = np.fft.irfft(spectrum, n=frames)
        signal *= 0.25 / np.max(np.abs(signal))
        fade = np.linspace(0, 1, rate // 100)
        signal[:len(fade)] *= fade
        signal[-len(fade):] *= fade[::-1]
        self.samples = signal[:, None]
        self.samples.setflags(write=False)
        self.info = SourceInfo(None, rate, 1, frames, name)
        self.position = 0

    def seek(self, frame):
        self.position = frame

    def read(self, frames):
        start = self.position
        self.position = min(start + frames, self.info.frames)
        return self.samples[start:self.position]

    def close(self):
        pass
