import numpy as np
import pytest
import soundfile as sf

from vex_notebook_stt.audio.decode import TARGET_RATE, ensure_wav16k
from vex_notebook_stt.config import Config
from vex_notebook_stt.session.orchestrator import _structure_and_save
from vex_notebook_stt.storage.db import Database

UTTERANCES = [
    ("Alex", "The problem is the intake keeps jamming."),
    ("Sam", "Next step is to print new spacers."),
]


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def _write_wav(path, rate, channels=1, seconds=1.0):
    frames = int(rate * seconds)
    data = np.zeros((frames, channels), dtype=np.float32) if channels > 1 else np.zeros(frames, dtype=np.float32)
    sf.write(str(path), data, rate)
    return path


def test_already_16k_mono_audio_is_used_as_is(tmp_path):
    src = _write_wav(tmp_path / "a.wav", TARGET_RATE)
    path, is_temp = ensure_wav16k(src)

    assert path == src
    assert is_temp is False


def test_other_sample_rates_are_converted_to_16k_mono(tmp_path):
    src = _write_wav(tmp_path / "a.wav", 44100, channels=2)
    path, is_temp = ensure_wav16k(src)

    try:
        info = sf.info(str(path))
        assert is_temp is True
        assert info.samplerate == TARGET_RATE
        assert info.channels == 1
    finally:
        if is_temp:
            path.unlink(missing_ok=True)


def _disable_llms(monkeypatch):
    for target in (
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.available",
        "vex_notebook_stt.structuring.openai_compat_structurer.OpenAICompatStructurer.available",
    ):
        monkeypatch.setattr(target, lambda self: False)


def test_language_model_failure_falls_back_instead_of_losing_the_transcript(db, monkeypatch):
    """Transcription is the expensive step — an LLM error must not discard it."""

    def boom(self, _utterances):
        raise RuntimeError("model timed out")

    monkeypatch.setattr(
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.available",
        lambda self: True,
    )
    monkeypatch.setattr(
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.structure", boom
    )
    sid = db.create_session()

    _structure_and_save(db, sid, UTTERANCES, Config(), progress=lambda _m: None)

    entry = db.get_latest_notebook_entry(sid)
    assert entry is not None
    assert entry.source == "heuristic"
    assert "jamming" in entry.problem_goal


def test_attendees_come_from_enrollment_not_the_model(db, monkeypatch):
    _disable_llms(monkeypatch)
    sid = db.create_session()

    _structure_and_save(db, sid, UTTERANCES + [("Unknown", "…")], Config(), progress=lambda _m: None)

    assert db.get_latest_notebook_entry(sid).attendees == "Alex, Sam"
