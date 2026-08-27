from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .config import Config
from .storage.db import Database

app = typer.Typer(help="Local, offline engineering-notebook assistant for VEX Robotics teams.")
session_app = typer.Typer(help="Manage recorded sessions.")
speaker_app = typer.Typer(help="Manage enrolled team member voice profiles.")
config_app = typer.Typer(help="View or edit configuration.")
record_app = typer.Typer(help="Record and process a build session.")
app.add_typer(session_app, name="session")
app.add_typer(speaker_app, name="speaker")
app.add_typer(config_app, name="config")
app.add_typer(record_app, name="record")

console = Console()


def _friendly_time(iso: Optional[str]) -> str:
    """Render a stored UTC timestamp in the user's local time."""
    if not iso:
        return "-"
    from datetime import datetime

    try:
        local = datetime.fromisoformat(iso).astimezone()
    except ValueError:
        return iso
    # Build the hour by hand rather than with %-I: the "-" padding flag is a glibc
    # extension, and Windows' strftime rejects the whole format string, which would
    # quietly drop every timestamp back to raw ISO text.
    hour = local.hour % 12 or 12
    return f"{local.strftime('%b %d, %Y')} at {hour}:{local.strftime('%M %p')}"


def _friendly_duration(ms: int) -> str:
    seconds = ms // 1000
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m {seconds % 60:02d}s"


def _db(db_path: Optional[str]) -> Database:
    cfg = Config.load()
    path = db_path or cfg.db_path
    return Database(path)


@record_app.command("start")
def record_start(
    title: Optional[str] = typer.Option(None, help="Optional session title."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
    model: Optional[str] = typer.Option(None, help="faster-whisper model size, e.g. small.en."),
    device: Optional[str] = typer.Option(None, help="Input device index or name."),
):
    """Record a build session, then transcribe and structure it.

    Records until you press Enter. Processing runs after you stop.
    """
    from .audio.capture import Recorder
    from .session.orchestrator import process_audio_into_session, session_audio_path

    cfg = Config.load()
    if model:
        cfg.stt_model = model

    with _db(db) as database:
        active = database.list_sessions(limit=1, status="recording")
        if active:
            console.print(
                f"[yellow]Session {active[0].id} is already marked as recording.[/yellow] "
                "Only one recording at a time should write to a shared database.\n"
                "[dim]If that session crashed, clear it with:  vex-notebook session repair[/dim]"
            )
            raise typer.Exit(code=1)

        # Open the microphone before creating the session row, so a bad device
        # doesn't leave an orphan session stuck in 'recording' forever.
        # Per-process name so a CLI and a GUI recording can never share a scratch file.
        pending_path = session_audio_path(0).with_name(f"pending-{os.getpid()}.wav")
        recorder = Recorder(pending_path, device=_parse_device(device))
        try:
            recorder.start()
        except Exception as exc:
            console.print(f"[red]Couldn't open the microphone:[/red] {exc}")
            console.print("[dim]List available inputs with:  vex-notebook record devices[/dim]")
            raise typer.Exit(code=1)

        session_id = database.create_session(title=title, stt_model=cfg.stt_model)
        audio_path = session_audio_path(session_id)
        console.print(f"[bold green]● Recording[/bold green] session {session_id}. Press Enter to stop.")
        try:
            input()
        except (KeyboardInterrupt, EOFError):
            # Ctrl-C, or stdin isn't a terminal (piped/backgrounded) — stop cleanly either way.
            pass
        console.print("[dim]Stopping…[/dim]")
        duration = recorder.stop()
        pending_path.replace(audio_path)
        if recorder.driver_unresponsive:
            console.print(
                "[yellow]The audio driver didn't confirm it released the microphone "
                "in time.[/yellow] Whatever was captured up to that point is still\n"
                "safe and will be processed normally, but if this happens repeatedly, "
                "check whether another app (Zoom, screen recording,\nvideo call) is "
                "holding the mic, or try a different --device."
            )
        console.print(f"Stopped after {_friendly_duration(int(duration * 1000))}. Processing…")
        if recorder.overflow_count:
            console.print(
                f"[yellow]Note:[/yellow] the audio driver dropped samples "
                f"{recorder.overflow_count}× — some speech may be missing."
            )
        if duration < 1:
            console.print("[yellow]That recording was under a second — nothing to transcribe.[/yellow]")
            audio_path.unlink(missing_ok=True)
            database.end_session(session_id, status="error")
            raise typer.Exit(code=1)

        try:
            count = process_audio_into_session(
                database, session_id, audio_path, cfg, progress=console.print,
                on_warning=lambda m: console.print(f"[yellow]{m}[/yellow]"),
            )
            console.print(
                f"[bold green]Done.[/bold green] {count} segment{'' if count == 1 else 's'}. "
                f"View it with:  vex-notebook session show {session_id}"
            )
        except Exception as exc:
            database.set_session_status(session_id, "error")
            console.print(f"[red]Processing failed:[/red] {exc}")
            if audio_path.exists():
                # Don't strand a long recording: tell the user how to retry it.
                console.print(
                    f"[dim]Your recording is safe at {audio_path}\n"
                    f"Retry with:  vex-notebook record import '{audio_path}'[/dim]"
                )
            raise typer.Exit(code=1)


@record_app.command("import")
def record_import(
    audio_file: str = typer.Argument(..., help="Audio file to process (e.g. a phone voice memo)."),
    title: Optional[str] = typer.Option(None, help="Optional session title."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
    model: Optional[str] = typer.Option(None, help="faster-whisper model size."),
):
    """Process an existing recording (e.g. recorded on a phone) into a session."""
    from .session.orchestrator import process_audio_into_session

    src = Path(audio_file)
    if not src.exists():
        console.print(f"[red]No such file: {audio_file}[/red]")
        raise typer.Exit(code=1)

    cfg = Config.load()
    if model:
        cfg.stt_model = model

    with _db(db) as database:
        session_id = database.create_session(title=title or src.stem, stt_model=cfg.stt_model)
        try:
            count = process_audio_into_session(
                database, session_id, src, cfg, progress=console.print, delete_source=False
            )
            console.print(
                f"[bold green]Done.[/bold green] {count} segment{'' if count == 1 else 's'} "
                f"from {src.name}. View it with:  vex-notebook session show {session_id}"
            )
        except Exception as exc:
            database.set_session_status(session_id, "error")
            console.print(f"[red]Processing failed:[/red] {exc}")
            raise typer.Exit(code=1)


def _parse_device(device: Optional[str]):
    if device is None:
        return None
    return int(device) if device.isdigit() else device


@record_app.command("devices")
def record_devices():
    """List available microphone input devices."""
    from .audio.capture import list_input_devices

    table = Table(title="Input Devices")
    table.add_column("Index")
    table.add_column("Name")
    table.add_column("Channels")
    for d in list_input_devices():
        table.add_row(str(d["index"]), d["name"], str(d["channels"]))
    console.print(table)


@session_app.command("list")
def session_list(
    limit: int = typer.Option(50, help="Max sessions to show."),
    status: Optional[str] = typer.Option(None, help="Filter by status."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """List recorded sessions."""
    with _db(db) as database:
        sessions = database.list_sessions(limit=limit, status=status)
        counts = database.segment_counts([s.id for s in sessions])
        table = Table(title="Sessions")
        table.add_column("ID", justify="right")
        table.add_column("Started")
        table.add_column("Title")
        table.add_column("Status")
        table.add_column("Segments", justify="right")
        for s in sessions:
            table.add_row(
                str(s.id), _friendly_time(s.started_at), s.title or "-", s.status, str(counts[s.id])
            )
        console.print(table)
        if not sessions:
            console.print("[dim]No sessions yet. Start one with:  vex-notebook record start[/dim]")


@session_app.command("show")
def session_show(
    session_id: int,
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Show transcript segments and the notebook draft for a session."""
    with _db(db) as database:
        s = database.get_session(session_id)
        if not s:
            console.print(f"[red]No session with id {session_id}[/red]")
            raise typer.Exit(code=1)
        segments = database.get_segments(session_id)
        duration = database.session_duration_ms(session_id)
        console.print(f"\n[bold]{s.title or 'Untitled Session'}[/bold]  [dim]#{s.id}[/dim]")
        console.print(
            f"[dim]{_friendly_time(s.started_at)} · {s.status} · "
            f"{len(segments)} segment{'' if len(segments) == 1 else 's'} · "
            f"{_friendly_duration(duration)}[/dim]\n"
        )
        if s.notes:
            console.print(f"[yellow]{s.notes}[/yellow]\n")
        retention = database.get_audio_retention(session_id)
        if retention and retention["file_path"] and Path(retention["file_path"]).exists():
            console.print(
                f"[dim]Audio kept at {retention['file_path']}\n"
                f"Re-run it with:  vex-notebook record import '{retention['file_path']}'[/dim]\n"
            )
        if segments:
            table = Table(title="Transcript")
            table.add_column("id", justify="right")
            table.add_column("t")
            table.add_column("Speaker")
            table.add_column("Text")
            table.add_column("Conf")
            for seg in segments:
                speaker = seg.speaker_label or (f"speaker#{seg.speaker_id}" if seg.speaker_id else "Unknown")
                conf = f"{seg.confidence:.2f}" if seg.confidence is not None else "-"
                table.add_row(str(seg.id), f"{seg.start_ms/1000:.1f}s", speaker, seg.text, conf)
            console.print(table)
        else:
            console.print("[dim]No transcript segments yet.[/dim]")

        entry = database.get_latest_notebook_entry(session_id)
        if entry:
            console.print(f"\n[bold]Notebook draft[/bold] (source: {entry.source})")
            for label, val in [
                ("Attendees", entry.attendees),
                ("Problem/Goal", entry.problem_goal),
                ("Design Decisions", entry.design_decisions),
                ("Build/Testing Steps", entry.build_testing_steps),
                ("Results/Observations", entry.results_observations),
                ("Next Steps/Actions", entry.next_steps_actions),
            ]:
                console.print(f"[bold]{label}:[/bold] {val or '-'}")
        else:
            console.print("[dim]No structured notebook draft yet.[/dim]")


@session_app.command("export")
def session_export(
    session_id: int,
    format: str = typer.Option("md", help="Export format: md, txt, or pdf."),
    out: Optional[str] = typer.Option(None, help="Output file path."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Export a session's structured notebook draft."""
    from .export.exporter import export as do_export

    with _db(db) as database:
        session = database.get_session(session_id)
        if not session:
            console.print(f"[red]No session with id {session_id}[/red]")
            raise typer.Exit(code=1)
        entry = database.get_latest_notebook_entry(session_id)
        if not entry:
            console.print("[red]This session has no notebook draft yet.[/red]")
            raise typer.Exit(code=1)

        if format not in ("md", "txt", "pdf"):
            console.print(f"[red]Unknown format {format!r}. Use md, txt, or pdf.[/red]")
            raise typer.Exit(code=1)

        out_path = Path(out) if out else Path(f"session_{session_id}.{format}")
        try:
            do_export(session, entry, format, out_path)
        except ImportError:
            console.print("[red]PDF export needs fpdf2:[/red] pip install -e '.[pdf]'")
            raise typer.Exit(code=1)
        console.print(f"Exported to [bold]{out_path}[/bold]")


@session_app.command("assign")
def session_assign(
    session_id: int,
    segment_id: int = typer.Argument(..., help="Line id, from 'session show --ids'."),
    speaker: Optional[str] = typer.Argument(None, help="Who said it. Omit to clear."),
    no_learn: bool = typer.Option(False, "--no-learn", help="Don't update the voice profile."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Attribute a transcript line to someone, and learn their voice from it."""
    from .speaker.correction import assign_speaker

    with _db(db) as database:
        try:
            result = assign_speaker(
                database, segment_id, speaker, Config.load(), learn=not no_learn
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1)
        console.print(result.detail)


@session_app.command("reattribute")
def session_reattribute(
    session_id: int,
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Re-check a session's unnamed lines against the current voice profiles."""
    from .speaker.correction import reattribute_session

    with _db(db) as database:
        named = reattribute_session(database, session_id, Config.load())
        console.print(
            f"Named {named} previously unattributed line{'' if named == 1 else 's'}."
            if named else "Nothing further matched. The audio may already be deleted."
        )


@session_app.command("repair")
def session_repair(
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Clear sessions left mid-flight by a crash, power loss, or closed laptop."""
    with _db(db) as database:
        stale = [
            s
            for status in ("recording", "transcribing", "structuring")
            for s in database.list_sessions(limit=100, status=status)
        ]
        if not stale:
            console.print("Nothing to repair — no sessions are stuck.")
            return

        for s in stale:
            database.end_session(s.id, status="error")
            segments = len(database.get_segments(s.id))
            note = f"kept {segments} transcribed segment{'' if segments == 1 else 's'}"
            console.print(f"Cleared session {s.id} ({s.title or 'untitled'}) — {note}.")
        console.print(f"\nRepaired {len(stale)} session{'' if len(stale) == 1 else 's'}.")


@session_app.command("delete")
def session_delete(
    session_id: int,
    purge_audio: bool = typer.Option(False, "--purge-audio"),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Delete a session and its cascaded rows."""
    with _db(db) as database:
        database.delete_session(session_id)
        console.print(f"Deleted session {session_id}.")


@speaker_app.command("enroll")
def speaker_enroll(
    name: str,
    duration: int = typer.Option(15, help="Seconds of audio to record for enrollment."),
    from_file: Optional[str] = typer.Option(None, help="Enroll from an existing audio file instead."),
    device: Optional[str] = typer.Option(None, help="Input device index or name."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Record a short sample and store a voice profile."""
    try:
        from .speaker.enrollment import enroll_from_file, enroll_from_microphone
    except ImportError:
        console.print("[red]Speaker recognition needs the 'speaker' extra:[/red] pip install -e '.[speaker]'")
        raise typer.Exit(code=1)

    with _db(db) as database:
        if from_file:
            src = Path(from_file)
            if not src.exists():
                console.print(f"[red]No such file: {from_file}[/red]")
                raise typer.Exit(code=1)
            enroll_from_file(database, name, src, progress=console.print)
        else:
            enroll_from_microphone(
                database, name, duration=duration, device=_parse_device(device), progress=console.print
            )


@speaker_app.command("reinforce")
def speaker_reinforce(
    name: str,
    label: str = typer.Option(
        "default",
        help="What this recording sounds like: default, sick, whisper, headset, …",
    ),
    duration: int = typer.Option(15, help="Seconds to record."),
    from_file: Optional[str] = typer.Option(None, help="Use an existing recording instead."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Add another voice sample for someone, optionally under a named condition.

    A head cold or a whisper shifts a voice far enough that one averaged profile stops
    matching. Reinforcing under a label ('sick', 'whisper') stores that version
    separately, so both are recognised without either getting worse.
    """
    from .speaker.enrollment import enroll_from_file, enroll_from_microphone

    with _db(db) as database:
        if not database.get_speaker_by_name(name):
            console.print(f"[red]{name!r} isn't enrolled yet.[/red] Use:  vex-notebook speaker enroll {name!r}")
            raise typer.Exit(code=1)
        try:
            if from_file:
                src_path = Path(from_file)
                if not src_path.exists():
                    console.print(f"[red]No such file: {from_file}[/red]")
                    raise typer.Exit(code=1)
                enroll_from_file(database, name, src_path, progress=console.print, label=label)
            else:
                enroll_from_microphone(
                    database, name, duration=duration, progress=console.print, label=label
                )
        except Exception as exc:
            console.print(f"[red]Couldn't reinforce {name}:[/red] {exc}")
            raise typer.Exit(code=1)


@speaker_app.command("variants")
def speaker_variants(
    name: str,
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Show the recorded voice conditions for a team member."""
    with _db(db) as database:
        speaker = database.get_speaker_by_name(name)
        if not speaker:
            console.print(f"[red]No enrolled speaker named {name!r}.[/red]")
            raise typer.Exit(code=1)
        table = Table(title=f"{name}'s voice profiles")
        table.add_column("Condition")
        table.add_column("Samples", justify="right")
        table.add_column("Recorded")
        for v in database.list_speaker_variants(speaker.id):
            table.add_row(v["label"], str(v["sample_count"]), _friendly_time(v["created_at"]))
        console.print(table)


@speaker_app.command("forget-variant")
def speaker_forget_variant(
    name: str,
    label: str = typer.Argument(..., help="The condition to remove, e.g. 'sick'."),
    db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database."),
):
    """Remove one recorded voice condition (e.g. once someone is better)."""
    if label == "default":
        console.print("[red]The default profile can't be removed.[/red] Re-enroll instead.")
        raise typer.Exit(code=1)
    with _db(db) as database:
        speaker = database.get_speaker_by_name(name)
        if not speaker:
            console.print(f"[red]No enrolled speaker named {name!r}.[/red]")
            raise typer.Exit(code=1)
        if database.delete_speaker_variant(speaker.id, label):
            console.print(f"Removed {name}'s '{label}' profile.")
        else:
            console.print(f"[yellow]{name} has no '{label}' profile.[/yellow]")


@speaker_app.command("list")
def speaker_list(db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database.")):
    """List enrolled speakers."""
    with _db(db) as database:
        speakers = database.list_speakers()
        table = Table(title="Speakers")
        table.add_column("ID")
        table.add_column("Name")
        table.add_column("Enrolled")
        table.add_column("Samples")
        table.add_column("Active")
        for sp in speakers:
            table.add_row(str(sp.id), sp.name, sp.enrolled_at, str(sp.sample_count), "yes" if sp.active else "no")
        console.print(table)


@speaker_app.command("deactivate")
def speaker_deactivate(name: str, db: Optional[str] = typer.Option(None)):
    """Soft-disable a speaker profile without deleting history."""
    with _db(db) as database:
        if not database.get_speaker_by_name(name):
            console.print(f"[red]No enrolled speaker named {name!r}.[/red]")
            raise typer.Exit(code=1)
        database.set_speaker_active(name, False)
        console.print(f"Deactivated speaker {name!r}.")


@speaker_app.command("activate")
def speaker_activate(name: str, db: Optional[str] = typer.Option(None)):
    """Re-enable a previously deactivated speaker profile."""
    with _db(db) as database:
        if not database.get_speaker_by_name(name):
            console.print(f"[red]No enrolled speaker named {name!r}.[/red]")
            raise typer.Exit(code=1)
        database.set_speaker_active(name, True)
        console.print(f"Activated speaker {name!r}.")


@config_app.command("show")
def config_show():
    """Print the current configuration."""
    cfg = Config.load()
    for k, v in cfg.__dict__.items():
        console.print(f"{k} = {v}")


@config_app.command("set")
def config_set(key: str, value: str):
    """Set a configuration value."""
    cfg = Config.load()
    if not hasattr(cfg, key):
        console.print(f"[red]Unknown config key: {key}[/red]")
        raise typer.Exit(code=1)
    current = getattr(cfg, key)
    caster = type(current) if current is not None else str
    setattr(cfg, key, caster(value))
    cfg.save()
    console.print(f"{key} = {getattr(cfg, key)}")


@app.command("models")
def models_pull():
    """Pre-download local models so the tool works offline at a competition."""
    cfg = Config.load()

    console.print(f"Downloading Whisper model ({cfg.stt_model})…")
    from .stt.whisper_engine import WhisperEngine

    WhisperEngine(model_size=cfg.stt_model)
    console.print("[green]✓[/green] Whisper ready.")

    # The live preview uses a second, smaller model. Fetching it here rather than on
    # first use is the whole point of this command: at a competition there may be no
    # network, and a preview that has to download 40 MB before it can start is worse
    # than no preview at all.
    if cfg.live_preview and cfg.live_preview_model != cfg.stt_model:
        console.print(f"Downloading live preview model ({cfg.live_preview_model})…")
        WhisperEngine(model_size=cfg.live_preview_model)
        console.print("[green]✓[/green] Live preview ready.")

    try:
        from .speaker.ecapa import _load_encoder

        console.print("Downloading speaker recognition model…")
        _load_encoder()
        console.print("[green]✓[/green] Speaker recognition ready.")
    except ImportError:
        console.print("[dim]Speaker recognition skipped (install the 'speaker' extra).[/dim]")

    # Check whichever backend is actually in use, not just Ollama.
    from .structuring.ollama_structurer import OllamaStructurer
    from .structuring.openai_compat_structurer import OpenAICompatStructurer

    for candidate in (
        OpenAICompatStructurer(url=cfg.openai_compat_url, model=cfg.openai_compat_model or None),
        OllamaStructurer(url=cfg.ollama_url, model=cfg.ollama_model),
    ):
        if candidate.available():
            console.print(
                f"[green]✓[/green] Local language model ({candidate.source.split(':', 1)[-1]}) ready."
            )
            break
    else:
        console.print(
            "[yellow]![/yellow] No local language model is running yet. Open LM Studio once and "
            "download a chat model — drafts will use the rule-based writer until then."
        )


@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind host (keep local-only)."),
    port: int = typer.Option(8756, help="Bind port."),
    parent_pid: Optional[int] = typer.Option(
        None, help="Exit automatically when this process id goes away (used by the app)."
    ),
):
    """Run the local HTTP API used by the VEX Notebook macOS app."""
    from .api import run as run_api

    console.print(f"Serving local API on http://{host}:{port} (Ctrl+C to stop)")
    run_api(host=host, port=port, parent_pid=parent_pid)


@app.command("app")
def launch_app(
    port: int = typer.Option(8756, help="Port to serve on."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Don't open a window."),
):
    """Start the engine and open the notebook interface.

    This is the front end on Windows and Linux. macOS has a native app, but this works
    there too if you'd rather use it.
    """
    import threading
    import time
    import webbrowser

    from .api import run as run_api

    url = f"http://127.0.0.1:{port}/"
    if not no_browser:
        def open_when_ready():
            import urllib.request

            for _ in range(80):
                try:
                    urllib.request.urlopen(f"{url}health", timeout=1).read()
                    webbrowser.open(url)
                    return
                except Exception:
                    time.sleep(0.25)

        threading.Thread(target=open_when_ready, daemon=True).start()

    console.print(f"VEX Notebook is running at [bold]{url}[/bold]")
    console.print("[dim]Leave this window open while you use it. Ctrl+C to quit.[/dim]")
    run_api(host="127.0.0.1", port=port)


@app.command("gc")
def gc(db: Optional[str] = typer.Option(None, help="Path to the shared SQLite database.")):
    """Sweep expired retained audio files."""
    with _db(db) as database:
        expired = database.list_expired_audio()
        freed = 0
        for row in expired:
            if row["file_path"]:
                path = Path(row["file_path"])
                if path.exists():
                    freed += path.stat().st_size
                    path.unlink()
            database.mark_audio_deleted(row["session_id"])

        count = len(expired)
        if not count:
            console.print("Nothing to clean up.")
        else:
            console.print(
                f"Cleaned up {count} expired recording{'' if count == 1 else 's'} "
                f"({freed / 1_048_576:.1f} MB freed)."
            )


if __name__ == "__main__":
    app()
