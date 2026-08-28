from __future__ import annotations

import queue
import threading
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

SAMPLE_RATE = 16000  # Whisper's native rate — avoids a resampling pass
CHANNELS = 1
STREAM_CLOSE_TIMEOUT = 5.0  # seconds to wait on the OS audio layer before giving up
WRITER_JOIN_TIMEOUT = 5.0
# Named so a leak is identifiable rather than inferred from a global thread count,
# which any unrelated background work would perturb.
WRITER_THREAD = "wav-writer"


class Recorder:
    """Captures microphone audio to a WAV file on a background thread.

    Capture never blocks on downstream processing: the sounddevice callback only
    pushes into a queue, and a writer thread drains it to disk.
    """

    def __init__(self, out_path: Path, device: int | str | None = None, tap=None):
        """`tap`, if given, receives a copy of every chunk *after* it is on disk.

        It runs on the writer thread, not the audio callback, so a slow tap can never
        stall capture at the driver. It must still return promptly — anything it does
        delays the next write — so the live preview's tap only appends to a bounded
        buffer and lets its own thread do the work.
        """
        self.out_path = Path(out_path)
        self.device = device
        self._tap = tap
        self._queue: queue.Queue[np.ndarray | None] = queue.Queue()
        self._stream: sd.InputStream | None = None
        self._writer: threading.Thread | None = None
        self._frames = 0
        self.overflow_count = 0
        # True if the OS audio layer didn't release the mic within the timeout on
        # stop(). The recording itself is still safe — see stop()'s docstring.
        self.driver_unresponsive = False
        self._stopping = threading.Event()

    def _callback(self, indata, frames, time_info, status):
        # Once stop() has begun, drop buffers instead of queueing them. If the driver
        # hangs on close the stream keeps firing this callback, and without the guard
        # the queue would grow forever behind a writer that already saw its sentinel.
        if self._stopping.is_set():
            return
        if status and status.input_overflow:
            # Audio was dropped by the driver — worth telling the user rather than
            # letting a session quietly lose speech.
            self.overflow_count += 1
        self._queue.put(indata.copy())

    def _write_loop(self):
        with sf.SoundFile(
            str(self.out_path), mode="w", samplerate=SAMPLE_RATE, channels=CHANNELS, subtype="PCM_16"
        ) as f:
            while True:
                chunk = self._queue.get()
                if chunk is None:
                    break
                f.write(chunk)
                self._frames += len(chunk)
                if self._tap is not None:
                    # The recording is already safely on disk by this point. A tap that
                    # raises is a preview problem, never a reason to lose the session.
                    try:
                        self._tap(chunk)
                    except Exception:
                        self._tap = None

    def start(self) -> None:
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self._writer = threading.Thread(target=self._write_loop, daemon=True, name=WRITER_THREAD)
        self._writer.start()
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="float32",
                device=self.device,
                callback=self._callback,
            )
            self._stream.start()
        except BaseException:
            # The writer is already running and blocked on the queue, holding the WAV
            # open. Without this it leaks a thread and a file handle on every failed
            # start — and a user who keeps pressing Record after a microphone error
            # leaks one per press.
            self._stream = None
            self._queue.put(None)
            self._writer.join(timeout=WRITER_JOIN_TIMEOUT)
            self._writer = None
            self.out_path.unlink(missing_ok=True)
            raise

    def stop(self) -> float:
        """Stop capture, flush to disk, and return the recorded duration in seconds.

        PortAudio's stream.stop()/close() call into the OS audio HAL, which has been
        observed to hang indefinitely on some driver/OS combinations (no Python-level
        wait, so not even Ctrl-C can interrupt it) — a stuck recording used to freeze
        the whole process with no way out. To guarantee stop() always returns:

        1. The writer thread is told to finish (and finalize the WAV header) *first*,
           on its own thread, independent of whether the stream ever closes cleanly.
        2. Closing the stream itself runs on a daemon watchdog thread with a timeout;
           if the OS hangs, we abandon that thread (it can't be killed, only orphaned)
           and continue, flagging driver_unresponsive so the caller can warn the user.
        """
        stream = self._stream
        self._stream = None
        self._stopping.set()

        if stream is not None:
            close_finished = threading.Event()

            def _close():
                try:
                    stream.stop()
                    stream.close()
                finally:
                    close_finished.set()

            threading.Thread(target=_close, daemon=True).start()
            if not close_finished.wait(timeout=STREAM_CLOSE_TIMEOUT):
                self.driver_unresponsive = True

        # However the stream close went, no more audio is coming — let the writer
        # finalize the file so it's always a valid, playable WAV.
        self._queue.put(None)
        if self._writer is not None:
            self._writer.join(timeout=WRITER_JOIN_TIMEOUT)
            self._writer = None
        return self._frames / SAMPLE_RATE


def list_input_devices() -> list[dict]:
    return [
        {"index": i, "name": d["name"], "channels": d["max_input_channels"]}
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]
