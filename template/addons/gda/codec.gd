extends RefCounted
## Typed JSON <-> Variant codec for agent property access (ported from godot-agent).
## Tagged values: {"$type": "Vector3", "value": [x, y, z]}; supports Vector2/2i/3/3i/4, Color,
## Quaternion, Rect2. Writes are checked against the property's declared type.

const PROTECTED := ["script", "owner", "name", "multiplayer", "process_mode", "process_priority",
	"process_physics_priority"]
const TAGS := {
	"Vector2": [TYPE_VECTOR2, 2], "Vector2i": [TYPE_VECTOR2I, 2], "Vector3": [TYPE_VECTOR3, 3],
	"Vector3i": [TYPE_VECTOR3I, 3], "Vector4": [TYPE_VECTOR4, 4], "Color": [TYPE_COLOR, 4],
	"Quaternion": [TYPE_QUATERNION, 4], "Rect2": [TYPE_RECT2, 4],
}


static func encode(value: Variant, depth: int = 0) -> Variant:
	if depth > 8:
		return {"$truncated": true}
	match typeof(value):
		TYPE_NIL, TYPE_BOOL, TYPE_INT, TYPE_FLOAT, TYPE_STRING:
			return value
		TYPE_STRING_NAME, TYPE_NODE_PATH:
			return str(value)
		TYPE_VECTOR2, TYPE_VECTOR2I:
			return {"$type": type_string(typeof(value)), "value": [value.x, value.y]}
		TYPE_VECTOR3, TYPE_VECTOR3I:
			return {"$type": type_string(typeof(value)), "value": [value.x, value.y, value.z]}
		TYPE_VECTOR4, TYPE_QUATERNION:
			return {"$type": type_string(typeof(value)), "value": [value.x, value.y, value.z, value.w]}
		TYPE_COLOR:
			return {"$type": "Color", "value": [value.r, value.g, value.b, value.a]}
		TYPE_RECT2:
			return {"$type": "Rect2", "value": [value.position.x, value.position.y, value.size.x, value.size.y]}
		TYPE_ARRAY:
			var out: Array = []
			for item: Variant in (value as Array).slice(0, 256):
				out.append(encode(item, depth + 1))
			return out
		TYPE_DICTIONARY:
			var out := {}
			for key: Variant in (value as Dictionary).keys().slice(0, 256):
				out[str(key)] = encode(value[key], depth + 1)
			return out
		TYPE_OBJECT:
			if not is_instance_valid(value):
				return null
			if value is Node and (value as Node).is_inside_tree():
				return {"$type": (value as Node).get_class(), "path": str((value as Node).get_path())}
			if value is Resource:
				return {"$type": (value as Resource).get_class(), "resource_path": (value as Resource).resource_path}
			return {"$type": (value as Object).get_class()}
	return {"$type": type_string(typeof(value)), "display": str(value).left(1024)}


static func decode(value: Variant, target_type: int) -> Dictionary:
	if value is Dictionary and (value as Dictionary).has("$type"):
		var tag: String = str(value["$type"])
		var items: Variant = value.get("value", [])
		if not TAGS.has(tag) or not items is Array:
			return {"error": "unsupported tagged value " + tag}
		var n: Array = items
		for x: Variant in n:
			if not (x is float or x is int):
				return {"error": "components must be numbers"}
		if TAGS[tag][0] != target_type or n.size() != TAGS[tag][1]:
			return {"error": "%s does not match property type %s" % [tag, type_string(target_type)]}
		match tag:
			"Vector2": return {"value": Vector2(n[0], n[1])}
			"Vector2i": return {"value": Vector2i(int(n[0]), int(n[1]))}
			"Vector3": return {"value": Vector3(n[0], n[1], n[2])}
			"Vector3i": return {"value": Vector3i(int(n[0]), int(n[1]), int(n[2]))}
			"Vector4": return {"value": Vector4(n[0], n[1], n[2], n[3])}
			"Color": return {"value": Color(n[0], n[1], n[2], n[3])}
			"Quaternion": return {"value": Quaternion(n[0], n[1], n[2], n[3])}
			"Rect2": return {"value": Rect2(n[0], n[1], n[2], n[3])}
	if typeof(value) == target_type or target_type == TYPE_NIL:
		return {"value": value}
	if target_type == TYPE_INT and value is float and value == floorf(value):
		return {"value": int(value)}
	if target_type == TYPE_FLOAT and value is int:
		return {"value": float(value)}
	if target_type == TYPE_STRING_NAME and value is String:
		return {"value": StringName(value)}
	if target_type == TYPE_NODE_PATH and value is String:
		return {"value": NodePath(value)}
	if target_type == TYPE_OBJECT and value is String and str(value).begins_with("res://"):
		var res: Resource = load(str(value))
		return {"value": res} if res else {"error": "cannot load " + str(value)}
	return {"error": "expected %s, got %s" % [type_string(target_type), type_string(typeof(value))]}


static func known_properties(obj: Object) -> Dictionary:
	var known := {}
	for info: Dictionary in obj.get_property_list():
		known[str(info.name)] = info
	return known


static func properties(obj: Object, names: Array) -> Dictionary:
	var known := known_properties(obj)
	var values := {}
	for name: Variant in names:
		if not known.has(str(name)):
			return {"error": "unknown property: " + str(name)}
		values[str(name)] = encode(obj.get(str(name)))
	return {"properties": values}


## Returns {"decoded": {name: value}} or {"error"}. Does not modify obj.
static func decode_properties(obj: Object, values: Dictionary) -> Dictionary:
	var known := known_properties(obj)
	var decoded := {}
	for name: Variant in values:
		var key := str(name)
		if key in PROTECTED:
			return {"error": "protected property: " + key}
		if not known.has(key) or int(known[key].usage) & PROPERTY_USAGE_READ_ONLY:
			return {"error": "unknown or read-only property: " + key}
		var r := decode(values[name], int(known[key].type))
		if r.has("error"):
			return {"error": key + ": " + str(r.error)}
		decoded[key] = r.value
	return {"decoded": decoded}


static func set_properties(obj: Object, values: Dictionary) -> Dictionary:
	var r := decode_properties(obj, values)
	if r.has("error"):
		return r
	for key: String in r.decoded:
		obj.set(key, r.decoded[key])
	return properties(obj, values.keys())


static func tree(node: Node, remaining: int = 5, budget: Array = [256]) -> Dictionary:
	budget[0] -= 1
	var out := {"name": str(node.name), "class": node.get_class()}
	var script: Script = node.get_script()
	if script:
		out["script"] = script.resource_path
	if not node.scene_file_path.is_empty() and node.owner != null:
		out["instance"] = node.scene_file_path
	if remaining > 0 and node.get_child_count() > 0:
		var kids: Array = []
		for child in node.get_children():
			if budget[0] <= 0:
				out["truncated"] = true
				break
			kids.append(tree(child, remaining - 1, budget))
		out["children"] = kids
	elif node.get_child_count() > 0:
		out["child_count"] = node.get_child_count()
	return out
