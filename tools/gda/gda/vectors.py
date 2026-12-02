"""Dense retrieval over the KB with an EmbeddingGemma 2 HTTP service (`POST /v1/embed`,
`GET /v1/health` on port 7385). It is used when it answers on this machine, or through an
SSH tunnel to `GDA_EMBED_HOST`. Optional: without numpy or the service, search falls back
to BM25 only."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import time
import urllib.request
from pathlib import Path

from . import paths

LOCAL_PORT = int(os.environ.get("GDA_EMBED_PORT", "17385"))
SERVICE_PORT = 7385
EMBED_HOST = os.environ.get("GDA_EMBED_HOST", "")  # ssh host running the embedding service
DIM = 256
DOC_CHARS = 1400

try:
    import numpy as np
except ImportError:  # vectors are optional
    np = None


_port = LOCAL_PORT


def _url(path: str) -> str:
    return f"http://127.0.0.1:{_port}{path}"


def healthy(timeout=1.5, port=None) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port or _port}/v1/health", timeout=timeout) as r:
            return json.load(r).get("ok", False)
    except Exception:
        return False


def ensure_tunnel(wait=10) -> bool:
    global _port
    if healthy(0.5, SERVICE_PORT):  # the service runs on this machine
        _port = SERVICE_PORT
        return True
    if healthy():
        return True
    if not EMBED_HOST:
        return False
    subprocess.Popen(["ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
                      "-L", f"{LOCAL_PORT}:127.0.0.1:{SERVICE_PORT}", EMBED_HOST],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    end = time.time() + wait
    while time.time() < end:
        if healthy(0.5):
            return True
        time.sleep(0.3)
    return False


def embed(texts: list[str], dim=DIM, timeout=600):
    req = urllib.request.Request(_url("/v1/embed"), data=json.dumps({"texts": texts, "dim": dim}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    v = np.frombuffer(base64.b64decode(d["f32"]), dtype=np.float32).reshape(d["n"], d["dim"])
    return v / np.linalg.norm(v, axis=1, keepdims=True).clip(1e-9)


def _files(kb: Path) -> tuple[Path, Path]:
    return kb.with_suffix(".vec.npy"), kb.with_suffix(".ids.npy")


def build(kb: Path | None = None, log=print, batch=512):
    if np is None:
        raise SystemExit("numpy missing: run gda from tools/gda/.venv (see README)")
    kb = kb or paths.kb_path()
    if not ensure_tunnel():
        raise SystemExit(f"embedding service not reachable on :{SERVICE_PORT} locally"
                         + (f" or through ssh {EMBED_HOST}" if EMBED_HOST else "; set GDA_EMBED_HOST to tunnel to one"))
    db = sqlite3.connect(kb)
    rows = db.execute("SELECT id, title, body FROM docs ORDER BY id").fetchall()
    ids = np.array([r[0] for r in rows], dtype=np.int64)
    out = np.zeros((len(rows), DIM), dtype=np.float16)
    t0 = time.time()
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        texts = [f"title: {t} | text: {b[:DOC_CHARS]}" for _, t, b in chunk]
        out[i:i + len(chunk)] = embed(texts).astype(np.float16)
        if (i // batch) % 10 == 0:
            log(f"  embedded {i + len(chunk)}/{len(rows)} ({time.time() - t0:.0f}s)")
    vf, idf = _files(kb)
    np.save(vf, out)
    np.save(idf, ids)
    log(f"vectors: {len(rows)} x {DIM} in {time.time() - t0:.0f}s -> {vf}")


_cache = {}


def available(kb: Path) -> bool:
    return np is not None and _files(kb)[0].exists()


def search(kb: Path, query: str, k=50) -> list[tuple[int, float]]:
    if not available(kb) or not ensure_tunnel(wait=4):
        return []
    if kb not in _cache:
        vf, idf = _files(kb)
        _cache[kb] = (np.load(vf).astype(np.float32), np.load(idf))
    mat, ids = _cache[kb]
    q = embed([f"task: search result | query: {query}"], timeout=20)[0]
    scores = mat @ q
    top = np.argpartition(-scores, min(k, len(scores) - 1))[:k]
    top = top[np.argsort(-scores[top])]
    return [(int(ids[i]), float(scores[i])) for i in top]
