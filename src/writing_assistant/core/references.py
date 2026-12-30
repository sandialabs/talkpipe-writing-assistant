"""The reference library: a folder of the writer's own documents that
suggestions can draw on.

A library is one folder or several, searched together. Each folder is a
talkpipe-vault *folder-mode* vault. ``indexFolder`` builds
and updates its index (kept in ``<folder>/.tpvault``, the same index
vault-server and vault-tui use), and a suggestion is preceded by a lookup
of what the library says about the paragraph, in one of two ways:

- ``search`` — one plain ``vaultSearch``; no agent, works with any model;
- ``agent`` — ``vaultAgentSearch``: an agent runs several searches, reads
  documents, and keeps what a judge finds relevant. It needs a chat model
  that can call tools; when the agent cannot be started or fails, the
  lookup falls back to the plain search and says so.

``off`` means no reference library. A lookup never fails a suggestion:
whatever goes wrong becomes a note beside a suggestion made without
references.

Two segments are registered for use in other pipelines: ``findReferences``
(paragraph item in, :class:`References` set on it) and ``formatReferences``
(search hits in, :class:`References` out). Each declares what it is for and
what it takes and emits, which is how talkpipe's type check and the
ChatterLang Composer place it.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any

from talkpipe.chatterlang import register_segment
from talkpipe.pipe import field_segment, segment
from talkpipe.pipe.basic import fillTemplate
from talkpipe.pipe.category import declare_category
from talkpipe.pipe.check import CheckFailed, declare_check
from talkpipe.pipe.signature import (
    INPUT,
    IO,
    STR,
    Assigns,
    ConfiguredBy,
    FieldRole,
    FieldSpec,
    ListOf,
    MapOf,
    Params,
    PathStr,
    Record,
    Requires,
    With,
    declare_io,
    field_io,
    from_annotation,
    union,
)
from talkpipe.search.abstract import SearchResult
from talkpipe_vault.pipelines import folder_index
from talkpipe_vault.pipelines.agent_search import AgentVaultSearch
from talkpipe_vault.pipelines.config import CHAT_MODEL, CHAT_SOURCE
from talkpipe_vault.pipelines.vault_search import VaultSearch

logger = logging.getLogger(__name__)

# How a document uses its reference library. The web UI's and the TUI's
# choices must name values from this list; /generate-text rejects any other.
REFERENCE_LOOKUPS: tuple[str, ...] = ("off", "search", "agent")

# The generation modes that consult the library. Proofreading must not add
# content, so it never does.
REFERENCE_MODES: tuple[str, ...] = ("ideas", "rewrite", "improve")

# Passages handed to the writing model, and how much of each.
DEFAULT_LIMIT = 5
PASSAGE_CHARS = 1500
SNIPPET_CHARS = 300
# Agent turns per lookup: a ceiling, the agent stops when it has enough.
DEFAULT_MAX_ITERATIONS = 4

# The vault's agent and judge work against a question; a paragraph is not
# one, so the lookup asks this about it. The question is also what the
# library is searched with, so it stays short: every word that is not the
# paragraph pulls the search away from it. The document's title is left
# out for both reasons. Named in the question, a judge sometimes took it for
# the subject and kept notes about the document's topic for a paragraph the
# library says nothing about.
QUESTION_TEMPLATE = """What in these notes supports, corrects, or adds concrete detail to this paragraph?

{text}"""

REFERENCE_SYSTEM_PROMPT = """You gather passages from a writer's personal reference library that bear on a paragraph the writer is working on. You do not rewrite the paragraph or comment on it; you direct the searches that the writing help will be built from.

Every search returns its results already judged: the relevant ones are kept as findings, the rest are ignored, and the reply tells you what each kept finding contributes. Your job is to decide what to search for.
1. Search with vector_search (natural-language, conceptual queries) and keyword_search (exact terms, names, identifiers; terms are ANDed, use OR for alternatives and double quotes for phrases). Search for the paragraph's subject, its specific claims, and the names, dates and figures in it.
2. Each search takes looking_for: say in one phrase what this search should find that is still missing - a fact, a date, a name, a figure, a passage that contradicts the paragraph. For the first search, leave it empty.
3. Do not repeat a query you already ran. If a search kept nothing, search with different terms.
4. Stop by calling enough_information as soon as the kept findings cover what the library has to say about the paragraph, saying in one short phrase what they cover. If nothing at all has been kept after searching with different terms, the library does not cover the paragraph: reply with the single word done instead. You have a limited number of turns, and every tool reply says how many are left; when it says the next turn is your last, call enough_information at once.
Use extract_keywords when you want a keyword query built for you. Use read_document when a kept finding suggests its document holds more that matters.
After calling enough_information, or once you are told to stop, reply with the single word: done."""

REFERENCE_HEADER = """REFERENCE MATERIAL (passages from the writer's own reference library):

Use this material for facts and specifics where it bears on the current paragraph. Where it disagrees with the paragraph, trust the material. Do not invent support it does not give, and ignore passages that are not relevant. When the task is to produce a paragraph, do not put source names or citation markers in it; when the task is to list suggestions, name the source a suggestion draws on."""

NOTHING_FOUND = "Nothing relevant was found in the reference library."


@dataclass
class References:
    """What a lookup found: ``text`` is the block added to the generation
    prompt ("" when nothing was found), ``sources`` what the interfaces list
    under the suggestion (title, source, snippet), ``note`` a sentence for
    the writer when the lookup did not go as asked."""

    text: str = ""
    sources: list[dict[str, str]] = field(default_factory=list)
    note: str = ""


# ---------------------------------------------------------------------------
# What the segments declare to talkpipe. Nothing here runs with a pipeline.

# References is a dataclass, which talkpipe cannot describe from an
# annotation, so its fields are listed.
REFERENCES = Record(
    fields={
        "text": FieldSpec(
            STR,
            FieldRole.CONTENT,
            primary=True,
            description="The passages as a block for a prompt, or empty",
        ),
        "sources": FieldSpec(
            ListOf(MapOf(STR)),
            FieldRole.METADATA,
            description="Title, source and snippet of each passage",
        ),
        "note": FieldSpec(
            STR, FieldRole.METADATA, description="Why nothing was found, or empty"
        ),
    },
    open=False,
    extensible=False,
    name="References",
    py=References,
)

_HITS = ListOf(from_annotation(SearchResult))
# vaultSearch emits the hits; vaultAgentSearch an outcome that holds them
_HITS_OR_OUTCOME = union(
    _HITS,
    Record(
        fields={"results": FieldSpec(_HITS, FieldRole.CONTENT, primary=True)},
        open=True,
    ),
)


def _format_references_io(p: Params) -> IO:
    return field_io(p, _HITS_OR_OUTCOME, REFERENCES)


def _find_references_io(p: Params) -> IO:
    """A paragraph item in; the same item out with the References on it."""
    reads = (Requires(STR, path="text"),)
    name = p["set_as"]
    if not isinstance(name, str) or not name:
        return IO((*reads, Assigns("references", "set_as")), INPUT)
    return IO((*reads, Assigns(name, "set_as")), With(INPUT, name, REFERENCES))


def _check_library(params: Any) -> str:
    """Whether every folder of the library is there and indexed."""
    named = params["folder"]
    folders = [named] if isinstance(named, str) else list(named or [])
    if not folders:
        raise CheckFailed("no reference library folder is named")
    for folder in folders:
        if not os.path.isdir(os.path.expanduser(folder)):
            raise CheckFailed(f"{folder} does not exist. Check the path.")
        if folder_index.find_index_path(folder) is None:
            raise CheckFailed(
                f"{folder} has not been indexed yet. Run indexFolder on it first."
            )
    return f"{', '.join(folders)} can be searched"


@register_segment("formatReferences")
@declare_category(
    "search",
    title="Turn search hits into references",
    words="format cite sources passages library notes prompt",
)
@declare_io(_format_references_io)
@field_segment()
def format_references(
    hits: Annotated[
        Any,
        "Search hits: a list of SearchResult (vaultSearch) or an outcome "
        "with them in .results (vaultAgentSearch)",
    ],
    max_chars: Annotated[int, "Characters of each passage to keep"] = PASSAGE_CHARS,
) -> References:
    """Turn a reference library's search hits into a prompt block and sources.

    Expects the result of ``vaultSearch`` (a list of SearchResult) or of
    ``vaultAgentSearch`` (an outcome whose ``results`` are the kept chunks).
    Emits a References: the numbered passages as text for a prompt, and one
    source (title, source, snippet) per passage. No hits give an empty
    References with a note saying nothing was found.
    """
    results = getattr(hits, "results", hits) or []
    passages: list[str] = []
    sources: list[dict[str, str]] = []
    for result in results:
        document = dict(getattr(result, "document", None) or {})
        content = str(document.get("content") or "").strip()
        if not content:
            continue
        source = str(document.get("source") or document.get("path") or "")
        title = str(document.get("title") or os.path.basename(source) or "untitled")
        passages.append(f"[{len(passages) + 1}] {title}\n{content[:max_chars]}")
        sources.append(
            {"title": title, "source": source, "snippet": content[:SNIPPET_CHARS]}
        )
    if not passages:
        return References(note=NOTHING_FOUND)
    return References(
        text=REFERENCE_HEADER + "\n\n" + "\n\n".join(passages), sources=sources
    )


def split_folders(text: str) -> list[str]:
    """The folders a library setting names: one per line, blanks and
    repeats dropped. This is how the interfaces store a document's library
    (``reference_folder``) and send it to /generate-text."""
    folders = (line.strip() for line in text.splitlines())
    return list(dict.fromkeys(folder for folder in folders if folder))


def folder_name(folder: str) -> str:
    """What a folder is called in a note that has to tell folders apart."""
    return os.path.basename(folder.rstrip("/\\")) or folder


def library_problem(folder: str) -> str:
    """Why *folder* cannot be searched yet, as a sentence; "" when it can."""
    if not os.path.isdir(os.path.expanduser(folder)):
        return "The reference library folder does not exist on the server."
    if folder_index.find_index_path(folder) is None:
        return (
            "The reference library has not been indexed yet. Open Settings → "
            "Writing Settings and choose Index Folders."
        )
    return ""


def _lookup(
    item: dict[str, Any],
    folder: str | list[str],
    lookup: str,
    chat_source: str | None,
    chat_model: str | None,
    limit: int,
    max_iterations: int,
) -> References:
    """One lookup, falling back from the agent to the plain search.

    Of several folders (a list), those that cannot be searched are left out
    and named in the note; the rest are searched together.
    """
    if isinstance(folder, str):
        problem = library_problem(folder)
        if problem:
            return References(note=problem)
        skipped = ""
    else:
        problems = {path: library_problem(path) for path in folder}
        skipped = " ".join(
            f"{folder_name(path)}: {problem}"
            for path, problem in problems.items()
            if problem
        )
        folder = [path for path, problem in problems.items() if not problem]
        if not folder:
            return References(note=skipped)
    question = fillTemplate(template=QUESTION_TEMPLATE, set_as="reference_question")
    formatter = format_references(field="reference_hits", set_as="references")
    work = {**item, "text": item.get("text", "")}
    fallback = ""
    if lookup == "agent":
        try:
            pipeline = (
                question
                | AgentVaultSearch(
                    vault_path=folder,
                    field="reference_question",
                    set_as="reference_hits",
                    chat_source=chat_source or None,
                    chat_model=chat_model or None,
                    system_prompt=REFERENCE_SYSTEM_PROMPT,
                    max_chunks=limit,
                    max_iterations=max_iterations,
                    first_search=True,
                    progress=logger.info,
                )
                | formatter
            ).as_function(single_in=True, single_out=True)
            found = pipeline(dict(work))
            outcome = found["reference_hits"]
            if not outcome.error or outcome.results:
                references: References = found["references"]
                references.note = " ".join(
                    part for part in (skipped, references.note) if part
                )
                return references
            logger.warning("Reference agent failed: %s", outcome.error)
        except Exception:
            logger.warning("Reference agent could not run", exc_info=True)
        fallback = (
            "The agent could not research the reference library with this AI "
            "source and model (it needs a model that can call tools), so the "
            "library was searched directly instead."
        )
    try:
        pipeline = (
            question
            | VaultSearch(
                vault_path=folder,
                field="reference_question",
                set_as="reference_hits",
                limit=limit,
                keyword_fallback=True,
            )
            | formatter
        ).as_function(single_in=True, single_out=True)
        searched: References = pipeline(dict(work))["references"]
    except Exception:
        logger.warning("Reference library search failed", exc_info=True)
        return References(
            note="The reference library could not be searched; the suggestion "
            "was made without it. Details are in the server log."
        )
    searched.note = " ".join(
        part for part in (skipped, fallback, searched.note) if part
    )
    return searched


@register_segment("findReferences")
@declare_category(
    "search",
    title="Find references for a paragraph",
    words="reference library notes sources cite passages background research",
)
@declare_io(_find_references_io)
@declare_check(_check_library, depends_on=("folder",))
@segment()
def find_references(
    items: Annotated[
        Iterable[dict[str, Any]],
        "Paragraph items: dicts with the paragraph in 'text'",
    ],
    folder: Annotated[
        PathStr | list[PathStr],
        "The reference library: a folder with a folder-mode index, or a list "
        "of them to search together",
    ],
    lookup: Annotated[
        str, "'agent' (an agent researches the library) or 'search' (one search)"
    ] = "agent",
    chat_source: Annotated[
        str | None,
        "Source of the agent's model; None uses the configured one",
        ConfiguredBy("default_model_source", CHAT_SOURCE),
    ] = None,
    chat_model: Annotated[
        str | None,
        "The agent's model; None uses the configured one",
        ConfiguredBy("default_model_name", CHAT_MODEL),
    ] = None,
    set_as: Annotated[str, "Field the References are set on"] = "references",
    limit: Annotated[int, "Most passages to keep"] = DEFAULT_LIMIT,
    max_iterations: Annotated[
        int, "Cap on agent turns per paragraph"
    ] = DEFAULT_MAX_ITERATIONS,
) -> Iterator[dict[str, Any]]:
    """Find what a reference library says about each paragraph.

    Expects dict items holding a paragraph in ``text``. The library is a folder indexed by ``indexFolder``, or a
    list of such folders, searched together. With
    lookup "agent" the vault's agent searches it iteratively
    (``vaultAgentSearch``); with "search", or when the agent cannot run, one
    ``vaultSearch`` is made.

    Emits each item with a References set on it: the passages as a prompt
    block (``text``), their ``sources``, and a ``note`` when nothing was
    found, a folder is not indexed (of a list, the others are still
    searched), or the agent fell back to the search.
    It never raises for a library problem.
    """
    if lookup not in ("agent", "search"):
        raise ValueError(f"lookup must be 'agent' or 'search', not {lookup!r}")
    for item in items:
        item[set_as] = _lookup(
            item, folder, lookup, chat_source, chat_model, limit, max_iterations
        )
        yield item


# --------------------------------------------------------------------------
# Indexing a library in the background, and reporting on it

_indexing: dict[str, threading.Thread] = {}
_index_errors: dict[str, str] = {}
_indexing_lock = threading.Lock()


def _index(folder: str) -> None:
    try:
        for _status in folder_index.index_folder()([folder]):
            pass
    except Exception as exc:
        logger.exception("Indexing the reference library %s failed", folder)
        _index_errors[folder] = str(exc) or repr(exc)


def start_indexing(folder: str) -> threading.Thread:
    """Index *folder* (or bring its index up to date) in a background thread.

    Only new and changed files are processed. A folder already being indexed
    by this process is left to finish; the running thread is returned.
    """
    with _indexing_lock:
        thread = _indexing.get(folder)
        if thread is None or not thread.is_alive():
            _index_errors.pop(folder, None)
            thread = threading.Thread(target=_index, args=(folder,), daemon=True)
            _indexing[folder] = thread
            thread.start()
        return thread


def library_status(folder: str) -> dict[str, Any]:
    """Where *folder* stands as a reference library, for the interfaces.

    ``state`` is "missing" (no such folder), "not_indexed", "indexing",
    "partial" (an index that stopped before every file had vectors),
    "error" or "ready"; ``message`` says the same in a sentence.
    """
    status: dict[str, Any] = {"path": folder, "files_total": 0, "files_embedded": 0}
    if not os.path.isdir(os.path.expanduser(folder)):
        return {
            **status,
            "state": "missing",
            "message": "This folder does not exist on the server.",
        }
    with _indexing_lock:
        thread = _indexing.get(folder)
        running = thread is not None and thread.is_alive()
    index_path = folder_index.find_index_path(folder)
    index = folder_index.read_index_status(index_path) if index_path else {}
    total = int(index.get("files_total") or 0)
    embedded = int(index.get("files_embedded") or 0)
    status.update(files_total=total, files_embedded=embedded)
    error = _index_errors.get(folder) or str(index.get("vector_error") or "")
    if running:
        progress = f" {embedded} of {total} files so far." if total else ""
        return {**status, "state": "indexing", "message": f"Indexing…{progress}"}
    if error:
        logger.warning("Reference library %s: %s", folder, error)
        return {
            **status,
            "state": "error",
            "message": "Indexing failed; details are in the server log. "
            "Choose Index Folders to try again.",
        }
    if index_path is None:
        return {
            **status,
            "state": "not_indexed",
            "message": "Not indexed yet. Choose Index Folders to make it searchable.",
        }
    if embedded < total:
        return {
            **status,
            "state": "partial",
            "message": f"{embedded} of {total} files indexed. Choose Index "
            "Folders to finish.",
        }
    return {
        **status,
        "state": "ready",
        "message": f"Ready: {total} file{'' if total == 1 else 's'} indexed. "
        "Choose Index Folders again after adding or changing files.",
    }
