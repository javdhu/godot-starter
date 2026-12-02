"""gda command line. Every command prints compact text for agents; --json prints machine output."""
from __future__ import annotations

import argparse
import json
import sys


def _out(args, data, text_fn):
    if args.json:
        print(json.dumps(data, indent=1, default=str))
    else:
        text_fn(data)


# ---------------------------------------------------------------- kb / api

def cmd_kb_build(args):
    from . import kb_build
    kb_build.build()


def cmd_kb_stats(args):
    from . import kb_query
    _out(args, kb_query.stats(), lambda d: print(json.dumps(d, indent=1)))


def cmd_kb_eval(args):
    from . import kb_query, paths
    cases = json.loads((paths.REPO / "kb" / "evals.json").read_text())
    r = kb_query.evaluate(cases, args.k)

    def show(r):
        for c in r["cases"]:
            print(f"{'ok ' if c['rank'] else 'MISS'} {c['rank'] or '-'}  {c['q']}" + ("" if c["rank"] else f"   top: {c['top']}"))
        print(f"hit@{r['k']} {r['hit_at_k']:.2f}  mrr {r['mrr']:.2f}  n={r['n']}")
    _out(args, r, show)


def cmd_search(args):
    from . import kb_query
    corpora = args.into.split(",") if args.into else None
    hits = kb_query.search(" ".join(args.query), corpora, args.n)

    def show(hs):
        if not hs:
            print("no hits")
        for h in hs:
            snip = " ".join((h.get("snippet") or "").split())
            print(f"[{h['id']}] {h['corpus']:6} {h['title']}  ({h['path']})\n      {snip}")
    _out(args, hits, show)


def cmd_show(args):
    from . import kb_query
    d = kb_query.show(args.ref)
    if not d:
        sys.exit(f"no doc {args.ref}")
    _out(args, d, lambda d: print(f"# {d['title']}\n{d['key']}  {d['path']}\n\n{d['body']}"))


def cmd_api(args):
    from . import kb_query
    d = kb_query.lookup(args.symbol)

    def show(d):
        if "error" in d:
            print(d["error"])
            if d.get("suggest"):
                print("did you mean: " + ", ".join(d["suggest"]))
            sys.exit(1)
        if d["kind"] == "class":
            c, s = d["class"], d["sym"]
            print(f"class {c['name']}  ({' > '.join(d['chain'])})  since {s['since']}"
                  + (f"  [{s['status']}]" if s["status"] else ""))
            print(c["brief"])
            if d["children"]:
                print(f"subclasses: {', '.join(d['children'][:20])}" + (" …" if len(d["children"]) > 20 else ""))
            kind = None
            for m in d["members"]:
                if args.kind and m["kind"] != args.kind:
                    continue
                if m["kind"] != kind:
                    kind = m["kind"]
                    print(f"\n{kind}s:")
                flag = "" if m["since"] in ("4.0",) else f"  (since {m['since']})"
                st = f"  [{m['status']}]" if m["status"] else ""
                print(f"  {m['signature']}{flag}{st}")
            if args.full:
                print("\n" + kb_query._body(s["doc_id"]))
            if d["usage"]:
                print("\nused in demos:")
                for u in d["usage"]:
                    print(f"  {u['path']}:{u['line']}  {u['text']}")
        elif d["kind"] == "member":
            for r, body in zip(d["rows"], d["bodies"]):
                inh = f"  (inherited from {r['class']})" if r["class"] != d["query_class"] else ""
                print(f"{r['class']}.{r['name']}  {r['kind']}  since {r['since']}{inh}")
                print(body)
                print()
            if d["usage"]:
                print("used in demos:")
                for u in d["usage"]:
                    print(f"  {u['path']}:{u['line']}  {u['text']}")
        else:
            for r in d["rows"]:
                print(f"{r['key']}: {r['signature']}  since {r['since']}" + (f"  [{r['status']}]" if r["status"] else ""))
    _out(args, d, show)


def cmd_renames(args):
    from . import kb_query
    rows = kb_query.renames(args.name, args.reverse)

    def show(rows):
        if not rows:
            print(f"no 3->4 rename recorded for {args.name}")
        for r in rows:
            flag = "" if r["enabled"] else "  [disabled in converter: not a safe automatic rename]"
            note = f"  // {r['note']}" if r["note"] else ""
            print(f"{r['table_name']}: {r['old']} -> {r['new']}{flag}{note}")
    _out(args, rows, show)


def cmd_src(args):
    from . import kb_query
    d = kb_query.source(args.symbol)

    def show(d):
        print(f"{d['class']} declared: " + ("; ".join(d["declared"]) or "not found"))
        for h in d.get("hits", []):
            print("  " + h)
    _out(args, d, show)


def cmd_lint3(args):
    from . import lint3
    findings = lint3.lint_paths(args.paths)

    def show(fs):
        for f in fs:
            print(f"{f['path']}:{f['line']}: {f['rule']}: {f['message']}")
        print(f"{len(fs)} Godot 3 pattern(s)")
    _out(args, findings, show)
    sys.exit(1 if findings else 0)


# ---------------------------------------------------------------- engine-side

def _lazy(module, fn):
    def run(args):
        import importlib
        return getattr(importlib.import_module(f"gda.{module}"), fn)(args)
    return run


def main(argv=None):
    p = argparse.ArgumentParser(prog="gda", description="Agent tooling for Godot (pinned to the nightly in use).")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)

    kb = sub.add_parser("kb", help="knowledgebase").add_subparsers(dest="kbcmd", required=True)
    kb.add_parser("build", help="rebuild the index from ~/.local/share/godot-kb/src").set_defaults(fn=cmd_kb_build)
    kb.add_parser("stats").set_defaults(fn=cmd_kb_stats)
    kb.add_parser("embed", help="add dense vectors via the EmbeddingGemma service (local or GDA_EMBED_HOST)").set_defaults(
        fn=lambda a: __import__("gda.vectors", fromlist=["build"]).build())
    s = kb.add_parser("eval", help="retrieval eval against kb/evals.json")
    s.add_argument("-k", type=int, default=5)
    s.set_defaults(fn=cmd_kb_eval)
    s = kb.add_parser("search", help="ranked search over api, manual, demos, blog, notes")
    s.add_argument("query", nargs="+")
    s.add_argument("--in", dest="into", help="comma list: api,manual,demo,blog,note")
    s.add_argument("-n", type=int, default=10)
    s.set_defaults(fn=cmd_search)
    s = kb.add_parser("show", help="print one doc by id or key")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_show)
    s = kb.add_parser("renames", help="Godot 3 -> 4 renames from the engine converter tables")
    s.add_argument("name")
    s.add_argument("--reverse", action="store_true", help="look up by the Godot 4 name")
    s.set_defaults(fn=cmd_renames)
    s = kb.add_parser("src", help="where Class or Class.method lives in the engine source")
    s.add_argument("symbol")
    s.set_defaults(fn=cmd_src)

    s = sub.add_parser("api", help="exact API: Class, Class.member, or bare member name")
    s.add_argument("symbol")
    s.add_argument("--full", action="store_true", help="include the class description")
    s.add_argument("--kind", help="filter class members: method member signal constant ...")
    s.set_defaults(fn=cmd_api)

    s = sub.add_parser("lint3", help="flag Godot 3 API and syntax in .gd files")
    s.add_argument("paths", nargs="+")
    s.set_defaults(fn=cmd_lint3)

    s = sub.add_parser("check", help="parse/type-check scripts via the GDScript LSP (daemon) or --check-only")
    s.add_argument("paths", nargs="*", help="files or dirs (default: whole project)")
    s.add_argument("--project", default=".")
    s.add_argument("--warnings", action="store_true", help="include warnings")
    s.set_defaults(fn=_lazy("engine", "cmd_check"))

    s = sub.add_parser("daemon", help="headless editor per project: LSP + editor bridge")
    s.add_argument("action", choices=["start", "stop", "status"])
    s.add_argument("--project", default=".")
    s.set_defaults(fn=_lazy("daemon", "cmd_daemon"))

    s = sub.add_parser("nightly", help="install the newest green Godot master build and rebuild the KB")
    s.add_argument("action", choices=["update", "status"])
    s.add_argument("--offline", action="store_true")
    s.add_argument("--binary-only", action="store_true", help="install the build, skip sources and KB")
    s.set_defaults(fn=_lazy("nightly", "cmd_nightly"))

    sub.add_parser("mcp", help="MCP stdio server exposing gda as tools").set_defaults(fn=_lazy("mcp", "cmd_mcp"))

    s = sub.add_parser("lsp", help="stdio GDScript LSP (starts the daemon); for Claude Code / editors")
    s.add_argument("--project", default=".")
    s.set_defaults(fn=_lazy("daemon", "cmd_lsp"))

    s = sub.add_parser("init", help="create a project from the template, or add gda addons to an existing one")
    s.add_argument("path")
    s.add_argument("--name")
    s.add_argument("--existing", action="store_true", help="only install addons/settings into an existing project")
    s.set_defaults(fn=_lazy("init", "cmd_init"))

    s = sub.add_parser("editor", help="live edits in the daemon editor (undoable; save explicitly)")
    s.add_argument("action", choices=["open", "scenes", "tree", "inspect", "set", "add", "remove", "undo", "redo",
                                      "save", "rescan", "run", "eval", "ping"])
    s.add_argument("arg", nargs="?", help="open: scene; tree/inspect/remove: 'path [props]'; set: 'path {props}'; "
                   "add: 'parent {\"type\"|\"scene\", \"name\", \"properties\"}'; run: EditorScript; eval: code")
    s.add_argument("--project", default=".")
    s.set_defaults(fn=_lazy("daemon", "cmd_editor"))

    s = sub.add_parser("import", help="headless import pass (regenerates .uid, .import)")
    s.add_argument("--project", default=".")
    s.set_defaults(fn=_lazy("engine", "cmd_import"))

    s = sub.add_parser("scene", help="build scenes from generators; show/edit .tscn files offline with hash checks")
    s.add_argument("action", choices=["build", "show", "edit"])
    s.add_argument("script", help="build: generator script; show/edit: scene (.tscn)")
    s.add_argument("--ops", help="edit: JSON op list or @file (add/set/remove)")
    s.add_argument("--expect", help="edit: hash from `gda scene show` (required for edits)")
    s.add_argument("--create", metavar="ROOT_TYPE", help="edit: create a new scene with this root node type")
    s.add_argument("--project", default=".")
    s.set_defaults(fn=_lazy("engine", "cmd_scene"))

    s = sub.add_parser("capture", help="render deterministic frames with Movie Maker")
    s.add_argument("--project", default=".")
    s.add_argument("--scene", help="scene to run (default: main scene)")
    s.add_argument("--frames", type=int, default=60)
    s.add_argument("--fps", type=int, default=30)
    s.add_argument("--every", type=int, default=0, help="keep every Nth frame (0 = last only + contact sheet)")
    s.add_argument("--out", default=".gda/capture")
    s.add_argument("--resolution", default="1280x720")
    s.set_defaults(fn=_lazy("engine", "cmd_capture"))

    s = sub.add_parser("run", help="run a scenario: input replay + assertions + perf budget")
    s.add_argument("scenario", help="path to scenario .json")
    s.add_argument("--project", default=".")
    s.add_argument("--frames-out", help="also capture frames to this dir")
    s.set_defaults(fn=_lazy("scenario", "cmd_run"))

    s = sub.add_parser("play", help="live game session through the runtime bridge")
    s.add_argument("action", choices=["start", "stop", "tree", "ui", "shot", "input", "eval", "perf", "log",
                                      "pause", "resume", "step", "reset", "release", "inspect", "set", "snapshot"])
    s.add_argument("arg", nargs="?", help="start: 'headless'; step: ticks; reset: seed; input: JSON events; "
                   "eval: GDScript; inspect: 'path [prop ...]'; set: 'path {json}'; shot: png path; log: since")
    s.add_argument("--project", default=".")
    s.add_argument("--scene")
    s.add_argument("--paused", action="store_true", help="start paused (then step N physics ticks)")
    s.add_argument("--seed", type=int)
    s.set_defaults(fn=_lazy("play", "cmd_play"))

    s = sub.add_parser("asset", help="find assets in owned libraries by meaning; add, sync; import USD (UsdPhysics) assets",
                       description="find QUERY: search `know`. add REF...: copy into assets/lib + manifest (REF is asset:<id> "
                       "or a path under ~/Archives/assets; a glb's .physics.json comes along). sync: restore from the manifest. "
                       "import-usd SRC [OUT]: convert a USD asset (dir or root .usd) to OUT/<name>.glb + <name>.physics.json "
                       "(default OUT: ./<name>) for addons/simready.")
    s.add_argument("action", choices=["find", "add", "sync", "import-usd"])
    s.add_argument("query", nargs="*")
    s.add_argument("-n", type=int, default=8)
    s.add_argument("--project", default=".")
    s.add_argument("--name", help="import-usd: output name (default: the asset directory's name)")
    s.add_argument("--max-texture", type=int, default=1024, help="import-usd: longest texture side in px")
    s.add_argument("--decompose", choices=["coacd", "hulls"], default="coacd",
                   help="import-usd: concave colliders by CoACD or by connected-component hulls")
    s.add_argument("--threshold", type=float, default=0.08, help="import-usd: CoACD concavity threshold")
    s.add_argument("--max-hulls", type=int, default=16, help="import-usd: hulls per collider at most")
    s.add_argument("--max-triangles", type=int, default=60000,
                   help="import-usd: simplify visual meshes to about this many triangles (0: keep all)")
    s.set_defaults(fn=_lazy("assets", "cmd_asset"))

    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
