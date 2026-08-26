"""Starts a local language model server alongside the engine.

Without one running, drafts fall back to the rule-based structurer, which only groups
raw sentences by keyword — usable, but it needs editing. Since the app is meant to work
with nothing else open, the engine brings the model server up itself.

Only a server we started is shut down again: if the user already had LM Studio running
for their own work, we leave it exactly as we found it.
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
_we_started_it = False
_status = "not started"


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


def ensure_running(cfg: Config | None = None, preload: bool = True) -> None:
    """Bring a local model server up if one isn't already answering.

    Runs on a worker thread — starting LM Studio and loading a model takes seconds, and
    the engine must not block on it. Recording and transcription work regardless; only
    the quality of the written draft depends on this.
    """
    global _we_started_it
    cfg = cfg or Config.load()

    if _server_answers(cfg):
        _set_status("already running")
        return

    lms = _find_lms()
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
    ok, output = _run([str(lms), "load", wanted, "--yes"], timeout=300)
    _set_status(f"running ({wanted})" if ok else f"running ({wanted} loads on first use)")


def shutdown() -> None:
    """Stop the model server, but only if we were the ones who started it."""
    global _we_started_it
    with _state_lock:
        started_by_us = _we_started_it
        _we_started_it = False
    if not started_by_us:
        return
    lms = _find_lms()
    if lms is not None:
        _run([str(lms), "server", "stop"], timeout=30)
    _set_status("stopped")


def ensure_running_async(cfg: Config | None = None) -> None:
    threading.Thread(target=ensure_running, args=(cfg,), daemon=True).start()
