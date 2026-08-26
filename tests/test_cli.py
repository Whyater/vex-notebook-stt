import numpy as np
import pytest
from typer.testing import CliRunner

from vex_notebook_stt.cli import app
from vex_notebook_stt.storage.db import Database

runner = CliRunner()


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    with Database(path) as db:
        sid = db.create_session(title="Intake test", stt_model="base.en")
        db.add_segment(sid, "The intake keeps jamming.", 0, 4000, speaker_label="Alex", confidence=0.9)
        db.add_notebook_entry(
            sid, "llm:test", "Alex", "Intake jammed.", None, "Reduced compression.", None, None, None
        )
        db.end_session(sid)
    return str(path)


def test_session_list_and_show(db_path):
    listed = runner.invoke(app, ["session", "list", "--db", db_path])
    assert listed.exit_code == 0
    assert "Intake test" in listed.stdout

    shown = runner.invoke(app, ["session", "show", "1", "--db", db_path])
    assert shown.exit_code == 0
    assert "jamming" in shown.stdout


def test_session_show_rejects_unknown_id(db_path):
    result = runner.invoke(app, ["session", "show", "999", "--db", db_path])
    assert result.exit_code == 1
    assert "No session with id 999" in result.stdout


def test_export_rejects_unsupported_format(db_path, tmp_path):
    result = runner.invoke(
        app, ["session", "export", "1", "--format", "docx", "--out", str(tmp_path / "x"), "--db", db_path]
    )
    assert result.exit_code == 1
    assert "md, txt, or pdf" in result.stdout


def test_export_writes_markdown(db_path, tmp_path):
    out = tmp_path / "entry.md"
    result = runner.invoke(
        app, ["session", "export", "1", "--format", "md", "--out", str(out), "--db", db_path]
    )
    assert result.exit_code == 0
    assert "# Intake test" in out.read_text()


def test_repair_clears_sessions_stuck_mid_flight(db_path):
    with Database(db_path) as db:
        stuck = db.create_session(title="Crashed")
        assert db.get_session(stuck).status == "recording"

    result = runner.invoke(app, ["session", "repair", "--db", db_path])
    assert result.exit_code == 0

    with Database(db_path) as db:
        assert db.get_session(stuck).status == "error"


def test_repair_is_idempotent(db_path):
    assert "Nothing to repair" in runner.invoke(app, ["session", "repair", "--db", db_path]).stdout


def test_speaker_commands_reject_unknown_names(db_path):
    for cmd in ("activate", "deactivate"):
        result = runner.invoke(app, ["speaker", cmd, "Nobody", "--db", db_path])
        assert result.exit_code == 1
        assert "No enrolled speaker" in result.stdout


def test_speaker_deactivate_then_activate(db_path):
    with Database(db_path) as db:
        db.enroll_speaker("Alex", np.zeros(4, dtype=np.float32).tobytes(), 4)

    runner.invoke(app, ["speaker", "deactivate", "Alex", "--db", db_path])
    with Database(db_path) as db:
        assert db.get_speaker_by_name("Alex").active is False

    runner.invoke(app, ["speaker", "activate", "Alex", "--db", db_path])
    with Database(db_path) as db:
        assert db.get_speaker_by_name("Alex").active is True
