"""gda init: new project from the template, or install gda addons into an existing project."""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

from . import engine, paths

TEMPLATE = paths.REPO / "template"
AGENT_FILES = ["AGENTS.md", "CLAUDE.md"]


def _ignore(dir_, names):
    return [n for n in names if n in (".godot", ".gda", ".DS_Store") or n.endswith(".uid")]


def _set_ini(text: str, section: str, key: str, value: str) -> str:
    """Set key=value in an INI-ish project.godot, creating the section if needed."""
    sec_re = re.compile(rf"^\[{re.escape(section)}\]\s*$", re.M)
    m = sec_re.search(text)
    line = f"{key}={value}"
    if not m:
        return text.rstrip() + f"\n\n[{section}]\n\n{line}\n"
    start = m.end()
    nxt = re.search(r"^\[", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    body = text[start:end]
    key_re = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    body = key_re.sub(line, body) if key_re.search(body) else body.rstrip() + f"\n{line}\n\n"
    return text[:start] + body + text[end:]


def install_into(root: Path):
    for sub in ("addons/gda", "addons/gda_editor"):
        dst = root / sub
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(TEMPLATE / sub, dst, ignore=_ignore)
    for f in AGENT_FILES:
        if not (root / f).exists():
            shutil.copy(TEMPLATE / f, root / f)
    pg = root / "project.godot"
    text = pg.read_text()
    text = _set_ini(text, "autoload", "GdaBridge", '"*res://addons/gda/bridge.gd"')
    m = re.search(r'^enabled=PackedStringArray\((.*)\)$', text, re.M)
    plugins = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    if "res://addons/gda_editor/plugin.cfg" not in plugins:
        plugins.append("res://addons/gda_editor/plugin.cfg")
    text = _set_ini(text, "editor_plugins", "enabled",
                    "PackedStringArray(" + ", ".join(f'"{p}"' for p in plugins) + ")")
    pg.write_text(text)


def cmd_init(args):
    dst = Path(args.path).resolve()
    if args.existing:
        if not (dst / "project.godot").exists():
            sys.exit(f"{dst} has no project.godot")
        install_into(dst)
        print(f"installed gda addons into {dst}")
        r = engine.import_project(dst)
        print("import ok" if r.get("ok") else "import errors:\n" + "\n".join(r.get("errors", [])))
        return
    if dst.exists() and any(dst.iterdir()):
        sys.exit(f"{dst} exists and is not empty")
    shutil.copytree(TEMPLATE, dst, ignore=_ignore, dirs_exist_ok=True)
    name = args.name or dst.name
    pg = dst / "project.godot"
    pg.write_text(_set_ini(pg.read_text(), "application", "config/name", f'"{name}"'))
    steps = [("setup", ["--script", "res://tools/setup_project.gd"]),
             ("scenes", ["--script", "res://tools/build_main.gd"]), ("import", ["--import"])]
    for label, extra in steps:
        p = engine.run_godot(dst, extra, timeout=900)
        errs = engine._errors(p.stdout + p.stderr)
        print(f"{label}: {'ok' if p.returncode == 0 and not errs else 'FAILED'}")
        for e in errs:
            print("  " + e)
    print(f"created {dst}\nnext: cd {dst} && gda check && gda run tests/scenarios/walk.json")
