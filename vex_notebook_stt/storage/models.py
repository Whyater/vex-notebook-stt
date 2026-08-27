from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Session:
    id: int
    started_at: str
    ended_at: str | None
    title: str | None
    status: str
    stt_model: str | None
    structurer_used: str | None
    notes: str | None


@dataclass
class Speaker:
    id: int
    name: str
    enrolled_at: str
    embedding: bytes
    embedding_dim: int
    sample_count: int
    active: bool


@dataclass
class TranscriptSegment:
    id: int
    session_id: int
    speaker_id: int | None
    speaker_label: str | None
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None
    stt_confidence: float | None
    manually_set: bool = False


@dataclass
class NotebookEntry:
    id: int
    session_id: int
    generated_at: str
    source: str
    attendees: str | None
    problem_goal: str | None
    design_decisions: str | None
    build_testing_steps: str | None
    results_observations: str | None
    next_steps_actions: str | None
    raw_json: str | None
    edited: bool
