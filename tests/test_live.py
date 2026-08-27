"""Guards on the in-process recording/enrollment controllers used by the macOS app."""
import threading

import pytest

from vex_notebook_stt.config import Config
from vex_notebook_stt.session import live
from vex_notebook_stt.storage.db import Database


class _FakeRecorder:
    """Records whether it was released, standing in for a live mic stream."""

    instances: list["_FakeRecorder"] = []

    def __init__(self, path, device=None, tap=None):
        self.path = path
        self.tap = tap
        self.started = False
        self.stopped = False
        self.driver_unresponsive = False
        self.overflow_count = 0
        _FakeRecorder.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        return 5.0


@pytest.fixture
def fake_recorder(monkeypatch):
    _FakeRecorder.instances = []
    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder", _FakeRecorder)
    return _FakeRecorder


@pytest.fixture
def cfg(tmp_path):
    return Config(db_path=str(tmp_path / "test.db"))


def test_failed_session_insert_releases_the_microphone(fake_recorder, cfg, monkeypatch):
    """The mic opens before the database write; if that write fails the stream must be
    closed, or it leaks with nothing holding a reference able to stop it."""
    controller = live.RecordingController()

    calls = {"n": 0}
    real_init = Database.__init__

    def flaky_init(self, path):
        calls["n"] += 1
        if calls["n"] > 1:  # first call is the 'already recording?' probe
            raise sqlite_error()
        real_init(self, path)

    def sqlite_error():
        return RuntimeError("database is locked")

    monkeypatch.setattr(Database, "__init__", flaky_init)

    with pytest.raises(RuntimeError):
        controller.start("Doomed", cfg)

    assert fake_recorder.instances, "a recorder should have been created"
    assert fake_recorder.instances[-1].stopped is True
    assert controller.status()["phase"] == "idle"


def test_refuses_to_start_while_another_process_is_recording(fake_recorder, cfg):
    """The CLI marks its session 'recording' in the shared database; starting a second
    recording would have both writing audio for overlapping sessions."""
    with Database(cfg.db_path) as db:
        db.create_session(title="CLI session")  # defaults to status='recording'

    controller = live.RecordingController()
    with pytest.raises(live.CannotStart) as raised:
        controller.start("From the app", cfg)

    # The code, not the wording: it is what decides whether the UI offers to clear it.
    assert raised.value.code == live.STUCK_SESSION
    assert all(not r.started or r.stopped for r in fake_recorder.instances)


def test_two_recordings_never_share_a_scratch_file(fake_recorder, cfg):
    controller = live.RecordingController()
    controller.start("First", cfg)
    path = fake_recorder.instances[-1].path

    assert str(os_pid()) in path.name, "pending file should be per-process"


def os_pid():
    import os

    return os.getpid()


def test_warnings_survive_acknowledging_the_finished_session():
    """acknowledge() clears the finished-session marker; it must not also throw away
    warnings the UI has not displayed yet."""
    controller = live.RecordingController()
    controller._state = live._State(
        phase=live.IDLE, last_finished_session=7, warnings=["dropped samples"]
    )

    after = controller.acknowledge()

    assert after["last_finished_session"] is None
    assert after["warnings"] == ["dropped samples"]
    assert controller.clear_warnings()["warnings"] == []


def test_cancelling_enrollment_releases_the_microphone(fake_recorder):
    enrollment = live.EnrollmentController()
    enrollment.start("Abyan")
    assert enrollment.status()["active"] is True

    after = enrollment.cancel()

    assert after["active"] is False
    assert fake_recorder.instances[-1].stopped is True


def test_status_does_not_deadlock_when_called_from_start(fake_recorder, cfg):
    """start() returns self.status(), which re-acquires the lock; a plain Lock would
    hang the request thread forever here."""
    controller = live.RecordingController()
    done = threading.Event()

    def go():
        controller.start("Deadlock probe", cfg)
        done.set()

    threading.Thread(target=go, daemon=True).start()
    assert done.wait(timeout=5), "start() deadlocked"
