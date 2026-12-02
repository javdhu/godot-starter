"""`gda asset import-usd`: USD (UsdPhysics, e.g. NVIDIA SimReady) -> glTF + physics sidecar for addons/simready.

The conversion runs usd_convert.py in its own venv (usd-core, numpy, scipy, Pillow, CoACD: ~300 MB that gda's own
environment should not carry), created on first use under GDA_DATA/usd-venv (override the interpreter with
GDA_USD_PY)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .paths import DATA

DEPS = ["usd-core>=26.5", "numpy>=2.1", "scipy>=1.14", "pillow>=11", "coacd>=1.0.7", "meshoptimizer>=0.2.30a0"]
CONVERTER = Path(__file__).with_name("usd_convert.py")


def python() -> str:
    if os.environ.get("GDA_USD_PY"):
        return os.environ["GDA_USD_PY"]
    env = DATA / "usd-venv"
    py = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    stamp = env / "deps.json"
    if py.exists() and stamp.exists() and json.loads(stamp.read_text()) == DEPS:
        return str(py)
    print(f"gda: setting up the USD converter venv at {env} ({', '.join(DEPS)})", file=sys.stderr)
    if not py.exists():
        subprocess.run([base_python(), "-m", "venv", str(env)], check=True)
    subprocess.run([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check", *DEPS], check=True)
    stamp.write_text(json.dumps(DEPS))
    return str(py)


def base_python() -> str:
    """A Python >= 3.10 to build the venv from (the deps' wheels need it; macOS's /usr/bin/python3 is 3.9)."""
    if sys.version_info >= (3, 10):
        return sys.executable
    for n in ("python3.13", "python3.12", "python3.11", "python3.10"):
        p = shutil.which(n)
        if p:
            return p
    raise SystemExit("gda asset import-usd needs Python >= 3.10 for its venv; install one or set GDA_USD_PY")


def root_usd(src: Path) -> Path:
    """The asset's root layer: a .usd* file itself, else the SimReady root_usds.json entry, else the one
    top-level USD under simready_usd/ (or the directory)."""
    if src.is_file():
        return src
    meta = src / ".metadata" / "com.nvidia.simready.root_usds.json"
    if meta.exists():
        entries = json.loads(meta.read_text()).get("entries", [])
        if entries:
            return src / entries[0]
    for d in (src / "simready_usd", src):
        found = sorted(p for p in d.glob("*.usd*") if p.suffix in (".usd", ".usda", ".usdc", ".usdz"))
        if found:
            return found[0]
    raise SystemExit(f"{src}: no root USD (expected .metadata/com.nvidia.simready.root_usds.json or simready_usd/*.usd)")


def cmd_import(args):
    if not args.query:
        raise SystemExit("usage: gda asset import-usd <asset dir | root .usd> [OUT_DIR]")
    src = Path(args.query[0]).expanduser().resolve()
    usd = root_usd(src)
    name = args.name or (src.name if src.is_dir() else usd.stem)
    out = Path(args.query[1]).expanduser() if len(args.query) > 1 else Path.cwd() / name
    cmd = [python(), "-I", str(CONVERTER), str(usd), str(out.resolve()), "--name", name,
           "--max-texture", str(args.max_texture), "--decompose", args.decompose,
           "--threshold", str(args.threshold), "--max-hulls", str(args.max_hulls),
           "--max-triangles", str(args.max_triangles), "--json"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(f"usd_convert failed:\n{p.stderr.strip()[-3000:]}")
    r = json.loads(p.stdout.strip().splitlines()[-1])
    if getattr(args, "json", False):
        print(json.dumps(r, indent=1))
        return
    simplified = f", simplified from {r['source_triangles']}" if r["source_triangles"] != r["triangles"] else ""
    print(f"{r['glb']} ({r['bytes'] / 1e6:.1f} MB, {r['triangles']} triangles{simplified})")
    print(f"{r['sidecar']} ({r['bodies']} bodies, {r['joints']} joints, {r['shapes']} shapes, "
          f"{r['mass_kg']} kg, {' x '.join(f'{x:g}' for x in r['size_m'])} m)")
    for u in r["unmapped"]:
        print(f"  unmapped: {u}")
