from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import platformdirs

APP_NAME = "vex-notebook-stt"


def default_config_dir() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME))


def default_data_dir() -> Path:
    return Path(platformdirs.user_data_dir(APP_NAME))


def default_cache_dir() -> Path:
    return Path(platformdirs.user_cache_dir(APP_NAME))


def default_db_path() -> Path:
    return default_data_dir() / "notebook.db"


@dataclass
class Config:
    db_path: str = str(default_db_path())
    stt_model: str = "small.en"
    speaker_backend: str = "ecapa"  # ecapa | none
    speaker_match_threshold: float = 0.45
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    # Any OpenAI-compatible local server (LM Studio, llama.cpp). Empty model = use whatever is loaded.
    openai_compat_url: str = "http://localhost:1234/v1"
    openai_compat_model: str = ""
    # Keep the raw audio for a couple of days. When a recording comes back thin there
    # is otherwise no way to tell a microphone problem from a quiet meeting, and no way
    # to re-run it: the only copy is already gone. Set to 0 to delete immediately.
    retain_audio_hours: float = 48.0
    autostart_llm: bool = True       # start LM Studio with the engine, stop it on exit
    # Refuse to start recording until a chat model is actually loaded. A session
    # recorded without one still transcribes, but its draft comes from the rule-based
    # writer — which you only discover after the meeting is over. Set false if you
    # deliberately run without a language model (see the -SkipLMStudio install option).
    require_llm: bool = True
    # Quit LM Studio when the notebook app closes, releasing the model and the several
    # gigabytes it holds. Only ever applies when the engine started the local server
    # itself: if the server was already up when we arrived, someone was using it and
    # everything is left exactly as found.
    close_llm_on_exit: bool = True
    # Show a running transcript while recording. This is a preview only — it is never
    # stored and never reaches the language model; the saved transcript is always
    # re-made from the complete audio afterwards. Turn it off on a slow machine: it
    # costs CPU during capture, and capture matters more than the preview does.
    live_preview: bool = True
    # Deliberately a smaller model than stt_model. The preview has to keep up with
    # speech in real time; the transcript that gets kept does not, and uses stt_model.
    live_preview_model: str = "tiny.en"

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or (default_config_dir() / "config.json")
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return cls()
        # Ignore keys from older versions so a stale config file never breaks startup.
        defaults = asdict(cls())
        known = {k: v for k, v in data.items() if k in defaults}
        return cls(**{**defaults, **known})

    def save(self, path: Path | None = None) -> None:
        path = path or (default_config_dir() / "config.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))
