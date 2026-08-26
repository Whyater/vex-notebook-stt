from __future__ import annotations

import tempfile
from pathlib import Path

TARGET_RATE = 16000


def ensure_wav16k(audio_path: str | Path) -> tuple[Path, bool]:
    """Return a path to 16kHz mono WAV audio, converting first if needed.

    Phone voice memos are typically .m4a, which libsndfile can't read — so speaker
    embedding would fail on exactly the workflow the README recommends. Decoding
    through faster-whisper's PyAV-backed reader handles every format Whisper does,
    and guarantees the 16kHz mono the speaker model expects.

    Returns (path, is_temporary). Callers must delete the file when is_temporary.
    """
    path = Path(audio_path)

    import soundfile as sf

    try:
        info = sf.info(str(path))
        if info.samplerate == TARGET_RATE and info.channels == 1:
            return path, False
    except Exception:
        pass  # unreadable by libsndfile (e.g. m4a) — fall through to decoding

    from faster_whisper.audio import decode_audio

    audio = decode_audio(str(path), sampling_rate=TARGET_RATE)
    tmp = Path(tempfile.mkstemp(suffix=".wav", prefix="vex_")[1])
    sf.write(str(tmp), audio, TARGET_RATE, subtype="PCM_16")
    return tmp, True
