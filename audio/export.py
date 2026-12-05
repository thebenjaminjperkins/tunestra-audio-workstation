"""Render with an independent engine, measure the entire result, then publish a WAV."""
from dataclasses import dataclass
from mmap import ACCESS_READ, mmap
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

import numpy as np

from audio.sources import FileSource, SourceInfo
from audio.streams import BLOCK_FRAMES
from contracts import EqualizerSettings


@dataclass(frozen=True)
class ExportRequest:
    source: SourceInfo
    destination: Path
    settings: EqualizerSettings


@dataclass(frozen=True)
class ExportResult:
    request: ExportRequest
    clipping: bool = False
    error: str = ""


class ExportJob:
    def __init__(self, backend, request, publish):
        self.cancelled = Event()
        self.thread = Thread(target=self._run, args=(backend, request, publish), name="DSP export")
        self.thread.start()

    def _check_cancelled(self):
        if self.cancelled.is_set():
            raise InterruptedError("Export cancelled.")

    def _run(self, backend, request, publish):
        try:
            clipping = self._render(backend, request)
            result = ExportResult(request, clipping=clipping)
        except Exception as exc:
            result = ExportResult(request, error=str(exc))
        publish(result)

    def _render(self, backend, request):
        import soundfile as sf

        info = request.source
        destination = request.destination.resolve()
        if destination == info.path or (destination.exists() and destination.samefile(info.path)):
            raise ValueError("Choose an export destination different from the source file.")
        source = FileSource(info.path)
        try:
            if source.info != info:
                raise ValueError("The source format or duration changed. Reload it before exporting.")
            engine = backend.create_engine(info.sample_rate, info.channels, request.settings)
            engine.reset()
            with TemporaryDirectory(prefix=".dsp-export-", dir=destination.parent) as folder:
                staged = Path(folder)
                raw = staged / "render.f64"
                with raw.open("wb") as handle:
                    remaining = info.frames
                    while remaining:
                        self._check_cancelled()
                        dry = source.read(min(remaining, BLOCK_FRAMES))
                        if not len(dry):
                            raise OSError("Source ended before the expected frame count.")
                        engine.process_block(dry).tofile(handle)
                        remaining -= len(dry)

                # A read-only ndarray over the full disk-backed render, measured in one DSP call.
                with raw.open("rb") as handle:
                    with mmap(handle.fileno(), 0, access=ACCESS_READ) as mapping:
                        samples = np.ndarray((info.frames, info.channels), dtype=np.float64,
                                             buffer=mapping)
                        try:
                            self._check_cancelled()
                            levels = backend.measure_levels(samples)
                            if levels.over_full_scale.any():
                                return True
                            wav = staged / "render.wav"
                            with sf.SoundFile(wav, mode="w", samplerate=info.sample_rate,
                                              channels=info.channels, format="WAV",
                                              subtype="PCM_24") as output:
                                for offset in range(0, len(samples), BLOCK_FRAMES):
                                    self._check_cancelled()
                                    output.write(samples[offset:offset + BLOCK_FRAMES])
                        finally:
                            del samples
                self._check_cancelled()
                wav.replace(destination)
        finally:
            source.close()
        return False
