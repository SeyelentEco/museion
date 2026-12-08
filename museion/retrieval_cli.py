"""`python -m museion retrieval-eval`: the cases in evals/retrieval.toml run
against the index, and how many pass, by kind.

Its own file because cli.py had grown past the length this code keeps to.
The cases and their scoring are in retrieval_eval.py; this runs them.

Each case is gathered here, in this process, rather than by running `gather`
and reading what it prints: the passages themselves are needed to say whether
a kept one is a page the case names, and the candidates before reranking to
say whether the answer was ever found at all. A miss in the candidates is a
search problem; a miss after reranking with the answer in the candidates is a
reranking problem, and the two are fixed in different places.
"""

from __future__ import annotations

import sys
import time
from contextlib import closing
from dataclasses import dataclass, field

from museion import retrieval_eval
from museion.retrieval_eval import Case


def add_parser(commands, where, servers) -> None:
    c = commands.add_parser("retrieval-eval", parents=[where, servers],
                            help="check retrieval against evals/retrieval.toml, without the chat model")
    c.add_argument("--mode", choices=["search", "gather"],
                   help="search (keyword only) or gather (with the reranker); default gather if the reranker answers")
    c.add_argument("--limit", type=int, default=8, help="passages searched per question in search mode (default 8)")
    c.add_argument("--rewrite", action="store_true",
                   help="have the chat model write the searches first, as an answer does (needs the chat model)")
    c.add_argument("--kind", choices=retrieval_eval.KINDS, help="run only the cases of this kind")
    c.add_argument("--verbose", action="store_true", help="show the top passages for every case")
    c.set_defaults(run=cmd_retrieval_eval)


@dataclass
class Checked:
    ok: bool
    detail: str
    kept: list = field(default_factory=list)
    # Where the first answering candidate sat before reranking (1-based), 0
    # if no candidate answered, None when the case names no answers.
    in_pool: int | None = None
    pool: int = 0
    secs: float = 0.0
    searches: list[str] = field(default_factory=list)


def cmd_retrieval_eval(args) -> None:
    """Score the passages found for each case in evals/retrieval.toml.
    Exits 1 if any case fails."""
    from museion import cli
    from museion.index import Index
    from museion.llama import Llama

    cases = [c for c in retrieval_eval.cases() if not args.kind or c.kind == args.kind]
    mode = args.mode or ("gather" if not args.no_rerank and Llama(args.reranker).is_up() else "search")
    if args.rewrite and mode != "gather":
        raise ValueError("--rewrite needs the reranker (gather mode)")
    db = cli.db_path(args)
    print(f"\nRetrieval check: {len(cases)} cases against {db}")
    print("Mode: gather (retrieval and reranking)" if mode == "gather"
          else "Mode: search (keyword retrieval only; no reranker)")
    if args.rewrite:
        print("Searches: written by the chat model first, as an answer does")
    print()

    checked: list[tuple[Case, Checked]] = []
    with closing(Index(db)) as index:
        asker = cli.make_asker(args, index, quiet=True) if mode == "gather" else None
        if args.rewrite and not asker.chat.is_up():
            raise ConnectionError(f"no chat model at {args.llama}; --rewrite needs one to write the searches")
        for case in cases:
            if case.needs_rerank and mode != "gather":
                print(f"  SKIP  {case.question}\n        needs a reranker; start one to run this case\n")
                continue
            r = gather_case(case, asker, args.rewrite) if mode == "gather" else search_case(case, index, args.limit)
            checked.append((case, r))
            show(case, r, args.verbose)
    summary(checked, len(cases))
    if any(not r.ok for _, r in checked):
        sys.exit(1)


def gather_case(case: Case, asker, rewrite: bool) -> Checked:
    """One case through the asker, as an answer would gather for it."""
    from museion.ask import Exchange

    pools: list[list] = []
    choose = asker.choose

    # The candidates are only seen inside the asker, on their way to the
    # reranker; watching that one call is how the check sees them without a
    # second search that might not match the first.
    def watched(query, pool, coverage):
        pools.append(list(pool))
        return choose(query, pool, coverage)

    asker.choose = watched
    try:
        t = time.time()
        searches = asker.seed_queries(case.question, [Exchange(q, "") for q in case.history]) if rewrite else []
        if rewrite:
            hits, _ = asker.gather_seeded(case.question, searches, set())
        else:
            hits, _ = asker.gather(case.question)
        secs = time.time() - t
    finally:
        del asker.choose
    pool = pools[-1] if pools else []
    if case.has_answers or case.find_nothing:
        ok, detail = retrieval_eval.score_hits(case, hits)
    else:
        ok, detail = retrieval_eval.score(case, shown(hits))
    return Checked(ok, detail, hits, retrieval_eval.first_answer(case, pool) if case.has_answers else None,
                   len(pool), secs, searches)


def search_case(case: Case, index, limit: int) -> Checked:
    """One case through keyword search alone."""
    t = time.time()
    hits = index.search(case.question, limit)
    secs = time.time() - t
    if case.has_answers or case.find_nothing:
        ok, detail = retrieval_eval.score_hits(case, hits)
    else:
        ok, detail = retrieval_eval.score(case, shown(hits, snippet=True))
    return Checked(ok, detail, hits, retrieval_eval.first_answer(case, hits) if case.has_answers else None,
                   len(hits), secs)


def shown(hits, snippet: bool = False) -> str:
    """What `gather` (or `search`) prints for these passages: the text a case
    written with `expect` was scored against when this check read that
    output, so it is scored against the same text now."""
    if not hits:
        return "Nothing in the library covers that."
    lines = []
    for h in hits:
        if snippet:
            who = f"  -- {h.author}" if h.author else ""
            lines.append(f"{h.doc_title}{who}\n    page {h.page} of {h.book}\n    {' '.join(h.snippet.split())[:150]}")
        else:
            where = f"page {h.page}" if h.page > 0 else h.book
            lines.append(f"{h.doc_title} -- {where}\n    {' '.join(h.body.split())[:220]}")
    return "\n".join(lines)


def show(case: Case, r: Checked, verbose: bool) -> None:
    print(f"  {'PASS' if r.ok else 'FAIL'}  [{case.kind}] {case.question}")
    if r.searches:
        print(f"        searched also: {'; '.join(r.searches)}")
    where = ""
    if r.in_pool is not None:
        where = (f"; the answer was candidate {r.in_pool} of {r.pool}" if r.in_pool
                 else f"; no answer among the {r.pool} candidates")
    print(f"        {r.detail}{where} ({r.secs:.1f}s)")
    if not r.ok or verbose:
        print(f"        ({' '.join(case.why.split())})")
    if verbose:
        for i, h in enumerate(r.kept[:3], start=1):
            print(f"        {i}. {h.doc_title} -- page {h.page}: {' '.join(h.body.split())[:120]}")
    print()


def summary(checked: list[tuple[Case, Checked]], total: int) -> None:
    passed = sum(r.ok for _, r in checked)
    print(f"{passed}/{len(checked)} passed ({total - len(checked)} skipped)")
    kinds: dict[str, list[int]] = {}
    for case, r in checked:
        k = kinds.setdefault(case.kind, [0, 0])
        k[0] += r.ok
        k[1] += 1
    print("By kind: " + ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in kinds.items()))
    named = [r for _, r in checked if r.in_pool is not None]
    if named:
        print(f"Answer among the candidates before reranking: {sum(1 for r in named if r.in_pool)}/{len(named)}")
    print(f"Time: {sum(r.secs for _, r in checked):.0f}s\n")
    failed = [case.question for case, r in checked if not r.ok]
    if failed:
        print("Failed:\n" + "".join(f"  {q}\n" for q in failed))
