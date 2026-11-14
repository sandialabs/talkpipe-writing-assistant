"""Word (.docx) round trip: paragraphs out to the editor, edits back in.

The editor works on plain text split into sections at blank lines. A Word
file's body paragraphs map onto that directly: one paragraph is one section.
Everything the editor does not show (tables, headers and footers, footnotes,
text boxes, images) stays in the stored file and is never rewritten.

Pure functions over bytes: no web framework, no database.
"""

from __future__ import annotations

import copy
import difflib
import io
import re
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import docx
from docx.oxml import OxmlElement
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


def _child_text(child: Any) -> str:
    """The text one child element of a run shows."""
    if child.tag == qn("w:t"):
        return child.text or ""
    if child.tag == qn("w:tab"):
        return "\t"
    if child.tag == qn("w:cr") or (
        child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")
    ):
        return "\n"
    if child.tag == qn("w:noBreakHyphen"):
        return "-"
    return ""


def run_text(run: Any) -> str:
    """The text a run shows; a line break is a newline, a tab is a tab."""
    return "".join(_child_text(child) for child in run)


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


# -- writing edits back as tracked changes ------------------------------------

REVISION_AUTHOR = "Writing Assistant"

_TOKEN = re.compile(r"\s+|\w+|[^\w\s]")
_HEADING_STYLES = ("heading", "title", "subtitle")
# Aligning the paragraphs of a rewritten stretch compares every old one with
# every new one; past this many comparisons they are paired in order instead.
_MAX_BLOCK_COMPARISONS = 400

# The children of w:settings that come before w:trackRevisions, in schema
# order. Word rejects a settings part whose elements are out of order.
_BEFORE_TRACK_REVISIONS = (
    "writeProtection",
    "view",
    "zoom",
    "removePersonalInformation",
    "removeDateAndTime",
    "doNotDisplayPageBoundaries",
    "displayBackgroundShape",
    "printPostScriptOverText",
    "printFractionalCharacterWidth",
    "printFormsData",
    "embedTrueTypeFonts",
    "embedSystemFonts",
    "saveSubsetFonts",
    "saveFormsData",
    "mirrorMargins",
    "alignBordersAndEdges",
    "bordersDoNotSurroundHeader",
    "bordersDoNotSurroundFooter",
    "gutterAtTop",
    "hideSpellingErrors",
    "hideGrammaticalErrors",
    "activeWritingStyle",
    "proofState",
    "formsDesign",
    "attachedTemplate",
    "linkStyles",
    "stylePaneFormatFilter",
    "stylePaneSortMethod",
    "documentType",
    "mailMerge",
    "revisionView",
)


class _Revisions:
    """Makes revision elements stamped with an author, a date and a new id."""

    def __init__(self, document: Any, author: str, when: datetime) -> None:
        used = [
            int(value)
            for value in document.element.body.xpath(".//@w:id")
            if str(value).isdigit()
        ]
        self._next_id = max(used, default=0) + 1
        self._author = author
        self._date = when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def mark(self, tag: str) -> Any:
        element = OxmlElement(tag)
        element.set(qn("w:id"), str(self._next_id))
        element.set(qn("w:author"), self._author)
        element.set(qn("w:date"), self._date)
        self._next_id += 1
        return element


def _similarity(a: str, b: str) -> float:
    """Share of words two paragraphs have in common, in [0, 1]."""
    return difflib.SequenceMatcher(None, a.split(), b.split(), autojunk=False).ratio()


def _pair_block(
    old: list[str], new: list[str], i1: int, i2: int, j1: int, j2: int
) -> list[tuple[int | None, int | None]]:
    """Pair the paragraphs of a changed stretch, most alike first.

    Every old paragraph is paired with a new one where the counts allow, in
    order; the leftovers are deletions or insertions. Which ones are left
    over is chosen so that the paired paragraphs resemble each other most.
    """
    n, m = i2 - i1, j2 - j1
    if n * m > _MAX_BLOCK_COMPARISONS:
        k = min(n, m)
        return [
            *((i1 + x, j1 + x) for x in range(k)),
            *((i1 + x, None) for x in range(k, n)),
            *((None, j1 + y) for y in range(k, m)),
        ]
    # The small bonus makes pairing two unlike paragraphs beat leaving both
    # unpaired, so a rewritten paragraph stays one paragraph.
    score = [
        [_similarity(old[i1 + x], new[j1 + y]) + 0.01 for y in range(m)]
        for x in range(n)
    ]
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for x in range(n - 1, -1, -1):
        for y in range(m - 1, -1, -1):
            best[x][y] = max(
                best[x + 1][y], best[x][y + 1], score[x][y] + best[x + 1][y + 1]
            )
    pairs: list[tuple[int | None, int | None]] = []
    x = y = 0
    while x < n and y < m:
        if best[x][y] == score[x][y] + best[x + 1][y + 1]:
            pairs.append((i1 + x, j1 + y))
            x += 1
            y += 1
        elif best[x][y] == best[x + 1][y]:
            pairs.append((i1 + x, None))
            x += 1
        else:
            pairs.append((None, j1 + y))
            y += 1
    pairs.extend((i1 + k, None) for k in range(x, n))
    pairs.extend((None, j1 + k) for k in range(y, m))
    return pairs


def align_sections(
    old: list[str], new: list[str]
) -> list[tuple[int | None, int | None]]:
    """Match old paragraphs to new sections, in document order.

    Each entry is ``(old index, new index)``; ``None`` on the left is an
    inserted section, ``None`` on the right a deleted paragraph.
    """
    pairs: list[tuple[int | None, int | None]] = []
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            pairs.extend(zip(range(i1, i2), range(j1, j2), strict=True))
        elif tag == "delete":
            pairs.extend((i, None) for i in range(i1, i2))
        elif tag == "insert":
            pairs.extend((None, j) for j in range(j1, j2))
        else:
            pairs.extend(_pair_block(old, new, i1, i2, j1, j2))
    return pairs


def _split_run(run: Any, offset: int) -> None:
    """Split ``run`` in two after its first ``offset`` characters."""
    rest = copy.deepcopy(run)
    position = 0
    for head, tail in zip(list(run), list(rest), strict=True):
        if head.tag == qn("w:rPr"):
            continue
        start = position
        position += len(_child_text(head))
        if start >= offset:
            run.remove(head)
        elif position <= offset:
            rest.remove(tail)
        else:  # only a w:t is longer than one character
            head.text, tail.text = (
                head.text[: offset - start],
                tail.text[offset - start :],
            )
            head.set(qn("xml:space"), "preserve")
            tail.set(qn("xml:space"), "preserve")
    run.addnext(rest)


def _run_spans(paragraph: Any) -> list[tuple[Any, int, int]]:
    """Each run of the paragraph with the character range it covers."""
    spans = []
    position = 0
    for run in paragraph_runs(paragraph):
        length = len(run_text(run))
        spans.append((run, position, position + length))
        position += length
    return spans


def _ensure_boundary(paragraph: Any, offset: int) -> None:
    """Make character ``offset`` of the paragraph fall between two runs."""
    for run, start, end in _run_spans(paragraph):
        if start < offset < end:
            _split_run(run, offset - start)
            return


def _delete_run(run: Any, revisions: _Revisions) -> Any:
    """Wrap ``run`` in a tracked deletion; returns the wrapper."""
    for child in run:
        if child.tag == qn("w:t"):
            child.tag = qn("w:delText")
        elif child.tag == qn("w:instrText"):
            child.tag = qn("w:delInstrText")
    wrapper = revisions.mark("w:del")
    run.addprevious(wrapper)
    wrapper.append(run)
    return wrapper


def _inserted_run(text: str, like: Any, revisions: _Revisions) -> Any:
    """A tracked insertion of ``text``, formatted like the run ``like``."""
    run = OxmlElement("w:r")
    properties = like.find(qn("w:rPr")) if like is not None else None
    if properties is not None:
        run.append(copy.deepcopy(properties))
    for piece in re.split(r"(\n|\t)", text):
        if piece == "\n":
            run.append(OxmlElement("w:br"))
        elif piece == "\t":
            run.append(OxmlElement("w:tab"))
        elif piece:
            element = OxmlElement("w:t")
            element.text = piece
            element.set(qn("xml:space"), "preserve")
            run.append(element)
    wrapper = revisions.mark("w:ins")
    wrapper.append(run)
    return wrapper


def _replace_range(
    paragraph: Any, start: int, end: int, inserted: str, revisions: _Revisions
) -> None:
    """Track characters ``start:end`` as deleted and ``inserted`` as added."""
    _ensure_boundary(paragraph, start)
    _ensure_boundary(paragraph, end)
    spans = [span for span in _run_spans(paragraph) if span[2] > span[1]]
    doomed = [run for run, s, e in spans if start <= s and e <= end]
    if doomed:
        wrapper = None
        for run in doomed:
            wrapper = _delete_run(run, revisions)
        if inserted and wrapper is not None:
            # New text takes the formatting of the first run it replaces.
            wrapper.addnext(_inserted_run(inserted, doomed[0], revisions))
    elif inserted:
        before = [run for run, _, e in spans if e <= start]
        if before:
            before[-1].addnext(_inserted_run(inserted, before[-1], revisions))
        else:
            first = spans[0][0]
            first.addprevious(_inserted_run(inserted, first, revisions))


def _rewrite_paragraph(paragraph: Any, new_text: str, revisions: _Revisions) -> None:
    """Turn the paragraph's text into ``new_text`` with word-level revisions."""
    old = paragraph_text(paragraph)
    # The editor trims a section; the paragraph keeps its own edge whitespace.
    lead = old[: len(old) - len(old.lstrip())]
    trail = old[len(old.rstrip()) :]
    new = lead + new_text + trail
    old_tokens = _TOKEN.findall(old)
    new_tokens = _TOKEN.findall(new)
    alike = difflib.SequenceMatcher(
        None,
        [token for token in old_tokens if not token.isspace()],
        [token for token in new_tokens if not token.isspace()],
        autojunk=False,
    ).ratio()
    if alike < 0.5:
        # Mostly rewritten: one deletion and one insertion read better than
        # a scatter of small ones around the few words that happen to match.
        operations: Sequence[tuple[str, int, int, int, int]] = [
            ("replace", 0, len(old_tokens), 0, len(new_tokens))
        ]
    else:
        operations = difflib.SequenceMatcher(
            None, old_tokens, new_tokens, autojunk=False
        ).get_opcodes()
    offsets = [0]
    for token in old_tokens:
        offsets.append(offsets[-1] + len(token))
    # Right to left, so earlier offsets stay valid while runs are split.
    for tag, i1, i2, j1, j2 in reversed(operations):
        if tag != "equal":
            _replace_range(
                paragraph,
                offsets[i1],
                offsets[i2],
                "".join(new_tokens[j1:j2]),
                revisions,
            )


def _mark_paragraph(paragraph: Any, tag: str, revisions: _Revisions) -> None:
    """Track the paragraph mark itself as inserted (w:ins) or deleted (w:del)."""
    properties = paragraph.get_or_add_pPr()
    run_properties = properties.find(qn("w:rPr"))
    if run_properties is None:
        run_properties = OxmlElement("w:rPr")
        later = [
            child
            for child in properties
            if child.tag in (qn("w:sectPr"), qn("w:pPrChange"))
        ]
        if later:
            later[0].addprevious(run_properties)
        else:
            properties.append(run_properties)
    run_properties.insert(0, revisions.mark(tag))


def _delete_paragraph(paragraph: Any, revisions: _Revisions) -> None:
    for run in paragraph_runs(paragraph):
        _delete_run(run, revisions)
    _mark_paragraph(paragraph, "w:del", revisions)


def _is_heading(paragraph: Any, style_names: dict[str, str]) -> bool:
    style = paragraph.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
    if style is None:
        return False
    style_id = style.get(qn("w:val"), "")
    name = str(style_names.get(style_id, style_id))
    return name.lower().startswith(_HEADING_STYLES)


def _new_paragraph(text: str, like: Any, revisions: _Revisions) -> Any:
    """A tracked new paragraph, styled like the paragraph ``like``."""
    paragraph = OxmlElement("w:p")
    like_run = None
    if like is not None:
        properties = like.find(qn("w:pPr"))
        if properties is not None:
            properties = copy.deepcopy(properties)
            # Not the section break or the revision marks of the original.
            for stale in properties.xpath(
                "./w:sectPr | ./w:pPrChange | ./w:rPr/w:ins | ./w:rPr/w:del"
            ):
                stale.getparent().remove(stale)
            paragraph.append(properties)
        text_runs = [
            run
            for run in like.iter(qn("w:r"))
            if run.find(qn("w:t")) is not None or run.find(qn("w:delText")) is not None
        ]
        like_run = text_runs[-1] if text_runs else None
    _mark_paragraph(paragraph, "w:ins", revisions)
    paragraph.append(_inserted_run(text, like_run, revisions))
    return paragraph


def _turn_on_tracking(document: Any) -> None:
    """Set "Track Changes" on, so further edits in Word are tracked too."""
    settings = document.settings.element
    if settings.find(qn("w:trackRevisions")) is not None:
        return
    earlier = {qn(f"w:{name}") for name in _BEFORE_TRACK_REVISIONS}
    last = None
    for child in settings:
        if child.tag in earlier:
            last = child
    element = OxmlElement("w:trackRevisions")
    if last is not None:
        last.addnext(element)
    else:
        settings.insert(0, element)


def export_tracked(
    data: bytes,
    text: str,
    *,
    author: str = REVISION_AUTHOR,
    when: datetime | None = None,
) -> bytes:
    """The Word file ``data`` with the editor's ``text`` as tracked changes.

    ``data`` is the file as imported and ``text`` the editor text now.
    Paragraphs whose text is unchanged are left as they are; changed ones
    get word-level insertions and deletions, and whole sections added or
    removed in the editor become tracked paragraphs. Accepting every change
    in Word gives ``text``; rejecting every change gives the original.
    """
    document = open_docx(data)
    revisions = _Revisions(document, author, when or datetime.now(UTC))
    editable = [
        (paragraph, section_text(paragraph_text(paragraph)))
        for paragraph in body_paragraphs(document)
    ]
    editable = [(paragraph, old) for paragraph, old in editable if old]
    new_sections = split_sections(text)
    plan = align_sections([old for _, old in editable], new_sections)
    style_names = {style.style_id: style.name or "" for style in document.styles}

    anchor = None  # the body element a new paragraph goes after
    previous = None  # the last original paragraph passed
    for position, (old_index, new_index) in enumerate(plan):
        if old_index is not None:
            paragraph, old = editable[old_index]
            if new_index is None:
                _delete_paragraph(paragraph, revisions)
            elif new_sections[new_index] != old:
                _rewrite_paragraph(paragraph, new_sections[new_index], revisions)
            anchor = previous = paragraph
            continue
        if new_index is None:
            continue
        following = next(
            (editable[i][0] for i, _ in plan[position + 1 :] if i is not None), None
        )
        # Styled like the paragraph before it, or the one after when that is
        # a heading: text added under a heading is body text.
        like = next(
            (
                candidate
                for candidate in (previous, following)
                if candidate is not None and not _is_heading(candidate, style_names)
            ),
            None,
        )
        paragraph = _new_paragraph(new_sections[new_index], like, revisions)
        if anchor is not None:
            anchor.addnext(paragraph)
        elif following is not None:
            following.addprevious(paragraph)
        else:
            body = document.element.body
            section = body.find(qn("w:sectPr"))
            if section is not None:
                section.addprevious(paragraph)
            else:
                body.append(paragraph)
        anchor = paragraph

    _turn_on_tracking(document)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
