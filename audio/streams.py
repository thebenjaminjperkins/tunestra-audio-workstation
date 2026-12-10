"""Bounded single-producer/single-consumer queues for PortAudio playback."""
from collections import deque
from dataclasses import dataclass
from math import ceil
from time import monotonic

import numpy as np

BLOCK_FRAMES = 1024
QUEUE_BLOCKS = 4
MAX_FILE_QUEUE_BLOCKS = 64


def file_queue_blocks(sample_rate, underruns):
    # Keep at least as much time buffered as four blocks at 48 kHz.
    baseline = max(QUEUE_BLOCKS, ceil(QUEUE_BLOCKS * sample_rate / 48_000))
    return min(MAX_FILE_QUEUE_BLOCKS, baseline * (1 + underruns))


@dataclass(frozen=True)
class Stamp:
    generation: int
    revision: int
    start_frame: int
    sample_rate: int


@dataclass(frozen=True)
class AudioBlock:
    stamp: Stamp
    original: np.ndarray
    output: np.ndarray
    processed: bool
    transition: bool
    eof: bool
    master_gain_db: float | None = None
    audition_original: bool = False
    listening_output: np.ndarray | None = None

    @property
    def playback(self):
        if self.listening_output is not None:
            return self.listening_output
        return self.original if self.audition_original else self.output


@dataclass(frozen=True)
class Consumed:
    block: AudioBlock
    start: int
    end: int
    audible_at: float


class PlaybackPipe:
    """Worker publishes blocks. Only the callback owns the current block and offset."""

    def __init__(self, position, *, queue_blocks=QUEUE_BLOCKS, recovery=False):
        self.queue_blocks = queue_blocks
        self.recovery = recovery
        self.queue = deque()
        self.consumed = deque(maxlen=max(32, 3 * queue_blocks))
        self.current = None
        self.offset = 0
        self.submitted = position
        self.audible = position
        self.input_done = False
        self.underrun = False
        self.underrun_reason = ""

    def fill(self, outdata, frames, delay, underflow, *, allow_silence=False):
        """Copy audio and publish notices. Return true once EOF is submitted."""
        if underflow and not (self.input_done and not self.queue and self.current is None):
            if not self.underrun:
                self.underrun_reason = "output driver reported an underrun"
                self.underrun = True
        if self.underrun:
            outdata.fill(0)
            return False
        callback_time = monotonic()
        written = 0
        while written < frames:
            if self.current is None:
                try:
                    self.current = self.queue.popleft()
                except IndexError:
                    outdata[written:].fill(0)
                    if self.input_done:
                        return True
                    if not allow_silence:
                        self.underrun_reason = "playback queue ran dry"
                        self.underrun = True
                    return False
                self.offset = 0
            block = self.current
            count = min(frames - written, len(block.output) - self.offset)
            end = self.offset + count
            outdata[written:written + count] = block.playback[self.offset:end]
            deadline = callback_time + max(0.0, delay + (written + count) / block.stamp.sample_rate)
            self.consumed.append(Consumed(block, self.offset, end, deadline))
            self.submitted = block.stamp.start_frame + end
            written += count
            self.offset = end
            if end == len(block.output):
                self.current = None
                if block.eof:
                    self.input_done = True
        return self.input_done and not self.queue and self.current is None

    def ready_notices(self, *, drained=False):
        while self.consumed and (drained or self.consumed[0].audible_at <= monotonic()):
            notice = self.consumed.popleft()
            self.audible = notice.block.stamp.start_frame + notice.end
            yield notice


def list_devices():
    import sounddevice as sd

    return tuple(
        (index, f"{device['name']} · {sd.query_hostapis(device['hostapi'])['name']}")
        for index, device in enumerate(sd.query_devices())
        if device["max_output_channels"] > 0
    )


def open_output(info, device, pipe, *, extra_settings=None, allow_silence=False):
    import sounddevice as sd

    try:
        sd.check_output_settings(device=device, channels=info.channels, dtype="float32",
                                 samplerate=info.sample_rate, extra_settings=extra_settings)

        def callback(outdata, frames, timing, status):
            done = pipe.fill(outdata, frames, timing.outputBufferDacTime - timing.currentTime,
                             not allow_silence and status.output_underflow, allow_silence=allow_silence)
            if done:
                raise sd.CallbackStop

        # PortAudio accepts float32 for device I/O; source and DSP stay float64.
        # Let the host choose its native callback period for seekable playback.
        # Live monitoring keeps its fixed period and usual device latency.
        return sd.OutputStream(device=device, channels=info.channels, dtype="float32",
                               samplerate=info.sample_rate, blocksize=BLOCK_FRAMES if info.live else 0,
                               latency="high" if pipe.recovery else None, extra_settings=extra_settings,
                               callback=callback)
    except (ValueError, sd.PortAudioError) as exc:
        raise RuntimeError(
            f"Output cannot open at {info.sample_rate:,} Hz, {info.channels} channel(s). "
            f"Choose a compatible output device or audio file. {exc}"
        ) from exc
