"""The playback worker owns decoding, device lifecycle and one serialized EQ engine."""
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

import numpy as np

from audio.analysis import AnalysisWorker
from audio.audition import LevelMatcher
from audio.export import ExportJob, ExportRequest
from audio.microphone import MicrophoneSource, list_inputs
from audio.sources import FileSource, SourceInfo, TestSignalSource
from audio.streams import (
    BLOCK_FRAMES, AudioBlock, Consumed, PlaybackPipe, Stamp, file_queue_blocks, list_devices, open_output,
)
from audio.system_audio import IO_TIMEOUT, system_audio_backend
from contracts import (
    DSPProcessingError, DSPValidationError, EngineSnapshot, EqualizerSettings, MusicSpectrumConfig,
)
from dsp_adapter import Backend, validate_settings


@dataclass(frozen=True)
class State:
    capabilities: frozenset[str] = frozenset()
    info: SourceInfo | None = None
    position: int = 0
    mode: str = "Empty"
    generation: int = 0
    audible_revision: int = 0
    settings: EqualizerSettings = EqualizerSettings()
    snapshot: EngineSnapshot | None = None
    processed: bool = False
    devices: tuple[tuple[int, str], ...] = ()
    device: int | None = None
    device_message: str = ""
    backend_error: str = ""
    message: str = ""
    error: bool = False
    exporting: bool = False
    system_audio_reason: str = ""
    live_outputs: tuple[tuple[str | int | None, str], ...] = ()
    live_device: str | int | None = None
    live_inputs: tuple[tuple[int, str], ...] = ()
    live_input: int | None = None
    live_requires_app: bool = False
    live_apps: tuple[tuple[str | int, str], ...] = ()
    live_app: str | int | None = None
    microphone: bool = False
    input_devices: tuple[tuple[int, str], ...] = ()
    input_device: int | None = None
    monitor: bool = False
    loop: tuple[int, int] | None = None
    audition_original: bool = False
    match_audition: bool = False
    band_edit: int = 0

    @property
    def live(self) -> bool:
        return self.info is not None and self.info.live

    @property
    def system_live(self) -> bool:
        return self.live and not self.microphone

    @property
    def system_loopback(self) -> bool:
        return self.system_live and self.live_input is not None

    @property
    def capture_only(self) -> bool:
        return (self.microphone and not self.monitor
                or self.system_loopback and self.live_device is None)

    @property
    def running(self) -> bool:
        return self.mode in ("Playing", "Buffering")


class Transport:
    def __init__(self, backend=None, *, source_factory=FileSource,
                 stream_factory=open_output, device_provider=list_devices, system_audio=None,
                 prefer_system_audio=False, input_provider=list_inputs, microphone_factory=MicrophoneSource):
        self.backend = backend
        self.source_factory = source_factory
        self.stream_factory = stream_factory
        self.device_provider = device_provider
        self.input_provider = input_provider
        self.microphone_factory = microphone_factory
        self.system_audio = system_audio_backend() if system_audio is None else system_audio
        self.state = State()
        self.commands = SimpleQueue()
        if prefer_system_audio:
            self.commands.put(("system_audio", ()))
        self.export_results = SimpleQueue()
        self.closing = Event()
        self.analysis = None
        self.export_job = None
        self.source = None
        self._last_file = None
        self._live_deadline = 0.0
        self.engine = None
        self.engine_serial = 0
        self.stream = None
        self.pipe = None
        self.decoded = 0
        self.underruns = 0
        self._dry_delay = None
        self._last_audition = None
        self._level_matcher = LevelMatcher()
        self.thread = Thread(target=self._run, name="Playback DSP owner")
        self.thread.start()

    def send(self, command, *args):
        if not self.closing.is_set():
            self.commands.put((command, args))

    def close(self):
        self.closing.set()
        self.commands.put(("", ()))

    def _publish(self, **values):
        self.state = replace(self.state, **values)

    def _run(self):
        try:
            try:
                if self.backend is None:
                    self.backend = Backend.discover()
                    if self.backend.module is None:
                        self._publish(backend_error="Student DSP package is missing. "
                                      "Check that the project includes the student_dsp folder.")
            except Exception as exc:
                self.backend = Backend()
                message = f"Student DSP could not load. {exc}"
                if isinstance(exc, ModuleNotFoundError):
                    message += " Install requirements.txt with the app's Python, then restart."
                self._publish(backend_error=message)
            self.analysis = AnalysisWorker(self.backend)
            caps = self.backend.capabilities
            self._publish(capabilities=caps, processed="eq" in caps,
                          system_audio_reason=self.system_audio.unavailable_reason())
            self._devices()
            while not self.closing.is_set():
                try:
                    command, args = self.commands.get(timeout=0.003 if self.state.running else 0.05)
                except Empty:
                    command = None
                if self.closing.is_set():
                    break
                if command:
                    try:
                        getattr(self, f"_cmd_{command}")(*args)
                    except DSPValidationError as exc:
                        if command in ("settings", "edit_bands", "output_settings"):
                            self._publish(message=str(exc), error=True)
                        else:
                            self._fail(exc)
                    except Exception as exc:
                        self._fail(exc)
                if self.state.running:
                    try:
                        if self.state.mode == "Buffering":
                            self._buffer_live()
                        else:
                            self._tick()
                    except Exception as exc:
                        self._fail(exc)
        finally:
            try:
                self._close_stream()
            finally:
                if self.export_job is not None:
                    self.export_job.cancelled.set()
                try:
                    if self.source is not None:
                        self.source.close()
                finally:
                    if self.analysis is not None:
                        self.analysis.close()
                    if self.export_job is not None:
                        self.export_job.thread.join()

    def _devices(self):
        try:
            devices = self.device_provider()
            message = "" if devices else "No output device found."
            self._publish(devices=devices, device_message=message)
        except Exception as exc:
            self._publish(device_message=f"Output devices unavailable: {exc}")

    def _close_stream(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                if stream.active:
                    stream.abort()
            finally:
                stream.close()

    def _reposition(self, frame, *, reset=True, **values):
        self._close_stream()
        self.pipe = None
        generation = self.state.generation + 1
        self.analysis.invalidate(generation)
        self.decoded = frame
        self._dry_delay = None
        self._last_audition = None
        self._level_matcher.reset()
        self._publish(position=frame, generation=generation, **values)
        if self.source is not None:
            if self.state.live:
                self.source.stop()
            else:
                self.source.seek(frame)
        if self.engine is not None:
            if reset:
                self.engine.reset()
            self._snapshot(self.engine.snapshot(), inspect=True)

    def _snapshot(self, snapshot, *, inspect=False, **values):
        self._publish(snapshot=snapshot, settings=snapshot.target_settings, **values)
        if inspect:
            self.analysis.inspect(self.state.generation, snapshot, self.engine_serial)

    def _fail(self, exc):
        frame = self.pipe.audible if self.pipe is not None else self.state.position
        if self.state.live:
            frame = 0
        mode = "Stopped" if self.source is not None else "Empty"
        # Drop the engine after a processing failure. A later explicit Play recreates it.
        self.engine = None
        try:
            self._reposition(frame, snapshot=None, mode=mode)
            if self.state.system_live:
                self._disconnect_app()
        except Exception as cleanup:
            self._publish(mode=mode, snapshot=None, message=f"{exc} · Cleanup: {cleanup}", error=True)
        else:
            self._publish(message=str(exc), error=True)

    def _create_engine(self, settings=None):
        if self.state.processed:
            info = self.state.info
            engine = self.backend.create_engine(info.sample_rate, info.channels,
                                                settings or self.state.settings)
            engine.reset()
            snapshot = engine.snapshot()
            self.engine = engine
            self.engine_serial += 1
            self._publish(audible_revision=snapshot.revision)
            self._snapshot(snapshot, inspect=True)

    def _cmd_load(self, path):
        # Pause during decoding and keep the previous source if the replacement fails.
        self._cmd_pause()
        try:
            replacement = self.source_factory(path)
        except Exception as exc:
            self._publish(message=f"Could not open file: {exc}", error=True)
            return
        self._last_file = replacement.info.path
        self._replace_source(replacement)

    def _cmd_system_audio(self):
        if self.state.system_live or self.state.system_audio_reason:
            return
        self._cmd_pause()
        try:
            replacement = self.system_audio.open()
        except Exception as exc:
            self._publish(message=f"Could not open system audio. {exc}", error=True)
            return
        self._replace_system_audio(replacement)

    def _replace_system_audio(self, source):
        self._replace_source(source, live_outputs=source.outputs, live_device=source.default_output,
                             live_inputs=source.inputs, live_input=source.input_device,
                             live_requires_app=getattr(source, "requires_app", False))
        if not self.state.system_loopback:
            self._cmd_live_apps()

    def _cmd_live_input(self, device):
        state = self.state
        if not state.system_loopback or device == state.live_input or device not in dict(state.live_inputs):
            return
        try:
            replacement = self.system_audio.open(device)
        except Exception as exc:
            self._publish(message=f"Could not select Windows capture device. {exc}", error=True)
            return
        self._replace_system_audio(replacement)

    def _cmd_live_apps(self):
        if self.state.system_live and not self.state.system_loopback and not self.state.running:
            try:
                apps = self.source.applications()
            except OSError as exc:
                self._publish(message=f"Could not list playing apps. {exc}", error=True)
            else:
                self._publish(live_apps=apps)

    def _cmd_connect_app(self, app):
        if not self.state.system_live or app not in dict(self.state.live_apps):
            return
        if self.state.running:
            self._reposition(0, mode="Paused")
        try:
            self.source.connect_app(app)
        except OSError as exc:
            self._publish(message=str(exc), error=True)
            return
        self._publish(live_app=app)
        self._cmd_play()

    def _disconnect_app(self):
        if not self.state.system_loopback:
            self.source.disconnect_app()
            self._publish(live_app=None)

    def _cmd_disconnect_app(self):
        if self.state.system_live:
            self._cmd_stop()

    def _cmd_microphone(self):
        try:
            devices = self.input_provider()
            if not devices:
                raise OSError("No microphone input found.")
            device = devices[0][0]
            replacement = self.microphone_factory(device)
        except Exception as exc:
            self._publish(message=f"Could not select microphone. {exc}", error=True)
            return
        self._replace_source(replacement, microphone=True, input_devices=devices, input_device=device)

    def _cmd_input_device(self, device):
        state = self.state
        if not state.microphone or device == state.input_device or device not in dict(state.input_devices):
            return
        try:
            replacement = self.microphone_factory(device)
        except Exception as exc:
            self._publish(message=f"Could not select microphone. {exc}", error=True)
            return
        self._replace_source(replacement, microphone=True, input_devices=state.input_devices, input_device=device)

    def _cmd_microphone_monitor(self, enabled):
        state = self.state
        if state.microphone and state.monitor != enabled:
            if state.running:
                self._reposition(0, mode="Paused", monitor=enabled, error=False, message="")
                self._start()
            else:
                self._publish(monitor=enabled, error=False, message="")

    def _cmd_file_source(self):
        if not self.state.live and (self.state.info is None or self.state.info.path is not None):
            return
        if self._last_file is not None:
            self._cmd_load(self._last_file)
        else:
            self._replace_source(None)

    def _cmd_test_signal(self, kind):
        replacement = TestSignalSource(kind)
        self._replace_source(replacement)

    def _replace_source(self, replacement, *, live_outputs=(), live_device=None, live_inputs=(), live_input=None,
                        live_requires_app=False, microphone=False, input_devices=(), input_device=None):
        old, self.source = self.source, replacement
        self.engine = None
        try:
            self._reposition(0, info=replacement.info if replacement else None,
                             mode="Stopped" if replacement else "Empty", snapshot=None,
                             audible_revision=0, error=False, message="", loop=None,
                             audition_original=False, live_apps=(), live_app=None,
                             live_outputs=live_outputs, live_device=live_device,
                             live_inputs=live_inputs, live_input=live_input,
                             live_requires_app=live_requires_app,
                             microphone=microphone, input_devices=input_devices, input_device=input_device,
                             monitor=False)
        finally:
            if old is not None:
                old.close()
        if replacement is not None:
            self._create_engine()

    def _cmd_device(self, device):
        if self.state.system_live or device == self.state.device:
            return
        if self.state.microphone:
            if self.state.running and self.state.monitor:
                self._reposition(0, device=device, mode="Paused", error=False, message="")
                self._start()
            else:
                self._publish(device=device, error=False, message="")
            return
        frame = self._audible_position()
        playing = self.state.mode == "Playing"
        self._reposition(frame, device=device, mode="Paused" if self.source else "Empty",
                         error=False, message="")
        if playing and frame < self.state.info.frames:
            self._start()

    def _cmd_live_device(self, device):
        if not self.state.system_live or device == self.state.live_device:
            return
        if device not in {name for name, _ in self.state.live_outputs}:
            raise OSError("Choose an available system-audio playback device.")
        running = self.state.running
        self._reposition(0, live_device=device, mode="Paused", error=False, message="")
        if running:
            self._start()

    def _cmd_processed(self, processed):
        if processed and "eq" not in self.state.capabilities:
            return
        if self.state.live and self.state.processed:
            self._cmd_audition(not processed)
            return
        if processed == self.state.processed:
            return
        resume_live = self.state.live and self.state.running
        frame = 0 if self.state.live else self._audible_position()
        self.engine = None
        self._reposition(frame, processed=processed, mode="Paused" if self.source else "Empty",
                         snapshot=None, audible_revision=0, error=False, message="",
                         audition_original=False)
        if self.source is not None:
            self._create_engine()
        if resume_live:
            self._start()

    def _cmd_play(self):
        if self.source is None or self.state.running:
            return
        if self.state.live_requires_app and self.state.live_app is None:
            return
        loop = self.state.loop
        if loop and not loop[0] <= self.state.position < loop[1]:
            self._reposition(loop[0], mode="Stopped")
        elif not self.state.live and self.state.position >= self.state.info.frames:
            self._reposition(0, mode="Stopped")
        if self.engine is None:
            self._create_engine()
        self.underruns = 0
        self._start()
        self._publish(message="", error=False)

    def _start(self):
        if self.pipe is None:
            if self.state.system_live:
                self.pipe = PlaybackPipe(self.state.position, queue_blocks=3)
            elif self.state.live:
                self.pipe = PlaybackPipe(self.state.position)
            else:
                self.pipe = PlaybackPipe(self.state.position,
                                         queue_blocks=file_queue_blocks(self.state.info.sample_rate, self.underruns),
                                         recovery=self.underruns > 0)
        if self.state.live:
            self.source.start()
            self._live_deadline = monotonic() + IO_TIMEOUT
            self._publish(mode="Playing" if self.state.capture_only else "Buffering")
            return
        self._produce()
        if self.stream is None:
            self.stream = self.stream_factory(self.state.info, self.state.device, self.pipe)
        self.stream.start()
        self._publish(mode="Playing")

    def _buffer_live(self):
        self._produce()
        if len(self.pipe.queue) >= self.pipe.queue_blocks:
            try:
                if self.state.microphone:
                    self.stream = self.stream_factory(self.state.info, self.state.device, self.pipe)
                else:
                    self.stream = self.source.open_output(self.state.live_device, self.pipe)
                self.stream.start()
            except Exception as exc:
                if not (self.state.microphone or self.state.system_loopback):
                    raise
                self._close_stream()
                capture_only = {"monitor": False} if self.state.microphone else {"live_device": None}
                self._publish(mode="Playing", message=f"Monitoring unavailable. {exc}", error=True,
                              **capture_only)
                return
            self._publish(mode="Playing")
        elif not self.state.system_loopback and monotonic() >= self._live_deadline:
            if self.state.microphone:
                raise OSError("No samples arrived from the microphone. Check the input device and retry.")
            if self.state.live_requires_app:
                raise OSError("No audio arrived from the selected app. Start playback and reconnect.")
            raise OSError(f"No live audio arrived. Route a playing app to {self.state.info.name}.")

    def _cmd_pause(self):
        if not self.state.running:
            return
        if self.state.live:
            self._reposition(0, mode="Paused")
            if self.state.system_live:
                self._disconnect_app()
            return
        self.stream.stop()
        self._drain(drained=True)
        self._publish(mode="Paused")
        if self.pipe.underrun:
            self._reposition(self.state.position)

    def _cmd_stop(self):
        if self.source is not None:
            self._reposition(self.state.loop[0] if self.state.loop else 0,
                             mode="Stopped", message="", error=False)
            if self.state.system_live:
                self._disconnect_app()

    def _cmd_seek(self, frame):
        if self.source is None or self.state.live:
            return
        playing = self.state.running
        frame = max(0, min(frame, self.state.info.frames))
        mode = "Stopped" if self.state.mode == "Stopped" else "Paused"
        loop = self.state.loop
        if loop and not loop[0] <= frame < loop[1]:
            loop = None
        self._reposition(frame, mode=mode, message="", error=False, loop=loop)
        if playing and frame < self.state.info.frames:
            self._start()
        elif playing:
            self._publish(mode="Ended")

    def _cmd_settings(self, settings):
        if not self.state.processed or settings == self.state.settings:
            return
        playing = self.state.running
        live = "live_updates" in self.state.capabilities
        current = self.state.settings
        if settings.bands is not None and "configurable_bands" not in self.state.capabilities:
            return
        structural = settings.bands != current.bands
        rate = self.state.info.sample_rate if self.state.info else 48_000
        validate_settings(settings, rate)
        changes_latency = self._fir_delay(settings) != self._fir_delay(current)
        if playing and (not live or (not structural and settings.mid.q != current.mid.q)):
            return
        if playing and changes_latency:
            raise DSPValidationError("Pause playback to change FIR latency.")
        if self.engine is None:
            if self.state.info is not None:
                self._create_engine(settings)
                self._publish(message="", error=False)
            else:
                self._publish(settings=settings, message="", error=False)
            return
        snapshot = self.engine.configure(settings)
        if live and (playing or not (structural or changes_latency)):
            self._snapshot(snapshot, inspect=True, message="", error=False)
        else:
            # Prefetched audio was rendered with the prior settings. Replace it at the paused frame.
            self._reposition(self.state.position, snapshot=None, audible_revision=snapshot.revision,
                             message="", error=False)

    @staticmethod
    def _fir_delay(settings):
        return 0 if settings.bypass else sum(
            (band.taps - 1) // 2 for _, band in settings.named_bands()
            if band.enabled and band.kind.startswith("fir_")
        )

    def _cmd_edit_bands(self, bands, token):
        try:
            settings = self.state.settings
            if bands is None:
                settings = EqualizerSettings(master_gain_db=settings.master_gain_db, bypass=settings.bypass)
            else:
                settings = replace(settings, bands=bands)
            self._cmd_settings(settings)
        finally:
            self._publish(band_edit=token)

    def _cmd_output_settings(self, gain, bypass):
        self._cmd_settings(replace(self.state.settings, master_gain_db=gain, bypass=bypass))

    def _cmd_loop(self, region):
        info = self.state.info
        if info is None or info.live or region == self.state.loop:
            return
        if region is not None:
            start, end = region
            if not 0 <= start < end <= info.frames or end - start < min(BLOCK_FRAMES, info.frames):
                self._publish(message="Choose a loop at least one audio block long.", error=True)
                return
        playing = self.state.running
        frame = self._audible_position()
        if region is not None and not region[0] <= frame < region[1]:
            frame = region[0]
        self._reposition(frame, mode="Paused" if playing else self.state.mode,
                         loop=region, message="", error=False)
        if playing and frame < info.frames:
            self._start()
        elif playing:
            self._publish(mode="Ended")
        elif self.state.mode == "Ended" and frame < info.frames:
            self._publish(mode="Paused")

    def _cmd_audition(self, original):
        if self.state.processed and self.state.info is not None:
            self._publish(audition_original=bool(original))

    def _cmd_match_audition(self, enabled):
        self._level_matcher.reset()
        self._publish(match_audition=bool(enabled))

    def _cmd_scope(self, enabled):
        self.analysis.scope_enabled = enabled

    def _cmd_music_config(self, config):
        if ("configurable_music" in self.state.capabilities and isinstance(config, MusicSpectrumConfig)
                and config.fft_size in (8192, 16384, 32768)
                and config.smoothing_ms in (0, 150, 500, 2000)
                and config.window == "hann" and config.bands_per_octave == 12
                and config.floor_db == -120):
            self.analysis.configure_music(config)

    def _cmd_export(self, destination):
        if self.state.info is None or self.state.info.path is None:
            return
        self._cmd_export_request(ExportRequest(self.state.info, Path(destination), self.state.settings))

    def _cmd_export_request(self, request):
        if not {"eq", "levels"} <= self.state.capabilities:
            return
        if self.export_job is not None and self.export_job.thread.is_alive():
            return
        self._publish(exporting=True)
        self.export_job = ExportJob(self.backend, request, self._finish_export)

    def _finish_export(self, result):
        # Publish completion back through the owner so the GUI sees a serialized state.
        self.send("export_finished", result)

    def _cmd_export_finished(self, result):
        self.export_job.thread.join()
        self.export_job = None
        self._publish(exporting=False)
        self.export_results.put(result)

    def _produce(self):
        info = self.state.info
        loop = self.state.loop
        limit = loop[1] if loop else info.frames
        for _ in range(self.pipe.queue_blocks):
            if len(self.pipe.queue) >= self.pipe.queue_blocks:
                break
            if loop and self.decoded >= limit:
                self.decoded = loop[0]
                self.source.seek(self.decoded)
            frames = BLOCK_FRAMES if info.live else min(BLOCK_FRAMES, limit - self.decoded)
            if frames <= 0:
                break
            dry = self.source.read(frames)
            if not len(dry):
                if info.live:
                    break
                raise OSError("Source ended before the expected frame count.")
            snapshot = self.state.snapshot
            revision = snapshot.revision if snapshot is not None else 0
            transition = snapshot.transition_active if snapshot is not None else False
            master_gain_db = snapshot.target_settings.master_gain_db if snapshot and not transition else None
            stamp = Stamp(self.state.generation, revision, self.decoded, info.sample_rate)
            if self.state.processed:
                wet = self.engine.process_block(dry)
                wet.setflags(write=False)
                if transition:
                    update = self.engine.snapshot()
                    if update.transition_active != transition:
                        self._snapshot(update)
            else:
                wet = dry
            if snapshot and snapshot.target_design.latency_frames:
                latency = snapshot.target_design.latency_frames
                if self._dry_delay is None:
                    self._dry_delay = np.zeros((latency, info.channels))
                aligned = np.concatenate((self._dry_delay, dry), axis=0)
                dry, self._dry_delay = aligned[:-latency], aligned[-latency:].copy()
                dry.setflags(write=False)
            listening = None
            original = self.state.audition_original
            match = self.state.processed and self.state.match_audition
            if match:
                listening = self._level_matcher.apply(dry, wet, original, info.sample_rate)
            if info.live and self._last_audition not in (None, original):
                previous = dry if self._last_audition else wet
                if match:
                    previous = self._level_matcher.matched_signal(previous, self._last_audition)
                target = listening if listening is not None else (dry if original else wet)
                listening = self._crossfade(previous, target, info.sample_rate)
            self._last_audition = original
            self.decoded += len(dry)
            self.pipe.queue.append(AudioBlock(stamp, dry, wet, self.state.processed, transition,
                                              eof=not loop and self.decoded == info.frames,
                                              master_gain_db=master_gain_db,
                                              audition_original=original,
                                              listening_output=listening))
        if not info.live and not loop and self.decoded >= info.frames:
            self.pipe.input_done = True

    @staticmethod
    def _crossfade(previous, target, rate):
        listening = target.copy()
        count = min(len(listening), max(2, round(rate * .004)))
        ramp = np.linspace(0, 1, count)[:, None]
        listening[:count] = previous[:count] * (1 - ramp) + listening[:count] * ramp
        listening.setflags(write=False)
        return listening

    def _drain(self, *, drained=False):
        revision = self.state.audible_revision
        for notice in self.pipe.ready_notices(drained=drained):
            revision = notice.block.stamp.revision
            self.analysis.consume(notice)
        if self.pipe.audible != self.state.position or revision != self.state.audible_revision:
            self._publish(position=self.pipe.audible, audible_revision=revision)

    def _audible_position(self):
        if self.pipe is not None:
            self._drain()
        return self.state.position

    def _tick(self):
        self._drain()
        if self.state.processed:
            display = self.analysis.display
            inspection = self.analysis.inspection
            state = self.state
            if (display and display.error and display.stamp.generation == state.generation
                    and display.stamp.revision == state.audible_revision):
                raise DSPProcessingError(display.error)
            if (inspection and inspection.error and state.snapshot is not None
                    and inspection.generation == state.generation
                    and inspection.revision == state.snapshot.revision):
                raise DSPProcessingError(inspection.error)
        if self.state.live:
            if self.state.capture_only:
                self._produce()
                while self.pipe.queue:
                    block = self.pipe.queue.popleft()
                    self.pipe.consumed.append(Consumed(block, 0, len(block.output), monotonic()))
                self._drain()
                return
            if self.pipe.underrun or not self.stream.active:
                if self.state.microphone:
                    self._cmd_microphone_monitor(False)
                    self._publish(message="Monitoring stopped. Capture continues without output.", error=True)
                    return
                if self.state.system_loopback:
                    self._cmd_live_device(None)
                    self._publish(message="Monitoring stopped. Capture continues without output.", error=True)
                    return
                raise OSError(getattr(self.stream, "error", "")
                              or "System audio output stopped. Check the device and press Play to retry.")
            self._produce()
        elif self.pipe.underrun:
            self.underruns += 1
            reason = self.pipe.underrun_reason
            # Finish audio already submitted, then restart at the next source frame.
            self.stream.stop()
            self._drain(drained=True)
            frame = self.state.position
            if self.state.loop and frame >= self.state.loop[1]:
                frame = self.state.loop[0]
            self._reposition(frame, mode="Paused", message="Output underrun · stream reset.")
            if self.underruns >= 3:
                rate = self.state.info.sample_rate
                self._publish(message=f"Repeated output underruns at {rate:,} Hz ({reason}). "
                                      "Press Play to retry or choose another output.", error=True)
            elif self.state.position < self.state.info.frames:
                self._start()
            else:
                self._publish(mode="Ended")
        elif not self.stream.active:
            if not self.pipe.input_done or self.pipe.submitted < self.state.info.frames:
                raise RuntimeError("Output stream stopped unexpectedly. Check your playback device.")
            self._drain(drained=True)
            self._close_stream()
            self.pipe = None
            self._publish(mode="Ended")
        else:
            self._produce()
