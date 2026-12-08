"""Embed every page of a Museion index through a llama-server --embedding server.

usage: python -I -X utf8 embed_pages.py <index.db> <out vectors.db> <port> <qwen|gemma> [max_chars]

Stores one unit-length float32 vector per page: (doc_id, page, dim, vec)."""
import array
import json
import math
import sqlite3
import sys
import time
import urllib.request

db, out, port, kind = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
max_chars = int(sys.argv[5]) if len(sys.argv) > 5 else 8000
BATCH = 16


def doc_text(title: str, body: str) -> str:
    body = " ".join(body.split())[:max_chars]
    if kind == "gemma":
        return f"title: {title} | text: {body}"
    return f"{title}. {body}"


def embed(texts):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/embeddings",
                                 data=json.dumps({"input": texts}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        data = json.load(r)["data"]
    data.sort(key=lambda d: d["index"])
    out = []
    for d in data:
        v = d["embedding"]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
rows = src.execute("SELECT p.doc_id, p.page, d.title, p.body FROM pages p JOIN docs d ON d.id = p.doc_id "
                   "ORDER BY p.rowid").fetchall()
dst = sqlite3.connect(out)
dst.execute("CREATE TABLE IF NOT EXISTS vectors (doc_id INTEGER, page INTEGER, dim INTEGER, vec BLOB, "
            "PRIMARY KEY (doc_id, page))")
done = {(a, b) for a, b in dst.execute("SELECT doc_id, page FROM vectors")}
todo = [r for r in rows if (r[0], r[1]) not in done and r[3].strip()]
print(f"{len(rows)} pages, {len(done)} done, {len(todo)} to embed", flush=True)
t0 = time.time()
chars = 0
for i in range(0, len(todo), BATCH):
    batch = todo[i:i + BATCH]
    vecs = embed([doc_text(t, b) for _, _, t, b in batch])
    dst.executemany("INSERT OR REPLACE INTO vectors VALUES (?,?,?,?)",
                    [(d, p, len(v), array.array("f", v).tobytes()) for (d, p, _, _), v in zip(batch, vecs)])
    dst.commit()
    chars += sum(len(b) for *_, b in batch)
    if (i // BATCH) % 50 == 0:
        el = time.time() - t0
        print(f"{i + len(batch)}/{len(todo)}  {el:.0f}s  {(i + len(batch)) / max(el, 1e-9):.1f} pages/s", flush=True)
print(f"done: {len(todo)} pages in {time.time() - t0:.0f}s", flush=True)
