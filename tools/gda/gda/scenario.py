"""Deterministic scenario runs: the GdaBridge autoload replays inputs frame-exact,
evaluates asserts, samples perf and writes a result file; we launch and report."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import engine, paths, project


def run(root: Path, scenario: Path, frames_out: Path | None = None) -> dict:
    spec = json.loads(scenario.read_text())
    out_dir = project.state_dir(root) / "runs" / scenario.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    result_file = out_dir / "result.json"
    result_file.unlink(missing_ok=True)
    wants_pixels = frames_out is not None or any("shot" in s for s in spec.get("steps", []))
    env = os.environ | {"GDA_SCENARIO": str(scenario.resolve()), "GDA_SCENARIO_OUT": str(result_file),
                        "GDA_SHOT_DIR": str(out_dir)}
    fps = int(spec.get("fps", 60))
    frames = int(spec.get("frames", 120)) + 30
    t0 = time.time()
    if frames_out is not None:
        cap = engine.capture(root, spec.get("scene"), frames, fps, frames_out, spec.get("resolution", "1280x720"),
                             every=int(spec.get("every", 10)), env=env)
        code, log = cap["exit"], "\n".join(cap["errors"])
    else:
        args = (paths.display_prefix() if wants_pixels else []) + [paths.godot_bin()] + \
               ([] if wants_pixels else ["--headless"]) + \
               ["--path", str(root), "--fixed-fps", str(fps), "--audio-driver", "Dummy"] + paths.xr_args()
        if wants_pixels and sys.platform == "darwin":
            args += ["--position", "-4000,-4000", "--resolution", spec.get("resolution", "1280x720")]
        if spec.get("scene"):
            args.append(spec["scene"])
        p = subprocess.run(args, capture_output=True, text=True, env=env, timeout=max(120, frames // 20))
        code, log = p.returncode, p.stdout + p.stderr
    if not result_file.exists():
        return {"pass": False, "error": f"no result (exit {code}); is GdaBridge autoloaded?", "log": log[-3000:]}
    r = json.loads(result_file.read_text())
    r["seconds"] = round(time.time() - t0, 1)
    r["result_file"] = str(result_file)
    return r


def cmd_run(args):
    root = project.find_root(args.project)
    sc = Path(args.scenario)
    sc = sc if sc.is_absolute() or sc.exists() else root / sc
    r = run(root, sc.resolve(), Path(args.frames_out).resolve() if args.frames_out else None)
    if args.json:
        print(json.dumps(r, indent=1))
    else:
        if "error" in r:
            print(r["error"])
            print(r.get("log", ""))
        for a in r.get("asserts", []):
            print(f"{'PASS' if a['pass'] else 'FAIL'} @{a['frame']} {a['msg'] or a['expr']}"
                  + ("" if a["pass"] else f"  (value={a['value']!r} {a.get('error', '')})"))
        for e in r.get("evals", []):
            print(f"eval @{e['frame']}: {json.dumps(e.get('value')) if e.get('ok') else e.get('error')}")
        for s in r.get("shots", []):
            print(f"shot {s.get('name')}: {s.get('path') if s.get('ok') else s.get('error')}")
        for b in r.get("budget_failures", []):
            print(f"BUDGET {b}")
        for e in r.get("errors", []):
            print(f"ENGINE {e}")
        perf = r.get("perf", {})
        if perf:
            print("perf p95: " + ", ".join(f"{k}={v['p95']:.2f}" for k, v in perf.items()))
        print(f"{'PASS' if r.get('pass') else 'FAIL'}  {r.get('frames', '?')} frames  {r.get('seconds')}s  {r.get('result_file', '')}")
    sys.exit(0 if r.get("pass") else 1)
