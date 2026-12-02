---
name: godot
description: Use for any Godot or GDScript work (projects with project.godot, .gd, .tscn files) and for starting new Godot games. Gives the exact API of the installed Godot nightly, type-checking, scenario tests, frame capture, a live game bridge and owned 3D asset search through the gda CLI / godot_* MCP tools.
---

# Godot with gda

The installed engine is a 4.8 nightly (`godot-nightly`). It is newer than your training data, so look APIs up rather than recalling them.

- New game: `gda init ~/Projects/<name>` creates a typed, agent-ready project with a player, a level generator and a passing scenario. Existing project: `gda init <dir> --existing` adds the bridge addons.
- Read the project's `AGENTS.md` and follow its loop: look up (`gda api`, `gda kb search`), check every edit (`gda check`, `gda lint3`), build scenes in code (`gda scene build`), prove behaviour with scenarios (`gda run`), look at frames (`gda capture`), poke it live (`gda play`, including paused counted stepping), edit hand-made scenes safely (`gda editor` live with undo, or `gda scene show/edit` offline with hash checks), and pull owned assets (`gda asset find/add`).
- GDScript diagnostics also arrive automatically after edits through the plugin's language server, which needs a session started inside the project.
- Engine traps learned the hard way live in `~/Projects/godot-starter/kb/notes/` and are searchable with `gda kb search --in note`. Add a section there whenever you learn one.
- The knowledgebase is pinned to the engine commit. After updating the nightly, rebuild it with `gda kb build`. See `~/Projects/godot-starter/README.md`.
