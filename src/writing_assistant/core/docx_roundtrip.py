"""Word (.docx) round trip: paragraphs out to the editor, edits back in.

The editor works on plain text split into sections at blank lines. A Word
file's body paragraphs map onto that directly: one paragraph is one section.
Everything the editor does not show (tables, headers and footers, footnotes,
text boxes, images) stays in the stored file and is never rewritten.

Pure functions over bytes: no web framework, no database.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any

import docx
from docx.oxml.ns import qn

# Upload cap. The bytes are stored in the database, one copy per document.
MAX_DOCX_BYTES = 20 * 1024 * 1024
# A .docx is a zip; refuse one that unpacks to far more than it could hold.
MAX_UNPACKED_BYTES = 200 * 1024 * 1024

_BLANK_LINE = re.compile(r"\n\s*\n")

# Revision and comment markup. A file carrying any of it is refused: writing
# new revisions on top of pending ones is where a round trip goes wrong.
_PENDING_REVISIONS = ".//w:ins | .//w:del | .//w:moveFrom | .//w:moveTo"
_COMMENTS = ".//w:commentReference"


class DocxError(ValueError):
    """The file cannot be used; the message is written for the person."""


def open_docx(data: bytes) -> Any:
    """Parse ``data`` as a Word document, or raise :class:`DocxError`."""
    if len(data) > MAX_DOCX_BYTES:
        limit = MAX_DOCX_BYTES // (1024 * 1024)
        raise DocxError(f"The file is larger than the {limit} MB limit.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise DocxError("This is not a Word .docx file.") from exc
    if sum(member.file_size for member in members) > MAX_UNPACKED_BYTES:
        raise DocxError("The file is too large once unpacked.")
    if any(member.filename.lower().endswith("vbaproject.bin") for member in members):
        raise DocxError(
            "Macro-enabled Word files are not accepted. Save it as .docx first."
        )
    try:
        return docx.Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several unrelated types
        raise DocxError("This is not a Word .docx file.") from exc


def check_importable(document: Any) -> None:
    """Refuse a document with pending tracked changes or comments."""
    body = document.element.body
    if body.xpath(_PENDING_REVISIONS):
        raise DocxError(
            "The document has tracked changes. Accept or reject them in Word, "
            "then import it again."
        )
    if body.xpath(_COMMENTS):
        raise DocxError(
            "The document has comments. Remove them in Word, then import it again."
        )


def body_paragraphs(document: Any) -> list[Any]:
    """The top-level ``w:p`` elements of the body, in order (no table cells)."""
    return list(document.element.body.iterchildren(qn("w:p")))


def paragraph_runs(paragraph: Any) -> list[Any]:
    """The paragraph's own runs, including those inside hyperlinks.

    Runs of a nested paragraph (a text box anchored here) and runs already
    marked as deleted are not part of the paragraph's text.
    """
    runs = []
    for run in paragraph.iter(qn("w:r")):
        parent = run.getparent()
        while parent is not paragraph and parent.tag not in (qn("w:p"), qn("w:del")):
            parent = parent.getparent()
        if parent is paragraph:
            runs.append(run)
    return runs


def run_text(run: Any) -> str:
    """The text a run shows; a line break is a newline, a tab is a tab."""
    parts = []
    for child in run:
        if child.tag == qn("w:t"):
            parts.append(child.text or "")
        elif child.tag == qn("w:tab"):
            parts.append("\t")
        elif child.tag == qn("w:cr") or (
            child.tag == qn("w:br")
            and child.get(qn("w:type")) in (None, "textWrapping")
        ):
            parts.append("\n")
        elif child.tag == qn("w:noBreakHyphen"):
            parts.append("-")
    return "".join(parts)


def paragraph_text(paragraph: Any) -> str:
    return "".join(run_text(run) for run in paragraph_runs(paragraph))


def section_text(text: str) -> str:
    """``text`` as one editor section: trimmed, with no blank line inside.

    A blank line would split the paragraph into two sections, so consecutive
    line breaks inside a Word paragraph collapse to one.
    """
    return _BLANK_LINE.sub("\n", text).strip()


def split_sections(text: str) -> list[str]:
    """The editor's sections: text split at blank lines, empties dropped."""
    return [part.strip() for part in _BLANK_LINE.split(text) if part.strip()]


def extract_text(data: bytes) -> str:
    """The editor text for a Word file: its paragraphs joined by blank lines.

    Raises :class:`DocxError` when the file is not an acceptable ``.docx``.
    """
    document = open_docx(data)
    check_importable(document)
    sections = (section_text(paragraph_text(p)) for p in body_paragraphs(document))
    return "\n\n".join(section for section in sections if section)
