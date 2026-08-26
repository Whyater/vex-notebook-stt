import numpy as np
import pytest

from vex_notebook_stt.storage.db import Database


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def test_session_lifecycle(db):
    sid = db.create_session(title="Gear test", stt_model="base.en")
    assert db.get_session(sid).status == "recording"

    db.end_session(sid)
    session = db.get_session(sid)
    assert session.status == "complete"
    assert session.ended_at is not None
    assert session.title == "Gear test"


def test_segments_round_trip_in_time_order(db):
    sid = db.create_session()
    db.add_segment(sid, "second", 5000, 6000, speaker_label="Sam")
    db.add_segment(sid, "first", 0, 1000, speaker_label="Alex", confidence=0.9)

    segments = db.get_segments(sid)
    assert [s.text for s in segments] == ["first", "second"]
    assert segments[0].speaker_label == "Alex"
    assert segments[0].confidence == pytest.approx(0.9)


def test_deleting_session_cascades_to_segments(db):
    sid = db.create_session()
    db.add_segment(sid, "hello", 0, 1000)
    db.delete_session(sid)
    assert db.get_segments(sid) == []


def test_speaker_embedding_survives_round_trip(db):
    embedding = np.arange(192, dtype=np.float32)
    db.enroll_speaker("Alex", embedding.tobytes(), len(embedding))

    speaker = db.get_speaker_by_name("Alex")
    restored = np.frombuffer(speaker.embedding, dtype=np.float32)
    assert np.array_equal(restored, embedding)
    assert speaker.active is True


def test_deactivated_speaker_excluded_from_active_list(db):
    db.enroll_speaker("Alex", np.zeros(4, dtype=np.float32).tobytes(), 4)
    db.set_speaker_active("Alex", False)

    assert db.list_speakers(active_only=True) == []
    assert len(db.list_speakers()) == 1


def test_latest_notebook_entry_wins(db):
    sid = db.create_session()
    db.add_notebook_entry(sid, "heuristic", None, "old", None, None, None, None, None)
    db.add_notebook_entry(sid, "llm:test", None, "new", None, None, None, None, None)

    entry = db.get_latest_notebook_entry(sid)
    assert entry.problem_goal == "new"
    assert entry.source == "llm:test"
