from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Iterator

from .models import NotebookEntry, Session, Speaker, TranscriptSegment

_SCHEMA_SQL = resources.files("vex_notebook_stt.storage").joinpath("schema.sql").read_text()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()
        self._migrate()
        self._backfill_variants()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created.

        schema.sql only runs CREATE TABLE IF NOT EXISTS, so an existing table keeps its
        original shape however the file changes.
        """
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(transcript_segments)").fetchall()
        }
        if "manually_set" not in columns:
            with self.transaction() as conn:
                conn.execute(
                    "ALTER TABLE transcript_segments "
                    "ADD COLUMN manually_set INTEGER NOT NULL DEFAULT 0"
                )

        retention_columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(audio_retention)").fetchall()
        }
        if "owned" not in retention_columns:
            with self.transaction() as conn:
                conn.execute(
                    "ALTER TABLE audio_retention ADD COLUMN owned INTEGER NOT NULL DEFAULT 1"
                )

    def _backfill_variants(self) -> None:
        """Give pre-existing speakers a 'default' variant so older databases keep working."""
        rows = self._conn.execute(
            "SELECT s.id, s.embedding, s.embedding_dim, s.sample_count, s.enrolled_at "
            "FROM speakers s LEFT JOIN speaker_variants v ON v.speaker_id = s.id "
            "WHERE v.id IS NULL"
        ).fetchall()
        if not rows:
            return
        with self.transaction() as conn:
            for r in rows:
                conn.execute(
                    "INSERT OR IGNORE INTO speaker_variants "
                    "(speaker_id, label, embedding, embedding_dim, sample_count, created_at) "
                    "VALUES (?, 'default', ?, ?, ?, ?)",
                    (r["id"], r["embedding"], r["embedding_dim"], r["sample_count"], r["enrolled_at"]),
                )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    # ---- sessions ----

    def create_session(self, title: str | None = None, stt_model: str | None = None) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO sessions (started_at, title, status, stt_model) VALUES (?, ?, 'recording', ?)",
                (now_iso(), title, stt_model),
            )
            return cur.lastrowid

    def end_session(self, session_id: int, status: str = "complete") -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET ended_at = ?, status = ? WHERE id = ?",
                (now_iso(), status, session_id),
            )

    def set_session_status(self, session_id: int, status: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE sessions SET status = ? WHERE id = ?", (status, session_id))

    def set_session_structurer(self, session_id: int, structurer_used: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET structurer_used = ? WHERE id = ?", (structurer_used, session_id)
            )

    def set_session_notes(self, session_id: int, notes: str | None) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE sessions SET notes = ? WHERE id = ?", (notes, session_id))

    def get_audio_retention(self, session_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM audio_retention WHERE session_id = ? AND deleted_at IS NULL",
            (session_id,),
        ).fetchone()

    def get_session(self, session_id: int) -> Session | None:
        row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return Session(**dict(row)) if row else None

    def list_sessions(self, limit: int = 50, status: str | None = None) -> list[Session]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM sessions WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Session(**dict(r)) for r in rows]

    def segment_counts(self, session_ids: list[int]) -> dict[int, int]:
        """Segment counts for many sessions in one query (avoids a per-session round trip)."""
        if not session_ids:
            return {}
        placeholders = ",".join("?" * len(session_ids))
        rows = self._conn.execute(
            f"SELECT session_id, COUNT(*) AS n FROM transcript_segments "
            f"WHERE session_id IN ({placeholders}) GROUP BY session_id",
            session_ids,
        ).fetchall()
        counts = {r["session_id"]: r["n"] for r in rows}
        return {sid: counts.get(sid, 0) for sid in session_ids}

    def session_duration_ms(self, session_id: int) -> int:
        row = self._conn.execute(
            "SELECT MAX(end_ms) AS d FROM transcript_segments WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row["d"] or 0

    def delete_session(self, session_id: int) -> None:
        # Remove retained audio too: the row cascades away, so nothing would ever
        # come back to clean the file up and it would sit there forever.
        row = self.get_audio_retention(session_id)
        # Never delete a file the user handed us via `record import`.
        if row and row["file_path"] and row["owned"]:
            Path(row["file_path"]).unlink(missing_ok=True)
        with self.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    # ---- speakers ----

    def enroll_speaker(self, name: str, embedding: bytes, embedding_dim: int) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO speakers (name, enrolled_at, embedding, embedding_dim, sample_count, active) "
                "VALUES (?, ?, ?, ?, 1, 1)",
                (name, now_iso(), embedding, embedding_dim),
            )
            return cur.lastrowid

    def update_speaker_embedding(self, speaker_id: int, embedding: bytes, sample_count: int) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE speakers SET embedding = ?, sample_count = ? WHERE id = ?",
                (embedding, sample_count, speaker_id),
            )

    def set_speaker_active(self, name: str, active: bool) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE speakers SET active = ? WHERE name = ? COLLATE NOCASE", (int(active), name)
            )

    def get_speaker_by_name(self, name: str) -> Speaker | None:
        # Case-insensitive: typing "Riley" when the roster says "RIley" should find the
        # same person, not silently create a second profile for them.
        row = self._conn.execute(
            "SELECT * FROM speakers WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        return Speaker(**{**dict(row), "active": bool(row["active"])}) if row else None

    def list_speakers(self, active_only: bool = False) -> list[Speaker]:
        if active_only:
            rows = self._conn.execute("SELECT * FROM speakers WHERE active = 1 ORDER BY name").fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM speakers ORDER BY name").fetchall()
        return [Speaker(**{**dict(r), "active": bool(r["active"])}) for r in rows]

    # ---- speaker variants ----

    def upsert_speaker_variant(
        self, speaker_id: int, label: str, embedding: bytes, embedding_dim: int
    ) -> int:
        """Add a variant, or average into it if that label already exists.

        Averaging within a label is right (more samples of the same condition sharpen
        it); averaging across labels is exactly what this table exists to avoid.
        """
        import numpy as np

        existing = self._conn.execute(
            "SELECT * FROM speaker_variants WHERE speaker_id = ? AND label = ?",
            (speaker_id, label),
        ).fetchone()

        if existing:
            prior = np.frombuffer(existing["embedding"], dtype=np.float32)
            fresh = np.frombuffer(embedding, dtype=np.float32)
            n = existing["sample_count"]
            merged = ((prior * n) + fresh) / (n + 1)
            with self.transaction() as conn:
                conn.execute(
                    "UPDATE speaker_variants SET embedding = ?, sample_count = ? WHERE id = ?",
                    (merged.astype(np.float32).tobytes(), n + 1, existing["id"]),
                )
            return existing["id"]

        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO speaker_variants "
                "(speaker_id, label, embedding, embedding_dim, sample_count, created_at) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (speaker_id, label, embedding, embedding_dim, now_iso()),
            )
            return cur.lastrowid

    def list_speaker_variants(self, speaker_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM speaker_variants WHERE speaker_id = ? ORDER BY label", (speaker_id,)
        ).fetchall()

    def list_active_variants(self) -> list[sqlite3.Row]:
        """Every variant belonging to an active speaker, for matching."""
        return self._conn.execute(
            "SELECT v.*, s.name FROM speaker_variants v "
            "JOIN speakers s ON s.id = v.speaker_id WHERE s.active = 1"
        ).fetchall()

    def delete_speaker_variant(self, speaker_id: int, label: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM speaker_variants WHERE speaker_id = ? AND label = ?",
                (speaker_id, label),
            )
            return cur.rowcount > 0

    # ---- transcript segments ----

    def add_segment(
        self,
        session_id: int,
        text: str,
        start_ms: int,
        end_ms: int,
        speaker_id: int | None = None,
        speaker_label: str | None = None,
        confidence: float | None = None,
        stt_confidence: float | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO transcript_segments "
                "(session_id, speaker_id, speaker_label, start_ms, end_ms, text, confidence, stt_confidence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, speaker_id, speaker_label, start_ms, end_ms, text, confidence, stt_confidence),
            )
            return cur.lastrowid

    def get_segment(self, segment_id: int) -> TranscriptSegment | None:
        row = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE id = ?", (segment_id,)
        ).fetchone()
        return TranscriptSegment(**{**dict(row), "manually_set": bool(row["manually_set"])}) if row else None

    def set_segment_speaker(
        self,
        segment_id: int,
        speaker_id: int | None,
        speaker_label: str | None,
        manual: bool = True,
        confidence: float | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE transcript_segments SET speaker_id = ?, speaker_label = ?, "
                "confidence = ?, manually_set = ? WHERE id = ?",
                (speaker_id, speaker_label, confidence, int(manual), segment_id),
            )

    def get_segments(self, session_id: int) -> list[TranscriptSegment]:
        rows = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE session_id = ? ORDER BY start_ms", (session_id,)
        ).fetchall()
        return [
            TranscriptSegment(**{**dict(r), "manually_set": bool(r["manually_set"])}) for r in rows
        ]

    # ---- notebook entries ----

    def add_notebook_entry(
        self,
        session_id: int,
        source: str,
        attendees: str | None,
        problem_goal: str | None,
        design_decisions: str | None,
        build_testing_steps: str | None,
        results_observations: str | None,
        next_steps_actions: str | None,
        raw_json: str | None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO notebook_entries "
                "(session_id, generated_at, source, attendees, problem_goal, design_decisions, "
                "build_testing_steps, results_observations, next_steps_actions, raw_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    now_iso(),
                    source,
                    attendees,
                    problem_goal,
                    design_decisions,
                    build_testing_steps,
                    results_observations,
                    next_steps_actions,
                    raw_json,
                ),
            )
            return cur.lastrowid

    def get_latest_notebook_entry(self, session_id: int) -> NotebookEntry | None:
        row = self._conn.execute(
            "SELECT * FROM notebook_entries WHERE session_id = ? ORDER BY id DESC LIMIT 1", (session_id,)
        ).fetchone()
        return NotebookEntry(**{**dict(row), "edited": bool(row["edited"])}) if row else None

    # ---- audio retention ----

    def set_audio_retention(
        self,
        session_id: int,
        file_path: str,
        retained_until: str | None,
        owned: bool = True,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO audio_retention (session_id, file_path, retained_until, owned) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET file_path = excluded.file_path, "
                "retained_until = excluded.retained_until, owned = excluded.owned",
                (session_id, file_path, retained_until, int(owned)),
            )

    def list_expired_audio(self, now: str | None = None) -> list[sqlite3.Row]:
        now = now or now_iso()
        return self._conn.execute(
            "SELECT * FROM audio_retention WHERE retained_until IS NOT NULL "
            "AND retained_until <= ? AND deleted_at IS NULL AND owned = 1",
            (now,),
        ).fetchall()

    def mark_audio_deleted(self, session_id: int) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE audio_retention SET deleted_at = ? WHERE session_id = ?", (now_iso(), session_id)
            )
