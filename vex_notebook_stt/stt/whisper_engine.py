from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


@dataclass
class Utterance:
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None


class WhisperEngine:
    """faster-whisper wrapper. Model weights download once, then run fully offline."""

    def __init__(self, model_size: str = "small.en", compute_type: str = "int8"):
        from faster_whisper import WhisperModel

        self.model_size = model_size
        self._model = WhisperModel(model_size, device="cpu", compute_type=compute_type)

    def transcribe(self, audio_path: str | Path) -> Iterator[Utterance]:
        # vad_filter drops silence so long build-session dead air costs nothing.
        segments, _info = self._model.transcribe(
            str(audio_path),
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 700},
        )
        for seg in segments:
            confidence = None
            if seg.avg_logprob is not None:
                # avg_logprob is roughly [-1, 0]; map to a friendlier 0-1 scale.
                confidence = max(0.0, min(1.0, 1.0 + seg.avg_logprob))
            yield Utterance(
                start_ms=int(seg.start * 1000),
                end_ms=int(seg.end * 1000),
                text=seg.text.strip(),
                confidence=confidence,
            )
