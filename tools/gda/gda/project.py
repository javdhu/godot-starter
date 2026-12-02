"""Project discovery and per-project state (.gda/ inside the project)."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import sys
from pathlib import Path


def find_root(start: str | Path = ".") -> Path:
    p = Path(start).resolve()
    if p.is_file():
        p = p.parent
    for d in [p, *p.parents]:
        if (d / "project.godot").exists():
            return d
    raise SystemExit(f"no project.godot at or above {p}")


def state_dir(root: Path) -> Path:
    d = root / ".gda"
    d.mkdir(exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n")
    return d


def port_for(root: Path, salt: str) -> int:
    """Stable per-project port so parallel worktrees never collide."""
    h = int(hashlib.sha1(f"{root}:{salt}".encode()).hexdigest(), 16)
    base = {"lsp": 20000, "editor": 24000, "bridge": 28000}[salt]
    return base + h % 4000


def read_state(root: Path, name: str) -> dict | None:
    f = state_dir(root) / f"{name}.json"
    if not f.exists():
        return None
    st = json.loads(f.read_text())
    if not alive(st.get("pid")):
        f.unlink(missing_ok=True)
        return None
    return st


def write_state(root: Path, name: str, st: dict):
    (state_dir(root) / f"{name}.json").write_text(json.dumps(st, indent=1))


def clear_state(root: Path, name: str):
    st_file = state_dir(root) / f"{name}.json"
    if st_file.exists():
        st = json.loads(st_file.read_text())
        if alive(st.get("pid")):
            os.kill(st["pid"], signal.SIGTERM)
        st_file.unlink(missing_ok=True)


def alive(pid) -> bool:
    if not pid:
        return False
    if sys.platform == "win32":
        # os.kill(pid, 0) terminates the process on Windows; ask the kernel instead.
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _abs(root: Path, p: str | Path) -> Path:
    """Relative paths are cwd-relative when the cwd is inside the project, else project-relative."""
    q = Path(p)
    if q.is_absolute():
        return q.resolve()
    cwd = Path.cwd().resolve()
    base = cwd if cwd == root or root in cwd.parents else root
    return (base / q).resolve()


def res_path(root: Path, p: str | Path) -> str:
    s = str(p)
    if s.startswith("res://"):
        return s
    return "res://" + _abs(root, p).relative_to(root).as_posix()


def fs_path(root: Path, p: str) -> Path:
    return root / p[6:] if p.startswith("res://") else _abs(root, p)


def gdignored(path: Path, root: Path) -> bool:
    """True when a folder between root and path holds .gdignore, so Godot never sees the file."""
    d = path.parent
    while True:
        if (d / ".gdignore").exists():
            return True
        if d == root or d.parent == d:
            return False
        d = d.parent
