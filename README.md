# DSP Equalizer

DSP Equalizer is a native Qt Widgets application for playing local mono and stereo audio and inspecting an equalizer with up to seven configurable bands. The repository includes the application and the interface the DSP backend implements. [DSP/UI contract](docs/DSP_UI_CONTRACT.md) · [Integration guide](docs/INTEGRATION.md)

## Install and run

Use a 64-bit Python installation. Python 3.11 is a good starting point. Run the commands for your platform from the repository directory. Create a fresh virtual environment on each platform. If you share a checkout between Windows and Linux, use a different environment directory for each.

### Windows (PowerShell)

Use x64 Python on Windows. The `sounddevice` wheel includes PortAudio, and `requirements.txt` installs the Windows capture and mixer bindings. [sounddevice installation guide](https://python-sounddevice.readthedocs.io/en/latest/installation.html)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

### Linux

Install your distribution’s Python virtual environment support and PortAudio runtime. On Debian or Ubuntu, use `sudo apt install python3-venv libportaudio2`. If Qt reports a missing `xcb` dependency on X11, check the Qt Linux requirements. [Qt for Linux requirements](https://doc.qt.io/qtforpython-6/overviews/qtdoc-linux-requirements.html)

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

File playback, microphone capture, WAV export, and system audio are available on Windows and Linux. DSP Equalizer opens with **System audio** when the platform backend is available and falls back to **File** otherwise.

If the status bar reports a missing Python module such as `scipy`, rerun the install command and launch the app using the same virtual environment interpreter.

## Play a file

1. Choose **File** under **Source**, then click **Open File** and select a nonempty mono or stereo file. WAV works through SoundFile. MP3 availability depends on the libsndfile build loaded by SoundFile.
2. Choose **System default** or a named playback device. The device must accept the file’s original sample rate and channel count.
3. Use **Play**, **Pause**, **Stop**, and the seek slider to navigate. Press **Ctrl+O** to open a file or **Ctrl+Space** to play or pause.

The bundled DSP backend supports live EQ and bypass. Select **Original only** to play at the file’s level. Changing the playback signal pauses a file at the current position.

## Play system audio on Windows

On Windows 11, you can compare the original and filtered sound from a playing app on the same headphones or speakers.

1. Start audio in Spotify, a browser, or another app and choose **System audio** under **Source**.
2. Select the app under **Playing app** and your headphones or speakers under **Output**. Click **Refresh** if the app is missing, then click **Connect and Play**.
3. Switch between **Original only** and **Processed EQ** while it plays. The **A–B** controls offer the same comparison with optional level matching.

While connected, DSP Equalizer lowers the selected app’s direct Windows mixer level by 80 dB and compensates for it in the captured signal. **Disconnect**, **Pause**, **Stop**, switching sources, and closing DSP Equalizer restore its previous level. Changing the selected app’s mixer level during the session ends the connection so your new level takes effect. Windows shared-mode audio converts the playback format to match the output device. [Microsoft per-process loopback sample](https://learn.microsoft.com/en-us/samples/microsoft/windows-classic-samples/applicationloopbackaudio-sample/)

On earlier Windows builds with endpoint loopback, **System audio** displays **Capture from** and **Start Capture**. Choose a playback device and **Analysis only** to view the mix, or choose a separate **Output** to hear processed audio and use the same A/B controls.

## Play system audio on Linux

System audio uses a Linux PipeWire session with its PulseAudio compatibility service and the `pactl` and `pw-cat` commands. [PipeWire PulseAudio compatibility](https://docs.pipewire.org/page_module_protocol_pulse.html)

1. Start playback in Spotify or another app. DSP Equalizer opens with **System audio** when PipeWire capture is available and falls back to **File** otherwise.
2. Choose the app under **Playing app** and your speakers or headphones under **Output** in the same panel. Click **Refresh** if you started playback after opening the picker.
3. Click **Connect and Play**. Use **Disconnect** to restore the app's previous output. You can switch **Output** while connected.

Pause, Stop, switching sources, and closing DSP Equalizer also restore routes the app moved. The picker lists apps with playback streams visible to PipeWire’s PulseAudio service. For manual routing, send audio to **DSP Equalizer Capture** in the desktop mixer and press **Play** with no app selected in the picker. Capture runs in stereo at 48 kHz. [System-audio backend](audio/system_audio.py)

## Analyze a microphone

1. Choose **Microphone** under **Source** and select an available **Input**.
2. Click **Start Capture**. The EQ and visualizers use the microphone signal at the input device's default sample rate.
3. To hear the microphone, choose an **Output** and enable **Monitor through output**. Monitoring starts off each time you select a microphone. Use headphones when monitoring.

**Pause Capture** and **Stop** release the microphone. Selecting a different input stops the current capture until you click **Start Capture** again. If the output cannot monitor the signal, the visualizers continue receiving microphone audio.

## Configure and inspect the EQ

The equalizer starts with a 250 Hz low shelf (**Bass**), a 1 kHz bell (**Mid**), and a 4 kHz high shelf (**Treble**). Drag the gain fader or either frequency dial, or hover and scroll to adjust it. The frequency dials set the value and decade multiplier. You can also type an exact value into the **Hz** readout. The current filter type determines which extra control appears (**Q**, **Order**, or **Taps**). Gain is available for bells and shelves. Click **+ Band** to design and add a filter, up to seven total. Click **Details** for the full settings and plots of the filter’s response, poles, and zeros.

The slider cards, sidebar, and filter analysis list bands from lowest to highest frequency. Each band keeps its name when its settings change or it moves in that order. A card stays in place while you drag or scroll its frequency dials, then moves into order when you finish. In **Filter Analysis**, **Reset zoom** restores the full frequency range for the response and phase or group-delay plots.

Click **Filters** to expand the sidebar with a list of bands and a preview of their combined EQ response. Use **Pop out** to open the sidebar beside the full-system plots in **Filter Analysis**. Close the window or click **Dock** to return the sidebar to the main window.

Band edits apply during playback when they preserve FIR delay. **Reset EQ** restores the three-band preset. **Band table…** opens the full table for editing several bands together.

**Presets** includes seven-band **Flat**, **Spoken Word**, **Bass Booster**, **Bass Reducer**, **Vocal Clarity**, **Warm**, **Bright**, and **Loudness**. Choose **Flat** to start with seven neutral bands, or use **Reset EQ** to return to the three startup bands. When you load a factory preset, bands at or above the current source’s Nyquist limit are disabled. **60 Hz Notch** is a single-band utility. Use **Save current bands…** to store a named preset locally. Presets preserve master attenuation and bypass.

Choose bell, low or high shelf, low-pass, high-pass, notch, Butterworth low-pass or high-pass (orders 1–8), or linear-phase FIR low-pass or high-pass (15–129 odd taps). **Filter Analysis** shows magnitude, phase or group delay, poles and zeros, SOS coefficients or FIR taps, and the total FIR delay. FIR adds causal delay without changing the source duration. Original comparisons are delayed by that same amount while the FIR is active. Pause for edits that change FIR delay, including bypassing an active FIR.

## Compare original and processed audio

**Raw** shows original and processed peak amplitude in dBFS after one full 4096-frame Hann window. **Music** shows summed 1/12-octave band power relative to a full-scale sine as a continuous trace. **Music Bars** sums four neighboring Music bands into each bar and shows original and processed power side by side. In either Music mode, choose an 8192-, 16,384-, or 32,768-frame window and adjust time averaging. Select a channel, toggle either signal, or freeze the display. **Compensate Master** removes master attenuation from the displayed processed levels. **Show EQ difference** graphs processed minus original in dB for bands with enough signal.

Choose **Bass**, **Mids**, or **Treble** under **Zoom**, scroll over the plot to zoom around the pointer, or drag empty plot space to pan. **Full range** resets the view. The spectrum and difference plots share the same frequency range and cursor.

Use **Pop out** in the visualizer header to move the current view to a separate window. **Fullscreen** fills the display hosting the visualizer. Press **Esc** to return to the previous window layout, or close the pop-out to dock the visualizer in the dashboard. Playback, zoom, theme, and **Freeze** carry through each move. **Ctrl+Space** still plays or pauses in the pop-out.

Choose **Spectrogram** in the spectrum dropdown for a 12-second scrolling view. Time runs left to right, with the newest audio at **Now**. Frequency runs from low to high on a logarithmic axis, and color shows FFT-bin level in dBFS. Use **Signal** to switch between Original and Processed, **Channel** to inspect either channel, and **Freeze** to hold the view. Drag the color scale handles to adjust contrast, or hover over the image to read frequency and level. Seeking, stopping, or restarting a loop clears the history at the discontinuity.

Choose **Theme → Northern Lights** for a night-sky palette and the **Aurora** view. Bass sweeps the curtains, mids broaden the glow, and treble lights up the folds. Sustained sound builds the glow gradually, and sudden hits send smaller ripples through the sky. Aurora uses the processed signal when available and the original during original-only playback.

Choose **Theme → Retro CRT** for raised keys, recessed readouts, and curved glass. Its **Phosphor Scope** plots the audible stereo waveform with left on the horizontal axis and right on the vertical axis. A mono source shows a rolling time waveform. The trace leaves a short phosphor trail.

Choose **Theme → Sketched** for softly textured off-white paper, muted graphite, and a shaded Spectrogram. In **Contour Study**, each new ridge follows the measured spectrum from bass to treble. Older ridges fade into the page.

The spectrum dropdown keeps the measurement views available in every theme. **Theme → Classic** returns to the original palette. The app remembers the selected theme.

In **Music**, open **Loop / A–B**, seek to the desired in and out points, and click **Set loop start** and **Set loop end**. Enable **Loop**, press Play, then use **Listen to** to switch between **A · Original** and **B · Processed** while viewing both spectra. The selection applies as queued audio drains. For Music analysis to update, the passage must be at least as long as the chosen FFT window.

Enable **Match levels** to attenuate the louder A/B signal using recent RMS levels. The match applies to listening, and the spectra continue to show the original and EQ-processed signals. System audio has the same comparison under **A–B**. The status bar displays the actual listening output's sample peak. **CLIP** stays lit after an over-full-scale sample and can be clicked to clear it.

Select **Sine sweep** or **Pink noise** under **Source** for a repeatable 16-second, 48 kHz mono test. The sweep runs from 20 Hz to 20 kHz. Both test signals support seeking and looping.

**Export** renders a 24-bit PCM WAV using a separate engine at the file's original sample rate and channel count. It uses the configured EQ and master attenuation.

The app preserves a file’s sample rate and channel count throughout playback and export. Seeking, stopping, and output device changes reset filter histories, so playback starting at a new position can have an initial-rest transient. With live updates enabled, already queued audio drains in order before updated settings are audible.

## Test

Windows (PowerShell)

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Linux

```sh
.venv/bin/python -m unittest discover -v
```

The suite uses Qt offscreen, temporary audio files, a manually clocked device, and test-only DSP records. Physical playback requires testing on a machine with a compatible device. DSP correctness is verified separately by the student.
