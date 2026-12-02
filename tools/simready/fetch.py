"""Mirror NVIDIA SimReady assets (huggingface.co/datasets/nvidia/simready-assets, CC BY 4.0) into an asset archive.

  fetch.py index ROOT                 the repo listing, per-asset metadata, one 256 px thumbnail, and the physics and
                                      base layers (text USD: masses, joints, semantic class) for every asset
  fetch.py full SRC_ROOT ASSET...     whole assets (USD, payloads, textures) minus source_assets/ copies of Textures/

The listing is cached in ROOT/.hf/tree.jsonl (1000 files per API page; the anonymous API budget is 500 calls per
5 minutes). Files come through huggingface_hub with hf_xet: the xet CDN bridge that plain `resolve` URLs redirect to
answered anonymous clients with 429 on 2026-10-27, while the xet protocol did not. Every file the asset's packaging
BOM lists is checked against its sha256. Re-runs skip files already present with the right size."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = "nvidia/simready-assets"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def listing(root: Path, relist: bool = False) -> list[dict]:
    cache = root / ".hf" / "tree.jsonl"
    if cache.exists() and not relist:
        return [json.loads(line) for line in cache.open()]
    from huggingface_hub import HfApi
    api = HfApi()
    out = []
    for e in api.list_repo_tree(REPO, repo_type="dataset", recursive=True):
        if e.__class__.__name__ == "RepoFile":
            out.append({"path": e.path, "size": e.size, "oid": e.blob_id, "lfs": bool(getattr(e, "lfs", None))})
            if len(out) % 20000 == 0:
                log(f"listed {len(out)} files")
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    with tmp.open("w") as f:
        for e in out:
            f.write(json.dumps(e) + "\n")
    tmp.replace(cache)
    info = api.dataset_info(REPO)
    (root / ".hf" / "revision.json").write_text(json.dumps(
        {"sha": info.sha, "last_modified": str(info.last_modified),
         "listed": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1))
    return out


def by_asset(files: list[dict]) -> dict[str, dict[str, dict]]:
    assets: dict[str, dict[str, dict]] = {}
    for e in files:
        if "/" in e["path"]:
            a, rel = e["path"].split("/", 1)
            assets.setdefault(a, {})[rel] = e
    return assets


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def get(dst_root: Path, path: str, size: int, want_sha: str | None, tries: int = 7) -> str:
    """Download one repo file to dst_root/path; returns 'have' or 'got', or raises after backing off."""
    dst = dst_root / path
    if dst.exists() and dst.stat().st_size == size:
        return "have"
    from huggingface_hub import hf_hub_download
    delay = 5.0
    for i in range(tries):
        try:
            p = Path(hf_hub_download(REPO, path, repo_type="dataset", local_dir=str(dst_root / ".hf" / "dl")))
            if p.stat().st_size != size:
                raise IOError(f"size {p.stat().st_size} != {size}")
            if want_sha and sha256(p) != want_sha:
                raise IOError("sha256 does not match the BOM")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dst))
            return "got"
        except Exception as e:  # 429s and resets: back off and retry
            if i == tries - 1:
                raise
            log(f"retry {path}: {type(e).__name__}: {str(e)[:160]} (sleep {delay:.0f}s)")
            time.sleep(delay)
            delay = min(delay * 2, 300)
    return "got"


def bom(dst_root: Path, asset: str) -> dict[str, str]:
    p = dst_root / asset / ".metadata" / "com.nvidia.simready.packaging.bom.json"
    if not p.exists():
        return {}
    return {i["relative_path"]: i.get("hash", {}).get("sha256") for i in json.loads(p.read_text()).get("items", [])}


def root_usds(dst_root: Path, asset: str, files: dict[str, dict]) -> list[str]:
    p = dst_root / asset / ".metadata" / "com.nvidia.simready.root_usds.json"
    if p.exists():
        return json.loads(p.read_text()).get("entries", [])
    return sorted(r for r in files if r.startswith("simready_usd/") and r.count("/") == 1
                  and r.endswith((".usd", ".usda", ".usdc")))


def thumbnail(dst_root: Path, asset: str, files: dict[str, dict]) -> str | None:
    for r in root_usds(dst_root, asset, files):
        d, n = r.rsplit("/", 1)
        if f"{d}/.thumbs/256x256/{n}.png" in files:
            return f"{d}/.thumbs/256x256/{n}.png"
    alt = sorted(r for r in files if "/.thumbs/256x256/" in r and r.endswith(".png") and "_light" not in r
                 and "_transparent" not in r)
    return alt[0] if alt else None


LAYERS = ("simready_usd/payloads/Physics/physics.usda", "simready_usd/payloads/base.usda")


def run_pool(jobs, workers: int, label: str) -> dict:
    done = {"have": 0, "got": 0, "fail": 0}
    t0 = time.time()
    with ThreadPoolExecutor(workers) as ex:
        futs = [(j, ex.submit(*j)) for j in jobs]
        for i, (j, f) in enumerate(futs, 1):
            try:
                done[f.result()] += 1
            except Exception as e:
                done["fail"] += 1
                log(f"FAIL {j[2]}: {type(e).__name__}: {str(e)[:200]}")
            if i % 500 == 0:
                log(f"{label}: {i}/{len(futs)} {done} {time.time() - t0:.0f}s")
    log(f"{label}: {len(futs)} files {done} in {time.time() - t0:.0f}s")
    return done


def cmd_index(a):
    root = Path(a.root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    assets = by_asset(listing(root, a.relist))
    names = a.only or sorted(assets)
    log(f"{len(names)} assets")
    # 1. metadata: every .metadata file except LICENSE.txt, plus the packaging manifest
    jobs = [(get, root, e["path"], e["size"], None) for n in names for rel, e in assets[n].items()
            if (rel.startswith(".metadata/") and rel != ".metadata/LICENSE.txt") or rel == "com.nvidia.simready.packaging.json"]
    run_pool(jobs, a.workers, "metadata")
    # 2. licences: one copy per distinct text; the pack root keeps the most common one
    lic: dict[str, list[str]] = {}
    for n in names:
        e = assets[n].get(".metadata/LICENSE.txt")
        lic.setdefault(e["oid"] if e else "none", []).append(n)
    ranked = sorted(lic.items(), key=lambda kv: -len(kv[1]))
    for i, (oid, users) in enumerate(ranked):
        if oid == "none":
            continue
        e = assets[users[0]][".metadata/LICENSE.txt"]
        get(root, e["path"], e["size"], None)
        if i == 0:
            shutil.move(str(root / e["path"]), str(root / "LICENSE.txt"))
    (root / ".hf" / "licences.json").write_text(json.dumps(
        {oid: {"assets": len(u), "at_root": i == 0, "copy": None if i == 0 else f"{u[0]}/.metadata/LICENSE.txt",
               "users": u if i else []} for i, (oid, u) in enumerate(ranked)}, indent=1))
    # 3. one thumbnail and the physics/base layers, verified against each BOM
    jobs = []
    for n in names:
        b = bom(root, n)
        for rel in filter(None, [thumbnail(root, n, assets[n]), *[x for x in LAYERS if x in assets[n]]]):
            e = assets[n][rel]
            jobs.append((get, root, e["path"], e["size"], b.get(rel)))
    run_pool(jobs, a.workers, "thumbnails+layers")
    shutil.rmtree(root / ".hf" / "dl", ignore_errors=True)


def cmd_full(a):
    root = Path(a.root).expanduser()
    assets = by_asset(listing(Path(a.listing).expanduser() if a.listing else root))
    for n in a.assets:
        fs = assets[n]
        tex = {e["oid"] for r, e in fs.items() if r.startswith("simready_usd/Textures/")}
        for rel, e in fs.items():  # metadata first, for the BOM hashes
            if rel.startswith(".metadata/"):
                get(root, e["path"], e["size"], None)
        b = bom(root, n)
        jobs, skipped = [], 0
        for rel, e in sorted(fs.items()):
            if rel.startswith(".metadata/"):
                continue
            if rel.startswith("simready_usd/source_assets/") and rel.endswith(".png") and e["oid"] in tex:
                skipped += e["size"]
                continue
            if "/.thumbs/" in rel and rel != thumbnail(root, n, fs):
                continue
            jobs.append((get, root, e["path"], e["size"], b.get(rel)))
        mb = sum(fs[j[2].split("/", 1)[1]]["size"] for j in jobs) / 1e6
        log(f"{n}: {len(jobs)} files, {mb:.0f} MB (skipping {skipped / 1e6:.0f} MB of source_assets/ texture copies)")
        run_pool(jobs, a.workers, n)
    shutil.rmtree(root / ".hf" / "dl", ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("index")
    s.add_argument("root")
    s.add_argument("--only", nargs="*")
    s.add_argument("--relist", action="store_true")
    s.add_argument("--workers", type=int, default=4)
    s.set_defaults(fn=cmd_index)
    s = sub.add_parser("full")
    s.add_argument("root")
    s.add_argument("assets", nargs="+")
    s.add_argument("--listing", help="a root whose .hf/tree.jsonl to reuse (the index root)")
    s.add_argument("--workers", type=int, default=3)
    s.set_defaults(fn=cmd_full)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
