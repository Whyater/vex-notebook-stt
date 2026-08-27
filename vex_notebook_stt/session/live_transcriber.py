"""A running transcript shown while a session is still being recorded.

This is a **preview, not a record.** Nothing it produces is written to the database,
and none of its text ever reaches the language model that drafts the notebook entry.
When recording stops, the whole thing is discarded and the transcript that gets kept
is made from scratch out of the complete WAV by `process_audio_into_session`, with the
full-size model and the same speaker matching as always.

That separation is deliberate and load-bearing. The preview trades accuracy for speed:
a smaller model, a few seconds of audio at a time, no view of what comes next. Treating
its output as the transcript would quietly lower the quality of a document submitted
for judging. It exists so someone can see that the microphone is working and follow
along — nothing more.

Two consequences of that framing show up throughout:

* **Silence must never become words.** Asked to transcribe near-silence, Whisper
  reliably invents short stock phrases. Three gates below (an RMS floor, Whisper's own
  `no_speech_prob`, and a confidence floor) drop those, because putting words on screen
  that nobody said is exactly the failure this project already fixed once.
* **Falling behind is fine.** If transcription can't keep up, preview audio is dropped
  and the UI says so. Capture is never made to wait, and nothing is lost — the recording
  on disk is untouched and remains the source of the real transcript.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import numpy as np

from ..config import Config

SAMPLE_RATE = 16000

# How long a piece of audio to hand Whisper at once. Shorter is more responsive but
# gives the model less context and hurts accuracy; longer feels laggy.
MIN_COMMIT_SECONDS = 3.0
MAX_COMMIT_SECONDS = 12.0

# What counts as a pause worth cutting a line at. Cutting mid-word produces two
# half-sentences, so we only cut where the room actually went quiet.
#
# "Quiet" has to be measured relative to the room, not fixed in advance. A robotics
# shop with a compressor running has a noise floor an order of magnitude above a
# bedroom's — measured on a real session, a fixed 0.006 threshold sat *below* that
# room's floor and found zero pauses in two minutes, so every line ran to the hard
# ceiling instead. The threshold is placed a quarter of the way from the quiet end of
# the buffer to the loud end, which tracks whatever room it is actually in.
SILENCE_QUANTILE = 0.25
FRAME_SECONDS = 0.02
SILENCE_HOLD_SECONDS = 0.45
# Below this there is no signal at all — a disconnected or muted mic, not a quiet room.
ABS_SILENCE_RMS = 0.004
# Even quiet speech peaks well above this; nothing below it is worth asking a model about.
MIN_SPEECH_PEAK = 0.01

# Below these a segment is treated as noise rather than speech.
MAX_NO_SPEECH_PROB = 0.6
MIN_CONFIDENCE = 0.2

# Keeps a long session's status payload small; the UI only shows the tail anyway.
MAX_LINES = 60
# Hard ceiling on un-transcribed audio held in memory (~30 s). If the worker falls
# behind, the oldest preview audio is dropped rather than growing without bound.
MAX_BUFFER_SECONDS = 30.0

TICK_SECONDS = 0.4
# How long the mic can be open with nothing heard before we say so. §6.2: a closed
# MacBook lid disconnects the built-in mic in hardware and records pure silence — that
# cost a real 18-minute meeting, and this is the first chance to notice it.
QUIET_HINT_SECONDS = 30.0

WARMING = "warming"
LISTENING = "listening"
UNAVAILABLE = "unavailable"


@dataclass
class LiveLine:
    speaker: str | None
    text: str
    at_seconds: float
    confidence: float | None = None
    # Monotonic, never reused. The UIs poll and append only what they haven't shown;
    # a plain index would break the moment MAX_LINES starts trimming from the front,
    # silently dropping new lines instead of old ones.
    seq: int = 0


@dataclass
class _Shared:
    status: str = WARMING
    note: str = ""
    lines: list[LiveLine] = field(default_factory=list)
    heard_anything: bool = False
    dropped: bool = False


class LiveTranscriber:
    """Transcribes recent audio on its own thread and publishes a rolling snapshot."""

    def __init__(self, cfg: Config, db_path: str | None = None):
        self._cfg = cfg
        self._db_path = db_path or cfg.db_path
        self._lock = threading.Lock()
        self._shared = _Shared()

        # Audio waiting to be transcribed. Guarded by _audio_lock, which is held only
        # for appends and drains — never across a Whisper call.
        self._audio_lock = threading.Lock()
        self._incoming: list[np.ndarray] = []
        self._incoming_frames = 0

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = time.monotonic()
        self._seq = 0

    # ---- plumbing ----

    def tap(self, chunk: np.ndarray) -> None:
        """Receive audio from the recorder's writer thread. Must stay O(1)."""
        if self._stop.is_set():
            return
        flat = chunk.reshape(-1) if chunk.ndim > 1 else chunk
        with self._audio_lock:
            self._incoming.append(flat.astype(np.float32, copy=True))
            self._incoming_frames += len(flat)
            # Drop the oldest rather than grow forever. The recording on disk is
            # unaffected; only the preview skips ahead.
            limit = int(MAX_BUFFER_SECONDS * SAMPLE_RATE)
            dropped = False
            while self._incoming_frames > limit and len(self._incoming) > 1:
                self._incoming_frames -= len(self._incoming.pop(0))
                dropped = True
        if dropped:
            with self._lock:
                self._shared.dropped = True

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="live-preview")
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        """Stop previewing and release the models before the real transcription runs.

        Both passes hold their own Whisper model, so letting this one linger would keep
        two in memory while the expensive one works.
        """
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=timeout)

    def snapshot(self) -> dict:
        with self._lock:
            s = self._shared
            note = s.note
            if not note and s.status == LISTENING and not s.heard_anything:
                if time.monotonic() - self._started_at > QUIET_HINT_SECONDS:
                    note = (
                        "No speech picked up yet. If this is a MacBook with the lid "
                        "closed, the built-in microphone is switched off in hardware — "
                        "open the lid or plug in an external mic."
                    )
            if s.dropped and s.status == LISTENING:
                note = note or (
                    "The preview is running behind and skipped some audio. "
                    "The saved transcript is made from the full recording and won't be."
                )
            return {
                "status": s.status,
                "note": note,
                "lines": [
                    {
                        "seq": line.seq,
                        "speaker": line.speaker,
                        "text": line.text,
                        "at_seconds": round(line.at_seconds, 1),
                        "confidence": line.confidence,
                    }
                    for line in s.lines
                ],
            }

    # ---- worker ----

    def _run(self) -> None:
        engine, identifier = self._load()
        if engine is None:
            return

        with self._lock:
            self._shared.status = LISTENING

        consumed_seconds = 0.0
        buffer = np.zeros(0, dtype=np.float32)

        while not self._stop.is_set():
            buffer = np.concatenate([buffer, self._drain()]) if len(buffer) else self._drain()

            cut = _find_cut(buffer)
            if cut is None:
                self._stop.wait(TICK_SECONDS)
                continue

            chunk, buffer = buffer[:cut], buffer[cut:]
            self._transcribe_chunk(engine, identifier, chunk, consumed_seconds)
            consumed_seconds += len(chunk) / SAMPLE_RATE

        # Whatever is left when Stop is pressed is deliberately dropped: the complete
        # recording is about to be transcribed properly, and a half-second of preview
        # racing that would only ever be worse.

    def _load(self):
        """Load the preview models. Failure downgrades the UI, never the recording."""
        try:
            from ..stt.whisper_engine import WhisperEngine

            engine = WhisperEngine(model_size=self._cfg.live_preview_model)
        except Exception as exc:
            self._unavailable(f"Live preview unavailable ({exc}). Recording is unaffected.")
            return None, None

        identifier = None
        if self._cfg.speaker_backend != "none":
            try:
                from ..speaker.ecapa import EcapaIdentifier
                from ..storage.db import Database

                # A separate connection: sqlite3 objects can't cross threads. Read-only
                # in practice — the preview never writes anything.
                #
                # The identifier outlives this block, and its `db` is closed by the time
                # it is used. That is safe only because it loads every profile into
                # memory in __init__ and `identify_array` touches nothing else; if
                # matching ever needs the database again, this has to hold the
                # connection open for the life of the preview instead.
                with Database(self._db_path) as db:
                    if db.list_speakers(active_only=True):
                        identifier = EcapaIdentifier(
                            db, threshold=self._cfg.speaker_match_threshold
                        )
            except Exception:
                # No names in the preview is a small loss; no preview at all is bigger,
                # and a failed transcript would be bigger still.
                identifier = None
        return engine, identifier

    def _unavailable(self, note: str) -> None:
        with self._lock:
            self._shared.status = UNAVAILABLE
            self._shared.note = note

    def _drain(self) -> np.ndarray:
        with self._audio_lock:
            if not self._incoming:
                return np.zeros(0, dtype=np.float32)
            pending, self._incoming = self._incoming, []
            self._incoming_frames = 0
        return np.concatenate(pending)

    def _transcribe_chunk(self, engine, identifier, chunk: np.ndarray, offset: float) -> None:
        # Gate one: a chunk with no signal in it is silence, and silence is where
        # Whisper invents things. Don't even ask.
        #
        # Peak, not mean: someone talking quietly across the room has a low mean level
        # but still peaks well clear of the floor, and dropping that would lose real
        # speech. Distinguishing quiet speech from noise is what the next two gates
        # are for; this one only asks whether anything happened at all.
        if not len(chunk) or float(np.max(np.abs(chunk))) < MIN_SPEECH_PEAK:
            return

        try:
            utterances = list(engine.transcribe_array(chunk))
        except Exception as exc:
            self._unavailable(f"Live preview stopped ({exc}). Recording is unaffected.")
            self._stop.set()
            return

        for utt in utterances:
            if not utt.text:
                continue
            # Gates two and three: Whisper's own read on whether this was speech, and
            # how sure it is of the words. Either one failing means we say nothing
            # rather than show something that was never said.
            if utt.no_speech_prob is not None and utt.no_speech_prob > MAX_NO_SPEECH_PROB:
                continue
            if utt.confidence is not None and utt.confidence < MIN_CONFIDENCE:
                continue

            speaker = None
            if identifier is not None:
                start = max(0, int(utt.start_ms / 1000 * SAMPLE_RATE))
                end = min(len(chunk), int(utt.end_ms / 1000 * SAMPLE_RATE))
                if end > start:
                    try:
                        _id, speaker, _score = identifier.identify_array(
                            chunk[start:end], SAMPLE_RATE
                        )
                    except Exception:
                        speaker = None

            self._append(
                LiveLine(
                    speaker=speaker,
                    text=utt.text,
                    at_seconds=offset + utt.start_ms / 1000,
                    confidence=utt.confidence,
                )
            )

    def _append(self, line: LiveLine) -> None:
        with self._lock:
            self._seq += 1
            line.seq = self._seq
            self._shared.lines.append(line)
            self._shared.heard_anything = True
            if len(self._shared.lines) > MAX_LINES:
                del self._shared.lines[: len(self._shared.lines) - MAX_LINES]


def _frame_rms(buffer: np.ndarray) -> np.ndarray:
    frame = int(FRAME_SECONDS * SAMPLE_RATE)
    usable = len(buffer) - (len(buffer) % frame)
    if usable < frame:
        return np.zeros(0, dtype=np.float32)
    return np.sqrt(np.mean(np.square(buffer[:usable].reshape(-1, frame)), axis=1))


def _silence_threshold(rms: np.ndarray) -> float | None:
    """How quiet this particular room has to get before it counts as a pause.

    Returns None when the buffer has no signal in it at all, which is a different
    thing from a pause and is handled separately by the caller.
    """
    if not len(rms):
        return None
    floor = float(np.percentile(rms, 10))
    loud = float(np.percentile(rms, 90))
    if loud < ABS_SILENCE_RMS:
        return None
    return max(ABS_SILENCE_RMS, floor + (loud - floor) * SILENCE_QUANTILE)


def _find_cut(buffer: np.ndarray) -> int | None:
    """Where to end the next preview line, or None to keep waiting for more audio.

    Prefers a pause: cutting mid-sentence splits one thought across two lines and gives
    the speaker-matching half an utterance to work with. Falls back to a hard cut once
    the buffer is long enough that waiting for a pause has become the bigger problem.
    """
    length = len(buffer)
    if length < MIN_COMMIT_SECONDS * SAMPLE_RATE:
        return None

    frame = int(FRAME_SECONDS * SAMPLE_RATE)
    hold_frames = max(1, int(SILENCE_HOLD_SECONDS / FRAME_SECONDS))
    rms = _frame_rms(buffer)
    threshold = _silence_threshold(rms)

    if threshold is None:
        # Nothing but noise floor — consume it so it never reaches the model.
        return length

    quiet = rms < threshold
    min_frames = int(MIN_COMMIT_SECONDS / FRAME_SECONDS)

    # Scan forward for the *first* pause past the minimum, not the last one. Taking the
    # last would hand Whisper everything up to the most recent pause, so a line would
    # only appear once the speaker had finished several sentences — the buffer, and the
    # wait, growing with every one of them.
    run = 0
    for i in range(len(quiet)):
        if not quiet[i]:
            run = 0
            continue
        run += 1
        # Cut a full hold-length into the pause: the line keeps its last word, and the
        # next one starts on the following utterance rather than on its tail.
        if run >= hold_frames and (i + 1) >= min_frames:
            return min(length, (i + 1) * frame)

    if length >= MAX_COMMIT_SECONDS * SAMPLE_RATE:
        return int(MAX_COMMIT_SECONDS * SAMPLE_RATE)
    return None
