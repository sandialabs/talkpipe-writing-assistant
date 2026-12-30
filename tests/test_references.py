"""The reference library: indexing a folder, looking a paragraph up in it,
and the segments both are built from. Everything runs offline: a hashing
embedder stands in for the embedding model and the agent is a stub."""

import time
from types import SimpleNamespace

import pytest
from talkpipe.chatterlang import compiler
from talkpipe.search.abstract import SearchResult
from talkpipe_vault.pipelines import folder_index

from writing_assistant.core import references as refs

PARAGRAPH = {"title": "Bridges", "text": "The Larch Bridge was completed long ago."}


def _hit(title, content):
    return SearchResult(
        score=1.0,
        doc_id=title,
        document={"title": title, "source": f"/notes/{title}", "content": content},
    )


# --- formatReferences ------------------------------------------------------


def test_format_references_numbers_passages_and_lists_sources():
    fmt = refs.format_references().as_function(single_in=True, single_out=True)
    found = fmt([_hit("a.md", "Alpha fact."), _hit("b.md", "Beta fact.")])
    assert found.text.startswith(refs.REFERENCE_HEADER)
    assert "[1] a.md\nAlpha fact." in found.text
    assert "[2] b.md\nBeta fact." in found.text
    assert found.sources == [
        {"title": "a.md", "source": "/notes/a.md", "snippet": "Alpha fact."},
        {"title": "b.md", "source": "/notes/b.md", "snippet": "Beta fact."},
    ]
    assert found.note == ""


def test_format_references_reads_an_agent_outcome_and_sets_a_field():
    outcome = SimpleNamespace(results=[_hit("a.md", "Alpha fact.")])
    fmt = refs.format_references(field="hits", set_as="references")
    item = fmt.as_function(single_in=True, single_out=True)({"hits": outcome})
    assert [s["title"] for s in item["references"].sources] == ["a.md"]


def test_format_references_with_no_hits_says_so():
    fmt = refs.format_references().as_function(single_in=True, single_out=True)
    found = fmt([])
    assert found.text == ""
    assert found.sources == []
    assert found.note == refs.NOTHING_FOUND


def test_segments_are_reachable_from_chatterlang():
    script = 'formatReferences[field="hits", set_as="references"]'
    item = compiler.compile(script).as_function(single_in=True, single_out=True)(
        {"hits": [_hit("a.md", "Alpha fact.")]}
    )
    assert item["references"].sources[0]["title"] == "a.md"
    assert compiler.compile('findReferences[folder="/nowhere", lookup="search"]')


def test_segments_declare_what_they_are_for_and_what_they_emit():
    """talkpipe 1.5 and its Composer place a segment by these: where it is
    listed, what can come before and after it, and which settings fill in
    a parameter left unset."""
    from talkpipe import catalog
    from talkpipe.pipe.signature import describe

    for name, params in (("findReferences", {"folder": "f"}), ("formatReferences", {})):
        signature = catalog.signature_of(name, **params)
        assert signature.category == "search", name
        assert signature.title, name
        assert signature.words, name
        assert signature.declared, name
    found = describe(catalog.signature_of("findReferences", folder="f").io.emits)
    assert found.startswith("the input item with 'references': References {")
    assert "text: str" in found
    assert "sources: list[" in found
    assert describe(catalog.signature_of("formatReferences").io.emits).startswith(
        "References {"
    )
    renamed = catalog.signature_of("findReferences", folder="f", set_as="refs")
    assert "'refs'" in describe(renamed.io.emits)

    # a paragraph item fits; plain text does not, and is not pointed anywhere
    after_item = {
        c.name: c
        for c in catalog.can_follow(
            'INPUT FROM echo[data="p"] | toDict[field_list="_:text"]'
        )
    }
    assert after_item["findReferences"].fit in ("yes", "possible")
    after_text = {c.name: c for c in catalog.can_follow('INPUT FROM echo[data="p"]')}
    assert "findReferences" not in after_text

    by_name = {p["name"]: p for p in catalog.parameters_of("findReferences")}
    assert by_name["chat_model"]["configured_by"] == "default_model_name"
    assert by_name["chat_source"]["configured_by"] == "default_model_source"
    assert by_name["folder"]["format"] == "path"


def test_the_check_says_whether_the_library_can_be_searched(
    indexed_library, second_library, tmp_path
):
    from talkpipe import catalog

    def check(folder):
        return catalog.check_component("findReferences", folder=str(folder))

    ready = check(indexed_library)
    assert ready.ok
    assert "can be searched" in ready.message
    unindexed = check(second_library)
    assert not unindexed.ok
    assert "indexed" in unindexed.message
    missing = check(tmp_path / "nowhere")
    assert not missing.ok
    assert "does not exist" in missing.message


# --- indexing and status ---------------------------------------------------


def test_status_of_a_missing_and_of_an_unindexed_folder(library, tmp_path):
    assert refs.library_status(str(tmp_path / "nope"))["state"] == "missing"
    status = refs.library_status(library)
    assert status["state"] == "not_indexed"
    assert "Index Folder" in status["message"]


def test_indexing_makes_the_library_ready(indexed_library):
    status = refs.library_status(indexed_library)
    assert status["files_total"] == 2
    assert status["files_embedded"] == 2
    assert status["message"].startswith("Ready: 2 files indexed")


def test_status_reports_indexing_while_the_thread_runs(library, monkeypatch):
    def slow(folder):
        time.sleep(0.5)

    monkeypatch.setattr(refs, "_index", slow)
    thread = refs.start_indexing(library)
    assert refs.start_indexing(library) is thread  # not started twice
    assert refs.library_status(library)["state"] == "indexing"
    thread.join()


def test_status_reports_an_indexing_failure_without_its_text(library, monkeypatch):
    def boom():
        raise RuntimeError("secret/internal/path exploded")

    monkeypatch.setattr(folder_index, "index_folder", boom)
    refs.start_indexing(library).join(timeout=10)
    status = refs.library_status(library)
    assert status["state"] == "error"
    assert "secret" not in status["message"]


# --- findReferences --------------------------------------------------------


def _find(folder, lookup, **kwargs):
    seg = refs.find_references(folder=folder, lookup=lookup, **kwargs)
    return seg.as_function(single_in=True, single_out=True)(dict(PARAGRAPH))[
        "references"
    ]


def test_search_lookup_finds_the_relevant_note(indexed_library):
    found = _find(indexed_library, "search")
    assert found.sources[0]["title"] == "bridge.md"
    assert "completed in 1931" in found.text
    assert found.note == ""


def test_lookup_in_an_unindexed_folder_is_a_note_not_an_error(library):
    found = _find(library, "search")
    assert found.text == ""
    assert "not been indexed" in found.note


def test_lookup_in_a_missing_folder_is_a_note_not_an_error(tmp_path):
    found = _find(str(tmp_path / "nope"), "agent")
    assert found.text == ""
    assert "does not exist" in found.note


def test_several_folders_are_searched_together(indexed_library, second_library):
    refs.start_indexing(second_library).join(timeout=60)
    found = _find([indexed_library, second_library], "search")
    assert {"bridge.md", "ferry.md"} <= {s["title"] for s in found.sources}
    assert found.note == ""


def test_an_unusable_folder_among_several_is_named_and_the_rest_searched(
    indexed_library, second_library, tmp_path
):
    found = _find([indexed_library, second_library, str(tmp_path / "nope")], "search")
    assert found.sources[0]["title"] == "bridge.md"
    assert "recipes: The reference library has not been indexed" in found.note
    assert "nope: The reference library folder does not exist" in found.note


def test_no_usable_folder_among_several_is_a_note(second_library, tmp_path):
    found = _find([second_library, str(tmp_path / "nope")], "agent")
    assert found.text == ""
    assert "recipes: " in found.note
    assert "nope: " in found.note


def test_split_folders_takes_one_folder_per_line():
    assert refs.split_folders(" /a/notes \n\n/b/more\r\n/a/notes\n") == [
        "/a/notes",
        "/b/more",
    ]
    assert refs.split_folders("") == []


def test_unknown_lookup_is_refused(indexed_library):
    with pytest.raises(ValueError):
        _find(indexed_library, "telepathy")


class _Outcome:
    def __init__(self, results, error=""):
        self.results = results
        self.error = error


def _stub_agent(monkeypatch, outcome, seen=None):
    """Replace vaultAgentSearch with a segment that returns *outcome*."""
    from talkpipe.pipe.basic import AbstractFieldSegment

    class StubAgent(AbstractFieldSegment):
        def __init__(self, field=None, set_as=None, **kwargs):
            super().__init__(field=field, set_as=set_as)
            if seen is not None:
                seen.update(kwargs)

        def process_value(self, value):
            if seen is not None:
                seen["question"] = value
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(refs, "AgentVaultSearch", StubAgent)


def test_agent_lookup_uses_what_the_agent_kept(indexed_library, monkeypatch):
    seen = {}
    _stub_agent(monkeypatch, _Outcome([_hit("kept.md", "Kept by the agent.")]), seen)
    found = _find(indexed_library, "agent", chat_source="ollama", chat_model="m")
    assert [s["title"] for s in found.sources] == ["kept.md"]
    assert found.note == ""
    assert seen["vault_path"] == indexed_library
    assert (seen["chat_source"], seen["chat_model"]) == ("ollama", "m")
    assert seen["system_prompt"] == refs.REFERENCE_SYSTEM_PROMPT
    # The agent is asked about the paragraph, not handed it bare, and not
    # about the document's title.
    assert PARAGRAPH["text"] in seen["question"]
    assert seen["question"] != PARAGRAPH["text"]
    assert "Bridges" not in seen["question"]


def test_agent_that_keeps_nothing_says_nothing_was_found(indexed_library, monkeypatch):
    _stub_agent(monkeypatch, _Outcome([]))
    found = _find(indexed_library, "agent")
    assert found.text == ""
    assert found.note == refs.NOTHING_FOUND


@pytest.mark.parametrize(
    "failure", [_Outcome([], error="model cannot call tools"), RuntimeError("boom")]
)
def test_agent_failure_falls_back_to_the_plain_search(
    indexed_library, monkeypatch, failure
):
    _stub_agent(monkeypatch, failure)
    found = _find(indexed_library, "agent")
    assert found.sources[0]["title"] == "bridge.md"
    assert "searched directly instead" in found.note
    assert "boom" not in found.note


def test_agent_that_cannot_be_built_falls_back_to_the_plain_search(indexed_library):
    # The real vaultAgentSearch: no such agent model source.
    found = _find(indexed_library, "agent", chat_source="nonesuch", chat_model="m")
    assert found.sources[0]["title"] == "bridge.md"
    assert "searched directly instead" in found.note


def test_search_failure_is_a_note_not_an_error(indexed_library, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("index corrupt")

    monkeypatch.setattr(refs, "VaultSearch", broken)
    found = _find(indexed_library, "search")
    assert found.text == ""
    assert "could not be searched" in found.note


def test_the_lookup_asks_about_the_paragraph_and_not_the_title():
    """A judge that read the title as the subject kept notes about the
    document's topic for a paragraph the library says nothing about, and the
    question is what the library is searched with, so it is the paragraph
    and little else."""
    text = "Our daughter starts university."
    question = refs.QUESTION_TEMPLATE.format(title="The smallholding", text=text)
    assert "smallholding" not in question
    assert question.endswith(text)
    assert len(question) - len(text) < 100
