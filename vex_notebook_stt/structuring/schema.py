from __future__ import annotations

from dataclasses import dataclass

SECTIONS = [
    ("attendees", "Attendees"),
    ("problem_goal", "Problem / Goal"),
    ("design_decisions", "Design Decisions"),
    ("build_testing_steps", "Build & Testing Steps"),
    ("results_observations", "Results & Observations"),
    ("next_steps_actions", "Next Steps / Action Items"),
]


@dataclass
class NotebookDraft:
    source: str
    attendees: str | None = None
    problem_goal: str | None = None
    design_decisions: str | None = None
    build_testing_steps: str | None = None
    results_observations: str | None = None
    next_steps_actions: str | None = None
    raw_json: str | None = None
