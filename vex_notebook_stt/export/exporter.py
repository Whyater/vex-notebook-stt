from __future__ import annotations

from pathlib import Path

from ..storage.models import NotebookEntry, Session
from ..structuring.schema import SECTIONS


def _rows(entry: NotebookEntry) -> list[tuple[str, str]]:
    return [(label, getattr(entry, key)) for key, label in SECTIONS if getattr(entry, key)]


def to_markdown(session: Session, entry: NotebookEntry) -> str:
    lines = [f"# {session.title or 'Build Session'}", "", f"*{session.started_at[:10]}*", ""]
    for label, value in _rows(entry):
        lines += [f"## {label}", "", value, ""]
    return "\n".join(lines)


def to_text(session: Session, entry: NotebookEntry) -> str:
    lines = [session.title or "Build Session", session.started_at[:10], ""]
    for label, value in _rows(entry):
        lines += [label.upper(), value, ""]
    return "\n".join(lines)


def to_pdf(session: Session, entry: NotebookEntry, out_path: Path) -> None:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    def block(text: str, size: int, style: str = "", height: float = 6) -> None:
        pdf.set_font("Helvetica", style, size)
        # fpdf2 leaves the cursor at the right edge by default, which makes the next
        # full-width cell zero-width; returning to the left margin keeps flowing text working.
        pdf.multi_cell(
            0,
            height,
            _latin1(text),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    block(session.title or "Build Session", 16, "B", height=9)
    block(session.started_at[:10], 10)
    pdf.ln(3)
    for label, value in _rows(entry):
        block(label, 12, "B", height=7)
        block(value, 11)
        pdf.ln(2)
    pdf.output(str(out_path))


def _latin1(text: str) -> str:
    """The built-in Helvetica font is latin-1 only; keep curly quotes from crashing export."""
    replacements = {"‘": "'", "’": "'", "“": '"', "”": '"', "—": "-", "–": "-"}
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    return text.encode("latin-1", "replace").decode("latin-1")


def export(session: Session, entry: NotebookEntry, fmt: str, out_path: Path) -> None:
    if fmt == "pdf":
        to_pdf(session, entry, out_path)
    elif fmt == "txt":
        out_path.write_text(to_text(session, entry))
    else:
        out_path.write_text(to_markdown(session, entry))
