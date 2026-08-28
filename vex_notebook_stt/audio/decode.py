from __future__ import annotations

import os
import tempfile
from pathlib import Path

TARGET_RATE = 16000


class UnreadableAudio(Exception):
    """The file isn't audio we can decode, with a reason worth showing someone."""


def probe_duration(path: str | Path) -> float:
    """Seconds of audio in `path`, raising UnreadableAudio if it isn't decodable.

    Reads headers only, so it costs nothing on a long recording. Its job is to fail
    *before* an import creates a session: a file picked by mistake should be a message,
    not an errored row in someone's notebook.
    """
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        raise UnreadableAudio("That file is empty.")

    try:
        import soundfile as sf

        with sf.SoundFile(str(path)) as f:
            if f.frames and f.samplerate:
                return f.frames / f.samplerate
    except Exception:
        pass  # libsndfile can't read m4a — that's what the PyAV path below is for

    try:
        import av

        with av.open(str(path)) as container:
            if not container.streams.audio:
                raise UnreadableAudio(
                    f"{path.name} has no audio track. If that's a video, export the "
                    "audio first."
                )
            stream = container.streams.audio[0]
            if container.duration:
                return container.duration / av.time_base
            if stream.duration and stream.time_base:
                return float(stream.duration * stream.time_base)
            return 0.0  # decodable but unmeasured; transcription will still work
    except UnreadableAudio:
        raise
    except Exception as exc:
        raise UnreadableAudio(
            f"Couldn't read {path.name} as audio ({exc}). Voice memos from an iPhone "
            "(.m4a) or an Android phone (.m4a, .3ga, .amr, .ogg) all work, as do .wav, "
            ".mp3 and .flac."
        ) from exc


def discard(path: Path) -> None:
    """Delete a temporary file returned by `ensure_wav16k`, never raising.

    Callers do this from a `finally`, so an exception here would replace whatever
    error is already unwinding — a locked scratch file would surface as the reason
    a whole recording failed. On Windows a file can be transiently undeletable
    (a virus scanner holding it open), and a leftover file in the temp directory
    is a far smaller problem than a lost transcript.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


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
    # mkstemp hands back an open descriptor as well as a name. Close it: on Windows the
    # handle it leaves behind carries no FILE_SHARE_DELETE, so the caller's cleanup would
    # fail with PermissionError — after transcription had already finished.
    fd, name = tempfile.mkstemp(suffix=".wav", prefix="vex_")
    os.close(fd)
    tmp = Path(name)
    sf.write(str(tmp), audio, TARGET_RATE, subtype="PCM_16")
    return tmp, True
