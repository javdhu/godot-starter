"""MCP stdio server: a thin adapter over the gda CLI so every agent (Claude Code,
Codex, Cursor) gets the same tools. Each tool shells out to `gda` and returns its text."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

GDA = str(Path(__file__).resolve().parents[3] / "bin" / "gda")
PROTOCOL = "2025-06-18"

P = {"type": "string", "description": "Godot project dir (or any path inside it). Default: cwd"}

TOOLS = [
    ("godot_api", "Exact Godot API for the pinned nightly: 'Class', 'Class.member' (walks inheritance), or a bare member name. "
     "Shows signature, since-version, deprecation, docs and demo usages. Use before writing any engine call you are not sure of.",
     {"symbol": {"type": "string"}, "full": {"type": "boolean"}}, ["symbol"],
     lambda a: ["api", a["symbol"]] + (["--full"] if a.get("full") else [])),
    ("godot_search", "Ranked search over the Godot class reference, manual, official demos, 4.x blog/release notes and local "
     "traps notes. corpora: comma list of api,manual,demo,blog,note.",
     {"query": {"type": "string"}, "corpora": {"type": "string"}, "n": {"type": "integer"}}, ["query"],
     lambda a: ["kb", "search", a["query"], "-n", str(a.get("n", 8))] + (["--in", a["corpora"]] if a.get("corpora") else [])),
    ("godot_doc", "Full text of one knowledgebase hit by id or key (from godot_search).",
     {"ref": {"type": "string"}}, ["ref"], lambda a: ["kb", "show", str(a["ref"])]),
    ("godot_renames", "Godot 3 -> 4 rename for an identifier, from the engine's own converter tables.",
     {"name": {"type": "string"}}, ["name"], lambda a: ["kb", "renames", a["name"]]),
    ("godot_source", "Where Class or Class.method is declared/bound/implemented in the engine C++ source.",
     {"symbol": {"type": "string"}}, ["symbol"], lambda a: ["kb", "src", a["symbol"]]),
    ("godot_check", "Type-check GDScript through the editor's language server (headless daemon, ~50 ms warm). "
     "Run after every edit. paths: files/dirs, default whole project.",
     {"project": P, "paths": {"type": "array", "items": {"type": "string"}}, "warnings": {"type": "boolean"}}, [],
     lambda a: ["check", "--project", a.get("project", ".")] + (["--warnings"] if a.get("warnings") else []) + a.get("paths", [])),
    ("godot_lint3", "Flag Godot 3 syntax/API in .gd files (yield, export var, KinematicBody, ...).",
     {"paths": {"type": "array", "items": {"type": "string"}}}, ["paths"], lambda a: ["lint3"] + a["paths"]),
    ("godot_import", "Headless import pass: regenerates .uid/.import after files are added, moved or deleted.",
     {"project": P}, [], lambda a: ["import", "--project", a.get("project", ".")]),
    ("godot_scene_build", "Run a scene generator script (extends SceneTree, saves with addons/gda/scene.gd) and import the result.",
     {"project": P, "script": {"type": "string"}}, ["script"],
     lambda a: ["scene", "build", a["script"], "--project", a.get("project", ".")]),
    ("godot_capture", "Render deterministic frames with Movie Maker; returns frame paths and a contact sheet to look at.",
     {"project": P, "scene": {"type": "string"}, "frames": {"type": "integer"}, "every": {"type": "integer"}}, [],
     lambda a: ["capture", "--project", a.get("project", "."), "--frames", str(a.get("frames", 60)),
                "--every", str(a.get("every", 0))] + (["--scene", a["scene"]] if a.get("scene") else [])),
    ("godot_run_scenario", "Run a scenario JSON (frame-exact input replay, asserts, perf budgets, screenshots). Pass/fail with details.",
     {"project": P, "scenario": {"type": "string"}}, ["scenario"],
     lambda a: ["run", a["scenario"], "--project", a.get("project", ".")]),
    ("godot_scene", "Offline .tscn access with hash checks. action show: tree + sha256. action edit: all-or-nothing op list "
     "[{op:add,path,type|scene,name,properties},{op:set,path,properties},{op:remove,path}] that requires expect=<hash "
     "from show>; create=<RootType> makes a new scene. Typed values: {\"$type\":\"Vector3\",\"value\":[x,y,z]}.",
     {"project": P, "action": {"type": "string", "enum": ["show", "edit"]}, "scene": {"type": "string"},
      "ops": {"type": "array", "items": {"type": "object"}}, "expect": {"type": "string"}, "create": {"type": "string"}},
     ["action", "scene"],
     lambda a: ["scene", a["action"], a["scene"], "--project", a.get("project", ".")]
     + (["--ops", json.dumps(a["ops"])] if a.get("ops") else []) + (["--expect", a["expect"]] if a.get("expect") else [])
     + (["--create", a["create"]] if a.get("create") else [])),
    ("godot_play", "Live game session (token-authenticated). action: start (arg 'headless'; paused/seed for stepping), "
     "stop, pause, resume, step (arg ticks: counted physics ticks, re-pauses), reset (arg seed), release (held inputs), "
     "inspect (arg 'path [prop ...]'), set (arg 'path {typed props}'), snapshot, tree (arg node path), ui, "
     "shot (arg png path), input (arg JSON events), eval (arg GDScript; scene/tree in scope), perf, log (arg since).",
     {"project": P, "action": {"type": "string", "enum": ["start", "stop", "pause", "resume", "step", "reset", "release",
                                                          "inspect", "set", "snapshot", "tree", "ui", "shot", "input",
                                                          "eval", "perf", "log"]},
      "arg": {"type": "string"}, "scene": {"type": "string"}, "paused": {"type": "boolean"}, "seed": {"type": "integer"}},
     ["action"],
     lambda a: ["play", a["action"]] + ([a["arg"]] if a.get("arg") else []) + ["--project", a.get("project", ".")]
     + (["--scene", a["scene"]] if a.get("scene") else []) + (["--paused"] if a.get("paused") else [])
     + (["--seed", str(a["seed"])] if a.get("seed") is not None else [])),
    ("godot_editor", "Live edits in the project's headless editor through its UndoRedo history; nothing hits disk until "
     "save. action: open (arg scene), scenes, tree (arg path), inspect (arg 'path [props]'), set (arg 'path {props}'), "
     "add (arg 'parent {\"type\"|\"scene\":..., \"name\":..., \"properties\":{}}'), remove (arg path), undo, redo, save, "
     "rescan, run (arg EditorScript path), eval (arg GDScript; ctx.editor = EditorInterface).",
     {"project": P, "action": {"type": "string", "enum": ["open", "scenes", "tree", "inspect", "set", "add", "remove",
                                                          "undo", "redo", "save", "rescan", "run", "eval", "ping"]},
      "arg": {"type": "string"}}, ["action"],
     lambda a: ["editor", a["action"]] + ([a["arg"]] if a.get("arg") else []) + ["--project", a.get("project", ".")]),
    ("godot_asset", "Owned 3D asset libraries by meaning. action find: query text -> ids with previews. "
     "add: query = asset ids -> copied into assets/lib and tracked. sync: restore from manifest.",
     {"project": P, "action": {"type": "string", "enum": ["find", "add", "sync"]}, "query": {"type": "string"},
      "n": {"type": "integer"}}, ["action"],
     lambda a: ["asset", a["action"]] + (a.get("query", "").split() if a["action"] == "add" else
                                        ([a["query"]] if a.get("query") else [])) +
     ["-n", str(a.get("n", 8)), "--project", a.get("project", ".")]),
]


def _call(name: str, args: dict) -> tuple[str, bool]:
    for tname, _, _, _, build in TOOLS:
        if tname == name:
            p = subprocess.run([GDA, *build(args)], capture_output=True, text=True, timeout=900,
                               cwd=args.get("project") if args.get("project") and Path(args["project"]).is_dir() else None)
            out = (p.stdout + ("\n" + p.stderr if p.stderr.strip() else "")).strip()
            return out[:60000] or "(no output)", p.returncode != 0
    return f"unknown tool {name}", True


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if method == "initialize":
            res = {"protocolVersion": msg["params"].get("protocolVersion", PROTOCOL),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "gda", "version": "0.1"},
                   "instructions": "Godot tooling pinned to the installed nightly. Look up APIs with godot_api before "
                                   "writing engine calls; run godot_check after edits; prove behaviour with godot_run_scenario."}
        elif method == "tools/list":
            res = {"tools": [{"name": n, "description": d,
                              "inputSchema": {"type": "object", "properties": props, "required": req}}
                             for n, d, props, req, _ in TOOLS]}
        elif method == "tools/call":
            text, err = _call(msg["params"]["name"], msg["params"].get("arguments") or {})
            res = {"content": [{"type": "text", "text": text}], "isError": err}
        elif method == "ping":
            res = {}
        else:
            if mid is not None:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid,
                                             "error": {"code": -32601, "message": f"no method {method}"}}) + "\n")
                sys.stdout.flush()
            continue
        if mid is not None:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
            sys.stdout.flush()


def cmd_mcp(args):
    main()
