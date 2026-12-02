# Godot 4 traps

Hard-won facts for agents. Each section is indexed by `gda kb search`. Add a section when a project teaches you something the docs don't say plainly.

## Godot 3 syntax that agents still write

These don't parse in Godot 4. `gda lint3` flags them.

| Godot 3 | Godot 4 |
|---|---|
| `yield(obj, "signal")` | `await obj.signal` |
| `export var x = 1` | `@export var x := 1` |
| `onready var n = $N` | `@onready var n := $N` |
| `tool` on the first line | `@tool` |
| `var x setget set_x, get_x` | `var x: set = set_x, get = get_x`, or inline `set(v):` / `get:` blocks |
| `connect("sig", self, "_on_sig")` | `sig.connect(_on_sig)` |
| `emit_signal("sig", a)` | `sig.emit(a)` (the string form still works) |
| `instance()` | `instantiate()` |
| `KinematicBody`, `move_and_slide(velocity, up)` | `CharacterBody3D`; set `velocity` and `up_direction` properties, then call `move_and_slide()` with no arguments |
| `Spatial` | `Node3D` |
| `rand_range(a, b)` | `randf_range(a, b)` |
| `PoolStringArray` | `PackedStringArray` |
| `deg2rad` | `deg_to_rad` |
| `OS.get_ticks_msec()` | `Time.get_ticks_msec()` |
| `get_tree().change_scene("res://x.tscn")` | `get_tree().change_scene_to_file("res://x.tscn")` |
| `File.new()` and `f.open()` | `FileAccess.open(path, FileAccess.READ)` |

For anything else, run `gda kb renames <old_name>`. It reads the engine's own 3→4 converter tables. Rows marked disabled have no safe automatic rename.

## Script UIDs (4.4+)

Since 4.4, every script and shader has a sidecar `.uid` file (`player.gd.uid`), and scenes reference resources by `uid://...` as well as by path.
- Never write a `.uid` by hand and never copy one between files.
- After creating, moving or deleting scripts outside the editor, run `gda import`, which runs a headless editor import pass so Godot regenerates the UIDs.
- Commit the `.uid` files.
- When moving a script, move its `.uid` with it or Godot treats it as a new resource.

## Hand-editing .tscn

`[ext_resource]` ids, `uid=` values and `load_steps` must stay consistent. Prefer building scenes in code: write a generator script and run it headless (`gda scene build tools/build_level.gd`), saving with `PackedScene.pack()` and `ResourceSaver.save()`. Small property edits by hand are fine.

## SceneTree scripts and autoloads

Scripts run with `godot -s` (SceneTree scripts) are compiled before autoloads exist. Code that touches autoload identifiers must run as a scene. Learned in flatshade, 2026-10.

## Triangle winding

Godot front faces wind clockwise. For a triangle a, b, c the face normal is `(c - a).cross(b - a)`. Procedural meshes built with counter-clockwise winding render inside out. Learned in flatshade.

## Jolt determinism

Jolt is the default 3D physics engine for new projects since 4.6. It is not bit-identical between macOS and Linux: flatshade's Club lap par was 66.067 s on one platform and 66.042 s on the other. It is deterministic per platform once inputs and spawn timing are fixed. Keep golden replays and screenshots per platform.

## Headless modes

- `--headless` uses the dummy renderer: no screenshots, and Movie Maker produces nothing useful. Use it for import, `--check-only`, LSP and logic tests.
- For frames, run with a real renderer. On macOS that's a background window. On a headless Linux machine it's a virtual display with Vulkan on the GPU.
- `--check-only --script res://x.gd` parses one script and exits non-zero on errors.
- A headless editor with `--editor --lsp-port N` serves full GDScript LSP diagnostics, verified on 4.7.2 and on 4.8 master.

## Typed GDScript as a safety net

Turn on these project settings so agent mistakes fail at parse time rather than at runtime:
- `debug/gdscript/warnings/untyped_declaration` = Error
- `debug/gdscript/warnings/unsafe_method_access` = Warn
- `debug/gdscript/warnings/unsafe_property_access` = Warn
- `debug/gdscript/warnings/inference_on_variant` = Error

Use `:=` only when the right-hand side has a known type.

## Unknown command-line flags are silent

Godot ignores unknown CLI arguments without warning, and editor-only flags do nothing in export templates. If a flag seems to have no effect, check the spelling and the build type first.

## Node unique_id in .tscn (4.8)

In 4.8, scenes saved by the engine write `unique_id=<int>` on every `[node]` header. When hand-editing a `.tscn`, keep the existing ids and don't duplicate one when copying a node block. A generator saving through `PackedScene` assigns them for you.

## Performance monitors are per-second maxima

`Performance.TIME_PROCESS` and `TIME_PHYSICS_PROCESS` refresh once per second and hold the worst frame of that second. A single startup hitch then reads as dozens of identical slow frames. For per-frame cost, measure wall time between frames with `Time.get_ticks_usec()`, as GdaBridge does (`frame_ms`). The render counters (`RENDER_TOTAL_DRAW_CALLS_IN_FRAME` and similar) are per frame.

## Runtime-compiled GDScript inherits project warnings

`GDScript.new()` + `reload()` applies the project's warning levels, so with `untyped_declaration` set to Error, dynamically compiled snippets fail to parse. Put `@warning_ignore_start("untyped_declaration", ...)` at the top of generated source (available since 4.4), and give generated functions explicit return types.

## Headless editor caches addon scripts

A running `--headless --editor` process keeps the scripts it loaded at startup. After editing addon code, restart it. `gda` restarts its daemon automatically when `addons/**/*.gd` or `project.godot` is newer than the daemon.

## Bone poses read in _process are from before the skeleton modifiers

`Skeleton3D.get_bone_global_pose()` called from `_process` (or a scenario `eval`) returns the pose before any `SkeletonModifier3D` ran this frame: modifiers apply in a deferred pass and their result is not what the next `_process` reads. Anything that needs the final pose (collision proxies from bones, a look-at origin, a test assert on IK output) must read it in a handler connected to the last modifier's `modification_processed` signal and cache it. Symptom seen: contact capsules built in `_process` sat at the A-pose rest while the visible arms hung down, so touch landed 10 cm off the mesh.

## XRBodyModifier3D never moves the avatar node

It writes bone rotations, and the hips position relative to the tracker's root joint, but the avatar node stays where it is (engine `xr_body_modifier_3d.cpp`). With a humanoid skeleton that has no `Root` bone, set the avatar node's transform to `tracker.get_joint_transform(XRBodyTracker.JOINT_ROOT)` (origin space, avatar under `XROrigin3D`) every frame, or the body stays put while the player walks. Body tracking from Meta/WiVRn needs the godot_openxr_vendors addon (`xr/openxr/extensions/meta/body_tracking=true`); core Godot has `XRBodyTracker` but no `XR_FB_body_tracking`.

## OpenXR-enabled project hangs on a desktop with no runtime

With `xr/openxr/enabled=true` and no OpenXR runtime (any Mac, CI), a windowed run shows a modal "OpenXR was requested but failed to start" alert and blocks before the main scene, so `gda run` times out. Headless runs skip the alert. Set `xr/openxr/startup_alert=false`, or pass `--xr-mode off`.
