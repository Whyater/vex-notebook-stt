import json

from vex_notebook_stt.config import Config


def test_missing_file_yields_defaults(tmp_path):
    cfg = Config.load(tmp_path / "nope.json")
    assert cfg.stt_model == "small.en"


def test_saved_config_round_trips(tmp_path):
    path = tmp_path / "config.json"
    Config(stt_model="medium.en", retain_audio_hours=6.0).save(path)

    loaded = Config.load(path)
    assert loaded.stt_model == "medium.en"
    assert loaded.retain_audio_hours == 6.0


def test_unknown_keys_from_older_versions_are_ignored(tmp_path):
    """A config written by an older build must not break startup."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"stt_model": "base.en", "vad_backend": "webrtc", "gone": 1}))

    cfg = Config.load(path)
    assert cfg.stt_model == "base.en"
    assert not hasattr(cfg, "vad_backend")


def test_corrupt_config_falls_back_to_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ this is not json")

    assert Config.load(path).stt_model == "small.en"
