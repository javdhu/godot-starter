@tool
extends EditorPlugin
## Editor RPC for gda. Listens on 127.0.0.1:$GDA_EDITOR_PORT only when $GDA_EDITOR_TOKEN is set
## (by `gda daemon`); every request must carry the token. JSON lines.
## cmds: ping, rescan, run {path}, eval {code}, open {scene}, save, scenes, reload {scene}, tree {path, depth},
##       inspect {path, properties}, set {path, properties}, add {path, type|scene, name, properties},
##       remove {path}, undo, redo. Edits go through the editor's UndoRedo and need an explicit save.

const Eval = preload("res://addons/gda/eval.gd")
const Codec = preload("res://addons/gda/codec.gd")
const MAX_LINE := 1048576

var _server: TCPServer
var _token := ""
var _peers: Array[StreamPeerTCP] = []
var _bufs: Dictionary = {}
var _errors: PackedStringArray = []
var _errors_mutex := Mutex.new()


class _Sink extends Logger:
	var plugin: Object

	func _log_error(function: String, file: String, line: int, code: String, rationale: String,
			_editor_notify: bool, _error_type: int, _script_backtraces: Array[ScriptBacktrace]) -> void:
		plugin.call("push_error_line", "%s %s (%s:%d %s)" % [code, rationale, file, line, function])

	func _log_message(message: String, error: bool) -> void:
		if error:
			plugin.call("push_error_line", message.strip_edges())


func push_error_line(line: String) -> void:
	_errors_mutex.lock()
	_errors.append(line)
	if _errors.size() > 200:
		_errors = _errors.slice(100)
	_errors_mutex.unlock()


func _enter_tree() -> void:
	var port := OS.get_environment("GDA_EDITOR_PORT")
	_token = OS.get_environment("GDA_EDITOR_TOKEN")
	if port.is_empty() or _token.length() < 16:
		return
	var sink := _Sink.new()
	sink.plugin = self
	OS.add_logger(sink)
	_server = TCPServer.new()
	var err := _server.listen(int(port), "127.0.0.1")
	print("GDA_EDITOR listening %s: %s" % [port, error_string(err)])


func _exit_tree() -> void:
	if _server:
		_server.stop()


func _process(_delta: float) -> void:
	if _server == null:
		return
	while _server.is_connection_available():
		var p := _server.take_connection()
		_peers.append(p)
		_bufs[p] = ""
	for p: StreamPeerTCP in _peers.duplicate():
		p.poll()
		if p.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			_peers.erase(p)
			_bufs.erase(p)
			continue
		var n: int = p.get_available_bytes()
		if n > 0:
			_bufs[p] += p.get_utf8_string(n)
			if (_bufs[p] as String).length() > MAX_LINE:
				p.disconnect_from_host()
				continue
			while "\n" in _bufs[p]:
				var line: String = _bufs[p].get_slice("\n", 0)
				_bufs[p] = _bufs[p].substr(line.length() + 1)
				_reply(p, line)


func _reply(p: StreamPeerTCP, line: String) -> void:
	var req: Variant = JSON.parse_string(line)
	var res: Dictionary = {"ok": false, "error": "bad json"}
	if typeof(req) == TYPE_DICTIONARY:
		if str(req.get("token", "")) != _token:
			p.put_data((JSON.stringify({"ok": false, "error": "bad token"}) + "\n").to_utf8_buffer())
			p.disconnect_from_host()
			return
		res = await _dispatch(req)
		res["ok"] = res.get("ok", not res.has("error"))
	p.put_data((JSON.stringify(res) + "\n").to_utf8_buffer())


func _dispatch(req: Dictionary) -> Dictionary:
	var fs := EditorInterface.get_resource_filesystem()
	match str(req.get("cmd", "")):
		"ping":
			return {"version": Engine.get_version_info()["string"]}
		"rescan":
			fs.scan()
			while fs.is_scanning():
				await get_tree().process_frame
			await get_tree().process_frame
			return {}
		"run":
			var s: Script = load(str(req.get("path")))
			if s == null:
				return {"error": "cannot load " + str(req.get("path"))}
			var inst: Object = s.new()
			if not inst.has_method("_run"):
				return {"error": "not an EditorScript (no _run)"}
			await inst.call("_run")
			fs.scan()
			return {}
		"eval":
			_errors_mutex.lock()
			_errors.clear()
			_errors_mutex.unlock()
			var r: Dictionary = await Eval.run(str(req.get("code", "")), get_tree(), {"editor": EditorInterface})
			if not r.get("ok", false):
				r["engine"] = _errors.duplicate()
			return r
		"open":
			var scene := str(req.get("scene", ""))
			if not scene.begins_with("res://") or not scene.ends_with(".tscn") or not ResourceLoader.exists(scene):
				return {"error": "expected an existing res:// .tscn"}
			EditorInterface.open_scene_from_path(scene)
			await get_tree().process_frame
			var root := EditorInterface.get_edited_scene_root()
			return {"scene": root.scene_file_path if root else ""}
		"scenes":
			var root := EditorInterface.get_edited_scene_root()
			return {"open": EditorInterface.get_open_scenes(), "unsaved": EditorInterface.get_unsaved_scenes(),
				"current": root.scene_file_path if root else ""}
		"reload":
			var scene := str(req.get("scene", ""))
			if not scene in EditorInterface.get_open_scenes():
				return {"reloaded": false}
			EditorInterface.reload_scene_from_path(scene)
			await get_tree().process_frame
			return {"reloaded": true}
		"save":
			var root := EditorInterface.get_edited_scene_root()
			if root == null or root.scene_file_path.is_empty():
				return {"error": "no saved scene is being edited"}
			var err := EditorInterface.save_scene()
			return {"saved": root.scene_file_path} if err == OK else {"error": "save failed: " + error_string(err)}
		"undo", "redo":
			var root := EditorInterface.get_edited_scene_root()
			if root == null:
				return {"error": "no scene open"}
			var ur := get_undo_redo()
			var history: UndoRedo = ur.get_history_undo_redo(ur.get_object_history_id(root))
			var changed: bool = history.undo() if req["cmd"] == "undo" else history.redo()
			EditorInterface.mark_scene_as_unsaved()
			return {"changed": changed}
	return _apply_edit(req)


func _apply_edit(req: Dictionary) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return {"error": "no scene open (use open first)"}
	var node := root.get_node_or_null(NodePath(str(req.get("path", "."))))
	if node == null or (node != root and not root.is_ancestor_of(node)):
		return {"error": "no node at %s in %s" % [req.get("path"), root.scene_file_path]}
	var ur := get_undo_redo()
	match str(req.get("cmd", "")):
		"tree":
			return {"scene": root.scene_file_path, "tree": Codec.tree(node, clampi(int(req.get("depth", 6)), 0, 12), [400])}
		"inspect":
			var names: Array = req.get("properties", [])
			if names.is_empty():
				var avail: Array = []
				for info: Dictionary in node.get_property_list():
					if int(info.usage) & PROPERTY_USAGE_STORAGE:
						avail.append({"name": str(info.name), "type": type_string(int(info.type))})
				return {"class": node.get_class(), "available": avail}
			return Codec.properties(node, names)
		"set":
			var values: Dictionary = req.get("properties", {})
			var r := Codec.decode_properties(node, values)
			if r.has("error"):
				return r
			ur.create_action("gda: set properties", UndoRedo.MERGE_DISABLE, root)
			for key: String in r.decoded:
				ur.add_do_property(node, key, r.decoded[key])
				ur.add_undo_property(node, key, node.get(key))
			ur.commit_action()
			EditorInterface.mark_scene_as_unsaved()
			return Codec.properties(node, values.keys())
		"add":
			var child_name := str(req.get("name", ""))
			if child_name.is_empty() or child_name.validate_node_name() != child_name or node.has_node(NodePath(child_name)):
				return {"error": "invalid or duplicate child name"}
			var child: Node
			if req.has("scene"):
				var packed := load(str(req["scene"])) as PackedScene
				if packed == null:
					return {"error": "cannot load scene " + str(req["scene"])}
				child = packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
			else:
				var type_name := str(req.get("type", ""))
				if not ClassDB.class_exists(type_name) or not ClassDB.can_instantiate(type_name) \
						or not ClassDB.is_parent_class(type_name, "Node"):
					return {"error": "expected a concrete Node class, got " + type_name}
				child = ClassDB.instantiate(type_name) as Node
			child.name = child_name
			var r := Codec.set_properties(child, req.get("properties", {}))
			if r.has("error"):
				child.free()
				return r
			ur.create_action("gda: add node", UndoRedo.MERGE_DISABLE, root)
			ur.add_do_method(node, "add_child", child, true)
			ur.add_do_method(child, "set_owner", root)
			ur.add_do_reference(child)
			ur.add_undo_method(node, "remove_child", child)
			ur.commit_action()
			EditorInterface.mark_scene_as_unsaved()
			return {"added": str(root.get_path_to(child))}
		"remove":
			if node == root:
				return {"error": "cannot remove the scene root"}
			var parent := node.get_parent()
			ur.create_action("gda: remove node", UndoRedo.MERGE_DISABLE, root)
			ur.add_do_method(parent, "remove_child", node)
			ur.add_undo_method(parent, "add_child", node, true)
			ur.add_undo_method(parent, "move_child", node, node.get_index())
			ur.add_undo_method(node, "set_owner", root)
			for d in _owned_descendants(node, root):  # owners are cleared on removal; restore the subtree's
				ur.add_undo_method(d, "set_owner", root)
			ur.add_undo_reference(node)
			ur.commit_action()
			EditorInterface.mark_scene_as_unsaved()
			return {"removed": str(req.get("path"))}
	return {"error": "unknown cmd " + str(req.get("cmd"))}


func _owned_descendants(node: Node, root: Node) -> Array[Node]:
	var out: Array[Node] = []
	for c in node.get_children():
		if c.owner == root:
			out.append(c)
			out.append_array(_owned_descendants(c, root))
	return out
