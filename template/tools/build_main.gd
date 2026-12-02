extends SceneTree
## Generator for scenes/player.tscn and scenes/main.tscn. Edit this, not the .tscn files:
##   gda scene build tools/build_main.gd

const Scene = preload("res://addons/gda/scene.gd")
const PlayerScript = preload("res://scripts/player.gd")


func _initialize() -> void:
	var player_root := _player()
	Scene.save(player_root, "res://scenes/player.tscn")
	player_root.free()
	var main := Node3D.new()
	main.name = "Main"
	main.add_child(_environment())
	main.add_child(_sun())
	main.add_child(_box("Floor", Vector3(40, 1, 40), Vector3(0, -0.5, 0), Color(0.36, 0.4, 0.34)))
	for i in 5:
		var h := 0.3 * (i + 1)
		main.add_child(_box("Step%d" % i, Vector3(2, h, 2), Vector3(-4 + i * 2.0, h / 2.0, -6), Color(0.6, 0.55, 0.5)))
	main.add_child(_box("Wall", Vector3(12, 3, 0.5), Vector3(0, 1.5, -12), Color(0.5, 0.5, 0.56)))
	var player: Node3D = (load("res://scenes/player.tscn") as PackedScene).instantiate()
	player.position = Vector3(0, 1, 0)
	main.add_child(player)
	Scene.save(main, "res://scenes/main.tscn")
	main.free()
	quit()


func _player() -> CharacterBody3D:
	var p := CharacterBody3D.new()
	p.name = "Player"
	p.set_script(PlayerScript)
	var col := CollisionShape3D.new()
	col.name = "Collision"
	var cap := CapsuleShape3D.new()
	cap.radius = 0.4
	cap.height = 1.8
	col.shape = cap
	col.position.y = 0.9
	p.add_child(col)
	var mesh := MeshInstance3D.new()
	mesh.name = "Body"
	var cm := CapsuleMesh.new()
	cm.radius = 0.4
	cm.height = 1.8
	mesh.mesh = cm
	mesh.position.y = 0.9
	p.add_child(mesh)
	var pivot := Node3D.new()
	pivot.name = "Pivot"
	pivot.position.y = 1.5
	p.add_child(pivot)
	var cam := Camera3D.new()
	cam.name = "Camera"
	cam.position = Vector3(0, 0.8, 4.5)
	cam.rotation_degrees.x = -12
	pivot.add_child(cam)
	return p


func _environment() -> WorldEnvironment:
	var we := WorldEnvironment.new()
	we.name = "Environment"
	var env := Environment.new()
	env.background_mode = Environment.BG_SKY
	var sky := Sky.new()
	sky.sky_material = ProceduralSkyMaterial.new()
	env.sky = sky
	env.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
	env.tonemap_mode = Environment.TONE_MAPPER_AGX
	we.environment = env
	return we


func _sun() -> DirectionalLight3D:
	var sun := DirectionalLight3D.new()
	sun.name = "Sun"
	sun.rotation_degrees = Vector3(-50, -30, 0)
	sun.shadow_enabled = true
	return sun


func _box(name: String, size: Vector3, pos: Vector3, color: Color) -> StaticBody3D:
	var body := StaticBody3D.new()
	body.name = name
	body.position = pos
	var col := CollisionShape3D.new()
	col.name = "Collision"
	var shape := BoxShape3D.new()
	shape.size = size
	col.shape = shape
	body.add_child(col)
	var mi := MeshInstance3D.new()
	mi.name = "Mesh"
	var bm := BoxMesh.new()
	bm.size = size
	var mat := StandardMaterial3D.new()
	mat.albedo_color = color
	bm.material = mat
	mi.mesh = bm
	body.add_child(mi)
	return body
