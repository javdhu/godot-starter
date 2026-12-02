# Agent guide for this Godot project

Engine: the Godot nightly at `~/.local/bin/godot-nightly` (4.8 master). Your training data predates it, so don't write engine calls from memory. Every step below has a `gda` command, and the same commands are MCP tools named `godot_*`.

## Loop

1. **Look up before you write.** `gda api Class.member` gives the exact signature, the version it arrived in, any deprecation, the docs, and where the official demos use it. `gda kb search "<what you want to do>"` covers the manual, demos, release notes and `kb/notes` traps. `gda kb renames <name>` converts any Godot 3 identifier you remember.
2. **Check every edit.** `gda check` (or `gda check path/to/file.gd`) runs the editor's GDScript language server headless. It takes about 50 ms once warm. Typed GDScript is enforced: untyped declarations are errors. `gda lint3 .` catches Godot 3 syntax the parser chokes on.
3. **Build scenes in code.** Edit the generators in `tools/` and run `gda scene build tools/build_main.gd`. Never hand-write `.uid` files. After adding, moving or deleting files, run `gda import`.
4. **Prove behaviour.** Write a scenario in `tests/scenarios/*.json` covering the inputs, asserts and perf budgets, then run `gda run tests/scenarios/<name>.json`. Results are frame-exact and seeded. A task isn't done until its scenario passes.
5. **Look at it.** `gda capture --frames 120 --every 30` renders frames and a contact sheet; open the PNGs. Scenario `"shot"` steps save named screenshots.
6. **Poke it live.** `gda play start`, then `gda play eval "scene.get_node('Player').position"`, `gda play input '[{"type":"action","name":"jump","frames":2}]'`, `gda play ui`, `gda play shot` and `gda play log`. Finish with `gda play stop`.
7. **Step it exactly.** `gda play start headless --paused --seed 7` starts the game paused. `gda play step 30` advances exactly 30 physics ticks and pauses again. `gda play inspect "Player global_position velocity"` and `gda play set 'Player {"speed": 12}'` read and write typed properties, with values like `{"$type": "Vector3", "value": [x, y, z]}`. `gda play reset 7` reloads the scene with that seed, and `gda play release` lets go of held inputs. A scene can expose `agent_snapshot()` for `gda play snapshot`.
8. **Edit scenes safely.** Hand-written scenes have two paths. Live: `gda editor open scenes/x.tscn`, then `add`, `set`, `remove` and `undo`/`redo` through the editor's UndoRedo, then `gda editor save`. Offline: `gda scene show scenes/x.tscn` returns the tree and a hash, and `gda scene edit scenes/x.tscn --expect <hash> --ops '[{"op":"add","path":".","type":"Area3D","name":"Pickup"}]'` applies the whole batch or nothing. It refuses if the file changed since `show` or if the editor has unsaved edits to it. Generated scenes stay with `gda scene build`.
9. **Use owned assets.** `gda asset find "low poly market stall"` returns ids and preview images. `gda asset add asset:<id>` copies the model into `assets/lib/` and records it in `assets/manifest.json` (binaries stay out of git). Then run `gda import`.

## Scenario format

```json
{
  "seed": 1, "fps": 60, "frames": 180,
  "steps": [
    {"at": 20, "event": {"type": "action", "name": "move_forward", "frames": 60}},
    {"at": 100, "eval": "scene.get_node('Player').global_position"},
    {"at": 170, "shot": "end"}
  ],
  "asserts": [{"at": 85, "expr": "scene.get_node('Player').global_position.z < -3.0", "msg": "moves forward"}],
  "budgets": {"frame_ms_p95": 16.7, "draw_calls_max": 500, "nodes_max": 200, "orphans_max": 0}
}
```

Event types are `action`, `key`, `click`, `click_node`, `motion` and `wait`. `eval` and `expr` are GDScript with `scene` (the current scene) and `tree` in scope. A single expression is returned; multi-line code needs an explicit `return`. Budgets can be one block, or `{"default": {...}, "linux": {...}, "macos": {...}}` for per-platform limits. Budget keys are `<metric>_<p50|p95|max>`, with metrics `frame_ms`, `draw_calls`, `primitives`, `nodes`, `orphans`, `video_mem_mb` and `static_mem_mb`. Shots and `frame_ms` need a renderer, so a scenario with shots runs in an off-screen window automatically.

## Layout

- `addons/gda/` is the runtime bridge (autoload `GdaBridge`, inert unless launched by gda), plus the eval and scene-saving helpers.
- `addons/gda_editor/` is the editor RPC used by the gda daemon.
- `tools/` holds scene generators and `setup_project.gd`, which builds the input map in code.
- `tests/scenarios/` holds scenario files.
- `.gda/` is local state: the daemon, play sessions, run results and captures. It's gitignored. The session files hold the loopback auth tokens (mode 600).

## When something is odd

Look in `.gda/daemon.log` or `.gda/play.log`. `gda daemon stop` resets the editor, which also restarts itself when addons or project.godot change. Godot silently ignores unknown CLI flags. Engine behaviour questions go to `gda kb src Class.method`, which reads the C++.
