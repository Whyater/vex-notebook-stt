"""The engine brings a local model server up with it, and only tears down its own."""
import pytest

from vex_notebook_stt import llm_runtime
from vex_notebook_stt.config import Config


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_we_started_it", False)
    monkeypatch.setattr(llm_runtime, "_status", "not started")


def test_does_nothing_when_a_server_is_already_answering(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: True)
    monkeypatch.setattr(
        llm_runtime, "_run", lambda *a, **k: pytest.fail("must not touch an existing server")
    )

    llm_runtime.ensure_running(Config())

    assert llm_runtime.status() == "already running"


def test_reports_clearly_when_lm_studio_is_missing(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: False)
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: None)

    llm_runtime.ensure_running(Config())

    assert "not installed" in llm_runtime.status()


def test_shutdown_leaves_a_server_we_did_not_start(monkeypatch):
    """The user may be running LM Studio for their own work — don't kill it."""
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: True)
    llm_runtime.ensure_running(Config())

    calls = []
    monkeypatch.setattr(llm_runtime, "_run", lambda cmd, timeout: calls.append(cmd) or (True, ""))
    llm_runtime.shutdown()

    assert calls == [], "shutdown must not stop a server it didn't start"


def test_shutdown_stops_a_server_we_started(monkeypatch, tmp_path):
    fake_lms = tmp_path / "lms"
    fake_lms.write_text("")
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: fake_lms)

    answers = iter([False, True, True])
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: next(answers, True))

    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd[1:])
        return True, ""

    monkeypatch.setattr(llm_runtime, "_run", fake_run)
    llm_runtime.ensure_running(Config(), preload=False)
    assert ["server", "start"] in calls

    llm_runtime.shutdown()
    assert ["server", "stop"] in calls
