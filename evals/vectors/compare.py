"""Keyword vs vector vs hybrid retrieval on evals/retrieval.toml: the
experiment behind "Would vector search help?" in docs/retrieval.md.

usage: python -I -X utf8 compare.py --repo <Museion folder> --db <index.db>
              [--vec <vectors.db> --emb-port 8084 --kind qwen]
              [--rerank-port 8081] [--rewrites <cache.json>] [--chat-port 8080]
              [--vec-k 40 --vec-k-seed 20] [--configs kw,vec,hyb] [--out results.json]

The vectors come from embed_pages.py. --rewrites caches the chat model's
searches for each case (written on the first run, when --chat-port names a
running chat model), so every configuration sees the same ones.

Pools are built as Asker.gather_seeded builds them (question 40, each rewrite
20, dedup by page) and judged as Asker.choose judges them (rerank against the
question and its rewrites, min score, keep 8, contents pages last)."""
from __future__ import annotations

import argparse
import array
import json
import math
import sqlite3
import sys
import time
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--repo", required=True)
ap.add_argument("--db", required=True)
ap.add_argument("--vec")
ap.add_argument("--emb-port", type=int, default=8084)
ap.add_argument("--kind", default="qwen")
ap.add_argument("--rerank-port", type=int, default=8081)
ap.add_argument("--chat-port", type=int, default=0)
ap.add_argument("--rewrites")
ap.add_argument("--no-rewrites", action="store_true")
ap.add_argument("--vec-k", type=int, default=40)
ap.add_argument("--vec-k-seed", type=int, default=20)
ap.add_argument("--dims", type=int, default=0, help="truncate vectors to this many dims (MRL)")
ap.add_argument("--configs", default="kw,vec,hyb")
ap.add_argument("--rerank-mode", default="first", help="first | first2400 | best (best 1200-char window by query terms)")
ap.add_argument("--only", default="")
ap.add_argument("--out")
a = ap.parse_args()

sys.path.insert(0, a.repo)
from museion import llama, retrieval_eval  # noqa: E402
from museion.ask import RETRIEVE, SEED_RETRIEVE, Asker  # noqa: E402
from museion.answer import Exchange  # noqa: E402
from museion.index import Hit, Index, content_terms, is_navigation_page, _words  # noqa: E402
from museion.tuning import defaults  # noqa: E402

tuning = defaults()
RERANK_CHARS = tuning.rerank_chars
index = Index(a.db)
reranker = llama.Llama(f"http://127.0.0.1:{a.rerank_port}")
cases = retrieval_eval.cases()
if a.only:
    cases = [c for c in cases if a.only in (c.kind, c.question)]

# ---- rewrites, cached so every configuration sees the same ones ----------
rewrites: dict[str, list[str]] = {}
if a.rewrites:
    try:
        rewrites = json.load(open(a.rewrites, encoding="utf-8"))
    except FileNotFoundError:
        pass
missing = [c for c in cases if c.question not in rewrites]
if missing and a.chat_port and not a.no_rewrites:
    chat = llama.Llama(f"http://127.0.0.1:{a.chat_port}")
    asker = Asker(index, chat, None, tuning=tuning)
    for c in missing:
        t = time.time()
        rewrites[c.question] = asker.seed_queries(c.question, [Exchange(q, "") for q in c.history])
        print(f"rewrite {time.time() - t:.1f}s  {c.question} -> {rewrites[c.question]}", flush=True)
    if a.rewrites:
        json.dump(rewrites, open(a.rewrites, "w", encoding="utf-8"), indent=1)
if a.no_rewrites:
    rewrites = {}

# ---- vectors -------------------------------------------------------------
vecs: list[tuple[int, int, array.array]] = []
if a.vec:
    vc = sqlite3.connect(f"file:{a.vec}?mode=ro", uri=True)
    for d, p, dim, blob in vc.execute("SELECT doc_id, page, dim, vec FROM vectors"):
        v = array.array("f")
        v.frombytes(blob)
        if a.dims:
            v = v[:a.dims]
            n = math.sqrt(math.sumprod(v, v)) or 1.0
            v = array.array("f", (x / n for x in v))
        vecs.append((d, p, v))
    print(f"{len(vecs)} vectors of {len(vecs[0][2])} dims", flush=True)
docs = {i: (t, au, b, f) for i, t, au, b, f in index.conn.execute("SELECT id, title, author, book, file FROM docs")}


def query_text(q: str) -> str:
    if a.kind == "gemma":
        return f"task: search result | query: {q}"
    return f"Instruct: Given a question, retrieve passages from reference books that answer it\nQuery: {q}"


def embed(texts: list[str]) -> list[list[float]]:
    req = urllib.request.Request(f"http://127.0.0.1:{a.emb_port}/v1/embeddings",
                                 data=json.dumps({"input": texts}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = sorted(json.load(r)["data"], key=lambda d: d["index"])
    out = []
    for d in data:
        v = d["embedding"][:a.dims] if a.dims else d["embedding"]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


def vector_search(qv: list[float], k: int) -> list[Hit]:
    q = array.array("f", qv)
    scored = [(math.sumprod(q, v), d, p) for d, p, v in vecs]
    scored.sort(reverse=True)
    out = []
    for s, d, p in scored[:k]:
        title, author, book, file = docs[d]
        (body,) = index.conn.execute("SELECT body FROM pages WHERE doc_id = ? AND page = ?", (d, p)).fetchone()
        out.append(Hit(doc_title=title, author=author, book=book, file=file, page=p, snippet="",
                       rank=-s, coverage=1.0, body=body))
    return out


def best_window(body: str, terms: list[str], weights: list[float], size: int = RERANK_CHARS, step: int = 200) -> str:
    """The stretch of a page that carries most of the query's (IDF-weighted) terms."""
    if len(body) <= size or not terms:
        return body[:size]
    best, at = -1.0, 0
    for start in range(0, len(body) - size + step, step):
        words = _words(body[start:start + size].lower())
        s = sum(w for t, w in zip(terms, weights) if any(x.startswith(t) for x in words))
        if s > best + 1e-9:
            best, at = s, start
    return body[at:at + size]


def rerank_text(h: Hit, query: str) -> str:
    if a.rerank_mode == "first2400":
        return f"{h.doc_title}. {h.body}"[:2400]
    if a.rerank_mode == "best":
        terms = content_terms(query)
        return f"{h.doc_title}. " + best_window(h.body, terms, WEIGHTS.setdefault(query, index._term_weights(terms)))
    return f"{h.doc_title}. {h.body}"[:RERANK_CHARS]


WEIGHTS: dict[str, list[float]] = {}


def choose(query: str, pool: list[Hit]) -> tuple[list[Hit], float]:
    if not pool:
        return [], 0.0
    docs_ = [rerank_text(h, query) for h in pool]
    t = time.time()
    scored = reranker.rerank(query, docs_)
    el = time.time() - t
    least = tuning.min_rerank_score
    if not scored or scored[0][1] < least:
        return [], el
    picked = [pool[i] for i, s in scored if s >= least][:tuning.keep]
    picked.sort(key=lambda h: is_navigation_page(h.body))
    return picked, el


def expect_hit(case, hits) -> bool:
    # The printed form gather shows: title and the first 220 characters.
    text = " ".join(f"{h.doc_title} -- {h.body[:220]}" for h in hits).lower()
    return any(w.lower() in text for w in case.expect)


results = []
configs = a.configs.split(",")
for case in cases:
    qs = [case.question] + rewrites.get(case.question, [])
    row = {"question": case.question, "kind": case.kind, "rewrites": qs[1:], "configs": {}}
    # keyword lists, per query
    t = time.time()
    kw_lists = [index.search_ungated(q, RETRIEVE if i == 0 else SEED_RETRIEVE)[0] for i, q in enumerate(qs)]
    t_kw = time.time() - t
    vec_lists, t_emb, t_vs = [], 0.0, 0.0
    if vecs:
        t = time.time()
        qvs = embed([query_text(q) for q in qs])
        t_emb = time.time() - t
        t = time.time()
        vec_lists = [vector_search(v, a.vec_k if i == 0 else a.vec_k_seed) for i, v in enumerate(qvs)]
        t_vs = time.time() - t
    rank_query = f"{case.question} ({'; '.join(qs[1:])})" if len(qs) > 1 else case.question
    kw_flat = [h for lst in kw_lists for h in lst]
    vec_flat = [h for lst in vec_lists for h in lst]
    row["kw_first"] = retrieval_eval.first_answer(case, kw_lists[0]) if case.has_answers else None
    row["vec_first"] = retrieval_eval.first_answer(case, vec_lists[0]) if case.has_answers and vecs else None
    for cfg in configs:
        if cfg != "kw" and not vecs:
            continue
        pool, seen = [], set()
        sources = {"kw": [kw_flat], "vec": [vec_flat], "hyb": [kw_flat, vec_flat]}[cfg]
        for lst in sources:
            for h in lst:
                if (h.book, h.page, h.file) not in seen:
                    seen.add((h.book, h.page, h.file))
                    pool.append(h)
        kept, t_rr = choose(rank_query, pool)
        if case.find_nothing:
            ok, detail = (not kept), f"{len(kept)} kept"
        elif case.has_answers:
            ok, detail = retrieval_eval.score_hits(case, kept)
        else:
            ok, detail = expect_hit(case, kept), "expect"
        in_pool = retrieval_eval.first_answer(case, pool) if case.has_answers else None
        secs = t_kw * (cfg != "vec") + (t_emb + t_vs) * (cfg != "kw") + t_rr
        row["configs"][cfg] = {"ok": ok, "detail": detail, "pool": len(pool), "in_pool": in_pool,
                               "at": retrieval_eval.first_answer(case, kept) if case.has_answers else None,
                               "kept": [f"{h.doc_title}:{h.page}" for h in kept],
                               "t_kw": t_kw, "t_emb": t_emb, "t_vs": t_vs, "t_rr": t_rr, "secs": secs}
    results.append(row)
    line = "  ".join(f"{c}:{'PASS' if r['ok'] else 'fail'}({r['pool']},{r['in_pool']},{r['secs']:.2f}s)"
                     for c, r in row["configs"].items())
    print(f"[{case.kind:10}] {case.question[:60]:60} kw#{row['kw_first']} vec#{row['vec_first']}  {line}", flush=True)

print()
for cfg in configs:
    rs = [r["configs"][cfg] for r in results if cfg in r["configs"]]
    if not rs:
        continue
    n_ok = sum(r["ok"] for r in rs)
    gold = [r for r in rs if r["in_pool"] is not None]
    in_pool = sum(1 for r in gold if r["in_pool"])
    secs = sum(r["secs"] for r in rs)
    rr = sum(r["t_rr"] for r in rs)
    by_kind = {}
    for r, row in zip(rs, [x for x in results if cfg in x["configs"]]):
        k = row["kind"]
        by_kind.setdefault(k, [0, 0])
        by_kind[k][0] += r["ok"]
        by_kind[k][1] += 1
    kinds = "  ".join(f"{k} {v[0]}/{v[1]}" for k, v in by_kind.items())
    print(f"{cfg:4} pass {n_ok}/{len(rs)}  answer in pool {in_pool}/{len(gold)}  "
          f"time {secs:.1f}s (rerank {rr:.1f}s)  avg pool {sum(r['pool'] for r in rs) / len(rs):.0f}  | {kinds}")
if a.out:
    json.dump({"args": vars(a), "results": results}, open(a.out, "w", encoding="utf-8"), indent=1)
