import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DATA = Path(os.environ.get("GDA_DATA", Path.home() / ".local/share/godot-kb"))
SRC = DATA / "src"
KB_ROOT = DATA
NOTES = REPO / "kb" / "notes"


def kb_path() -> Path:
    p = Path(os.environ["GDA_KB"]) if os.environ.get("GDA_KB") else KB_ROOT / "current" / "kb.sqlite"
    if not p.exists():
        raise SystemExit(f"no knowledgebase at {p}; run `gda kb build`")
    return p


def godot_bin() -> str:
    if os.environ.get("GDA_GODOT"):
        return os.environ["GDA_GODOT"]
    if sys.platform == "win32":
        # The console build, so stdout reaches us; GDRUST_GODOT_BIN is the engine gdext binds against.
        return os.environ.get("GDRUST_GODOT_BIN") or str(Path.home() / ".local/bin/godot-nightly.exe")
    return str(Path.home() / ".local/bin/godot-nightly")


def xr_args() -> list[str]:
    """Runs stay flat unless GDA_XR=1: on a machine with an OpenXR runtime (SteamVR on Windows) Godot would
    otherwise attach to it at startup."""
    return [] if os.environ.get("GDA_XR") == "1" else ["--xr-mode", "off"]


def display_prefix() -> list[str]:
    """Rendered runs on a Linux host without a display go through Xvfb; with an
    NVIDIA GPU, Godot still gets Vulkan (probed 2026-10-18)."""
    import shutil
    import sys
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        if shutil.which("xvfb-run"):
            return ["xvfb-run", "-a", "-s", "-screen 0 1920x1080x24"]
    return []
