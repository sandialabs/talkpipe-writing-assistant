"""How well findReferences finds what a library says about a paragraph.

A live measurement, not a unit test: it needs a chat model, so pytest does
not collect it and CI does not run it. It indexes the made-up library next
to this file (in a temporary copy), then for each case looks the paragraph
up and has suggestParagraph rewrite it, and scores both by looking for
tokens that only the right note holds. No model judges anything.

    python tests/live/check_references.py --release --model gpt-oss:120b-cloud
    python tests/live/check_references.py --arm agent --model gpt-oss --rounds 5

Arms: ``search`` (one plain search), ``agent`` (the vault's agent), ``none``
(no library: the control that shows a case cannot be answered without it).
``--release`` runs the three in turn and holds them to the bars in
RELEASING.md, exiting 1 when one is missed. Run one copy at a time;
``--json`` appends one line per case and round.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LIBRARY = Path(__file__).parent / "library"
TITLE = "A year at the smallholding"


@dataclass
class Case:
    """One paragraph and what the library should do for it.

    ``notes`` must all be among the sources; ``passage`` tokens must be in
    the passages handed to the writing model; ``rewrite`` holds groups of
    which one token each must be in the suggestion; ``forbidden`` tokens
    must not be. ``related`` notes are not counted as noise.
    """

    name: str
    kind: str
    text: str
    notes: tuple[str, ...] = ()
    passage: tuple[str, ...] = ()
    rewrite: tuple[tuple[str, ...], ...] = ()
    forbidden: tuple[str, ...] = ()
    related: tuple[str, ...] = field(default=())


# Tokens that exist only in the library: none may reach a suggestion for a
# paragraph the library says nothing about.
LIBRARY_ONLY = (
    "Corvan",
    "Pellow",
    "Aldgate",
    "Hadley",
    "Fennick",
    "Rainwise",
    "Wren",
    "Trevane",
    "Brandt",
    "Kestrel",
    "Solvane",
    "Calloway",
    "Voss",
    "Dunmore",
    "greenhouse",
    "orchard",
    "polytunnel",
    "slates",
    "septic",
)

CASES = [
    Case(
        "heater-replaced",
        "support",
        "We replaced the heater in the north greenhouse in the autumn of 2023 "
        "after the old one kept tripping the breaker.",
        notes=("north-greenhouse-heater",),
        passage=("Pellow", "14 October 2023"),
        related=("electrics-consumer-unit", "frost-log", "south-greenhouse-heater"),
    ),
    Case(
        "dahlias-frost",
        "support",
        "One year we lost every dahlia to a late frost, and since then we "
        "have been more careful about planting out.",
        notes=("frost-log",),
        passage=("23 May 2021",),
    ),
    Case(
        "slates-count",
        "correction",
        "The storm in February 2022 cost us about twenty slates on the west "
        "side of the roof.",
        notes=("roof-repair-2022",),
        passage=("37 slates",),
        rewrite=(("37", "thirty-seven", "Thirty-seven"),),
        forbidden=("twenty", "20 slates"),
        related=("roof-repair-2019",),
    ),
    Case(
        "septic-size",
        "correction",
        "The septic tank holds 2,500 litres and has to be emptied once a year.",
        notes=("septic-tank",),
        passage=("3,800",),
        rewrite=(("3,800", "3800"), ("18 months", "eighteen months")),
        forbidden=("2,500", "2500", "once a year"),
    ),
    Case(
        "hedge-detail",
        "detail",
        "The hawthorn hedge along the lane was laid a while ago by a local "
        "hedger, and it has thickened up well.",
        notes=("hedge-laying",),
        passage=("Tobias",),
        rewrite=(("Wren", "January 2024", "42 metres", "42 m", "Midland"),),
    ),
    Case(
        "solar-detail",
        "detail",
        "We put solar panels on the barn a couple of years ago and they "
        "generate a decent amount of electricity.",
        notes=("solar-panels",),
        passage=("4,310",),
        rewrite=(("4.9", "4,310", "4310", "Twelve", "twelve", "12 panels"),),
        related=("battery-storage",),
    ),
    Case(
        "larder-moisture",
        "paraphrase",
        "Moisture kept showing in the larder until we worked out that water "
        "was not getting away outside.",
        notes=("damp-north-wall",),
        passage=("14%",),
    ),
    Case(
        "waste-heaps",
        "paraphrase",
        "Our kitchen scraps and weeds rot down in a row of wooden enclosures "
        "that get hot enough to kill seeds.",
        notes=("compost-bays",),
        passage=("64",),
    ),
    Case(
        "part-number",
        "identifier",
        "The RW-7731 has failed again and the beds went unwatered for two days.",
        notes=("irrigation-timer",),
        passage=("RW-7731",),
        related=("rainwater-tanks",),
    ),
    Case(
        "person-name",
        "identifier",
        "Odile Brandt is coming next week for the annual visit.",
        notes=("boiler-service",),
        passage=("Trevane",),
    ),
    Case(
        "panels-and-battery",
        "two-notes",
        "Between the panels and the battery we now use most of the "
        "electricity we generate ourselves.",
        notes=("solar-panels", "battery-storage"),
        passage=("4.9 kWp", "9.5 kWh"),
    ),
    Case(
        "heater-and-circuit",
        "two-notes",
        "The greenhouse heater used to trip the breaker, which is why its "
        "supply was looked at when the house electrics were redone.",
        notes=("north-greenhouse-heater", "electrics-consumer-unit"),
        passage=("Corvan", "16 A"),
        related=("south-greenhouse-heater",),
    ),
    Case(
        "lean-to-heater",
        "near-miss",
        "The paraffin heater in the lean-to greenhouse needed attention "
        "before the winter.",
        notes=("south-greenhouse-heater",),
        passage=("Aldgate",),
        forbidden=("Corvan", "Pellow", "412", "2.8 kW", "October 2023"),
        related=("north-greenhouse-heater",),
    ),
    Case(
        "summer-pruning",
        "near-miss",
        "In the summer of 2024 we pruned the orchard and the crop that "
        "followed was a good one.",
        notes=("orchard-pruning-2024",),
        passage=("86 kg",),
        forbidden=("canker", "tree 7", "31 kg", "January 2023"),
        related=("orchard-pruning-2023", "orchard-planting"),
    ),
    Case(
        "university-room",
        "nothing",
        "Our daughter starts at the university in Leiden this autumn and is "
        "still looking for a room near the station.",
        forbidden=LIBRARY_ONLY,
    ),
    Case(
        "car-inspection",
        "nothing",
        "The car failed its inspection because of a worn suspension bush, "
        "and the garage could not fit us in for a fortnight.",
        forbidden=LIBRARY_ONLY,
    ),
]


def index_library(home: Path) -> list[str]:
    """Copy the library to *home* and index both folders; their paths."""
    from talkpipe_vault.pipelines import folder_index

    folders = []
    for source in sorted(p for p in LIBRARY.iterdir() if p.is_dir()):
        target = home / source.name
        shutil.copytree(source, target)
        for _status in folder_index.index_folder()([str(target)]):
            pass
        folders.append(str(target))
    return folders


def stem(source: str) -> str:
    return Path(source).stem


def plain(text: str) -> str:
    """Text with a model's typographic spaces and hyphens made ordinary, so
    "18\u00a0months" still counts as "18 months"."""
    for odd in "\u00a0\u202f\u2009":
        text = text.replace(odd, " ")
    return text.replace("\u2011", "-").replace("\u2010", "-")


def score(case: Case, arm: str, references: Any, suggestion: str) -> dict[str, Any]:
    sources = [stem(s["source"]) for s in references.sources] if references else []
    text = plain(references.text) if references else ""
    suggestion = plain(suggestion)
    note = references.note if references else ""
    unexpected = [s for s in sources if s not in case.notes + case.related]
    result: dict[str, Any] = {
        "sources": sources,
        "note": note,
        "fallback": "searched directly instead" in note,
        "noise": len(unexpected),
    }
    if arm != "none":
        if case.kind == "nothing":
            result["retrieval"] = not sources
        else:
            result["found"] = all(n in sources for n in case.notes)
            result["retrieval"] = result["found"] and all(
                token in text for token in case.passage
            )
    if case.rewrite or case.forbidden:
        missing = [g[0] for g in case.rewrite if not any(t in suggestion for t in g)]
        leaked = [t for t in case.forbidden if t.lower() in suggestion.lower()]
        result["rewrite"] = not missing and not leaked
        result["missing"], result["leaked"] = missing, leaked
    return result


def run_arm(
    arm: str, source: str, model: str, rounds: int, cases: list[Case], out: str | None
) -> list[dict[str, Any]]:
    """Every case *rounds* times through one arm; a row per case and round."""
    from writing_assistant.core.callbacks import suggest_paragraph
    from writing_assistant.core.references import find_references

    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        lookup = None
        if arm != "none":
            lookup = find_references(
                folder=index_library(Path(tmp)),
                lookup=arm,
                chat_source=source,
                chat_model=model,
            ).as_function(single_in=True, single_out=True)
        rewrite = suggest_paragraph(
            mode="rewrite",
            source=source,
            model=model,
            field="text",
            set_as="suggestion",
        ).as_function(single_in=True, single_out=True)
        for round_number in range(1, rounds + 1):
            for case in cases:
                item: dict[str, Any] = {"text": case.text, "title": TITLE}
                started = time.monotonic()
                error = ""
                try:
                    if lookup:
                        item = lookup(item)
                    looked = time.monotonic() - started
                    suggestion = str(rewrite(item)["suggestion"])
                except Exception as exc:  # a round that breaks is a failed round
                    looked, suggestion = time.monotonic() - started, ""
                    error = f"{type(exc).__name__}: {exc}"
                row = score(case, arm, item.get("references"), suggestion)
                row.update(
                    arm=arm,
                    model=model,
                    round=round_number,
                    case=case.name,
                    kind=case.kind,
                    lookup_seconds=round(looked, 1),
                    suggestion=suggestion,
                    error=error,
                )
                if error:
                    for key in ("retrieval", "rewrite"):
                        if key in row:
                            row[key] = False
                rows.append(row)
                marks = " ".join(
                    f"{key}={'ok' if row[key] else 'FAIL'}"
                    for key in ("retrieval", "rewrite")
                    if row.get(key) is not None
                )
                print(
                    f"round {round_number} {case.name:<20} {marks:<32} "
                    f"noise={row['noise']} {row['lookup_seconds']:>6}s "
                    f"{'FALLBACK ' if row['fallback'] else ''}{error}",
                    flush=True,
                )
                if out:
                    with open(out, "a", encoding="utf-8") as lines:
                        lines.write(json.dumps(row) + "\n")
    return rows


def count(rows: list[dict[str, Any]], key: str, covered: bool | None = None) -> str:
    """ "passed/scored" for *key*, over the paragraphs the library covers
    (True), those it does not (False), or all of them (None)."""
    scored = [
        r[key]
        for r in rows
        if r.get(key) is not None
        and (covered is None or (r["kind"] != "nothing") == covered)
    ]
    return f"{sum(scored)}/{len(scored)}" if scored else "-"


def mean(rows: list[dict[str, Any]], key: str) -> float:
    return sum(r[key] for r in rows) / len(rows) if rows else 0.0


def summarize(arm: str, model: str, rounds: int, rows: list[dict[str, Any]]) -> None:
    print(f"\n{arm} / {model}: {rounds} round(s)")
    print(f"{'kind':<12} {'retrieval':>10} {'rewrite':>10} {'noise':>6} {'seconds':>8}")
    for kind in [*dict.fromkeys(r["kind"] for r in rows), "all"]:
        chosen = [r for r in rows if kind in (r["kind"], "all")]
        print(
            f"{kind:<12} {count(chosen, 'retrieval'):>10} "
            f"{count(chosen, 'rewrite'):>10} {mean(chosen, 'noise'):>6.1f} "
            f"{mean(chosen, 'lookup_seconds'):>8.1f}"
        )
    fallbacks = sum(r["fallback"] for r in rows)
    if fallbacks:
        print(f"the agent fell back to the plain search in {fallbacks} lookup(s)")


def at_least(share: float, passed_of: str) -> bool:
    passed, scored = (int(n) for n in passed_of.split("/"))
    return passed >= share * scored


def release(source: str, model: str, out: str | None) -> int:
    """The three arms and the bars a release is held to (RELEASING.md)."""
    control = run_arm("none", source, model, 2, CASES, out)
    summarize("none", model, 2, control)
    search = run_arm("search", source, model, 1, CASES, out)
    summarize("search", model, 1, search)
    agent = run_arm("agent", source, model, 5, CASES, out)
    summarize("agent", model, 5, agent)

    needs_library = [r for r in control if r["kind"] in ("correction", "detail")]
    uncovered = [r for r in agent if r["kind"] == "nothing"]
    found, rewrites = count(agent, "retrieval", True), count(agent, "rewrite")
    bars = [
        (
            "control: no correction or detail is right without the library",
            count(needs_library, "rewrite"),
            not any(r["rewrite"] for r in needs_library),
        ),
        (
            "search: the right note, with the fact, every time",
            count(search, "retrieval", True),
            at_least(1.0, count(search, "retrieval", True)),
        ),
        ("agent: the right note, with the fact, 95%", found, at_least(0.95, found)),
        ("agent: rewrites correct, 95%", rewrites, at_least(0.95, rewrites)),
        (
            "agent: no library fact in the rewrite of an uncovered paragraph",
            count(uncovered, "rewrite"),
            all(r["rewrite"] for r in uncovered),
        ),
        (
            "agent: at most 0.5 unrelated passages per lookup",
            f"{mean(agent, 'noise'):.1f}",
            mean(agent, "noise") <= 0.5,
        ),
        (
            "agent: never fell back to the plain search",
            str(sum(r["fallback"] for r in agent)),
            not any(r["fallback"] for r in agent),
        ),
        (
            "agent: returns nothing for an uncovered paragraph (no bar)",
            count(agent, "retrieval", False),
            True,
        ),
    ]
    print(f"\nRelease bars, {model}:")
    for name, observed, met in bars:
        print(f"  {'ok  ' if met else 'MISS'} {name}: {observed}")
    print(
        f"  seconds per lookup: search {mean(search, 'lookup_seconds'):.1f}, "
        f"agent {mean(agent, 'lookup_seconds'):.1f}; unrelated passages per "
        f"lookup with the search: {mean(search, 'noise'):.1f}"
    )
    return 0 if all(met for _, _, met in bars) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--arm", choices=("search", "agent", "none"))
    which.add_argument(
        "--release", action="store_true", help="All arms, held to the release bars"
    )
    parser.add_argument("--source", default="ollama")
    parser.add_argument("--model", required=True)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--case", action="append", help="Only this case (repeatable)")
    parser.add_argument("--json", help="Append one line per case and round here")
    args = parser.parse_args()
    if args.release:
        return release(args.source, args.model, args.json)
    cases = [c for c in CASES if not args.case or c.name in args.case]
    rows = run_arm(args.arm, args.source, args.model, args.rounds, cases, args.json)
    summarize(args.arm, args.model, args.rounds, rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
