"""Live game session driven through the GdaBridge autoload (token-authenticated loopback TCP)."""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import bridge_client, paths, project


def start(root: Path, scene: str | None, headless: bool, paused: bool = False, seed: int | None = None) -> dict:
    st = project.read_state(root, "play")
    if st:
        return st
    port = project.port_for(root, "bridge")
    token = secrets.token_hex(24)
    log = project.state_dir(root) / "play.log"
    cmd = ([] if headless else paths.display_prefix()) + [paths.godot_bin()] + \
        (["--headless"] if headless else []) + ["--path", str(root)] + paths.xr_args()
    if not headless and sys.platform == "darwin":
        cmd += ["--position", "-4000,-4000"]
    if scene:
        cmd.append(project.res_path(root, scene))
    env = os.environ | {"GDA_BRIDGE_PORT": str(port), "GDA_BRIDGE_TOKEN": token,
                        "GDA_PAUSED": "1" if paused else "0"}
    if seed is not None:
        env["GDA_SEED"] = str(seed)
    proc = subprocess.Popen(cmd, stdout=open(log, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=env, start_new_session=True)
    st = {"pid": proc.pid, "port": port, "token": token, "log": str(log), "headless": headless}
    project.write_state(root, "play", st)
    os.chmod(project.state_dir(root) / "play.json", 0o600)
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return st
        except OSError:
            if proc.poll() is not None:
                project.clear_state(root, "play")
                raise SystemExit(f"game exited (code {proc.returncode}); see {log}:\n" + Path(log).read_text()[-2000:])
            time.sleep(0.2)
    raise SystemExit(f"bridge did not come up; is GdaBridge autoloaded? see {log}")


def call(root: Path, req: dict, timeout: float = 120) -> dict:
    st = project.read_state(root, "play")
    if not st:
        raise SystemExit("no live session; `gda play start` first")
    return bridge_client.call(st["port"], req | {"token": st["token"]}, timeout)


def _json_arg(arg: str | None, default):
    if not arg:
        return default
    try:
        return json.loads(arg)
    except json.JSONDecodeError as e:
        raise SystemExit(f"argument is not JSON: {e}")


def cmd_play(args):
    root = project.find_root(args.project)
    a = args.action
    if a == "start":
        st = start(root, args.scene, headless=(args.arg == "headless"), paused=args.paused, seed=args.seed)
        print(json.dumps({k: v for k, v in st.items() if k != "token"}) if args.json
              else f"playing pid {st['pid']} bridge :{st['port']}" + ("  (paused)" if args.paused else ""))
        return
    if a == "stop":
        project.clear_state(root, "play")
        print("stopped")
        return
    if a == "tree":
        req = {"cmd": "tree", "path": args.arg or "/root", "depth": 4}
    elif a == "ui":
        req = {"cmd": "ui"}
    elif a == "shot":
        out = Path(args.arg or root / ".gda/shot.png").resolve()
        req = {"cmd": "shot", "path": str(out)}
    elif a == "input":
        ev = _json_arg(args.arg, [])
        req = {"cmd": "input", "events": ev if isinstance(ev, list) else [ev]}
    elif a == "eval":
        req = {"cmd": "eval", "code": args.arg or ""}
    elif a == "perf":
        req = {"cmd": "perf"}
    elif a in ("pause", "resume"):
        req = {"cmd": "pause", "on": a == "pause"}
    elif a == "step":
        req = {"cmd": "step", "ticks": int(args.arg or 1)}
    elif a == "reset":
        req = {"cmd": "reset"} | ({"seed": int(args.arg)} if args.arg else {})
    elif a == "release":
        req = {"cmd": "release_inputs"}
    elif a == "inspect":
        path, _, props = (args.arg or ".").partition(" ")
        req = {"cmd": "inspect", "path": path, "properties": props.split() if props else []}
    elif a == "set":
        path, _, body = (args.arg or "").partition(" ")
        req = {"cmd": "set", "path": path, "properties": _json_arg(body, {})}
    elif a == "snapshot":
        req = {"cmd": "snapshot"}
    else:
        req = {"cmd": "log", "since": int(args.arg or 0)}
    r = call(root, req)
    if args.json or a in ("tree", "ui", "perf", "inspect", "set", "snapshot"):
        print(json.dumps(r, indent=1))
    elif a == "log":
        print("\n".join(r.get("lines", [])))
        print(f"(next: {r.get('next')})", file=sys.stderr)
    elif a == "eval":
        print(json.dumps(r.get("value")) if r.get("ok") else "error: " + r.get("error", "") +
              ("\n" + "\n".join(r.get("engine", [])) if r.get("engine") else ""))
    else:
        print(json.dumps(r))
    sys.exit(0 if r.get("ok", True) else 1)
