"""Owned asset libraries, found by meaning through an external `know` search CLI (optional),
copied into the project under assets/lib/ and tracked in assets/manifest.json so binaries
stay out of git and `gda asset sync` restores them.

Configuration:
  GDA_ASSET_ARCHIVE  canonical archive root recorded in manifests (default ~/Archives/assets)
  GDA_ASSET_HOSTS    comma-separated ssh hosts that hold the same archive, tried in order
                     for files missing locally (paths under the home directory are fetched
                     home-relative, so hosts may use different home paths)"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import project

ARCHIVE = os.environ.get("GDA_ASSET_ARCHIVE", str(Path.home() / "Archives/assets")).replace("\\", "/").rstrip("/")
HOSTS = [h.strip() for h in os.environ.get("GDA_ASSET_HOSTS", "").split(",") if h.strip()]
# When the archive sits at <home>/Archives/assets, remote copies are fetched home-relative.
HOME = ARCHIVE[:-len("Archives/assets")] if ARCHIVE.endswith("/Archives/assets") else ""
# Each canonical root maps to local mirrors (first that exists wins, most specific root first).
ROOTS = {
    ARCHIVE + "/polyperfect-godot": [Path.home() / "Assets/polyperfect-godot",
                                     Path.home() / "Archives/assets/polyperfect-godot"],
    ARCHIVE: [Path(ARCHIVE), Path.home() / "Archives/assets"],
}


def know_search(query: str, k: int) -> list[dict]:
    p = subprocess.run(["know", "search", "--kind", "asset", "--query", query, "--k", str(k)],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise SystemExit(f"know failed: {p.stderr.strip()[:500]}")
    res = json.loads(p.stdout).get("results", "")
    hits = []
    for m in re.finditer(r'<asset (.*?)>\n(.*?)\n</asset>', res, re.S):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        card = m.group(2)
        hits.append(attrs | {"card": card,
                             "name": (re.search(r"^3D model: (.*)$", card, re.M) or [None, ""])[1],
                             "size": (re.search(r"^size (.*)$", card, re.M) or [None, ""])[1],
                             "pack": (re.search(r"^pack: (.*)$", card, re.M) or [None, ""])[1]})
    return hits


def local_path(box_path: str) -> Path | None:
    for root, mirrors in ROOTS.items():
        if box_path.startswith(root + "/"):
            rel = box_path[len(root) + 1:]
            for m in mirrors:
                if (m / rel).exists():
                    return m / rel
    return None


def fetch(box_path: str, dst: Path):
    loc = local_path(box_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if loc:
        shutil.copy2(loc, dst)
        return
    # Paths under the archive's home are fetched home-relative, so each host may use its own home.
    src = box_path[len(HOME):] if HOME and box_path.startswith(HOME) else box_path
    errors = []
    for host in HOSTS:
        p = subprocess.run(["scp", "-q", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
                            f"{host}:{src}", str(dst)], capture_output=True, text=True)
        if p.returncode == 0:
            return
        errors.append(f"{host}: {p.stderr.strip()[:200] or p.returncode}")
    where = f"on {', '.join(HOSTS)}" if HOSTS else "on any host (set GDA_ASSET_HOSTS)"
    raise SystemExit(f"asset {box_path} not found locally or {where}: " + "; ".join(errors))


def _manifest(root: Path) -> tuple[Path, dict]:
    f = root / "assets" / "manifest.json"
    return f, (json.loads(f.read_text()) if f.exists() else {"assets": {}})


def _ensure_gitignore(root: Path):
    gi = root / ".gitignore"
    lines = gi.read_text().splitlines() if gi.exists() else []
    if "assets/lib/" not in lines:
        with gi.open("w", newline="\n") as f:  # LF on Windows too; Path.write_text has no newline= before 3.10
            f.write("\n".join(lines + ["assets/lib/"]) + "\n")


def _source_of(ref: str) -> tuple[str, str]:
    """(canonical path, licence) for `asset:<id>` (through know) or a path under the asset archive
    (`nvidia-simready/x/x.glb`, `~/Archives/assets/...` or the canonical path itself)."""
    if ref.startswith("asset:"):
        p = subprocess.run(["know", "show", ref], capture_output=True, text=True, timeout=60)
        d = json.loads(p.stdout) if p.stdout.startswith("{") else {}
        out = d.get("result") or d.get("results") or p.stdout
        m = re.search(r'path="([^"]+)"', out)
        if not m:
            raise SystemExit(f"know show {ref}: no path in result ({(p.stderr or out).strip()[:300]})")
        return m.group(1), (re.search(r"^licence: (.*)$", out, re.M) or [None, ""])[1]
    r = ref.replace("\\", "/")
    for pre in (ARCHIVE + "/", str(Path.home() / "Archives/assets").replace("\\", "/") + "/", "~/Archives/assets/", "Archives/assets/"):
        if r.startswith(pre):
            r = r[len(pre):]
            break
    if r.startswith("/") or ".." in r.split("/"):
        raise SystemExit(f"{ref}: not under the asset archive (~/Archives/assets)")
    return f"{ARCHIVE}/{r}", ""


def _record(root: Path, man: dict, key: str, box_path: str, licence: str) -> dict:
    root_key = next((r for r in ROOTS if box_path.startswith(r + "/")), str(Path(box_path).parent))
    rel = box_path[len(root_key) + 1:] if box_path.startswith(root_key + "/") else Path(box_path).name
    dst = root / "assets" / "lib" / Path(root_key).name / rel
    fetch(box_path, dst)
    res = "res://" + dst.relative_to(root).as_posix()
    entry = {"res": res, "source": box_path, "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(), "licence": licence}
    man["assets"][key] = entry
    return {"id": key, "res": res, "path": str(dst)}


def _sidecar_licence(path: Path) -> tuple[str, str]:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return "", ""
    s = d.get("source", {})
    return s.get("license", ""), s.get("attribution", "")


def add(root: Path, ref: str) -> list[dict]:
    """Copies one asset into assets/lib and records it; a glTF's `<stem>.physics.json` sidecar
    (gda asset import-usd) comes along as its own entry."""
    box_path, licence = _source_of(ref)
    mf, man = _manifest(root)
    key = ref if ref.startswith("asset:") else "path:" + box_path[len(ARCHIVE) + 1:]
    out = []
    side = box_path.rsplit(".", 1)[0] + ".physics.json" if box_path.endswith((".glb", ".gltf")) else None
    if side:
        try:
            r = _record(root, man, key.rsplit(".", 1)[0] + ".physics.json", side, licence)
            lic, attribution = _sidecar_licence(Path(r["path"]))
            licence = licence or lic
            man["assets"][r["id"]]["licence"] = licence
            if attribution:
                man["assets"][r["id"]]["attribution"] = attribution
            out.append(r)
        except SystemExit:
            side = None  # no sidecar: a plain model
    r = _record(root, man, key, box_path, licence)
    if side and out:
        attribution = man["assets"][out[0]["id"]].get("attribution")
        if attribution:
            man["assets"][key]["attribution"] = attribution
    out.insert(0, r)
    mf.parent.mkdir(parents=True, exist_ok=True)
    with mf.open("w", newline="\n") as f:
        f.write(json.dumps(man, indent=1, sort_keys=True) + "\n")
    _ensure_gitignore(root)
    return out


def sync(root: Path) -> list[str]:
    _, man = _manifest(root)
    done = []
    for aid, a in man.get("assets", {}).items():
        dst = project.fs_path(root, a["res"])
        if dst.exists() and hashlib.sha256(dst.read_bytes()).hexdigest() == a["sha256"]:
            continue
        fetch(a["source"], dst)
        got = hashlib.sha256(dst.read_bytes()).hexdigest()
        if got != a["sha256"]:
            dst.unlink()
            raise SystemExit(f"asset {a['res']}: sha256 {got} does not match the manifest")
        done.append(a["res"])
    return done


def previews(hits: list[dict], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    want = [h for h in hits if h.get("preview")]
    if not want:
        return
    for h in want:
        if Path(h["preview"]).exists():
            shutil.copy2(h["preview"], out)
    remote = [h for h in want if not Path(h["preview"]).exists()]
    if remote and HOSTS:
        subprocess.run(["scp", "-q", *[f"{HOSTS[0]}:{h['preview']}" for h in remote], str(out)], capture_output=True)
    for h in want:
        f = out / Path(h["preview"]).name
        if f.exists():
            nice = out / f"{h['id'].replace(':', '_')}.webp"
            f.rename(nice)
            h["preview_local"] = str(nice)


def cmd_asset(args):
    q = " ".join(args.query)
    if args.action == "find":
        hits = know_search(q, args.n)
        try:
            root = project.find_root(args.project)
            previews(hits, project.state_dir(root) / "previews")
        except SystemExit:
            pass
        if args.json:
            print(json.dumps(hits, indent=1))
            return
        for h in hits:
            loc = "local" if local_path(h["path"]) else "remote"
            print(f"{h['id']}  {h['name']}  [{h['pack']}]  {h['size']}  ({loc})")
            if h.get("preview_local"):
                print(f"    preview {h['preview_local']}")
        print("add one with: gda asset add <asset:id>", file=sys.stderr)
    elif args.action == "add":
        root = project.find_root(args.project)
        for aid in args.query:
            for r in add(root, aid):
                print(f"added {r['id']} -> {r['res']}")
        print("run `gda import` so Godot imports them", file=sys.stderr)
    elif args.action == "import-usd":
        from . import usd
        usd.cmd_import(args)
    else:
        root = project.find_root(args.project)
        done = sync(root)
        print(f"synced {len(done)} file(s)")
