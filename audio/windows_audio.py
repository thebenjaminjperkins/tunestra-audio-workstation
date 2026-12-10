"""WASAPI endpoint loopback and optional monitoring through a separate endpoint."""

from collections import deque
import sys

import numpy as np

from audio.sources import SourceInfo
from audio.streams import BLOCK_FRAMES
from dsp_adapter import audio_block


BUFFER_BLOCKS = 12
LOOPBACK_SUFFIX = " [Loopback]"


class WasapiSystemAudio:
    @staticmethod
    def unavailable_reason():
        try:
            import pyaudiowpatch
            if sys.getwindowsversion().build >= 20348:
                import capture_system_or_process_audio
                import pycaw.pycaw
        except ImportError:
            return "Install requirements.txt to enable Windows system audio."
        return ""

    @staticmethod
    def open(device=None):
        if device is None and sys.getwindowsversion().build >= 20348:
            from audio.windows_app_audio import WindowsAppCapture

            return WindowsAppCapture()

        import pyaudiowpatch as pa

        audio = pa.PyAudio()
        try:
            return WasapiCapture(pa, audio, device)
        except Exception:
            audio.terminate()
            raise


class WasapiCapture:
    default_output = None

    def __init__(self, pa, audio, device):
        self._pa = pa
        self._audio = audio
        self._stream = None
        self._buffer = deque()
        self._error = ""

        loopbacks = tuple(entry for entry in audio.get_loopback_device_info_generator()
                          if entry["maxInputChannels"] > 0)
        if not loopbacks:
            raise OSError("No Windows playback device supports WASAPI loopback.")
        wasapi = audio.get_host_api_info_by_type(pa.paWASAPI)
        render_devices = tuple(entry for entry in audio.get_device_info_generator_by_host_api(
            host_api_type=pa.paWASAPI) if entry["maxOutputChannels"] > 0 and not entry["isLoopbackDevice"])
        default_name = next((entry["name"] for entry in render_devices
                             if entry["index"] == wasapi["defaultOutputDevice"]), None)
        if device is None:
            capture = next((entry for entry in loopbacks
                            if entry["name"].removesuffix(LOOPBACK_SUFFIX) == default_name), loopbacks[0])
        else:
            capture = next((entry for entry in loopbacks if entry["index"] == device), None)
            if capture is None:
                raise OSError("Choose an available Windows capture device.")

        self.input_device = capture["index"]
        self.inputs = tuple((entry["index"], entry["name"].removesuffix(LOOPBACK_SUFFIX))
                            for entry in loopbacks)
        name = capture["name"].removesuffix(LOOPBACK_SUFFIX)
        # PortAudio exposes the pairing by name. Exclude every matching render endpoint.
        known_pairs = {entry["name"].removesuffix(LOOPBACK_SUFFIX) for entry in loopbacks
                       if entry["name"].endswith(LOOPBACK_SUFFIX)}
        self.outputs = ((None, "Analysis only"),)
        if capture["name"].endswith(LOOPBACK_SUFFIX) and any(entry["name"] == name for entry in render_devices):
            self.outputs += tuple((entry["index"], entry["name"]) for entry in render_devices
                                  if entry["name"] != name and entry["name"] in known_pairs)
        self._channels = capture["maxInputChannels"]
        rate = round(capture["defaultSampleRate"])
        self.info = SourceInfo(None, rate, min(2, self._channels), None, name)

    def start(self):
        self._error = ""
        self._stream = self._audio.open(
            input=True, input_device_index=self.input_device, channels=self._channels,
            rate=self.info.sample_rate, format=self._pa.paFloat32, frames_per_buffer=BLOCK_FRAMES,
            stream_callback=self._receive,
        )

    def _receive(self, data, frames, timing, status):
        if status & self._pa.paInputOverflow or len(self._buffer) >= BUFFER_BLOCKS:
            self._error = "Windows system audio capture overran. Start capture again to retry."
            return None, self._pa.paAbort
        if data:
            self._buffer.append(data)
        return None, self._pa.paContinue

    def read(self, frames):
        if self._error:
            raise OSError(self._error)
        try:
            data = self._buffer.popleft()
        except IndexError:
            if not self._stream.is_active():
                raise OSError("Windows system audio capture stopped. Check the capture device and retry.")
            return np.empty((0, self.info.channels), dtype=np.float64)
        native = np.frombuffer(data, dtype=np.float32).reshape(-1, self._channels)
        samples = np.ascontiguousarray(native[:, :self.info.channels], dtype=np.float64)
        audio_block(samples, self.info.channels)
        samples.setflags(write=False)
        return samples

    def open_output(self, device, pipe):
        if device is None or device not in dict(self.outputs):
            raise OSError("Choose a different playback device for monitoring Windows system audio.")
        return WasapiOutput(self._pa, self._audio, self.info, device, pipe)

    def stop(self):
        stream, self._stream = self._stream, None
        try:
            if stream is not None:
                stream.close()
        finally:
            self._buffer.clear()

    def close(self):
        try:
            self.stop()
        finally:
            self._audio.terminate()


class WasapiOutput:
    def __init__(self, pa, audio, info, device, pipe):
        self._pa = pa
        self._channels = info.channels
        self._pipe = pipe
        self._stream = audio.open(
            output=True, output_device_index=device, channels=info.channels, rate=info.sample_rate,
            format=pa.paFloat32, frames_per_buffer=BLOCK_FRAMES, start=False, stream_callback=self._send,
        )

    def _send(self, data, frames, timing, status):
        samples = np.empty((frames, self._channels), dtype=np.float32)
        delay = timing["output_buffer_dac_time"] - timing["current_time"]
        self._pipe.fill(samples, frames, delay, False, allow_silence=True)
        return samples.tobytes(), self._pa.paContinue

    @property
    def active(self):
        return self._stream is not None and self._stream.is_active()

    def start(self):
        self._stream.start_stream()

    def abort(self):
        self.close()

    def close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()
