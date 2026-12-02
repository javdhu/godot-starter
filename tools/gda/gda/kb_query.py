"""Read side of the knowledgebase: symbol lookup, ranked search, renames, source lookup."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess

from . import paths
from .text import split_ident

_db = None


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        _db = sqlite3.connect(f"file:{paths.kb_path()}?mode=ro", uri=True)
        _db.row_factory = sqlite3.Row
    return _db


def meta() -> dict:
    return {r["k"]: r["v"] for r in db().execute("SELECT k, v FROM meta")}


# ------------------------------------------------------------------ symbols

def inherits_chain(cls: str) -> list[str]:
    chain, cur = [], cls
    while cur:
        chain.append(cur)
        r = db().execute("SELECT inherits FROM class WHERE name=?", (cur,)).fetchone()
        cur = r["inherits"] if r else None
    return chain


def resolve_class(name: str) -> str | None:
    r = db().execute("SELECT name FROM class WHERE lower(name)=lower(?)", (name,)).fetchone()
    return r["name"] if r else None


def lookup(symbol: str) -> dict:
    """Class, Class.member, or bare member name. Walks the inheritance chain."""
    symbol = symbol.strip().rstrip("()")
    if "." in symbol:
        c, m = symbol.split(".", 1)
        cls = resolve_class(c)
        if not cls:
            return {"error": f"no class {c}", "suggest": suggest(c)}
        for anc in inherits_chain(cls):
            rows = db().execute("SELECT * FROM sym WHERE class=? AND lower(name)=lower(?)", (anc, m)).fetchall()
            if rows:
                return {"kind": "member", "query_class": cls, "rows": [dict(r) for r in rows],
                        "bodies": [_body(r["doc_id"]) for r in rows], "usage": usage("." + rows[0]["name"])}
        return {"error": f"{cls} has no member {m} (searched {' > '.join(inherits_chain(cls))})",
                "suggest": [r["key"] for r in db().execute(
                    "SELECT key FROM sym WHERE lower(name) LIKE lower(?) AND class IN (%s) LIMIT 10" %
                    ",".join("?" * len(inherits_chain(cls))), (f"%{m}%", *inherits_chain(cls)))]}
    cls = resolve_class(symbol)
    if cls:
        r = db().execute("SELECT * FROM sym WHERE key=?", (cls,)).fetchone()
        members = db().execute("SELECT kind, name, signature, since, status FROM sym WHERE class=? AND name IS NOT NULL "
                               "ORDER BY CASE kind WHEN 'member' THEN 0 WHEN 'method' THEN 1 WHEN 'signal' THEN 2 "
                               "WHEN 'constant' THEN 3 ELSE 4 END, name", (cls,)).fetchall()
        c = db().execute("SELECT * FROM class WHERE name=?", (cls,)).fetchone()
        children = [x["name"] for x in db().execute("SELECT name FROM class WHERE inherits=? ORDER BY name", (cls,))]
        return {"kind": "class", "class": dict(c), "sym": dict(r), "chain": inherits_chain(cls),
                "children": children, "members": [dict(m) for m in members], "usage": usage(cls)}
    rows = db().execute("SELECT key, signature, since, status FROM sym WHERE lower(name)=lower(?) ORDER BY key",
                        (symbol,)).fetchall()
    if rows:
        return {"kind": "name", "rows": [dict(r) for r in rows]}
    return {"error": f"no symbol {symbol}", "suggest": suggest(symbol)}


def _body(doc_id: int) -> str:
    r = db().execute("SELECT body FROM docs WHERE id=?", (doc_id,)).fetchone()
    return r["body"] if r else ""


def usage(symbol: str, limit: int = 6) -> list[dict]:
    return [dict(r) for r in db().execute(
        "SELECT path, line, text FROM usage WHERE symbol=? GROUP BY path ORDER BY path LIMIT ?", (symbol, limit))]


def suggest(word: str, limit: int = 8) -> list[str]:
    q = _match_expr(word, mode="OR")
    if not q:
        return []
    return [r["key"] for r in db().execute(
        "SELECT s.key FROM fts JOIN docs d ON d.id=fts.rowid JOIN sym s ON s.doc_id=d.id "
        "WHERE fts MATCH ? AND d.corpus='api' ORDER BY bm25(fts, 10.0, 5.0, 1.0) LIMIT ?", (q, limit))]


# ------------------------------------------------------------------- search

_STOP = {"a", "an", "the", "to", "of", "in", "on", "for", "how", "do", "i", "is", "and", "or", "with", "what",
         "does", "can", "my", "it", "be", "use", "using", "get", "set"}


def _match_expr(query: str, mode: str = "AND") -> str:
    terms = []
    for tok in re.findall(r"[@A-Za-z_][A-Za-z0-9_.]*|\d+", query):
        parts = split_ident(tok)
        squashed = re.sub(r"[^A-Za-z0-9]", "", tok).lower()
        if not parts:
            continue
        if len(parts) == 1:
            if parts[0] in _STOP and mode == "AND":
                continue
            terms.append(f'"{parts[0]}"*' if len(parts[0]) > 3 else f'"{parts[0]}"')
        else:
            terms.append(f'("{squashed}" OR "{" ".join(parts)}")')
    return f" {mode} ".join(terms)


CORPUS_W = {"api": 1.4, "note": 1.6, "manual": 1.0, "blog": 0.8, "demo": 0.6}


def _bm25(query: str, corpora, n: int) -> list[dict]:
    where, args = "", []
    if corpora:
        where = " AND d.corpus IN (%s)" % ",".join("?" * len(corpora))
        args = list(corpora)
    out, seen = [], set()
    for mode in ("AND", "OR"):
        q = _match_expr(query, mode)
        if not q:
            continue
        rows = db().execute(
            "SELECT d.id, d.corpus, d.key, d.title, d.path, "
            "snippet(fts, 2, '«', '»', ' … ', 24) AS snippet, bm25(fts, 10.0, 5.0, 1.0) * "
            "CASE d.corpus WHEN 'api' THEN 1.4 WHEN 'note' THEN 1.6 WHEN 'manual' THEN 1.0 WHEN 'blog' THEN 0.8 "
            "ELSE 0.6 END AS score "
            "FROM fts JOIN docs d ON d.id=fts.rowid WHERE fts MATCH ?" + where +
            " ORDER BY score LIMIT ?", (q, *args, n)).fetchall()
        for r in rows:
            if r["id"] not in seen:
                seen.add(r["id"])
                out.append(dict(r))
        if len(out) >= n:
            break
    return out


def search(query: str, corpora: list[str] | None = None, limit: int = 10, mode: str = "hybrid") -> list[dict]:
    from . import vectors
    out, seen = [], set()
    # exact symbol first
    for tok in re.findall(r"[A-Za-z_@][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?", query):
        if corpora and "api" not in corpora:
            break
        r = db().execute("SELECT d.id FROM sym s JOIN docs d ON d.id=s.doc_id WHERE lower(s.key)=lower(?)",
                         (tok,)).fetchone()
        if r and r["id"] not in seen and len(query.split()) <= 2:
            d = db().execute("SELECT id, corpus, key, title, path, substr(body,1,240) AS snippet FROM docs WHERE id=?",
                             (r["id"],)).fetchone()
            out.append(dict(d) | {"exact": True})
            seen.add(r["id"])
    lex = _bm25(query, corpora, 60)
    dense = vectors.search(paths.kb_path(), query, 80) if mode == "hybrid" else []
    if not dense:
        return (out + [r for r in lex if r["id"] not in seen])[:limit]
    fused: dict[int, float] = {}
    for rank, r in enumerate(lex):
        fused[r["id"]] = fused.get(r["id"], 0) + 1 / (60 + rank)
    info = {r["id"]: r for r in lex}
    dense_ids = [i for i, _ in dense]
    missing = [i for i in dense_ids if i not in info]
    if missing:
        for r in db().execute("SELECT id, corpus, key, title, path, substr(body,1,240) AS snippet FROM docs "
                              "WHERE id IN (%s)" % ",".join("?" * len(missing)), missing):
            info[r["id"]] = dict(r)
    for rank, i in enumerate(dense_ids):
        if corpora and info[i]["corpus"] not in corpora:
            continue
        fused[i] = fused.get(i, 0) + 1 / (60 + rank)
    ranked = sorted(fused, key=lambda i: -fused[i] * CORPUS_W.get(info[i]["corpus"], 1.0))
    for i in ranked:
        if i not in seen:
            out.append(info[i] | {"score": round(fused[i], 4)})
            seen.add(i)
        if len(out) >= limit:
            break
    return out


def show(ref: str) -> dict | None:
    if ref.isdigit():
        r = db().execute("SELECT * FROM docs WHERE id=?", (int(ref),)).fetchone()
    else:
        r = db().execute("SELECT * FROM docs WHERE key=?", (ref,)).fetchone()
    return dict(r) if r else None


# ------------------------------------------------------------------ renames

def renames(word: str, reverse: bool = False) -> list[dict]:
    col = "new" if reverse else "old"
    rows = db().execute(f"SELECT * FROM renames WHERE lower({col})=lower(?) ORDER BY enabled DESC, table_name",
                        (word,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------- source

def _rg(args: list[str], cwd) -> list[str]:
    tool = shutil.which("rg") or shutil.which("ugrep")
    if tool and tool.endswith("rg"):
        cmd = [tool, "-n", "--no-heading", *args]
    else:
        cmd = ["grep", "-rnE", *args]
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return [l for l in p.stdout.splitlines() if l]


def source(symbol: str) -> dict:
    """Where a class or Class.method is declared, bound and implemented in the engine checkout."""
    src = paths.SRC / "godot"
    cls, _, member = symbol.partition(".")
    cls = resolve_class(cls) or cls
    hdr = _rg([rf"GDCLASS\({cls}\s*,", "--glob", "*.h", "."], src) if shutil.which("rg") else \
        _rg([rf"GDCLASS\({cls} *,", "--include=*.h", "."], src)
    res = {"class": cls, "declared": hdr[:3]}
    if member:
        files = sorted({h.split(":")[0] for h in hdr})
        cpps = [f[:-2] + ".cpp" for f in files]
        hits = []
        for f in cpps:
            hits += [f"{f}:{l}" for l in _rg([rf'D_METHOD\("{member}"', f], src)]
            hits += [f"{f}:{l}" for l in _rg([rf"\b{cls}::{member}\(", f], src)]
        if not hits:
            hits = _rg([rf'D_METHOD\("{member}"', "."], src)[:10]
        res["member"] = member
        res["hits"] = hits
    return res


def stats() -> dict:
    d = db()
    return {"meta": meta() | {"sources": json.loads(meta().get("sources", "{}"))},
            "docs": {r[0]: r[1] for r in d.execute("SELECT corpus, count(*) FROM docs GROUP BY corpus")},
            "symbols": d.execute("SELECT count(*) FROM sym").fetchone()[0],
            "new_in_master": d.execute("SELECT count(*) FROM sym WHERE since='master'").fetchone()[0],
            "renames": d.execute("SELECT count(*) FROM renames").fetchone()[0],
            "usage_rows": d.execute("SELECT count(*) FROM usage").fetchone()[0]}


def evaluate(cases: list[dict], k: int = 5) -> dict:
    rows, hit = [], 0
    for c in cases:
        res = search(c["q"], c.get("in"), k)
        keys = [r["key"] for r in res]
        rank = next((i + 1 for i, key in enumerate(keys) if any(key == e or key.startswith(e + "#") or key.startswith(e + ".") or
                                                             (e.startswith(("blog:", "manual:")) and key.startswith(e))
                                                             for e in c["any"])), None)
        hit += rank is not None
        rows.append({"q": c["q"], "rank": rank, "top": keys[:3]})
    return {"hit_at_k": hit / len(cases), "k": k, "n": len(cases),
            "mrr": sum(1 / r["rank"] for r in rows if r["rank"]) / len(cases), "cases": rows}
