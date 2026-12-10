from dataclasses import replace
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from threading import get_ident
from time import monotonic, sleep
from types import SimpleNamespace
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QStyle, QStyleOptionSlider
import numpy as np
import soundfile as sf

from audio.streams import BLOCK_FRAMES
from audio.system_audio import LiveCapture
from audio.transport import Transport
from audio.windows_app_audio import DIRECT_GAIN, WindowsAppCapture, _SessionLevels
from audio.windows_audio import WasapiCapture
from contracts import BandSettings, DSPProcessingError, EqualizerSettings, SpectrumConfig
from dsp_adapter import Backend
from tests.fakes import FakeDSP, FakeMicrophone, FakeOutput, FakeSystemAudio
from ui.window import MainWindow
from ui.presets import MUSIC_PRESETS, PresetStore
from ui import theme
from ui.aurora import AuroraView


class ApplicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name).resolve() / "stereo.wav"
        self.dry = np.repeat([[index / 16, -index / 16] for index in range(1, 9)],
                             BLOCK_FRAMES, axis=0)[:7 * BLOCK_FRAMES + 55]
        sf.write(self.path, self.dry, 48_000, subtype="FLOAT")
        self.outputs = []

    def wait(self, predicate):
        deadline = monotonic() + 3
        while not predicate():
            if monotonic() >= deadline:
                self.fail(f"Timed out. Current transport state: {self.transport.state}")
            QApplication.processEvents()
            sleep(0.005)

    def start(self, fake=None, *, with_window=False, with_device=True, with_system_audio=False,
              system_audio_fails=False, discover_backend=False, preset_settings=None, with_microphone=False,
              with_loopback=False):
        def output(info, device, pipe):
            stream = FakeOutput(info, device, pipe)
            self.outputs.append(stream)
            return stream

        self.system_audio = FakeSystemAudio(output if with_system_audio or with_loopback else None,
                                           fail=system_audio_fails, loopback=with_loopback)
        backend = None if discover_backend else Backend(fake)
        self.transport = Transport(backend, stream_factory=output, system_audio=self.system_audio,
                                   device_provider=lambda: ((4, "Test Stereo"),) if with_device else (),
                                   input_provider=lambda: ((7, "Built-in mic"), (8, "USB mic")) if with_microphone else (),
                                   microphone_factory=FakeMicrophone,
                                   prefer_system_audio=with_window)
        self.addCleanup(self._shutdown)
        if with_window:
            if preset_settings is None:
                path = Path(self.folder.name) / "settings.ini"
                preset_settings = QSettings(str(path), QSettings.Format.IniFormat)
            self.window = MainWindow(self.transport, preset_settings=preset_settings)
            self.window.show()
            self.addCleanup(self.window.close)
        return self.transport

    def _shutdown(self):
        self.transport.close()
        self.transport.thread.join(3)
        self.assertFalse(self.transport.thread.is_alive())
        self.assertFalse(self.transport.analysis.thread.is_alive())

    def load(self):
        self.transport.send("load", self.path)
        self.wait(lambda: self.transport.state.info is not None and self.transport.state.info.path == self.path)

    def play(self):
        self.transport.send("play")
        self.wait(lambda: self.transport.state.mode == "Playing")

    def pump(self, frames, *, underflow=False):
        before = self.transport.state.position
        output = self.outputs[-1].pump(frames, underflow=underflow)
        self.wait(lambda: self.transport.state.position >= before + frames
                  or self.transport.state.mode != "Playing")
        return output

    def test_launch_and_close_without_device_or_dsp(self):
        self.start(with_window=True, with_device=False)
        self.wait(lambda: "No output device" in self.window.backend.full_text)
        self.assertEqual(self.window.mode.currentText(), "Original — DSP pending")
        self.assertFalse(self.window.export.isEnabled())
        self.assertFalse(self.window.gains["master"].isEnabled())
        self.assertFalse(self.window.spectrum.original.isEnabled())
        self.assertFalse(self.window.source.model().item(1).isEnabled())
        self.assertFalse(self.window.inspection.isVisible())
        self.window.open_analysis.click()
        self.assertTrue(self.window.inspection.isVisible())
        self.assertIn("EQ engine pending", self.window.inspection.status.text())
        self.assertTrue(self.window.inspection.response_note.isVisible())
        self.assertFalse(self.window.inspection.response_fig.isVisible())
        self.window.inspection.tabs.setCurrentIndex(2)
        analysis_window = self.window.analysis_window
        self.assertTrue(analysis_window.isVisible())
        self.assertTrue(analysis_window.isWindow())
        self.assertFalse(analysis_window.isModal())
        self.assertIs(self.window.inspection.window(), analysis_window)
        self.assertTrue(self.window.spectrum.isVisible())
        self.assertTrue(self.window.play.isVisible())
        analysis_window.close()
        self.assertFalse(self.window.inspection.isVisible())
        self.assertIs(self.window.inspection.window(), analysis_window)
        self.window.open_analysis.click()
        self.assertEqual(self.window.inspection.tabs.currentIndex(), 2)
        self.assertTrue(analysis_window.isVisible())
        self.window.close()
        self.wait(lambda: not self.window.isVisible())
        self.assertFalse(analysis_window.isVisible())
        self.assertFalse(self.transport.thread.is_alive())

    def test_discovery_failure_remains_visible_during_original_playback(self):
        missing = ModuleNotFoundError("No module named 'scipy'", name="scipy")
        with patch.object(Backend, "discover", side_effect=missing):
            self.start(with_window=True, discover_backend=True)
            self.wait(lambda: "No module named 'scipy'" in self.window.backend.full_text)
        self.load()
        self.play()
        self.pump(BLOCK_FRAMES)
        self.wait(lambda: self.window.status.text() == "Playing")
        self.assertEqual(self.window.mode.currentText(), "Original — DSP unavailable")
        self.assertIn("No module named 'scipy'", self.window.backend.full_text)
        self.assertIn("requirements.txt", self.window.backend.full_text)

    def test_system_audio_switches_routes_and_stops_capture_when_paused(self):
        fake = FakeDSP("eq", "spectrum", "levels")
        transport = self.start(fake, with_window=True, with_system_audio=True)
        self.load()
        self.wait(lambda: self.window.source.currentText() == "File")
        self.window.source.setCurrentIndex(1)
        self.wait(lambda: transport.state.live and self.window.output.currentData() == "speakers")
        source = self.system_audio.sources[-1]
        self.assertFalse(source.running)
        self.assertFalse(self.window.seek.isVisible())
        self.assertFalse(self.window.export.isEnabled())
        self.assertIn("LIVE", self.window.time.text())
        self.play()
        self.assertEqual(self.outputs[-1].device, "speakers")
        self.assertTrue((self.pump(BLOCK_FRAMES) == 0.125).all())
        self.assertTrue((fake.engines[-1].blocks[0] == 0.25).all())
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused" and not source.running)
        self.assertTrue(self.outputs[-1].closed)
        self.window.output.setCurrentIndex(self.window.output.findData("headphones"))
        self.wait(lambda: transport.state.live_device == "headphones")
        self.play()
        self.assertEqual(source.starts, 2)
        self.assertEqual(self.outputs[-1].device, "headphones")
        self.window.source.setCurrentIndex(0)
        self.wait(lambda: not transport.state.live and source.closed and self.window.seek.isVisible())
        self.assertEqual(transport.state.info.path, self.path)
        self.assertTrue(self.outputs[-1].closed)

    def test_system_audio_crossfades_original_and_processed_without_reopening_stream(self):
        transport = self.start(FakeDSP("eq"), with_window=True, with_system_audio=True)
        self.wait(lambda: transport.state.system_live and self.window.mode.isEnabled())
        self.play()
        stream = self.outputs[-1]
        generation = transport.state.generation
        for mode, original, old_value, new_value in (
            ("Original only", True, .125, .25), ("Processed EQ", False, .25, .125),
        ):
            self.window.mode.setCurrentText(mode)
            self.wait(lambda: transport.state.audition_original == original)
            for _ in range(stream.pipe.queue_blocks + 2):
                frame = self.pump(BLOCK_FRAMES)
                if frame[-1, 0] == new_value:
                    break
            np.testing.assert_allclose(frame[:192, 0], np.linspace(old_value, new_value, 192), atol=1e-7)
            np.testing.assert_array_equal(frame[192:], new_value)
            self.assertEqual(transport.state.generation, generation)
            self.assertEqual(transport.state.mode, "Playing")
            self.assertIs(self.outputs[-1], stream)

    def test_loopback_uses_analysis_by_default_and_can_monitor_a_separate_output(self):
        fake = FakeDSP("eq")
        transport = self.start(fake, with_window=True, with_loopback=True)
        window = self.window
        self.wait(lambda: window.loopback_controls.isVisible() and window.output.currentText() == "Analysis only")
        self.assertFalse(window.live_controls.isVisible())
        self.assertEqual(window.loopback_input.currentText(), "Speakers")
        window.play.click()
        self.wait(lambda: transport.state.position >= BLOCK_FRAMES)
        self.assertFalse(self.outputs)
        np.testing.assert_array_equal(fake.engines[-1].blocks[0], .25)

        window.output.setCurrentText("Headphones")
        self.wait(lambda: transport.state.mode == "Playing" and bool(self.outputs))
        self.assertEqual(self.outputs[-1].device, 11)
        np.testing.assert_array_equal(self.pump(BLOCK_FRAMES), .125)

        previous = self.system_audio.sources[-1]
        window.loopback_input.setCurrentText("Headphones")
        self.wait(lambda: transport.state.live_input == 21 and window.output.currentText() == "Analysis only")
        self.assertTrue(previous.closed)
        self.assertTrue(self.outputs[-1].closed)
        self.assertEqual(window.output.findText("Headphones"), -1)
        self.assertEqual(transport.state.mode, "Stopped")

        window.output.setCurrentText("Speakers")
        self.wait(lambda: transport.state.live_device == 10)
        self.play()
        monitor = self.outputs[-1]
        monitor.active = False
        self.wait(lambda: transport.state.capture_only and transport.state.position >= BLOCK_FRAMES
                  and window.output.currentText() == "Analysis only")
        self.assertTrue(monitor.closed)

    def test_wasapi_excludes_matching_render_endpoints_and_keeps_capture_format(self):
        api = SimpleNamespace(paWASAPI=13, paInputOverflow=2, paContinue=0)
        audio = Mock()
        audio.get_host_api_info_by_type.return_value = {"defaultOutputDevice": 11}
        audio.get_device_info_generator_by_host_api.return_value = (
            {"index": 10, "name": "Speakers USB", "maxOutputChannels": 2, "isLoopbackDevice": False},
            {"index": 11, "name": "Speakers", "maxOutputChannels": 6, "isLoopbackDevice": False},
            {"index": 12, "name": "Speakers", "maxOutputChannels": 2, "isLoopbackDevice": False},
        )
        audio.get_loopback_device_info_generator.return_value = (
            {"index": 20, "name": "Speakers USB [Loopback]", "maxInputChannels": 2, "defaultSampleRate": 48_000},
            {"index": 21, "name": "Speakers [Loopback]", "maxInputChannels": 6, "defaultSampleRate": 44_100},
        )
        source = WasapiCapture(api, audio, None)
        self.addCleanup(source.close)
        self.assertEqual(source.input_device, 21)
        self.assertEqual(source.outputs, ((None, "Analysis only"), (10, "Speakers USB")))
        with self.assertRaises(OSError):
            source.open_output(12, None)
        native = np.arange(12, dtype=np.float32).reshape(2, 6)
        source._receive(native.tobytes(), len(native), None, 0)
        samples = source.read(BLOCK_FRAMES)
        np.testing.assert_array_equal(samples, native[:, :2])
        self.assertEqual(source.info.sample_rate, 44_100)
        self.assertEqual(samples.dtype, np.float64)
        self.assertFalse(samples.flags.writeable)

    def test_windows_app_playback_enables_rate_conversion_for_wasapi_output(self):
        sd = Mock()
        sd.query_hostapis.return_value = (
            {"name": "MME", "devices": [0], "default_output_device": 0},
            {"name": "Windows WASAPI", "devices": [1], "default_output_device": 1},
        )
        sd.query_devices.return_value = (
            {"name": "MME Headphones", "max_output_channels": 2},
            {"name": "Headphones", "max_output_channels": 2, "default_samplerate": 44_100},
        )
        with patch.dict("sys.modules", {"sounddevice": sd, "capture_system_or_process_audio": Mock()}):
            source = WindowsAppCapture()
            self.assertEqual(source.outputs, ((1, "Headphones"),))
            source.open_output(source.default_output, Mock(recovery=False))
        sd.WasapiSettings.assert_called_once_with(auto_convert=True)
        sd.check_output_settings.assert_called_once_with(device=1, channels=2, dtype="float32",
                                                        samplerate=48_000, extra_settings=sd.WasapiSettings.return_value)
        self.assertEqual(sd.OutputStream.call_args.kwargs["extra_settings"], sd.WasapiSettings.return_value)

    def test_windows_session_levels_restore_only_levels_that_this_connection_changed(self):
        def session(pid, identifier, instance, initial):
            volume = Mock()
            volume.GetMasterVolume.return_value = initial
            volume.SetMasterVolume.side_effect = lambda level, _: setattr(volume.GetMasterVolume, "return_value", level)
            return SimpleNamespace(ProcessId=pid, Identifier=identifier, InstanceIdentifier=instance,
                                   SimpleAudioVolume=volume)

        original = session(1, "app", "first", .6)
        child = session(2, "child", "child", .8)
        unrelated = session(3, "unrelated", "unrelated", .4)
        process = SimpleNamespace(pid=1, children=lambda recursive: [SimpleNamespace(pid=2)])
        with patch("audio.windows_app_audio._sessions", return_value=[original, child, unrelated]) as sessions:
            levels = _SessionLevels()
            self.assertTrue(levels.update(process))
            self.assertAlmostEqual(original.SimpleAudioVolume.GetMasterVolume(), .6 * DIRECT_GAIN)
            self.assertAlmostEqual(child.SimpleAudioVolume.GetMasterVolume(), .8 * DIRECT_GAIN)
            replacement = session(1, "app", "replacement", .6 * DIRECT_GAIN)
            sessions.return_value = [replacement, child, unrelated]
            self.assertTrue(levels.update(process))
            child.SimpleAudioVolume.GetMasterVolume.return_value = .35
            with self.assertRaisesRegex(OSError, "mixer level changed"):
                levels.update(process)
            levels.restore()
        self.assertEqual(original.SimpleAudioVolume.GetMasterVolume(), .6)
        self.assertEqual(replacement.SimpleAudioVolume.GetMasterVolume(), .6)
        self.assertEqual(child.SimpleAudioVolume.GetMasterVolume(), .35)
        unrelated.SimpleAudioVolume.SetMasterVolume.assert_not_called()

    def test_failed_system_audio_selection_restores_file_selector(self):
        transport = self.start(with_window=True, with_system_audio=True, system_audio_fails=True)
        self.wait(lambda: "Test capture unavailable" in self.window.backend.full_text)
        self.assertEqual(self.window.source.currentText(), "File")
        self.assertTrue(self.window.open.isVisible())
        self.load()
        self.window.source.setCurrentIndex(1)
        self.wait(lambda: transport.state.error and self.window.source.currentIndex() == 0)
        self.assertEqual(transport.state.info.path, self.path)
        self.assertIn("Test capture unavailable", self.window.backend.full_text)

    def test_connect_playing_app_from_window_and_keep_route_when_output_changes(self):
        transport = self.start(FakeDSP("eq"), with_window=True, with_system_audio=True)
        window = self.window
        self.wait(lambda: window.live_app_picker.findText("Spotify") >= 0)
        self.assertEqual(window.source.currentText(), "System audio")
        self.assertTrue(window.live_controls.isVisible())
        self.assertFalse(window.open.isVisible())
        source = self.system_audio.sources[0]
        self.assertFalse(source.running)
        self.assertIsNone(source.routed_app)
        window.live_app_picker.setCurrentText("Spotify")
        self.assertFalse(window.play.isEnabled())
        window.output.setCurrentIndex(window.output.findData("headphones"))
        window.connect_app.click()
        self.wait(lambda: transport.state.mode == "Playing" and transport.state.live_app == "spotify")
        self.assertEqual(source.routed_app, "spotify")
        self.assertEqual(self.outputs[-1].device, "headphones")
        self.assertTrue((self.pump(BLOCK_FRAMES) == 0.125).all())

        window.output.setCurrentIndex(window.output.findData("speakers"))
        self.wait(lambda: transport.state.mode == "Playing" and len(self.outputs) == 2)
        self.assertEqual(self.outputs[-1].device, "speakers")
        self.assertEqual(source.routed_app, "spotify")
        window.connect_app.click()
        self.wait(lambda: transport.state.live_app is None and transport.state.mode == "Stopped")
        self.assertIsNone(source.routed_app)
        self.assertTrue(self.outputs[-1].closed)

    def test_microphone_analyzes_without_output_and_monitors_only_when_selected(self):
        transport = self.start(FakeDSP("eq", "spectrum"), with_window=True,
                               with_system_audio=True, with_microphone=True)
        window = self.window
        self.wait(lambda: window.live_app_picker.count() > 1)
        window.live_app_picker.setCurrentText("Spotify")
        window.source.setCurrentText("Microphone")
        self.wait(window.microphone_controls.isVisible)
        self.assertFalse(window.live_controls.isVisible())
        self.assertEqual(window.microphone_input.currentData(), 7)
        self.assertEqual(window.play.text(), "Start Capture")
        self.assertFalse(window.microphone_monitor.isChecked())
        source = transport.source
        self.assertFalse(source.running)
        self.assertTrue(self.system_audio.sources[0].closed)

        window.play.click()
        self.wait(lambda: transport.state.mode == "Playing")
        samples = np.full((BLOCK_FRAMES, 1), 0.25)
        source.blocks.extend([samples] * 7)
        self.wait(lambda: window.spectrum.result is not None)
        self.assertIsNotNone(window.spectrum.result.output)
        self.assertEqual(self.outputs, [])

        window.output.setCurrentIndex(window.output.findData(4))
        window.microphone_monitor.click()
        self.wait(lambda: transport.state.mode == "Buffering")
        source.blocks.extend([samples] * 5)
        self.wait(lambda: transport.state.mode == "Playing" and len(self.outputs) == 1)
        self.assertEqual(self.outputs[0].device, 4)
        self.assertTrue((self.pump(BLOCK_FRAMES) == 0.125).all())
        window.microphone_input.setCurrentText("USB mic")
        self.wait(lambda: transport.state.input_device == 8 and window.play.text() == "Start Capture")
        self.assertTrue(source.closed)
        self.assertTrue(self.outputs[0].closed)
        self.assertFalse(transport.source.running)
        self.assertFalse(window.microphone_monitor.isChecked())
        usb = transport.source
        window.source.setCurrentText("System audio")
        self.wait(lambda: transport.state.system_live and window.live_controls.isVisible())
        self.assertTrue(usb.closed)

    def test_microphone_output_failure_falls_back_to_capture_only(self):
        transport = self.start(FakeDSP("eq", "spectrum"), with_window=True, with_microphone=True)
        self.window.source.setCurrentText("Microphone")
        self.wait(self.window.microphone_controls.isVisible)
        self.window.microphone_monitor.click()
        self.wait(lambda: transport.state.monitor)
        with patch.object(transport, "stream_factory", side_effect=RuntimeError("Output unsupported")):
            self.window.play.click()
            self.wait(lambda: transport.state.mode == "Buffering")
            transport.source.blocks.extend([np.full((BLOCK_FRAMES, 1), 0.25)] * 7)
            self.wait(lambda: self.window.spectrum.result is not None and not transport.state.monitor)
        self.assertTrue(transport.source.running)
        self.assertIn("Output unsupported", self.window.backend.full_text)
        self.assertFalse(self.window.microphone_monitor.isChecked())
        self.window.stop.click()
        self.wait(lambda: transport.state.mode == "Stopped" and not transport.source.running)

    def test_pipewire_routes_and_restores_only_selected_application_streams(self):
        target = "dsp_equalizer_capture_test"
        sinks = [{"index": 1, "name": "speakers"}, {"index": 2, "name": "headphones"},
                 {"index": 3, "name": target}]

        def stream(index, sink, name):
            return {"index": index, "client": index + 10, "sink": sink, "properties": {
                "application.name": name, "application.id": name.casefold(), "object.serial": index + 100,
            }}

        streams = {
            20: stream(20, 1, "Spotify"), 21: stream(21, 2, "Spotify"),
            22: stream(22, 2, "Firefox"), 23: stream(23, 1, "DSP Equalizer"),
        }
        moves = []

        def pactl(*args):
            if args == ("--format=json", "list", "sinks"):
                return json.dumps(sinks)
            if args == ("--format=json", "list", "sink-inputs"):
                return json.dumps(list(streams.values()))
            command, input_id, output = args
            self.assertEqual(command, "move-sink-input")
            index = int(input_id)
            streams[index]["sink"] = next(item["index"] for item in sinks if item["name"] == output)
            moves.append((index, output))

        with patch("audio.system_audio._pactl", side_effect=pactl):
            capture = LiveCapture(target, None, (), "speakers")
            self.assertEqual(capture.applications(), (("firefox", "Firefox"), ("spotify", "Spotify")))
            try:
                capture.connect_app("spotify")
                self.assertEqual(moves, [(20, target), (21, target)])
                streams[20]["sink"] = 2  # Respect a route changed in the desktop mixer.
                streams[24] = stream(24, 1, "Spotify")
                streams[25] = stream(25, 3, "Spotify")
                capture._route_inputs("spotify")
            finally:
                capture.disconnect_app()
        self.assertEqual(moves, [(20, target), (21, target), (24, target),
                                 (21, "headphones"), (24, "speakers"), (25, "speakers")])
        self.assertEqual([streams[i]["sink"] for i in (20, 21, 22, 23, 24, 25)], [2, 2, 2, 1, 1, 1])

    def test_original_playback_device_seek_eof_and_replay(self):
        transport = self.start()
        self.load()
        transport.send("device", 4)
        self.wait(lambda: transport.state.device == 4)
        self.play()
        self.assertEqual(self.outputs[-1].device, 4)
        self.assertEqual(self.outputs[-1].info.sample_rate, 48_000)
        np.testing.assert_array_equal(self.pump(BLOCK_FRAMES), self.dry[:BLOCK_FRAMES])
        transport.send("device", None)
        self.wait(lambda: len(self.outputs) == 2 and self.outputs[-1].active)
        self.assertEqual(transport.state.position, BLOCK_FRAMES)
        np.testing.assert_array_equal(self.pump(BLOCK_FRAMES), self.dry[BLOCK_FRAMES:2 * BLOCK_FRAMES])
        transport.send("seek", len(self.dry) - 55)
        self.wait(lambda: len(self.outputs) == 3 and self.outputs[-1].active)
        final = self.outputs[-1].pump(BLOCK_FRAMES)
        np.testing.assert_array_equal(final[:55], self.dry[-55:])
        self.assertFalse(final[55:].any())
        self.wait(lambda: transport.state.mode == "Ended")
        self.assertEqual(transport.state.position, len(self.dry))
        self.play()
        self.assertEqual(transport.state.position, 0)
        transport.send("stop")
        self.wait(lambda: transport.state.mode == "Stopped")
        self.assertEqual(transport.state.position, 0)
        self.assertTrue(all(stream.closed for stream in self.outputs))

    def test_decode_error_keeps_existing_source(self):
        self.start()
        self.load()
        self.transport.send("load", self.path.with_name("missing.wav"))
        self.wait(lambda: self.transport.state.error)
        self.assertEqual(self.transport.state.info.path, self.path)
        self.play()
        self.assertEqual(self.transport.state.mode, "Playing")

    def test_settings_controls_reach_engine_and_pause_resets_only_when_needed(self):
        fake = FakeDSP("eq")
        transport = self.start(fake, with_window=True)
        self.load()
        self.wait(lambda: self.window.gains["bass"].isEnabled() and bool(fake.engines))
        engine = fake.engines[0]
        self.window.gains["bass"].slider.setValue(5)
        self.window.gains["master"].spin.setValue(-9.5)
        self.window.inspection.q.setValue(1.5)
        self.window.bypass.click()
        self.wait(lambda: transport.state.snapshot is not None
                  and transport.state.snapshot.target_settings.bypass)
        settings = transport.state.settings
        self.assertEqual((settings.bass.gain_db, settings.master_gain_db, settings.mid.q),
                         (2.5, -9.5, 1.5))
        self.assertEqual(self.window.gains["bass"].spin.value(), 2.5)
        before = engine.calls.count("reset")
        self.play()
        self.wait(lambda: not self.window.gains["bass"].isEnabled())
        self.assertEqual(self.window.eq_hint.text(), "Pause to adjust EQ.")
        rendered = self.pump(BLOCK_FRAMES)
        self.assertTrue((rendered == 0.125).all())
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused")
        self.play()
        self.assertEqual(engine.calls.count("reset"), before)
        self.assertEqual(len(self.outputs), 1)
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused" and self.window.reset.isEnabled())
        self.window.reset.click()
        self.wait(lambda: engine.calls.count("reset") == before + 1
                  and transport.state.settings.mid.q == 1)
        self.assertEqual(transport.state.position, BLOCK_FRAMES)
        self.assertEqual(transport.state.settings.master_gain_db, -9.5)
        self.assertTrue(transport.state.settings.bypass)
        core_calls = [call for call in engine.calls if call != "snapshot"]
        self.assertEqual(core_calls[:3], ["reset", "configure", "reset"])
        self.assertEqual(core_calls[-2:], ["configure", "reset"])
        self.assertNotEqual(engine.owner, get_ident())
        self.assertEqual(engine.blocks[0].shape, (BLOCK_FRAMES, 2))
        self.assertEqual(engine.blocks[0].dtype, np.float64)

    def test_live_edit_preserves_state_and_inspection_uses_effective_data(self):
        fake = FakeDSP("eq", "live_updates", "filter_analysis")
        transport = self.start(fake, with_window=True)
        self.load()
        self.wait(lambda: self.window.inspection.analysis is not None)
        self.play()
        self.wait(lambda: self.window.gains["mid"].isEnabled() and not self.window.inspection.q.isEnabled())
        panel = self.window.inspection
        self.window.open_analysis.click()
        self.assertTrue(self.window.gains["mid"].isVisible())
        self.window.analysis_window.resize(1440, 900)
        self.wait(lambda: panel.phase.x() > panel.magnitude.x())
        self.window.analysis_window.resize(960, 640)
        self.wait(lambda: panel.phase.y() > panel.magnitude.y())
        self.window.gains["mid"].spin.setValue(-2)
        self.wait(lambda: "Transition active" in self.window.inspection.status.text()
                  and self.window.inspection.analysis is not None)
        self.assertEqual(fake.engines[0].calls.count("reset"), 1)
        self.assertEqual(len(fake.inspected), 2)
        self.assertEqual(panel.table.item(0, 4).text(), "1")
        panel.master.setChecked(True)
        self.assertTrue((panel.response_lines[0][-1].getData()[1] == -12).all())
        panel.copy.click()
        self.assertIn("Section\tb0\tb1", self.app.clipboard().text())
        self.assertTrue(all(owner != fake.engines[0].owner for owner, _ in fake.inspected))
        transport.send("stop")
        self.wait(lambda: transport.state.mode == "Stopped" and panel.analysis is not None
                  and not panel.snapshot.transition_active)
        self.assertEqual(len(fake.inspected), 2)

    def test_spectrum_runs_on_consumed_frames_and_stale_results_are_discarded(self):
        fake = FakeDSP("spectrum", "levels")
        transport = self.start(fake, with_window=True)
        self.load()
        self.play()
        self.assertFalse(fake.spectra)
        for _ in range(6):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: bool(fake.spectra) and self.window.spectrum.shown is not None)
        owner, samples, rate = fake.spectra[0]
        self.assertEqual(rate, 48_000)
        start = (round(samples[0, 0] * 16) - 1) * BLOCK_FRAMES
        np.testing.assert_array_equal(samples, self.dry[start:start + 4096])
        self.assertNotEqual(owner, get_ident())
        self.assertFalse(self.window.spectrum.processed.isEnabled())
        old = self.window.spectrum.shown
        transport.send("pause")
        self.wait(lambda: self.window.status.text() == "Paused")
        self.assertIs(self.window.spectrum.shown, old)
        transport.send("seek", 10)
        self.wait(lambda: self.window.spectrum.shown is None)
        transport.analysis.display = old
        self.play()
        QTest.qWait(60)
        self.assertIsNone(self.window.spectrum.shown)
        transport.send("stop")
        self.wait(lambda: self.window.status.text() == "Stopped")
        self.assertIsNone(self.window.spectrum.shown)

    def test_actual_backend_displays_first_full_spectrum_and_filter_analysis(self):
        rate = 48_000
        size = 4096
        frames = np.arange(size)
        samples = np.column_stack((np.sin(2 * np.pi * 64 * frames / size),
                                   0.5 * np.sin(2 * np.pi * 128 * frames / size)))
        sf.write(self.path, np.tile(samples, (2, 1)), rate, subtype="DOUBLE")
        self.start(with_window=True, discover_backend=True)
        self.load()
        self.window.open_analysis.click()
        panel = self.window.inspection
        self.wait(lambda: panel.analysis is not None)
        self.assertGreater(len(panel.response_lines[0][-1].getData()[0]), 0)
        self.assertEqual(len(panel.poles.getData()[0]), 6)
        for graph, expected_y in ((panel.magnitude, [-6, 6]), (panel.phase, [-0.5, 0.5])):
            np.testing.assert_allclose(graph.viewRange()[0], np.log10([20, 20_000]))
            np.testing.assert_allclose(graph.viewRange()[1], expected_y)
        np.testing.assert_equal(panel.response_lines[0][-1].getData()[1], 0)
        panel.phase.setXRange(2, 3, padding=0)
        np.testing.assert_allclose(panel.magnitude.viewRange()[0], [2, 3])
        panel.reset_zoom.click()
        np.testing.assert_allclose(panel.phase.viewRange()[0], np.log10([20, 20_000]))
        self.play()
        for _ in range(size // BLOCK_FRAMES):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: self.window.spectrum.shown is not None)
        display = self.window.spectrum.shown
        self.assertEqual(display.stamp.start_frame, 0)
        rows = [64, 128]
        columns = [0, 1]
        self.assertEqual(display.original.frequencies_hz[64], 750.0)
        np.testing.assert_allclose(display.original.magnitude_dbfs[rows, columns],
                                   [0, 20 * np.log10(0.5)], atol=1e-10)
        np.testing.assert_allclose(display.output.magnitude_dbfs[rows, columns],
                                   display.original.magnitude_dbfs[rows, columns] - 12, atol=1e-10)
        spectrum = self.window.spectrum
        spectrum.mode.setCurrentText("Music")
        self.assertIn("Waiting for 8192 playback frames", spectrum.detail.text())
        self.assertTrue(spectrum.compensate.isEnabled())
        self.assertIsNone(spectrum.wet.getData()[1])
        for _ in range(size // BLOCK_FRAMES):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: spectrum.shown.music is not None)
        music = spectrum.shown.music
        np.testing.assert_allclose(music.original_db.max(axis=0), [0, 20 * np.log10(0.5)], atol=1e-10)
        np.testing.assert_allclose(music.output_db.max(axis=0), music.original_db.max(axis=0) - 12,
                                   atol=1e-10)
        np.testing.assert_allclose(music.master_compensated_db.max(axis=0),
                                   music.original_db.max(axis=0), atol=1e-10)
        self.assertIsNotNone(spectrum.wet.getData()[1])
        spectrum.mode.setCurrentText("Raw")
        self.assertIsNotNone(spectrum.wet.getData()[1])

    def test_music_and_master_comparison_render_only_supplied_arrays(self):
        fake = FakeDSP("eq", "live_updates", "spectrum", "music_spectrum", "master_compensated_spectrum")
        sf.write(self.path, np.tile(self.dry, (5, 1)), 48_000, subtype="FLOAT")
        transport = self.start(fake, with_window=True)
        self.load()
        spectrum = self.window.spectrum
        self.wait(lambda: spectrum.compensate.isEnabled())
        self.assertEqual(spectrum.mode.currentText(), "Raw")
        self.play()
        for _ in range(8):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: spectrum.shown is not None and spectrum.shown.music is not None)
        self.assertEqual(fake.music[0].calls[0], (0, -12.0))
        self.assertEqual(fake.music[0].config.bands_per_octave, 12)
        self.assertEqual(fake.music[0].config.smoothing_ms, 150)
        self.assertEqual(fake.comparisons[0], -12.0)

        spectrum.compensate.click()
        self.assertTrue((spectrum.wet.getData()[1] == -8).all())
        spectrum.mode.setCurrentText("Music")
        self.assertIn("Band power", spectrum.graph.getPlotItem().getAxis("left").labelText)
        np.testing.assert_array_equal(spectrum.wet.getData()[1], [-23, -23, -23])
        spectrum.compensate.click()
        np.testing.assert_array_equal(spectrum.wet.getData()[1], [-34, -34, -34])
        spectrum.mode.setCurrentText("Music Bars")
        self.assertTrue(spectrum.dry_bars.isVisible())
        self.assertTrue(spectrum.wet_bars.isVisible())
        expected = spectrum.MIN_DB * -1 - 30 + 10 * np.log10(3)
        np.testing.assert_allclose(spectrum.dry_bars.opts["height"], [expected])
        spectrum.difference.setChecked(True)
        np.testing.assert_allclose(spectrum.delta.getData()[1], [-4])
        spectrum.mode.setCurrentText("Music")
        self.assertFalse(spectrum.dry_bars.isVisible())
        self.assertTrue((self.pump(BLOCK_FRAMES) == 0.125).all())

        spectrum.compensate.click()
        transport.send("settings", EqualizerSettings(master_gain_db=-6))
        self.wait(lambda: transport.state.snapshot.revision == 1)
        for _ in range(13):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: spectrum.shown.music_transition and spectrum.shown.music is not None)
        self.assertIsNone(fake.music[-1].calls[-1][1])
        self.assertIsNone(spectrum.wet.getData()[1])
        self.assertIn("steady gain", spectrum.detail.text())

    def test_spectrogram_tracks_channels_signal_zoom_and_freeze(self):
        import student_dsp

        rate = 48_000
        frames = np.arange(24 * BLOCK_FRAMES) / rate
        samples = np.column_stack([0.5 * np.sin(2 * np.pi * hz * frames) for hz in (375, 1500)])
        sf.write(self.path, samples, rate, subtype="DOUBLE")
        transport = self.start(student_dsp, with_window=True)
        self.load()
        panel = self.window.spectrum
        lights = panel.spectrogram
        self.play()
        for _ in range(8):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.shown is not None and panel.shown.original is not None)
        panel.mode.setCurrentText("Spectrogram")
        self.assertTrue(lights.isVisible())
        self.assertFalse(panel.graph.isVisible())
        self.assertEqual(panel.spectrogram_signal.currentText(), "Processed")
        self.assertEqual(lights.image.image.shape, (lights.FREQUENCIES, lights.COLUMNS))
        self.assertGreater(lights._centers[np.argmax(lights.image.image[:, -1])], 350)
        self.assertLess(lights._centers[np.argmax(lights.image.image[:, -1])], 400)
        self.assertAlmostEqual(float(lights.image.image[:, -1].max()), -18.02, places=2)

        panel.channel.setCurrentText("Right")
        peak_frequency = lights._centers[np.argmax(lights.image.image[:, -1])]
        self.assertLess(abs(peak_frequency - 1500), 40)
        panel.spectrogram_signal.setCurrentText("Original")
        self.assertAlmostEqual(float(lights.image.image[:, -1].max()), -6.02, places=2)
        panel.spectrogram_signal.setCurrentText("Processed")
        panel.compensate.setChecked(True)
        self.assertAlmostEqual(float(lights.image.image[:, -1].max()), -6.02, places=2)

        panel.zoom.setCurrentText("Bass")
        np.testing.assert_allclose(lights.viewRange()[1], np.log10([20, 250]))
        np.testing.assert_allclose(lights.viewRange()[0], [-12, 0])
        panel.zoom.setCurrentText("Full range")
        np.testing.assert_allclose(lights.viewRange()[1], np.log10([20, 20_000]))

        panel.freeze.setChecked(True)
        held = lights.image.image.copy()
        for _ in range(4):
            self.pump(BLOCK_FRAMES)
        np.testing.assert_array_equal(lights.image.image, held)
        panel.freeze.setChecked(False)
        for _ in range(4):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: not np.array_equal(lights.image.image, held))
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused")
        transport.send("seek", 3000)
        self.wait(lambda: lights.image.image is None)

    def test_northern_lights_theme_recolors_windows_and_reacts_to_audio(self):
        import student_dsp

        rate = 48_000
        seconds = np.arange(20 * BLOCK_FRAMES) / rate
        sf.write(self.path, 0.6 * np.sin(2 * np.pi * 125 * seconds), rate, subtype="DOUBLE")
        settings = QSettings(str(Path(self.folder.name) / "appearance.ini"), QSettings.Format.IniFormat)
        self.start(student_dsp, with_window=True, preset_settings=settings)
        self.load()
        window = self.window
        panel = window.spectrum
        self.wait(lambda: window.inspection.analysis is not None)
        window.faders[0].details.click()
        detailed = window.band_windows[0][2]

        panel.mode.setCurrentText("Spectrogram")
        window.palette_actions["northern_lights"].trigger()
        self.assertIs(window.palette_spec, theme.NORTHERN_LIGHTS)
        self.assertIs(detailed.palette_spec, theme.NORTHERN_LIGHTS)
        self.assertIs(window.inspection.palette_spec, theme.NORTHERN_LIGHTS)
        self.assertIn(theme.NORTHERN_LIGHTS.background, window.styleSheet())
        self.assertEqual(settings.value("appearance/theme"), "northern_lights")
        self.assertEqual(panel.mode.currentText(), "Aurora")
        self.assertTrue(panel.aurora.isVisible())
        self.assertTrue(panel.aurora.timer.isActive())
        self.assertFalse(panel.spectrogram.isVisible())
        idle_glow = panel.aurora._pixels[..., 3].mean()
        self.play()
        for _ in range(4096 // BLOCK_FRAMES):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.aurora._energy[0] > 0.25)
        self.assertIsNone(panel.result.music)
        self.assertGreater(panel.aurora._target[0], panel.aurora._target[2])
        self.assertGreater(panel.aurora._fold_target.max(), 0.1)
        self.assertGreater(panel.aurora._pixels[..., 3].mean(), idle_glow + 5)
        panel.freeze.setChecked(True)
        self.assertFalse(panel.aurora.timer.isActive())
        panel.freeze.setChecked(False)
        self.assertTrue(panel.aurora.timer.isActive())

        panel.mode.setCurrentText("Spectrogram")
        self.assertTrue(panel.spectrogram.isVisible())
        self.assertFalse(panel.aurora.timer.isActive())
        panel.mode.setCurrentText("Aurora")
        window.palette_actions["classic"].trigger()
        self.assertEqual(panel.mode.currentText(), "Spectrogram")
        self.assertEqual(panel.mode.findText("Aurora"), -1)
        self.assertIs(detailed.palette_spec, theme.CLASSIC)

    def test_aurora_single_hit_glows_less_than_sustained_audio(self):
        from student_dsp import compute_spectrum

        time = np.arange(4096) / 48_000
        signal = sum(gain * np.sin(2 * np.pi * frequency * time) for frequency, gain in
                     ((94, .38), (493, .16), (1047, .15), (4210, .10)))
        config = SpectrumConfig()
        beat = SimpleNamespace(music=None, original=compute_spectrum(signal[:, None], 48_000, config))
        quiet = SimpleNamespace(music=None, original=compute_spectrum(np.zeros((4096, 1)), 48_000, config))

        def peak_glow(sustained):
            now = 1.0
            with patch("ui.aurora.monotonic", side_effect=lambda: now):
                view = AuroraView()
                idle = view._pixels[..., 3].mean()
                peak = 0
                for frame in range(48):
                    now += .016
                    if frame % 3 == 0:
                        view.feed(beat if sustained or frame == 0 else quiet, False)
                    view._advance()
                    peak = max(peak, view._pixels[..., 3].mean() - idle)
            return peak

        sustained = peak_glow(True)
        hit = peak_glow(False)
        self.assertGreater(sustained, 30)
        self.assertGreater(hit, 0)
        self.assertLess(hit, .5 * sustained)

    def test_retro_theme_curves_each_visualizer_and_routes_plot_input(self):
        import student_dsp

        size = 4096
        samples = .5 * np.sin(2 * np.pi * 1000 * np.arange(4 * size) / 48_000)
        sf.write(self.path, samples, 48_000, subtype="DOUBLE")
        self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        panel = window.spectrum
        window.resize(1920, 1080)
        panel.mode.setCurrentText("Music Bars")
        window.palette_actions["retro_crt"].trigger()
        self.assertIs(window.palette_spec, theme.RETRO_CRT)
        self.assertIs(window.inspection.palette_spec, theme.RETRO_CRT)
        self.assertEqual(window.preset_store.settings.value("appearance/theme"), "retro_crt")
        self.assertIsNone(window.centralWidget().graphicsEffect())
        self.assertIs(panel.screen.graphicsEffect(), panel.crt_display)
        self.assertTrue(panel.crt_display.isEnabled())
        self.assertEqual(panel.mode.currentText(), "Music Bars")
        self.assertTrue(panel.graph.isVisible())
        self.assertFalse(window.grab().isNull())
        self.play()
        for _ in range(2 * size // BLOCK_FRAMES):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.dry_bars.isVisible())

        def glass_position(widget, point):
            source = QPointF(widget.mapTo(panel.screen, point))
            glass = QPointF(source)
            for _ in range(6):
                glass += source - panel.crt_display.source_point(glass)
            return panel.screen.mapTo(window, glass.toPoint())

        viewport = panel.graph.viewport()
        plot_point = QPoint(4 * viewport.width() // 5, viewport.height() // 5)
        pos = glass_position(viewport, plot_point)
        self.assertNotEqual(pos, viewport.mapTo(window, plot_point))
        graph_range = panel.graph.viewRange()[0]
        wheel = QWheelEvent(pos, window.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(window.windowHandle(), wheel)
        zoomed_range = panel.graph.viewRange()[0]
        self.assertLess(zoomed_range[1] - zoomed_range[0], graph_range[1] - graph_range[0])

        button = window.open_analysis
        pos = button.mapTo(window, QPoint(2, button.height() // 2))
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
        self.assertTrue(window.analysis_window.isVisible())
        window.analysis_window.close()

        self.assertEqual(panel.mode.findText("Aurora"), -1)
        for view, widget in (("Raw", panel.graph), ("Music", panel.graph), ("Music Bars", panel.graph),
                             ("Spectrogram", panel.spectrogram)):
            panel.mode.setCurrentText(view)
            self.assertEqual(panel.mode.currentText(), view)
            self.assertTrue(panel.screen.isAncestorOf(widget))
            self.assertTrue(widget.isVisible())
        panel.mode.setCurrentText("Music Bars")

        window.palette_actions["northern_lights"].trigger()
        self.assertTrue(panel.aurora.isVisible())
        self.assertFalse(panel.crt_display.isEnabled())
        window.palette_actions["retro_crt"].trigger()
        self.assertEqual(panel.mode.currentText(), "Music Bars")
        self.assertEqual(panel.mode.findText("Aurora"), -1)
        self.assertFalse(panel.aurora.timer.isActive())
        window.palette_actions["classic"].trigger()
        self.assertEqual(panel.mode.currentText(), "Music Bars")

    def test_removed_prism_falls_back_and_sketched_styles_the_popout(self):
        settings = QSettings(str(Path(self.folder.name) / "appearance.ini"), QSettings.Format.IniFormat)
        settings.setValue("appearance/theme", "prism")
        self.start(with_window=True, preset_settings=settings)
        window = self.window
        panel = window.spectrum
        panel.mode.setCurrentText("Music Bars")
        self.assertNotIn("prism", window.palette_actions)
        self.assertIs(panel.palette_spec, theme.CLASSIC)

        panel.pop_out.click()
        window.palette_actions["sketched"].trigger()
        popup = window.visualizer_window
        self.assertIs(panel.parentWidget(), popup)
        self.assertIs(panel.palette_spec, theme.SKETCHED)
        self.assertIs(window.inspection.palette_spec, theme.SKETCHED)
        self.assertIn(theme.SKETCHED.background, popup.styleSheet())
        self.assertEqual(panel.graph.backgroundBrush().style(), Qt.BrushStyle.TexturePattern)
        self.assertEqual(panel.wet.opts["pen"].brush().style(), Qt.BrushStyle.SolidPattern)
        self.assertEqual(panel.mode.currentText(), "Music Bars")
        self.assertEqual(panel.mode.findText("Aurora"), -1)
        self.assertEqual(window.preset_store.settings.value("appearance/theme"), "sketched")
        self.assertFalse(popup.grab().isNull())

    def test_phosphor_scope_uses_consumed_audio_and_holds_when_frozen(self):
        sf.write(self.path, np.tile(self.dry, (4, 1)), 48_000, subtype="FLOAT")
        transport = self.start(with_window=True)
        self.load()
        window = self.window
        panel = window.spectrum
        window.palette_actions["retro_crt"].trigger()
        self.assertEqual(panel.mode.findText("Contour Study"), -1)
        panel.mode.setCurrentText("Phosphor Scope")
        self.wait(lambda: panel.scope.channels == 2 and panel.is_scope)
        self.assertTrue(panel.scope_trails.isVisible())
        self.assertFalse(panel.scope.trails)
        self.play()
        self.pump(BLOCK_FRAMES)
        self.wait(lambda: bool(panel.scope.traces))
        first = panel.scope.traces[-1]
        np.testing.assert_array_equal(first, self.dry[:BLOCK_FRAMES])
        self.assertFalse(first.flags.writeable)
        panel.freeze.setChecked(True)
        for _ in range(4):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.result.scope is not first)
        self.assertIs(panel.scope.traces[-1], first)
        panel.freeze.setChecked(False)
        self.assertIs(panel.scope.traces[-1], panel.result.scope)
        self.assertFalse(panel.scope.grab().isNull())
        panel.scope_trails.click()
        self.assertTrue(panel.scope.trails)
        panel.response_toggle.click()
        self.wait(lambda: panel._scope_composite is not None)
        combined = panel._scope_composite
        self.assertEqual(combined.size(), panel.scope.raster_size(panel.screen.size()))
        self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel._scope_composite is not combined)

        mono = self.path.with_name("mono.wav")
        sf.write(mono, self.dry[:, 0], 48_000, subtype="FLOAT")
        transport.send("load", mono)
        self.wait(lambda: panel.scope.channels == 1 and not panel.scope.traces)
        self.play()
        self.pump(BLOCK_FRAMES)
        self.wait(lambda: bool(panel.scope.traces))
        self.assertEqual(panel.scope.traces[-1].shape[1], 1)
        self.assertIn("Mono waveform", panel.caption.full_text)

    def test_contour_study_draws_recent_spectrum_and_clears_when_seeking(self):
        import student_dsp

        sf.write(self.path, np.tile(self.dry, (5, 1)), 48_000, subtype="FLOAT")
        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        panel = window.spectrum
        window.palette_actions["sketched"].trigger()
        self.assertEqual(panel.mode.findText("Phosphor Scope"), -1)
        panel.mode.setCurrentText("Contour Study")
        self.play()
        for _ in range(17):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: len(panel.contour.ridges) >= 2)
        self.assertGreater(float(np.ptp(panel.contour.ridges[-1][1])), .1)
        self.assertFalse(panel.contour.grab().isNull())
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused")
        transport.send("seek", 0)
        self.wait(lambda: not panel.contour.ridges)
        window.palette_actions["classic"].trigger()
        self.assertEqual(panel.mode.findText("Contour Study"), -1)
        self.assertEqual(panel.mode.currentText(), "Raw")

    def test_retro_cursor_repaint_restores_the_original_frame(self):
        self.start(with_window=True, with_device=False)
        window = self.window
        panel = window.spectrum
        window.palette_actions["retro_crt"].trigger()
        panel.freeze.setChecked(True)
        cursor = panel.cursors[0]
        QTest.qWait(100)
        area = panel.screen.rect().translated(panel.screen.mapTo(window, QPoint()))
        capture = window.screen().grabWindow
        args = (window.winId(), area.x(), area.y(), area.width(), area.height())
        original = capture(*args)
        if original.isNull():
            self.skipTest("The Qt platform does not support capturing the live backing store")
        for position in (1.55, 1.76, 2.02, 2.29, 2.88, 3.08, 3.58, 4.08):
            cursor.setValue(position)
            cursor.show()
            QTest.qWait(20)
        cursor.hide()
        QTest.qWait(25)

        self.assertTrue(capture(*args).toImage() == original.toImage(), "The live frame contains stale cursor pixels")

    def test_eq_response_preview_follows_playback_signal_and_reclaims_visualizer_space(self):
        self.start(with_window=True, discover_backend=True)
        self.load()
        spectrum = self.window.spectrum
        preview = spectrum.response_preview
        self.assertFalse(preview.isVisible())
        self.wait(lambda: preview.status.full_text == "Includes master gain")
        full_width = spectrum.visualizer_pane.width()
        spectrum.response_toggle.click()
        self.wait(lambda: preview.isVisible() and spectrum.visualizer_pane.width() < full_width)
        self.assertEqual(preview.height(), spectrum.visualizer_pane.height())
        self.assertGreater(spectrum.visualizer_pane.width(), preview.width() * 2)

        self.window.gains["master"].spin.setValue(-6)
        self.window.gains["mid"].spin.setValue(8)
        self.wait(lambda: preview.curve.yData is not None and max(preview.curve.yData) > 1.9)
        self.window.bypass.click()
        self.wait(lambda: preview.status.full_text == "Bypassed · master only")
        np.testing.assert_allclose(preview.curve.yData, -6)

        self.transport.send("audition", True)
        self.wait(lambda: preview.status.full_text == "Original signal")
        np.testing.assert_allclose(preview.curve.yData, 0)
        self.transport.send("audition", False)
        self.wait(lambda: preview.status.full_text == "Bypassed · master only")
        np.testing.assert_allclose(preview.curve.yData, -6)

        spectrum.response_toggle.click()
        self.wait(lambda: not preview.isVisible() and spectrum.visualizer_pane.width() == full_width)

    def test_eq_response_stays_aligned_inside_the_visualizer_glass(self):
        self.start(with_window=True)
        window = self.window
        spectrum = window.spectrum
        preview = spectrum.response_preview
        spectrum.response_toggle.click()
        self.assertIs(preview.parentWidget(), spectrum.screen)
        widths = []
        for width, height in ((1024, 768), (1920, 1080), (1024, 768)):
            window.resize(width, height)
            QTest.qWait(80)
            self.assertEqual(preview.y(), spectrum.visualizer_pane.y())
            self.assertEqual(preview.height(), spectrum.visualizer_pane.height())
            self.assertLess(preview.width(), spectrum.screen.width() / 3)
            expected_width = max(180, min(spectrum.screen.width() * 29 // 100, spectrum.screen.height()))
            self.assertEqual(preview.width(), expected_width)
            widths.append(preview.width())
        self.assertLess(widths[0], widths[1])
        self.assertLess(widths[2], widths[1])

        for key, palette in theme.PALETTES.items():
            window.palette_actions[key].trigger()
            QApplication.processEvents()
            self.assertEqual(spectrum.crt_display.isEnabled(), palette is theme.RETRO_CRT)
            self.assertEqual(preview.graph.backgroundBrush(), spectrum.graph.backgroundBrush())

    def test_crt_sweep_animates_both_panes_and_stops_when_frozen(self):
        self.start(with_window=True)
        panel = self.window.spectrum
        panel.response_toggle.click()
        self.window.palette_actions["retro_crt"].trigger()
        crt = panel.crt_display
        self.wait(lambda: crt._sweep_timer.isActive())
        QTest.qWait(100)
        first = panel.screen.grab().toImage()
        QTest.qWait(160)
        next_frame = panel.screen.grab().toImage()
        for pane in (panel.visualizer_pane, panel.response_preview):
            x = round(pane.geometry().center().x() * first.devicePixelRatio())
            self.assertNotEqual(first.copy(x, 0, 1, first.height()),
                                next_frame.copy(x, 0, 1, next_frame.height()))
        panel.freeze.setChecked(True)
        self.assertFalse(crt._sweep_timer.isActive())
        frozen = panel.screen.grab().toImage()
        QTest.qWait(100)
        self.assertEqual(frozen, panel.screen.grab().toImage())
        panel.freeze.setChecked(False)
        self.assertTrue(crt._sweep_timer.isActive())
        self.window.palette_actions["classic"].trigger()
        self.assertFalse(crt._sweep_timer.isActive())

    def test_visualizer_popout_fullscreen_and_dock_preserve_live_view(self):
        import student_dsp

        sf.write(self.path, np.tile(self.dry, (5, 1)), 48_000, subtype="FLOAT")
        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        panel = window.spectrum
        home = panel.parentWidget()
        window.palette_actions["retro_crt"].trigger()
        panel.mode.setCurrentText("Spectrogram")
        panel.zoom.setCurrentText("Mids")
        limits = panel.spectrogram.viewRange()[1]
        self.play()
        for _ in range(5):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.result is not None)
        panel.freeze.setChecked(True)
        held = panel.shown
        panel.pop_out.click()
        popout = window.visualizer_window
        self.assertIs(panel.parentWidget(), popout)
        self.assertTrue(window.visualizer_placeholder.isVisible())
        self.assertTrue(popout.isVisible())
        self.assertIs(panel.palette_spec, theme.RETRO_CRT)
        self.assertTrue(panel.crt_display.isEnabled())
        self.assertEqual(panel.mode.currentText(), "Spectrogram")
        self.assertEqual(panel.zoom.currentText(), "Mids")
        np.testing.assert_allclose(panel.spectrogram.viewRange()[1], limits)
        for _ in range(4):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: panel.result is not held)
        self.assertIs(panel.shown, held)

        panel.fullscreen.click()
        self.wait(lambda: popout.isFullScreen() and popout.isActiveWindow())
        self.assertEqual(panel.fullscreen.text(), "Exit fullscreen")
        self.assertTrue(panel.freeze.isChecked())
        np.testing.assert_allclose(panel.spectrogram.viewRange()[1], limits)
        viewport = panel.spectrogram.viewport()
        pos = viewport.mapTo(popout, viewport.rect().center())
        wheel = QWheelEvent(pos, popout.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(popout.windowHandle(), wheel)
        low, high = panel.spectrogram.viewRange()[1]
        self.assertLess(high - low, limits[1] - limits[0])
        panel.zoom.setCurrentText("Mids")
        with patch.object(transport, "send") as send:
            QTest.keyClick(popout, Qt.Key.Key_Space, Qt.KeyboardModifier.ControlModifier)
            send.assert_called_once_with("pause")
        QTest.keyClick(popout, Qt.Key.Key_Escape)
        self.wait(lambda: not popout.isFullScreen())
        self.assertIs(panel.parentWidget(), popout)
        self.assertTrue(popout.isVisible())

        popout.close()
        self.assertIs(panel.parentWidget(), home)
        self.assertFalse(window.visualizer_placeholder.isVisible())
        self.assertIs(panel.shown, held)
        panel.fullscreen.click()
        self.wait(lambda: popout.isFullScreen() and popout.isActiveWindow())
        QTest.keyClick(popout, Qt.Key.Key_Escape)
        self.wait(lambda: panel.parentWidget() is home)
        self.assertEqual(transport.state.mode, "Playing")

        panel.pop_out.click()
        self.assertTrue(popout.isVisible())
        self.assertFalse(popout.isFullScreen())
        window.close()
        self.assertFalse(popout.isVisible())

    def test_level_match_changes_only_the_listening_output_and_peak_meter_latches(self):
        import student_dsp

        tone = np.tile(np.sin(2 * np.pi * np.arange(BLOCK_FRAMES) / 64), 12)
        dry = np.r_[0.5 * tone, 1.25 * tone]
        sf.write(self.path, dry, 48_000, subtype="DOUBLE")
        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        window.spectrum.mode.setCurrentText("Music")
        window.listening_tools.setChecked(True)
        self.wait(lambda: window.level_match.isEnabled())
        window.audition.setCurrentIndex(1)
        window.level_match.setChecked(True)
        self.wait(lambda: transport.state.match_audition and transport.state.audition_original)
        self.play()
        expected = (0.5 * 10 ** (-12 / 20) * tone[:BLOCK_FRAMES])[:, None]
        for _ in range(8):
            np.testing.assert_allclose(self.pump(BLOCK_FRAMES), expected, atol=1e-7)
        self.wait(lambda: window.spectrum.shown and window.spectrum.shown.music is not None)
        display = window.spectrum.shown
        self.assertGreater(display.music.original_db.max(), display.music.output_db.max())
        self.assertEqual(window.peak_meter.value(), -18)

        window.level_match.setChecked(False)
        self.wait(lambda: not transport.state.match_audition)
        for _ in range(8):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: window.clip.isVisible())
        self.assertEqual(window.peak_meter.value(), 0)
        self.assertIn("+1.9 dBFS", window.peak.text())
        transport.send("pause")
        self.wait(lambda: transport.state.mode == "Paused")
        window.clip.click()
        self.assertFalse(window.clip.isVisible())

    def test_builtin_and_saved_presets_recall_band_settings(self):
        import student_dsp

        path = str(Path(self.folder.name) / "presets.ini")
        settings = QSettings(path, QSettings.Format.IniFormat)
        transport = self.start(student_dsp, with_window=True, preset_settings=settings)
        window = self.window
        self.wait(window.presets.isEnabled)
        window._fill_preset_menu()
        next(action for action in window.preset_menu.actions() if action.text() == "60 Hz Notch").trigger()
        self.wait(lambda: transport.state.settings.bands is not None
                  and transport.state.settings.bands[0].kind == "notch")
        self.wait(lambda: len(window._bands) == 1)
        recorded = window._bands
        with patch.object(QInputDialog, "getText", return_value=("Demo EQ", True)):
            window._save_preset()
        self.assertEqual(PresetStore(QSettings(path, QSettings.Format.IniFormat)).named()["Demo EQ"],
                         recorded)
        window.gains["master"].spin.setValue(-6)
        window._fill_preset_menu()
        next(action for action in window.preset_menu.actions() if action.text() == "Flat").trigger()
        self.wait(lambda: transport.state.settings.bands == MUSIC_PRESETS["Flat"].bands)
        next(action for action in window.preset_menu.actions() if action.text() == "Demo EQ").trigger()
        self.wait(lambda: transport.state.settings.bands == recorded)
        self.assertEqual(transport.state.settings.master_gain_db, -6)

    def test_factory_music_presets_apply_seven_bands_and_reset_restores_three(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        self.wait(window.presets.isEnabled)
        self.assertIsNone(transport.state.settings.bands)
        self.assertEqual([fader.title.text() for fader in window.faders[:3]], ["BASS", "MID", "TREBLE"])
        window.gains["master"].spin.setValue(-6)
        window._fill_preset_menu()
        actions = {action.text(): action for action in window.preset_menu.actions()}
        for title, preset in MUSIC_PRESETS.items():
            actions[title].trigger()
            self.wait(lambda: transport.state.settings.bands == preset.bands)
            self.assertEqual(len(preset.bands), 7)
            self.assertEqual(transport.state.settings.master_gain_db, -6)
            if title == "Flat":
                self.wait(lambda: window.inspection.analysis is not None
                          and len(window.inspection.analysis.sections) == 7)
                np.testing.assert_allclose(window.inspection.analysis.eq_magnitude_db, 0, atol=1e-10)
                window.bypass.setChecked(True)
                self.wait(lambda: transport.state.settings.bypass)
            else:
                self.assertTrue(transport.state.settings.bypass)
        window.reset.click()
        self.wait(lambda: transport.state.settings.bands is None and not window.faders[3].isVisible())
        self.assertEqual(transport.state.settings.master_gain_db, -6)
        self.assertTrue(transport.state.settings.bypass)

    def test_music_preset_on_narrowband_audio_and_existing_name_collision(self):
        import student_dsp

        sf.write(self.path, self.dry, 16_000, subtype="FLOAT")
        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        self.wait(window.presets.isEnabled)
        legacy = (BandSettings(-2, 700, 1),)
        self.assertTrue(window.preset_store.save("Warm", legacy))
        window._fill_preset_menu()
        factory, saved = [action for action in window.preset_menu.actions() if action.text() == "Warm"]
        self.assertIn("Nyquist", factory.toolTip())
        factory.trigger()
        self.wait(lambda: transport.state.settings.bands == MUSIC_PRESETS["Warm"].for_sample_rate(16_000))
        bands = transport.state.settings.bands
        self.assertEqual(len(bands), 7)
        self.assertTrue(all(band.enabled for band in bands[:-1]))
        self.assertFalse(bands[-1].enabled)
        self.assertFalse(transport.state.error)
        saved.trigger()
        self.wait(lambda: transport.state.settings.bands == legacy)

    def test_seven_band_editor_and_fir_layout(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.load()
        self.wait(lambda: self.window.edit_bands.isVisible())
        self.window.edit_bands.click()
        panel = self.window.inspection
        editor = panel.band_editor
        for _ in range(4):
            editor.add.click()
            editor.filter_designer.fields.apply.click()
        self.assertEqual(editor.table.rowCount(), 7)
        self.assertFalse(editor.add.isEnabled())
        for row, name in ((3, "butter_lowpass"), (4, "fir_highpass"),
                          (5, "notch"), (6, "highpass")):
            selector = editor.table.cellWidget(row, 1)
            selector.setCurrentIndex(selector.findData(name))
        editor.table.cellWidget(6, 0).setChecked(False)
        editor.apply.click()
        self.wait(lambda: panel.analysis is not None and len(panel.analysis.sections) == 7)
        snapshot = transport.state.snapshot
        self.assertEqual(snapshot.target_design.sos_counts, (1, 1, 1, 2, 0, 1, 0))
        self.assertEqual(snapshot.target_design.latency_frames, 32)
        self.assertEqual(panel.table.rowCount(), 71)
        np.testing.assert_allclose(panel.analysis.sections[4].group_delay_ms, 32 / 48)
        self.assertEqual(len(panel.analysis.sections[4].poles), 0)
        editor.preset.click()
        self.wait(lambda: transport.state.settings.bands is None
                  and panel.analysis is not None and len(panel.analysis.sections) == 3)

    def test_filter_faders_popouts_and_sidebar_stay_in_sync(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        self.wait(lambda: window.add_band.isEnabled() and window.inspection.analysis is not None)
        self.assertEqual(window.spectrum.mode.currentText(), "Raw")
        self.assertFalse(window.sidebar.isVisible())
        self.play()
        window.add_band.click()
        designer = window.filter_designer
        self.assertEqual(designer.fields.frequency.value(), 1000)
        self.assertIsNone(transport.state.settings.bands)
        designer.fields.remove.click()
        self.assertIsNone(window.filter_designer)
        self.assertIsNone(transport.state.settings.bands)
        frequencies = (80, 500, 2500, 8000)
        for count, frequency in enumerate(frequencies, 4):
            window.add_band.click()
            window.filter_designer.fields.frequency.setValue(frequency)
            window.filter_designer.fields.apply.click()
            self.wait(lambda: len(window._displayed_bands) == count)
            self.assertEqual(transport.state.settings.bands[-1].frequency_hz, frequency)
        self.assertFalse(window.add_band.isEnabled())
        self.assertEqual(transport.state.mode, "Playing")

        order = window._filter_order
        frequencies = [transport.state.settings.bands[index].frequency_hz for index in order]
        self.assertEqual(frequencies, sorted(frequencies))
        position = order.index(6)
        fader = window.faders[position]
        fader.slider.setValue(6)
        self.wait(lambda: transport.state.settings.bands[6].gain_db == 3)
        fader.details.click()
        detail_window, fields, detail = window.band_windows[6]
        self.wait(lambda: detail.analysis is not None and detail.table.rowCount() == 1)
        self.assertEqual(detail_window.windowTitle(), "Band 7 Filter")
        self.assertEqual(len(detail.response_lines[0]), 1)
        self.assertEqual(len(detail.poles.getData()[0]), 2)
        fields.kind.setCurrentIndex(fields.kind.findData("lowpass"))
        fields.frequency.setValue(300)
        fields.apply.click()
        self.wait(lambda: window._filter_order.index(6) != position)
        new_position = window._filter_order.index(6)
        fader = window.faders[new_position]
        self.assertFalse(fader.adjusts_gain)
        self.assertFalse(fader.slider.isEnabled())
        self.assertEqual(fader.frequency.value(), 300)
        self.assertEqual(detail_window.windowTitle(), "Band 7 Filter")
        self.assertFalse(fader.kind.model().item(fader.kind.findData("fir_lowpass")).isEnabled())
        dial = fader.frequency_multiplier
        center = dial.rect().center()
        QTest.mousePress(dial, Qt.MouseButton.LeftButton, pos=center)
        QTest.mouseMove(dial, center - QPoint(0, 6))
        self.wait(lambda: fields.band.frequency_hz > 8000)
        self.assertEqual(window._filter_order.index(6), new_position)
        QTest.mouseRelease(dial, Qt.MouseButton.LeftButton, pos=center - QPoint(0, 6))
        self.wait(lambda: window._filter_order.index(6) == 6)
        self.assertEqual(detail_window.windowTitle(), "Band 7 Filter")
        fields.kind.setCurrentIndex(fields.kind.findData("fir_lowpass"))
        fields.apply.click()
        self.assertTrue(fields.notice.isVisible())
        self.assertEqual(transport.state.settings.bands[6].kind, "lowpass")

        window.sidebar_toggle.click()
        self.assertTrue(window.sidebar.isVisible())
        self.assertEqual(window.sidebar.count.text(), "7 / 7")
        window.sidebar.expand.click()
        self.assertIs(window.sidebar.parentWidget(), window.analysis_window)
        self.assertEqual(window.inspection.tabs.currentIndex(), 0)
        self.assertTrue(window.analysis_window.isVisible())
        self.wait(lambda: window.inspection.analysis is not None
                  and len(window.inspection.analysis.sections) == 7)
        self.assertEqual(len(window.inspection.response_lines[0]), 8)
        self.assertIn("7 filters", window.inspection.status.text())
        window.analysis_window.close()
        self.assertFalse(window.analysis_window.isVisible())
        self.assertTrue(window.sidebar.isVisible())
        self.assertIsNot(window.sidebar.parentWidget(), window.analysis_window)
        fields.remove.click()
        self.wait(lambda: window.add_band.isEnabled() and len(window._displayed_bands) == 6)
        self.assertNotIn(6, window.band_windows)

    def test_quick_filter_edits_keep_the_three_startup_labels_through_reordering(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        self.wait(lambda: window.faders[0].kind.isEnabled() and window.inspection.analysis is not None)
        window.sidebar_toggle.click()
        bass = window.faders[0]
        self.assertEqual(bass.title.text(), "BASS")
        bass.slider.setValue(8)
        self.wait(lambda: transport.state.settings.bands is not None and window._bands[0].gain_db == 4)
        self.assertEqual([fader.title.text() for fader in window.faders[:3]], ["BASS", "MID", "TREBLE"])
        bass.details.click()
        detail_window = window.band_windows[0][0]
        bass.frequency.setValue(6200.5)
        self.wait(lambda: window._filter_order == (1, 2, 0))
        bass = window.faders[2]
        self.assertEqual(bass.title.text(), "BASS")
        self.assertEqual(bass.frequency.value(), 6200.5)
        self.assertEqual(window.sidebar.rows[2][1].text(), "Bass")
        self.assertEqual(detail_window.windowTitle(), "Bass Filter")
        self.assertEqual(window.inspection.band_editor.table.verticalHeaderItem(2).text(), "Bass")

        bass.kind.setCurrentIndex(bass.kind.findData("highpass"))
        self.wait(lambda: not bass.adjusts_gain)
        self.assertEqual(bass.frequency.value(), 6200.5)
        self.assertTrue(bass.frequency.isVisible())
        self.assertFalse(bass.slider.isEnabled())
        self.assertTrue(bass.gain_missing.isVisible())
        self.assertTrue(bass.parameter_row.isVisible())
        self.assertEqual(bass.parameter_caption.text(), "Q")
        self.assertEqual(transport.state.settings.bands[0].q, 1)
        self.assertIn("Bass · High-pass", window.inspection.parameters.text())
        bass.parameter.setValue(1.45)
        self.wait(lambda: transport.state.settings.bands[0].q == 1.45)
        bass.kind.setCurrentIndex(bass.kind.findData("butter_highpass"))
        self.wait(lambda: bass.parameter_caption.text() == "Order")
        bass.parameter.setValue(6)
        self.wait(lambda: transport.state.settings.bands[0].order == 6)

    def test_hover_scroll_on_frequency_dial_crosses_decades_and_preserves_the_band(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.load()
        window = self.window
        bass = window.faders[0]
        self.wait(bass.frequency.isEnabled)
        self.assertFalse(bass.parameter_row.isVisible())
        bass.frequency.setValue(999)
        self.wait(lambda: transport.state.settings.bands is not None
                  and transport.state.settings.bands[0].frequency_hz == 999)
        dial = bass.frequency_value
        dial.clearFocus()

        def scroll(control):
            pos = control.rect().center()
            event = QWheelEvent(pos, control.mapToGlobal(pos), QPoint(), QPoint(0, 120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(control, event)

        scroll(dial)
        self.assertEqual(bass.frequency_controls.value_text.text(), "1.00")
        self.assertEqual(bass.frequency_controls.multiplier_text.text(), "×1,000")
        scroll(dial)
        self.assertEqual(bass.frequency.value(), 1010)
        self.assertFalse(dial.hasFocus())
        self.assertEqual(window._filter_order, (0, 1, 2))
        self.wait(lambda: window._filter_order == (1, 0, 2))
        self.assertEqual(window.faders[1].title.text(), "BASS")

        slider = window.faders[1].slider
        slider.clearFocus()
        scroll(slider)
        self.wait(lambda: transport.state.settings.bands[0].gain_db > 0)
        before_drag = slider.value()
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        handle = slider.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                              QStyle.SubControl.SC_SliderHandle, slider).center()
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=handle)
        QTest.mouseMove(slider, handle - QPoint(0, 12))
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=handle - QPoint(0, 12))
        self.wait(lambda: transport.state.settings.bands[0].gain_db > before_drag / 2)

    def test_equalizer_resizes_controls_and_reflows_frequency_entry(self):
        import student_dsp

        self.start(student_dsp, with_window=True)
        window = self.window
        self.wait(window.add_band.isEnabled)
        window.palette_actions["retro_crt"].trigger()
        window.resize(1920, 1080)

        strip = window.fader_strip
        master = window.gains["master"]
        fader = window.faders[0]
        frequency = fader.frequency_controls
        self.wait(lambda: frequency.readout.x() > frequency.knobs.x()
                  and master.height() == strip.height())
        left = strip.mapTo(window, QPoint()).x()
        right = master.mapTo(window, QPoint(master.width(), 0)).x()
        self.assertEqual(left, window.spectrum.mapTo(window, QPoint()).x())
        self.assertEqual(window.eq_controls.width(), right - left)
        self.assertEqual(master.height(), strip.height())
        wide_controls = (fader.slider.height(), frequency.value_dial.width(), fader.spin.width())

        window.resize(1120, 720)
        self.wait(lambda: frequency.readout.x() == frequency.knobs.x()
                  and strip.horizontalScrollBar().maximum() == 0)
        compact_controls = (fader.slider.height(), frequency.value_dial.width(), fader.spin.width())
        self.assertTrue(all(wide > compact for wide, compact in zip(wide_controls, compact_controls)))
        self.assertLess(strip.height(), 240)
        window.resize(2400, 1080)
        window._apply_bands(window._bands + tuple(BandSettings(0, hz, 1) for hz in (80, 480, 2800, 7800)))
        self.wait(window.faders[-1].isVisible)
        self.assertEqual(strip.horizontalScrollBar().maximum(), 0)
        window.resize(960, 720)
        self.wait(lambda: strip.horizontalScrollBar().maximum() > 0
                  and strip.viewport().height() == strip.widget().height())
        self.assertGreater(strip.horizontalScrollBar().maximum(), 0)
        self.assertEqual(strip.viewport().height(), strip.widget().height())

    def test_looped_audition_wraps_and_keeps_both_spectra(self):
        fake = FakeDSP("eq", "spectrum", "music_spectrum")
        sf.write(self.path, np.tile(self.dry, (3, 1)), 48_000, subtype="FLOAT")
        transport = self.start(fake, with_window=True)
        self.load()
        self.window.spectrum.mode.setCurrentText("Music")
        start, end = BLOCK_FRAMES, 11 * BLOCK_FRAMES
        transport.send("loop", (start, end))
        self.wait(lambda: transport.state.loop == (start, end))
        self.play()
        stream = self.outputs[-1]
        transport.send("audition", True)
        self.wait(lambda: transport.state.audition_original)
        for _ in range(8):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: self.window.spectrum.shown is not None
                  and self.window.spectrum.shown.music is not None)
        spectrum = self.window.spectrum
        spectrum.difference.setChecked(True)
        np.testing.assert_array_equal(spectrum.delta.getData()[1], [-4] * 3)
        for _ in range(2):
            self.pump(BLOCK_FRAMES)
        self.assertEqual(transport.state.position, end)
        np.testing.assert_array_equal(stream.pump(BLOCK_FRAMES), self.dry[start:start + BLOCK_FRAMES])
        self.wait(lambda: transport.state.position == start + BLOCK_FRAMES)
        self.assertTrue(stream.active)
        self.assertEqual(len(self.outputs), 1)

    def test_fir_audition_aligns_original_with_filter_delay(self):
        import student_dsp

        source = np.zeros((2 * BLOCK_FRAMES, 1))
        source[200, 0] = 1
        sf.write(self.path, source, 48_000, subtype="DOUBLE")
        transport = self.start(student_dsp)
        self.load()
        settings = EqualizerSettings(master_gain_db=0, bands=(
            BandSettings(0, 6000, None, "fir_lowpass", taps=65),
        ))
        transport.send("settings", settings)
        self.wait(lambda: transport.state.snapshot is not None
                  and transport.state.snapshot.target_settings == settings)
        transport.send("audition", True)
        self.play()
        original = self.pump(BLOCK_FRAMES)[:, 0]
        self.assertEqual(int(np.argmax(original)), 232)
        self.assertEqual(float(original.sum()), 1)
        transport.send("stop")
        transport.send("audition", False)
        self.wait(lambda: transport.state.mode == "Stopped")
        self.play()
        processed = self.pump(BLOCK_FRAMES)[:, 0]
        self.assertEqual(int(np.argmax(processed)), 232)
        taps = transport.state.snapshot.target_design.fir_taps[0]
        np.testing.assert_allclose(processed[200:265], taps, atol=1e-7)

    def test_music_window_config_and_seekable_test_sources(self):
        import student_dsp

        transport = self.start(student_dsp, with_window=True)
        self.window.source.setCurrentText("Pink noise")
        self.wait(lambda: transport.state.info is not None and transport.state.info.name == "Pink noise")
        self.assertIsNone(transport.state.info.path)
        self.assertFalse(self.window.export.isEnabled())
        spectrum = self.window.spectrum
        spectrum.mode.setCurrentText("Music")
        spectrum.fft_size.setCurrentIndex(spectrum.fft_size.findData(16384))
        spectrum.averaging.setCurrentIndex(spectrum.averaging.findData(500))
        self.play()
        for _ in range(16):
            self.pump(BLOCK_FRAMES)
        self.wait(lambda: spectrum.shown is not None and spectrum.shown.music is not None)
        self.assertEqual(spectrum.shown.music_config.fft_size, 16384)
        self.assertEqual(spectrum.shown.music_config.smoothing_ms, 500)
        self.window.source.setCurrentText("Sine sweep")
        self.wait(lambda: transport.state.info.name == "Sine sweep")
        transport.send("seek", 48_000)
        self.wait(lambda: transport.state.position == 48_000)

    def test_bad_output_shape_stops_and_original_requires_explicit_selection(self):
        fake = FakeDSP("eq", malformed=True)
        transport = self.start(fake)
        self.load()
        transport.send("play")
        self.wait(lambda: transport.state.error)
        self.assertIn("shape", transport.state.message)
        self.assertTrue(transport.state.processed)
        self.assertFalse(self.outputs)
        transport.send("processed", False)
        self.wait(lambda: not transport.state.processed)
        self.play()
        np.testing.assert_array_equal(self.pump(BLOCK_FRAMES), self.dry[:BLOCK_FRAMES])

    def test_rejected_settings_restore_controls_without_resetting(self):
        fake = FakeDSP("eq")
        transport = self.start(fake, with_window=True)
        self.load()
        self.wait(lambda: transport.state.snapshot is not None
                  and self.window.gains["bass"].isEnabled())
        self.window.gains["bass"].spin.setValue(11)
        self.wait(lambda: "Test settings rejected" in self.window.backend.full_text)
        self.assertEqual(self.window.gains["bass"].spin.value(), 0)
        self.assertEqual(transport.state.snapshot.revision, 0)
        self.assertEqual(fake.engines[0].calls.count("reset"), 1)

    def test_underrun_resets_at_consumed_position_and_shutdown_closes_device(self):
        fake = FakeDSP("eq")
        transport = self.start(fake)
        self.load()
        self.play()
        self.pump(BLOCK_FRAMES)
        first = self.outputs[-1]
        silent = first.pump(BLOCK_FRAMES, underflow=True)
        self.assertFalse(silent.any())
        self.wait(lambda: len(self.outputs) == 2 and self.outputs[-1].active)
        self.assertTrue(first.closed)
        self.assertEqual(transport.state.position, BLOCK_FRAMES)
        self.assertEqual(fake.engines[0].calls.count("reset"), 2)
        transport.close()
        transport.thread.join(3)
        self.assertTrue(self.outputs[-1].closed)

    def test_70000_hz_file_handles_a_large_callback_and_recovers_with_more_buffering(self):
        samples = np.linspace(-0.5, 0.5, 24 * BLOCK_FRAMES)
        sf.write(self.path, samples, 70_000, subtype="DOUBLE")
        transport = self.start()
        self.load()
        self.play()
        first = self.outputs[-1]
        self.assertEqual(first.info.sample_rate, 70_000)
        initial_frames = 5 * BLOCK_FRAMES
        initial = self.pump(initial_frames)
        np.testing.assert_allclose(initial[:, 0], samples[:initial_frames], atol=1e-7)

        self.assertFalse(first.pump(BLOCK_FRAMES, underflow=True).any())
        self.wait(lambda: len(self.outputs) == 2 and self.outputs[-1].active)
        recovered = self.outputs[-1]
        self.assertTrue(recovered.pipe.recovery)
        self.assertGreater(recovered.pipe.queue_blocks, first.pipe.queue_blocks)
        self.assertEqual(recovered.info.sample_rate, 70_000)
        self.assertEqual(transport.state.position, initial_frames)
        retry_frames = 8 * BLOCK_FRAMES
        resumed = self.pump(retry_frames)
        np.testing.assert_allclose(resumed[:, 0], samples[initial_frames:initial_frames + retry_frames], atol=1e-7)

    def test_export_measures_complete_render_and_rerenders_after_clipping(self):
        fake = FakeDSP("eq", "levels")
        fake.clipping = True
        transport = self.start(fake)
        self.load()
        self.wait(lambda: transport.state.snapshot is not None)
        destination = self.path.with_name("out.wav")
        transport.send("export", destination)
        self.wait(lambda: not transport.export_results.empty())
        clipping = transport.export_results.get_nowait()
        self.assertTrue(clipping.clipping, clipping.error)
        self.assertFalse(destination.exists())
        self.assertEqual(fake.measured[0][1].shape, self.dry.shape)
        self.assertNotEqual(fake.measured[0][0], fake.engines[0].owner)
        fake.clipping = False
        request = replace(clipping.request, settings=EqualizerSettings(master_gain_db=-15))
        transport.send("export_request", request)
        self.wait(lambda: not transport.export_results.empty())
        result = transport.export_results.get_nowait()
        self.assertEqual(result.error, "")
        self.assertFalse(result.clipping)
        self.assertEqual(len(fake.engines), 3)
        self.assertEqual(fake.engines[2].current.target_settings.master_gain_db, -15)
        self.assertEqual(fake.engines[0].current.target_settings.master_gain_db, -12)
        self.assertEqual(sf.info(destination).subtype, "PCM_24")
        rendered, rate = sf.read(destination, always_2d=True)
        self.assertEqual(rate, 48_000)
        self.assertEqual(rendered.shape, self.dry.shape)
        self.assertTrue((rendered == 0.125).all())

    def test_adapter_rejects_invalid_capability_declaration(self):
        with self.assertRaisesRegex(DSPProcessingError, "Live updates require EQ"):
            Backend(FakeDSP("live_updates"))


if __name__ == "__main__":
    unittest.main()
