"""Process loopback and temporary mixer control for Windows A/B listening."""

from collections import Counter
from contextlib import contextmanager
from math import isclose
from pathlib import Path
from threading import Event, Thread
from time import monotonic
import os
import subprocess
import sys

import numpy as np

from audio.sources import SourceInfo
from audio.streams import BLOCK_FRAMES, open_output
from dsp_adapter import audio_block


DIRECT_GAIN = 0.0001
RATE = 48_000
CHANNELS = 2


class _MixerRestoreError(OSError):
    pass


@contextmanager
def _com_apartment():
    import comtypes

    comtypes.CoInitialize()
    try:
        yield
    finally:
        comtypes.CoUninitialize()


def _sessions():
    from pycaw.constants import AudioSessionState, DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioSession, AudioUtilities, IAudioSessionControl2

    devices = AudioUtilities.GetAllDevices(EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)
    for device in devices:
        if device is None:
            continue
        manager = device.AudioSessionManager
        sessions = manager.GetSessionEnumerator()
        for index in range(sessions.GetCount()):
            control = sessions.GetSession(index)
            if control is not None:
                session = AudioSession(control.QueryInterface(IAudioSessionControl2))
                if session.State == AudioSessionState.Active and session.ProcessId:
                    yield session


def _playing_apps():
    import psutil

    current = psutil.Process()
    excluded = {current.pid, *(parent.pid for parent in current.parents())}
    apps = {}
    with _com_apartment():
        for session in _sessions():
            try:
                process = session.Process
                if process is None or process.pid in excluded:
                    continue
                executable = process.exe().casefold()
                parent = process.parent()
                while parent is not None and parent.pid not in excluded and parent.exe().casefold() == executable:
                    process = parent
                    parent = process.parent()
                name = process.name()
                apps[process.pid] = (name.removesuffix(".exe"), process.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    return apps


class WindowsAppCapture:
    inputs = ()
    input_device = None
    requires_app = True

    def __init__(self):
        import capture_system_or_process_audio as capture_api
        import sounddevice as sd

        self._capture_api = capture_api
        self._stream = None
        self._guard = None
        self._app = None
        self._buffer = bytearray(BLOCK_FRAMES * CHANNELS * np.dtype(np.float32).itemsize)
        self._settle_until = 0.0
        self.info = SourceInfo(None, RATE, CHANNELS, None, "Windows system audio")
        host = next((host for host in sd.query_hostapis() if host["name"] == "Windows WASAPI"), None)
        if host is None:
            raise OSError("Windows WASAPI playback is unavailable.")
        devices = sd.query_devices()
        self.outputs = tuple((index, devices[index]["name"]) for index in host["devices"]
                             if devices[index]["max_output_channels"])
        if not self.outputs:
            raise OSError("Connect a Windows playback device before selecting System audio.")
        preferred = host["default_output_device"]
        self.default_output = preferred if preferred in dict(self.outputs) else self.outputs[0][0]

    def applications(self):
        apps = _playing_apps()
        counts = Counter(name for name, _ in apps.values())
        return tuple(sorted(((pid, name if counts[name] == 1 else f"{name} ({pid})")
                            for pid, (name, _) in apps.items()), key=lambda pair: pair[1].casefold()))

    def connect_app(self, pid):
        app = _playing_apps().get(pid)
        if app is None:
            raise OSError("The selected app has no active audio session. Start playback and refresh the list.")
        self._app = (pid, app[1])

    def disconnect_app(self):
        self._app = None

    def start(self):
        if self._app is None:
            raise OSError("Select a playing app and click Connect and Play.")
        pid, created = self._app
        self._guard = _start_mixer_guard(pid, created)
        api = self._capture_api
        try:
            target = api.process(pid, scope="tree")
            converter = api.OutputConverter(rate=RATE, channels=CHANNELS, sample_format="f32")
            self._stream = api.capture(target, output_converter=converter, silence_on_idle=True)
            self._settle_until = monotonic() + 0.12
        except Exception:
            self.stop()
            raise

    def read(self, frames):
        if self._guard.poll() is not None:
            raise OSError("The selected app or its mixer level changed. Refresh and reconnect to continue.")
        result = self._stream.read_into(self._buffer, frames, timeout_ms=0)
        if result.failure is not None:
            raise OSError(f"Windows process audio capture stopped. {result.failure}")
        count = result.frames if monotonic() >= self._settle_until else 0
        pcm = np.frombuffer(self._buffer, dtype=np.float32, count=count * CHANNELS).reshape(-1, CHANNELS)
        samples = pcm.astype(np.float64) / DIRECT_GAIN
        if count:
            audio_block(samples, CHANNELS)
            # Never send a potentially unattenuated packet through gain compensation.
            if np.max(np.abs(samples)) > 1.01:
                raise OSError("Windows audio arrived above the expected level. Reconnect the selected app.")
            samples.setflags(write=False)
        return samples

    def open_output(self, device, pipe):
        import sounddevice as sd

        return open_output(self.info, device, pipe, extra_settings=sd.WasapiSettings(auto_convert=True),
                           allow_silence=True)

    def stop(self):
        stream, self._stream = self._stream, None
        guard, self._guard = self._guard, None
        try:
            if stream is not None:
                stream.stop("abort")
        finally:
            if guard is not None:
                _stop_mixer_guard(guard)

    close = stop


def _start_mixer_guard(pid, created):
    guard = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "audio.windows_app_audio", str(pid), str(created)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        bufsize=0, cwd=Path(__file__).resolve().parents[1], creationflags=subprocess.CREATE_NO_WINDOW,
    )
    reply = []
    reader = Thread(target=lambda: reply.append(guard.stdout.readline().decode(errors="replace").strip()),
                    daemon=True)
    reader.start()
    reader.join(4)
    if reply == ["ready"]:
        return guard
    _stop_mixer_guard(guard)
    raise OSError(reply[0] if reply and reply[0] else "Windows did not prepare the app's mixer session.")


def _stop_mixer_guard(guard):
    guard.stdin.close()
    try:
        status = guard.wait(timeout=3)
    except subprocess.TimeoutExpired as exc:
        raise OSError("Windows did not confirm that the app's mixer level was restored.") from exc
    finally:
        guard.stdout.close()
    if status == 2:
        raise _MixerRestoreError("Could not restore one or more Windows mixer sessions.")


def _guard_mixer(pid, created):
    """Restore our changes even when the parent process exits without cleanup."""
    import psutil

    parent_closed = Event()

    def wait_for_parent():
        try:
            sys.stdin.read(1)
        finally:
            parent_closed.set()

    Thread(target=wait_for_parent, daemon=True).start()
    with _com_apartment():
        process = psutil.Process(pid)
        if process.create_time() != created:
            raise OSError("The playing app was replaced. Refresh the app list and try again.")
        mixer = _SessionLevels()
        try:
            if not mixer.update(process):
                raise OSError("Start playback in the selected app and then reconnect.")
            print("ready", flush=True)
            while not parent_closed.wait(0.05) and process.is_running():
                mixer.update(process)
        finally:
            mixer.restore()


class _SessionLevels:
    def __init__(self):
        self._changed = {}
        self._saved = {}

    def update(self, process):
        pids = {process.pid, *(child.pid for child in process.children(recursive=True))}
        sessions = tuple(session for session in _sessions() if session.ProcessId in pids)
        new = []
        for session in sessions:
            instance = session.InstanceIdentifier
            volume = session.SimpleAudioVolume
            level = volume.GetMasterVolume()
            if instance in self._changed:
                _, _, expected = self._changed[instance]
                if not isclose(level, expected, rel_tol=1e-5):
                    raise OSError("The selected app's Windows mixer level changed.")
                continue
            previous = self._saved.get(session.Identifier)
            original = previous if previous is not None and isclose(level, previous * DIRECT_GAIN, rel_tol=1e-5) else level
            new.append((instance, session.Identifier, volume, original))

        for instance, identifier, volume, original in new:
            reduced = original * DIRECT_GAIN
            self._saved[identifier] = original
            self._changed[instance] = (volume, original, reduced)
            volume.SetMasterVolume(reduced, None)
        return bool(sessions)

    def restore(self):
        failures = []
        for volume, original, reduced in self._changed.values():
            try:
                if isclose(volume.GetMasterVolume(), reduced, rel_tol=1e-5):
                    volume.SetMasterVolume(original, None)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise _MixerRestoreError("Could not restore one or more Windows mixer sessions.") from failures[0]


if __name__ == "__main__":
    try:
        _guard_mixer(int(sys.argv[1]), float(sys.argv[2]))
    except _MixerRestoreError as exc:
        print(str(exc), flush=True)
        raise SystemExit(2)
    except Exception as exc:
        print(str(exc), flush=True)
        raise SystemExit(1)
