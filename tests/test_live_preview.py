"""The running transcript shown while a session is still recording.

Two things are being defended here. The first is the rule the whole project turns on:
a notebook entry is a factual record, so text that was guessed at speed must never
become part of one. The preview is in-memory only, and these tests fail if any of it
reaches the database or the language model.

The second is that the preview stays subordinate to the recording. It may fall behind,
fail to load, or be switched off entirely, and in every one of those cases the audio on
disk and the transcript made from it must be exactly what they would have been anyway.
"""
import threading
import time

import numpy as np
import pytest

from vex_notebook_stt.config import Config
from vex_notebook_stt.session import live, live_transcriber
from vex_notebook_stt.session.live_transcriber import (
    LISTENING,
    SAMPLE_RATE,
    UNAVAILABLE,
    LiveTranscriber,
    _find_cut,
)
from vex_notebook_stt.storage.db import Database
from vex_notebook_stt.stt.whisper_engine import Utterance


def speech(seconds: float, level: float = 0.2) -> np.ndarray:
    """Audio loud enough to read as speech to the silence gate."""
    n = int(seconds * SAMPLE_RATE)
    return (np.sin(np.linspace(0, 220 * seconds, n)) * level).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class FakeEngine:
    """Stands in for Whisper. Returns whatever the test scripted."""

    def __init__(self, *, model_size="tiny.en", **_kw):
        self.model_size = model_size
        self.calls: list[np.ndarray] = []
        self.script: list[list[Utterance]] = []

    def transcribe_array(self, audio):
        self.calls.append(audio)
        return iter(self.script.pop(0) if self.script else [])


class FakeIdentifier:
    def __init__(self, *_a, **_kw):
        self.verdict = (1, "Abyan", 0.81)
        self.calls = 0

    def identify_array(self, audio, rate=SAMPLE_RATE):
        self.calls += 1
        return self.verdict


@pytest.fixture
def cfg(tmp_path):
    return Config(db_path=str(tmp_path / "test.db"), live_preview=True)


@pytest.fixture
def engine(monkeypatch):
    made = FakeEngine()
    monkeypatch.setattr(
        "vex_notebook_stt.stt.whisper_engine.WhisperEngine", lambda **kw: made
    )
    return made


def drive(transcriber, audio, engine, *, timeout=5.0):
    """Feed audio in and wait until the worker has transcribed it.

    A trailing pause is appended because that is what ends a line — without one the
    worker correctly keeps waiting for the speaker to finish their sentence.
    """
    transcriber.start()
    deadline = time.monotonic() + timeout
    while transcriber.snapshot()["status"] == "warming" and time.monotonic() < deadline:
        time.sleep(0.01)
    transcriber.tap(np.concatenate([audio, silence(1.0)]))
    while not engine.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    # The line is appended just after the model returns; give that a moment to land.
    while not transcriber.snapshot()["lines"] and time.monotonic() < deadline:
        time.sleep(0.01)
    transcriber.stop()


# ---------------------------------------------------------------- the policy


def test_preview_text_never_reaches_the_database(cfg, engine):
    """The whole point: this is a preview, not a record."""
    engine.script = [[Utterance(0, 2000, "we should re-tune the odometry", 0.9, 0.01)]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    assert transcriber.snapshot()["lines"], "the preview should have produced a line"

    with Database(cfg.db_path) as db:
        assert db.list_sessions() == []
        # No session, so no segments could exist under one either.
        assert not any(db.list_sessions(status=s) for s in ("recording", "complete"))


def test_preview_is_dropped_entirely_when_recording_stops(cfg, engine):
    """Nothing carries forward into the pass that writes the real transcript."""
    engine.script = [[Utterance(0, 2000, "provisional words", 0.9, 0.01)]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)
    transcriber.stop()

    controller = live.RecordingController()
    # Whatever the preview said, the controller exposes nothing once recording ended.
    assert controller.status()["live_transcript"] is None


def test_status_carries_no_transcript_unless_actually_recording(cfg):
    controller = live.RecordingController()
    assert controller.status()["phase"] == "idle"
    assert controller.status()["live_transcript"] is None


# ---------------------------------------------------------------- inventing words


def test_silence_is_never_sent_to_whisper(cfg, engine):
    """Asked to transcribe silence, Whisper invents stock phrases. Don't ask."""
    transcriber = LiveTranscriber(cfg)
    transcriber.start()
    deadline = time.monotonic() + 5
    while transcriber.snapshot()["status"] == "warming" and time.monotonic() < deadline:
        time.sleep(0.01)
    transcriber.tap(silence(14.0))
    time.sleep(0.5)
    transcriber.stop()

    assert engine.calls == [], "a silent chunk should never reach the model"
    assert transcriber.snapshot()["lines"] == []


def test_segments_whisper_thinks_are_silence_are_dropped(cfg, engine):
    engine.script = [[
        Utterance(0, 1500, "Thank you.", 0.9, 0.95),        # classic silence hallucination
        Utterance(1500, 3000, "real speech here", 0.9, 0.02),
    ]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    texts = [line["text"] for line in transcriber.snapshot()["lines"]]
    assert texts == ["real speech here"]


def test_low_confidence_segments_are_dropped(cfg, engine):
    engine.script = [[
        Utterance(0, 1500, "mumbled nonsense", 0.05, 0.01),
        Utterance(1500, 3000, "clearly said", 0.8, 0.01),
    ]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    texts = [line["text"] for line in transcriber.snapshot()["lines"]]
    assert texts == ["clearly said"]


# ---------------------------------------------------------------- attribution


def test_speaker_names_come_from_the_same_matcher(cfg, engine, monkeypatch):
    identifier = FakeIdentifier()
    monkeypatch.setattr(
        "vex_notebook_stt.speaker.ecapa.EcapaIdentifier", lambda *a, **k: identifier
    )
    with Database(cfg.db_path) as db:
        db.enroll_speaker("Abyan", np.zeros(192, dtype=np.float32).tobytes(), 192)

    engine.script = [[Utterance(0, 2000, "oh so for odom we have a huge issue", 0.9, 0.01)]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    lines = transcriber.snapshot()["lines"]
    assert lines[0]["speaker"] == "Abyan"
    assert lines[0]["text"] == "oh so for odom we have a huge issue"


def test_an_unrecognised_voice_is_never_force_matched(cfg, engine, monkeypatch):
    """Below the threshold the matcher says Unknown, and the preview must not improve on it."""
    identifier = FakeIdentifier()
    identifier.verdict = (None, "Unknown", 0.21)
    monkeypatch.setattr(
        "vex_notebook_stt.speaker.ecapa.EcapaIdentifier", lambda *a, **k: identifier
    )
    with Database(cfg.db_path) as db:
        db.enroll_speaker("Abyan", np.zeros(192, dtype=np.float32).tobytes(), 192)

    engine.script = [[Utterance(0, 2000, "who is this", 0.9, 0.01)]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    assert transcriber.snapshot()["lines"][0]["speaker"] == "Unknown"


def test_no_enrolled_speakers_means_no_names_not_guesses(cfg, engine):
    engine.script = [[Utterance(0, 2000, "nobody is enrolled yet", 0.9, 0.01)]]
    transcriber = LiveTranscriber(cfg)
    drive(transcriber, speech(4.0), engine)

    assert transcriber.snapshot()["lines"][0]["speaker"] is None


# ---------------------------------------------------------------- staying subordinate


def test_a_failed_model_load_degrades_the_preview_only(cfg, monkeypatch):
    def explode(**_kw):
        raise RuntimeError("model weights missing")

    monkeypatch.setattr("vex_notebook_stt.stt.whisper_engine.WhisperEngine", explode)
    transcriber = LiveTranscriber(cfg)
    transcriber.start()
    deadline = time.monotonic() + 5
    while transcriber.snapshot()["status"] == "warming" and time.monotonic() < deadline:
        time.sleep(0.01)
    transcriber.tap(speech(4.0))  # must not raise
    transcriber.stop()

    snap = transcriber.snapshot()
    assert snap["status"] == UNAVAILABLE
    assert "Recording is unaffected" in snap["note"]


def test_buffered_audio_is_bounded_when_the_worker_falls_behind(cfg):
    """Preview audio may be dropped; the recording on disk never is."""
    transcriber = LiveTranscriber(cfg)  # never started, so nothing drains
    for _ in range(50):
        transcriber.tap(speech(1.0))

    held = transcriber._incoming_frames / SAMPLE_RATE
    assert held <= live_transcriber.MAX_BUFFER_SECONDS + 1
    assert transcriber._shared.dropped is True


def test_a_preview_that_raises_cannot_break_the_recording(tmp_path):
    """The tap runs on the writer thread, after audio is safely on disk."""
    from vex_notebook_stt.audio.capture import Recorder

    out = tmp_path / "rec.wav"
    boom = {"n": 0}

    def bad_tap(_chunk):
        boom["n"] += 1
        raise RuntimeError("preview exploded")

    recorder = Recorder(out, tap=bad_tap)
    recorder._writer = threading.Thread(target=recorder._write_loop, daemon=True)
    recorder._writer.start()
    for _ in range(3):
        recorder._queue.put(speech(0.1).reshape(-1, 1))
    recorder._queue.put(None)
    recorder._writer.join(timeout=5)

    import soundfile as sf

    assert boom["n"] == 1, "a raising tap should be dropped, not retried every chunk"
    with sf.SoundFile(str(out)) as f:
        assert len(f) == int(0.3 * SAMPLE_RATE), "all audio still reached the file"


def test_preview_can_be_switched_off(tmp_path):
    off = Config(db_path=str(tmp_path / "t.db"), live_preview=False)
    assert live._make_preview(off) is None


def test_recording_with_the_preview_off_is_not_reported_as_still_loading():
    """Three different states, and a UI that can't tell them apart shows a spinner for
    the whole session: not recording, recording with no preview, and preview starting."""
    assert live._transcript_snapshot(None, live.IDLE) is None
    assert live._transcript_snapshot(None, live.PROCESSING) is None

    off = live._transcript_snapshot(None, live.RECORDING)
    assert off == {"status": "off", "note": "", "lines": []}
    assert off["status"] != "warming"


def test_preview_is_stopped_before_the_real_transcription_runs(cfg, monkeypatch):
    """Both passes hold a Whisper model; the preview's must be released first."""
    order: list[str] = []

    class Preview:
        def stop(self, timeout=3.0):
            order.append("preview stopped")

    class Rec:
        driver_unresponsive = False
        overflow_count = 0

        def stop(self):
            order.append("recorder stopped")
            return 0.0  # short, so _finalize returns before touching the orchestrator

    with Database(cfg.db_path) as db:
        session_id = db.create_session(title="ZZ-selftest-order")

    controller = live.RecordingController()
    controller._finalize(Rec(), session_id, None, cfg, Preview())

    assert order == ["preview stopped", "recorder stopped"]


# ---------------------------------------------------------------- chunking


def test_short_audio_waits_for_more():
    assert _find_cut(speech(1.0)) is None


def test_a_pause_ends_the_line():
    buffer = np.concatenate([speech(3.5), silence(1.0), speech(0.5)])
    cut = _find_cut(buffer)

    assert cut is not None
    # Cut inside the pause: after the speech, before the next utterance begins.
    assert 3.5 * SAMPLE_RATE <= cut <= 4.5 * SAMPLE_RATE


def test_a_speaker_who_never_pauses_is_still_cut_eventually():
    buffer = speech(live_transcriber.MAX_COMMIT_SECONDS + 2)
    cut = _find_cut(buffer)

    assert cut == int(live_transcriber.MAX_COMMIT_SECONDS * SAMPLE_RATE)


def test_continuous_speech_below_the_ceiling_keeps_waiting():
    """No pause and not yet long enough — cutting here would split a sentence."""
    assert _find_cut(speech(5.0)) is None


def test_an_entirely_silent_buffer_is_consumed_not_transcribed():
    cut = _find_cut(silence(6.0))
    assert cut == int(6.0 * SAMPLE_RATE)


# ---------------------------------------------------------------- the quiet hint


def test_a_silent_microphone_is_called_out(cfg, engine):
    """§6.2: a closed MacBook lid records digital silence. Say so early."""
    transcriber = LiveTranscriber(cfg)
    transcriber._shared.status = LISTENING
    transcriber._started_at = time.monotonic() - (live_transcriber.QUIET_HINT_SECONDS + 1)

    note = transcriber.snapshot()["note"]
    assert "lid" in note and "microphone" in note


def test_the_hint_disappears_once_anything_is_heard(cfg):
    transcriber = LiveTranscriber(cfg)
    transcriber._shared.status = LISTENING
    transcriber._started_at = time.monotonic() - (live_transcriber.QUIET_HINT_SECONDS + 1)
    transcriber._shared.heard_anything = True

    assert transcriber.snapshot()["note"] == ""
