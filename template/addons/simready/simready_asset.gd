class_name SimReadyAsset
extends Node3D
## A physics prop built from a converted UsdPhysics asset: the glTF and the
## `<name>.physics.json` sidecar that `gda asset import-usd` writes next to it.
## `build()` turns every sidecar body into a RigidBody3D (mass, centre of mass,
## inertia, PhysicsMaterial, convex/box/sphere CollisionShape3Ds) holding the
## glTF meshes of that body, and every joint into a Godot joint:
## hinge -> HingeJoint3D (limits; motor drives), slider -> SliderJoint3D
## (limits), a slider or hinge with a spring drive -> Generic6DOFJoint3D (limit
## plus spring on its free axis), ball -> ConeTwistJoint3D, generic6dof ->
## Generic6DOFJoint3D with the authored per-axis limits. Joint zero is the rest
## pose, as in the sidecar.
##
## Options (all optional): `freeze_root` (bool: the root body is frozen static,
## for fixtures), `min_mass` (kg, floor for tiny bodies so joint chains and hand
## drives stay stable; inertia scales with it), `min_link_mass` (the same for
## jointed parts, default `min_mass`), `collision_layer`, `collision_mask`,
## `groups` (Array of StringName added to every body), `movable_groups` (extra
## groups for jointed, non-root bodies), `movable_damp` (linear and angular
## damping of those), `hinge_friction` (N m: undriven hinges hold zero speed up
## to this torque), `joints` ({joint name: {stiffness, damping, target, lower,
## upper}} overrides of the sidecar), `continuous_cd`, `self_collide` (false:
## the asset's own bodies never collide with each other).

signal built

## Root body: the one that is never a joint's body_b (the heaviest of those).
var root_body: RigidBody3D
## Body name -> RigidBody3D
var bodies: Dictionary[String, RigidBody3D] = {}
## Joint name -> Joint3D
var joints: Dictionary[String, Joint3D] = {}
## Joint name -> sidecar joint (after overrides)
var joint_specs: Dictionary[String, Dictionary] = {}
var sidecar: Dictionary = {}

var _friction := 0.0


## Loads `glb_path` (an imported glTF scene) and its sidecar, returns the built prop.
static func load_asset(glb_path: String, options: Dictionary = {}) -> SimReadyAsset:
	var side_path := glb_path.get_basename() + ".physics.json"
	var text := FileAccess.get_file_as_string(side_path)
	if text.is_empty():
		push_error("SimReadyAsset: no sidecar at %s" % side_path)
		return null
	var data: Variant = JSON.parse_string(text)
	if not data is Dictionary:
		push_error("SimReadyAsset: %s is not a JSON object" % side_path)
		return null
	var packed := load(glb_path) as PackedScene
	if packed == null:
		push_error("SimReadyAsset: %s did not load as a scene (run `gda import`)" % glb_path)
		return null
	var a := SimReadyAsset.new()
	a.name = String((data as Dictionary).get("name", glb_path.get_file().get_basename()))
	a.build(packed.instantiate() as Node3D, data as Dictionary, options)
	return a


## Builds bodies and joints under this node from the glTF instance `visual` and the sidecar `data`.
func build(visual: Node3D, data: Dictionary, options: Dictionary = {}) -> void:
	sidecar = data
	var body_specs: Array = data.get("bodies", [])
	var joint_list: Array = data.get("joints", [])
	var as_b := {}
	for j: Dictionary in joint_list:
		if j.get("body_b") != null:
			as_b[String(j["body_b"])] = true
	var root_name := ""
	var root_mass := -1.0
	for b: Dictionary in body_specs:
		if not as_b.has(String(b["name"])) and float(b["mass_kg"]) > root_mass:
			root_mass = float(b["mass_kg"])
			root_name = String(b["name"])
	var min_mass := float(options.get("min_mass", 0.0))
	var min_link_mass := float(options.get("min_link_mass", min_mass))
	_friction = float(options.get("hinge_friction", 0.0))
	for b: Dictionary in body_specs:
		var body := _body(b, visual, min_mass if String(b["name"]) == root_name else min_link_mass, options)
		bodies[body.name] = body
		add_child(body)
		if body.name == root_name:
			root_body = body
			if bool(options.get("freeze_root", false)) or bool(b.get("anchored", false)):
				body.freeze_mode = RigidBody3D.FREEZE_MODE_STATIC
				body.freeze = true
		else:
			for g: StringName in options.get("movable_groups", []):
				body.add_to_group(g)
			# jointed part: hands pull it by the point they hold (XrGrab), its joint sets the path
			body.set_meta(&"grab_by_point", true)
			body.linear_damp = float(options.get("movable_damp", 0.0))
			body.angular_damp = float(options.get("movable_damp", 0.0))
	visual.free()
	if not bool(options.get("self_collide", false)):
		# parts of one asset never collide with each other: converted hulls of neighbouring parts overlap at rest
		var list: Array[RigidBody3D] = bodies.values()
		for i in list.size():
			for k in range(i + 1, list.size()):
				list[i].add_collision_exception_with(list[k])
	var overrides: Dictionary = options.get("joints", {})
	for j: Dictionary in joint_list:
		var spec := j.duplicate(true)
		var o: Dictionary = overrides.get(String(j["name"]), {})
		if not o.is_empty():
			if o.has("lower") or o.has("upper"):
				var lim: Array = spec.get("limits", [0.0, 0.0])
				spec["limits"] = [float(o.get("lower", lim[0])), float(o.get("upper", lim[1]))]
			if o.has("stiffness") or o.has("target") or o.has("damping"):
				var d: Dictionary = spec.get("drive", {"mode": "spring", "stiffness": 0.0, "damping": 0.0, "target": 0.0})
				d["mode"] = "spring"
				for k: String in ["stiffness", "damping", "target"]:
					if o.has(k):
						d[k] = float(o[k])
				spec["drive"] = d
		var joint := _joint(spec)
		if joint != null:
			joints[String(j["name"])] = joint
			joint_specs[String(j["name"])] = spec
			add_child(joint)
	built.emit()


## Joint coordinate (radians or metres from the rest pose) of `joint_name`, measured from the bodies.
func coordinate(joint_name: String) -> float:
	var spec: Dictionary = joint_specs.get(joint_name, {})
	if spec.is_empty():
		return 0.0
	var a: RigidBody3D = bodies.get(String(spec["body_a"])) if spec.get("body_a") != null else null
	var b: RigidBody3D = bodies.get(String(spec["body_b"]))
	var axis := _v3(spec["axis"])
	var origin := _v3(spec["origin"])
	# the joint frame rides on body A; the rest pose of each body is its sidecar transform
	var rest_a := _xf(_body_spec(String(spec["body_a"]))["transform"]) if a != null else Transform3D.IDENTITY
	var rest_b := _xf(_body_spec(String(spec["body_b"]))["transform"])
	var now_a := global_transform.affine_inverse() * a.global_transform if a != null else Transform3D.IDENTITY
	var now_b := global_transform.affine_inverse() * b.global_transform
	# B's pose in A's rest frame
	var rel := rest_a * now_a.affine_inverse() * now_b * rest_b.affine_inverse()
	if String(spec["type"]) == "slider":
		return (rel * origin - origin).dot(axis)
	var q := rel.basis.get_rotation_quaternion()
	var ang := q.get_angle()
	if ang < 1e-6:
		return 0.0
	var signed := ang * signf(q.get_axis().dot(axis))
	return wrapf(signed, -PI, PI)  # get_angle() runs to 2 pi: -2.7 rad can come back as +3.6


## [lower, upper] of a joint's coordinate, or [] when unlimited.
func limits(joint_name: String) -> Array:
	return joint_specs.get(joint_name, {}).get("limits", [])


## Every body back to its sidecar rest pose, at rest.
func reset_pose() -> void:
	for b: Dictionary in sidecar.get("bodies", []):
		var body: RigidBody3D = bodies.get(String(b["name"]))
		if body == null:
			continue
		body.transform = _xf(b["transform"])
		body.linear_velocity = Vector3.ZERO
		body.angular_velocity = Vector3.ZERO


func _body_spec(n: String) -> Dictionary:
	for b: Dictionary in sidecar.get("bodies", []):
		if String(b["name"]) == n:
			return b
	return {}


func _body(b: Dictionary, visual: Node3D, min_mass: float, options: Dictionary) -> RigidBody3D:
	var body := RigidBody3D.new()
	body.name = String(b["name"])
	body.transform = _xf(b["transform"])
	var m := float(b["mass_kg"])
	var scale := 1.0
	if min_mass > 0.0 and m < min_mass:
		scale = min_mass / maxf(m, 1e-6)
		m = min_mass
	body.mass = m
	body.center_of_mass_mode = RigidBody3D.CENTER_OF_MASS_MODE_CUSTOM
	body.center_of_mass = _v3(b["center_of_mass"])
	if b.get("inertia") != null:
		body.inertia = _v3(b["inertia"]) * scale
	var mat: Variant = b.get("material")
	if mat is Dictionary:
		var pm := PhysicsMaterial.new()
		pm.friction = float((mat as Dictionary).get("friction", 0.5))
		pm.bounce = float((mat as Dictionary).get("bounce", 0.0))
		body.physics_material_override = pm
	body.collision_layer = int(options.get("collision_layer", 1))
	body.collision_mask = int(options.get("collision_mask", 1))
	body.continuous_cd = bool(options.get("continuous_cd", false))
	for g: StringName in options.get("groups", []):
		body.add_to_group(g)
	var grasp := PackedVector3Array()
	for gp: Dictionary in b.get("grasp_points", []):
		grasp.append(_v3(gp["origin"]))
	if grasp.is_empty():
		grasp.append(body.center_of_mass)
	body.set_meta(&"grab_points", grasp)
	# visual: the glTF node named after the body holds its meshes in body space
	var src := visual.find_child(body.name, true, false) as Node3D
	var meshes: Array[MeshInstance3D] = []
	if src != null:
		for c in src.get_children():
			src.remove_child(c)
			body.add_child(c)
			_owned(c, meshes)
	# Shapes go straight onto the body through shape owners (one per transform), not CollisionShape3D nodes:
	# a decomposed appliance carries hundreds of hulls, and scenes budget their node counts.
	# Built at runtime; a packed scene would not keep them.
	var hull_owner := -1
	for s: Dictionary in b.get("shapes", []):
		match String(s["type"]):
			"convex":
				var cs := ConvexPolygonShape3D.new()
				var pts := PackedVector3Array()
				var flat: Array = s["points"]
				for k in range(0, flat.size(), 3):
					pts.append(Vector3(float(flat[k]), float(flat[k + 1]), float(flat[k + 2])))
				cs.points = pts
				# Jolt's default 4 cm convex radius exceeds a fork; flat hulls (a rivet disc) cannot build at all
				var ext := _extent(pts)
				if ext.x < 0.002 or ext.y < 0.002 or ext.z < 0.002:
					var bs := BoxShape3D.new()
					bs.size = ext.max(Vector3.ONE * 0.002)
					_add_shape(body, bs, Transform3D(Basis.IDENTITY, _mid(pts)))
					continue
				cs.margin = clampf(ext[ext.min_axis_index()] * 0.1, 0.0005, 0.01)
				if hull_owner < 0:
					hull_owner = body.create_shape_owner(body)
				body.shape_owner_add_shape(hull_owner, cs)
			"box":
				var bs := BoxShape3D.new()
				bs.size = _v3(s["size"]).max(Vector3.ONE * 0.002)
				_add_shape(body, bs, _xf(s))
			"sphere":
				var ss := SphereShape3D.new()
				ss.radius = maxf(0.001, float(s["radius"]))
				_add_shape(body, ss, _xf(s))
	if body.get_shape_owners().is_empty():
		# no colliders authored: one hull per mesh of the body
		for mi in meshes:
			_add_shape(body, mi.mesh.create_convex_shape(true, true), mi.transform)
	return body


static func _extent(pts: PackedVector3Array) -> Vector3:
	var lo := Vector3.INF
	var hi := -Vector3.INF
	for q in pts:
		lo = lo.min(q)
		hi = hi.max(q)
	return hi - lo


static func _mid(pts: PackedVector3Array) -> Vector3:
	var lo := Vector3.INF
	var hi := -Vector3.INF
	for q in pts:
		lo = lo.min(q)
		hi = hi.max(q)
	return (lo + hi) * 0.5


static func _add_shape(body: CollisionObject3D, shape: Shape3D, xf: Transform3D) -> void:
	var o := body.create_shape_owner(body)
	body.shape_owner_add_shape(o, shape)
	body.shape_owner_set_transform(o, xf)


## Collision shapes on `body` (shape owners included), for budgets and tests.
static func shape_count(body: CollisionObject3D) -> int:
	var n := 0
	for o: int in body.get_shape_owners():
		n += body.shape_owner_get_shape_count(o)
	return n


func _owned(n: Node, meshes: Array[MeshInstance3D]) -> void:
	if n is MeshInstance3D:
		meshes.append(n as MeshInstance3D)
	for c in n.get_children():
		_owned(c, meshes)


func _joint(j: Dictionary) -> Joint3D:
	var b: RigidBody3D = bodies.get(String(j["body_b"])) if j.get("body_b") != null else null
	var a: RigidBody3D = bodies.get(String(j["body_a"])) if j.get("body_a") != null else null
	if b == null and a == null:
		return null
	var axis := _v3(j["axis"]).normalized()
	var ref := _v3(j["ref"]).normalized()
	var origin := _v3(j["origin"])
	var kind := String(j["type"])
	var drive: Dictionary = j.get("drive", {})
	var spring := String(drive.get("mode", "")) == "spring"
	var lim: Array = j.get("limits", [])
	var joint: Joint3D
	if kind == "hinge" and not spring:
		var h := HingeJoint3D.new()
		h.transform = Transform3D(Basis(ref, axis.cross(ref), axis), origin)  # hinge axis: local Z
		h.set_flag(HingeJoint3D.FLAG_USE_LIMIT, lim.size() == 2)
		if lim.size() == 2:
			# HingeJoint3D's angle runs against the right-hand rule about its Z (measured on Jolt, Godot 4.8):
			# a sidecar range [lo, hi] about `axis` is [-hi, -lo] for the joint
			h.set_param(HingeJoint3D.PARAM_LIMIT_LOWER, -float(lim[1]))
			h.set_param(HingeJoint3D.PARAM_LIMIT_UPPER, -float(lim[0]))
		if String(drive.get("mode", "")) == "motor":
			h.set_flag(HingeJoint3D.FLAG_ENABLE_MOTOR, true)
			# same sign flip as the limits
			h.set_param(HingeJoint3D.PARAM_MOTOR_TARGET_VELOCITY, -float(drive["target_velocity"]))
			if drive.get("max_force") != null:
				h.set_param(HingeJoint3D.PARAM_MOTOR_MAX_IMPULSE, float(drive["max_force"]))
		elif _friction > 0.0:
			# joint friction: a motor holding zero speed with a small torque limit (Jolt reads max impulse as torque)
			h.set_flag(HingeJoint3D.FLAG_ENABLE_MOTOR, true)
			h.set_param(HingeJoint3D.PARAM_MOTOR_TARGET_VELOCITY, 0.0)
			h.set_param(HingeJoint3D.PARAM_MOTOR_MAX_IMPULSE, _friction)
		joint = h
	elif kind == "slider" and not spring:
		var s := SliderJoint3D.new()
		s.transform = Transform3D(Basis(axis, ref, axis.cross(ref)), origin)  # slider axis: local X
		if lim.size() == 2:
			s.set_param(SliderJoint3D.PARAM_LINEAR_LIMIT_LOWER, float(lim[0]))
			s.set_param(SliderJoint3D.PARAM_LINEAR_LIMIT_UPPER, float(lim[1]))
		else:
			s.set_param(SliderJoint3D.PARAM_LINEAR_LIMIT_LOWER, 1.0)
			s.set_param(SliderJoint3D.PARAM_LINEAR_LIMIT_UPPER, -1.0)  # lower > upper: free
		joint = s
	elif kind == "ball":
		var c := ConeTwistJoint3D.new()
		c.transform = Transform3D(Basis(axis, ref, axis.cross(ref)), origin)  # twist axis: local X
		var cone: Array = j.get("cone_limits", [])
		c.set_param(ConeTwistJoint3D.PARAM_SWING_SPAN, float(cone[0]) if cone.size() > 0 else PI)
		c.set_param(ConeTwistJoint3D.PARAM_TWIST_SPAN, PI)
		joint = c
	else:
		# Generic6DOF: free axis is local X (slider: translation, hinge: rotation), everything else locked
		var g := Generic6DOFJoint3D.new()
		g.transform = Transform3D(Basis(axis, ref, axis.cross(ref)), origin)
		for set_flag: Callable in [g.set_flag_x, g.set_flag_y, g.set_flag_z]:
			set_flag.call(Generic6DOFJoint3D.FLAG_ENABLE_LINEAR_LIMIT, true)
			set_flag.call(Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_LIMIT, true)
		for set_param: Callable in [g.set_param_x, g.set_param_y, g.set_param_z]:
			for p: int in [Generic6DOFJoint3D.PARAM_LINEAR_LOWER_LIMIT, Generic6DOFJoint3D.PARAM_LINEAR_UPPER_LIMIT,
					Generic6DOFJoint3D.PARAM_ANGULAR_LOWER_LIMIT, Generic6DOFJoint3D.PARAM_ANGULAR_UPPER_LIMIT]:
				set_param.call(p, 0.0)
		if kind == "slider" or kind == "hinge":
			var linear := kind == "slider"
			var lo := float(lim[0]) if lim.size() == 2 else -1e6
			var hi := float(lim[1]) if lim.size() == 2 else 1e6
			if linear:
				g.set_flag_x(Generic6DOFJoint3D.FLAG_ENABLE_LINEAR_LIMIT, lim.size() == 2)
				g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_LOWER_LIMIT, lo)
				g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_UPPER_LIMIT, hi)
			else:
				# angular coordinates run against the right-hand rule, as on HingeJoint3D
				g.set_flag_x(Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_LIMIT, lim.size() == 2)
				g.set_param_x(Generic6DOFJoint3D.PARAM_ANGULAR_LOWER_LIMIT, -hi)
				g.set_param_x(Generic6DOFJoint3D.PARAM_ANGULAR_UPPER_LIMIT, -lo)
			if spring:
				var f := Generic6DOFJoint3D.FLAG_ENABLE_LINEAR_SPRING if linear else Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_SPRING
				g.set_flag_x(f, true)
				g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_SPRING_STIFFNESS if linear else Generic6DOFJoint3D.PARAM_ANGULAR_SPRING_STIFFNESS, float(drive["stiffness"]))
				g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_SPRING_DAMPING if linear else Generic6DOFJoint3D.PARAM_ANGULAR_SPRING_DAMPING, float(drive.get("damping", 0.0)))
				var eq := float(drive.get("target", 0.0))
				g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_SPRING_EQUILIBRIUM_POINT if linear else Generic6DOFJoint3D.PARAM_ANGULAR_SPRING_EQUILIBRIUM_POINT, eq if linear else -eq)
				if drive.get("max_force") != null:
					g.set_param_x(Generic6DOFJoint3D.PARAM_LINEAR_DRIVE_FORCE_LIMIT if linear else Generic6DOFJoint3D.PARAM_ANGULAR_DRIVE_TORQUE_LIMIT, float(drive["max_force"]))
		else:
			var dl: Dictionary = j.get("dof_limits", {})
			var setters: Array[Callable] = [g.set_param_x, g.set_param_y, g.set_param_z]
			var flags: Array[Callable] = [g.set_flag_x, g.set_flag_y, g.set_flag_z]
			for k in 3:
				for pair: Array in [["trans", Generic6DOFJoint3D.FLAG_ENABLE_LINEAR_LIMIT, Generic6DOFJoint3D.PARAM_LINEAR_LOWER_LIMIT, Generic6DOFJoint3D.PARAM_LINEAR_UPPER_LIMIT],
						["rot", Generic6DOFJoint3D.FLAG_ENABLE_ANGULAR_LIMIT, Generic6DOFJoint3D.PARAM_ANGULAR_LOWER_LIMIT, Generic6DOFJoint3D.PARAM_ANGULAR_UPPER_LIMIT]]:
					var key := String(pair[0]) + "XYZ"[k]
					if not dl.has(key):
						flags[k].call(int(pair[1]), false)  # not authored: free
						continue
					var l: Array = dl[key]
					if l[0] == null or l[1] == null or float(l[0]) > float(l[1]):
						flags[k].call(int(pair[1]), false)
					elif String(pair[0]) == "rot":
						setters[k].call(int(pair[2]), -float(l[1]))
						setters[k].call(int(pair[3]), -float(l[0]))
					else:
						setters[k].call(int(pair[2]), float(l[0]))
						setters[k].call(int(pair[3]), float(l[1]))
		joint = g
	joint.name = String(j["name"])
	# node paths are relative to the joint, a sibling of the bodies
	if a != null:
		joint.node_a = NodePath("../" + a.name)
	if b != null:
		joint.node_b = NodePath("../" + b.name)
	joint.exclude_nodes_from_collision = true
	return joint


static func _v3(v: Variant) -> Vector3:
	var a: Array = v
	return Vector3(float(a[0]), float(a[1]), float(a[2]))


static func _xf(d: Dictionary) -> Transform3D:
	var bs: Array = d.get("basis", [[1, 0, 0], [0, 1, 0], [0, 0, 1]])
	return Transform3D(Basis(_v3(bs[0]), _v3(bs[1]), _v3(bs[2])), _v3(d.get("origin", [0, 0, 0])))
