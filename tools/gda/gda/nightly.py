"""Track Godot master: download the newest green CI editor build, check out the
matching source, refresh docs/demos/website, rebuild the knowledgebase."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from . import paths

REPO = "godotengine/godot"
OPT = Path.home() / ".local/opt/godot"
LINK = Path.home() / (".local/bin/godot-nightly.exe" if sys.platform == "win32" else ".local/bin/godot-nightly")


def _gh(*args) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def artifact_name() -> str:
    if sys.platform == "darwin":
        return "macos-editor"
    if sys.platform.startswith("linux"):
        return "linux-editor-mono"
    if sys.platform == "win32":
        return "windows-editor"
    raise SystemExit(f"unsupported platform {sys.platform}")


def latest_run(artifact: str) -> tuple[int, str]:
    runs = json.loads(_gh("run", "list", "-R", REPO, "-b", "master", "-e", "push", "-s", "success", "-L", "10",
                          "--json", "databaseId,headSha"))
    for r in runs:
        names = _gh("api", f"repos/{REPO}/actions/runs/{r['databaseId']}/artifacts", "-q",
                    ".artifacts[] | select(.expired == false) | .name").split()
        if artifact in names:
            return r["databaseId"], r["headSha"]
    raise SystemExit(f"no recent green master run with {artifact}")


def install(run_id: int, sha: str, artifact: str) -> Path:
    d = OPT / f"nightly-{sha[:9]}"
    if not d.exists() or not any(d.iterdir()):
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["gh", "run", "download", str(run_id), "-R", REPO, "-n", artifact, "-D", str(d)], check=True)
    exes = [p for p in d.iterdir() if p.is_file() and "editor" in p.name and not p.name.endswith((".zip", ".pdb"))]
    # Windows ships a GUI and a console editor; the console one passes stdout through.
    exe = next((p for p in exes if "console" in p.name), exes[0]) if sys.platform == "win32" else exes[0]
    exe.chmod(0o755)
    if sys.platform == "darwin":
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(d)], capture_output=True)
        subprocess.run(["codesign", "-s", "-", "-f", str(exe)], capture_output=True)
    LINK.parent.mkdir(parents=True, exist_ok=True)
    LINK.unlink(missing_ok=True)
    if sys.platform == "win32":
        os.link(exe, LINK)  # symlinks need Developer Mode on Windows; a hard link does not
    else:
        LINK.symlink_to(exe)
    return exe


def refresh_sources(sha: str):
    src = paths.SRC
    src.mkdir(parents=True, exist_ok=True)
    g = src / "godot"
    if not g.exists():
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout",
                        f"https://github.com/{REPO}.git", str(g)], check=True)
    subprocess.run(["git", "-C", str(g), "fetch", "-q", "--tags", "origin", "master"], check=True)
    subprocess.run(["git", "-C", str(g), "checkout", "-q", "--detach", sha], check=True)
    for name in ("godot-docs", "godot-demo-projects", "godot-website"):
        r = src / name
        if r.exists():
            subprocess.run(["git", "-C", str(r), "pull", "-q", "--ff-only"], check=False)
        else:
            subprocess.run(["git", "clone", "-q", "--depth", "1", f"https://github.com/godotengine/{name}.git",
                            str(r)], check=True)


def cmd_nightly(args):
    if args.action == "status":
        cur = LINK.resolve() if LINK.exists() else None
        ver = subprocess.run([str(LINK), "--version"], capture_output=True, text=True).stdout.strip() if cur else "none"
        print(f"installed: {ver}  ({cur})")
        if not args.offline:
            run_id, sha = latest_run(artifact_name())
            print(f"latest green master: {sha[:9]} (run {run_id})")
        return
    art = artifact_name()
    run_id, sha = latest_run(art)
    exe = install(run_id, sha, art)
    ver = subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout.strip()
    print(f"godot-nightly -> {exe} ({ver})")
    if args.binary_only:
        print(f"binary only; KB for {sha[:9]}: rsync ~/.local/share/godot-kb/{sha[:9]} from a host that built it")
        return
    refresh_sources(sha)
    from . import kb_build, vectors
    kb = kb_build.build()
    try:
        vectors.build(kb)
    except SystemExit as e:
        print(f"vectors skipped ({e}); search falls back to BM25. Retry: gda kb embed")
