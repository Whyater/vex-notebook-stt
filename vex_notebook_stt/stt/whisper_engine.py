from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    import numpy as np


@dataclass
class Utterance:
    start_ms: int
    end_ms: int
    text: str
    confidence: float | None
    # Whisper's own estimate that this span is silence. Used by the live preview to
    # throw away hallucinated text: asked to transcribe near-silence, Whisper reliably
    # invents short stock phrases ("Thank you.", "you"), and an engineering notebook is
    # no place to show words nobody said. The stored transcript doesn't need this —
    # it runs with vad_filter over the complete recording.
    no_speech_prob: float | None = None


class WhisperEngine:
    """faster-whisper wrapper. Model weights download once, then run fully offline."""

    def __init__(self, model_size: str = "small.en", compute_type: str = "int8"):
        from faster_whisper import WhisperModel

        self.model_size = model_size
        self._model = WhisperModel(model_size, device="cpu", compute_type=compute_type)

    def transcribe(self, audio_path: str | Path) -> Iterator[Utterance]:
        # vad_filter drops silence so long build-session dead air costs nothing.
        return self._run(str(audio_path))

    def transcribe_array(self, audio: "np.ndarray") -> Iterator[Utterance]:
        """Transcribe an in-memory 16 kHz mono float32 array.

        Used by the live preview, which holds recent audio in memory rather than
        re-reading the WAV the recorder is still writing to. Timestamps are relative
        to the start of `audio`.
        """
        return self._run(audio)

    def _run(self, audio) -> Iterator[Utterance]:
        segments, _info = self._model.transcribe(
            audio,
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
                no_speech_prob=getattr(seg, "no_speech_prob", None),
            )
