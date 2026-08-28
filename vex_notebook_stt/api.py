from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware

from . import llm_runtime
from .config import Config
from .session import live
from .storage.db import Database

# The process this engine's lifetime is tied to, or None when it was started by hand.
# Reported by /health; see that endpoint for why it matters.
_PARENT_PID: int | None = None

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Bring the local language model up alongside the engine, on a worker thread so a
    # slow start never delays recording. Without it drafts silently fall back to the
    # rule-based writer.
    if _autostart_llm_enabled():
        llm_runtime.ensure_running_async()
    # Retained audio is only useful for a couple of days; sweep it on startup so it
    # can't quietly accumulate for anyone who never runs `gc` by hand.
    _sweep_expired_audio()
    yield
    # Runs on graceful shutdown (the app sends SIGTERM on quit). A plain signal
    # handler doesn't work here: uvicorn installs its own and replaces it.
    _release_recording_resources()
    llm_runtime.shutdown()


def _sweep_expired_audio() -> None:
    try:
        with Database(Config.load().db_path) as database:
            for row in database.list_expired_audio():
                if row["file_path"]:
                    Path(row["file_path"]).unlink(missing_ok=True)
                database.mark_audio_deleted(row["session_id"])
    except Exception:
        pass  # never let housekeeping stop the engine from starting

    # Scratch files from a run that was interrupted before its rename. Nothing tracks
    # these, so without this they sit in the cache forever. Only touch ones older than
    # a day, so a recording in flight is never pulled out from under itself.
    try:
        import os
        import time

        from .session.orchestrator import session_audio_path

        cutoff = time.time() - 24 * 3600
        for stale in session_audio_path(0).parent.glob("pending-*.wav"):
            if stale.stat().st_mtime < cutoff and f"-{os.getpid()}." not in stale.name:
                stale.unlink(missing_ok=True)
    except Exception:
        pass


def _autostart_llm_enabled() -> bool:
    return bool(getattr(Config.load(), "autostart_llm", True))


app = FastAPI(title="VEX Notebook STT API", lifespan=_lifespan)

# The SwiftUI app talks to this over localhost only; CORS is permissive
# because it's a local loopback API, not something exposed to the network.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _db() -> Database:
    cfg = Config.load()
    return Database(cfg.db_path)


# ---- web UI (the Windows/Linux front end; macOS has a native app) ----

_WEB_DIR = Path(__file__).parent / "web"


@app.get("/app/{asset}")
def web_asset(asset: str):
    """Serve the bundled UI. Names are matched against a fixed set rather than
    joined onto a path, so a crafted request can't walk out of the directory."""
    allowed = {"app.js": "text/javascript", "index.html": "text/html"}
    if asset not in allowed:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(_WEB_DIR / asset, media_type=allowed[asset])


@app.get("/")
def web_index():
    return FileResponse(_WEB_DIR / "index.html", media_type="text/html")


@app.get("/health")
def health():
    """Report database reachability too — a running server with an unusable
    database would otherwise look healthy while every other endpoint fails.

    `parent_pid` is who this engine is tied to, and it exists to close a race on
    startup. An engine whose parent has died is seconds from exiting on its own, so a
    newly launched app that adopted it would lose its engine moments later and sit on
    "engine unavailable" with no way back but a manual restart. Reporting the pid lets
    the caller tell "this one is about to go" from "someone is running their own".
    """
    cfg = Config.load()
    body = {"parent_pid": _PARENT_PID}
    try:
        with Database(cfg.db_path) as database:
            database.list_sessions(limit=1)
        return {"status": "ok", "db_path": cfg.db_path, **body}
    except Exception as exc:
        return {
            "status": "error",
            "db_path": cfg.db_path,
            "detail": f"Can't open the database at {cfg.db_path}: {exc}",
            **body,
        }


@app.get("/sessions")
def list_sessions(limit: int = 50, status: Optional[str] = None):
    with _db() as database:
        sessions = database.list_sessions(limit=limit, status=status)
        counts = database.segment_counts([s.id for s in sessions])
        return [{**asdict(s), "segment_count": counts[s.id]} for s in sessions]


@app.get("/sessions/{session_id}")
def get_session(session_id: int):
    with _db() as database:
        s = database.get_session(session_id)
        if not s:
            raise HTTPException(status_code=404, detail="Session not found")
        segments = [asdict(seg) for seg in database.get_segments(session_id)]
        entry = database.get_latest_notebook_entry(session_id)
        retention = database.get_audio_retention(session_id)
        audio_path = retention["file_path"] if retention else None
        return {
            "session": asdict(s),
            "segments": segments,
            "notebook_entry": asdict(entry) if entry else None,
            "duration_ms": database.session_duration_ms(session_id),
            # Present while the raw audio is still retained, so a thin transcript can
            # be re-run instead of being the only record.
            "audio_path": audio_path if audio_path and Path(audio_path).exists() else None,
        }


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    # Deleting the session that's mid-recording leaves the engine writing transcript
    # rows against an id that no longer exists, and stuck believing it's still busy.
    live_status = live.controller.status()
    if live_status["session_id"] == session_id and live_status["phase"] in ("recording", "processing"):
        raise HTTPException(
            status_code=409,
            detail="That session is still being recorded. Stop it first.",
        )
    with _db() as database:
        if not database.get_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        database.delete_session(session_id)
        return {"deleted": session_id}


class AssignSpeaker(BaseModel):
    # None clears the attribution back to Unknown.
    speaker: Optional[str] = None
    learn: bool = True
    spread: bool = True


@app.patch("/sessions/{session_id}/segments/{segment_id}")
def assign_segment_speaker(session_id: int, segment_id: int, body: AssignSpeaker):
    """Attribute one transcript line by hand, and learn that voice from its audio."""
    from .speaker.correction import assign_speaker

    with _db() as database:
        segment = database.get_segment(segment_id)
        if segment is None or segment.session_id != session_id:
            raise HTTPException(status_code=404, detail="No such line in this session")
        try:
            result = assign_speaker(
                database, segment_id, body.speaker, Config.load(),
                learn=body.learn, spread=body.spread,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return {
            "segment_id": result.segment_id,
            "speaker": result.speaker,
            "learned": result.learned,
            "also_attributed": result.also_attributed,
            "detail": result.detail,
        }


@app.post("/sessions/{session_id}/reattribute")
def reattribute(session_id: int):
    """Re-check this session's unnamed lines against the current voice profiles."""
    from .speaker.correction import reattribute_session

    with _db() as database:
        if not database.get_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        named = reattribute_session(database, session_id, Config.load())
        return {"attributed": named}


@app.post("/sessions/repair")
def repair_sessions():
    """Clear sessions left mid-flight, so a crash can't block recording forever.

    Without this the only fix is the CLI, which defeats the point of the app.
    """
    cleared = []
    with _db() as database:
        for status in ("recording", "transcribing", "structuring"):
            for s in database.list_sessions(limit=100, status=status):
                database.end_session(s.id, status="error")
                cleared.append(s.id)
    return {"cleared": cleared}


@app.get("/speakers")
def list_speakers(active_only: bool = False):
    with _db() as database:
        return [
            {**asdict(sp), "embedding": None}  # never ship raw embedding bytes over the API
            for sp in database.list_speakers(active_only=active_only)
        ]


@app.get("/speakers/{name}/variants")
def speaker_variants(name: str):
    with _db() as database:
        speaker = database.get_speaker_by_name(name)
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker not found")
        return [
            {"label": v["label"], "sample_count": v["sample_count"], "created_at": v["created_at"]}
            for v in database.list_speaker_variants(speaker.id)
        ]


@app.delete("/speakers/{name}/variants/{label}")
def delete_speaker_variant(name: str, label: str):
    if label == "default":
        raise HTTPException(status_code=409, detail="The default profile can't be removed.")
    with _db() as database:
        speaker = database.get_speaker_by_name(name)
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker not found")
        if not database.delete_speaker_variant(speaker.id, label):
            raise HTTPException(status_code=404, detail="No such voice profile")
        return {"removed": label}


@app.post("/speakers/{name}/deactivate")
def deactivate_speaker(name: str):
    with _db() as database:
        if not database.get_speaker_by_name(name):
            raise HTTPException(status_code=404, detail="Speaker not found")
        database.set_speaker_active(name, False)
        return {"name": name, "active": False}


@app.get("/llm/status")
def llm_status():
    """What the draft writer will be: a local model, or the rule-based fallback.

    This used to answer from the structurer's `available()`, which only asks whether the
    OpenAI-compatible endpoint lists a chat model — and LM Studio lists everything it has
    downloaded whether or not any of it is loaded. It therefore reported "ready" with an
    empty GPU. `readiness()` inspects the load state properly.
    """
    cfg = Config.load()
    state = llm_runtime.readiness(cfg)
    return {**state, "required_to_record": bool(getattr(cfg, "require_llm", False))}


@app.get("/config")
def get_config():
    cfg = Config.load()
    return cfg.__dict__


# ---- live recording control (used by the macOS app so nothing needs a terminal) ----


class StartRecording(BaseModel):
    title: str | None = None


class StartEnrollment(BaseModel):
    name: str
    # Which version of this person's voice is being recorded: default, sick, whisper…
    label: str = "default"


@app.get("/recording/status")
def recording_status():
    return live.controller.status()


def _cannot_start(message: str, code: str) -> JSONResponse:
    """A 409 that says *which* failure it is.

    `detail` stays a plain string so anything already displaying it keeps working; the
    `code` beside it is what lets a UI decide whether to offer a repair. Without it every
    failure looked like a stuck session, and the resulting "Clear It and Record" button
    could be pressed indefinitely against a problem clearing sessions cannot touch.
    """
    return JSONResponse(status_code=409, content={"detail": message, "code": code})


LLM_NOT_READY = "llm_not_ready"

_LLM_BLOCKED = {
    "loading": (
        "The language model is still loading. Give it a few seconds and press Record "
        "again."
    ),
    "no_model": (
        "No language model is loaded, so this session's write-up would come from the "
        "rule-based writer instead. Open LM Studio and load a chat model, then press "
        "Record again."
    ),
    "no_server": (
        "LM Studio isn't running, so there's nothing to write the notebook draft. Open "
        "it and load a chat model, then press Record again."
    ),
}


@app.post("/recording/start")
def recording_start(body: StartRecording):
    if live.enrollment.status()["active"]:
        return _cannot_start("Finish enrolling the voice first.", live.ENROLLMENT_ACTIVE)

    # Checked before the microphone opens. A build session can't be re-run, and finding
    # out afterwards that the draft was rule-based is the expensive way to learn the
    # model was never loaded.
    cfg = Config.load()
    if getattr(cfg, "require_llm", False):
        state = llm_runtime.readiness(cfg)
        if not state["ready"]:
            message = _LLM_BLOCKED.get(state["state"], _LLM_BLOCKED["no_server"])
            if cfg.autostart_llm and state["state"] != "loading":
                # It should have come up on its own; say so rather than leaving the
                # user to wonder whether they were meant to start it by hand.
                llm_runtime.ensure_running_async(cfg)
                message += " (Trying to start it now.)"
            return _cannot_start(message, LLM_NOT_READY)
    try:
        return live.controller.start(body.title, Config.load())
    except live.CannotStart as exc:
        return _cannot_start(str(exc), exc.code)
    except Exception as exc:
        return _cannot_start(str(exc), live.ENGINE_ERROR)


@app.post("/recording/stop")
def recording_stop():
    try:
        return live.controller.stop(Config.load())
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc))


# A very long meeting is a few hundred megabytes; this is a guard against a runaway
# client filling the disk, not a real limit anyone should meet.
MAX_IMPORT_BYTES = 2 * 1024 * 1024 * 1024


@app.post("/sessions/import")
async def import_recording(request: Request, filename: str = "", title: Optional[str] = None):
    """Process an audio file into a session, exactly as if it had been recorded here.

    The body is the raw file, streamed straight to disk — a phone memo of a two-hour
    build session is large, and buffering it in memory to no purpose would be the one
    part of this that fails on a school laptop. Sent raw rather than as multipart so the
    engine needs no extra dependency: an install that works offline at a competition is
    worth more than the convenience of a form encoding.
    """
    from .audio.decode import UnreadableAudio, discard, probe_duration
    from .session.orchestrator import session_audio_path

    incoming = session_audio_path(0).with_name(f"import-{os.getpid()}-{int(time.time())}")
    incoming.parent.mkdir(parents=True, exist_ok=True)

    written = 0
    try:
        with open(incoming, "wb") as out:
            async for chunk in request.stream():
                written += len(chunk)
                if written > MAX_IMPORT_BYTES:
                    raise ValueError("That file is too large to import.")
                out.write(chunk)
    except Exception as exc:
        discard(incoming)
        return JSONResponse(status_code=413, content={"detail": str(exc)})

    if not written:
        discard(incoming)
        return JSONResponse(status_code=400, content={"detail": "No file was received."})

    # Fail before a session exists, so picking the wrong file leaves a message rather
    # than an errored row in the notebook.
    try:
        duration = probe_duration(incoming)
    except UnreadableAudio as exc:
        discard(incoming)
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    if duration and duration < 1:
        discard(incoming)
        return JSONResponse(
            status_code=400,
            content={"detail": "That recording is under a second — there's nothing to transcribe."},
        )

    stem = Path(filename).stem if filename else ""
    try:
        return live.controller.import_audio(incoming, title or stem or None, Config.load())
    except live.CannotStart as exc:
        discard(incoming)
        return _cannot_start(str(exc), exc.code)
    except Exception as exc:
        discard(incoming)
        return _cannot_start(str(exc), live.ENGINE_ERROR)


@app.post("/recording/acknowledge")
def recording_acknowledge():
    return live.controller.acknowledge()


@app.post("/recording/clear-warnings")
def recording_clear_warnings():
    return live.controller.clear_warnings()


@app.get("/enrollment/status")
def enrollment_status():
    return live.enrollment.status()


@app.post("/enrollment/start")
def enrollment_start(body: StartEnrollment):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="A name is required.")
    if live.controller.is_busy():
        raise HTTPException(status_code=409, detail="Finish the current recording first.")
    try:
        return live.enrollment.start(name, body.label)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/enrollment/stop")
def enrollment_stop():
    try:
        return live.enrollment.stop(Config.load())
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/enrollment/cancel")
def enrollment_cancel():
    return live.enrollment.cancel()


@app.post("/enrollment/acknowledge")
def enrollment_acknowledge():
    return live.enrollment.acknowledge()


def _release_recording_resources() -> None:
    """Finalize anything in flight so a shutdown mid-recording is recoverable.

    Stopping the recorder writes a valid WAV header, and marking the session as failed
    keeps it from blocking the next recording as a permanently 'recording' row. The
    audio is left on disk so it can be recovered with `record import`.
    """
    from .session import live
    from .session.orchestrator import session_audio_path

    controller = live.controller
    recorder = controller._recorder
    controller._recorder = None
    preview = controller._preview
    controller._preview = None
    session_id = controller._state.session_id
    pending = controller._pending_path

    # Stop the preview first: its worker holds a Whisper model and would otherwise keep
    # the interpreter busy while we are trying to shut down.
    if preview is not None:
        try:
            preview.stop(timeout=1.0)
        except Exception:
            pass
    if recorder is not None:
        try:
            recorder.stop()
        except Exception:
            pass
    if session_id is not None:
        try:
            if pending is not None and pending.exists():
                pending.replace(session_audio_path(session_id))
            with Database(Config.load().db_path) as db:
                if db.get_session(session_id) and db.get_session(session_id).status == "recording":
                    db.end_session(session_id, status="error")
        except Exception:
            pass
    try:
        live.enrollment.cancel()
    except Exception:
        pass


def _parent_is_alive(pid: int) -> bool:
    """Is the process that launched us still running?

    `os.kill(pid, 0)` is the usual POSIX probe, but on Windows os.kill ignores the
    signal and calls TerminateProcess — it would kill the very app we're watching.
    """
    import os
    import sys

    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        # LIMITED, not PROCESS_QUERY_INFORMATION (0x0400): the full right is refused
        # across integrity levels, and a refusal here reads as "parent is gone" and
        # shuts the engine down underneath a perfectly healthy app.
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        # Declare the signatures: a HANDLE is pointer-sized, and ctypes would otherwise
        # truncate it to a 32-bit int on 64-bit Windows.
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)

        handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # EPERM means the process exists but belongs to someone else — only a lookup
        # failure means it is gone. Reading this as "parent died" would shut the engine
        # down mid-recording, which is the same mistake the Windows branch above avoids.
        return True
    except OSError:
        return False


def _watch_parent(parent_pid: int, interval: float = 2.0) -> None:
    """Exit when the process that launched us goes away.

    The macOS app starts this engine as a child, but macOS does not kill children
    when a parent exits — so without this, quitting (or force-quitting, or crashing)
    the app would leave an engine holding the port and the microphone forever.
    """
    import os
    import time

    while True:
        time.sleep(interval)
        if not _parent_is_alive(parent_pid):
            # Parent is gone. Release the mic and finalize in-flight work, then exit
            # hard so uvicorn's shutdown can't block on anything.
            _release_recording_resources()
            llm_runtime.shutdown()
            os._exit(0)


def run(host: str = "127.0.0.1", port: int = 8756, parent_pid: int | None = None) -> None:
    import os
    import threading

    import uvicorn

    global _PARENT_PID
    _PARENT_PID = parent_pid
    if parent_pid:
        threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
