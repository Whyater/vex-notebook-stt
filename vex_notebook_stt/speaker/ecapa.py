from __future__ import annotations

from pathlib import Path

import numpy as np

from ..storage.db import Database

MODEL_SOURCE = "speechbrain/spkrec-ecapa-voxceleb"

TARGET_RATE = 16000  # ECAPA is trained at 16kHz; feeding any other rate yields garbage embeddings
MIN_EMBED_SECONDS = 0.5  # under this an embedding is too noisy to match against


def _cache_dir() -> str:
    from ..config import default_cache_dir

    return str(default_cache_dir() / "ecapa")


class EcapaIdentifier:
    """Identifies speakers by comparing utterance embeddings to enrolled profiles.

    This is speaker *verification* against a known roster, not open-set diarization:
    the team enrolls once, and every utterance is matched against those profiles.
    Anything below the similarity threshold is reported as Unknown rather than
    being force-matched to the nearest teammate.
    """

    def __init__(self, db: Database, threshold: float = 0.65):
        self.db = db
        self.threshold = threshold
        self._encoder = _load_encoder()
        # One person can have several voices — normal, ill, whispering across a noisy
        # shop. Each is stored separately and matched independently; averaging them
        # into a single profile would make every one of them worse.
        self._profiles = [
            (v["speaker_id"], v["name"], v["label"], np.frombuffer(v["embedding"], dtype=np.float32))
            for v in db.list_active_variants()
        ]

    def identify(
        self, audio_path: str | Path, start_ms: int, end_ms: int
    ) -> tuple[int | None, str | None, float | None]:
        if not self._profiles:
            return None, None, None
        return self._match(embed_segment(self._encoder, audio_path, start_ms, end_ms))

    def identify_array(
        self, audio: np.ndarray, rate: int = TARGET_RATE
    ) -> tuple[int | None, str | None, float | None]:
        """Same decision, for audio already in memory rather than on disk.

        The live preview holds recent samples in RAM instead of re-reading a WAV the
        recorder is still appending to. It must reach the same verdict as the stored
        transcript does — same profiles, same threshold, same refusal to guess — so
        both paths share `_match` rather than reimplementing the comparison.
        """
        if not self._profiles:
            return None, None, None
        if len(audio) < rate * MIN_EMBED_SECONDS:
            return None, "Unknown", None
        return self._match(_encode(self._encoder, audio, rate))

    def _match(self, embedding: np.ndarray | None) -> tuple[int | None, str | None, float | None]:
        if embedding is None:
            return None, "Unknown", None

        best_id, best_name, best_score = None, None, -1.0
        for speaker_id, name, _label, profile in self._profiles:
            score = _cosine(embedding, profile)
            if score > best_score:
                best_id, best_name, best_score = speaker_id, name, score

        if best_score < self.threshold:
            return None, "Unknown", float(best_score)
        return best_id, best_name, float(best_score)


def _load_encoder():
    from speechbrain.inference.speaker import EncoderClassifier

    return EncoderClassifier.from_hparams(source=MODEL_SOURCE, savedir=_cache_dir())


def embed_segment(encoder, audio_path: str | Path, start_ms: int, end_ms: int) -> np.ndarray | None:
    import soundfile as sf

    with sf.SoundFile(str(audio_path)) as f:
        rate = f.samplerate
        start = int(start_ms / 1000 * rate)
        frames = int((end_ms - start_ms) / 1000 * rate)
        if frames < rate * MIN_EMBED_SECONDS:
            return None
        f.seek(start)
        audio = f.read(frames, dtype="float32")

    return _encode(encoder, audio, rate)


def embed_file(encoder, audio_path: str | Path) -> np.ndarray:
    import soundfile as sf

    audio, rate = sf.read(str(audio_path), dtype="float32")
    return _encode(encoder, audio, rate)


def _encode(encoder, audio: np.ndarray, rate: int) -> np.ndarray:
    import torch

    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    tensor = torch.from_numpy(np.ascontiguousarray(audio)).unsqueeze(0)
    if rate != TARGET_RATE:
        import torchaudio

        tensor = torchaudio.functional.resample(tensor, rate, TARGET_RATE)
    with torch.no_grad():
        emb = encoder.encode_batch(tensor).squeeze().cpu().numpy()
    return emb.astype(np.float32)


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / denom) if denom else 0.0
