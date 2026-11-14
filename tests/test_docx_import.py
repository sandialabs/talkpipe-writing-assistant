"""Importing a Word document: paragraph extraction and the import endpoint."""

import io
import json
import zipfile

import docx
import pytest
from docx.oxml import OxmlElement
from sqlalchemy import select

from writing_assistant.app.models import DocumentSource
from writing_assistant.core import docx_roundtrip as dr

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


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
    return docx_bytes(document)


def upload(client, data: bytes, name: str = "report.docx"):
    return client.post(
        "/documents/import-docx", files={"file": (name, data, DOCX_TYPE)}
    )


# -- extraction ---------------------------------------------------------------


def test_each_body_paragraph_becomes_one_section():
    text = dr.extract_text(sample_docx())
    assert text == (
        "Quarterly report\n\nSales rose in every region.\n\nCosts were flat."
    )


def test_line_breaks_inside_a_paragraph_never_make_a_blank_line():
    document = docx.Document()
    run = document.add_paragraph().add_run("Line one")
    run.add_break()
    run.add_break()
    run.add_text("Line two")
    assert dr.extract_text(docx_bytes(document)) == "Line one\nLine two"


def test_hyperlink_text_is_part_of_the_paragraph():
    document = docx.Document()
    paragraph = document.add_paragraph("See ")
    link = OxmlElement("w:hyperlink")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "the site"
    run.append(text)
    link.append(run)
    paragraph._p.append(link)
    assert dr.extract_text(docx_bytes(document)) == "See the site"


def test_a_file_that_is_not_a_docx_is_refused():
    with pytest.raises(dr.DocxError, match="not a Word"):
        dr.extract_text(b"plain text, not a zip")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "a zip, but not a Word file")
    with pytest.raises(dr.DocxError, match="not a Word"):
        dr.extract_text(buffer.getvalue())


def test_an_oversized_file_is_refused(monkeypatch):
    monkeypatch.setattr(dr, "MAX_DOCX_BYTES", 10)
    with pytest.raises(dr.DocxError, match="larger than"):
        dr.extract_text(sample_docx())


def test_a_file_that_unpacks_too_large_is_refused(monkeypatch):
    monkeypatch.setattr(dr, "MAX_UNPACKED_BYTES", 10)
    with pytest.raises(dr.DocxError, match="unpacked"):
        dr.extract_text(sample_docx())


def test_a_macro_enabled_file_is_refused():
    buffer = io.BytesIO(sample_docx())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr("word/vbaProject.bin", b"macro")
    with pytest.raises(dr.DocxError, match="Macro"):
        dr.extract_text(buffer.getvalue())


@pytest.mark.parametrize(
    ("tag", "message"),
    [("w:ins", "tracked changes"), ("w:commentReference", "comments")],
)
def test_pending_revisions_and_comments_are_refused(tag, message):
    document = docx.Document()
    paragraph = document.add_paragraph("Some text")
    paragraph._p.append(OxmlElement(tag))
    with pytest.raises(dr.DocxError, match=message):
        dr.extract_text(docx_bytes(document))


# -- endpoint -----------------------------------------------------------------


async def test_import_creates_a_document_and_keeps_the_original(
    authenticated_client, async_db_session
):
    data = sample_docx()
    response = upload(authenticated_client, data, "Q3 report.docx")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert body["filename"] == "Q3 report.json"

    loaded = authenticated_client.get(f"/documents/load/{body['filename']}").json()
    assert loaded["word_source"] == "Q3 report.docx"
    assert loaded["document"]["title"] == "Q3 report"
    assert loaded["document"]["content"] == dr.extract_text(data)

    result = await async_db_session.execute(select(DocumentSource))
    assert [source.data for source in result.scalars()] == [data]


def test_import_does_not_overwrite_a_document_of_the_same_name(authenticated_client):
    first = upload(authenticated_client, sample_docx()).json()["filename"]
    second = upload(authenticated_client, sample_docx()).json()["filename"]
    assert first == "report.json"
    assert second == "report-2.json"


def test_import_requires_login(client):
    assert upload(client, sample_docx()).status_code == 401


def test_import_reports_why_a_file_is_refused(authenticated_client):
    response = upload(authenticated_client, b"not a docx")
    assert response.status_code == 400
    assert "not a Word" in response.json()["detail"]
    assert authenticated_client.get("/documents/list").json()["files"] == []


def test_import_refuses_an_oversized_upload(authenticated_client, monkeypatch):
    monkeypatch.setattr(dr, "MAX_DOCX_BYTES", 10)
    assert upload(authenticated_client, sample_docx()).status_code == 413


def test_a_plain_document_has_no_word_source(authenticated_client):
    authenticated_client.post(
        "/documents/save",
        data={"filename": "plain.json", "document_data": json.dumps({"title": "x"})},
    )
    loaded = authenticated_client.get("/documents/load/plain.json").json()
    assert loaded["word_source"] is None


def test_deleting_the_document_deletes_the_stored_word_file(authenticated_client):
    filename = upload(authenticated_client, sample_docx()).json()["filename"]
    authenticated_client.delete(f"/documents/delete/{filename}")
    # The same name is free again and a fresh import gets a fresh source.
    assert upload(authenticated_client, sample_docx()).json()["filename"] == filename
    loaded = authenticated_client.get(f"/documents/load/{filename}").json()
    assert loaded["word_source"] == "report.docx"


def test_save_as_carries_the_word_source_to_the_copy(authenticated_client):
    filename = upload(authenticated_client, sample_docx()).json()["filename"]
    document = authenticated_client.get(f"/documents/load/{filename}").json()
    authenticated_client.post(
        "/documents/save-as",
        data={
            "filename": "copy.json",
            "document_data": json.dumps(document["document"]),
            "copy_source_from": filename,
        },
    )
    copy = authenticated_client.get("/documents/load/copy.json").json()
    assert copy["word_source"] == "report.docx"
    # Saving an unrelated document over it drops the Word file again.
    authenticated_client.post(
        "/documents/save-as",
        data={
            "filename": "copy.json",
            "document_data": json.dumps({"title": "other"}),
        },
    )
    copy = authenticated_client.get("/documents/load/copy.json").json()
    assert copy["word_source"] is None


def test_save_as_under_its_own_name_keeps_the_word_source(authenticated_client):
    filename = upload(authenticated_client, sample_docx()).json()["filename"]
    authenticated_client.post(
        "/documents/save-as",
        data={
            "filename": filename,
            "document_data": json.dumps({"title": "edited"}),
            "copy_source_from": filename,
        },
    )
    loaded = authenticated_client.get(f"/documents/load/{filename}").json()
    assert loaded["word_source"] == "report.docx"
