"""Build the review packet for one workflow step and hand it to the reviewer."""
import hashlib
import json
import os

RUNS_DIR = os.path.expanduser("~/.local/share/reviewer/runs")


def safe(part):
    return hashlib.sha256(str(part).encode("utf-8")).hexdigest()[:24]


def packet_path(run_id, step_id):
    return os.path.join(RUNS_DIR, safe(run_id), safe(step_id) + ".packet.json")


def build_packet(goal, files):
    return {"goal": goal, "files": sorted(files), "version": 2}


def write_packet(run_id, step_id, goal, files):
    path = packet_path(run_id, step_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(build_packet(goal, files), fh)
    return path


def send_to_reviewer(run_id, step_id, goal, files, client):
    path = write_packet(run_id, step_id, goal, files)
    with open(path, encoding="utf-8") as fh:
        packet = json.load(fh)
    return client.submit(packet)
