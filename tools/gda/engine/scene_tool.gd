extends SceneTree
## Offline batched .tscn edits through PackedScene (ported from godot-agent's scene_tool).
## Run by `gda scene show|edit`: godot --headless --path <project> --script scene_tool.gd -- <request.json>
## Request: {scene, create_root|null, operations: [...], staged, response}
## Ops: {"op":"add","path":".","type":"Node3D"|"scene":"res://x.tscn","name":"N","properties":{}}
##      {"op":"set","path":"N","properties":{}}   {"op":"remove","path":"N"}
## All-or-nothing: any failing op aborts without writing.

var request: Dictionary
var Codec: GDScript


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	if args.is_empty():
		quit(2)
		return
	request = JSON.parse_string(FileAccess.get_file_as_string(args[0]))
	Codec = load("res://addons/gda/codec.gd")
	if Codec == null:
		_finish({"error": "project lacks res://addons/gda/codec.gd (run gda init --existing)"})
		return
	_run.call_deferred()


func _finish(result: Dictionary) -> void:
	var f := FileAccess.open(str(request.response), FileAccess.WRITE)
	f.store_string(JSON.stringify(result))
	f.close()
	quit(1 if result.has("error") else 0)


func _make(type_name: String) -> Node:
	if not ClassDB.class_exists(type_name) or not ClassDB.can_instantiate(type_name) \
			or not ClassDB.is_parent_class(type_name, "Node"):
		return null
	return ClassDB.instantiate(type_name) as Node


func _run() -> void:
	var scene: Node
	if request.get("create_root") != null:
		scene = _make(str(request.create_root))
		if scene:
			scene.name = str(request.get("root_name", str(request.scene).get_file().get_basename().to_pascal_case()))
	else:
		var packed := load(str(request.scene)) as PackedScene
		if packed:
			scene = packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
	if scene == null:
		_finish({"error": "cannot instantiate scene or root type"})
		return
	var ops: Array = request.get("operations", [])
	for i in ops.size():
		var op: Dictionary = ops[i]
		var node := scene.get_node_or_null(NodePath(str(op.get("path", "."))))
		if node == null or (node != scene and not scene.is_ancestor_of(node)) \
				or (node != scene and node.owner != scene):
			scene.free()
			_finish({"error": "op %d: no editable node at %s" % [i, op.get("path")]})
			return
		var r: Dictionary = {}
		match str(op.get("op", "")):
			"add":
				var child_name := str(op.get("name", ""))
				var child: Node = null
				if op.has("scene"):
					var ps := load(str(op.scene)) as PackedScene
					child = ps.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE) if ps else null
				else:
					child = _make(str(op.get("type", "")))
				if child == null or child_name.is_empty() or child_name.validate_node_name() != child_name \
						or node.has_node(NodePath(child_name)):
					if child:
						child.free()
					r = {"error": "invalid type/scene, name, or duplicate child"}
				else:
					child.name = child_name
					node.add_child(child, true)
					child.owner = scene
					r = Codec.set_properties(child, op.get("properties", {}))
			"set":
				r = Codec.set_properties(node, op.get("properties", {}))
			"remove":
				if node == scene:
					r = {"error": "cannot remove the scene root"}
				else:
					node.get_parent().remove_child(node)
					node.free()
			_:
				r = {"error": "unknown op " + str(op.get("op"))}
		if r.has("error"):
			scene.free()
			_finish({"error": "op %d: %s" % [i, r.error]})
			return
	var result := {"tree": Codec.tree(scene, 12, [400])}
	if not ops.is_empty() or request.get("create_root") != null:
		var packed := PackedScene.new()
		var err := packed.pack(scene)
		if err == OK:
			err = ResourceSaver.save(packed, str(request.staged))
		if err != OK:
			result = {"error": "pack/save failed: " + error_string(err)}
	scene.free()
	_finish(result)
