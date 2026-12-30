"""Resume a multi-step job from the state file its last run left behind."""
import json
import os

STATE_NAME = "state.json"


def load_state(run_dir):
    path = os.path.join(run_dir, STATE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_state(run_dir, output):
    tmp = os.path.join(run_dir, STATE_NAME + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"status": "done", "output": output}, fh)
    os.replace(tmp, os.path.join(run_dir, STATE_NAME))


def run_step(run_dir, step_id, inputs, do_work):
    state = load_state(run_dir)
    if state and state.get("status") == "done":
        return state["output"]
    output = do_work(inputs)
    save_state(run_dir, output)
    return output
