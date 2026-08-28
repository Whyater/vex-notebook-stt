"""In-process recording controller used by the GUI.

The CLI drives recording synchronously (start, block on Enter, stop). The GUI
can't block, so this owns a recorder plus a background processing thread and
exposes a pollable status snapshot instead.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..storage.db import Database

# Phases a caller can observe. 'processing' covers transcription through drafting;
# the human-readable `detail` carries the finer-grained step.
IDLE = "idle"
RECORDING = "recording"
PROCESSING = "processing"
ERROR = "error"


@dataclass
class _State:
    phase: str = IDLE
    session_id: int | None = None
    title: str | None = None
    started_at: float | None = None
    detail: str = ""
    error: str | None = None
    last_finished_session: int | None = None
    warnings: list[str] = field(default_factory=list)


class CannotStart(RuntimeError):
    """A recording couldn't begin, with a `code` saying whether anything can fix it.

    The distinction matters because the UIs offer a repair button. Only a session left
    marked 'recording' by an interrupted run is repairable; a microphone that won't open
    is not, and offering to "clear it and record" for that case produces a dialog that
    can be clicked forever without ever working — which is exactly what it did.
    """

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


# Codes the UIs branch on. Only STUCK_SESSION is worth offering a repair for.
IN_PROGRESS = "in_progress"
STUCK_SESSION = "stuck_session"
ENROLLMENT_ACTIVE = "enrollment_active"
MICROPHONE_UNAVAILABLE = "microphone_unavailable"
ENGINE_ERROR = "engine_error"


def _make_preview(cfg: Config):
    """Build the live preview, or None if it's switched off or can't be built.

    Never raises: the preview is a convenience, and no failure in it is worth costing
    someone their recording.
    """
    if not getattr(cfg, "live_preview", False):
        return None
    try:
        from .live_transcriber import LiveTranscriber

        return LiveTranscriber(cfg)
    except Exception:
        return None


def _transcript_snapshot(preview, phase: str) -> dict | None:
    """What the UIs should show in place of the old recording animation."""
    if phase != RECORDING:
        return None
    if preview is None:
        return {"status": "off", "note": "", "lines": []}
    return preview.snapshot()


class RecordingController:
    """Serializes one recording at a time and processes it off the request thread."""

    def __init__(self) -> None:
        # Reentrant: start()/stop()/acknowledge() return self.status(), which re-acquires.
        self._lock = threading.RLock()
        self._state = _State()
        self._recorder = None
        self._pending_path: Path | None = None
        self._preview = None

    # ---- queries ----

    def status(self) -> dict:
        with self._lock:
            s = self._state
            elapsed = time.monotonic() - s.started_at if (s.started_at and s.phase == RECORDING) else 0.0
            preview = self._preview
            return {
                "phase": s.phase,
                "session_id": s.session_id,
                "title": s.title,
                "elapsed_seconds": round(elapsed, 1),
                "detail": s.detail,
                "error": s.error,
                "last_finished_session": s.last_finished_session,
                "warnings": list(s.warnings),
                # Provisional text only, and only while the mic is open. It is never
                # stored; see live_transcriber's module docstring.
                #
                # null means "not recording". Recording with the preview switched off is
                # a different thing and says so: a UI that can't tell them apart sits on
                # "warming up…" for the whole session.
                "live_transcript": _transcript_snapshot(preview, s.phase),
            }

    def is_busy(self) -> bool:
        with self._lock:
            return self._state.phase in (RECORDING, PROCESSING)

    # ---- commands ----

    def start(self, title: str | None, cfg: Config) -> dict:
        from ..audio.capture import Recorder
        from .orchestrator import session_audio_path

        with self._lock:
            if self._state.phase in (RECORDING, PROCESSING):
                raise CannotStart("A recording is already in progress.", IN_PROGRESS)

            # The CLI marks its session 'recording' in the shared database. Without
            # this check a GUI recording would start alongside it and both would write
            # to the same pending file, corrupting whichever finished second.
            with Database(cfg.db_path) as db:
                active = db.list_sessions(limit=1, status="recording")
            if active:
                raise CannotStart(
                    f"Session {active[0].id} is already marked as recording. If that "
                    "recording was interrupted, clearing it will let this one start.",
                    STUCK_SESSION,
                )

            # Open the mic before touching the database so a failure leaves no orphan row.
            # Per-process filename so two engines can never share a scratch file.
            pending = session_audio_path(0).with_name(f"pending-{os.getpid()}.wav")
            preview = _make_preview(cfg)
            recorder = Recorder(pending, tap=preview.tap if preview is not None else None)
            try:
                recorder.start()
            except Exception as exc:
                # Nothing to repair here, and saying otherwise sends the user round a
                # dialog that cannot help. Name the real cause instead.
                raise CannotStart(
                    "The microphone couldn't be opened. Another app may be using it, or "
                    "macOS may be blocking access — check System Settings ▸ Privacy & "
                    f"Security ▸ Microphone. ({exc})",
                    MICROPHONE_UNAVAILABLE,
                ) from exc

            try:
                with Database(cfg.db_path) as db:
                    session_id = db.create_session(title=title or None, stt_model=cfg.stt_model)
            except Exception:
                # The mic is already open; releasing it here keeps a failed start from
                # leaking a live stream that nothing holds a reference to.
                recorder.stop()
                if preview is not None:
                    preview.stop()
                pending.unlink(missing_ok=True)
                raise

            # Started only once the session row exists, so a failed start never leaves
            # a preview thread running against a session that does not exist.
            if preview is not None:
                preview.start()

            self._recorder = recorder
            self._preview = preview
            self._pending_path = pending
            self._state = _State(
                phase=RECORDING,
                session_id=session_id,
                title=title,
                started_at=time.monotonic(),
                detail="Listening…",
            )
            return self.status()

    def import_audio(self, source: Path, title: str | None, cfg: Config) -> dict:
        """Turn an existing recording into a session, as if it had been recorded here.

        Deliberately routed through the same PROCESSING phase a live recording uses, so
        the progress line, the error handling and the jump-to-the-finished-session all
        behave identically — a phone memo should not be a second-class session.

        The audio is normalised to 16 kHz mono and stored where a recording's audio
        would be. That is what lets correction-from-transcript learn from it later: that
        path reads the session's audio back and would otherwise be handed an .m4a that
        libsndfile cannot seek into.
        """
        from .orchestrator import session_audio_path

        with self._lock:
            if self._state.phase in (RECORDING, PROCESSING):
                raise CannotStart(
                    "Finish the current session before importing another recording.",
                    IN_PROGRESS,
                )
            with Database(cfg.db_path) as db:
                session_id = db.create_session(title=title or None, stt_model=cfg.stt_model)
            self._state = _State(
                phase=PROCESSING,
                session_id=session_id,
                title=title,
                detail="Reading the audio…",
            )

        threading.Thread(
            target=self._import,
            args=(session_id, source, session_audio_path(session_id), cfg),
            daemon=True,
        ).start()
        return self.status()

    def _import(self, session_id: int, source: Path, destination: Path, cfg: Config) -> None:
        import shutil

        from ..audio.decode import discard, ensure_wav16k

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            work_path, is_temp = ensure_wav16k(source)
            if is_temp:
                shutil.move(str(work_path), str(destination))
            else:
                shutil.copyfile(str(work_path), str(destination))
        except Exception as exc:
            with self._lock:
                self._state.phase = ERROR
                self._state.error = f"Couldn't read that audio file: {exc}"
                self._state.detail = ""
            try:
                with Database(cfg.db_path) as db:
                    db.end_session(session_id, status="error")
            except Exception:
                pass
            return
        finally:
            # This was a copy made for the import; whatever the user picked is untouched
            # on their own disk.
            discard(source)

        self._process(session_id, destination, cfg)

    def stop(self, cfg: Config) -> dict:
        from .orchestrator import session_audio_path

        with self._lock:
            # Stopping is slow (the recorder waits on the OS audio layer), so a second
            # click can land while the first is still running. Treat that as a no-op
            # rather than an error the user has to dismiss.
            if self._state.phase == PROCESSING:
                return self.status()
            if self._state.phase != RECORDING or self._recorder is None:
                raise RuntimeError("Nothing is being recorded.")
            recorder = self._recorder
            session_id = self._state.session_id
            pending = self._pending_path
            preview = self._preview
            self._state.phase = PROCESSING
            self._state.detail = "Finishing recording…"
            self._recorder = None
            self._preview = None

        # Closing the audio device can take a moment (and up to several seconds if the
        # driver is slow), so hand the rest to a worker and answer immediately. Blocking
        # here made the Stop button feel dead and invited repeated clicking.
        threading.Thread(
            target=self._finalize, args=(recorder, session_id, pending, cfg, preview), daemon=True
        ).start()
        return self.status()

    def _finalize(
        self, recorder, session_id: int, pending: Path | None, cfg: Config, preview=None
    ) -> None:
        from .orchestrator import session_audio_path

        # Before anything else: the preview is finished the moment capture is, and its
        # Whisper model has to be released before the real one loads for the pass that
        # actually counts. Nothing it produced is carried forward.
        if preview is not None:
            preview.stop()

        duration = recorder.stop()
        audio_path = session_audio_path(session_id)
        if pending is not None and pending.exists():
            pending.replace(audio_path)

        warnings: list[str] = []
        if recorder.driver_unresponsive:
            warnings.append(
                "The audio driver didn't confirm it released the microphone. "
                "Your recording is safe, but check whether another app is using the mic."
            )
        if recorder.overflow_count:
            warnings.append(
                f"The audio driver dropped samples {recorder.overflow_count}× — "
                "some speech may be missing."
            )

        with self._lock:
            self._state.warnings = warnings

        if duration < 1:
            with Database(cfg.db_path) as db:
                db.end_session(session_id, status="error")
            audio_path.unlink(missing_ok=True)
            with self._lock:
                self._state.phase = ERROR
                self._state.error = "That recording was under a second — nothing to transcribe."
            return

        self._process(session_id, audio_path, cfg)

    def _process(self, session_id: int, audio_path: Path, cfg: Config) -> None:
        from .orchestrator import process_audio_into_session

        def progress(message: str) -> None:
            # Strip Rich markup the CLI path relies on; the GUI shows plain text.
            clean = str(message)
            for tag in ("[bold green]", "[/bold green]", "[yellow]", "[/yellow]", "[dim]", "[/dim]"):
                clean = clean.replace(tag, "")
            with self._lock:
                self._state.detail = clean.strip()[:200]

        def warn(message: str) -> None:
            with self._lock:
                if message not in self._state.warnings:
                    self._state.warnings.append(message)

        try:
            # A fresh connection: sqlite3 objects can't cross threads.
            with Database(cfg.db_path) as db:
                process_audio_into_session(
                    db, session_id, audio_path, cfg, progress=progress, on_warning=warn
                )
            with self._lock:
                self._state.phase = IDLE
                self._state.detail = ""
                self._state.session_id = None
                self._state.started_at = None
                self._state.last_finished_session = session_id
        except Exception as exc:
            # Set the in-memory state first: if the database is what failed, retrying it
            # here would raise again and kill this thread, stranding the UI on
            # "processing" forever with no way back.
            with self._lock:
                self._state.phase = ERROR
                self._state.error = str(exc)
                self._state.detail = ""
            try:
                with Database(cfg.db_path) as db:
                    db.set_session_status(session_id, "error")
            except Exception:
                pass

    def clear_warnings(self) -> dict:
        """Drop recorder warnings once the GUI has actually displayed them."""
        with self._lock:
            self._state.warnings = []
            return self.status()

    def acknowledge(self) -> dict:
        """Clear a terminal error/finished marker once the GUI has shown it."""
        with self._lock:
            if self._state.phase == ERROR:
                self._state = _State()
            else:
                self._state.last_finished_session = None
            return self.status()


class EnrollmentController:
    """Microphone enrollment driven from the GUI: start, then stop when ready."""

    def __init__(self) -> None:
        # Reentrant: start()/stop()/acknowledge() return self.status(), which re-acquires.
        self._lock = threading.RLock()
        self._recorder = None
        self._name: str | None = None
        self._path: Path | None = None
        self._started_at: float | None = None
        self._detail = ""
        self._error: str | None = None
        self._busy = False
        self._label = "default"

    def status(self) -> dict:
        with self._lock:
            elapsed = time.monotonic() - self._started_at if self._started_at else 0.0
            return {
                "active": self._recorder is not None,
                "processing": self._busy,
                "name": self._name,
                "label": self._label,
                "elapsed_seconds": round(elapsed, 1),
                "detail": self._detail,
                "error": self._error,
            }

    def start(self, name: str, label: str = "default") -> dict:
        import tempfile

        from ..audio.capture import Recorder

        with self._lock:
            if self._recorder is not None or self._busy:
                raise RuntimeError("An enrollment is already in progress.")
            self._label = (label or "default").strip().lower() or "default"
            path = Path(tempfile.gettempdir()) / f"enroll_{int(time.time())}.wav"
            recorder = Recorder(path)
            recorder.start()
            self._recorder = recorder
            self._path = path
            self._name = name
            self._started_at = time.monotonic()
            self._detail = "Listening…"
            self._error = None
            return self.status()

    def stop(self, cfg: Config) -> dict:
        with self._lock:
            if self._recorder is None:
                raise RuntimeError("No enrollment in progress.")
            recorder, path, name, label = self._recorder, self._path, self._name, self._label
            self._recorder = None
            self._started_at = None
            self._busy = True
            self._detail = "Computing voice profile…"

        duration = recorder.stop()
        if duration < 2:
            with self._lock:
                self._busy = False
                self._detail = ""
                self._error = "Too short — record at least a couple of seconds of speech."
            path.unlink(missing_ok=True)
            return self.status()

        threading.Thread(target=self._finish, args=(name, path, cfg, label), daemon=True).start()
        return self.status()

    def cancel(self) -> dict:
        """Abandon an in-flight enrollment and release the microphone."""
        with self._lock:
            recorder, path = self._recorder, self._path
            self._recorder = None
            self._started_at = None
            self._name = None
            self._detail = ""
            self._error = None
        if recorder is not None:
            recorder.stop()
        if path is not None:
            path.unlink(missing_ok=True)
        return self.status()

    def _finish(self, name: str, path: Path, cfg: Config, label: str = "default") -> None:
        from ..speaker.enrollment import enroll_from_file

        try:
            with Database(cfg.db_path) as db:
                enroll_from_file(db, name, path, progress=lambda _m: None, label=label)
            with self._lock:
                self._busy = False
                self._detail = ""
                self._name = None
        except Exception as exc:
            with self._lock:
                self._busy = False
                self._detail = ""
                self._error = str(exc)
        finally:
            path.unlink(missing_ok=True)

    def acknowledge(self) -> dict:
        with self._lock:
            self._error = None
            return self.status()


enrollment = EnrollmentController()


controller = RecordingController()
