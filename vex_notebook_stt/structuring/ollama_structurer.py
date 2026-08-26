from __future__ import annotations

import json

from .schema import NotebookDraft

SYSTEM_PROMPT = """You are helping a VEX Robotics team write their engineering notebook.

You are given a speaker-tagged transcript of a build session. Turn it into a clean,
formal engineering notebook entry. Write in past tense, third person, complete sentences.

GROUNDING RULES — these matter more than completeness:
- Use ONLY what the transcript actually says. This is a factual record that gets
  submitted for competition judging.
- Never invent people, parts, measurements, test results, or conclusions.
- Never name a person who does not appear as a speaker in the transcript.
- If the transcript is short, sparse, or unclear, write a short entry. A brief
  accurate entry is correct; a detailed invented one is a serious error.
- Leave a section as an empty string when the transcript does not support it.
  Empty sections are expected and fine.

Respond with ONLY a JSON object with exactly these string keys:
"attendees", "problem_goal", "design_decisions", "build_testing_steps",
"results_observations", "next_steps_actions".

Each value is a string (use "\\n" separated bullet lines starting with "- " where a list
reads better)."""

FIELDS = (
    "attendees",
    "problem_goal",
    "design_decisions",
    "build_testing_steps",
    "results_observations",
    "next_steps_actions",
)


class OllamaStructurer:
    """Structures a transcript using a local LLM served by Ollama (fully offline)."""

    def __init__(self, url: str = "http://localhost:11434", model: str = "llama3.1:8b"):
        self.url = url.rstrip("/")
        self.model = model

    @property
    def source(self) -> str:
        return f"llm:{self.model}"

    def available(self) -> bool:
        try:
            import requests

            resp = requests.get(f"{self.url}/api/tags", timeout=2)
            if resp.status_code != 200:
                return False
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            # Accept an exact match or the same model family (e.g. "llama3.1:8b" vs "llama3.1:latest").
            base = self.model.split(":")[0]
            return any(m == self.model or m.split(":")[0] == base for m in models)
        except Exception:
            return False

    def structure(self, utterances: list[tuple[str, str]]) -> NotebookDraft:
        import requests

        transcript = "\n".join(f"{speaker}: {text}" for speaker, text in utterances)
        resp = requests.post(
            f"{self.url}/api/chat",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Transcript:\n\n{transcript}"},
                ],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
            },
            timeout=600,
        )
        resp.raise_for_status()
        content = resp.json()["message"]["content"]
        data = self._parse(content)
        return NotebookDraft(
            source=self.source,
            attendees=data.get("attendees") or None,
            problem_goal=data.get("problem_goal") or None,
            design_decisions=data.get("design_decisions") or None,
            build_testing_steps=data.get("build_testing_steps") or None,
            results_observations=data.get("results_observations") or None,
            next_steps_actions=data.get("next_steps_actions") or None,
            raw_json=json.dumps(data),
        )

    @staticmethod
    def _parse(content: str) -> dict:
        from .openai_compat_structurer import _parse as shared_parse

        return shared_parse(content)
