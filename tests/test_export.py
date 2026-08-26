from dataclasses import replace

from vex_notebook_stt.export.exporter import to_markdown, to_pdf, to_text
from vex_notebook_stt.storage.models import NotebookEntry, Session

SESSION = Session(
    id=1,
    started_at="2026-08-20T18:00:00+00:00",
    ended_at=None,
    title="Intake fix",
    status="complete",
    stt_model="base.en",
    structurer_used="llm:test",
    notes=None,
)

ENTRY = NotebookEntry(
    id=1,
    session_id=1,
    generated_at="2026-08-20T18:30:00+00:00",
    source="llm:test",
    attendees="Alex, Sam",
    problem_goal="Intake jammed.",
    design_decisions=None,
    build_testing_steps="Reduced compression.",
    results_observations=None,
    next_steps_actions=None,
    raw_json=None,
    edited=False,
)


def test_markdown_includes_title_date_and_populated_sections():
    md = to_markdown(SESSION, ENTRY)
    assert "# Intake fix" in md
    assert "2026-08-20" in md
    assert "## Attendees" in md
    assert "Intake jammed." in md


def test_export_omits_empty_sections():
    md = to_markdown(SESSION, ENTRY)
    assert "Design Decisions" not in md
    assert "Next Steps" not in md


def test_text_export_is_plain():
    txt = to_text(SESSION, ENTRY)
    assert "#" not in txt
    assert "ATTENDEES" in txt
    assert "Alex, Sam" in txt


def test_pdf_export_writes_a_real_file(tmp_path):
    """Regression: fpdf2 leaves the cursor at the right margin, which used to
    make the next full-width cell zero-width and abort the export."""
    out = tmp_path / "entry.pdf"
    to_pdf(SESSION, ENTRY, out)

    assert out.exists()
    assert out.read_bytes().startswith(b"%PDF")


def test_pdf_export_survives_smart_quotes_and_dashes(tmp_path):
    """Language models emit curly quotes, which the latin-1 core fonts can't encode."""
    entry = replace(
        ENTRY,
        problem_goal="The intake’s compression was too tight — “rings jammed”.",
    )
    out = tmp_path / "unicode.pdf"
    to_pdf(SESSION, entry, out)

    assert out.exists()
