"""End-to-end check of gda against real Godot processes (the godot-agent arena checks, on gda).
Run: tools/gda/.venv/bin/python tools/gda/tests/integration.py [--no-render]
Creates a fresh project from template/, exercises every bridge, prints PASS/FAIL per check."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

GDA = str(Path(__file__).resolve().parents[3] / "bin" / "gda")
RENDER = "--no-render" not in sys.argv
results: list[tuple[str, bool, str]] = []


def gda(*args, ok=True, cwd=None) -> dict | str:
    p = subprocess.run([GDA, "--json", *args], capture_output=True, text=True, cwd=cwd, timeout=600)
    out = p.stdout.strip()
    if ok and p.returncode != 0:
        raise AssertionError(f"gda {' '.join(args)} failed ({p.returncode}): {out[-800:]} {p.stderr[-800:]}")
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return out


def check(name: str, cond: bool, detail=""):
    results.append((name, bool(cond), str(detail)[:300]))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + ("" if cond else f"   {detail}"), flush=True)


def vec(d) -> list[float]:
    return d["value"] if isinstance(d, dict) else d


def main():
    tmp = Path(tempfile.mkdtemp(prefix="gda-it-"))
    proj = tmp / "arena"
    subprocess.run([GDA, "init", str(proj)], check=True, capture_output=True, timeout=900)
    P = ["--project", str(proj)]
    try:
        r = gda("check", *P, ok=False)
        check("check: fresh template has no diagnostics", r == [], r)

        # ---- offline scene edits with hash checks
        show = gda("scene", "show", "scenes/main.tscn", *P)
        h0 = show["hash"]
        check("scene show: tree + hash", show["tree"]["name"] == "Main" and len(h0) == 64, show.get("tree", {}).get("name"))
        add = [{"op": "add", "path": ".", "type": "Area3D", "name": "Pickup",
                "properties": {"position": {"$type": "Vector3", "value": [3, 0.5, -2]}}},
               {"op": "add", "path": "Pickup", "type": "CollisionShape3D", "name": "Shape"}]
        r = gda("scene", "edit", "scenes/main.tscn", "--ops", json.dumps(add), *P, ok=False)
        check("scene edit: refused without --expect", "error" in r, r)
        r = gda("scene", "edit", "scenes/main.tscn", "--ops", json.dumps(add), "--expect", "0" * 64, *P, ok=False)
        check("scene edit: refused on stale hash", "error" in r, r)
        r = gda("scene", "edit", "scenes/main.tscn", "--ops", json.dumps(add), "--expect", h0, *P)
        h1 = r["hash"]
        names = [c["name"] for c in r["tree"]["children"]]
        check("scene edit: batched add with typed Vector3 saved", "Pickup" in names and h1 != h0, names)
        bad = [{"op": "set", "path": "Pickup", "properties": {"monitoring": False}},
               {"op": "set", "path": "Pickup", "properties": {"position": "not a vector"}}]
        r = gda("scene", "edit", "scenes/main.tscn", "--ops", json.dumps(bad), "--expect", h1, *P, ok=False)
        after = gda("scene", "show", "scenes/main.tscn", *P)["hash"]
        check("scene edit: failing batch writes nothing", "error" in r and after == h1, r)
        r = gda("scene", "edit", "scenes/marker.tscn", "--create", "Node3D",
                "--ops", json.dumps([{"op": "add", "path": ".", "type": "MeshInstance3D", "name": "Mesh"}]), *P)
        check("scene edit: --create new scene", (proj / "scenes/marker.tscn").exists(), r.get("error"))

        # ---- live runtime: paused, counted stepping, typed set, input, reset, auth
        gda("play", "start", "headless", "--paused", "--seed", "7", *P)
        p0 = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        r = gda("play", "step", "30", *P)
        check("step: exactly 30 physics ticks, re-paused", r["ticks"] == 30 and r["paused"], r)
        p1 = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        check("step: gravity moved the paused player only while stepping", p1[1] < p0[1], (p0, p1))
        p1b = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        check("pause: no motion between steps", p1b == p1, (p1, p1b))
        r = gda("play", "set", 'Player {"speed": 12}', *P)
        check("set: int coerced to float property", r["properties"]["speed"] == 12.0, r)
        r = gda("play", "set", 'Player {"speed": "fast"}', *P, ok=False)
        check("set: wrong type rejected", r.get("ok") is False, r)
        r = gda("play", "set", 'Player {"name": "X"}', *P, ok=False)
        check("set: protected property rejected", r.get("ok") is False, r)
        gda("play", "step", "40", *P)  # land
        gda("play", "input", json.dumps({"type": "action", "name": "move_right", "pressed": True}), *P)
        gda("play", "step", "30", *P)
        gda("play", "release", *P)
        p2 = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        check("input: held action moves player at speed 12 for 30 ticks (6 m)", 5.9 < p2[0] - p1[0] < 6.1, (p1, p2))
        gda("play", "step", "10", *P)
        p3 = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        check("release_inputs: player stops", abs(p3[0] - p2[0]) < 0.05, (p2, p3))
        r = gda("play", "reset", "7", *P)
        p4 = vec(gda("play", "inspect", "Player global_position", *P)["properties"]["global_position"])
        check("reset: scene reloaded paused at spawn", r["paused"] and p4 == p0, (p0, p4))
        st = json.loads((proj / ".gda/play.json").read_text())
        s = socket.create_connection(("127.0.0.1", st["port"]), timeout=5)
        s.sendall(b'{"cmd":"ping","token":"wrong-token-wrong-token"}\n')
        reply = s.recv(4096)
        check("auth: wrong token refused and dropped", b"bad token" in reply, reply)
        check("auth: state file is 0600", oct((proj / ".gda/play.json").stat().st_mode & 0o777) == "0o600")
        gda("play", "stop", *P)

        # ---- live editor edits with undo/redo
        r = gda("editor", "open", "scenes/main.tscn", *P)
        check("editor: open scene", r.get("scene") == "res://scenes/main.tscn", r)
        r = gda("editor", "add", '. {"type": "Node3D", "name": "Marker", "properties": {"position": {"$type": "Vector3", "value": [1, 2, 3]}}}', *P)
        check("editor: add node", r.get("added") == "Marker", r)
        h_open = gda("scene", "show", "scenes/main.tscn", *P)["hash"]
        r = gda("scene", "edit", "scenes/main.tscn", "--expect", h_open,
                "--ops", json.dumps([{"op": "remove", "path": "Pickup"}]), *P, ok=False)
        check("scene edit: refused while the editor has unsaved edits to it", "unsaved edits" in str(r), r)
        tree = gda("editor", "tree", *P)["tree"]
        has = lambda t, n: any(c["name"] == n for c in t.get("children", []))
        gda("editor", "undo", *P)
        t_undo = gda("editor", "tree", *P)["tree"]
        gda("editor", "redo", *P)
        t_redo = gda("editor", "tree", *P)["tree"]
        check("editor: undo removes, redo restores", has(tree, "Marker") and not has(t_undo, "Marker") and has(t_redo, "Marker"))
        r = gda("editor", "set", 'Marker {"visible": false}', *P)
        check("editor: typed set", r["properties"]["visible"] is False, r)
        gda("editor", "remove", "Wall", *P)
        gda("editor", "undo", *P)
        t = gda("editor", "tree", *P)["tree"]
        wall = next((c for c in t["children"] if c["name"] == "Wall"), {})
        check("editor: remove + undo keeps subtree", [c["name"] for c in wall.get("children", [])] == ["Collision", "Mesh"], wall)
        gda("editor", "save", *P)
        txt = (proj / "scenes/main.tscn").read_text()
        check("editor: save writes Marker and keeps Wall children",
              'name="Marker"' in txt and 'parent="Wall"' in txt, "")
        r = gda("scene", "edit", "scenes/main.tscn", "--expect", gda("scene", "show", "scenes/main.tscn", *P)["hash"],
                "--ops", json.dumps([{"op": "remove", "path": "Marker"}]), *P, ok=False)
        t2 = gda("editor", "tree", *P)["tree"]
        check("scene edit after save: written and the open editor reloads it",
              not r.get("error") and r.get("editor_reloaded") and not has(t2, "Marker") and has(t2, "Wall"), r.get("error"))
        gda("daemon", "stop", *P)

        # ---- rendered
        if RENDER:
            gda("play", "start", *P)
            shot = proj / ".gda/it.png"
            r = gda("play", "shot", str(shot), *P)
            check("render: live screenshot", r.get("ok") and shot.exists() and shot.stat().st_size > 10000, r)
            gda("play", "stop", *P)
        r = gda("run", "tests/scenarios/walk.json", *P, ok=False)
        check("scenario: walk passes", r.get("pass") is True, {k: r.get(k) for k in ("asserts", "budget_failures", "error")})
    finally:
        subprocess.run([GDA, "play", "stop", "--project", str(proj)], capture_output=True)
        subprocess.run([GDA, "daemon", "stop", "--project", str(proj)], capture_output=True)
    fails = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} passed  ({proj})")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
