"""Suggestions for one paragraph: the prompts, and the segment that asks.

``suggestParagraph`` is the registered segment; the server reaches it
through :func:`new_paragraph`, so a workflow and the editor ask the model
the same way.
"""

import logging
import threading
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, Literal

from talkpipe.chatterlang import register_segment
from talkpipe.llm.chat import LLMPrompt
from talkpipe.llm.config import check_prompt_model
from talkpipe.pipe import segment
from talkpipe.pipe.category import declare_category
from talkpipe.pipe.check import declare_check
from talkpipe.pipe.signature import (
    IO,
    STR,
    ConfiguredBy,
    Params,
    also_reads,
    declare_io,
    field_io,
)
from talkpipe.util.data_manipulation import assign_property, extract_property

from .definitions import Metadata

logger = logging.getLogger(__name__)

_paragraph_lock = threading.Lock()


# The generation modes with a prompt below. The web UI's buttons and the
# TUI's GENERATION_MODES must name modes from this list; /generate-text
# rejects any other with a 400.
GENERATION_MODES: tuple[str, ...] = ("ideas", "rewrite", "improve", "proofread")


def get_system_prompt(generation_mode: str) -> str:
    """Get system prompt based on generation mode"""
    base_context = """You are an expert writing assistant. Your role is to help improve written content with precision and skill.

CRITICAL: Respond ONLY with the requested output. Do not include explanations, commentary, or meta-text unless specifically asked.

"""

    if generation_mode == "ideas":
        return f"""
        {base_context}
        Analyze the current paragraph and generate 4-6 specific, actionable improvement suggestions.

        Structure your response as a bulleted list covering these areas:
        • CONTENT: Specific information to add, clarify, expand, or reorganize
        • STRUCTURE: How to better organize or sequence the ideas
        • STYLE: Concrete changes to tone, voice, word choice, or sentence variety
        • CLARITY: Ways to make complex ideas more accessible and understandable
        • FLOW: Specific transition improvements and logical connections
        • IMPACT: Methods to make the writing more engaging or persuasive

        Each bullet must be:
        - Specific to the actual content provided
        - Actionable (the writer can immediately implement it)
        - Focused on one clear improvement

        Example format:
        • Add a concrete example after "X concept" to illustrate the point for readers
        • Replace passive voice in sentence 2 with active voice for stronger impact
        • Connect the second and third ideas with a transitional phrase showing causation
        """
    if generation_mode == "rewrite":
        return f"""
        {base_context}
        Completely rewrite the current paragraph to maximize clarity, engagement, and impact.

        Guidelines:
        - Preserve the core message and key facts
        - Feel free to restructure, reorder, or rephrase everything
        - Add relevant details or examples if they strengthen the point
        - Remove redundant or weak content
        - Use stronger, more precise language
        - Ensure smooth logical flow
        - Match the specified tone and style requirements
        - If no draft is provided, create compelling new content that fits the context

        Output only the rewritten paragraph: a single paragraph, with no heading, title, or commentary before or after it.
        """
    if generation_mode == "improve":
        return f"""
        {base_context}
        Enhance the current paragraph while preserving its essential structure and meaning.

        Focus on:
        - Strengthening word choices (replace weak or vague terms)
        - Improving sentence flow and rhythm
        - Adding precision and clarity
        - Enhancing transitions between ideas
        - Correcting any awkward phrasing
        - Ensuring consistency in tone and style
        - Making the writing more engaging without changing the core message

        Keep the original organization and main ideas intact. Make targeted improvements that elevate the quality without fundamental restructuring.

        Output only the improved paragraph: a single paragraph, with no heading, title, or commentary before or after it.
        """
    if generation_mode == "proofread":
        return f"""
        {base_context}
        Proofread the current paragraph for errors and clarity issues.

        Correct ONLY:
        - Grammar errors
        - Spelling mistakes
        - Punctuation errors
        - Basic clarity issues (unclear pronoun references, etc.)
        - Obvious typos

        Do NOT:
        - Change the meaning or structure
        - Add new content or ideas
        - Rewrite for style
        - Make subjective improvements

        Make the minimum changes necessary for correctness. Preserve the author's voice and intent.

        Output only the corrected paragraph itself, with no explanation, heading, or commentary before or after it.
        """
    # Default to rewrite
    return f"""
        {base_context}
        Rewrite or improve the provided paragraph to enhance its effectiveness.

        If a draft is provided: Rewrite it for maximum clarity and impact while preserving key information.
        If no draft is provided: Create compelling new content that fits the context and requirements.

        Focus on clarity, engagement, and strong communication.

        Output only the final paragraph: a single paragraph, with no heading, title, or commentary before or after it.
        """


PROMPT_TEMPLATE = """
DOCUMENT CONTEXT:
Title: {title}
Target Audience: {audience}
Writing Style: {style}
Tone: {tone}
Background Context: {background}
Special Instructions: {directive}
Word Limit: {word_limit} words (approximate)

SURROUNDING CONTEXT:

================================

Previous paragraph:

{previous}

================================

Current paragraph to assist with:

{text}

================================

Next paragraph:

{next}

=================================
{reference_material}
TASK: {mode} the current paragraph using the context and requirements above.
"""

# The editor's defaults (definitions.Metadata), so a step with nothing set
# writes the way a new document does.
_DEFAULTS = Metadata()


def _read(item: Any, path: str | None) -> Any:
    """The value at *path* in *item*, or None when it is not there."""
    if not path or isinstance(item, str):
        return None
    try:
        return extract_property(item, path)
    except Exception:
        return None


def _reference_block(value: Any) -> str:
    """Reference material as prompt text, from what ``findReferences`` set
    (a References, read by its ``text``), a mapping with ``text``, or a
    string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    text = _read(value, "text")
    return text if isinstance(text, str) else ""


def _suggest_io(p: Params) -> IO:
    """A paragraph in, a suggestion out, by the field / set_as protocol.

    With ``field`` set the item is a record, and the title, the paragraphs
    around it and the references are read from it when they are there. With
    it unset the item is the paragraph and there is nothing else to read.
    """
    paragraph = field_io(p, STR, STR)
    if not p["field"] or p["field"] == "_":
        return paragraph
    return also_reads(
        paragraph,
        "title_field",
        "previous_field",
        "next_field",
        "references_field",
        lenient=True,
    )(p)


@register_segment("suggestParagraph")
@declare_category(
    "model",
    title="Suggest a rewrite of a paragraph",
    words="rewrite improve proofread ideas edit writing draft style tone "
    "audience paragraph suggestion",
)
@declare_io(_suggest_io)
@declare_check(check_prompt_model, depends_on=("model", "source"))
@segment()
def suggest_paragraph(
    items: Annotated[Iterable[Any], "Paragraphs, or items that hold one"],
    mode: Annotated[
        Literal["ideas", "rewrite", "improve", "proofread"],
        "What to ask for: a rewrite, a light improvement, a proofread, or "
        "a list of ideas for improving the paragraph (not a replacement "
        "for it)",
    ] = "rewrite",
    style: Annotated[str, "The writing style to aim for"] = _DEFAULTS.writing_style,
    audience: Annotated[str, "Who the text is for"] = _DEFAULTS.target_audience,
    tone: Annotated[str, "The tone to take"] = _DEFAULTS.tone,
    background: Annotated[
        str, "What the model should know about the document"
    ] = _DEFAULTS.background_context,
    directive: Annotated[
        str, "Instructions that apply to every suggestion"
    ] = _DEFAULTS.generation_directive,
    word_limit: Annotated[
        int | None, "The approximate length to keep to, in words"
    ] = _DEFAULTS.word_limit,
    source: Annotated[
        str | None,
        "Where the chat model runs (ollama, openai, anthropic, ...)",
        ConfiguredBy("default_model_source"),
    ] = None,
    model: Annotated[
        str | None, "The chat model", ConfiguredBy("default_model_name")
    ] = None,
    field: Annotated[
        str | None, "The field holding the paragraph; unset, the item is the paragraph"
    ] = None,
    title_field: Annotated[str, "The field holding the document's title"] = "title",
    previous_field: Annotated[
        str, "The field holding the paragraph before this one"
    ] = "previous",
    next_field: Annotated[
        str, "The field holding the paragraph after this one"
    ] = "next",
    references_field: Annotated[
        str, "The field holding reference material, as findReferences sets it"
    ] = "references",
    set_as: Annotated[
        str | None, "Keep the item and store the suggestion under this name"
    ] = None,
) -> Iterator[Any]:
    """Ask a model for a suggestion on each paragraph, the way the writing
    assistant's editor does.

    The paragraph is the item, or the field named by ``field``. The title,
    the paragraphs around it and reference material are read from the item
    when it has them and left empty when it does not, so the step follows
    ``findReferences`` as it stands. Emits the suggestion, or with
    ``set_as`` the item with the suggestion stored on it. ``ideas`` emits a
    list of ideas as text, not a paragraph to put in the document.
    """
    if mode not in GENERATION_MODES:
        raise ValueError(
            f"mode must be one of {', '.join(GENERATION_MODES)}, not {mode!r}"
        )
    ask = LLMPrompt(
        system_prompt=get_system_prompt(mode),
        multi_turn=False,
        source=source,
        model=model,
    ).as_function(single_in=True, single_out=True)
    for item in items:
        text = (
            item
            if not field or field == "_"
            else extract_property(item, field, fail_on_missing=True)
        )
        references = _reference_block(_read(item, references_field))
        prompt = PROMPT_TEMPLATE.format(
            title=_read(item, title_field) or "",
            audience=audience,
            style=style,
            tone=tone,
            background=background,
            directive=directive,
            word_limit=word_limit,
            previous=_read(item, previous_field) or "",
            text=text,
            next=_read(item, next_field) or "",
            reference_material=(
                f"\n{references}\n\n=================================\n"
                if references
                else ""
            ),
            mode=mode,
        )
        logger.debug("suggestParagraph prompt (%s):\n%s", mode, prompt)
        reply = ask(prompt)
        # A non-string reply is passed on untouched (pinned by tests).
        # the declaration says text: a model that answers with anything else
        # is given as text and not passed on as it came
        suggestion = reply.strip() if isinstance(reply, str) else str(reply)
        if set_as:
            assign_property(item, set_as, suggestion)
            yield item
        else:
            yield suggestion


def new_paragraph(
    text: str,
    metadata: Metadata,
    title: str = "",
    prev_paragraph: str = "",
    next_paragraph: str = "",
    generation_mode: str = "rewrite",
    reference_material: str = "",
) -> str:
    """Generate text for one paragraph: the editor's call of
    ``suggestParagraph``, one at a time.

    *reference_material* is a block of passages from the document's
    reference library (``References.text`` from core/references.py), put in
    the prompt ahead of the task; empty when there is none. A mode with no
    prompt of its own is asked for with the rewrite prompt.
    """
    mode = generation_mode if generation_mode in GENERATION_MODES else "rewrite"
    with _paragraph_lock:
        suggest = suggest_paragraph(
            mode=mode,  # type: ignore[arg-type]
            style=metadata.writing_style,
            audience=metadata.target_audience,
            tone=metadata.tone,
            background=metadata.background_context,
            directive=metadata.generation_directive,
            word_limit=metadata.word_limit,
            source=metadata.source,
            model=metadata.model,
            field="text",
        ).as_function(single_in=True, single_out=True)
        result: str = suggest(
            {
                "text": text,
                "title": title,
                "previous": prev_paragraph,
                "next": next_paragraph,
                "references": reference_material,
            }
        )
        return result
