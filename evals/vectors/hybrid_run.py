"""Run `python -m museion ...` with vector search added to keyword search.

Every Index.search_ungated on the library index (not the notes index, which
is a different file) returns its keyword hits followed by the `limit` nearest
pages by embedding that keyword search did not already return. Everything
downstream -- the pool, the reranker, the answer -- is Museion's own code.

usage: python -I -X utf8 hybrid_run.py --vec <vectors.db> --main-db <index.db>
           [--emb-port 8084] [--log <jsonl>] -- <museion args...>   (cwd = the code)
"""
import argparse
import array
import json
import math
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--vec", required=True)
ap.add_argument("--main-db", required=True)
ap.add_argument("--emb-port", type=int, default=8084)
ap.add_argument("--log")
ap.add_argument("rest", nargs=argparse.REMAINDER)
a = ap.parse_args()
rest = a.rest[1:] if a.rest and a.rest[0] == "--" else a.rest

sys.path.insert(0, os.getcwd())
from museion import index as index_mod  # noqa: E402
from museion.index import Hit  # noqa: E402

MAIN = Path(a.main_db).resolve()
vecs = []
vc = sqlite3.connect(f"file:{a.vec}?mode=ro", uri=True)
for d, p, dim, blob in vc.execute("SELECT doc_id, page, dim, vec FROM vectors"):
    v = array.array("f")
    v.frombytes(blob)
    vecs.append((d, p, v))
print(f"(hybrid: {len(vecs)} vectors loaded)", file=sys.stderr)


def embed(q: str):
    text = f"Instruct: Given a question, retrieve passages from reference books that answer it\nQuery: {q}"
    req = urllib.request.Request(f"http://127.0.0.1:{a.emb_port}/v1/embeddings",
                                 data=json.dumps({"input": [text]}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        v = json.load(r)["data"][0]["embedding"]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", (x / n for x in v))


_init = index_mod.Index.__init__


def _init_noting_path(self, path, *args, **kw):
    _init(self, path, *args, **kw)
    self._hybrid_path = Path(path).resolve()


index_mod.Index.__init__ = _init_noting_path
_search = index_mod.Index.search_ungated


def _hybrid(self, query, limit):
    hits, coverage = _search(self, query, limit)
    if getattr(self, "_hybrid_path", None) != MAIN:
        return hits, coverage
    t = time.time()
    q = embed(query)
    t_emb = time.time() - t
    scored = sorted(((math.sumprod(q, v), d, p) for d, p, v in vecs), reverse=True)[:limit]
    seen = {(h.book, h.page, h.file) for h in hits}
    titles = {}
    added = 0
    for s, d, p in scored:
        if d not in titles:
            titles[d] = self.conn.execute("SELECT title, author, book, file FROM docs WHERE id = ?", (d,)).fetchone()
        title, author, book, file = titles[d]
        if (book, p, file) in seen:
            continue
        (body,) = self.conn.execute("SELECT body FROM pages WHERE doc_id = ? AND page = ?", (d, p)).fetchone()
        hits.append(Hit(doc_title=title, author=author, book=book, file=file, page=p, snippet="",
                        rank=-s, coverage=1.0, body=body))
        seen.add((book, p, file))
        added += 1
    if a.log:
        with open(a.log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"query": query, "limit": limit, "added": added, "emb": round(t_emb, 3),
                                "total": round(time.time() - t, 3)}) + "\n")
    return hits, coverage


index_mod.Index.search_ungated = _hybrid
sys.argv = ["museion"] + rest
from museion.cli import main  # noqa: E402

main()
