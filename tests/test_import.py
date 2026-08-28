"""Importing a recording made somewhere else — usually a phone voice memo.

The bar is that an imported session is indistinguishable from one recorded in the app:
same transcript, same speaker attribution, same draft, same ability to correct a line
afterwards and have the profile learn from it. That last one is why the audio is
normalised and stored where a recording's audio would be — correction reads the
session's audio back, and libsndfile cannot seek into an .m4a.
"""
import subprocess
import wave

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from vex_notebook_stt.audio.decode import UnreadableAudio, probe_duration
from vex_notebook_stt.config import Config
from vex_notebook_stt.session import live
from vex_notebook_stt.storage.db import Database

FFMPEG = subprocess.run(["which", "ffmpeg"], capture_output=True).returncode == 0


def tone(path, seconds=3.0, rate=44100, channels=1):
    """Something that decodes as real audio, at a rate that is not Whisper's."""
    t = np.linspace(0, seconds, int(seconds * rate), endpoint=False)
    wave_data = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    if channels == 2:
        wave_data = np.stack([wave_data, wave_data], axis=1)
    sf.write(str(path), wave_data, rate)
    return path


def transcode(src, dst, *args):
    """Make a real file in a phone's format, so the test isn't a guess about them."""
    subprocess.run(["ffmpeg", "-y", "-i", str(src), *args, str(dst)],
                   capture_output=True, check=True)
    return dst


@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = Config(db_path=str(tmp_path / "t.db"), live_preview=False, require_llm=False,
                 autostart_llm=False)
    monkeypatch.setattr(Config, "load", staticmethod(lambda path=None: cfg))
    monkeypatch.setattr(
        "vex_notebook_stt.config.default_cache_dir", lambda: tmp_path / "cache"
    )
    monkeypatch.setattr(
        "vex_notebook_stt.session.orchestrator.default_cache_dir", lambda: tmp_path / "cache"
    )
    from vex_notebook_stt import api

    live.controller = live.RecordingController()
    monkeypatch.setattr(api.live, "controller", live.controller)
    with TestClient(api.app) as c:
        yield c, cfg, tmp_path


# ---------------------------------------------------------------- what decodes


def test_probe_reads_a_plain_wav(tmp_path):
    assert probe_duration(tone(tmp_path / "a.wav", seconds=2.0)) == pytest.approx(2.0, abs=0.1)


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg to build the sample files")
@pytest.mark.parametrize("name,args,why", [
    ("memo.m4a", ["-c:a", "aac"], "iPhone Voice Memos, and Samsung Voice Recorder"),
    ("memo.3ga", ["-c:a", "aac", "-f", "mp4"], "older Samsung handsets"),
    ("memo.amr", ["-ar", "8000", "-ac", "1", "-c:a", "amr_nb"], "very old Android recorders"),
    ("memo.ogg", ["-c:a", "libvorbis"], "generic Android"),
    ("memo.mp3", ["-c:a", "libmp3lame"], "anything"),
    ("memo.flac", ["-c:a", "flac"], "lossless"),
])
def test_probe_reads_the_formats_phones_actually_produce(tmp_path, name, args, why):
    src = tone(tmp_path / "src.wav", seconds=2.0)
    probed = probe_duration(transcode(src, tmp_path / name, *args))
    assert probed == pytest.approx(2.0, abs=0.3), why


def test_probe_rejects_something_that_is_not_audio(tmp_path):
    junk = tmp_path / "notes.pdf"
    junk.write_bytes(b"%PDF-1.4\nnot audio at all\n")

    with pytest.raises(UnreadableAudio) as raised:
        probe_duration(junk)

    # The message has to tell someone what they can use instead.
    assert "m4a" in str(raised.value)


def test_probe_rejects_an_empty_file(tmp_path):
    empty = tmp_path / "empty.m4a"
    empty.touch()
    with pytest.raises(UnreadableAudio):
        probe_duration(empty)


# ---------------------------------------------------------------- the endpoint


def post_file(client, path, **params):
    return client.post(
        "/sessions/import",
        params={"filename": path.name, **params},
        content=path.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )


def test_a_bad_file_is_refused_without_creating_a_session(client, tmp_path):
    c, cfg, _ = client
    junk = tmp_path / "spreadsheet.xlsx"
    junk.write_bytes(b"PK\x03\x04 not audio")

    r = post_file(c, junk)

    assert r.status_code == 400
    with Database(cfg.db_path) as db:
        assert db.list_sessions() == [], "a mistaken pick must not leave a session behind"


def test_an_empty_body_is_refused(client):
    c, _cfg, _ = client
    r = c.post("/sessions/import", params={"filename": "x.m4a"}, content=b"")
    assert r.status_code == 400


def test_a_sub_second_clip_is_refused(client, tmp_path):
    c, cfg, _ = client
    r = post_file(c, tone(tmp_path / "blip.wav", seconds=0.4))

    assert r.status_code == 400
    assert "second" in r.json()["detail"]
    with Database(cfg.db_path) as db:
        assert db.list_sessions() == []


def test_import_is_refused_while_something_else_is_running(client, tmp_path):
    c, _cfg, _ = client
    live.controller._state = live._State(phase=live.RECORDING, session_id=1)

    r = post_file(c, tone(tmp_path / "a.wav"))

    assert r.status_code == 409
    assert r.json()["code"] == "in_progress"


def test_the_title_falls_back_to_the_file_name(client, tmp_path, monkeypatch):
    """A phone memo is called something like "New Recording 47"; that beats "Untitled"."""
    c, cfg, _ = client
    monkeypatch.setattr(live.RecordingController, "_import", lambda *a, **k: None)

    post_file(c, tone(tmp_path / "New Recording 47.wav"))

    with Database(cfg.db_path) as db:
        assert db.list_sessions()[0].title == "New Recording 47"


def test_an_explicit_title_wins(client, tmp_path, monkeypatch):
    c, cfg, _ = client
    monkeypatch.setattr(live.RecordingController, "_import", lambda *a, **k: None)

    post_file(c, tone(tmp_path / "New Recording 47.wav"), title="Drivetrain rebuild")

    with Database(cfg.db_path) as db:
        assert db.list_sessions()[0].title == "Drivetrain rebuild"


# ---------------------------------------------------------------- the audio itself


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg to build the sample file")
def test_imported_audio_is_stored_exactly_as_a_recording_would_be(tmp_path, monkeypatch):
    """An .m4a at 44.1 kHz stereo has to end up as the 16 kHz mono WAV that correction
    and re-attribution expect, in the place they look for it — otherwise learning from
    an imported session fails later, long after the import looked successful."""
    monkeypatch.setattr(
        "vex_notebook_stt.session.orchestrator.default_cache_dir", lambda: tmp_path / "cache"
    )
    from vex_notebook_stt.session.orchestrator import session_audio_path

    src = tone(tmp_path / "src.wav", seconds=2.0, rate=44100, channels=2)
    memo = transcode(src, tmp_path / "memo.m4a", "-c:a", "aac")

    controller = live.RecordingController()
    processed = {}
    monkeypatch.setattr(
        live.RecordingController, "_process",
        lambda self, sid, path, cfg: processed.update(session=sid, path=path),
    )

    destination = session_audio_path(7)
    controller._import(7, memo, destination, Config(db_path=str(tmp_path / "t.db")))

    assert destination.exists(), "imported audio must land where a recording's audio does"
    with wave.open(str(destination)) as w:
        assert w.getframerate() == 16000, "must be resampled for the speaker model"
        assert w.getnchannels() == 1, "must be mono"
    assert processed["path"] == destination
    assert not memo.exists(), "the working copy is cleaned up"


def test_a_file_that_dies_during_conversion_reports_it(tmp_path, monkeypatch):
    controller = live.RecordingController()
    with Database(tmp_path / "t.db") as db:
        session_id = db.create_session(title="ZZ-selftest-broken")

    monkeypatch.setattr(
        "vex_notebook_stt.audio.decode.ensure_wav16k",
        lambda p: (_ for _ in ()).throw(RuntimeError("codec exploded")),
    )
    src = tone(tmp_path / "a.wav")
    controller._import(session_id, src, tmp_path / "out.wav",
                       Config(db_path=str(tmp_path / "t.db")))

    status = controller.status()
    assert status["phase"] == "error"
    assert "codec exploded" in status["error"]
    with Database(tmp_path / "t.db") as db:
        assert db.get_session(session_id).status == "error"
