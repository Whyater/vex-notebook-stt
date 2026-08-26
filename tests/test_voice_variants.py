"""A person doesn't have one voice.

Illness and whispering shift an embedding far enough that folding them into a single
averaged profile makes every version worse. Each condition is stored separately and
matched independently.
"""
import numpy as np
import pytest

from vex_notebook_stt.storage.db import Database


def _vec(*values) -> bytes:
    return np.array(values, dtype=np.float32).tobytes()


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def test_enrolling_creates_a_default_variant(db):
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "default", _vec(1, 0, 0), 3)

    labels = [v["label"] for v in db.list_speaker_variants(speaker_id)]
    assert labels == ["default"]


def test_reinforcing_a_new_condition_adds_rather_than_averages(db):
    """The whole point: a sick voice must not drag the normal profile toward it."""
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "default", _vec(1, 0, 0), 3)

    db.upsert_speaker_variant(speaker_id, "sick", _vec(0, 1, 0), 3)

    variants = {v["label"]: np.frombuffer(v["embedding"], dtype=np.float32)
                for v in db.list_speaker_variants(speaker_id)}
    assert set(variants) == {"default", "sick"}
    assert np.allclose(variants["default"], [1, 0, 0]), "normal voice must be untouched"
    assert np.allclose(variants["sick"], [0, 1, 0])


def test_repeating_a_condition_sharpens_that_variant(db):
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "whisper", _vec(0, 2, 0), 3)
    db.upsert_speaker_variant(speaker_id, "whisper", _vec(0, 4, 0), 3)

    row = next(v for v in db.list_speaker_variants(speaker_id) if v["label"] == "whisper")
    assert row["sample_count"] == 2
    assert np.allclose(np.frombuffer(row["embedding"], dtype=np.float32), [0, 3, 0])


def test_matching_considers_every_variant(db):
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "default", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "sick", _vec(0, 1, 0), 3)

    active = db.list_active_variants()
    assert len(active) == 2
    assert {v["name"] for v in active} == {"Johnny"}


def test_inactive_speakers_are_excluded_from_matching(db):
    speaker_id = db.enroll_speaker("Graduated", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "default", _vec(1, 0, 0), 3)
    db.set_speaker_active("Graduated", False)

    assert db.list_active_variants() == []


def test_variants_are_removed_with_their_speaker(db):
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "sick", _vec(0, 1, 0), 3)

    with db.transaction() as conn:
        conn.execute("DELETE FROM speakers WHERE id = ?", (speaker_id,))

    assert db.list_speaker_variants(speaker_id) == []


def test_forgetting_a_condition(db):
    speaker_id = db.enroll_speaker("Johnny", _vec(1, 0, 0), 3)
    db.upsert_speaker_variant(speaker_id, "sick", _vec(0, 1, 0), 3)

    assert db.delete_speaker_variant(speaker_id, "sick") is True
    assert db.delete_speaker_variant(speaker_id, "sick") is False


def test_older_databases_get_a_default_variant_backfilled(tmp_path):
    """Existing installs must keep matching after the upgrade."""
    path = tmp_path / "legacy.db"
    with Database(path) as db:
        speaker_id = db.enroll_speaker("Abyan", _vec(1, 0, 0), 3)
        with db.transaction() as conn:
            conn.execute("DELETE FROM speaker_variants")  # simulate a pre-upgrade database

    with Database(path) as db:  # reopening triggers the backfill
        labels = [v["label"] for v in db.list_speaker_variants(speaker_id)]
        assert labels == ["default"]
