"""Pollen-parity extras: motor faults, robot health, rename, versions for the update notice."""
from __future__ import annotations

from datetime import datetime, timezone

from reachy_studio import robot_health

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def test_motor_faults_keeps_recent_reports_per_motor():
    lines = [
        "2026-12-16T11:59:30+0000 robot reachy-mini-daemon[1]: Motor 'stewart_3' hardware errors: "
        "['Overheating Error']",
        "2026-12-16T11:59:31+0000 robot reachy-mini-daemon[1]: Motor 'left_antenna' hardware errors: "
        "['Overload Error', 'Electrical Shock Error']",
        # Too old to be a problem now.
        "2026-12-16T10:00:00+0000 robot reachy-mini-daemon[1]: Motor 'body_rotation' hardware errors: "
        "['Overload Error']",
        # Not a motor of the robot.
        "2026-12-16T11:59:32+0000 robot reachy-mini-daemon[1]: Motor 'bogus' hardware errors: ['x']",
        "2026-12-16T11:59:33+0000 robot reachy-mini-daemon[1]: something else",
    ]
    assert robot_health.motor_faults(lines, NOW) == {
        "stewart_3": ["Overheating Error"],
        "left_antenna": ["Overload Error", "Electrical Shock Error"],
    }


def test_software_error_reads_both_places():
    assert robot_health.software_error({"error": "boom"}) == "boom"
    assert robot_health.software_error({"backend_status": {"error": "no motors"}}) == "no motors"
    assert robot_health.software_error({"state": "running"}) is None


def test_health_reads_the_robot_log(local, fakes, robot_id):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    fakes.ROBOT_LOG[:] = [f"{stamp} robot reachy-mini-daemon[1]: Motor 'stewart_2' hardware errors: "
                          "['Overload Error']"]
    try:
        body = local.get(f"/api/robots/{robot_id}/health").json()
    finally:
        fakes.ROBOT_LOG.clear()
    assert body["reachable"] is True and body["log"] is True
    assert body["motors"] == {"stewart_2": ["Overload Error"]}


def test_health_without_faults(local, fakes, robot_id):
    body = local.get(f"/api/robots/{robot_id}/health").json()
    assert body["reachable"] is True and body["motors"] == {} and body["error"] is None


def test_rename_changes_the_robot_and_studio(local, fakes, robot_id):
    r = local.put(f"/api/robots/{robot_id}/name", json={"name": "Reachy Blue"})
    assert r.status_code == 200 and r.json() == {"name": "Reachy Blue"}
    assert fakes.ROBOT_NAME["value"] == "Reachy Blue"
    names = {x["id"]: x["name"] for x in local.get("/api/robots").json()["robots"]}
    assert names[robot_id] == "Reachy Blue"
    assert local.put(f"/api/robots/{robot_id}/name", json={"name": " "}).status_code == 400
    fakes.ROBOT_NAME["value"] = "fakebot"


def test_config_tells_the_versions(local, robot_id):
    cfg = local.get("/api/config").json()
    assert cfg["versions"]["software"].startswith("v") and "-local" in cfg["versions"]["software"]
    assert cfg["versions"]["conversation"].startswith("v")
    assert cfg["robot"]["softwareRef"] == "" and cfg["robot"]["conversationRelease"] == ""


def test_sound_upload_goes_through_studio(local, fakes):
    r = local.post("/api/robot/media/sounds/upload", files={"file": ("beep.wav", b"RIFF0000WAVE", "audio/wav")})
    assert r.status_code == 200 and "beep.wav" in fakes.SOUNDS
    assert local.get("/api/robot/media/sounds").json()["files"][-1] == "beep.wav"
    assert local.delete("/api/robot/media/sounds/beep.wav").status_code == 200
    assert "beep.wav" not in fakes.SOUNDS


def test_versions_seen_are_kept(config, local, robot_id):
    config.update_robot(robot_id, software_ref="v1.16.0-local", conversation_release="pollen")
    r = local.get("/api/config").json()["robot"]
    assert r["softwareRef"] == "v1.16.0-local" and r["conversationRelease"] == "pollen"
