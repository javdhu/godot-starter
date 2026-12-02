"""Flag Godot 3 API and syntax in GDScript, using the engine's own 3->4 tables
plus syntax rules the converter handles with regexes."""
from __future__ import annotations

import re
from pathlib import Path

from . import project

from . import kb_query

SYNTAX = [
    (r"\byield\s*\(", "yield", "use `await obj.signal` (Godot 4 has no yield)"),
    (r"^\s*export(\s*\(.*?\))?\s+var\b", "export", "use `@export var` (with @export_range etc. for hints)"),
    (r"^\s*onready\s+var\b", "onready", "use `@onready var`"),
    (r"^tool\s*$", "tool", "use `@tool`"),
    (r"\bsetget\b", "setget", "use `var x: set = setter, get = getter` or inline set/get blocks"),
    (r"\.connect\(\s*\"[^\"]+\"\s*,\s*self\s*,\s*\"", "connect3", "use `signal_name.connect(callable)`"),
    (r"\bfuncref\s*\(", "funcref", "use a Callable: `Callable(obj, \"m\")` or `obj.m`"),
    (r"^\s*(master|puppet|remote|remotesync|mastersync|puppetsync)\s+func\b", "rpc3", "use `@rpc(...)` annotations"),
    (r"\.instance\(\s*\)", "instance", "use `instantiate()`"),
    (r"\bmove_and_slide\s*\(\s*[^)\s]", "move_and_slide_args",
     "Godot 4 move_and_slide() takes no args; set `velocity` and `up_direction` first"),
    (r"\bFile\.new\(\)|\bDirectory\.new\(\)", "file_api", "use FileAccess.open() / DirAccess.open()"),
    (r"\bOS\.get_ticks_(msec|usec)\b", "os_ticks", "use Time.get_ticks_msec()/usec()"),
    (r"\bchange_scene\s*\(", "change_scene", "use change_scene_to_file() or change_scene_to_packed()"),
    (r"\bdeg2rad\b|\brad2deg\b|\bstepify\b|\brand_range\b|\blinear2db\b|\bdb2linear\b", "renamed_global",
     "renamed global function; see `gda kb renames <name>`"),
    (r"\bPool(Byte|Int|Real|String|Vector2|Vector3|Color)Array\b", "pool_array", "use Packed*Array"),
]


def _code_part(line: str) -> str:
    """Drop comments and string contents so identifiers inside them don't trigger."""
    out, q = [], None
    i = 0
    while i < len(line):
        ch = line[i]
        if q:
            if ch == "\\":
                i += 2
                continue
            if ch == q:
                q = None
                out.append(ch)
            else:
                out.append(" ")
        elif ch in "\"'":
            q = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
        i += 1
    return "".join(out)


_tables = None


def _load():
    global _tables
    if _tables is not None:
        return _tables
    d = kb_query.db()
    classes4 = {r[0] for r in d.execute("SELECT name FROM class")}
    names4 = {r[0] for r in d.execute("SELECT DISTINCT name FROM sym WHERE name IS NOT NULL")}
    cls = {}
    for old, new in d.execute("SELECT old, new FROM renames WHERE table_name='class_renames' AND enabled=1"):
        if old not in classes4:
            cls[old] = new
    funcs = {}
    for old, new in d.execute("SELECT old, new FROM renames WHERE table_name='gdscript_function_renames' AND enabled=1"):
        if old not in names4:
            funcs[old] = new
    _tables = (cls, funcs)
    return _tables


def lint_text(path: str, text: str) -> list[dict]:
    cls, funcs = _load()
    cls_re = re.compile(r"\b(" + "|".join(map(re.escape, sorted(cls, key=len, reverse=True))) + r")\b") if cls else None
    fn_re = re.compile(r"\b(" + "|".join(map(re.escape, sorted(funcs, key=len, reverse=True))) + r")\s*\(") if funcs else None
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = _code_part(raw)
        for pat, rule, msg in SYNTAX:
            if re.search(pat, line if rule != "connect3" else raw):
                out.append({"path": path, "line": n, "rule": rule, "message": msg})
        if cls_re:
            for m in cls_re.finditer(line):
                out.append({"path": path, "line": n, "rule": "class3",
                            "message": f"{m.group(1)} is Godot 3; Godot 4 name is {cls[m.group(1)]}"})
        if fn_re:
            for m in fn_re.finditer(line):
                out.append({"path": path, "line": n, "rule": "func3",
                            "message": f"{m.group(1)}() is Godot 3; Godot 4 name is {funcs[m.group(1)]}()"})
    return out


def lint_paths(paths: list[str]) -> list[dict]:
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files += [f for f in p.rglob("*.gd") if ".godot" not in f.parts and "addons" not in f.parts
                      and not project.gdignored(f, p)]
        else:
            files.append(p)
    out = []
    for f in sorted(files):
        out += lint_text(str(f), f.read_text(errors="replace"))
    return out
