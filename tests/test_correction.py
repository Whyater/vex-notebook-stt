"""Assigning a line by hand, and learning the voice from it.

A correction is worth more than the line it fixes: that line's audio is a labelled
sample of how the person actually sounded in that room, which is exactly what the
profile is missing when a session comes back full of "Unknown".
"""
import numpy as np
import pytest

from vex_notebook_stt.config import Config
from vex_notebook_stt.speaker import correction
from vex_notebook_stt.storage.db import Database


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


@pytest.fixture
def session(db):
    sid = db.create_session(title="Noisy build")
    for start, text in [(0, "first line"), (5000, "second line"), (10000, "third line")]:
        db.add_segment(sid, text, start, start + 4000, speaker_label="Unknown")
    return sid


def _no_audio(_db, _session_id):
    return None


def test_assigning_a_line_names_it(db, session, monkeypatch):
    monkeypatch.setattr(correction, "_retained_audio", _no_audio)
    db.enroll_speaker("Abyan", np.zeros(4, dtype=np.float32).tobytes(), 4)
    segment = db.get_segments(session)[0]

    result = correction.assign_speaker(db, segment.id, "Abyan", Config(), learn=False)

    assert result.speaker == "Abyan"
    updated = db.get_segment(segment.id)
    assert updated.speaker_label == "Abyan"
    assert updated.manually_set is True


def test_a_hand_assignment_is_never_overwritten_by_rematching(db, session, monkeypatch):
    monkeypatch.setattr(correction, "_retained_audio", _no_audio)
    db.enroll_speaker("Abyan", np.zeros(4, dtype=np.float32).tobytes(), 4)
    segment = db.get_segments(session)[0]
    correction.assign_speaker(db, segment.id, "Abyan", Config(), learn=False)

    # Re-attribution must skip it even though a different profile might score higher.
    assert correction.reattribute_session(db, session, Config()) == 0
    assert db.get_segment(segment.id).speaker_label == "Abyan"


def test_clearing_an_attribution(db, session, monkeypatch):
    monkeypatch.setattr(correction, "_retained_audio", _no_audio)
    db.enroll_speaker("Abyan", np.zeros(4, dtype=np.float32).tobytes(), 4)
    segment = db.get_segments(session)[0]
    correction.assign_speaker(db, segment.id, "Abyan", Config(), learn=False)

    result = correction.assign_speaker(db, segment.id, None, Config())

    assert result.speaker is None
    assert db.get_segment(segment.id).speaker_label == "Unknown"


def test_naming_an_unenrolled_person_needs_the_audio(db, session, monkeypatch):
    """Without audio there's nothing to build a profile from — say so plainly."""
    monkeypatch.setattr(correction, "_retained_audio", _no_audio)
    segment = db.get_segments(session)[0]

    with pytest.raises(ValueError, match="isn't enrolled"):
        correction.assign_speaker(db, segment.id, "Newcomer", Config())


def test_rejects_an_unknown_line(db):
    with pytest.raises(ValueError, match="No transcript line"):
        correction.assign_speaker(db, 9999, "Abyan", Config())


def test_reattribution_leaves_already_named_lines_alone(db, session, monkeypatch):
    """It adds names; it never silently rewrites one that's already there."""
    monkeypatch.setattr(correction, "_retained_audio", _no_audio)
    speaker_id = db.enroll_speaker("Abyan", np.zeros(4, dtype=np.float32).tobytes(), 4)
    segment = db.get_segments(session)[1]
    db.set_segment_speaker(segment.id, speaker_id, "Abyan", manual=False, confidence=0.9)

    assert correction.reattribute_session(db, session, Config()) == 0
    assert db.get_segment(segment.id).speaker_label == "Abyan"


def test_imported_audio_is_referenced_but_never_deleted(db, tmp_path):
    """`record import` audio belongs to the user; we point at it so corrections can
    learn from it, but deleting the session must not delete their file."""
    source = tmp_path / "their_recording.wav"
    source.write_bytes(b"audio")
    sid = db.create_session(title="Imported")
    db.set_audio_retention(sid, str(source), None, owned=False)

    assert db.list_expired_audio(now="2999-01-01T00:00:00+00:00") == []
    db.delete_session(sid)
    assert source.exists(), "never delete a file the user supplied"


def test_our_own_recording_is_removed_with_its_session(db, tmp_path):
    ours = tmp_path / "session_1.wav"
    ours.write_bytes(b"audio")
    sid = db.create_session(title="Recorded here")
    db.set_audio_retention(sid, str(ours), "2999-01-01T00:00:00+00:00", owned=True)

    db.delete_session(sid)
    assert not ours.exists()


def test_speaker_lookup_ignores_case(db):
    """Typing "Riley" when the roster says "RIley" must find the same person rather
    than quietly creating a second profile for them."""
    db.enroll_speaker("RIley", np.zeros(4, dtype=np.float32).tobytes(), 4)

    assert db.get_speaker_by_name("riley") is not None
    assert db.get_speaker_by_name("Riley").name == "RIley"


def test_retiring_a_speaker_ignores_case(db):
    db.enroll_speaker("RIley", np.zeros(4, dtype=np.float32).tobytes(), 4)

    db.set_speaker_active("riley", False)

    assert db.get_speaker_by_name("RIley").active is False
