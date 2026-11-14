"""Exporting an edited document as a Word file with tracked changes."""

import io
import json
import random

import docx
import pytest
from docx.oxml.ns import nsmap, qn
from lxml import etree

from writing_assistant.core import docx_roundtrip as dr

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

ORIGINAL = [
    "Quarterly report",
    "Sales rose in every region.",
    "Costs were flat.",
    "The outlook is good.",
]


def docx_bytes(document) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def sample_docx() -> bytes:
    document = docx.Document()
    document.add_heading("Quarterly report", level=1)
    paragraph = document.add_paragraph("Sales rose in ")
    paragraph.add_run("every").bold = True
    paragraph.add_run(" region.")
    document.add_paragraph("")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Cell text stays out of the editor"
    document.add_paragraph("Costs were flat.")
    document.add_paragraph("The outlook is good.")
    return docx_bytes(document)


def edited(*sections: str) -> str:
    return "\n\n".join(sections)


def xpath(element, expression: str):
    """XPath with the w: prefix bound (plain lxml elements do not know it)."""
    return etree.ElementBase.xpath(element, expression, namespaces=nsmap)


def body_of(data: bytes):
    return docx.Document(io.BytesIO(data)).element.body


def revisions(data: bytes) -> list[tuple[str, str]]:
    """Every tracked run-level change as ("ins" | "del", text), in order."""
    found = []
    for element in xpath(
        body_of(data), ".//w:ins[not(parent::w:rPr)] | .//w:del[not(parent::w:rPr)]"
    ):
        kind = "ins" if element.tag == qn("w:ins") else "del"
        text = "".join(xpath(element, ".//w:t/text() | .//w:delText/text()"))
        found.append((kind, text))
    return found


def resolved(data: bytes, accept: bool) -> list[str]:
    """The paragraphs Word shows after accepting or rejecting every change."""
    body = body_of(data)
    keep, drop = ("w:ins", "w:del") if accept else ("w:del", "w:ins")
    # A paragraph whose mark is dropped goes away with its (dropped) text.
    for paragraph in xpath(body, f"./w:p[w:pPr/w:rPr/{drop}]"):
        body.remove(paragraph)
    for element in xpath(body, f".//{drop}[not(parent::w:rPr)]"):
        element.getparent().remove(element)
    for element in xpath(body, f".//{keep}[not(parent::w:rPr)]"):
        for run in list(element):
            for text in xpath(run, "./w:delText"):
                text.tag = qn("w:t")
            element.addprevious(run)
        element.getparent().remove(element)
    paragraphs = body.iterchildren(qn("w:p"))
    texts = (dr.section_text(dr.paragraph_text(p)) for p in paragraphs)
    return [text for text in texts if text]


def assert_round_trip(original: bytes, sections: list[str]) -> bytes:
    result = dr.export_tracked(original, edited(*sections))
    assert resolved(result, accept=True) == sections
    assert resolved(result, accept=False) == dr.split_sections(
        dr.extract_text(original)
    )
    ids = xpath(body_of(result), ".//w:ins/@w:id | .//w:del/@w:id")
    assert len(ids) == len(set(ids))
    return result


# -- core ---------------------------------------------------------------------


def test_an_unedited_document_has_no_revisions_but_tracking_is_on():
    result = dr.export_tracked(sample_docx(), edited(*ORIGINAL))
    assert revisions(result) == []
    settings = docx.Document(io.BytesIO(result)).settings.element
    assert settings.find(qn("w:trackRevisions")) is not None


def test_a_changed_word_is_one_deletion_and_one_insertion():
    sections = [ORIGINAL[0], "Sales fell in every region.", *ORIGINAL[2:]]
    result = assert_round_trip(sample_docx(), sections)
    assert revisions(result) == [("del", "rose"), ("ins", "fell")]
    insertion = xpath(body_of(result), ".//w:ins")[0]
    assert insertion.get(qn("w:author")) == "Writing Assistant"
    assert insertion.get(qn("w:date"))


def test_formatting_of_untouched_text_survives():
    sections = [ORIGINAL[0], "Sales fell in every region.", *ORIGINAL[2:]]
    result = dr.export_tracked(sample_docx(), edited(*sections))
    bold = xpath(body_of(result), ".//w:r[w:rPr/w:b]/w:t/text()")
    assert bold == ["every"]


def test_an_edit_across_differently_formatted_runs():
    sections = [ORIGINAL[0], "Sales rose in nearly all regions.", *ORIGINAL[2:]]
    assert_round_trip(sample_docx(), sections)


def test_inserted_text_takes_the_formatting_of_the_text_it_replaces():
    sections = [ORIGINAL[0], "Sales rose in each region.", *ORIGINAL[2:]]
    result = assert_round_trip(sample_docx(), sections)
    assert xpath(body_of(result), ".//w:ins/w:r[w:rPr/w:b]/w:t/text()") == ["each"]


def test_a_mostly_rewritten_paragraph_is_one_deletion_and_one_insertion():
    new = "Revenue fell sharply across all of our markets."
    result = assert_round_trip(sample_docx(), [ORIGINAL[0], new, *ORIGINAL[2:]])
    kinds = [kind for kind, _ in revisions(result)]
    # One deletion per original run, then a single insertion.
    assert kinds == ["del", "del", "del", "ins"]
    assert revisions(result)[-1] == ("ins", new)


def test_a_new_section_is_a_tracked_paragraph():
    sections = [*ORIGINAL[:3], "Margins improved.", ORIGINAL[3]]
    result = assert_round_trip(sample_docx(), sections)
    assert revisions(result) == [("ins", "Margins improved.")]
    assert len(xpath(body_of(result), "./w:p[w:pPr/w:rPr/w:ins]")) == 1


def test_a_section_added_under_a_heading_is_not_a_heading():
    sections = [ORIGINAL[0], "A new opening paragraph.", *ORIGINAL[1:]]
    result = assert_round_trip(sample_docx(), sections)
    new = xpath(body_of(result), "./w:p[w:pPr/w:rPr/w:ins]")[0]
    assert xpath(new, "./w:pPr/w:pStyle") == []


def test_a_section_added_at_the_very_start_and_end():
    sections = ["Draft, not for circulation.", *ORIGINAL, "End of report."]
    assert_round_trip(sample_docx(), sections)


def test_a_removed_section_is_a_tracked_deletion():
    sections = [ORIGINAL[0], ORIGINAL[1], ORIGINAL[3]]
    result = assert_round_trip(sample_docx(), sections)
    assert revisions(result) == [("del", "Costs were flat.")]
    assert len(xpath(body_of(result), "./w:p[w:pPr/w:rPr/w:del]")) == 1


def test_everything_removed_and_everything_new():
    assert_round_trip(sample_docx(), [])
    assert_round_trip(sample_docx(), ["Completely different.", "Text throughout."])


def test_content_the_editor_never_showed_is_still_there():
    sections = [ORIGINAL[0], "Sales fell.", "Brand new.", ORIGINAL[3]]
    result = assert_round_trip(sample_docx(), sections)
    document = docx.Document(io.BytesIO(result))
    assert document.tables[0].cell(0, 0).text == "Cell text stays out of the editor"
    assert document.paragraphs[0].style.name == "Heading 1"


def test_line_breaks_and_tabs_round_trip():
    document = docx.Document()
    run = document.add_paragraph().add_run("Name:")
    run.add_tab()
    run.add_text("Ada")
    run.add_break()
    run.add_text("Role: engineer")
    original = docx_bytes(document)
    assert dr.extract_text(original) == "Name:\tAda\nRole: engineer"
    result = assert_round_trip(original, ["Name:\tGrace\nRole: admiral\nSince: 1944"])
    assert xpath(body_of(result), ".//w:ins//w:br")


def test_edge_whitespace_of_a_paragraph_is_not_reported_as_a_change():
    document = docx.Document()
    document.add_paragraph("  Indented with spaces. ")
    result = dr.export_tracked(docx_bytes(document), "Indented with two spaces.")
    assert revisions(result) == [("ins", "two ")]


def test_revision_ids_do_not_collide_with_ids_already_in_the_document():
    document = docx.Document()
    paragraph = document.add_paragraph("Some text here.")
    bookmark = paragraph._p.makeelement(qn("w:bookmarkStart"), {qn("w:id"): "41"})
    paragraph._p.insert(0, bookmark)
    result = dr.export_tracked(docx_bytes(document), "Some other text here.")
    assert xpath(body_of(result), ".//w:ins/@w:id") == ["42"]


def test_random_edits_always_accept_to_the_new_text_and_reject_to_the_old():
    rng = random.Random(54)
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    for _ in range(40):
        document = docx.Document()
        originals = []
        for _ in range(rng.randint(1, 6)):
            paragraph = document.add_paragraph()
            text = ""
            for _ in range(rng.randint(1, 4)):
                piece = " ".join(rng.choices(words, k=rng.randint(1, 5))) + " "
                paragraph.add_run(piece).bold = rng.random() < 0.5
                text += piece
            originals.append(text.strip())
        sections = []
        for text in originals:
            action = rng.random()
            if action < 0.15:
                continue  # delete the section
            if action < 0.3:
                sections.append(" ".join(rng.choices(words, k=4)))  # insert one
            tokens = text.split()
            if action > 0.5:
                for _ in range(rng.randint(1, 3)):
                    at = rng.randrange(len(tokens) + 1)
                    if rng.random() < 0.5 and tokens:
                        del tokens[min(at, len(tokens) - 1)]
                    else:
                        tokens.insert(at, rng.choice(words) + rng.choice(["", ","]))
            if tokens:
                sections.append(" ".join(tokens))
        assert_round_trip(docx_bytes(document), sections)


# -- endpoint -----------------------------------------------------------------


def upload(client, data: bytes, name: str = "report.docx"):
    return client.post(
        "/documents/import-docx", files={"file": (name, data, DOCX_TYPE)}
    )


def test_export_returns_the_word_file_with_the_saved_edits(authenticated_client):
    filename = upload(authenticated_client, sample_docx()).json()["filename"]
    document = authenticated_client.get(f"/documents/load/{filename}").json()[
        "document"
    ]
    document["content"] = document["content"].replace("rose", "fell")
    authenticated_client.post(
        "/documents/save",
        data={"filename": filename, "document_data": json.dumps(document)},
    )

    response = authenticated_client.get(f"/documents/export-docx/{filename}")
    assert response.status_code == 200
    assert response.headers["content-type"] == DOCX_TYPE
    assert "report%20%28edited%29.docx" in response.headers["content-disposition"]
    assert revisions(response.content) == [("del", "rose"), ("ins", "fell")]


def test_export_of_a_document_that_did_not_come_from_word_is_404(
    authenticated_client,
):
    authenticated_client.post(
        "/documents/save",
        data={"filename": "plain.json", "document_data": json.dumps({"title": "x"})},
    )
    response = authenticated_client.get("/documents/export-docx/plain.json")
    assert response.status_code == 404
    assert "not imported from a Word file" in response.json()["detail"]
    assert (
        authenticated_client.get("/documents/export-docx/missing.json").status_code
        == 404
    )


def test_the_web_ui_offers_word_import_and_download(client):
    page = client.get("/").text
    assert 'accept=".json,.docx"' in page
    assert 'id="export-word-btn"' in page


def test_export_requires_login(client):
    assert client.get("/documents/export-docx/report.json").status_code == 401


@pytest.mark.parametrize("content", ["", None])
def test_export_of_an_emptied_document_deletes_every_paragraph(
    authenticated_client, content
):
    filename = upload(authenticated_client, sample_docx()).json()["filename"]
    authenticated_client.post(
        "/documents/save",
        data={
            "filename": filename,
            "document_data": json.dumps({"title": "x", "content": content}),
        },
    )
    response = authenticated_client.get(f"/documents/export-docx/{filename}")
    assert resolved(response.content, accept=True) == []
