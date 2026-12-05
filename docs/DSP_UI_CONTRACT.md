# DSP / UI Interface Contract
Version: 1.0 with optional capabilities • Project: DSP Equalizer • Date: 2026-12-03

## 1. Purpose and authority

This document defines the boundary between Benjamin's DSP implementation and the AI-built desktop application. It specifies interfaces and behavior, not DSP algorithms. The application uses PySide6, PyQtGraph, SoundFile, and sounddevice. The DSP engine depends only on ordinary Python types, NumPy arrays, and whatever numerical libraries Benjamin chooses.

The base contract covers the three-band preset. [Optional extensions](#12-optional-band-and-music-extensions) define configurable bands, FIR latency, and selectable Music analysis windows under the same API version.

MUST is required; MAY is optional. Changes to signatures, shapes, units, or ownership require a coordinated contract revision. Capability declarations allow unfinished features without substitute implementations.

The application MUST NOT import and execute the existing tutorial script if importing it calls main(), opens plots, loads files, or starts playback. Preserve that script. Benjamin can move or expose completed functions through a side-effect-free module or explicitly authorize a thin adapter.

## 2. Ownership

| Area | AI application code | Benjamin's DSP code |
| --- | --- | --- |
| UI | Windows, controls, styling, dialogs, keyboard actions | No Qt dependency |
| Sources | Decode WAV/MP3 where supported; future input-device capture | Accept sample arrays regardless of origin |
| Output | Device selection, stream lifecycle, buffering, PCM file writing | Return processed floating-point samples |
| Settings | Collect and validate values; queue commands | Validate DSP constraints; interpret gain, Q, bypass |
| Filters | Display returned coefficients | Design coefficients; normalize; manage state; apply filters |
| Live changes | Deliver settings between blocks | Smooth transitions if implemented; otherwise report unsupported |
| Spectrum | Buffer matching input/output segments; draw returned arrays | Windowing, FFT, normalization, channel policy, spectral smoothing if any |
| Filter inspection | Choose requested grid; plot/table returned results | Magnitude/phase response; poles and zeros |
| Levels | Display returned levels; handle export choices | Peak/RMS calculations, master gain, clipping flag |
| Export | Independent export job and file dialog | Same DSP engine with fresh state and fixed settings |

AI MUST NOT write FFT/windowing code, filter equations, gain conversion, filter state logic, transition algorithms, response calculations, root calculations, normalization/limiting, or numerical DSP tests in Benjamin's implementation area. It MAY define shared records/protocols and explicit NotImplementedError stubs. No example implementation may silently become the production backend.

## 3. Modules

Suggested structure (names can adapt to an existing repository):

- contracts.py: shared records, protocol definitions, exceptions; AI may create.
- student_dsp/: Benjamin's implementation; AI must not change without explicit authorization.
- dsp_adapter.py: capability discovery and shape/type checking; delegates only.
- audio/: file/device I/O, transport, bounded buffers, export orchestration.
- ui/: PySide6 views, PyQtGraph rendering, themes.
- tests/: AI tests of application behavior against explicit fake backends.
- docs/DSP_UI_CONTRACT.md: this contract.

The adapter MUST NOT invent numerical results to satisfy missing methods.

## 4. Common data rules

- Audio arrays: NumPy float64, C-contiguous, finite, shape (frames, channels).
- Mono is (frames, 1); stereo is (frames, 2). Version 1 supports only mono/stereo.
- Each row represents one sampling instant. Filters operate along axis 0.
- Sample rate: positive integer Hz. No resampling in version 1. Device incompatibility produces an actionable error.
- Full-scale sample amplitude reference is 1.0. Values outside [-1, 1] may exist after decoding or DSP and MUST NOT be silently clipped or normalized by the adapter.
- Every returned audio block has exactly the input shape, sample rate, and channel order.
- Caller owns input arrays. DSP MUST NOT modify them. Returned arrays must remain valid after subsequent calls.
- Shared record fields and NumPy arrays are treated as immutable. An ownership transfer or copy is required before reuse across threads.
- Positions and lengths are integer frames, not interleaved scalar sample counts.
- Coefficients are float64 SOS arrays of shape (sections, 6), ordered [b0,b1,b2,a0,a1,a2], with a0 = 1.
- Complex roots/response arrays are complex128.
- Initial processing latency is zero added frames: causal IIR behavior includes frequency-dependent phase delay, but no explicit lookahead/buffering delay. A future engine with added latency requires a contract revision for alignment.

## 5. Shared records

Use frozen dataclasses with the following fields. NDArray names below mean numpy.typing.NDArray with the stated dtype. No DSP calculations belong in these record definitions.

### Settings

BandSettings:
- gain_db: float
- frequency_hz: float
- q: float | None

EqualizerSettings:
- bass: BandSettings
- mid: BandSettings
- treble: BandSettings
- master_gain_db: float
- bypass: bool

Defaults:
- Bass: gain 0 dB, frequency 250 Hz, q None.
- Mid: gain 0 dB, frequency 1000 Hz, q 1.0.
- Treble: gain 0 dB, frequency 4000 Hz, q None.
- Master: -12 dB.
- Bypass: false.

Version 1 controls:
- Band gains: [-12, +12] dB, step 0.5 dB.
- Master: [-24, 0] dB, step 0.5 dB.
- Mid Q: [0.25, 4.0], default 1.0.
- Shelf frequencies and shelf slope are fixed in the UI. Shelf slope is S = 1.
- Every frequency must satisfy 0 < frequency_hz < sample_rate / 2.
- Reject unsupported sample rates/settings; do not silently change frequencies or gains.
- q is required and positive for mid; q is None for shelves.

### Engine state snapshot

FilterDesign:
- section_names: tuple[str, ...]; exactly ("bass", "mid", "treble") in version 1
- sos: float64 array, shape (3, 6); ordered as section_names

EngineSnapshot:
- revision: int; starts at 0, increments on each accepted settings change
- sample_rate: int
- channels: int
- target_settings: EqualizerSettings
- target_design: FilterDesign
- transition_active: bool

Snapshots describe TARGET coefficients, not an invented instantaneous equivalent filter during a transition. The UI labels inspection plots "Target response" while transition_active is true. Coefficients always represent the three EQ sections before master gain, even when bypass is enabled.

### Spectrum

SpectrumConfig:
- fft_size: int; default 4096, positive even integer
- window: Literal["hann"]; defines a periodic Hann window
- floor_dbfs: float; default -120.0

SpectrumResult:
- frequencies_hz: float64 array, shape (fft_size // 2 + 1,)
- magnitude_dbfs: float64 array, shape (fft_size // 2 + 1, channels)
- window: str
- fft_size: int
- scaling: Literal["one_sided_peak_amplitude_dbfs"]

Spectrum convention:
- Includes DC and Nyquist, in ascending Hz.
- Each channel is analyzed independently; no stereo averaging.
- Window coherent gain is accounted for. One-sided scaling handles DC/Nyquist separately.
- A bin-centered sine of peak amplitude 1 gives approximately 0 dBFS at its positive-frequency bin.
- floor_dbfs replaces values below the display floor, including silence. Results are finite.
- This is an amplitude spectrum, not power spectral density or sound pressure level.
- Version 1 has no spectral averaging or temporal smoothing. Add an explicit student-owned analyzer interface before introducing stateful smoothing.
- UI skips the DC bin on logarithmic plots, without changing returned analysis data.

### Filter inspection

SectionAnalysis:
- name: str
- response: complex128 array, shape (points,)
- magnitude_db: float64 array, shape (points,)
- phase_rad: float64 array, shape (points,); unwrapped
- zeros: complex128 array, shape (2,)
- poles: complex128 array, shape (2,)

FilterAnalysis:
- revision: int
- frequencies_hz: float64 array, shape (points,)
- sections: tuple[SectionAnalysis, ...]; bass, mid, treble order
- eq_response: complex128 array, shape (points,); product of the three section responses
- eq_magnitude_db: float64 array, shape (points,)
- eq_phase_rad: float64 array, shape (points,); unwrapped
- effective_response: complex128 array, shape (points,)
- effective_magnitude_db: float64 array, shape (points,)
- effective_phase_rad: float64 array, shape (points,); unwrapped

eq_* always describes the designed sections with no master gain. effective_* describes target bypass and master: bypass true means master gain only; bypass false means EQ plus master. The engine, not the UI, calculates these quantities. Floor magnitudes at -120 dB for display. Phase is computed from the complex response, not from the floored magnitude. There is no required total root polynomial; display section roots together if "All sections" is selected.

### Levels

LevelResult:
- peak: float64 array, shape (channels,); linear absolute sample peak
- rms: float64 array, shape (channels,); linear RMS
- peak_dbfs: float64 array, shape (channels,)
- rms_dbfs: float64 array, shape (channels,)
- over_full_scale: bool array, shape (channels,); true where peak > 1.0

dB levels use amplitude reference 1.0 and floor -120 dBFS. These are sample levels, not true-peak estimates. UI may latch a clipping indication until cleared; it MUST label it as sample-peak clipping risk.

## 6. Public API

The following are signatures/protocol declarations, not requested DSP implementations.

```python
API_VERSION = "1.0"

def capabilities() -> frozenset[str]: ...

def create_engine(
    sample_rate: int,
    channels: int,
    settings: EqualizerSettings,
) -> EqualizerEngine: ...

class EqualizerEngine(Protocol):
    def configure(self, settings: EqualizerSettings) -> EngineSnapshot: ...
    def process_block(self, samples: NDArray[np.float64]) -> NDArray[np.float64]: ...
    def reset(self) -> None: ...
    def snapshot(self) -> EngineSnapshot: ...

def compute_spectrum(
    samples: NDArray[np.float64],
    sample_rate: int,
    config: SpectrumConfig,
) -> SpectrumResult: ...

def analyze_filter(
    snapshot: EngineSnapshot,
    frequencies_hz: NDArray[np.float64],
) -> FilterAnalysis: ...

def measure_levels(samples: NDArray[np.float64]) -> LevelResult: ...
```

Capabilities:
- "eq": engine creation, configuration, block processing, reset, and snapshots.
- "live_updates": click-reduced live gain/bypass transitions, dependent on "eq".
- "spectrum": compute_spectrum.
- "filter_analysis": analyze_filter.
- "levels": measure_levels.

capabilities() MUST advertise only implemented features. Absence of a module is equivalent to no capabilities. A capability may be enabled later without changing UI code.

create_engine:
- Creates isolated filter histories for each channel with initial rest state.
- Validates settings and returns snapshot revision 0.
- Each playback/export job uses its own engine instance.

configure:
- Invoked between process_block calls, never concurrently with them.
- Validates the entire request before changing anything.
- Rejected requests leave settings, state, and revision unchanged.
- If settings are identical, returns current snapshot without incrementing revision.
- Without live_updates, caller must pause playback before configure; next resumed processing starts with reset state. UI makes this restriction clear.
- With live_updates, engine preserves/changes state and smooths transitions internally. UI must not interpolate coefficients, crossfade samples, or implement smoothing.
- Rapid changes may be coalesced to the latest requested settings. Revision increases only for accepted engine requests.
- Mid Q changes may require pause in version 1 even when live gain changes are supported.

process_block:
- Accepts any positive frame count with the configured channel count.
- Maintains state across calls and processes bass, mid, treble in that order.
- Applies master exactly once, after EQ; bypass retains master and skips audible EQ.
- Bypass behavior and filter history management belong to the DSP implementation.
- Does not normalize, clip, or apply an unrequested limiter.
- Engine must explicitly report unimplemented behavior rather than return a disguised passthrough.

reset:
- Clears filter histories and completes any transition at the latest target settings.
- Preserves configured settings and revision.
- Required at new files, seek, stop/restart, and audio-stream discontinuities.
- Pause/resume without a discontinuity preserves state.

compute_spectrum:
- Receives exactly config.fft_size frames, all channels.
- Stateless and independent of engine; called separately for matching pre/post segments.
- No file/device I/O, plotting, or playback.

analyze_filter:
- Receives immutable snapshot and explicit strictly increasing frequency grid within [0, Nyquist].
- Returns results for exactly that grid and the supplied revision.
- Performs all response and root calculations; UI only renders.
- Calls may run independently on snapshot data.

measure_levels:
- Accepts a nonempty block/window; returns per-channel results.
- UI uses input/output copies off the audio deadline path.
- Export measures the entire rendered output or combines exact block measurements in student-owned code, not approximate UI meter values.

## 7. Audio orchestration and threading

UI thread:
- Owns widgets only; never calls slow DSP, decoders, or device operations synchronously.
- Queues transport/settings commands and draws completed immutable results.

Processing owner:
- A single serialized execution context owns each engine.
- Every configure/reset/process/snapshot call for that engine is serialized.
- Target implementation: sounddevice callback does bounded buffer reads/writes only. A worker owns DSP and pre-fills a bounded output queue.
- On underrun, callback emits silence, records a status event, and triggers a documented discontinuity/reset path. No blocking, FFT, plotting, logging, disk I/O, or DSP construction in the callback.
- Input and processed copies go to bounded analysis buffers. Drop obsolete display work rather than block audio. Bound total queued audio to avoid unbounded latency.

Analysis worker:
- Extracts matching 4096-frame windows from pre-EQ input and post-master output.
- Calls Benjamin's spectrum/level functions at approximately 20 Hz.
- Filter inspection updates only after settings change.
- Discards stale results.

Application envelope for analysis jobs:
- generation: int; increments on file load, seek, stop/reset, source/sample-rate change
- revision: int; engine revision
- start_frame: int; source timeline position
- sample_rate: int

These envelope fields are application metadata, not FFT implementation. Cancel old queued audio on seek/settings replacement as needed. Spectrum scheduling follows output consumption and accounts for queued/device latency as far as the backend exposes it; do not show the decoder's ahead-of-playback position as the current spectrum. Display is approximate hardware alignment, not sample-accurate measurement. Discard FFT windows spanning a discontinuity; windows spanning a live settings transition may be marked "transition."

Input spectrum is original audio before EQ/master; output spectrum is what is sent to output after EQ/master. Therefore the default -12 dB master is visible in the difference. Show "Output includes master gain." Bypass comparisons retain the same master setting.

## 8. Transport and export behavior

- Load: stop, decode, validate mono/stereo/sample rate, increment generation, create/reset engine, keep requested EQ settings.
- Play: start/resume; after reaching end, next Play restarts at frame 0.
- Pause: preserve playback position and processing state; retain any unconsumed queued audio in order.
- Stop: clear queued audio and analyses, return to frame 0, reset engine, clear spectrum.
- Seek: clear queues, increment generation, reset engine, resume previous playing/paused status. Initial-rest transient is acceptable and should be documented.
- Reset EQ: bass/mid/treble to 0 dB, Q to 1; master/position unchanged.
- Device change: stop/recreate stream and reset at the actual playback position; preserve settings.
- Export: freeze settings and source, create independent engine, render from frame 0, measure levels, then write. Never reuse playback history.
- Default export: 24-bit PCM WAV at original sample rate/channels. If sample peaks exceed 1, cancel or ask user for lower master gain and rerender with the engine. No silent normalization/clipping. Playback can continue independently.
- Insufficient export capabilities: disable export and explain which are pending.

Future system input:
- Source interface supplies the same frames/channels/sample rate.
- No seek/duration controls for live sources; buffering stays bounded.
- Capture/routing/feedback avoidance is application responsibility.
- No system capture implementation is required in version 1.

## 9. Errors and incomplete work

Shared exceptions:
- DSPNotImplementedError(NotImplementedError): feature unfinished.
- DSPValidationError(ValueError): unsupported/invalid settings or data.
- DSPProcessingError(RuntimeError): computation failed or nonfinite output.

Methods provide user-readable messages. Adapter verifies API version, declared capabilities, expected types/shapes, and finite output. It does not repair coefficients or synthesize results.

If no EQ exists:
- File selection, decoding, original playback, seeking, and device selection can work.
- Label playback "Original — DSP pending."
- Master/EQ/bypass/export controls that cannot operate are disabled; do not suggest master attenuation is active.
- Spectrum and inspection independently work only when their capabilities exist.
- No fake curves, animated fake spectra, or silent substitute processing in the user application.

On runtime DSP error:
- Stop processed playback safely, discard pending blocks, show an error.
- Do not automatically fall back to unattenuated original audio.
- User may explicitly choose original-only playback.
- A device/file error does not overwrite source data or student code.

## 10. Inspection and visualization

- Main spectrum uses Left/Right selection (Mono for mono), common fixed dBFS axes, frequency log axis, labeled original/processed lines.
- Default spectrum y-range: -120 to +12 dBFS; visible overload warning for values beyond graph bounds.
- Response plots: log frequency, magnitude dB and phase radians, selected band/all bands/combined.
- "Include master" selects effective response. Default off selects designed EQ; bypass status remains explicitly visible.
- Analysis phase units are radians; any future degree display requires explicit unit conversion specification.
- Poles/zeros: equal aspect, unit circle, legend, selected section or all; no root calculations in plotting code.
- Coefficient table preserves section order and displays normalized a0 = 1.
- Sample-rate-dependent plots never display beyond Nyquist.
- Save Figure renders existing analysis data without recomputation in UI code.

## 11. Handoff and verification

AI may verify application plumbing with dedicated test fakes that return predetermined arrays/records. Test fakes must live under tests/ and must never be selected automatically by the running app. No hidden "demo DSP" fallback.

Required application checks:
- Launches without student backend or audio device.
- File loading/original playback are independently usable.
- Missing capabilities disable only dependent features.
- Wrong shapes and stale generations are handled.
- State is preserved between blocks and reset only at defined boundaries (verify calls using fake backend).
- Slider actions reach the backend without UI sample arithmetic.
- Stereo dimensions and sample rate are preserved.
- Bypass/master semantics and current response labels are correct.
- Closing window stops workers/streams cleanly.

Benjamin verifies DSP correctness, neutral response, gains, block continuity, FFT scaling, pole/zero calculations, and smoothing. AI must not write those implementations or claim they are validated when only plumbing fakes have been tested.


## 12. Optional band and Music extensions

A backend may advertise `configurable_bands` with `eq`. When
`EqualizerSettings.bands` is `None`, the base preset fields and snapshot shape
apply. Otherwise the tuple contains zero to seven `BandSettings` and replaces
the preset fields for processing. Bands retain tuple order and use section keys
`Band 1` through `Band 7`. A disabled band stays in the settings and analysis
but has a unity response and no coefficients or roots. Enabled bands require
a positive frequency below the source Nyquist limit.

The extended band record adds `enabled`, `kind`, `order`, `taps`, and an optional
`label` for display. The label travels with the band when its parameters change.
It has no effect on DSP or section keys. Presets without labels use their section keys.
Gain applies to shelf and bell filters (−12 to +12 dB). Q applies to bell,
low-pass, high-pass, and notch filters (0.25–12). The Butterworth low-pass and
high-pass filters use orders 1–8. The FIR low-pass and high-pass filters use
odd counts of 15–129 taps. The stable kind identifiers are defined in
`contracts.FILTER_TYPES`. A backend with `live_updates` accepts layout and
parameter changes during playback when the effective FIR latency stays
fixed. Effective latency changes require pausing. Master gain stays
available during live playback when the backend supports live updates.

For a configurable design, `FilterDesign.sos_counts` partitions the normalized
SOS array by band, and `fir_taps` contains one entry per band. Each FIR entry is
a one-dimensional float64 coefficient array. Other entries are `None`.
`latency_frames` is the sum of each active FIR filter's `(len(taps) - 1) // 2`
and is zero with bypass. The frame-by-channel block shape stays unchanged.
The transport delays the original comparison and A/B audition to match FIR
output, with initial-rest silence after a reset. The source timeline and
duration stay fixed.

Filter inspection returns one `SectionAnalysis` per band. Roots are
variable-length one-dimensional complex128 arrays. Group-delay arrays, when
present, use milliseconds on the requested frequency grid.
`FilterAnalysis.eq_group_delay_ms` and `effective_group_delay_ms` follow the
same master and bypass policy as the other response arrays.

A backend with `music_spectrum` may advertise `configurable_music` and accept
8192, 16384, and 32768 FFT frames and time averaging of 0, 150, 500, or 2000 ms.
Window type, bands per octave, and scaling follow the Music analyzer protocol.
The analysis worker creates a fresh analyzer when the configuration changes
and at source discontinuities, including loop wraps. The original, processed,
and optional master-compensated traces share the same frequency grid.
