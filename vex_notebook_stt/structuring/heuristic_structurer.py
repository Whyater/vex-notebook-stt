from __future__ import annotations

from .schema import NotebookDraft

CUES: dict[str, tuple[str, ...]] = {
    "problem_goal": (
        "the problem is", "problem is", "issue is", "we need to", "goal is", "trying to",
        "keeps jamming", "isn't working", "not working", "broke", "today we're", "our goal",
    ),
    "design_decisions": (
        "we decided", "let's go with", "we'll use", "decided to", "we should use",
        "going with", "i think we should", "the plan is",
    ),
    "build_testing_steps": (
        "let's try", "we tested", "we ran", "i built", "we built", "swapped", "adjusted",
        "installed", "mounted", "we're testing", "let's test", "printed",
    ),
    "results_observations": (
        "results", "it worked", "didn't work", "we got", "turned out", "noticed",
        "without jamming", "faster than", "slower than", "measured", "seems",
    ),
    "next_steps_actions": (
        "next step", "next time", "tomorrow", "we still need", "todo", "to do",
        "action item", "follow up", "we should also",
    ),
}


class HeuristicStructurer:
    """Cue-phrase fallback used when no local LLM is available.

    Deliberately conservative: it buckets real sentences rather than paraphrasing,
    so the documenter can see exactly what was said. Drafts are labeled 'heuristic'
    so the team knows they need a closer read than LLM-structured ones.
    """

    source = "heuristic"

    def structure(self, utterances: list[tuple[str, str]]) -> NotebookDraft:
        buckets: dict[str, list[str]] = {key: [] for key in CUES}
        speakers: list[str] = []

        for speaker, text in utterances:
            if speaker and speaker not in speakers and speaker != "Unknown":
                speakers.append(speaker)
            lowered = text.lower()
            for section, cues in CUES.items():
                if any(cue in lowered for cue in cues):
                    buckets[section].append(f"{speaker}: {text}" if speaker else text)
                    break

        def joined(key: str) -> str | None:
            items = buckets[key]
            return "\n".join(f"- {item}" for item in items) if items else None

        return NotebookDraft(
            source=self.source,
            attendees=", ".join(speakers) if speakers else None,
            problem_goal=joined("problem_goal"),
            design_decisions=joined("design_decisions"),
            build_testing_steps=joined("build_testing_steps"),
            results_observations=joined("results_observations"),
            next_steps_actions=joined("next_steps_actions"),
        )
