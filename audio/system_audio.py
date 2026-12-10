# AI-generated system audio backend.
"""System-audio backend selection and Linux PipeWire routing."""

from collections import deque
from dataclasses import dataclass
import json
from shutil import which
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

import numpy as np

from audio.sources import SourceInfo
from audio.streams import BLOCK_FRAMES
from dsp_adapter import audio_block

CAPTURE_LABEL = "DSP Equalizer Capture"
CAPTURE_PREFIX = "dsp_equalizer_capture_"
RATE = 48_000
CHANNELS = 2
LATENCY_MS = 30
BUFFER_BLOCKS = 12
IO_TIMEOUT = 4


def system_audio_backend():
    if sys.platform == "win32":
        from audio.windows_audio import WasapiSystemAudio

        return WasapiSystemAudio()
    return PipeWireSystemAudio()


def _pactl(*args):
    try:
        return subprocess.run(
            ["pactl", *args], capture_output=True, text=True, check=True, timeout=2,
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip()
        raise OSError(f"PipeWire audio service rejected the request. {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError("The PipeWire audio service did not respond.") from exc


def _command(direction, target, group):
    properties = {
        "application.name": "DSP Equalizer",
        "media.name": CAPTURE_LABEL if direction == "record" else "DSP Equalizer Output",
        "node.dont-fallback": True,
        "node.dont-move": True,
        "node.dont-reconnect": True,
        "node.link-group": group,
    }
    if direction == "record":
        properties["stream.capture.sink"] = True
    return [
        "pw-cat", f"--{direction}", "--raw", "--format=f32", f"--rate={RATE}",
        f"--channels={CHANNELS}", "--channel-map=Stereo", f"--latency={LATENCY_MS}ms",
        f"--target={target}", "--properties", json.dumps(properties), "-",
    ]


def _terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@dataclass(frozen=True)
class PlaybackInput:
    index: int
    sink: int
    identity: tuple
    app: str
    name: str


def _playback_inputs():
    for item in json.loads(_pactl("--format=json", "list", "sink-inputs")):
        props = item.get("properties") or {}
        name = props.get("application.name") or props.get("application.process.binary")
        if (name == "DSP Equalizer" or props.get("media.name") == "DSP Equalizer Output"
                or props.get("node.link-group", "").startswith(CAPTURE_PREFIX)):
            continue
        client = item.get("client")
        app = (props.get("application.id") or props.get("application.process.binary")
               or name or f"client:{client}")
        identity = (client, props.get("object.serial"), app)
        yield PlaybackInput(item["index"], item["sink"], identity, app,
                            name or props.get("media.name") or f"Audio stream {item['index']}")


def _sink_names():
    return {sink["index"]: sink["name"] for sink in json.loads(_pactl("--format=json", "list", "sinks"))}


class PipeWireSystemAudio:
    """Create a temporary capture sink for selected playback applications."""

    @staticmethod
    def unavailable_reason():
        if not sys.platform.startswith("linux"):
            return "System audio requires Windows WASAPI or Linux with PipeWire."
        if not (which("pactl") and which("pw-cat")):
            return "Install pactl and pw-cat to enable PipeWire system audio."
        return ""

    def open(self):
        reason = self.unavailable_reason()
        if reason:
            raise OSError(reason)
        info = json.loads(_pactl("--format=json", "info"))
        if "PipeWire" not in info.get("server_name", ""):
            raise OSError("System audio requires a running PipeWire PulseAudio service.")
        sinks = json.loads(_pactl("--format=json", "list", "sinks"))
        outputs = tuple(
            (sink["name"], sink.get("description") or sink["name"])
            for sink in sinks
            if not sink["name"].startswith(CAPTURE_PREFIX)
            and sink.get("properties", {}).get("node.name") != "auto_null"
            and sink["name"] != "auto_null"
        )
        if not outputs:
            raise OSError("Connect an output device before selecting System audio.")
        preferred = info.get("default_sink_name")
        output_names = {name for name, _ in outputs}
        default = preferred if preferred in output_names else outputs[0][0]
        target = CAPTURE_PREFIX + uuid4().hex
        properties = f"device.description='{CAPTURE_LABEL}' priority.session=0"
        module = int(_pactl(
            "load-module", "module-null-sink", f"sink_name={target}",
            f'sink_properties="{properties}"',
            f"rate={RATE}", f"channels={CHANNELS}", "channel_map=front-left,front-right",
        ))
        return LiveCapture(target, module, outputs, default)


class LiveCapture:
    inputs = ()
    input_device = None

    def __init__(self, target, module, outputs, default):
        self.info = SourceInfo(None, RATE, CHANNELS, None, CAPTURE_LABEL)
        self.target = target
        self.module = module
        self.outputs = outputs
        self.default_output = default
        self._buffer = deque()
        self._process = None
        self._thread = None
        self._stopped = Event()
        self._error = ""
        self._last_capture = 0.0
        self._moved_inputs = {}
        self._previous_app_output = None
        self._route_stop = Event()
        self._route_thread = None

    @staticmethod
    def applications():
        apps = {}
        for stream in _playback_inputs():
            apps.setdefault(stream.app, stream.name)
        return tuple(sorted(apps.items(), key=lambda entry: entry[1].casefold()))

    def connect_app(self, app):
        self.disconnect_app()
        try:
            if not self._route_inputs(app):
                raise OSError("That app has no audio stream. Start playback in it and refresh the list.")
        except Exception:
            self.disconnect_app()
            raise
        self._route_stop.clear()
        self._route_thread = Thread(target=self._follow_app, args=(app,), name="PipeWire app routing")
        self._route_thread.start()

    def _route_inputs(self, app):
        sinks = _sink_names()
        if self.target not in sinks.values():
            raise OSError("The capture output disappeared. Reselect System audio.")
        streams = tuple(stream for stream in _playback_inputs() if stream.app == app)
        identities = {stream.index: stream.identity for stream in streams}
        self._moved_inputs = {index: record for index, record in self._moved_inputs.items()
                              if identities.get(index) == record[0]}
        for stream in streams:
            if stream.index in self._moved_inputs:
                continue
            previous = sinks.get(stream.sink)
            if previous and previous.startswith(CAPTURE_PREFIX) and previous != self.target:
                continue
            if previous != self.target:
                _pactl("move-sink-input", str(stream.index), self.target)
            if previous and previous != self.target and self._previous_app_output is None:
                self._previous_app_output = previous
            restore_to = previous if previous != self.target else self._previous_app_output
            self._moved_inputs[stream.index] = (stream.identity, restore_to)
        return any(stream.index in self._moved_inputs for stream in streams)

    def _follow_app(self, app):
        while not self._route_stop.wait(1.0):
            try:
                self._route_inputs(app)
            except OSError:
                # Applications can replace streams between listing and moving. Retry on the next poll.
                continue

    def disconnect_app(self):
        if self._route_thread is not None:
            self._route_stop.set()
            self._route_thread.join()
            self._route_thread = None
        if not self._moved_inputs:
            self._previous_app_output = None
            return
        sinks = _sink_names()
        available = {name for name in sinks.values() if not name.startswith(CAPTURE_PREFIX)}
        fallback = self.default_output if self.default_output in available else None
        if fallback is None:
            fallback = next(iter(sorted(available)), None)
        current = {stream.index: stream for stream in _playback_inputs()}
        errors = []
        for index, (identity, previous) in tuple(self._moved_inputs.items()):
            stream = current.get(index)
            if stream and stream.identity == identity and sinks.get(stream.sink) == self.target:
                output = previous if previous in available else fallback
                if output is None:
                    errors.append("No playback output is available.")
                    continue
                try:
                    _pactl("move-sink-input", str(index), output)
                except OSError as exc:
                    errors.append(str(exc))
                    continue
            del self._moved_inputs[index]
        if errors:
            raise OSError(f"Could not restore every app stream. {errors[0]}")
        self._previous_app_output = None

    def start(self):
        self._error = ""
        self._last_capture = monotonic()
        self._stopped.clear()
        self._process = subprocess.Popen(
            _command("record", self.target, self.target), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self._thread = Thread(target=self._read_capture, name="PipeWire capture")
        self._thread.start()

    def _read_capture(self):
        try:
            stream = self._process.stdout
            size = BLOCK_FRAMES * CHANNELS * np.dtype("=f4").itemsize
            while not self._stopped.is_set():
                data = stream.read(size)
                if len(data) != size:
                    raise OSError("PipeWire capture ended. Reselect System audio and try again.")
                if len(self._buffer) >= BUFFER_BLOCKS:
                    raise OSError("System audio capture overran. Press Play to restart.")
                samples = np.frombuffer(data, dtype="=f4").astype(np.float64).reshape(-1, CHANNELS)
                audio_block(samples, CHANNELS)
                samples.setflags(write=False)
                self._last_capture = monotonic()
                self._buffer.append(samples)
        except Exception as exc:
            if not self._stopped.is_set():
                self._error = str(exc)

    def read(self, frames):
        if self._error:
            raise OSError(self._error)
        try:
            return self._buffer.popleft()
        except IndexError:
            if monotonic() - self._last_capture >= IO_TIMEOUT:
                raise OSError(f"No live audio arrived. Route a playing app to {CAPTURE_LABEL}.")
            return np.empty((0, CHANNELS), dtype=np.float64)

    def open_output(self, device, pipe):
        if device == self.target or device not in {name for name, _ in self.outputs}:
            raise OSError("Choose a playback device separate from the system capture sink.")
        return PipeWireOutput(device, self.target, pipe)

    def stop(self):
        process = self._process
        if process is not None:
            self._stopped.set()
            _terminate(process)
            self._thread.join()
            process.stdout.close()
            self._process = self._thread = None
        self._buffer.clear()

    def close(self):
        try:
            self.stop()
        finally:
            try:
                self.disconnect_app()
            finally:
                if self.module is not None:
                    _pactl("unload-module", str(self.module))
                    self.module = None


class PipeWireOutput:
    """Feed the existing bounded output pipe from a dedicated PipeWire writer."""

    def __init__(self, device, group, pipe):
        self._command = _command("playback", device, group)
        self._pipe = pipe
        self._process = None
        self._thread = None
        self._stopped = Event()
        self._last_write = 0.0
        self.error = ""

    @property
    def active(self):
        return (self._process is not None and self._process.poll() is None and not self.error
                and monotonic() - self._last_write < IO_TIMEOUT)

    def start(self):
        self._process = subprocess.Popen(
            self._command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._last_write = monotonic()
        self._thread = Thread(target=self._write, name="PipeWire output")
        self._thread.start()

    def _write(self):
        try:
            stream = self._process.stdin
            samples = np.empty((BLOCK_FRAMES, CHANNELS), dtype="=f4")
            next_buffer = monotonic()
            while not self._stopped.is_set():
                if not self._pipe.queue:
                    self._stopped.wait(0.002)
                    continue
                now = monotonic()
                next_buffer = max(next_buffer, now + LATENCY_MS / 1000)
                self._pipe.fill(samples, BLOCK_FRAMES, next_buffer - now, False)
                stream.write(samples.tobytes())
                stream.flush()
                next_buffer += BLOCK_FRAMES / RATE
                self._last_write = monotonic()
        except OSError as exc:
            if not self._stopped.is_set():
                self.error = f"PipeWire playback stopped. {exc}"

    def abort(self):
        self.close()

    def close(self):
        process = self._process
        if process is not None:
            self._stopped.set()
            _terminate(process)
            self._thread.join()
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            self._process = self._thread = None
