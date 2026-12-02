extends RefCounted
## Compile and run agent-supplied GDScript. Single expressions are returned;
## multi-line code runs as a function body with `tree` and `scene` in scope.


const _IGNORED := "\"untyped_declaration\", \"inference_on_variant\", \"unsafe_method_access\", \"unsafe_property_access\", \"unsafe_cast\", \"unsafe_call_argument\", \"return_value_discarded\", \"unused_variable\", \"redundant_await\""


static func run(code: String, tree: SceneTree, extra: Dictionary = {}) -> Dictionary:
	var body := code.strip_edges()
	if not body.contains("\n") and not _is_statement(body):
		body = "return " + body
	var src := "extends RefCounted\n@warning_ignore_start(%s)\nvar tree: SceneTree\nvar scene: Node\nvar ctx: Dictionary\nfunc run() -> Variant:\n" % _IGNORED
	for line in body.split("\n"):
		src += "\t" + line + "\n"
	var script := GDScript.new()
	script.source_code = src
	var err := script.reload()
	if err != OK:
		return {"ok": false, "error": "compile failed (%s); code was:\n%s" % [error_string(err), body]}
	var inst: Object = script.new()
	inst.set("tree", tree)
	inst.set("scene", tree.current_scene)
	inst.set("ctx", extra)
	var result: Variant = await inst.call("run")
	return {"ok": true, "value": to_json(result)}


static func _is_statement(s: String) -> bool:
	for kw in ["var ", "const ", "if ", "for ", "while ", "match ", "return", "await ", "pass", "print("]:
		if s.begins_with(kw):
			return true
	# plain assignment, not comparison
	var re := RegEx.create_from_string("^[\\w.\\[\\]\"'()]+\\s*[-+*/]?=[^=]")
	return re.search(s) != null


static func to_json(v: Variant, depth: int = 0) -> Variant:
	if depth > 6:
		return var_to_str(v)
	match typeof(v):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_FLOAT, TYPE_STRING:
			return v
		TYPE_STRING_NAME, TYPE_NODE_PATH:
			return str(v)
		TYPE_ARRAY, TYPE_PACKED_STRING_ARRAY, TYPE_PACKED_INT32_ARRAY, TYPE_PACKED_INT64_ARRAY, \
		TYPE_PACKED_FLOAT32_ARRAY, TYPE_PACKED_FLOAT64_ARRAY, TYPE_PACKED_VECTOR2_ARRAY, TYPE_PACKED_VECTOR3_ARRAY:
			var a := []
			for x in v:
				a.append(to_json(x, depth + 1))
			return a
		TYPE_DICTIONARY:
			var d := {}
			for k in v:
				d[str(k)] = to_json(v[k], depth + 1)
			return d
		TYPE_OBJECT:
			if v == null:
				return null
			if v is Node:
				return "%s(%s)" % [v.get_class(), (v as Node).get_path()]
			if v is Resource and not (v as Resource).resource_path.is_empty():
				return "%s(%s)" % [v.get_class(), (v as Resource).resource_path]
			return str(v)
		_:
			return var_to_str(v)
