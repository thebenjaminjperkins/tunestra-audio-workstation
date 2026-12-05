"""PortAudio microphone enumeration and bounded live capture."""
from collections import deque
from time import monotonic

import numpy as np

from audio.sources import SourceInfo
from audio.streams import BLOCK_FRAMES
from dsp_adapter import audio_block


def list_inputs():
    import sounddevice as sd

    devices = [
        (index, f"{device['name']} · {sd.query_hostapis(device['hostapi'])['name']}")
        for index, device in enumerate(sd.query_devices())
        if device["max_input_channels"] > 0
    ]
    default = sd.default.device[0]
    return tuple(sorted(devices, key=lambda item: item[0] != default))


class MicrophoneSource:
    def __init__(self, device):
        import sounddevice as sd

        details = sd.query_devices(device, "input")
        rate = round(details["default_samplerate"])
        error = None
        for channels in range(1, min(2, details["max_input_channels"]) + 1):
            try:
                sd.check_input_settings(device=device, channels=channels, dtype="float32", samplerate=rate)
            except (ValueError, sd.PortAudioError) as exc:
                error = exc
            else:
                break
        else:
            raise OSError(f"Microphone cannot capture at {rate:,} Hz. {error}")
        self.info = SourceInfo(None, rate, channels, None, details["name"])
        self._device = device
        self._stream = None
        self._buffer = deque()
        self._overrun = False
        self._last_capture = 0.0

    def start(self):
        import sounddevice as sd

        def callback(samples, _frames, _timing, status):
            if status.input_overflow or len(self._buffer) >= 12:
                self._overrun = True
                raise sd.CallbackAbort
            self._buffer.append(samples.copy())

        self._last_capture = monotonic()
        self._overrun = False
        self._stream = sd.InputStream(device=self._device, channels=self.info.channels,
                                      dtype="float32", samplerate=self.info.sample_rate,
                                      blocksize=BLOCK_FRAMES, callback=callback)
        self._stream.start()

    def read(self, _frames):
        if self._overrun:
            raise OSError("Microphone capture overran. Start Capture to retry.")
        if not self._stream.active:
            raise OSError("Microphone capture stopped. Check the input device and retry.")
        try:
            samples = self._buffer.popleft()
        except IndexError:
            if monotonic() - self._last_capture >= 3:
                raise OSError("No samples arrived from the microphone. Check the input device and retry.")
            return np.empty((0, self.info.channels), dtype=np.float64)
        self._last_capture = monotonic()
        samples = audio_block(samples.astype(np.float64), self.info.channels)
        samples.setflags(write=False)
        return samples

    def stop(self):
        stream, self._stream = self._stream, None
        try:
            if stream is not None:
                stream.close()
        finally:
            self._buffer.clear()

    def close(self):
        self.stop()
