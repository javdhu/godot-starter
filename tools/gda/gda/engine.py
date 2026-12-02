"""Engine-facing commands: check, import, scene build, capture."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from . import daemon, paths, project


def _gd_files(root: Path, targets: list[str]) -> list[Path]:
    if not targets:
        targets = [str(root)]
    out = []
    for t in targets:
        p = project.fs_path(root, t)
        if p.is_dir():
            skip_addons = p == root
            out += [f for f in p.rglob("*.gd") if ".godot" not in f.parts and ".gda" not in f.parts
                    and not (skip_addons and f.relative_to(root).parts[0] == "addons")
                    and not project.gdignored(f, root)]
        elif p.suffix == ".gd":
            out.append(p)
    return sorted(out)


def check(root: Path, targets: list[str], warnings=False) -> list[dict]:
    from . import lsp
    files = _gd_files(root, targets)
    if not files:
        return []
    st = daemon.start(root, quiet=True)
    c = lsp.Client(st["lsp_port"], root)
    res = c.check(files)
    out = []
    for uri, diags in res.items():
        path = str(Path(url2pathname(urlparse(uri).path)).relative_to(root))  # handles file:///C:/ on Windows
        if diags is None:
            out.append({"path": path, "line": 0, "col": 0, "severity": "error",
                        "message": "no diagnostics from LSP (timeout); try `gda daemon stop` and rerun"})
            continue
        for d in diags:
            sev = {1: "error", 2: "warning", 3: "info", 4: "hint"}.get(d.get("severity", 1), "error")
            if sev != "error" and not warnings:
                continue
            out.append({"path": path, "line": d["range"]["start"]["line"] + 1,
                        "col": d["range"]["start"]["character"] + 1, "severity": sev, "message": d["message"]})
    return out


def cmd_check(args):
    root = project.find_root(args.project)
    t0 = time.time()
    ds = check(root, args.paths, args.warnings)
    if args.json:
        print(json.dumps(ds, indent=1))
    else:
        for d in ds:
            print(f"{d['path']}:{d['line']}:{d['col']}: {d['severity']}: {d['message']}")
        errs = sum(d["severity"] == "error" for d in ds)
        print(f"{errs} error(s), {len(ds) - errs} other  ({time.time() - t0:.1f}s)", file=sys.stderr)
    sys.exit(1 if any(d["severity"] == "error" for d in ds) else 0)


def run_godot(root: Path, extra: list[str], headless=True, timeout=600, env=None) -> subprocess.CompletedProcess:
    cmd = ([] if headless else paths.display_prefix()) + [paths.godot_bin()] + \
        (["--headless"] if headless else []) + ["--path", str(root)] + paths.xr_args() + extra
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


# Engine noise that is not about the project (mono build without .NET installed).
NOISE = ('Parameter "singleton" is null',)


def _errors(text: str) -> list[str]:
    return [l for l in text.splitlines()
            if (l.startswith(("ERROR", "SCRIPT ERROR", "USER ERROR")) or "Parse Error" in l)
            and not any(n in l for n in NOISE)]


def import_project(root: Path) -> dict:
    if project.read_state(root, "daemon"):
        try:
            return daemon.editor_rpc(root, {"cmd": "rescan"}, timeout=90, autostart=False)
        except (SystemExit, OSError, ValueError):
            # unresponsive or stale editor: restart it next time and import headless now
            project.clear_state(root, "daemon")
    p = run_godot(root, ["--import"], timeout=1800)
    return {"ok": p.returncode == 0, "errors": _errors(p.stdout + p.stderr)}


def cmd_import(args):
    root = project.find_root(args.project)
    r = import_project(root)
    print(json.dumps(r, indent=1) if args.json else ("import ok" if r.get("ok") else "import failed:\n" + "\n".join(r.get("errors", []))))
    sys.exit(0 if r.get("ok") else 1)


def _scene_build(root: Path, args):
    script = project.res_path(root, args.script)
    p = run_godot(root, ["--script", script], timeout=600)
    out = p.stdout + p.stderr
    saved = [l.split("GDA_SAVED ", 1)[1] for l in out.splitlines() if "GDA_SAVED " in l]
    errs = _errors(out)
    ok = p.returncode == 0 and not errs
    r = {"ok": ok, "saved": saved, "errors": errs}
    if ok and saved:
        r["import"] = import_project(root)
    if args.json:
        print(json.dumps(r, indent=1))
    else:
        for s in saved:
            print(f"saved {s}")
        for e in errs:
            print(e)
        if not saved and ok:
            print("generator ran but saved nothing (use GdaScene.save(root, path))")
    sys.exit(0 if ok else 1)


def capture(root: Path, scene: str | None, frames: int, fps: int, out: Path, resolution: str,
            every: int = 0, env=None, extra=None) -> dict:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    args = ["--write-movie", str(out / "frame.png"), "--fixed-fps", str(fps), "--quit-after", str(frames),
            "--resolution", resolution, "--audio-driver", "Dummy"]
    if sys.platform == "darwin":
        args += ["--position", "-4000,-4000"]
    args += extra or []
    if scene:
        args.append(project.res_path(root, scene))
    t0 = time.time()
    p = run_godot(root, args, headless=False, timeout=max(120, frames // 10), env=env)
    imgs = sorted(out.glob("frame*.png"))
    keep = imgs
    if every:
        keep = imgs[::every] + ([imgs[-1]] if imgs and imgs[-1] not in imgs[::every] else [])
    else:
        keep = imgs[-1:]
    sheet = None
    if len(imgs) > 1 and shutil.which("magick"):
        pick = imgs[:: max(1, len(imgs) // 12)][:12]
        sheet = out / "sheet.png"
        subprocess.run(["magick", "montage", *map(str, pick), "-tile", "4x", "-geometry", "320x180+2+2",
                        str(sheet)], capture_output=True)
    for f in imgs:
        if f not in keep:
            f.unlink()
    return {"ok": bool(imgs), "frames_rendered": len(imgs), "kept": [str(k) for k in keep],
            "sheet": str(sheet) if sheet and sheet.exists() else None, "seconds": round(time.time() - t0, 1),
            "errors": _errors(p.stdout + p.stderr), "exit": p.returncode}


def cmd_capture(args):
    root = project.find_root(args.project)
    out = Path(args.out)
    out = out if out.is_absolute() else root / out
    r = capture(root, args.scene, args.frames, args.fps, out, args.resolution, args.every)
    if args.json:
        print(json.dumps(r, indent=1))
    else:
        print(f"{r['frames_rendered']} frames in {r['seconds']}s")
        for k in r["kept"]:
            print(f"frame {k}")
        if r["sheet"]:
            print(f"sheet {r['sheet']}")
        for e in r["errors"]:
            print(e)
    sys.exit(0 if r["ok"] else 1)


# ------------------------------------------------------------- offline scene edits

SCENE_TOOL = Path(__file__).resolve().parents[1] / "engine" / "scene_tool.gd"


def _sha(p: Path) -> str | None:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def scene_edit(root: Path, scene: str, ops: list, expect: str | None = None, create: str | None = None) -> dict:
    """Batched, all-or-nothing .tscn edit. Refuses unless the file still hashes to `expect`
    (from `scene show`), stages the save, re-checks the hash, then renames atomically."""
    import os
    import tempfile
    import uuid
    res = project.res_path(root, scene)
    target = project.fs_path(root, res)
    if target.suffix != ".tscn":
        return {"error": "scene must be a .tscn"}
    before = _sha(target)
    if create and before:
        return {"error": "refusing to replace an existing scene"}
    if not create and before is None:
        return {"error": f"{res} does not exist (use --create <RootType>)"}
    editor_open = False
    if (ops or create) and project.read_state(root, "daemon"):
        try:
            sc = daemon.editor_rpc(root, {"cmd": "scenes"}, timeout=10, autostart=False)
        except SystemExit:
            sc = {}
        if res in sc.get("unsaved", []):
            return {"error": f"{res} has unsaved edits in the daemon editor; `gda editor save` or `gda daemon stop` first"}
        editor_open = res in sc.get("open", [])
    if ops and before != expect:
        return {"error": "scene changed or --expect missing; run `gda scene show` first", "hash": before}
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "request.json"
        resp = Path(tmp) / "response.json"
        staged = Path(tmp) / "staged.tscn"
        req.write_text(json.dumps({"scene": res, "operations": ops, "create_root": create,
                                   "staged": str(staged), "response": str(resp)}))
        p = run_godot(root, ["--script", str(SCENE_TOOL), "--", str(req)], timeout=300)
        if not resp.exists():
            return {"error": "scene tool failed", "log": (p.stdout + p.stderr)[-3000:]}
        result = json.loads(resp.read_text())
        if result.get("error"):
            return result
        if ops or create:
            if _sha(target) != before:
                return {"error": "scene changed during edit; nothing written"}
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_name(f".{target.name}.gda-{uuid.uuid4().hex}.tmp")
            tmp_target.write_bytes(staged.read_bytes())
            os.replace(tmp_target, target)
    result["scene"] = res
    result["hash"] = _sha(target)
    if ops or create:
        result["import"] = import_project(root)
        if editor_open:  # keep the daemon editor's copy in sync with the file we just wrote
            result["editor_reloaded"] = daemon.editor_rpc(root, {"cmd": "reload", "scene": res},
                                                          autostart=False).get("reloaded")
    return result


def cmd_scene(args):
    root = project.find_root(args.project)
    if args.action == "build":
        return _scene_build(root, args)
    if args.action == "show":
        r = scene_edit(root, args.script, [])
    else:
        ops = args.ops or "[]"
        if ops.startswith("@"):
            ops = Path(ops[1:]).read_text()
        try:
            ops_list = json.loads(ops)
        except json.JSONDecodeError as e:
            raise SystemExit(f"--ops is not JSON: {e}")
        r = scene_edit(root, args.script, ops_list if isinstance(ops_list, list) else [ops_list],
                       args.expect, args.create)
    print(json.dumps(r, indent=1))
    sys.exit(1 if r.get("error") else 0)
