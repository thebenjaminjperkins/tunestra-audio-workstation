# Student DSP integration

The application discovers the side-effect-free `student_dsp` package and checks `API_VERSION = "1.0"`. The bundled backend advertises EQ, live updates, Raw and Music spectra, filter analysis, configurable bands and Music settings, master comparison, and sample levels. Discovery imports only `student_dsp`. Expose functions from a side-effect-free module if you later move them from a standalone script. [Authoritative DSP/UI contract](DSP_UI_CONTRACT.md)

The backend exposes the engine factory, `compute_spectrum`, `compute_master_compensated_spectrum`, `create_music_spectrum_analyzer`, `analyze_filter`, and `measure_levels`. [Bundled backend](../student_dsp/__init__.py)

## Where the application calls each method

| Function or method | Call site and owner | Input and result |
| --- | --- | --- |
| `capabilities()` | `Backend.discover` on the playback worker at startup | A `frozenset[str]` of supported capabilities from the contract. |
| `create_engine(sample_rate, channels, settings)` | `Transport._create_engine` on the playback worker. `ExportJob._render` creates an independent engine on the export worker. | Rate in Hz, channel count 1 or 2, and preset or configurable band settings. A new engine has revision 0 and starts at rest. |
| `engine.configure(settings)` | `Transport._cmd_settings` on the playback owner, between blocks. | A complete `EqualizerSettings` record. Returns an `EngineSnapshot` for the accepted target. Rejected changes must leave state intact. |
| `engine.process_block(samples)` | `Transport._produce` on the playback owner. `ExportJob._render` on its own engine and worker. | A read-only, finite, C-contiguous `float64` array shaped `(frames, channels)`. Normal blocks are up to 1024 frames. Return the same shape, dtype, channel order, and frame alignment. Include master exactly once, including with bypass. |
| `engine.reset()` | `Transport._create_engine` and `Transport._reposition` on load, seek, stop, stream discontinuity, and paused non-live settings changes. `ExportJob._render` at the start of each export. | Clear history, preserve configured target and revision, and settle any transition. Returns `None`. A pause/resume with no changes or discontinuity retains history and queued frames. |
| `engine.snapshot()` | `EngineAdapter` and `Transport` on the engine owner. | `EngineSnapshot` with target settings, transition flag, audio format, revision, and ordered coefficient and latency metadata. |
| `compute_spectrum(samples, sample_rate, config)` | `AnalysisWorker._display` on the analysis worker, after matching frames reach their estimated output time. | Exactly `(4096, channels)` samples per call, a rate in Hz, and periodic Hann configuration. Input and processed output get separate calls when both signals exist. Return `(2049,)` frequency bins in Hz and `(2049, channels)` one-sided peak amplitude dBFS. |
| `compute_master_compensated_spectrum(samples, sample_rate, config, master_gain_db)` | `AnalysisWorker._display` on the analysis worker, for a processed Raw window with a known master gain. | Same inputs and result as Raw with the additional settled gain in dB. Remove that gain in the analysis before flooring the displayed values. |
| `create_music_spectrum_analyzer(sample_rate, channels, config)` | `AnalysisWorker._music_display` creates and owns the instance. | A fresh `MusicSpectrumAnalyzer` with no temporal history. See the Music display contract below. |
| `analyze_filter(snapshot, frequencies_hz)` | `AnalysisWorker._inspect` on the analysis worker, for a new engine or target revision. | Immutable target snapshot and increasing `float64` grid in Hz within Nyquist. Return section and combined responses on that exact grid, with magnitude in dB, unwrapped phase in radians, and section roots in `complex128`. Effective response includes bypass and master settings. |
| `measure_levels(samples)` | `AnalysisWorker._display` for consumed output. `ExportJob._render` measures the entire rendered output in a separate call on the export worker. | Nonempty `(frames, channels)` array. Return per-channel linear sample peak and RMS, their dBFS equivalents, and `over_full_scale` flags. Export can pass a read-only array backed by a temporary file. |

Return arrays that remain valid after subsequent calls and treat published arrays as immutable. Each playback or export engine has a single owner. The module-level analysis functions are independent of engine state. `measure_levels` can be called on both the analysis and export workers at the same time.

## Playback and display behavior

The PortAudio callback copies queued audio into the device buffer and publishes bounded consumption notices. The playback worker handles decoding and processing. The analysis worker receives notices after their estimated DAC times. Its windows contain adjacent input/output frames from one generation and revision. Slow display work can be dropped, and a seek, stop, load, or stream reset invalidates prior generations. Inspection work is reused across a reset at the same engine revision. Hardware alignment is approximate.

Paused playback holds the last displayed spectrum. A seek or stop clears it. An underrun emits silence. The worker drains submitted output, resets the engine at the next source frame, and attempts to restart. File playback uses the host's callback period and sizes its queue by sample rate. Recovery uses a larger queue and the host's high-latency setting. Repeated underruns leave transport paused with an error identifying driver underruns or queue starvation. If processed playback fails, the application stops that stream and reports the failure. Choosing **Original only** is a separate user action.

Without `live_updates`, pausing is required before configuring the engine. The worker resets after a successful configure so resumed playback starts with the accepted target. With live updates, the application sends compatible changes between blocks and lets the backend manage the transition. Already queued blocks play in order. Configurable band edits can run live when the effective FIR latency stays fixed. The legacy fixed preset's Mid Q and changes to FIR latency require pausing.

## System audio

The AI-generated [PipeWire backend](../audio/system_audio.py) owns the temporary capture sink and native stream processes. It supplies the same read-only `float64` audio blocks as file playback, at 48 kHz stereo. The transport feeds the existing EQ and analysis owners. PipeWire handles any conversion to and from device formats. The capture and playback processes target distinct nodes and request that the session manager prevent fallback or automatic relinking. [PipeWire stream routing properties](https://docs.pipewire.org/page_man_pipewire-props_7.html#session_manager_props)

Starting live playback prefills the existing bounded output queue. Pause, Stop, and output-device changes stop both streams and invalidate prior analysis. The capture sink remains available while System audio is selected. Switching to File or shutting down unloads the app-owned sink. Display timing uses an estimate based on the requested PipeWire latency.

The app picker groups playback streams by application identity. It moves only the selected application's streams and follows replacement streams on a routing thread. Disconnecting restores streams still assigned to our capture sink to their original outputs when available. Changing the listening output restarts capture without releasing the application's route.

The [Windows process loopback backend](../audio/windows_app_audio.py) supplies 48 kHz stereo blocks for the selected app’s process tree. Both A/B signals use the same WASAPI output stream and the transport’s existing crossfade. A helper process temporarily lowers only the selected app’s render session levels. It restores levels it still owns when capture stops or the controlling process exits. Capture undoes that attenuation before delivering frames to DSP and rejects packets above the expected level.

On older Windows builds, the [WASAPI endpoint backend](../audio/windows_audio.py) captures the playback mix at its native sample rate and uses the first two channels for multichannel devices. **Analysis only** consumes processed blocks without opening an output stream. Monitoring uses a distinct endpoint and the bounded playback queue. If the endpoint rejects the capture format, analysis continues without output.

## Music and master comparison

The worker passes `MusicSpectrumConfig` with a periodic Hann window, 12 bands per octave, and a −120 dB floor. The defaults are 8192 frames and a 150 ms time constant. With `configurable_music`, users can choose larger FFT windows and different time constants. The analyzer normalizes FFT power for the window, sums it into bands centered relative to 1 kHz, and splits any bin crossed by a band edge by frequency coverage. It smooths linear band power before converting to decibels relative to a full-scale sine’s mean-square power of 0.5. The result uses `summed_band_power_db_re_full_scale_sine` scaling. The graph has fixed −120 to +12 dB limits and a logarithmic 20 Hz to 20 kHz view capped at Nyquist.

`analyze(original, output, start_frame, master_gain_db)` receives aligned, read-only arrays of shape `(config.fft_size, channels)`. `output` is absent during original-only playback. Each instance receives ordered, possibly overlapping windows. Use the difference between successive `start_frame` values and the sample rate to advance smoothing. The worker starts a fresh instance when the source, position, stream continuity, analyzer configuration, or engine revision changes. Return finite `float64` arrays shaped `(bands, channels)` on a common, strictly increasing grid of positive band-center frequencies at or below Nyquist.

Advertise `master_compensated_spectrum` once the Raw compensation function is ready. It requires EQ and Raw spectrum. With both optional capabilities enabled, Music also receives `master_gain_db` for windows with one known, steady master setting. Return a separate `master_compensated_db` array for those windows. Keep its smoothing history separate from the uncompensated trace and clear that history when the gain is unknown. Return `None` for the compensated trace when the window spans a transition or lacks processed audio. A/B level matching applies attenuation to the listening signal only. Peak measurement follows the listening signal, and spectrum analysis and export use the original and processed signals.

## Student-owned work

- Verify the numerical DSP behavior and audio transitions with your own validation.

The application adapter validates record types, metadata, array shape and dtype, normalized coefficient layout, and finite values. Application tests check dispatch, state boundaries, display staleness, and I/O with predetermined fixtures.
