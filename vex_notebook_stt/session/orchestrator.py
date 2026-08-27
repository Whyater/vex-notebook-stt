from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from ..config import Config, default_cache_dir
from ..storage.db import Database
from ..stt.whisper_engine import WhisperEngine

Progress = Callable[[str], None]


def _noop(_msg: str) -> None:
    pass


# A real conversation runs 120-150 words a minute. Anything under this over a recording
# of meaningful length means the microphone, not the meeting, was the quiet one.
MIN_WORDS_PER_MINUTE = 25
MIN_SECONDS_TO_JUDGE = 120


def audio_duration_seconds(audio_path: Path) -> float:
    try:
        import soundfile as sf

        with sf.SoundFile(str(audio_path)) as f:
            return len(f) / f.samplerate
    except Exception:
        return 0.0


def coverage_warning(word_count: int, duration_seconds: float) -> str | None:
    """Flag a recording that captured far less speech than its length implies.

    A thin transcript is indistinguishable from a quiet meeting unless we say
    something, and the most common cause has a very specific fix.
    """
    if duration_seconds < MIN_SECONDS_TO_JUDGE:
        return None
    per_minute = word_count / (duration_seconds / 60)
    if per_minute >= MIN_WORDS_PER_MINUTE:
        return None
    minutes, seconds = divmod(int(duration_seconds), 60)
    return (
        f"Recorded {minutes}m {seconds:02d}s but only picked up {word_count} "
        f"word{'' if word_count == 1 else 's'}. If the MacBook lid was closed, the "
        "built-in microphone is disconnected in hardware and records silence — keep "
        "the lid open, or plug in an external mic."
    )


def process_audio_into_session(
    db: Database,
    session_id: int,
    audio_path: Path,
    cfg: Config,
    progress: Progress = _noop,
    delete_source: bool = True,
    on_warning: Progress = _noop,
) -> int:
    """Transcribe an audio file, identify speakers, persist segments and a notebook draft.

    Returns the number of transcript segments written.
    """
    from ..audio.decode import ensure_wav16k

    db.set_session_status(session_id, "transcribing")

    # Normalize once: guarantees 16kHz mono for the speaker model and lets us accept
    # any format Whisper can read (m4a phone memos, mp3, …), not just what libsndfile opens.
    work_path, is_temp = ensure_wav16k(audio_path)
    duration_seconds = audio_duration_seconds(work_path)

    try:
        progress(f"Loading Whisper model ({cfg.stt_model})…")
        engine = WhisperEngine(model_size=cfg.stt_model)

        identifier = _load_speaker_identifier(db, cfg, progress)

        progress("Transcribing…")
        count = 0
        utterances = []
        for utt in engine.transcribe(work_path):
            if not utt.text:
                continue
            speaker_id, speaker_label, confidence = (None, None, None)
            if identifier is not None:
                speaker_id, speaker_label, confidence = identifier.identify(
                    work_path, utt.start_ms, utt.end_ms
                )
            db.add_segment(
                session_id,
                text=utt.text,
                start_ms=utt.start_ms,
                end_ms=utt.end_ms,
                speaker_id=speaker_id,
                speaker_label=speaker_label,
                confidence=confidence,
                stt_confidence=utt.confidence,
            )
            utterances.append((speaker_label or "Unknown", utt.text))
            count += 1
            progress(f"  [{utt.start_ms/1000:6.1f}s] {speaker_label or 'Unknown'}: {utt.text[:70]}")
    finally:
        if is_temp:
            work_path.unlink(missing_ok=True)

    warning = coverage_warning(sum(len(text.split()) for _speaker, text in utterances),
                               duration_seconds)
    if warning:
        db.set_session_notes(session_id, warning)
        progress(warning)
        on_warning(warning)

    if not utterances:
        # Never hand an empty transcript to a language model: asked to fill in
        # notebook sections with nothing to work from, small local models invent
        # entire sessions — fabricated attendees, tests, and results. An
        # engineering notebook is a factual record, so we write no draft at all.
        progress("No speech was detected — no notebook draft was written.")
        if delete_source:
            _apply_retention(db, session_id, audio_path, cfg, progress)
        db.end_session(session_id, status="no_speech")
        return 0

    db.set_session_status(session_id, "structuring")
    progress("Building notebook draft…")
    _structure_and_save(db, session_id, utterances, cfg, progress)

    _apply_retention(db, session_id, audio_path, cfg, progress, owned=delete_source)
    db.end_session(session_id, status="complete")
    return count


def _load_speaker_identifier(db: Database, cfg: Config, progress: Progress):
    if cfg.speaker_backend == "none":
        return None
    if not db.list_speakers(active_only=True):
        progress("No enrolled speakers — segments will be left unattributed.")
        return None
    try:
        from ..speaker.ecapa import EcapaIdentifier

        progress("Loading speaker recognition model…")
        return EcapaIdentifier(db, threshold=cfg.speaker_match_threshold)
    except ImportError:
        progress("Speaker recognition unavailable (install the 'speaker' extra) — skipping.")
        return None
    except Exception as exc:
        # A model-loading failure shouldn't cost the user their transcript.
        progress(f"Speaker recognition failed to load ({exc}) — continuing without it.")
        return None


def _structure_and_save(db: Database, session_id: int, utterances, cfg: Config, progress: Progress):
    from ..structuring.heuristic_structurer import HeuristicStructurer
    from ..structuring.ollama_structurer import OllamaStructurer
    from ..structuring.openai_compat_structurer import OpenAICompatStructurer

    if not utterances:
        raise ValueError("Refusing to draft a notebook entry from an empty transcript.")

    fallback = HeuristicStructurer()
    structurer = fallback
    for candidate in (
        OllamaStructurer(url=cfg.ollama_url, model=cfg.ollama_model),
        OpenAICompatStructurer(url=cfg.openai_compat_url, model=cfg.openai_compat_model or None),
    ):
        if candidate.available():
            progress(f"Structuring with local model ({candidate.source.split(':', 1)[-1]})…")
            structurer = candidate
            break
    else:
        progress("No local language model running — using rule-based draft.")

    try:
        draft = structurer.structure(utterances)
    except Exception as exc:
        # Transcription is the expensive part — never throw it away because the
        # language model timed out or returned something unparseable.
        if structurer is fallback:
            raise
        progress(f"Language model failed ({exc}) — falling back to rule-based draft.")
        draft = fallback.structure(utterances)
    # Speaker names come from enrollment, not the model — never let it guess or echo "Unknown".
    known = dict.fromkeys(name for name, _ in utterances if name and name != "Unknown")
    draft.attendees = ", ".join(known) if known else None
    db.add_notebook_entry(
        session_id,
        source=draft.source,
        attendees=draft.attendees,
        problem_goal=draft.problem_goal,
        design_decisions=draft.design_decisions,
        build_testing_steps=draft.build_testing_steps,
        results_observations=draft.results_observations,
        next_steps_actions=draft.next_steps_actions,
        raw_json=draft.raw_json,
    )
    db.set_session_structurer(session_id, draft.source)


def _apply_retention(
    db: Database, session_id: int, audio_path: Path, cfg: Config, progress: Progress,
    owned: bool = True,
):
    """Track the raw audio so corrections can learn from it, and expire it in time.

    An imported file isn't ours: it's referenced so attribution can be improved, but
    never deleted or expired.
    """
    if not owned:
        db.set_audio_retention(session_id, str(audio_path), None, owned=False)
        return
    if cfg.retain_audio_hours <= 0:
        if audio_path.exists():
            audio_path.unlink()
        progress("Raw audio deleted (retention disabled).")
        return
    until = datetime.now(timezone.utc) + timedelta(hours=cfg.retain_audio_hours)
    db.set_audio_retention(session_id, str(audio_path), until.isoformat())
    progress(f"Raw audio retained until {until.isoformat()}.")


def session_audio_path(session_id: int) -> Path:
    return default_cache_dir() / "audio" / f"session_{session_id}.wav"
