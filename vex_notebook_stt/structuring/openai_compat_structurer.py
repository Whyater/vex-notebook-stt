from __future__ import annotations

import json

from .ollama_structurer import FIELDS, SYSTEM_PROMPT
from .schema import NotebookDraft


class OpenAICompatStructurer:
    """Structures a transcript via any local OpenAI-compatible server.

    Works with LM Studio (:1234), llama.cpp's server, and Ollama's /v1 endpoint.
    Stays fully local — the base URL is expected to point at localhost.
    """

    def __init__(self, url: str = "http://localhost:1234/v1", model: str | None = None):
        self.url = url.rstrip("/")
        self.model = model

    @property
    def source(self) -> str:
        return f"llm:{self.model or 'local'}"

    def available(self) -> bool:
        try:
            import requests

            resp = requests.get(f"{self.url}/models", timeout=2)
            if resp.status_code != 200:
                return False
            models = [m.get("id", "") for m in resp.json().get("data", [])]
            if self.model is not None:
                return self.model in models
            # Embedding models are also served here but can't do chat completions.
            chat_models = [m for m in models if "embed" not in m.lower()]
            if not chat_models:
                return False
            self.model = chat_models[0]
            return True
        except Exception:
            return False

    def structure(self, utterances: list[tuple[str, str]]) -> NotebookDraft:
        import requests

        transcript = "\n".join(f"{speaker}: {text}" for speaker, text in utterances)
        resp = requests.post(
            f"{self.url}/chat/completions",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Transcript:\n\n{transcript}"},
                ],
                "temperature": 0.2,
                "stream": False,
            },
            timeout=600,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        data = _parse(content)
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


def _parse(content: str) -> dict:
    content = content.strip()
    if content.startswith("```"):
        content = content.split("```")[1]
        if content.startswith("json"):
            content = content[4:]
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        if start == -1 or end == -1:
            raise ValueError("Model did not return JSON")
        data = json.loads(content[start : end + 1])
    return {k: _coerce(data.get(k)) for k in FIELDS}


def _coerce(value) -> str:
    """Models freely return a string, a list of bullets, or null for any field."""
    if value is None:
        return ""
    if isinstance(value, list):
        lines = []
        for item in value:
            text = _coerce(item).strip()
            if text:
                lines.append(text if text.startswith("-") else f"- {text}")
        return "\n".join(lines)
    if isinstance(value, dict):
        return "\n".join(f"- {k}: {_coerce(v)}" for k, v in value.items())
    return str(value).strip()
