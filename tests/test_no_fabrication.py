"""An engineering notebook is a factual record submitted for judging.

A silent recording once produced a fully invented session — fabricated attendees,
sensors, test results, and next steps — because an empty transcript was handed to a
language model told to fill in notebook sections. These tests pin that shut.
"""
import numpy as np
import pytest
import soundfile as sf

from vex_notebook_stt.config import Config
from vex_notebook_stt.session.orchestrator import _structure_and_save, process_audio_into_session
from vex_notebook_stt.storage.db import Database


class _Fabricator:
    """Stands in for a small local model that invents content when given nothing."""

    source = "llm:fabricator"
    was_called = False

    def available(self):
        return True

    def structure(self, _utterances):
        type(self).was_called = True
        raise AssertionError("The language model must never see an empty transcript.")


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def test_empty_transcript_never_reaches_a_language_model(db):
    with pytest.raises(ValueError, match="empty transcript"):
        _structure_and_save(db, db.create_session(), [], Config(), progress=lambda _m: None)


def test_silent_recording_writes_no_draft_at_all(db, tmp_path, monkeypatch):
    _Fabricator.was_called = False
    monkeypatch.setattr(
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.available",
        lambda self: True,
    )
    monkeypatch.setattr(
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.structure",
        _Fabricator.structure,
    )

    # A silent WAV: Whisper finds nothing, which is exactly the case that broke.
    silent = tmp_path / "silence.wav"
    sf.write(str(silent), np.zeros(16000 * 2, dtype=np.float32), 16000)

    class _NoSpeechEngine:
        def __init__(self, *a, **k):
            pass

        def transcribe(self, _path):
            return iter(())

    monkeypatch.setattr("vex_notebook_stt.session.orchestrator.WhisperEngine", _NoSpeechEngine)

    session_id = db.create_session(title="Silent")
    count = process_audio_into_session(
        db, session_id, silent, Config(), progress=lambda _m: None, delete_source=False
    )

    assert count == 0
    assert _Fabricator.was_called is False
    assert db.get_latest_notebook_entry(session_id) is None, "no draft may be invented"
    assert db.get_session(session_id).status == "no_speech"


def test_attendees_never_include_people_who_did_not_speak(db, monkeypatch):
    """The model doesn't get to name attendees — enrollment does."""
    monkeypatch.setattr(
        "vex_notebook_stt.structuring.ollama_structurer.OllamaStructurer.available",
        lambda self: False,
    )
    monkeypatch.setattr(
        "vex_notebook_stt.structuring.openai_compat_structurer.OpenAICompatStructurer.available",
        lambda self: False,
    )
    session_id = db.create_session()

    _structure_and_save(
        db,
        session_id,
        [("Abyan", "We boxed the drivetrain today."), ("Unknown", "Right.")],
        Config(),
        progress=lambda _m: None,
    )

    assert db.get_latest_notebook_entry(session_id).attendees == "Abyan"


def test_grounding_rules_are_present_in_the_prompt():
    from vex_notebook_stt.structuring.ollama_structurer import SYSTEM_PROMPT

    lowered = SYSTEM_PROMPT.lower()
    assert "never invent" in lowered
    assert "only what the transcript actually says" in lowered
