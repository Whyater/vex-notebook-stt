from __future__ import annotations

import tempfile
import time
from pathlib import Path

import numpy as np

from ..audio.capture import Recorder
from ..storage.db import Database


def enroll_from_microphone(
    db: Database,
    name: str,
    duration: int = 15,
    device: int | str | None = None,
    progress=print,
    label: str = "default",
) -> int:
    """Record a short sample and store (or update) a voice profile for `name`."""
    safe = "".join(c for c in name if c.isalnum() or c in "-_") or "speaker"
    tmp = Path(tempfile.gettempdir()) / f"enroll_{safe}_{int(time.time())}.wav"
    recorder = Recorder(tmp, device=device)

    progress(f"Recording {duration}s of speech for {name}. Talk normally, as you would during a build.")
    recorder.start()
    try:
        for remaining in range(duration, 0, -1):
            progress(f"  {remaining}s remaining…")
            time.sleep(1)
    finally:
        recorder.stop()

    try:
        return enroll_from_file(db, name, tmp, progress=progress, label=label)
    finally:
        from ..audio.decode import discard

        discard(tmp)


def enroll_from_file(
    db: Database, name: str, audio_path: Path, progress=print, label: str = "default"
) -> int:
    """Enrol or reinforce `name` from an audio file.

    `label` names the recording condition — "default", "sick", "whisper", "headset".
    Repeating a label sharpens that variant; a new label adds one, so an unwell or
    whispered voice can be recognised without degrading the normal profile.
    """
    from ..audio.decode import discard, ensure_wav16k
    from .ecapa import _load_encoder, embed_file

    progress("Computing voice profile…")
    encoder = _load_encoder()
    work_path, is_temp = ensure_wav16k(audio_path)
    try:
        embedding = embed_file(encoder, work_path)
    finally:
        if is_temp:
            discard(work_path)

    label = (label or "default").strip().lower() or "default"
    existing = db.get_speaker_by_name(name)

    if existing:
        db.upsert_speaker_variant(existing.id, label, embedding.tobytes(), len(embedding))
        if label == "default":
            # Keep the speakers row in step; it's still the summary shown in listings.
            prior = np.frombuffer(existing.embedding, dtype=np.float32)
            n = existing.sample_count
            merged = ((prior * n) + embedding) / (n + 1)
            db.update_speaker_embedding(existing.id, merged.astype(np.float32).tobytes(), n + 1)
            progress(f"Reinforced {name}'s normal voice ({n + 1} samples).")
        else:
            variants = db.list_speaker_variants(existing.id)
            count = next((v["sample_count"] for v in variants if v["label"] == label), 1)
            progress(f"Reinforced {name} — '{label}' voice ({count} sample{'' if count == 1 else 's'}).")
        return existing.id

    speaker_id = db.enroll_speaker(name, embedding.tobytes(), len(embedding))
    db.upsert_speaker_variant(speaker_id, label, embedding.tobytes(), len(embedding))
    progress(f"Enrolled {name}.")
    return speaker_id
