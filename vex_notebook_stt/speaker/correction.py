"""Correcting speaker attribution by hand, and learning from the correction.

Fixing a misattributed line is worth more than the one line. The audio for that line is
a labelled sample of how the person actually sounded in that room, which is exactly what
the profile is missing when a session comes back full of "Unknown". So a correction
reinforces the profile, and the rest of the session is then re-checked against it.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..config import Config
from ..storage.db import Database

# Corrections are stored under their own condition rather than folded into the normal
# voice: they come from real shop audio, which is usually noisier than a quiet enrolment.
CORRECTION_LABEL = "corrected"

# A correction is ground truth, so it's allowed to pull in lines a plain match wouldn't,
# but not so far that it starts claiming everyone in the room.
REATTRIBUTION_MARGIN = 0.05


@dataclass
class CorrectionResult:
    segment_id: int
    speaker: str | None
    learned: bool
    also_attributed: int
    detail: str


def _retained_audio(db: Database, session_id: int) -> Path | None:
    row = db.get_audio_retention(session_id)
    if not row or not row["file_path"]:
        return None
    path = Path(row["file_path"])
    return path if path.exists() else None


def assign_speaker(
    db: Database,
    segment_id: int,
    speaker_name: str | None,
    cfg: Config,
    learn: bool = True,
    spread: bool = True,
) -> CorrectionResult:
    """Attribute one line to someone, then use it to improve future matching.

    `speaker_name` of None clears the attribution back to Unknown.
    """
    segment = db.get_segment(segment_id)
    if segment is None:
        raise ValueError(f"No transcript line with id {segment_id}")

    if speaker_name is None:
        db.set_segment_speaker(segment_id, None, "Unknown", manual=True, confidence=None)
        return CorrectionResult(segment_id, None, False, 0, "Cleared the attribution.")

    speaker = db.get_speaker_by_name(speaker_name)
    audio = _retained_audio(db, segment.session_id)

    if speaker is None and audio is None:
        raise ValueError(
            f"{speaker_name} isn't enrolled, and this session's audio has already been "
            "deleted, so there's nothing to build a profile from. Enrol them from the "
            "microphone instead."
        )

    learned = False
    if learn and audio is not None:
        learned = _learn_from_segment(db, speaker_name, audio, segment)
        speaker = db.get_speaker_by_name(speaker_name)

    if speaker is None:
        raise ValueError(f"Couldn't create a profile for {speaker_name} from that line.")

    db.set_segment_speaker(segment_id, speaker.id, speaker.name, manual=True, confidence=None)

    also = 0
    if spread and learned and audio is not None:
        also = reattribute_session(db, segment.session_id, cfg, audio)

    detail = f"Line assigned to {speaker.name}."
    if learned:
        detail += " Their voice profile was updated from this audio."
    elif learn:
        detail += " The audio is gone, so nothing could be learned from it."
    if also:
        detail += (
            f" {also} other line matched and was named too."
            if also == 1
            else f" {also} other lines matched and were named too."
        )
    return CorrectionResult(segment_id, speaker.name, learned, also, detail)


def _learn_from_segment(db: Database, speaker_name: str, audio: Path, segment) -> bool:
    """Add this line's audio to the person's profile. Returns False if it's unusable."""
    try:
        from .ecapa import _load_encoder, embed_segment
    except ImportError:
        return False

    try:
        encoder = _load_encoder()
        embedding = embed_segment(encoder, audio, segment.start_ms, segment.end_ms)
    except Exception:
        return False
    if embedding is None:
        return False  # too short for a reliable embedding

    speaker = db.get_speaker_by_name(speaker_name)
    if speaker is None:
        speaker_id = db.enroll_speaker(speaker_name, embedding.tobytes(), len(embedding))
        db.upsert_speaker_variant(speaker_id, "default", embedding.tobytes(), len(embedding))
    else:
        db.upsert_speaker_variant(
            speaker.id, CORRECTION_LABEL, embedding.tobytes(), len(embedding)
        )
    return True


def reattribute_session(
    db: Database, session_id: int, cfg: Config, audio: Path | None = None
) -> int:
    """Re-match the session's unattributed lines against the current profiles.

    Only touches lines nobody has corrected by hand, and only ones currently unnamed —
    a correction should add names, never silently rewrite ones already there.
    """
    audio = audio or _retained_audio(db, session_id)
    if audio is None:
        return 0

    try:
        from .ecapa import EcapaIdentifier
    except ImportError:
        return 0

    try:
        identifier = EcapaIdentifier(db, threshold=max(0.0, cfg.speaker_match_threshold - REATTRIBUTION_MARGIN))
    except Exception:
        return 0

    named = 0
    for segment in db.get_segments(session_id):
        if segment.manually_set or segment.speaker_id is not None:
            continue
        try:
            speaker_id, label, confidence = identifier.identify(
                audio, segment.start_ms, segment.end_ms
            )
        except Exception:
            continue
        if speaker_id is not None:
            db.set_segment_speaker(segment.id, speaker_id, label, manual=False, confidence=confidence)
            named += 1
    return named
