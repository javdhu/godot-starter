extends Node
## Agent runtime bridge (autoload "GdaBridge"). Inert unless launched by gda in a debug build:
##   GDA_BRIDGE_PORT + GDA_BRIDGE_TOKEN  live session: JSON-lines TCP on 127.0.0.1; every request
##                                       must carry the session token (no token -> no server)
##   GDA_PAUSED=1, GDA_SEED=<n>          start paused / seeded (for counted physics stepping)
##   GDA_SCENARIO                        deterministic scenario run: steps, asserts, perf budgets, shots
## Release exports and ordinary launches never enable it.

signal _step_done

const Eval = preload("res://addons/gda/eval.gd")
const Codec = preload("res://addons/gda/codec.gd")
const MAX_LINE := 1048576

var _server: TCPServer
var _peers: Array[StreamPeerTCP] = []
var _bufs: Dictionary = {}
var _log: PackedStringArray = []
var _log_mutex := Mutex.new()
var _log_total := 0
var _scenario: Dictionary = {}
var _results: Dictionary = {}
var _perf: Array[Dictionary] = []
var _start_frame := 0
var _shot_dir := ""
var _last_usec := 0
var _frame_ms := 0.0
var _stalled := false  # set on frames that take a screenshot (GPU readback) so perf skips them
var _token := ""
var _seed := 1
var _step_left := 0
var _step_done_ticks := 0
var _held_actions := {}
var _held_keys := {}


class _Sink extends Logger:
	var bridge: Node

	func _log_message(message: String, error: bool) -> void:
		bridge.push_log(("E: " if error else "") + message.strip_edges(false, true))

	func _log_error(function: String, file: String, line: int, code: String, rationale: String,
			_editor_notify: bool, error_type: int, _script_backtraces: Array[ScriptBacktrace]) -> void:
		var kind: String = ["ERROR", "WARNING", "SCRIPT ERROR", "SHADER ERROR"][clampi(error_type, 0, 3)]
		bridge.push_log("%s: %s %s (%s:%d %s)" % [kind, code, rationale, file, line, function])


func _ready() -> void:
	var port := OS.get_environment("GDA_BRIDGE_PORT")
	var scenario_path := OS.get_environment("GDA_SCENARIO")
	_token = OS.get_environment("GDA_BRIDGE_TOKEN")
	if _token.length() < 16:
		port = ""  # fail closed: a live server without a session token never starts
	if not OS.is_debug_build() or (port.is_empty() and scenario_path.is_empty()):
		set_process(false)
		set_physics_process(false)
		return
	process_mode = Node.PROCESS_MODE_ALWAYS
	process_priority = -1000
	process_physics_priority = 1000000  # count a physics tick after every game node ran it
	_seed = int(OS.get_environment("GDA_SEED")) if OS.get_environment("GDA_SEED").is_valid_int() else 1
	seed(_seed)
	if OS.get_environment("GDA_PAUSED") == "1":
		get_tree().paused = true
	var sink := _Sink.new()
	sink.bridge = self
	OS.add_logger(sink)
	_shot_dir = OS.get_environment("GDA_SHOT_DIR")
	if not port.is_empty():
		_server = TCPServer.new()
		var err := _server.listen(int(port), "127.0.0.1")
		print("GDA_BRIDGE listening %s: %s" % [port, error_string(err)])
	if not scenario_path.is_empty():
		_load_scenario(scenario_path)


func push_log(line: String) -> void:
	_log_mutex.lock()
	_log.append(line)
	_log_total += 1
	if _log.size() > 2000:
		_log = _log.slice(_log.size() - 1500)
	_log_mutex.unlock()


func _log_since(mark: int) -> PackedStringArray:
	_log_mutex.lock()
	var first := _log_total - _log.size()
	var lines := _log.slice(maxi(0, mark - first))
	_log_mutex.unlock()
	return lines


func _frame() -> int:
	return Engine.get_process_frames() - _start_frame


# ------------------------------------------------------------------ live server

func _process(_delta: float) -> void:
	var now := Time.get_ticks_usec()
	_frame_ms = (now - _last_usec) / 1000.0 if _last_usec > 0 else 0.0
	_last_usec = now
	if _server:
		while _server.is_connection_available():
			var peer := _server.take_connection()
			_peers.append(peer)
			_bufs[peer] = ""
		for peer: StreamPeerTCP in _peers.duplicate():
			peer.poll()
			if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
				_peers.erase(peer)
				_bufs.erase(peer)
				continue
			var n: int = peer.get_available_bytes()
			if n > 0:
				_bufs[peer] += peer.get_utf8_string(n)
				if (_bufs[peer] as String).length() > MAX_LINE:
					peer.disconnect_from_host()
					continue
				while "\n" in _bufs[peer]:
					var line: String = _bufs[peer].get_slice("\n", 0)
					_bufs[peer] = _bufs[peer].substr(line.length() + 1)
					_handle(peer, line)
	if not _scenario.is_empty():
		_scenario_tick()


func _handle(peer: StreamPeerTCP, line: String) -> void:
	var req: Variant = JSON.parse_string(line)
	var res: Dictionary
	if typeof(req) != TYPE_DICTIONARY:
		res = {"ok": false, "error": "bad json"}
	elif str(req.get("token", "")) != _token:
		peer.put_data((JSON.stringify({"ok": false, "error": "bad token"}) + "\n").to_utf8_buffer())
		peer.disconnect_from_host()
		return
	else:
		res = await dispatch(req)
	if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED:
		peer.put_data((JSON.stringify(res) + "\n").to_utf8_buffer())


func dispatch(req: Dictionary) -> Dictionary:
	var tree := get_tree()
	match str(req.get("cmd", "")):
		"ping":
			return {"ok": true, "frame": _frame(), "scene": _scene_path(), "fps": Engine.get_frames_per_second()}
		"tree":
			var root: Node = tree.root.get_node_or_null(str(req.get("path", "/root")))
			if root == null:
				return {"ok": false, "error": "no node " + str(req.get("path"))}
			return {"ok": true, "tree": _dump(root, int(req.get("depth", 4)))}
		"ui":
			var out: Array = []
			_collect_ui(tree.root, out)
			return {"ok": true, "controls": out}
		"shot":
			return await _shot(str(req.get("path", "")))
		"input":
			await run_events(req.get("events", []))
			return {"ok": true, "frame": _frame()}
		"eval":
			var mark := _log_total
			var r: Dictionary = await Eval.run(str(req.get("code", "")), tree)
			if not r.get("ok", false):
				r["engine"] = _log_since(mark)
			return r
		"perf":
			return {"ok": true, "perf": perf_sample()}
		"log":
			var since := int(req.get("since", 0))
			_log_mutex.lock()
			var first := _log_total - _log.size()
			var lines := _log.slice(maxi(0, since - first))
			var total := _log_total
			_log_mutex.unlock()
			return {"ok": true, "lines": lines, "next": total}
		"pause":
			tree.paused = bool(req.get("on", true))
			return {"ok": true, "paused": tree.paused, "physics_frames": Engine.get_physics_frames()}
		"step":
			var ticks := int(req.get("ticks", 1))
			if ticks < 1 or ticks > 6000:
				return {"ok": false, "error": "ticks must be 1..6000"}
			if not tree.paused:
				return {"ok": false, "error": "pause before stepping"}
			if _step_left > 0:
				return {"ok": false, "error": "step already running"}
			_step_done_ticks = 0
			_step_left = ticks
			tree.paused = false
			await _step_done
			return {"ok": true, "ticks": _step_done_ticks, "paused": tree.paused,
				"physics_frames": Engine.get_physics_frames()}
		"reset":
			release_inputs()
			tree.paused = true
			_seed = int(req.get("seed", _seed))
			seed(_seed)
			var rerr := tree.reload_current_scene()
			if rerr != OK:
				return {"ok": false, "error": "reload failed: " + error_string(rerr)}
			await tree.scene_changed
			return {"ok": true, "seed": _seed, "paused": tree.paused}
		"release_inputs":
			release_inputs()
			return {"ok": true}
		"inspect":
			var node := _scene_node(str(req.get("path", ".")))
			if node == null:
				return {"ok": false, "error": "no node in current scene at " + str(req.get("path"))}
			var names: Array = req.get("properties", [])
			if names.is_empty():
				var avail: Array = []
				for info: Dictionary in node.get_property_list():
					if int(info.usage) & PROPERTY_USAGE_STORAGE:
						avail.append({"name": str(info.name), "type": type_string(int(info.type))})
				return {"ok": true, "class": node.get_class(), "available": avail}
			return _ok(Codec.properties(node, names))
		"set":
			var node := _scene_node(str(req.get("path", ".")))
			if node == null:
				return {"ok": false, "error": "no node in current scene at " + str(req.get("path"))}
			return _ok(Codec.set_properties(node, req.get("properties", {})))
		"snapshot":
			var sc := tree.current_scene
			if sc == null or not sc.has_method("agent_snapshot"):
				return {"ok": false, "error": "current scene has no agent_snapshot()"}
			return {"ok": true, "snapshot": Codec.encode(sc.call("agent_snapshot"))}
		"time_scale":
			Engine.time_scale = float(req.get("value", 1.0))
			return {"ok": true}
		"scene":
			var err := tree.change_scene_to_file(str(req.get("path")))
			return {"ok": err == OK, "error": error_string(err)}
		"quit":
			tree.quit.call_deferred(int(req.get("code", 0)))
			return {"ok": true}
	return {"ok": false, "error": "unknown cmd " + str(req.get("cmd"))}


func _ok(r: Dictionary) -> Dictionary:
	r["ok"] = not r.has("error")
	return r


func _scene_node(path: String) -> Node:
	var sc := get_tree().current_scene
	if sc == null:
		return null
	var node := sc.get_node_or_null(NodePath(path))
	return node if node == sc or (node != null and sc.is_ancestor_of(node)) else null


func _physics_process(_delta: float) -> void:
	if _step_left > 0 and not get_tree().paused:
		_step_done_ticks += 1
		_step_left -= 1
		if _step_left == 0:
			get_tree().paused = true
			_step_done.emit.call_deferred()


func release_inputs() -> void:
	for a: StringName in _held_actions:
		Input.action_release(a)
	for k: Key in _held_keys:
		var up := InputEventKey.new()
		up.keycode = k
		up.physical_keycode = k
		up.pressed = false
		Input.parse_input_event(up)
	_held_actions.clear()
	_held_keys.clear()


func _scene_path() -> String:
	var s := get_tree().current_scene
	return s.scene_file_path if s else ""


func _dump(node: Node, depth: int) -> Dictionary:
	var d := {"name": str(node.name), "class": node.get_class()}
	var script: Script = node.get_script()
	if script:
		d["script"] = script.resource_path
	if node is Node3D:
		d["pos"] = var_to_str((node as Node3D).global_position)
		d["visible"] = (node as Node3D).is_visible_in_tree()
	elif node is Node2D:
		d["pos"] = var_to_str((node as Node2D).global_position)
		d["visible"] = (node as Node2D).is_visible_in_tree()
	elif node is Control:
		d["rect"] = var_to_str((node as Control).get_global_rect())
		d["visible"] = (node as Control).is_visible_in_tree()
	if not node.scene_file_path.is_empty():
		d["scene"] = node.scene_file_path
	if depth > 0 and node.get_child_count() > 0:
		var kids: Array = []
		for c in node.get_children():
			if c == self:
				continue
			kids.append(_dump(c, depth - 1))
		d["children"] = kids
	elif node.get_child_count() > 0:
		d["child_count"] = node.get_child_count()
	return d


func _collect_ui(node: Node, out: Array) -> void:
	if node is Control and (node as Control).is_visible_in_tree():
		var c := node as Control
		var e := {"path": str(c.get_path()), "class": c.get_class(), "rect": var_to_str(c.get_global_rect())}
		if "text" in c and str(c.get("text")) != "":
			e["text"] = str(c.get("text"))
		if c is BaseButton:
			e["disabled"] = (c as BaseButton).disabled
		out.append(e)
	for child in node.get_children():
		_collect_ui(child, out)


func _shot(path: String) -> Dictionary:
	if DisplayServer.get_name() == "headless":
		return {"ok": false, "error": "headless: no renderer; start play without --headless"}
	await RenderingServer.frame_post_draw
	var img := get_viewport().get_texture().get_image()
	if path.is_empty():
		path = OS.get_user_data_dir().path_join("gda_shot.png")
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var err := img.save_png(path)
	return {"ok": err == OK, "path": path, "size": [img.get_width(), img.get_height()]}


func perf_sample() -> Dictionary:
	return {
		"frame": _frame(),
		"fps": Performance.get_monitor(Performance.TIME_FPS),
		"frame_ms": _frame_ms,
		# engine time monitors refresh once per second and hold that second's max
		"process_ms_max1s": Performance.get_monitor(Performance.TIME_PROCESS) * 1000.0,
		"physics_ms_max1s": Performance.get_monitor(Performance.TIME_PHYSICS_PROCESS) * 1000.0,
		"nodes": Performance.get_monitor(Performance.OBJECT_NODE_COUNT),
		"objects": Performance.get_monitor(Performance.OBJECT_COUNT),
		"orphans": Performance.get_monitor(Performance.OBJECT_ORPHAN_NODE_COUNT),
		"draw_calls": Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME),
		"primitives": Performance.get_monitor(Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME),
		"video_mem_mb": Performance.get_monitor(Performance.RENDER_VIDEO_MEM_USED) / 1048576.0,
		"static_mem_mb": Performance.get_monitor(Performance.MEMORY_STATIC) / 1048576.0,
	}


# ------------------------------------------------------------------ input

func run_events(events: Array) -> void:
	for ev in events:
		await run_event(ev)


func run_event(ev: Dictionary) -> void:
	var frames := int(ev.get("frames", 0))
	match str(ev.get("type", "")):
		"wait":
			await _frames(maxi(1, frames))
		"action":
			var name := StringName(ev.get("name", ""))
			if not InputMap.has_action(name):
				push_log("GDA: unknown action " + str(name))
				return
			if ev.has("pressed") and frames == 0:
				if ev["pressed"]:
					Input.action_press(name, float(ev.get("strength", 1.0)))
					_held_actions[name] = true
				else:
					Input.action_release(name)
					_held_actions.erase(name)
			else:
				Input.action_press(name, float(ev.get("strength", 1.0)))
				await _frames(maxi(1, frames))
				Input.action_release(name)
		"key":
			var k := InputEventKey.new()
			k.keycode = OS.find_keycode_from_string(str(ev.get("key", "")))
			k.physical_keycode = k.keycode
			if ev.has("pressed") and frames == 0:
				k.pressed = bool(ev["pressed"])
				Input.parse_input_event(k)
				if k.pressed:
					_held_keys[k.keycode] = true
				else:
					_held_keys.erase(k.keycode)
			else:
				k.pressed = true
				Input.parse_input_event(k)
				await _frames(maxi(1, frames))
				var up := k.duplicate() as InputEventKey
				up.pressed = false
				Input.parse_input_event(up)
		"click", "click_node":
			var pos := Vector2(float(ev.get("x", 0)), float(ev.get("y", 0)))
			if ev["type"] == "click_node":
				var c := get_tree().root.get_node_or_null(str(ev.get("path", ""))) as Control
				if c == null:
					push_log("GDA: click_node: no Control at " + str(ev.get("path")))
					return
				pos = c.get_global_rect().get_center()
			_mouse_button(pos, int(ev.get("button", MOUSE_BUTTON_LEFT)), true)
			await _frames(1)
			_mouse_button(pos, int(ev.get("button", MOUSE_BUTTON_LEFT)), false)
		"motion":
			var m := InputEventMouseMotion.new()
			m.position = Vector2(float(ev.get("x", 0)), float(ev.get("y", 0)))
			m.global_position = m.position
			m.relative = Vector2(float(ev.get("dx", 0)), float(ev.get("dy", 0)))
			Input.parse_input_event(m)
		_:
			push_log("GDA: unknown event type " + str(ev.get("type")))


func _mouse_button(pos: Vector2, button: int, pressed: bool) -> void:
	var b := InputEventMouseButton.new()
	b.position = pos
	b.global_position = pos
	b.button_index = button as MouseButton
	b.pressed = pressed
	Input.parse_input_event(b)


func _frames(n: int) -> void:
	for i in n:
		await get_tree().process_frame


# ------------------------------------------------------------------ scenarios

func _load_scenario(path: String) -> void:
	var text := FileAccess.get_file_as_string(path)
	var data: Variant = JSON.parse_string(text)
	if typeof(data) != TYPE_DICTIONARY:
		push_error("GDA: bad scenario " + path)
		get_tree().quit(3)
		return
	_scenario = data
	_results = {"scenario": path, "asserts": [], "shots": [], "evals": [], "errors": []}
	seed(int(_scenario.get("seed", 1)))
	_start_frame = Engine.get_process_frames()
	var steps: Array = _scenario.get("steps", [])
	_scenario["_steps"] = steps.duplicate()
	var asserts: Array = _scenario.get("asserts", [])
	_scenario["_asserts"] = asserts.duplicate()


func _scenario_tick() -> void:
	var f := _frame()
	if f > 2 and not _stalled:
		_perf.append(perf_sample())
	_stalled = false
	for step in (_scenario["_steps"] as Array).duplicate():
		if int(step.get("at", 0)) <= f:
			(_scenario["_steps"] as Array).erase(step)
			_run_step(step)
	for a in (_scenario["_asserts"] as Array).duplicate():
		if int(a.get("at", 0)) <= f:
			(_scenario["_asserts"] as Array).erase(a)
			_run_assert(a)
	if f >= int(_scenario.get("frames", 120)):
		_finish()


func _run_step(step: Dictionary) -> void:
	if step.has("event"):
		run_event(step["event"])
	if step.has("events"):
		run_events(step["events"])
	if step.has("shot"):
		_stalled = true
		var path := _shot_dir.path_join("%s.png" % step["shot"]) if not _shot_dir.is_empty() else ""
		var r := await _shot(path)
		r["name"] = step["shot"]
		r["frame"] = _frame()
		_results["shots"].append(r)
	if step.has("eval"):
		var r2 := await Eval.run(str(step["eval"]), get_tree())
		r2["frame"] = _frame()
		_results["evals"].append(r2)


func _run_assert(a: Dictionary) -> void:
	var r := await Eval.run(str(a.get("expr", "false")), get_tree())
	var passed: bool = r.get("ok", false) and r.get("value") == true
	_results["asserts"].append({"at": a.get("at"), "frame": _frame(), "expr": a.get("expr"),
		"msg": a.get("msg", ""), "pass": passed, "value": r.get("value"), "error": r.get("error", "")})


func _finish() -> void:
	var sc := _scenario
	_scenario = {}
	_results["frames"] = _frame()
	_results["perf"] = _summarize_perf()
	_results["perf_series"] = {
		"frame_ms": _perf.map(func(x: Dictionary) -> float: return snappedf(x["frame_ms"], 0.01)),
	}
	_results["budget_failures"] = _check_budgets(sc.get("budgets", {}), _results["perf"])
	_log_mutex.lock()
	_results["log_tail"] = _log.slice(maxi(0, _log.size() - 80))
	_results["errors"] = Array(_log).filter(func(l: String) -> bool: return l.begins_with("ERROR") or l.begins_with("SCRIPT ERROR"))
	_log_mutex.unlock()
	var failed: bool = (_results["asserts"] as Array).any(func(x: Dictionary) -> bool: return not x["pass"]) \
		or not (_results["budget_failures"] as Array).is_empty() or not (_results["errors"] as Array).is_empty() \
		or not (sc["_asserts"] as Array).is_empty()
	_results["pass"] = not failed
	var out := OS.get_environment("GDA_SCENARIO_OUT")
	var f := FileAccess.open(out, FileAccess.WRITE)
	f.store_string(JSON.stringify(_results, " "))
	f.close()
	get_tree().quit(0 if not failed else 1)


func _summarize_perf() -> Dictionary:
	if _perf.is_empty():
		return {}
	var out := {}
	for key in ["frame_ms", "process_ms_max1s", "physics_ms_max1s", "draw_calls", "primitives", "nodes", "orphans", "video_mem_mb", "static_mem_mb"]:
		var vals: Array = _perf.map(func(s: Dictionary) -> float: return float(s[key]))
		vals.sort()
		out[key] = {"p50": vals[vals.size() / 2], "p95": vals[mini(vals.size() - 1, int(vals.size() * 0.95))], "max": vals[-1]}
	return out


func _check_budgets(budgets: Dictionary, perf: Dictionary) -> Array:
	# budget keys: "<metric>_<stat>" e.g. frame_ms_p95, draw_calls_max, nodes_max.
	# Optional per-platform form: {"default": {...}, "linux": {...}, "macos": {...}}
	var b := budgets
	if budgets.has("default"):
		b = (budgets["default"] as Dictionary).duplicate()
		b.merge(budgets.get(OS.get_name().to_lower(), {}), true)
	var fails: Array = []
	for key in b:
		var parts := str(key).rsplit("_", true, 1)
		if parts.size() != 2 or not perf.has(parts[0]):
			fails.append("unknown budget " + str(key))
			continue
		var v: float = perf[parts[0]].get(parts[1], 0.0)
		if v > float(b[key]):
			fails.append("%s = %.3f > %s" % [key, v, b[key]])
	return fails
