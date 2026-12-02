"""One headless Godot editor per project: serves the GDScript LSP and, when the
project has addons/gda_editor enabled, an editor RPC port (rescan, run EditorScript, eval)."""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import paths, project


def start(root: Path, quiet=False) -> dict:
    st = project.read_state(root, "daemon")
    if st:
        newest = max((f.stat().st_mtime for f in (root / "addons").rglob("*.gd")), default=0)
        if newest <= st["started"] and (root / "project.godot").stat().st_mtime <= st["started"]:
            return st
        project.clear_state(root, "daemon")  # addons or settings changed: editor holds stale copies
        time.sleep(0.5)
    lsp_port = project.port_for(root, "lsp")
    editor_port = project.port_for(root, "editor")
    log = project.state_dir(root) / "daemon.log"
    token = secrets.token_hex(24)
    env = os.environ | {"GDA_EDITOR_PORT": str(editor_port), "GDA_EDITOR_TOKEN": token}
    proc = subprocess.Popen([paths.godot_bin(), "--headless", "--editor", "--path", str(root),
                             "--lsp-port", str(lsp_port)],
                            stdout=open(log, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            env=env, start_new_session=True)
    st = {"pid": proc.pid, "lsp_port": lsp_port, "editor_port": editor_port, "token": token, "log": str(log),
          "godot": paths.godot_bin(), "started": time.time()}
    project.write_state(root, "daemon", st)
    os.chmod(project.state_dir(root) / "daemon.json", 0o600)
    # wait for LSP
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", lsp_port), timeout=1).close()
            break
        except OSError:
            if proc.poll() is not None:
                project.clear_state(root, "daemon")
                raise SystemExit(f"godot editor exited; see {log}")
            time.sleep(0.3)
    if not quiet:
        print(f"daemon pid {proc.pid}  lsp :{lsp_port}  editor :{editor_port}  log {log}", file=sys.stderr)
    return st


def editor_rpc(root: Path, cmd: dict, timeout=60, autostart=True) -> dict:
    st = start(root, quiet=True) if autostart else project.read_state(root, "daemon")
    if not st:
        raise SystemExit("daemon not running")
    deadline = time.time() + 30  # the plugin opens its port after the editor finishes loading
    while True:
        try:
            s = socket.create_connection(("127.0.0.1", st["editor_port"]), timeout=5)
            break
        except OSError:
            if time.time() > deadline:
                raise SystemExit("editor RPC not reachable: enable addons/gda_editor in this project (gda init does it)")
            time.sleep(0.3)
    s.settimeout(timeout)
    s.sendall((json.dumps(cmd | {"token": st["token"]}) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        d = s.recv(1 << 16)
        if not d:
            break
        buf += d
    return json.loads(buf or b"{}")


def cmd_daemon(args):
    root = project.find_root(args.project)
    if args.action == "start":
        st = start(root)
        print(json.dumps(st) if args.json else f"running pid {st['pid']} lsp :{st['lsp_port']}")
    elif args.action == "stop":
        project.clear_state(root, "daemon")
        print("stopped")
    else:
        st = project.read_state(root, "daemon")
        st = {k: v for k, v in (st or {}).items() if k != "token"}
        print(json.dumps(st) if args.json else (f"running pid {st['pid']} lsp :{st['lsp_port']}" if st else "not running"))


def cmd_editor(args):
    """Live edits in the daemon's editor, through its UndoRedo history. Save explicitly."""
    root = project.find_root(args.project)
    a, arg = args.action, args.arg
    req: dict = {"cmd": a}
    if a == "open":
        req["scene"] = project.res_path(root, arg) if arg else ""
    elif a in ("tree", "inspect", "remove"):
        path, _, rest = (arg or ".").partition(" ")
        req["path"] = path
        if a == "inspect" and rest:
            req["properties"] = rest.split()
    elif a in ("set", "add"):
        path, _, body = (arg or "").partition(" ")
        req["path"] = path or "."
        try:
            req |= {"properties": json.loads(body or "{}")} if a == "set" else json.loads(body or "{}")
        except json.JSONDecodeError as e:
            raise SystemExit(f"bad JSON: {e}")
    elif a == "eval":
        req["code"] = arg or ""
    elif a == "run":
        req["path"] = project.res_path(root, arg)
    r = editor_rpc(root, req)
    print(json.dumps(r, indent=1))
    sys.exit(0 if r.get("ok") else 1)


def cmd_lsp(args):
    """stdio LSP for editors / Claude Code: ensures the daemon, then bridges."""
    from . import lsp
    root = project.find_root(args.project)
    st = start(root, quiet=True)
    lsp.bridge(st["lsp_port"])
