"""Tests for core functionality."""

from unittest.mock import MagicMock, patch

import pytest
from talkpipe import catalog
from talkpipe.chatterlang import registry

from writing_assistant.core.callbacks import (
    get_system_prompt,
    new_paragraph,
    suggest_paragraph,
)
from writing_assistant.core.definitions import Metadata


def test_metadata_creation():
    """Test that Metadata can be created with default values."""
    metadata = Metadata()
    assert metadata.writing_style == "formal"
    assert metadata.target_audience == "general public"
    assert metadata.tone == "neutral"
    assert metadata.word_limit == 250


def test_metadata_customization():
    """Test that Metadata can be customized."""
    metadata = Metadata()
    metadata.writing_style = "casual"
    metadata.target_audience = "students"
    metadata.tone = "friendly"
    metadata.word_limit = 500

    assert metadata.writing_style == "casual"
    assert metadata.target_audience == "students"
    assert metadata.tone == "friendly"
    assert metadata.word_limit == 500


def test_get_system_prompt_ideas():
    """Test get_system_prompt for ideas mode."""
    prompt = get_system_prompt("ideas")
    assert "bulleted list" in prompt
    assert "actionable improvement suggestions" in prompt
    assert "single paragraph" not in prompt


def test_get_system_prompt_rewrite():
    """Test get_system_prompt for rewrite mode."""
    prompt = get_system_prompt("rewrite")
    assert "Completely rewrite" in prompt
    assert "clarity, engagement, and impact" in prompt
    assert "Output only the rewritten paragraph: a single paragraph" in prompt
    assert "no heading, title, or commentary before or after it" in prompt


def test_get_system_prompt_improve():
    """Test get_system_prompt for improve mode."""
    prompt = get_system_prompt("improve")
    assert "Enhance the current paragraph" in prompt
    assert "Strengthening word choices" in prompt
    assert "Output only the improved paragraph: a single paragraph" in prompt
    assert "no heading, title, or commentary before or after it" in prompt


def test_get_system_prompt_proofread():
    """Test get_system_prompt for proofread mode."""
    prompt = get_system_prompt("proofread")
    assert "Proofread the current paragraph" in prompt
    assert "Grammar errors" in prompt
    assert "Output only the corrected paragraph itself" in prompt
    assert "no explanation, heading, or commentary before or after it" in prompt


def test_get_system_prompt_default():
    """Test get_system_prompt for unknown mode (falls back to default)."""
    prompt = get_system_prompt("unknown_mode")
    assert "Rewrite or improve" in prompt
    assert "provided paragraph" in prompt
    assert "Output only the final paragraph: a single paragraph" in prompt
    assert "no heading, title, or commentary before or after it" in prompt


LLM = "writing_assistant.core.callbacks.LLMPrompt"


def _model(mock_llm, reply="text"):
    """Make the patched LLMPrompt answer *reply*; returns the mock that
    receives each prompt."""
    ask = MagicMock(return_value=reply)
    mock_llm.return_value.as_function.return_value = ask
    return ask


@patch(LLM)
def test_new_paragraph_string_result(mock_llm):
    """Test new_paragraph when LLM returns a string result."""
    _model(mock_llm, "  Generated text with whitespace  ")
    assert new_paragraph("Test text", Metadata()) == "Generated text with whitespace"


@patch(LLM)
def test_new_paragraph_non_string_result(mock_llm):
    """A reply that is not text is given as text, which is what
    suggestParagraph declares it emits."""
    non_string_result = {"generated": "text"}
    _model(mock_llm, non_string_result)
    assert new_paragraph("Test text", Metadata()) == str(non_string_result)


@patch(LLM)
def test_new_paragraph_puts_reference_material_before_the_task(mock_llm):
    ask = _model(mock_llm)
    new_paragraph(
        "Test text", Metadata(), reference_material="REFERENCE MATERIAL\n[1] a.md"
    )
    prompt = ask.call_args.args[0]
    assert "REFERENCE MATERIAL\n[1] a.md" in prompt
    assert prompt.index("[1] a.md") < prompt.index("TASK:")
    assert prompt.index("Next paragraph:") < prompt.index("[1] a.md")


@patch(LLM)
def test_new_paragraph_without_reference_material_mentions_none(mock_llm):
    ask = _model(mock_llm)
    new_paragraph("Test text", Metadata())
    prompt = ask.call_args.args[0]
    assert "REFERENCE" not in prompt
    assert "=================================\n\nTASK:" in prompt


@patch(LLM)
def test_new_paragraph_sends_the_editors_settings_and_context(mock_llm):
    ask = _model(mock_llm)
    metadata = Metadata()
    metadata.tone = "friendly"
    metadata.source, metadata.model = "ollama", "some-model"
    new_paragraph(
        "Test text",
        metadata,
        title="A title",
        prev_paragraph="Before.",
        next_paragraph="After.",
        generation_mode="proofread",
    )
    prompt = ask.call_args.args[0]
    for part in (
        "Title: A title",
        "Tone: friendly",
        "Word Limit: 250 words",
        "Previous paragraph:\n\nBefore.",
        "Current paragraph to assist with:\n\nTest text",
        "Next paragraph:\n\nAfter.",
        "TASK: proofread the current paragraph",
    ):
        assert part in prompt
    made = mock_llm.call_args.kwargs
    assert made["system_prompt"] == get_system_prompt("proofread")
    assert (made["source"], made["model"]) == ("ollama", "some-model")
    assert made["multi_turn"] is False


@patch(LLM)
def test_suggest_paragraph_reads_an_item_and_follows_find_references(mock_llm):
    from writing_assistant.core.references import References

    ask = _model(mock_llm, " Better. ")
    item = {
        "text": "Draft.",
        "title": "Heaters",
        "references": References(text="REFERENCE MATERIAL\n[1] a.md"),
    }
    out = list(
        suggest_paragraph(mode="improve", tone="warm", field="text", set_as="new")(
            [item]
        )
    )
    assert out == [item]
    assert item["new"] == "Better."
    prompt = ask.call_args.args[0]
    assert "Title: Heaters" in prompt
    assert "Tone: warm" in prompt
    assert "[1] a.md" in prompt
    assert "Previous paragraph:\n\n\n" in prompt

    # a plain string is the paragraph, with nothing around it
    assert list(suggest_paragraph()(["Only a paragraph."])) == ["Better."]
    assert "assist with:\n\nOnly a paragraph." in ask.call_args.args[0]
    assert mock_llm.call_args.kwargs["system_prompt"] == get_system_prompt("rewrite")


def test_suggest_paragraph_refuses_a_mode_it_has_no_prompt_for():
    with pytest.raises(ValueError, match="mode must be one of"):
        list(suggest_paragraph(mode="summarize")(["x"]))


def test_suggest_paragraph_declares_what_it_is_for_and_what_it_takes():
    assert registry.segment_registry.all["suggestParagraph"] is suggest_paragraph
    signature = catalog.signature_of("suggestParagraph")
    assert signature.declared
    assert signature.category == "model"
    assert signature.title
    params = {p["name"]: p for p in catalog.parameters_of("suggestParagraph")}
    assert params["model"]["configured_by"] == "default_model_name"
    assert params["source"]["configured_by"] == "default_model_source"

    def offered(script):
        return {c.name: c for c in catalog.can_follow(script)}

    after_references = offered(
        'INPUT FROM echo[data="x"] | toDict[field_list="_:text"] '
        '| findReferences[folder="/tmp/none", lookup="search"]'
    )["suggestParagraph"]
    # offered with the field filled in; "possible" because the item has no
    # title or neighbours, which the step does without
    assert after_references.fit == "possible"
    assert after_references.params.get("field") == "text"
    assert "carries on without it" in after_references.note
    assert offered('INPUT FROM echo[data="x"]')["suggestParagraph"].fit == "yes"
