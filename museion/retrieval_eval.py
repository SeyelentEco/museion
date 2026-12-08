"""The retrieval check: the cases in evals/retrieval.toml and how each is
scored. The command is `python -m museion retrieval-eval` (retrieval_cli.py);
this file holds the cases and the scoring, so they can be tested without an
index.

A case written with `expect` is scored as a person reading what `gather`
prints would judge it: it passes when the passages shown contain one of its
words, or, for a question the library cannot answer, when nothing is shown at
all.

A case that names the pages answering it (`pages`, `contains`) is scored on
the passages themselves instead (`answers`): naming the topic is not enough,
the passage kept has to be one that answers. Those cases were written to
find where keyword search fails, and the same check says, for the candidates
before reranking, whether an answering page was found at all (`first_answer`).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CASES_PATH = Path(__file__).resolve().parent.parent / "evals" / "retrieval.toml"

# What search and gather print when nothing matches (cli.py).
NOTHING = ("nothing in the library matches", "nothing in the library covers")

KINDS = ("original", "paraphrase", "vague", "exact", "follow_up", "refuse")


@dataclass
class Case:
    question: str
    why: str
    expect: list[str] = field(default_factory=list)
    needs_rerank: bool = False
    find_nothing: bool = False
    kind: str = "original"
    # Earlier questions in the conversation, oldest first, for a follow-up.
    history: list[str] = field(default_factory=list)
    # The pages that answer it: "<document title>:<page>" or "...:<first>-<last>".
    pages: list[str] = field(default_factory=list)
    # Words a passage that answers it holds.
    contains: list[str] = field(default_factory=list)

    @property
    def has_answers(self) -> bool:
        return bool(self.pages or self.contains)


def cases(path: Path = CASES_PATH) -> list[Case]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    out = []
    for i, c in enumerate(data.get("case", []), start=1):
        try:
            case = Case(**c)
        except TypeError as e:
            raise ValueError(f"{path.name}, case {i}: {e}") from None
        if not case.find_nothing and not case.expect and not case.has_answers:
            raise ValueError(f"{path.name}, case {i}: give expect, pages or contains, or find_nothing = true")
        if case.kind not in KINDS:
            raise ValueError(f"{path.name}, case {i}: kind {case.kind!r} is not one of {', '.join(KINDS)}")
        for p in case.pages:
            page_range(p)  # raises on a malformed entry
        out.append(case)
    return out


def page_range(entry: str) -> tuple[str, int, int]:
    """"Title:12" or "Title:12-15" as (title in lower case, first, last)."""
    title, sep, pages = entry.rpartition(":")
    first, _, last = pages.partition("-")
    if not sep or not title.strip() or not first.strip().isdigit() or (last and not last.strip().isdigit()):
        raise ValueError(f"page {entry!r}: write it as '<document title>:<page>' or '...:<first>-<last>'")
    return title.strip().lower(), int(first), int(last or first)


def answers(case: Case, title: str, page: int, body: str) -> bool:
    """Whether a passage is one the case names as answering it."""
    t = title.strip().lower()
    for entry in case.pages:
        want, first, last = page_range(entry)
        if t == want and first <= page <= last:
            return True
    text = body.lower()
    return any(w.lower() in text for w in case.contains)


def first_answer(case: Case, hits) -> int:
    """The position (1-based) of the first passage in `hits` that answers the
    case, or 0 if none does. `hits` are index.Hit."""
    for i, h in enumerate(hits, start=1):
        if answers(case, h.doc_title, h.page, h.body):
            return i
    return 0


def score(case: Case, output: str) -> tuple[bool, str]:
    """Whether the output passes the case, and a few words on why."""
    text = output.lower()
    found_nothing = any(n in text for n in NOTHING)
    if case.find_nothing:
        return (True, "correctly found nothing") if found_nothing else \
            (False, "returned passages for a topic the library does not cover")
    if found_nothing:
        return False, "found nothing"
    hit = [w for w in case.expect if w.lower() in text]
    return bool(hit), f"matched {len(hit)}/{len(case.expect)}: {', '.join(hit) or 'none'}"


def score_hits(case: Case, hits) -> tuple[bool, str]:
    """Score the passages kept for a case that names its answers (or must
    find nothing): passes when one of them answers it."""
    if case.find_nothing:
        return (True, "correctly found nothing") if not hits else \
            (False, f"returned {len(hits)} passages for a topic the library does not cover")
    if not hits:
        return False, "found nothing"
    at = first_answer(case, hits)
    return (True, f"answered by passage {at} of {len(hits)}") if at else \
        (False, f"none of the {len(hits)} passages kept answers it")
