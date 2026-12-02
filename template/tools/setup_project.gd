extends SceneTree
## Applies project settings that are painful to hand-write in project.godot (input map).
## Run: godot --headless --path . --script res://tools/setup_project.gd

const ACTIONS := {
	"move_forward": [KEY_W, KEY_UP],
	"move_back": [KEY_S, KEY_DOWN],
	"move_left": [KEY_A, KEY_LEFT],
	"move_right": [KEY_D, KEY_RIGHT],
	"jump": [KEY_SPACE],
	"pause": [KEY_ESCAPE],
}

const PAD := {
	"move_forward": [JOY_AXIS_LEFT_Y, -1.0],
	"move_back": [JOY_AXIS_LEFT_Y, 1.0],
	"move_left": [JOY_AXIS_LEFT_X, -1.0],
	"move_right": [JOY_AXIS_LEFT_X, 1.0],
}


func _initialize() -> void:
	for action: String in ACTIONS:
		var events: Array[InputEvent] = []
		for key: Key in ACTIONS[action]:
			var ev := InputEventKey.new()
			ev.physical_keycode = key
			events.append(ev)
		if PAD.has(action):
			var m := InputEventJoypadMotion.new()
			m.axis = PAD[action][0]
			m.axis_value = PAD[action][1]
			events.append(m)
		if action == "jump":
			var b := InputEventJoypadButton.new()
			b.button_index = JOY_BUTTON_A
			events.append(b)
		ProjectSettings.set_setting("input/" + action, {"deadzone": 0.2, "events": events})
	var err := ProjectSettings.save()
	print("GDA_SETUP ", error_string(err))
	quit(0 if err == OK else 1)
