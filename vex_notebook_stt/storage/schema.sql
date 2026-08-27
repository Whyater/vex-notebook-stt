PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    title           TEXT,
    status          TEXT NOT NULL DEFAULT 'recording',
    stt_model       TEXT,
    structurer_used TEXT,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS speakers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    enrolled_at     TEXT NOT NULL,
    embedding       BLOB NOT NULL,
    embedding_dim   INTEGER NOT NULL,
    sample_count    INTEGER NOT NULL DEFAULT 1,
    active          INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS transcript_segments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    speaker_id      INTEGER REFERENCES speakers(id),
    speaker_label   TEXT,
    start_ms        INTEGER NOT NULL,
    end_ms          INTEGER NOT NULL,
    text            TEXT NOT NULL,
    confidence      REAL,
    stt_confidence  REAL,
    -- Set when a person assigned this line by hand. Re-running attribution never
    -- overwrites a human correction.
    manually_set    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_segments_session ON transcript_segments(session_id);

CREATE TABLE IF NOT EXISTS notebook_entries (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id            INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    generated_at          TEXT NOT NULL,
    source                TEXT NOT NULL,
    attendees             TEXT,
    problem_goal          TEXT,
    design_decisions      TEXT,
    build_testing_steps   TEXT,
    results_observations  TEXT,
    next_steps_actions    TEXT,
    raw_json              TEXT,
    edited                INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_entries_session ON notebook_entries(session_id);

CREATE TABLE IF NOT EXISTS audio_retention (
    session_id      INTEGER PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    file_path       TEXT,
    retained_until  TEXT,
    deleted_at      TEXT,
    -- 0 for a file the user supplied to `record import`. We reference it so
    -- corrections can learn from it, but it is never ours to delete or expire.
    owned           INTEGER NOT NULL DEFAULT 1
);

-- A person doesn't have one voice. Illness, whispering across a noisy shop, or a
-- head cold all shift the embedding far enough that averaging them into a single
-- profile makes every variant worse. Each recording condition gets its own vector,
-- and matching takes the best one.
CREATE TABLE IF NOT EXISTS speaker_variants (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    speaker_id      INTEGER NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
    label           TEXT NOT NULL DEFAULT 'default',
    embedding       BLOB NOT NULL,
    embedding_dim   INTEGER NOT NULL,
    sample_count    INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    UNIQUE(speaker_id, label)
);
CREATE INDEX IF NOT EXISTS idx_variants_speaker ON speaker_variants(speaker_id);
