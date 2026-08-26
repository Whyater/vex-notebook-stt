import pytest
from fastapi.testclient import TestClient

from vex_notebook_stt import api
from vex_notebook_stt.config import Config
from vex_notebook_stt.storage.db import Database


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    with Database(db_path) as db:
        sid = db.create_session(title="Intake test", stt_model="base.en")
        db.add_segment(sid, "The intake keeps jamming.", 0, 4000, speaker_label="Alex", confidence=0.9)
    monkeypatch.setattr(Config, "load", classmethod(lambda cls, path=None: cls(db_path=str(db_path))))
    return TestClient(api.app)


def test_health_reports_ok_when_database_is_reachable(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"


def test_health_reports_error_when_database_is_unusable(monkeypatch):
    """A reachable server with a broken database used to report itself healthy,
    which made the app tell users to start an engine that was already running."""
    monkeypatch.setattr(
        Config, "load", classmethod(lambda cls, path=None: cls(db_path="/nonexistent-root/x.db"))
    )
    body = TestClient(api.app).get("/health").json()

    assert body["status"] == "error"
    assert "/nonexistent-root/x.db" in body["detail"]


def test_sessions_include_segment_counts(client):
    sessions = client.get("/sessions").json()
    assert len(sessions) == 1
    assert sessions[0]["segment_count"] == 1


def test_session_detail_includes_duration(client):
    body = client.get("/sessions/1").json()
    assert body["duration_ms"] == 4000
    assert body["segments"][0]["speaker_label"] == "Alex"


def test_missing_session_returns_404(client):
    assert client.get("/sessions/999").status_code == 404


def test_speakers_never_expose_raw_embeddings(client, tmp_path):
    import numpy as np

    with Database(tmp_path / "test.db") as db:
        db.enroll_speaker("Alex", np.zeros(192, dtype=np.float32).tobytes(), 192)

    speakers = client.get("/speakers").json()
    assert speakers[0]["name"] == "Alex"
    assert speakers[0]["embedding"] is None


def test_stopping_twice_is_not_an_error(client, monkeypatch):
    """Stopping waits on the OS audio layer, so a second click can land while the
    first is still running. That used to surface a 409 alert to the user."""
    from vex_notebook_stt.session import live

    controller = live.RecordingController()
    controller._state = live._State(phase=live.PROCESSING, session_id=1)
    monkeypatch.setattr(live, "controller", controller)

    response = client.post("/recording/stop")

    assert response.status_code == 200
    assert response.json()["phase"] == "processing"


def test_stopping_when_nothing_is_recording_still_reports_a_problem(client, monkeypatch):
    from vex_notebook_stt.session import live

    monkeypatch.setattr(live, "controller", live.RecordingController())

    assert client.post("/recording/stop").status_code == 409


def test_recording_cannot_start_while_enrolling(client, monkeypatch):
    """Both hold the microphone. /enrollment/start already refused during a recording;
    the reverse direction had no guard at all."""
    from vex_notebook_stt.session import live

    class _Active(live.EnrollmentController):
        def status(self):
            return {"active": True, "processing": False, "name": "Abyan",
                    "elapsed_seconds": 1.0, "detail": "", "error": None}

    monkeypatch.setattr(live, "enrollment", _Active())

    response = client.post("/recording/start", json={"title": "Overlap"})

    assert response.status_code == 409
    assert "enroll" in response.json()["detail"].lower()


def test_enrollment_can_be_cancelled(client, monkeypatch):
    from vex_notebook_stt.session import live

    monkeypatch.setattr(live, "enrollment", live.EnrollmentController())

    body = client.post("/enrollment/cancel").json()

    assert body["active"] is False


def test_repair_clears_sessions_left_mid_flight(client, tmp_path):
    """A crash used to leave a session marked 'recording', which blocks every future
    recording — and the only fix was the CLI, defeating the point of the app."""
    from vex_notebook_stt.storage.db import Database

    with Database(tmp_path / "test.db") as db:
        stuck = db.create_session(title="Interrupted")
        assert db.get_session(stuck).status == "recording"

    cleared = client.post("/sessions/repair").json()["cleared"]

    assert stuck in cleared
    with Database(tmp_path / "test.db") as db:
        assert db.get_session(stuck).status == "error"


def test_shutdown_finalizes_an_in_flight_recording(tmp_path, monkeypatch):
    """Quitting mid-recording must not strand the session as permanently 'recording'."""
    from vex_notebook_stt import api
    from vex_notebook_stt.config import Config
    from vex_notebook_stt.session import live
    from vex_notebook_stt.storage.db import Database

    db_path = tmp_path / "test.db"
    monkeypatch.setattr(Config, "load", classmethod(lambda cls, path=None: cls(db_path=str(db_path))))

    controller = live.RecordingController()
    with Database(db_path) as db:
        session_id = db.create_session(title="Interrupted by quit")
    controller._state = live._State(phase=live.RECORDING, session_id=session_id)
    monkeypatch.setattr(live, "controller", controller)

    api._release_recording_resources()

    with Database(db_path) as db:
        assert db.get_session(session_id).status == "error"


def test_cannot_delete_a_session_that_is_still_recording(client, monkeypatch):
    """Deleting mid-recording left the engine writing rows for a session that no longer
    existed, and permanently convinced it a recording was still in progress."""
    from vex_notebook_stt.session import live

    controller = live.RecordingController()
    controller._state = live._State(phase=live.RECORDING, session_id=1)
    monkeypatch.setattr(live, "controller", controller)

    response = client.delete("/sessions/1")

    assert response.status_code == 409
    assert "still being recorded" in response.json()["detail"]
