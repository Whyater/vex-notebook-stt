"""Knowing whether a language model is actually loaded, and acting on it.

The trap this exists to pin shut: LM Studio's OpenAI-compatible `/v1/models` lists every
model it has *downloaded*, loaded or not. Measured against LM Studio 0.4.2 with nothing
resident, it returned the full catalogue — so "the server answered and named a model"
was being read as "a model is ready". A session could be recorded, transcribed, and only
at the end reveal a rule-based write-up, by which time the meeting is over and cannot be
run again. Load state has to come from LM Studio's own API, which reports it per model.
"""
import pytest
from fastapi.testclient import TestClient

from vex_notebook_stt import llm_runtime
from vex_notebook_stt.config import Config


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


def native(models):
    """A LM Studio native-API reply."""
    return {"data": models}


LOADED = {"id": "google/gemma-3-4b", "type": "vlm", "state": "loaded"}
NOT_LOADED = {"id": "google/gemma-3-4b", "type": "vlm", "state": "not-loaded"}
EMBEDDING_LOADED = {"id": "nomic-embed", "type": "embeddings", "state": "loaded"}


@pytest.fixture
def cfg():
    return Config(openai_compat_url="http://localhost:1234/v1")


@pytest.fixture
def routes(monkeypatch):
    """Route requests.get by URL so each endpoint can be answered independently."""
    table: dict[str, object] = {}

    def fake_get(url, timeout=None, **_kw):
        for prefix, response in table.items():
            if url.startswith(prefix):
                if isinstance(response, Exception):
                    raise response
                return response
        raise OSError(f"connection refused: {url}")

    import requests

    monkeypatch.setattr(requests, "get", fake_get)
    return table


NATIVE = "http://localhost:1234/api/v0/models"
OPENAI = "http://localhost:1234/v1/models"
OLLAMA = "http://localhost:11434/api/tags"


def test_a_downloaded_but_unloaded_model_is_not_ready(cfg, routes):
    """The exact shape LM Studio returns with nothing loaded."""
    routes[NATIVE] = FakeResponse(native([NOT_LOADED, EMBEDDING_LOADED]))
    routes[OPENAI] = FakeResponse({"data": [{"id": "google/gemma-3-4b"}]})

    assert llm_runtime.loaded_chat_model(cfg) is None
    state = llm_runtime.readiness(cfg)
    assert state["ready"] is False
    assert state["state"] == "no_model"


def test_a_loaded_model_is_ready(cfg, routes):
    routes[NATIVE] = FakeResponse(native([LOADED]))

    assert llm_runtime.loaded_chat_model(cfg) == "google/gemma-3-4b"
    state = llm_runtime.readiness(cfg)
    assert state["ready"] is True
    assert state["model"] == "google/gemma-3-4b"
    assert state["state"] == "loaded"


def test_a_loaded_embedding_model_does_not_count(cfg, routes):
    """It is served on the same endpoint but cannot answer a chat completion."""
    routes[NATIVE] = FakeResponse(native([NOT_LOADED, EMBEDDING_LOADED]))

    assert llm_runtime.loaded_chat_model(cfg) is None


def test_a_vision_model_does_count(cfg, routes):
    """The recommended default reports itself as 'vlm', and answers chat perfectly well."""
    routes[NATIVE] = FakeResponse(native([{"id": "g", "type": "vlm", "state": "loaded"}]))
    assert llm_runtime.loaded_chat_model(cfg) == "g"

    routes[NATIVE] = FakeResponse(native([{"id": "g", "type": "llm", "state": "loaded"}]))
    assert llm_runtime.loaded_chat_model(cfg) == "g"


def test_no_server_at_all(cfg, routes):
    state = llm_runtime.readiness(cfg)
    assert state["ready"] is False
    assert state["state"] == "no_server"


def test_a_non_lm_studio_server_is_not_blocked(cfg, routes):
    """llama.cpp has no native API and loads on demand. Its state is unknowable from
    here, and refusing to record over something we cannot see would be wrong."""
    routes[NATIVE] = FakeResponse({}, status=404)
    routes[OPENAI] = FakeResponse({"data": [{"id": "some-model"}]})

    state = llm_runtime.readiness(cfg)
    assert state["ready"] is True
    assert state["state"] == "unknown"


def test_ollama_is_not_blocked(cfg, routes):
    routes[NATIVE] = FakeResponse({}, status=404)
    routes[OLLAMA] = FakeResponse({"models": []})

    state = llm_runtime.readiness(cfg)
    assert state["ready"] is True
    assert state["state"] == "unknown"


# ---------------------------------------------------------------- the gate


@pytest.fixture
def client(tmp_path, monkeypatch, routes):
    cfg = Config(db_path=str(tmp_path / "t.db"), live_preview=False, require_llm=True,
                 autostart_llm=False)
    monkeypatch.setattr(Config, "load", staticmethod(lambda path=None: cfg))
    from vex_notebook_stt import api
    from vex_notebook_stt.session import live

    live.controller = live.RecordingController()
    live.enrollment = live.EnrollmentController()
    monkeypatch.setattr(api.live, "controller", live.controller)
    monkeypatch.setattr(api.live, "enrollment", live.enrollment)
    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder.start", lambda self: None)
    monkeypatch.setattr("vex_notebook_stt.audio.capture.Recorder.stop", lambda self: 0.0)
    with TestClient(api.app) as c:
        yield c, cfg, routes


def test_recording_is_refused_when_no_model_is_loaded(client):
    c, _cfg, routes = client
    routes[NATIVE] = FakeResponse(native([NOT_LOADED]))

    r = c.post("/recording/start", json={"title": "would be wasted"})

    assert r.status_code == 409
    assert r.json()["code"] == "llm_not_ready"
    assert "load a chat model" in r.json()["detail"].lower()


def test_recording_proceeds_once_a_model_is_loaded(client):
    c, _cfg, routes = client
    routes[NATIVE] = FakeResponse(native([LOADED]))

    r = c.post("/recording/start", json={"title": "fine"})

    assert r.status_code == 200, r.json()


def test_the_gate_can_be_switched_off(client):
    """Someone who installed with -SkipLMStudio runs the rule-based writer deliberately
    and must still be able to record."""
    c, cfg, routes = client
    routes[NATIVE] = FakeResponse(native([NOT_LOADED]))
    cfg.require_llm = False

    assert c.post("/recording/start", json={"title": "no llm here"}).status_code == 200


def test_llm_status_no_longer_claims_ready_with_nothing_loaded(client):
    """What /llm/status used to get wrong, and what both UIs now key the button on."""
    c, _cfg, routes = client
    routes[NATIVE] = FakeResponse(native([NOT_LOADED]))
    routes[OPENAI] = FakeResponse({"data": [{"id": "google/gemma-3-4b"}]})

    body = c.get("/llm/status").json()

    assert body["ready"] is False
    assert body["state"] == "no_model"
    assert body["required_to_record"] is True


# ---------------------------------------------------------------- shutdown


def test_shutdown_unloads_stops_and_quits_when_we_started_it(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    quit_called = {"n": 0}

    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: tmp_path / "lms")
    monkeypatch.setattr(llm_runtime, "_run", lambda cmd, timeout: (calls.append(cmd), (True, ""))[1])
    monkeypatch.setattr(llm_runtime, "_quit_app", lambda: quit_called.__setitem__("n", 1))

    llm_runtime._we_started_it = True
    llm_runtime.shutdown(Config())

    verbs = [c[1:3] for c in calls]
    assert ["unload", "--all"] in verbs
    assert ["server", "stop"] in verbs
    # Unload before stop: stopping the server does not free the weights.
    assert verbs.index(["unload", "--all"]) < verbs.index(["server", "stop"])
    assert quit_called["n"] == 1


def test_the_process_being_up_is_not_what_decides(monkeypatch, tmp_path):
    """LM Studio keeps a background service alive across launches, so "was the process
    running" is true almost always. Gating the quit on it meant LM Studio was never
    actually closed and the model stayed resident — measured on 0.4.2, where the process
    count went 9 -> 8 on exit and the app kept running. Whether *we started the server*
    is the signal that separates "someone is using this" from "a daemon is idling"."""
    quit_called = {"n": 0}
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: tmp_path / "lms")
    monkeypatch.setattr(llm_runtime, "_run", lambda cmd, timeout: (True, ""))
    monkeypatch.setattr(llm_runtime, "_quit_app", lambda: quit_called.__setitem__("n", 1))

    llm_runtime._we_started_it = True
    llm_runtime.shutdown(Config())

    assert quit_called["n"] == 1


def test_closing_lm_studio_can_be_switched_off(monkeypatch, tmp_path):
    quit_called = {"n": 0}
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: tmp_path / "lms")
    monkeypatch.setattr(llm_runtime, "_run", lambda cmd, timeout: (True, ""))
    monkeypatch.setattr(llm_runtime, "_quit_app", lambda: quit_called.__setitem__("n", 1))

    llm_runtime._we_started_it = True
    llm_runtime.shutdown(Config(close_llm_on_exit=False))

    # The model is still released; only the application is left open.
    assert quit_called["n"] == 0
    assert "left open" in llm_runtime.status()


def test_shutdown_touches_nothing_if_we_never_started_the_server(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr(llm_runtime, "_find_lms", lambda: tmp_path / "lms")
    monkeypatch.setattr(llm_runtime, "_run", lambda cmd, timeout: (calls.append(cmd), (True, ""))[1])
    monkeypatch.setattr(llm_runtime, "_quit_app", lambda: calls.append(["quit"]))

    llm_runtime._we_started_it = False
    llm_runtime.shutdown(Config())

    assert calls == []
