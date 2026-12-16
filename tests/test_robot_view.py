"""Robot tab's live 3D view: the model files, and the state the view asks the robot for."""
from __future__ import annotations

import json
from pathlib import Path

MODEL = Path(__file__).resolve().parent.parent / "web" / "model"


def test_model_files_are_complete():
    frames = json.loads((MODEL / "robot.json").read_text())
    assert len(frames["horns"]) == 6
    for h in frames["horns"]:
        assert len(h["T"]) == 16 and len(h["tip"]) == 3 and len(h["head_point"]) == 3
    for key in ("yaw", "antenna_left", "antenna_right"):
        assert len(frames[key]["T"]) == 16 and len(frames[key]["axis"]) == 3
    glb = (MODEL / "robot.glb").read_bytes()
    assert glb[:4] == b"glTF"
    chunk = json.loads(glb[20:20 + int.from_bytes(glb[12:16], "little")])
    names = {n.get("name") for n in chunk["nodes"]}
    assert {"foot", "body", "head", "antenna_left", "antenna_right"} <= names
    assert {f"horn_{k}" for k in range(1, 7)} <= names


def test_full_state_is_relayed_with_the_view_options(local, fakes):
    r = local.get("/api/robot/state/full?with_control_mode=false&with_head_joints=true"
                  "&with_doa=true&use_pose_matrix=true")
    body = r.json()
    assert len(body["head_pose"]["m"]) == 16 and body["doa"]["speech_detected"] is True
    sent = fakes.ROBOT_REQUESTS[-1]
    assert sent["path"] == "state/full"
    assert sent["query"] == {"with_control_mode": "false", "with_head_joints": "true",
                             "with_doa": "true", "use_pose_matrix": "true"}
    assert local.get("/api/robot/state/doa").json() == {"angle": 1.1, "speech_detected": True}
