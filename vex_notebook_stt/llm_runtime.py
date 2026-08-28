"""Starts a local language model server alongside the engine.

Without one running, drafts fall back to the rule-based structurer, which only groups
raw sentences by keyword — usable, but it needs editing. Since the app is meant to work
with nothing else open, the engine brings the model server up itself.

Only a server we started is shut down again: if the user already had LM Studio running
for their own work, we leave it exactly as we found it. When it was ours, closing the
notebook app releases the model, stops the server, and quits LM Studio — otherwise it
sits holding several gigabytes long after the thing that wanted it has gone.
"""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

from .config import Config

_LMS_CANDIDATES = (
    # macOS / Linux
    Path.home() / ".lmstudio/bin/lms",
    Path.home() / ".cache/lm-studio/bin/lms",
    Path("/usr/local/bin/lms"),
    # Windows
    Path.home() / ".lmstudio/bin/lms.exe",
    Path.home() / "AppData/Local/LM-Studio/bin/lms.exe",
    Path.home() / "AppData/Local/Programs/lm-studio/resources/app/.webpack/lms.exe",
)

_state_lock = threading.Lock()
# Held for the whole of ensure_running, not just the state updates it makes.
#
# `lms load` starts a *new instance* of a model rather than reusing one, so two callers
# that both look and both find nothing loaded will both load, and the copies stack:
# ":2", ":3", and so on, each holding the model's full weight. Two things call this
# concurrently — the engine's own startup and a refused Record press asking it to try
# again — and on an 8 GB machine a handful of duplicates is the difference between
# working and swapping.
_load_lock = threading.RLock()
_we_started_it = False
# Whether we are the reason a model is resident. Tracked separately from the server:
# LM Studio keeps its server up across launches for a lot of people, so "we started the
# server" is often false even though the engine is what put 3 GB in memory, and using
# it alone to decide whether to clean up means never cleaning up.
_we_loaded_model = False
_status = "not started"
_loaded_model: str | None = None

# Chat-capable model types in LM Studio's native API. A vision-language model answers
# chat completions perfectly well, and the default recommendation (gemma-3-4b) reports
# itself as "vlm" — treating only "llm" as usable would reject it.
CHAT_MODEL_TYPES = ("llm", "vlm")


def status() -> str:
    with _state_lock:
        return _status


def _set_status(message: str) -> None:
    global _status
    with _state_lock:
        _status = message


def _find_lms() -> Path | None:
    for candidate in _LMS_CANDIDATES:
        if candidate.is_file():
            return candidate
    found = shutil.which("lms")
    return Path(found) if found else None


def _native_api_url(cfg: Config) -> str:
    """LM Studio's own API, alongside the OpenAI-compatible one it also serves."""
    return cfg.openai_compat_url.rstrip("/").removesuffix("/v1") + "/api/v0"


def _native_models(cfg: Config, timeout: float = 2.0) -> tuple[bool, list[dict]]:
    """(is this LM Studio, its model list). One round trip; callers need both halves."""
    try:
        import requests

        resp = requests.get(f"{_native_api_url(cfg)}/models", timeout=timeout)
        if resp.status_code != 200:
            return False, []
        return True, resp.json().get("data", [])
    except Exception:
        return False, []


def _first_loaded_chat(models: list[dict]) -> str | None:
    for model in models:
        if model.get("state") == "loaded" and model.get("type") in CHAT_MODEL_TYPES:
            return model.get("id")
    return None


def loaded_chat_model(cfg: Config | None = None, timeout: float = 2.0) -> str | None:
    """The id of a chat model that is actually loaded into memory, or None.

    This cannot be answered from the OpenAI-compatible `/v1/models`, which is the trap
    the recording gate was built to avoid: LM Studio lists every *downloaded* model
    there whether or not any of them is loaded. Measured on 0.4.2 with nothing loaded,
    it returns the full catalogue — so "the server answered" was being read as "a model
    is ready", and a session could be recorded whose draft then fell back to the
    rule-based writer with no warning.

    LM Studio's native API carries a `state` per model, which does distinguish them.
    Returns None if nothing is loaded; raises nothing.
    """
    cfg = cfg or Config.load()
    return _first_loaded_chat(_native_models(cfg, timeout)[1])


def _server_answers(cfg: Config, timeout: float = 2.0) -> bool:
    try:
        import requests

        resp = requests.get(f"{cfg.openai_compat_url.rstrip('/')}/models", timeout=timeout)
        return resp.status_code == 200
    except Exception:
        return False


def _run(cmd: list[str], timeout: float) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode == 0, (proc.stdout + proc.stderr).strip()
    except Exception as exc:
        return False, str(exc)


def _quit_app() -> None:
    """Close the LM Studio application itself."""
    import subprocess
    import sys

    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/IM", "LM Studio.exe"], capture_output=True, timeout=20)
        elif sys.platform == "darwin":
            # Ask it to quit rather than killing it, so it writes its own state out.
            subprocess.run(
                ["osascript", "-e", 'quit app "LM Studio"'], capture_output=True, timeout=20
            )
        else:
            subprocess.run(["pkill", "-f", "LM Studio"], capture_output=True, timeout=20)
    except Exception:
        pass  # shutdown is best-effort; never let it hold up the engine exiting


def ensure_running(cfg: Config | None = None, preload: bool = True) -> None:
    """Bring a local model server up if one isn't already answering.

    Runs on a worker thread — starting LM Studio and loading a model takes seconds, and
    the engine must not block on it. Recording and transcription work regardless; only
    the quality of the written draft depends on this.
    """
    global _we_started_it
    cfg = cfg or Config.load()

    # Serialised: see _load_lock. Everything below can issue `lms load`, and two of
    # these running at once is how duplicate instances appear.
    with _load_lock:
        _ensure_running_locked(cfg, preload)


def _ensure_running_locked(cfg: Config, preload: bool) -> None:
    global _we_started_it

    lms = _find_lms()

    if _server_answers(cfg):
        # The server being up is not the same as a model being loaded, and it was
        # previously treated as the finish line — leaving LM Studio idling with nothing
        # in memory and the first draft falling back to the rule-based writer.
        _set_status("already running")
        if preload and lms is not None:
            _preload_model(cfg, lms)
        return

    if lms is None:
        _set_status("LM Studio not installed — drafts will use the rule-based writer")
        return

    _set_status("starting LM Studio…")
    ok, output = _run([str(lms), "server", "start"], timeout=90)
    if not ok:
        _set_status(f"couldn't start LM Studio: {output[:160]}")
        return

    if not _server_answers(cfg, timeout=5):
        _set_status("LM Studio started but isn't answering yet")
        return

    with _state_lock:
        _we_started_it = True
    _set_status("running")

    if preload:
        _preload_model(cfg, lms)


def _preload_model(cfg: Config, lms: Path) -> None:
    """Load a chat model into memory so the first draft isn't slow.

    LM Studio will JIT-load on demand anyway, so failure here costs latency, not
    function.
    """
    global _loaded_model, _we_loaded_model

    # Clear up copies left by an older engine, which loaded unconditionally on every
    # startup. Someone who has been running this for a while can have several resident
    # before they ever open the app, and nothing else will ever remove them.
    dropped = collapse_duplicate_instances(cfg)
    if dropped:
        _set_status(f"released {dropped} duplicate model instance(s) left by an earlier run")

    already = loaded_chat_model(cfg)
    if already and not cfg.openai_compat_model:
        with _state_lock:
            _loaded_model = already
        _set_status(f"running ({already})")
        return

    try:
        import requests

        resp = requests.get(f"{cfg.openai_compat_url.rstrip('/')}/models", timeout=5)
        models = [m.get("id", "") for m in resp.json().get("data", [])]
    except Exception:
        return

    wanted = cfg.openai_compat_model or next(
        (m for m in models if m and "embed" not in m.lower()), None
    )
    if not wanted:
        _set_status("running (no chat model downloaded in LM Studio)")
        return

    _set_status(f"loading {wanted}…")
    ok, _output = _run([str(lms), "load", wanted, "--yes"], timeout=300)
    # Trust the model list, not the exit code: `lms load` has been seen to report
    # success while nothing ended up resident, and the recording gate keys on this.
    settled = loaded_chat_model(cfg) if ok else None
    with _state_lock:
        _loaded_model = settled
        _we_loaded_model = bool(settled)
    if settled:
        _set_status(f"running ({settled})")
    else:
        _set_status(f"running ({wanted} loads on first use)")


def collapse_duplicate_instances(cfg: Config | None = None) -> int:
    """Unload extra copies of the same model, keeping one. Returns how many went.

    `lms load` starts a new instance every time rather than reusing an existing one, and
    the engine used to call it on every startup with no check at all — so a copy
    accumulated per launch. Found in the wild at eight copies of a 3 GB model on an 8 GB
    machine, which leaves it swapping rather than working.

    The check that prevents new duplicates is in _preload_model; this clears up any left
    behind by a version that didn't have it.
    """
    cfg = cfg or Config.load()
    lms = _find_lms()
    if lms is None:
        return 0

    with _load_lock:
        _is_lm_studio, models = _native_models(cfg)
        loaded = [m for m in models
                  if m.get("state") == "loaded" and m.get("type") in CHAT_MODEL_TYPES]
        # Instances of one model are "name", "name:2", "name:3"… so the base name is
        # what identifies duplicates of the same weights.
        seen: set[str] = set()
        extras = []
        for model in loaded:
            identifier = model.get("id") or ""
            base = identifier.split(":")[0]
            if base in seen:
                extras.append(identifier)
            else:
                seen.add(base)

        for identifier in extras:
            _run([str(lms), "unload", identifier], timeout=60)
        return len(extras)


def shutdown(cfg: Config | None = None) -> None:
    """Release the model, stop the server, and close LM Studio.

    The rule is: undo whatever *we* caused. Two things count, and the second one is the
    reason this is not simply "did we start the server":

      * we started the local server, or
      * we loaded a model into a server that was already up.

    Gating on the server alone looked reasonable and was wrong in practice. LM Studio
    keeps its server running across launches for a lot of setups, so the engine would
    find it up, load 3 GB into it, and then decline to clean any of it up on the grounds
    that the server "wasn't ours" — leaving LM Studio open with the model resident long
    after the app that wanted it had gone. Observed exactly that: app closed, engine
    exited, LM Studio still holding the model on an 8 GB machine.

    If we caused neither, someone is using LM Studio for their own work and nothing here
    is touched.
    """
    global _we_started_it, _loaded_model, _we_loaded_model
    cfg = cfg or Config.load()
    with _state_lock:
        started_server = _we_started_it
        loaded_model = _we_loaded_model
        _we_started_it = False
        _we_loaded_model = False
        _loaded_model = None

    if not (started_server or loaded_model):
        _set_status("stopped (LM Studio untouched — it was already in use)")
        return

    lms = _find_lms()
    if lms is not None:
        # Unload first. Stopping the server does not free the weights, and quitting
        # without unloading leaves LM Studio to reload them on next launch.
        _run([str(lms), "unload", "--all"], timeout=60)
        if started_server:
            _run([str(lms), "server", "stop"], timeout=30)

    if getattr(cfg, "close_llm_on_exit", True):
        _quit_app()
        _set_status("stopped (LM Studio closed)")
    else:
        _set_status("stopped (model unloaded, LM Studio left open)")


def readiness(cfg: Config | None = None) -> dict:
    """Is a language model actually ready to write a draft?

    Returns {ready, model, state, detail}. `state` is one of:

      loaded       a chat model is resident and will answer
      loading      autostart is still working; waiting is the right response
      no_model     LM Studio is up but nothing is loaded
      no_server    nothing is answering on the configured endpoint
      unknown      an OpenAI-compatible server that isn't LM Studio, so its load state
                   can't be inspected — treated as ready, because refusing to record
                   over something we simply cannot see would be worse than the risk
    """
    cfg = cfg or Config.load()
    detail = status()

    is_lm_studio, models = _native_models(cfg)
    if is_lm_studio:
        model = _first_loaded_chat(models)
        if model:
            return {"ready": True, "model": model, "state": "loaded", "detail": detail}
        state = "loading" if "loading" in detail else "no_model"
        return {"ready": False, "model": None, "state": state, "detail": detail}

    # Not LM Studio. Something else OpenAI-compatible may still be serving.
    if _server_answers(cfg):
        return {"ready": True, "model": None, "state": "unknown", "detail": detail}

    # Ollama is a legitimate alternative backend; only report no_server if it is absent
    # too, otherwise the gate would block a perfectly working setup.
    try:
        import requests

        if requests.get(f"{cfg.ollama_url.rstrip('/')}/api/tags", timeout=2).status_code == 200:
            return {"ready": True, "model": cfg.ollama_model, "state": "unknown",
                    "detail": detail}
    except Exception:
        pass

    state = "loading" if ("starting" in detail or "loading" in detail) else "no_server"
    return {"ready": False, "model": None, "state": state, "detail": detail}


def ensure_running_async(cfg: Config | None = None) -> None:
    threading.Thread(target=ensure_running, args=(cfg,), daemon=True).start()
