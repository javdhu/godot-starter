class_name GdaScene
extends RefCounted
## Save a node tree built in code as a .tscn. Use from generator scripts:
##   const GdaScene = preload("res://addons/gda/scene.gd")
##   GdaScene.save(root, "res://scenes/level.tscn")
## Owners are set so every node you added is serialized; nodes inside instanced
## sub-scenes keep belonging to their own scene.


static func save(root: Node, path: String) -> Error:
	_own(root, root)
	var packed := PackedScene.new()
	var err := packed.pack(root)
	if err != OK:
		push_error("GdaScene: pack failed for %s: %s" % [path, error_string(err)])
		return err
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	err = ResourceSaver.save(packed, path)
	if err != OK:
		push_error("GdaScene: save failed for %s: %s" % [path, error_string(err)])
		return err
	print("GDA_SAVED ", path)
	return OK


static func _own(node: Node, owner: Node) -> void:
	for child in node.get_children():
		child.owner = owner
		if child.scene_file_path.is_empty():
			_own(child, owner)
