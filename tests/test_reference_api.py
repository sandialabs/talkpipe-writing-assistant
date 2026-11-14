"""The reference library over the REST API: where it is offered, indexing a
folder, and what /generate-text does with it."""

import os
import time
from unittest.mock import patch

import pytest

from writing_assistant.app import main as main_module
from writing_assistant.core import references as refs

NEW_PARAGRAPH = "writing_assistant.app.main.cb.new_paragraph"


@pytest.fixture
def allowed(monkeypatch, tmp_path):
    """A multi-user server whose operator allows folders under tmp_path."""
    monkeypatch.setenv("TALKPIPE_DOCUMENT_ROOTS", str(tmp_path))


@pytest.fixture
def no_login():
    main_module.enable_no_login()
    yield
    main_module.NO_LOGIN = False
    main_module.app.dependency_overrides.pop(main_module.current_active_user, None)


def _generate(client, **fields):
    data = {"user_text": "The Larch Bridge was completed long ago.", "title": "Bridges"}
    return client.post("/generate-text", data={**data, **fields})


# --- where the feature is offered -------------------------------------------


def test_off_on_a_multi_user_server_until_the_operator_allows_folders(
    authenticated_client, monkeypatch
):
    monkeypatch.delenv("TALKPIPE_DOCUMENT_ROOTS", raising=False)
    library = authenticated_client.get("/config").json()["reference_library"]
    assert library["available"] is False
    assert "TALKPIPE_DOCUMENT_ROOTS" in library["reason"]
    for response in (
        authenticated_client.get("/reference/status", params={"path": "/etc"}),
        authenticated_client.post("/reference/index", data={"path": "/etc"}),
    ):
        assert response.status_code == 403
        assert "turned off" in response.json()["detail"]


def test_offered_once_document_roots_are_set(authenticated_client, allowed):
    library = authenticated_client.get("/config").json()["reference_library"]
    assert library == {"available": True, "reason": ""}


def test_offered_in_no_login_mode(no_login, client, monkeypatch, library):
    monkeypatch.delenv("TALKPIPE_DOCUMENT_ROOTS", raising=False)
    assert client.get("/config").json()["reference_library"]["available"] is True
    status = client.get("/reference/status", params={"path": library})
    assert status.json()["state"] == "not_indexed"


def test_folders_outside_the_document_roots_are_refused(
    authenticated_client, allowed, tmp_path
):
    outside = os.path.dirname(str(tmp_path))
    for response in (
        authenticated_client.get("/reference/status", params={"path": outside}),
        authenticated_client.post("/reference/index", data={"path": outside}),
        authenticated_client.post(
            "/reference/index", data={"path": str(tmp_path / ".." / "..")}
        ),
    ):
        assert response.status_code == 403
        assert "outside" in response.json()["detail"]


def test_reference_routes_need_a_login(client):
    assert client.get("/reference/status", params={"path": "/x"}).status_code == 401
    assert client.post("/reference/index", data={"path": "/x"}).status_code == 401


# --- indexing ----------------------------------------------------------------


def test_index_then_status_reaches_ready(authenticated_client, allowed, library):
    started = authenticated_client.post("/reference/index", data={"path": library})
    assert started.status_code == 200
    assert started.json()["state"] in ("indexing", "ready")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status = authenticated_client.get(
            "/reference/status", params={"path": library}
        ).json()
        if status["state"] != "indexing":
            break
        time.sleep(0.05)
    assert status["state"] == "ready"
    assert status["files_embedded"] == 2


def test_indexing_a_missing_folder_is_a_404(authenticated_client, allowed, tmp_path):
    response = authenticated_client.post(
        "/reference/index", data={"path": str(tmp_path / "nope")}
    )
    assert response.status_code == 404


# --- generation --------------------------------------------------------------


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_generation_without_a_library_is_unchanged(mock_new, authenticated_client):
    response = _generate(authenticated_client, generation_mode="ideas")
    assert response.json() == {
        "generated_text": "Suggestion.",
        "references": [],
        "reference_note": "",
    }
    assert "reference_material" not in mock_new.call_args.kwargs


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_search_lookup_feeds_the_library_to_the_prompt(
    mock_new, authenticated_client, allowed, indexed_library
):
    response = _generate(
        authenticated_client,
        generation_mode="ideas",
        reference_lookup="search",
        reference_folder=indexed_library,
    )
    data = response.json()
    assert data["generated_text"] == "Suggestion."
    assert data["references"][0]["title"] == "bridge.md"
    assert data["reference_note"] == ""
    assert "completed in 1931" in mock_new.call_args.kwargs["reference_material"]


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_several_folders_one_per_line_are_searched_together(
    mock_new, authenticated_client, allowed, indexed_library, second_library
):
    refs.start_indexing(second_library).join(timeout=60)
    data = _generate(
        authenticated_client,
        generation_mode="ideas",
        reference_lookup="search",
        reference_folder=f"{indexed_library}\n{second_library}\n",
    ).json()
    assert {"bridge.md", "ferry.md"} <= {s["title"] for s in data["references"]}
    assert data["reference_note"] == ""
    material = mock_new.call_args.kwargs["reference_material"]
    assert "completed in 1931" in material
    assert "since 1820" in material


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_a_folder_the_server_refuses_among_several_is_named_in_the_note(
    mock_new, authenticated_client, allowed, indexed_library, tmp_path
):
    outside = os.path.dirname(str(tmp_path))
    data = _generate(
        authenticated_client,
        generation_mode="ideas",
        reference_lookup="search",
        reference_folder=f"{indexed_library}\n{outside}",
    ).json()
    assert data["references"][0]["title"] == "bridge.md"
    assert (
        f"{os.path.basename(outside)}: That folder is outside"
        in (data["reference_note"])
    )


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_agent_lookup_passes_the_users_model_to_the_agent(
    mock_new, authenticated_client, allowed, indexed_library, monkeypatch
):
    seen = {}

    def fake_lookup(item, folder, lookup, chat_source, chat_model, *rest):
        seen.update(lookup=lookup, source=chat_source, model=chat_model, item=item)
        return refs.References(text="BLOCK", sources=[{"title": "a.md"}])

    monkeypatch.setattr(refs, "_lookup", fake_lookup)
    data = _generate(
        authenticated_client,
        generation_mode="rewrite",
        reference_lookup="agent",
        reference_folder=indexed_library,
        source="Ollama",
        model="llama3.1:8b",
    ).json()
    assert data["references"] == [{"title": "a.md"}]
    assert mock_new.call_args.kwargs["reference_material"] == "BLOCK"
    assert seen["lookup"] == "agent"
    assert (seen["source"], seen["model"]) == ("ollama", "llama3.1:8b")
    assert seen["item"]["title"] == "Bridges"


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
@pytest.mark.parametrize(
    "fields",
    [
        {"generation_mode": "proofread", "reference_lookup": "agent"},
        {"generation_mode": "ideas", "reference_lookup": "off"},
    ],
)
def test_proofread_and_off_never_consult_the_library(
    mock_new, authenticated_client, allowed, indexed_library, monkeypatch, fields
):
    def fail(*args, **kwargs):
        raise AssertionError("the library must not be consulted")

    monkeypatch.setattr(refs, "_lookup", fail)
    data = _generate(
        authenticated_client, reference_folder=indexed_library, **fields
    ).json()
    assert data == {
        "generated_text": "Suggestion.",
        "references": [],
        "reference_note": "",
    }


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_a_library_the_server_does_not_allow_is_a_note_not_a_failure(
    mock_new, authenticated_client, monkeypatch, indexed_library
):
    monkeypatch.delenv("TALKPIPE_DOCUMENT_ROOTS", raising=False)
    response = _generate(
        authenticated_client,
        generation_mode="ideas",
        reference_lookup="search",
        reference_folder=indexed_library,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["generated_text"] == "Suggestion."
    assert data["references"] == []
    assert "turned off" in data["reference_note"]
    assert "reference_material" not in mock_new.call_args.kwargs


@patch(NEW_PARAGRAPH, return_value="Suggestion.")
def test_an_unindexed_library_is_a_note_not_a_failure(
    mock_new, authenticated_client, allowed, library
):
    data = _generate(
        authenticated_client,
        generation_mode="ideas",
        reference_lookup="search",
        reference_folder=library,
    ).json()
    assert data["generated_text"] == "Suggestion."
    assert "not been indexed" in data["reference_note"]


def test_unknown_reference_lookup_is_a_400(authenticated_client):
    response = _generate(authenticated_client, reference_lookup="telepathy")
    assert response.status_code == 400
    assert "off, search, agent" in response.json()["detail"]
