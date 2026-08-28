"""Why a recording refused to start, and whether the UI can do anything about it.

Every failure used to come back as a bare 409. Both UIs read that as "a session is
still open" and offered a Clear It and Record button, which ran the repair, cleared
nothing, retried, failed identically, and showed the same dialog again — a loop with
no exit, in front of a cause the engine could have named exactly.
"""
import pytest
from fastapi.testclient import TestClient

from vex_notebook_stt.config import Config
from vex_notebook_stt.session import live
from vex_notebook_stt.storage.db import Database


@pytest.fixture
def client(tmp_path, monkeypatch):
    # require_llm off: these cover the *other* reasons a start is refused, and the
    # language-model gate runs first, so leaving it on would mask every one of them.
    cfg = Config(db_path=str(tmp_path / "t.db"), live_preview=False, require_llm=False)
    monkeypatch.setattr(Config, "load", staticmethod(lambda path=None: cfg))
    from vex_notebook_stt import api

    live.controller = live.RecordingController()
    live.enrollment = live.EnrollmentController()
    monkeypatch.setattr(api.live, "controller", live.controller)
    monkeypatch.setattr(api.live, "enrollment", live.enrollment)
    with TestClient(api.app) as c:
        yield c, cfg


def test_a_stuck_session_is_reported_as_repairable(client):
    c, cfg = client
    with Database(cfg.db_path) as db:
        db.create_session(title="interrupted")  # defaults to status='recording'

    r = c.post("/recording/start", json={"title": "next"})

    assert r.status_code == 409
    assert r.json()["code"] == "stuck_session"


def test_a_microphone_failure_is_not_reported_as_a_stuck_session(client, monkeypatch):
    """The bug. Clearing sessions cannot open a microphone, so a UI must not offer to."""
    c, _cfg = client

    def no_mic(self):
        raise OSError("Error opening InputStream: Device unavailable")

    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder.start", no_mic)

    r = c.post("/recording/start", json={"title": "doomed"})
    body = r.json()

    assert r.status_code == 409
    assert body["code"] == "microphone_unavailable"
    assert body["code"] != "stuck_session"
    # And it must say something the user can act on.
    assert "microphone" in body["detail"].lower()


def test_clearing_a_stuck_session_actually_unblocks_recording(client, monkeypatch):
    """The promise the repair button makes. If this ever stops holding, the dialog is
    lying and pressing it repeatedly is the only symptom anyone will see."""
    c, cfg = client
    with Database(cfg.db_path) as db:
        stuck = db.create_session(title="interrupted")

    assert c.post("/recording/start", json={"title": "x"}).json()["code"] == "stuck_session"

    cleared = c.post("/sessions/repair").json()["cleared"]
    assert stuck in cleared

    with Database(cfg.db_path) as db:
        assert db.get_session(stuck).status == "error"
        assert db.list_sessions(limit=1, status="recording") == []

    # The retry the button performs now gets past the check that was blocking it.
    started = False

    def fake_start(self):
        nonlocal started
        started = True

    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder.start", fake_start)
    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder.stop", lambda self: 0.0)
    r = c.post("/recording/start", json={"title": "retry"})

    assert r.status_code == 200, r.json()
    assert started


def test_an_active_enrollment_is_its_own_cause(client):
    c, _cfg = client
    monkey = live.enrollment
    monkey._recorder = object()  # pretend an enrollment is holding the mic
    try:
        r = c.post("/recording/start", json={"title": "nope"})
    finally:
        monkey._recorder = None

    assert r.status_code == 409
    assert r.json()["code"] == "enrollment_active"


def test_a_recording_already_running_is_its_own_cause(client, monkeypatch):
    c, _cfg = client
    live.controller._state = live._State(phase=live.RECORDING, session_id=1)

    r = c.post("/recording/start", json={"title": "second"})

    assert r.status_code == 409
    assert r.json()["code"] == "in_progress"


def test_every_refusal_carries_a_human_message_as_well_as_a_code(client, monkeypatch):
    """`detail` stays a plain string so anything already displaying it keeps working."""
    c, _cfg = client
    monkeypatch.setattr(
        "vex_notebook_stt.audio.capture.Recorder.start",
        lambda self: (_ for _ in ()).throw(OSError("boom")),
    )

    body = c.post("/recording/start", json={"title": "x"}).json()

    assert isinstance(body["detail"], str) and body["detail"]
    assert isinstance(body["code"], str) and body["code"]


def test_a_failed_start_does_not_leak_the_writer_thread(tmp_path, monkeypatch):
    """A user who keeps pressing Record after a microphone error used to leak a thread
    and an open WAV handle on every press."""
    import threading

    import sounddevice as sd

    from vex_notebook_stt.audio.capture import Recorder

    def no_device(*_a, **_kw):
        raise OSError("Device unavailable")

    monkeypatch.setattr(sd, "InputStream", no_device)

    from vex_notebook_stt.audio.capture import WRITER_THREAD

    def writers():
        return [t for t in threading.enumerate() if t.name == WRITER_THREAD and t.is_alive()]

    before = writers()
    for _ in range(5):
        with pytest.raises(OSError):
            Recorder(tmp_path / "rec.wav").start()

    # Counting only writer threads: a global count picks up whatever else the suite
    # happens to have in flight, which made this fail depending on test order.
    assert writers() == before, "writer threads leaked on failed starts"
    assert not (tmp_path / "rec.wav").exists(), "a half-open WAV was left behind"


def test_health_reports_who_supervises_the_engine(client):
    """An engine whose parent has died is seconds from exiting on its own. A newly
    launched app that adopted it would lose its engine moments later and sit on "engine
    unavailable" with no way back but a manual restart, so /health has to say enough for
    the caller to tell "about to go" from "someone is running their own"."""
    c, _cfg = client

    body = c.get("/health").json()

    assert "parent_pid" in body
    # None here because nothing passed --parent-pid: a hand-started engine, which is
    # exactly the case that must NOT be treated as abandoned.
    assert body["parent_pid"] is None


def test_health_reports_the_parent_pid_when_supervised(client, monkeypatch):
    from vex_notebook_stt import api

    monkeypatch.setattr(api, "_PARENT_PID", 4242)

    assert client[0].get("/health").json()["parent_pid"] == 4242
