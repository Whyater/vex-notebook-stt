"""The engine brings a local model server up with it, and only tears down its own."""
import pytest

from vex_notebook_stt import llm_runtime
from vex_notebook_stt.config import Config


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_we_started_it", False)

    monkeypatch.setattr(llm_runtime, "_status", "not started")
    # Hermetic: checking the load state means a real HTTP call, and without this the
    # suite quietly reports on whatever LM Studio happens to be doing on this machine.
    import requests

    def no_network(*_a, **_kw):
        raise OSError("no network in tests")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(llm_runtime, "_quit_app", lambda: None)


def loaded(models):
    """Stand in for LM Studio's native API, which is what reports load state."""
    return lambda cfg, timeout=2.0: (True, models)


def test_leaves_an_existing_server_alone_when_a_model_is_already_loaded(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: True)
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: __import__("pathlib").Path("/tmp/lms"))
    monkeypatch.setattr(
        llm_runtime, "_native_models", loaded([{"id": "gemma", "type": "llm", "state": "loaded"}])
    )
    monkeypatch.setattr(
        llm_runtime, "_run", lambda *a, **k: pytest.fail("must not touch an existing server")
    )

    llm_runtime.ensure_running(Config())

    assert llm_runtime.status() == "running (gemma)"


def test_loads_a_model_when_the_server_is_up_but_holding_nothing(monkeypatch):
    """The gap this closes: "already running" used to end the story, so a server that
    was up with an empty GPU never got a model and the first draft fell back to the
    rule-based writer with no warning."""
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: True)
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: __import__("pathlib").Path("/tmp/lms"))

    # Driven by whether a load has happened rather than by call order: the number of
    # times the model list is consulted is an implementation detail, and pinning it
    # makes this fail the moment anything else looks.
    resident = {"yes": False}

    def fake_native(cfg, timeout=2.0):
        state = "loaded" if resident["yes"] else "not-loaded"
        return True, [{"id": "gemma", "type": "llm", "state": state}]

    monkeypatch.setattr(llm_runtime, "_native_models", fake_native)

    class Models:
        status_code = 200

        @staticmethod
        def json():
            return {"data": [{"id": "gemma"}]}

    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: Models())

    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd[1:])
        if cmd[1] == "load":
            resident["yes"] = True
        return True, ""

    monkeypatch.setattr(llm_runtime, "_run", fake_run)

    llm_runtime.ensure_running(Config())

    assert ["load", "gemma", "--yes"] in calls
    assert llm_runtime.status() == "running (gemma)"


def test_reports_clearly_when_lm_studio_is_missing(monkeypatch):
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: False)
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: None)

    llm_runtime.ensure_running(Config())

    assert "not installed" in llm_runtime.status()


def test_shutdown_leaves_a_server_we_did_not_start(monkeypatch):
    """The user may be running LM Studio for their own work — don't kill it."""
    monkeypatch.setattr(llm_runtime, "_server_answers", lambda cfg, timeout=2.0: True)
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: None)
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
