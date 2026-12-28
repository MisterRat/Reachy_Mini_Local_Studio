from __future__ import annotations

import ipaddress
import json

import pytest

from reachy_studio import daemon_swap, discovery, robot_backup


def _verified_backup(config, rid, name="2026-12-14_120000"):
    """Put a verified backup of robot *rid* in Studio's backup folder."""
    folder = robot_backup.robot_folder(config.folder / "backups", rid) / name
    folder.mkdir(parents=True)
    (folder / robot_backup.ARCHIVE).write_bytes(b"archive")
    (folder / robot_backup.MANIFEST).write_text(json.dumps({
        "created": "2026-12-14T12:00:00", "verified": True,
        "archive": {"bytes": 7, "sha256": robot_backup.sha256_file(folder / robot_backup.ARCHIVE)},
        "software": {"daemon": "Pollen official 1.16.0 (PyPI)"}, "files": 3}))
    return folder


def _wait(local, job):
    import time
    for _ in range(200):
        j = local.get(f"/api/jobs/{job}").json()
        if j["state"] != "running":
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_window_needs_no_login_but_lan_does(local, remote, config):
    assert local.get("/api/session").json() == {"authenticated": True, "auth_required": False}
    assert local.get("/api/config").status_code == 200
    assert remote.get("/api/session").json()["authenticated"] is False
    assert remote.get("/api/config").status_code == 401
    # Remote access on: the Studio token unlocks it.
    local.put("/api/settings", json={"ui_remote_access": True})
    token = local.get("/api/settings/secret/ui_token").json()["value"]
    assert remote.post("/api/login", json={"token": "nope"}).status_code == 401
    assert remote.post("/api/login", json={"token": token}).status_code == 200
    assert remote.get("/api/config").status_code == 200
    assert remote.get("/api/settings/secret/ui_token").status_code == 200
    # ...and turning it off locks phones out again, even with the cookie.
    local.put("/api/settings", json={"ui_remote_access": False})
    assert remote.get("/api/config").status_code == 401


def test_config_gives_the_window_the_active_robot(local, config):
    body = local.get("/api/config").json()
    assert body["robot"]["name"] == "fakebot" and body["robot"]["token"] == "robot-tok"
    assert body["llm"] == {"enabled": True, "model": "fake-vision", "textOnly": []}
    assert "llm-key" not in str(body)


def test_robot_crud_and_select(local, config):
    r = local.post("/api/robots", json={"name": "kitchen", "host": "10.0.0.9", "token": "k-tok"}).json()
    assert r["tokenSet"] and not r["active"]
    robots = local.get("/api/robots").json()
    assert [x["name"] for x in robots["robots"]] == ["fakebot", "kitchen"]
    assert local.post(f"/api/robots/{r['id']}/select").json() == {"ok": True}
    assert local.get("/api/config").json()["robot"]["host"] == "10.0.0.9"
    assert local.get(f"/api/robots/{r['id']}/token").json() == {"token": "k-tok"}
    local.put(f"/api/robots/{r['id']}", json={"name": "Kitchen bot", "token": ""})
    assert local.get(f"/api/robots/{r['id']}/token").json() == {"token": None}
    local.delete(f"/api/robots/{r['id']}")
    assert len(local.get("/api/robots").json()["robots"]) == 1
    assert config.settings.active_robot == config.settings.robots[0].id
    assert local.post("/api/robots", json={"host": " "}).status_code == 400


def test_robot_status_and_proxy_use_the_token(local, config, fakes):
    rid = config.settings.robots[0].id
    st = local.get(f"/api/robots/{rid}/status").json()
    assert st["reachable"] and st["authorized"] and st["daemon"]["robot_name"] == "fakebot"
    local.get("/api/robot/daemon/status", headers={"Origin": "http://evil"})
    assert fakes.ROBOT_REQUESTS[-1]["auth"] == "Bearer robot-tok"
    assert fakes.ROBOT_REQUESTS[-1]["origin"] is None
    config.set_robot_token(rid, "wrong")
    st = local.get(f"/api/robots/{rid}/status").json()
    assert st["reachable"] and not st["authorized"]


def test_llm_and_speech_relay(local, config, fakes):
    assert [m["id"] for m in local.get("/api/models").json()["data"]] == ["fake-vision", "fake-small"]
    r = local.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.json()["choices"][0]["message"]["content"] == "You said: hi"
    sent = [x for x in fakes.LLM_REQUESTS if x["path"] == "/v1/chat/completions"][-1]
    assert sent["body"]["model"] == "fake-vision" and sent["auth"] == "Bearer llm-key"
    stt = local.post("/api/stt", files={"file": ("a.webm", b"x" * 3000, "audio/webm")})
    assert stt.json() == {"text": "hello robot"}
    r = local.post("/api/tts", json={"input": "hello"})
    assert r.content[:4] == b"RIFF"
    local.put("/api/settings", json={"tts_enabled": False})
    assert local.post("/api/tts", json={"input": "x"}).status_code == 503


def test_settings_keep_secrets_secret(local, config):
    body = local.put("/api/settings", json={"llm_model": "other", "secrets": {"llm_api_key": "new-key"},
                                            "mcp_enabled": True, "bogus": 1}).json()
    assert body["llm_model"] == "other" and body["mcp_enabled"] is True
    assert body["secretsSet"]["llm_api_key"] and body["secretsSet"]["mcp_token"]
    assert "new-key" not in str(body)
    assert config.secrets.get("llm_api_key") == "new-key"
    old = local.get("/api/settings/secret/mcp_token").json()["value"]
    new = local.post("/api/settings/secret/mcp_token/regenerate").json()["value"]
    assert old != new and len(new) == 43
    assert local.get("/api/settings/secret/llm_api_key").status_code == 404
    # Persisted
    from reachy_studio.config import Config
    again = Config(folder=config.folder, use_keyring=False)
    assert again.settings.llm_model == "other" and again.robot_token(again.settings.robots[0].id) == "robot-tok"


def test_discover(local, monkeypatch, config):
    monkeypatch.setattr(discovery, "discover", lambda scan=True: [
        discovery.Found("127.0.0.1", "fakebot", 8000, "token"), discovery.Found("10.0.0.5", "other", 8000, "open")])
    found = local.post("/api/discover", json={"scan": False}).json()["found"]
    assert [(f["name"], f["known"]) for f in found] == [("fakebot", True), ("other", False)]


def test_discover_on_a_hotspot(local, monkeypatch, config):
    """Every robot has the same address on its hotspot: only its identity tells which it is."""
    mine = config.settings.robots[0]
    other = config.add_robot("Another", discovery.HOTSPOT_HOST)
    config.update_robot(mine.id, ssh_host_key="ssh-ed25519 MINE")
    config.update_robot(other.id, ssh_host_key="ssh-ed25519 OTHER")
    here = {"key": "ssh-ed25519 MINE"}
    monkeypatch.setattr(daemon_swap, "same_identity", lambda host, key: key == here["key"])
    monkeypatch.setattr(discovery, "discover", lambda scan=True: [discovery.Found(discovery.HOTSPOT_HOST, "Reachy")])
    monkeypatch.setattr(discovery, "hotspot_in_range", lambda: True)
    got = local.post("/api/discover", json={}).json()
    assert got["hotspot"] == {"ssid": "reachy-mini-ap", "password": "reachy-mini", "inRange": True}
    assert got["found"][0]["hotspot"] and got["found"][0]["knownId"] == mine.id
    here["key"] = "ssh-ed25519 A-NEW-ONE"
    assert local.post("/api/discover", json={}).json()["found"][0]["knownId"] is None
    # The quick look doesn't search the network.
    monkeypatch.setattr(discovery, "discover", None)
    monkeypatch.setattr(discovery, "probe_hotspot", lambda: None)
    assert local.post("/api/discover", json={"hotspotOnly": True}).json()["found"] == []


@pytest.mark.parametrize("platform,code,out,seen", [
    ("win32", 0, "Interface name : Wi-Fi\r\n\r\nSSID 1 : Home\r\n    Authentication : Open\r\n"
     "SSID 2 : reachy-mini-ap\r\n", True),
    ("win32", 0, "Naam van interface : Wi-Fi\r\n\r\nSSID 1 : reachy-mini-ap-2\r\n", False),
    ("win32", 1, "Network shell commands need location permission\r\n", None),
    ("linux", 0, "Home\n\nreachy-mini-ap\n", True),
    ("linux", 0, "", None),
    ("darwin", 0, "reachy-mini-ap", None),
])
def test_hotspot_in_range(monkeypatch, platform, code, out, seen):
    from types import SimpleNamespace
    monkeypatch.setattr(discovery.sys, "platform", platform)
    monkeypatch.setattr(discovery.subprocess, "run",
                        lambda *_a, **_kw: SimpleNamespace(returncode=code, stdout=out.encode()))
    assert discovery.hotspot_in_range() is seen


def test_hotspot_check_without_the_tool_or_off_its_network(monkeypatch):
    def missing(*_a, **_kw):
        raise FileNotFoundError("netsh")

    monkeypatch.setattr(discovery.subprocess, "run", missing)
    assert discovery.hotspot_in_range() is None
    asked = []
    monkeypatch.setattr(discovery, "probe", lambda host: asked.append(host))
    monkeypatch.setattr(discovery, "local_networks", lambda: [ipaddress.IPv4Network("192.0.2.0/24")])
    assert discovery.probe_hotspot() is None and not asked  # nothing is sent on another network
    monkeypatch.setattr(discovery, "local_networks", lambda: [ipaddress.IPv4Network("10.42.0.0/24")])
    discovery.probe_hotspot()
    assert asked == ["10.42.0.1"]


def test_probe_identifies_robots(fakes):
    from conftest import ROBOT_PORT
    found = discovery.probe("127.0.0.1", ROBOT_PORT)
    assert found and found.access == "token"
    fakes.ROBOT_TOKEN["value"] = None
    found = discovery.probe("127.0.0.1", ROBOT_PORT)
    assert found and found.access == "open" and found.name == "fakebot"
    from conftest import LLM_PORT
    assert discovery.probe("127.0.0.1", LLM_PORT) is None


def test_daemon_job_stores_the_new_token(local, config, monkeypatch):
    class FakeRobot:
        def __init__(self, host, user, password, token=None, host_key=""):
            assert (user, password) == ("pollen", "secret")
        def check_is_reachy(self):
            pass
        def close(self):
            pass

    def fake_change(robot, action, **kw):
        daemon_swap.log("installing…")
        return daemon_swap.Result(daemon_swap.Installed("1.0", "git", "main", "https://github.com/MisterRat/reachy_mini.git"),
                                  "fresh-token", True, "~/daemon-swap/backup-x")

    monkeypatch.setattr(daemon_swap, "Robot", FakeRobot)
    monkeypatch.setattr(daemon_swap, "change", fake_change)
    fresh = []
    monkeypatch.setattr(robot_backup, "make_backup", lambda *a, **k: fresh.append(a[2]))
    rid = config.settings.robots[0].id
    _verified_backup(config, rid)
    job = local.post(f"/api/robots/{rid}/daemon", json={"action": "fork", "sshPassword": "secret"}).json()["job"]
    import time
    for _ in range(100):
        j = local.get(f"/api/jobs/{job}").json()
        if j["state"] != "running":
            break
        time.sleep(0.02)
    assert j["state"] == "done", j
    assert j["result"]["token"] == "fresh-token" and any("installing" in x for x in j["lines"])
    assert config.robot_token(rid) == "fresh-token"
    assert fresh == [rid]  # a fresh full backup before the change
    assert local.post(f"/api/robots/{rid}/daemon", json={"action": "nope"}).status_code == 400


def test_no_change_without_a_verified_backup(local, config, monkeypatch):
    rid = config.settings.robots[0].id
    for action in ("fork", "pollen", "restore", "new-token", "remote", "delete-backups"):
        r = local.post(f"/api/robots/{rid}/daemon", json={"action": action})
        assert r.status_code == 409 and "backup" in r.json()["detail"], action
    assert local.put(f"/api/robots/{rid}/idle", json={"enabled": True}).status_code == 409
    info = local.get(f"/api/robots/{rid}/backups").json()
    assert info == {**info, "backups": [], "verified": False, "required": True}
    # An unverified (half-made) backup doesn't count.
    folder = _verified_backup(config, rid)
    m = json.loads((folder / robot_backup.MANIFEST).read_text())
    (folder / robot_backup.MANIFEST).write_text(json.dumps({**m, "verified": False}))
    assert local.put(f"/api/robots/{rid}/idle", json={"enabled": True}).status_code == 409


def test_backups_listed_and_deleted(local, config):
    rid = config.settings.robots[0].id
    _verified_backup(config, rid, "2026-12-14_120000")
    info = local.get(f"/api/robots/{rid}/backups").json()
    assert info["verified"] and info["backups"][0]["name"] == "2026-12-14_120000"
    assert info["backups"][0]["software"].startswith("Pollen")
    assert local.delete(f"/api/robots/{rid}/backups/nope").status_code == 404
    assert local.delete(f"/api/robots/{rid}/backups/2026-12-14_120000").json() == {"ok": True}
    assert not local.get(f"/api/robots/{rid}/backups").json()["verified"]


def test_check_makes_the_first_backup(local, config, monkeypatch):
    class FakeRobot:
        def __init__(self, host, user, password, token=None, host_key=""):
            pass
        def check_is_reachy(self):
            pass
        def installed(self):
            return daemon_swap.Installed("1.16.0", "pypi")
        def close(self):
            pass

    made = []

    def fake_backup(robot, root, robot_id, name, progress=None):
        made.append(robot_id)
        return type("B", (), {"name": "2026-12-14_130000"})()

    monkeypatch.setattr(daemon_swap, "Robot", FakeRobot)
    monkeypatch.setattr(robot_backup, "make_backup", fake_backup)
    rid = config.settings.robots[0].id
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "status"}).json()["job"])
    assert j["state"] == "done" and j["result"]["backup"] == "2026-12-14_130000" and made == [rid]
    # With a backup already there, checking doesn't make another.
    _verified_backup(config, rid)
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "status"}).json()["job"])
    assert j["result"]["backup"] is None and made == [rid]


def test_idle_settings_round_trip(local, config):
    import fake_services as fs
    rid = config.settings.robots[0].id
    _verified_backup(config, rid)
    got = local.get(f"/api/robots/{rid}/idle").json()
    assert got["supported"] and got["settings"]["enabled"] is False
    saved = local.put(f"/api/robots/{rid}/idle", json={"enabled": True, "pace": "calm", "moves": True,
                                                         "junk": 1}).json()
    assert saved["settings"]["enabled"] is True and saved["settings"]["pace"] == "calm"
    assert saved["settings"]["moves"] is True
    assert "junk" not in fs.IDLE["settings"]
    fs.IDLE["supported"] = False
    try:
        got = local.get(f"/api/robots/{rid}/idle").json()
        assert not got["supported"] and "private robot software" in got["detail"]
        assert local.put(f"/api/robots/{rid}/idle", json={"enabled": True}).status_code == 409
    finally:
        fs.IDLE["supported"] = True
        fs.IDLE["settings"]["enabled"] = False
        fs.IDLE["settings"]["moves"] = False


def test_daemon_job_on_simulator_explains(local, config, monkeypatch):
    monkeypatch.setattr(daemon_swap, "http_json",
                        lambda url, timeout=5, token=None: {"state": "running", "simulation_enabled": True})
    rid = config.settings.robots[0].id
    job = local.post(f"/api/robots/{rid}/daemon", json={"action": "status"}).json()["job"]
    import time
    for _ in range(100):
        j = local.get(f"/api/jobs/{job}").json()
        if j["state"] != "running":
            break
        time.sleep(0.02)
    assert j["state"] == "failed" and any("simulator" in x for x in j["lines"]), j
    assert not any("port 22" in x or "SSH:" in x for x in j["lines"])


def test_ui_served(local):
    assert "Reachy Mini Local Studio" in local.get("/").text


def test_backup_folder_setting_and_picker(local, config, tmp_path):
    rid = config.settings.robots[0].id
    other = tmp_path / "nas-backups"
    assert local.get(f"/api/robots/{rid}/backups").json()["root"] == str(config.folder / "backups")
    local.put("/api/settings", json={"backup_folder": str(other)})
    info = local.get(f"/api/robots/{rid}/backups").json()
    assert info["root"] == str(other) and info["folder"].startswith(str(other))
    # Backups are looked for in the chosen folder.
    folder = robot_backup.robot_folder(other, rid) / "2026-12-14_120000"
    folder.mkdir(parents=True)
    (folder / robot_backup.ARCHIVE).write_bytes(b"a")
    (folder / robot_backup.MANIFEST).write_text(json.dumps({"created": "2026-12-14T12:00:00", "verified": True,
                                                            "archive": {"bytes": 1, "sha256": "x"}}))
    assert local.get(f"/api/robots/{rid}/backups").json()["verified"]
    # No desktop window in tests: the picker says so.
    assert local.post("/api/pick-folder", json={}).json() == {"supported": False, "path": None}


def test_wizard_connect_and_preflight(local, config, monkeypatch):
    class FakeRobot:
        def __init__(self, host, user, password, token=None, host_key=""):
            pass
        def check_is_reachy(self):
            pass
        def installed(self):
            return daemon_swap.Installed("1.16.0", "pypi")
        def close(self):
            pass

    made = []
    monkeypatch.setattr(daemon_swap, "Robot", FakeRobot)
    monkeypatch.setattr(robot_backup, "make_backup", lambda *a, **k: made.append(1))
    monkeypatch.setattr(robot_backup, "preflight",
                        lambda robot, root: [{"name": "Room", "ok": False, "detail": "full"}])
    rid = config.settings.robots[0].id
    # The wizard's connect step signs in without making a backup yet.
    body = {"action": "status", "autoBackup": False}
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json=body).json()["job"])
    assert j["state"] == "done" and j["result"]["backup"] is None and made == []
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "backup-check"}).json()["job"])
    assert j["result"] == {"checks": [{"name": "Room", "ok": False, "detail": "full"}], "ok": False}
    assert config.settings.setup_done is False
    local.put("/api/settings", json={"setup_done": True})
    assert config.settings.setup_done is True
    # A finished backup marks setup done, even when the wizard was closed meanwhile.
    from types import SimpleNamespace
    local.put("/api/settings", json={"setup_done": False})
    monkeypatch.setattr(robot_backup, "make_backup", lambda *a, **k: SimpleNamespace(name="b1"))
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "backup"}).json()["job"])
    assert j["state"] == "done" and j["result"] == {"backup": "b1"}
    assert config.settings.setup_done is True


def test_ai_self_test(local, config):
    import base64

    config.update(stt_enabled=True, tts_enabled=True)
    r = local.post("/api/test-ai")
    assert r.status_code == 200
    res = r.json()
    by = {c["name"]: c for c in res["checks"]}
    assert by["AI model answers"]["ok"] is True
    assert by["Speech (the robot talks)"]["ok"] is True
    assert by["Speech recognition"]["ok"] is True and "hello robot" in by["Speech recognition"]["detail"]
    assert res["audioType"] == "audio/wav" and base64.b64decode(res["audio"])[:4] == b"RIFF"


def test_ai_self_test_wrong_model(local, config):
    config.update(llm_model="no-such-model")
    by = {c["name"]: c for c in local.post("/api/test-ai").json()["checks"]}
    assert by["AI model server"]["ok"] is False and "no-such-model" in by["AI model server"]["detail"]
def test_current_job_is_visible_to_any_screen():
    import threading

    from reachy_studio.jobs import Jobs

    jobs = Jobs()
    assert jobs.current() is None
    gate = threading.Event()
    job = jobs.start("Back up the robot", lambda log: (log("Packing"), gate.wait(5))[0], robot="abc", action="backup")
    cur = jobs.current()
    assert cur is job
    data = cur.to_json()
    assert data["robot"] == "abc" and data["action"] == "backup" and data["state"] == "running"
    gate.set()
    for _ in range(100):
        if job.state != "running":
            break
        threading.Event().wait(0.02)
    assert job.state == "done" and jobs.current() is None


def test_current_job_endpoint(local):
    r = local.get("/api/jobs/current")
    assert r.status_code == 200 and r.json() == {"job": None}


def test_conversation_controls(local, config):
    import fake_services

    rid = config.settings.robots[0].id
    st = local.get(f"/api/robots/{rid}/conversation").json()
    assert st["reachable"] is True and st["app"] == "reachy_mini_conversation_app"
    assert st["settingsPage"].endswith("?token=robot-tok")
    fake_services.ROBOT_REQUESTS.clear()
    assert local.post(f"/api/robots/{rid}/conversation/start", json={}).status_code == 200
    assert any(r["path"] == "apps/start-app/reachy_mini_conversation_app" for r in fake_services.ROBOT_REQUESTS)
    # Antenna wake-up changes the robot: a verified backup first.
    assert local.post(f"/api/robots/{rid}/conversation/wake", json={"on": True}).status_code == 409
    assert local.post(f"/api/robots/{rid}/conversation/nope", json={}).status_code == 404


def test_privacy_mode_stops_what_listens_then_sleeps(local, config, fakes, monkeypatch):
    """Asleep alone isn't private: the conversation app goes on listening unless it is stopped."""
    rid = config.settings.robots[0].id
    for running in ("running", "done"):
        monkeypatch.setitem(fakes.KEPT, "running", running)
        fakes.ROBOT_REQUESTS.clear()
        assert local.post(f"/api/robots/{rid}/conversation/privacy", json={}).status_code == 200
        did = [r["path"] for r in fakes.ROBOT_REQUESTS if r["method"] == "POST"]
        stop = ["apps/stop-current-app"] if running == "running" else []
        assert did == [*stop, "move/play/goto_sleep"]


def test_ai_self_test_parts(local, config):
    config.update(stt_enabled=True, tts_enabled=True)
    llm = {c["name"] for c in local.post("/api/test-ai?part=llm").json()["checks"]}
    assert llm == {"AI model server", "AI model answers"}
    voice = local.post("/api/test-ai?part=voice").json()
    assert {c["name"] for c in voice["checks"]} == {"Speech (the robot talks)", "Speech recognition"}
    assert voice["audio"]
    assert local.post("/api/test-ai?part=nope").status_code == 400


def test_ai_answer_that_is_a_web_page(local, config):
    from conftest import LLM_PORT

    config.update(llm_base_url=f"http://127.0.0.1:{LLM_PORT}/webpage")
    r = local.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502 and "web page" in r.json()["detail"]
    checks = {c["name"]: c for c in local.post("/api/test-ai?part=llm").json()["checks"]}
    assert checks["AI model answers"]["ok"] is False
    assert "text/html" in checks["AI model answers"]["detail"] and "web page" in checks["AI model answers"]["detail"]


def test_voice_uses_api_v1_next_to_an_api_address(config):
    from reachy_studio.speech import Speech

    config.update(llm_base_url="http://ai.example/api", stt_enabled=True, tts_enabled=True)
    sp = Speech(config)
    assert sp.stt().base_url == "http://ai.example/api/v1" and sp.tts().base_url == "http://ai.example/api/v1"
    config.update(llm_base_url="http://ai.example/v1")
    assert sp.stt().base_url == "http://ai.example/v1"
    config.update(stt_base_url="http://speech.example/v1/")
    assert sp.stt().base_url == "http://speech.example/v1"


def test_ai_answer_streamed_although_not_asked(local, config):
    from conftest import LLM_PORT

    config.update(llm_base_url=f"http://127.0.0.1:{LLM_PORT}/streamy")
    r = local.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "Hello there."


def test_model_list_for_settings(local, config, fakes):
    from conftest import LLM_PORT

    # The saved server and key.
    r = local.post("/api/models/lookup", json={}).json()
    assert r == {"models": ["fake-small", "fake-vision"], "error": None}
    assert fakes.LLM_REQUESTS[-1]["auth"] == "Bearer llm-key"
    # A URL typed on the page but not saved yet; at the saved server, the saved key goes with it.
    r = local.post("/api/models/lookup", json={"base_url": f"http://127.0.0.1:{LLM_PORT}/v1/"}).json()
    assert r["models"] == ["fake-small", "fake-vision"]
    # Problems come back as a reason, not an error page.
    r = local.post("/api/models/lookup", json={"base_url": "ftp://x"}).json()
    assert r["models"] == [] and "http://" in r["error"]
    r = local.post("/api/models/lookup", json={"base_url": "http://127.0.0.1:9/v1"}).json()
    assert r["models"] == [] and "Can't reach" in r["error"]


def test_voice_speed(local, config, fakes):
    config.update(tts_enabled=True)
    def sent():
        return [x for x in fakes.LLM_REQUESTS if x["path"] == "/v1/audio/speech"][-1]["body"]

    local.post("/api/tts", json={"input": "hello"})
    assert "speed" not in sent()  # normal speed: the field is left out
    assert local.put("/api/settings", json={"tts_speed": 1.4}).status_code == 200
    assert local.get("/api/config").json()["tts"]["speed"] == 1.4
    local.post("/api/tts", json={"input": "hello"})
    assert sent()["speed"] == 1.4
    local.post("/api/tts", json={"input": "hello", "speed": 0.8})  # "Hear it" tries a speed before saving
    assert sent()["speed"] == 0.8
    local.put("/api/settings", json={"tts_speed": 9})
    assert config.settings.tts_speed == 2.0  # kept within 0.5 to 2


def test_voice_list_from_the_voice_server(local, config):
    """The personality voice dropdown lists what the voice server really has."""
    r = local.get("/api/voices").json()
    assert r == {"voices": ["af_heart", "am_fenrir", "bm_george"], "error": None}


def test_updating_the_conversation_app_while_it_stops_by_itself(local, config, monkeypatch, tmp_path):
    """The robot can say "No app is currently running" while the app is already stopping: not a failure."""
    import httpx

    from reachy_studio import robot_conversation, server

    class FakeRobot:
        def __init__(self, *a, **k):
            pass

        def check_is_reachy(self):
            pass

        def close(self):
            pass

    states = iter(["running", "stopped", "stopped", "stopped", "stopped", "stopped"])

    def robot_api(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/apps/current-app-status"):
            return httpx.Response(200, json={"info": {"name": "reachy_mini_conversation_app"}, "state": next(states)})
        if request.url.path.endswith("/apps/stop-current-app"):
            return httpx.Response(400, json={"detail": "No app is currently running"})
        return httpx.Response(200, json={})

    real_client = httpx.Client
    monkeypatch.setattr(server.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(robot_api)))
    monkeypatch.setattr(daemon_swap, "Robot", FakeRobot)
    monkeypatch.setattr(robot_conversation, "fetch_wheel", lambda *a, **k: tmp_path / "app.whl")
    monkeypatch.setattr(robot_conversation, "backup_app", lambda *a, **k: None)
    installed = []
    monkeypatch.setattr(robot_conversation, "install",
                        lambda *a, **k: installed.append(1) or {"installed": True, "ours": True, "release": "v9"})
    monkeypatch.setattr(robot_conversation, "read_settings", lambda *a, **k: {})
    rid = config.settings.robots[0].id
    _verified_backup(config, rid)
    j = _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "conversation-install"}).json()["job"])
    assert j["state"] == "done", j
    assert installed == [1]


def test_window_choices_are_kept_with_the_settings(local, config):
    """Quick settings switches, theme and layout live in the settings file, not the window's browser storage."""
    assert local.get("/api/view").json() == {"view": {}}
    first = local.put("/api/view", json={"theme": "dark", "speak": "0"}).json()["view"]
    assert first == {"theme": "dark", "speak": "0"}
    assert local.put("/api/view", json={"speak": "1"}).json()["view"] == {"theme": "dark", "speak": "1"}
    from reachy_studio.config import Config

    on_disk = Config(folder=config.folder, use_keyring=False).settings.view
    assert on_disk == {"theme": "dark", "speak": "1"}
    assert local.put("/api/view", json=["nope"]).status_code == 400


def test_personalities_master_copy_is_studios(local, config, robot_id, monkeypatch):
    """The first look takes the robot's personalities in; after that the robot is made to match Studio's."""
    from reachy_studio import daemon_swap, robot_conversation

    class Robot:
        def __init__(self, *a, **k):
            pass

        def close(self):
            pass

    KIVA = "+++\nschema_version = 1\n+++\nkiva\n"
    on_robot = {"files": {"user_personalities/Kiva/profile.md": KIVA}, "startup": "default"}
    calls = []

    def personalities(robot, op="all", params=None, put=None, startup=None):
        calls.append((op, put, startup))
        if put is not None:
            on_robot["files"] = dict(put)
        if startup is not None:
            on_robot["startup"] = startup
        if op == "save":
            on_robot["files"][f"user_personalities/{params['name']}/profile.md"] = params["instructions"]
        return {"result": {"personalities": []}, "error": None, **on_robot}

    monkeypatch.setattr(daemon_swap, "Robot", Robot)
    monkeypatch.setattr(robot_conversation, "personalities", personalities)
    url = f"/api/robots/{robot_id}/personalities"

    assert local.post(url, json={"op": "all"}).status_code == 200
    assert calls[-1] == ("all", None, None)  # first time: nothing pushed, the robot's taken in
    assert config.settings.personalities == {"user_personalities/Kiva/profile.md": KIVA}
    assert config.settings.robot(robot_id).personality == "default"

    _verified_backup(config, robot_id)
    on_robot["files"] = {"user_personalities/Other/profile.md": "changed on the robot"}
    local.post(url, json={"op": "save", "params": {"name": "Gemma", "instructions": "be kind"}})
    assert calls[-1][1] == {"user_personalities/Kiva/profile.md": KIVA}  # Studio's copy went first
    assert sorted(config.settings.personalities) == ["user_personalities/Gemma/profile.md",
                                                     "user_personalities/Kiva/profile.md"]

    local.post(url, json={"op": "choose", "params": {"name": "user_personalities/Gemma"}})
    assert calls[-1][0] == "all" and calls[-1][2] == "user_personalities/Gemma"
    assert config.settings.robot(robot_id).personality == "user_personalities/Gemma"
    assert local.post(url, json={"op": "nope"}).status_code == 400


def test_personality_pictures(local, config, robot_id, monkeypatch):
    """Your own picture is kept with the personality; the app's own ones are read once and kept."""
    _verified_backup(config, robot_id)
    from reachy_studio import daemon_swap, robot_conversation

    class Robot:
        def __init__(self, *a, **k):
            pass

        def close(self):
            pass

    on_robot = {"user_personalities/Kiva/profile.md": "+++\n+++\nkiva\n"}
    asked = []

    def personalities(robot, op="all", params=None, put=None, startup=None):
        if put is not None:
            on_robot.clear()
            on_robot.update(put)
        return {"result": {"personalities": []}, "error": None, "files": dict(on_robot), "startup": "default"}

    def icons(robot, names):
        asked.append(names)
        return {n: f"<svg>{n}</svg>" for n in names}

    monkeypatch.setattr(daemon_swap, "Robot", Robot)
    monkeypatch.setattr(robot_conversation, "personalities", personalities)
    monkeypatch.setattr(robot_conversation, "personality_icons", icons)
    url, kiva = f"/api/robots/{robot_id}/personalities", "user_personalities/Kiva"
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><image width="512" height="512" '
           'href="data:image/png;base64,iVBORw0KGgo="/></svg>')

    def picture(name, svg):
        return local.post(url, json={"op": "picture", "params": {"name": name, "svg": svg}}).status_code

    assert picture(kiva, svg) == 200  # also when Studio had no copy of the personalities yet
    assert on_robot[f"{kiva}/avatar.svg"] == svg and f"{kiva}/profile.md" in on_robot
    assert config.settings.personalities[f"{kiva}/avatar.svg"] == svg
    assert picture(kiva, "<svg onload='alert(1)'/>") == 400
    assert picture("default", svg) == 400 and picture("user_personalities/..", svg) == 400
    assert picture("user_personalities/Nobody", svg) == 404

    want = {"icons": {kiva: kiva, "victorian_butler": "victorian-butler", "x": "../../secret"}}
    ask = lambda: local.post(f"/api/robots/{robot_id}/personality-icons", json=want).json()["icons"]  # noqa: E731
    assert ask() == {kiva: svg, "victorian_butler": "<svg>victorian_butler</svg>"}
    assert ask()["victorian_butler"] == "<svg>victorian_butler</svg>"
    assert asked == [["victorian_butler"]]  # read from the robot once
    assert (config.folder / "icons" / "victorian-butler.svg").is_file()

    assert picture(kiva, "") == 200
    assert f"{kiva}/avatar.svg" not in on_robot and f"{kiva}/profile.md" in on_robot


def test_conversation_settings_master_copy_is_studios(local, config, monkeypatch):
    """Studio keeps the conversation settings; the robot's copy is brought in line when Studio looks."""
    import httpx

    from reachy_studio import daemon_swap, robot_conversation, server

    class FakeRobot:
        def __init__(self, *a, **k):
            pass

        def check_is_reachy(self):
            pass

        def close(self):
            pass

    real_client = httpx.Client
    monkeypatch.setattr(server.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"state": "stopped", "info": None}))))
    monkeypatch.setattr(daemon_swap, "Robot", FakeRobot)
    monkeypatch.setattr(robot_conversation, "installed", lambda *a: {"installed": True, "ours": True, "release": "v9"})
    on_robot = {"followUpSeconds": "8", "name": "Reachy", "voiceUrl": "ws://x:1/v1", "voiceSource": "server"}
    written = []
    monkeypatch.setattr(robot_conversation, "read_settings", lambda *a: dict(on_robot))

    def write(robot, values, servers=None):
        written.append(dict(values))
        on_robot.update(robot_conversation.clean_settings(values))
        return dict(on_robot)

    monkeypatch.setattr(robot_conversation, "write_settings", write)
    app_file = {"language": "en", "gestures_enabled": True}

    def app_settings(robot, put=None):
        if put is not None:
            app_file.clear()
            app_file.update(put)
        return dict(app_file)

    monkeypatch.setattr(robot_conversation, "app_settings", app_settings)
    prompts = []
    monkeypatch.setattr(robot_conversation, "put_global_prompt", lambda robot, text: prompts.append(text))
    config.update(system_prompt="Always use short sentences.")
    rid = config.settings.robots[0].id
    _verified_backup(config, rid)
    def look():
        return _wait(local, local.post(f"/api/robots/{rid}/daemon", json={"action": "conversation"}).json()["job"])
    look()
    assert written == [] and config.settings.robot(rid).conversation_settings["followUpSeconds"] == "8"
    on_robot["followUpSeconds"] = "30"  # changed on the robot, not in Studio
    look()
    assert written[-1]["followUpSeconds"] == "8"  # Studio's copy wins
    assert written[-1]["name"] == config.settings.robot(rid).name  # and its one name
    assert config.settings.robot(rid).app_settings == {"language": "en", "gestures_enabled": True}
    app_file["language"] = "fr"  # the app's own choices too
    look()
    assert app_file["language"] == "en"
    assert prompts == ["Always use short sentences."] * 3  # what holds for every personality goes along


def test_robot_settings_master_copy_is_studios(local, config, robot_id, fakes, monkeypatch):
    """Studio keeps the robot's own settings; changes through Studio are kept; the robot is brought in line."""
    from reachy_studio import robot_backup

    fakes.KEPT.update(rate="balanced", startup_volume=75, mic=80, startup_app=None, telemetry=False)
    sync = local.post(f"/api/robots/{robot_id}/settings/sync").json()
    assert "how closely it follows faces" in sync["taken"] and sync["changed"] == []
    assert config.settings.robot(robot_id).robot_settings["startup_volume"] == 75

    # A change made through Studio is kept in its master copy.
    assert local.post("/api/robot/media/tracking/rate", json={"rate": "smooth"}).status_code == 200
    assert config.settings.robot(robot_id).robot_settings["tracking_rate"] == "smooth"
    assert config.settings.robot(robot_id).robot_settings["wobbling"] is False  # a still head unless chosen
    assert local.post("/api/robot/media/wobbling", json={"enabled": True}).json() == {"enabled": True}
    assert config.settings.robot(robot_id).robot_settings["wobbling"] is True

    # Changed on the robot some other way: without a verified backup Studio only says so...
    fakes.KEPT["startup_volume"] = 30
    sync = local.post(f"/api/robots/{robot_id}/settings/sync").json()
    assert sync["differs"] == ["start-up volume"] and sync["needsBackup"] and fakes.KEPT["startup_volume"] == 30
    # ...with one, Studio's copy wins.
    monkeypatch.setattr(robot_backup, "has_verified", lambda *a: True)
    sync = local.post(f"/api/robots/{robot_id}/settings/sync").json()
    assert sync["changed"] == ["start-up volume"] and fakes.KEPT["startup_volume"] == 75

    # Telemetry turned on where the robot's software blocks it: forgotten, so it can't come back
    # to life if the robot returns to Pollen's software.
    monkeypatch.setitem(fakes.KEPT, "telemetry_blocked", True)
    config.update_robot(robot_id, robot_settings={**config.settings.robot(robot_id).robot_settings, "telemetry": True})
    assert local.post(f"/api/robots/{robot_id}/settings/sync").json()["changed"] == []
    assert config.settings.robot(robot_id).robot_settings["telemetry"] is False


def test_a_robot_is_never_this_computer(local):
    """localhost would make Studio, and AI apps through its MCP server, talk to this computer."""
    for host in ("127.0.0.1", "localhost", "::1", "[::1]"):
        assert local.post("/api/robots", json={"name": "x", "host": host}).status_code == 400


def test_adding_a_robot_from_the_relay_reuses_its_token(local, config, robot_id):
    """The same robot through the relay needs the token Studio already has for it at home."""
    name = config.settings.robot(robot_id).name
    r = local.post("/api/robots", json={"name": name, "host": "relay", "connection": "relay", "relayName": name})
    assert r.status_code == 200
    assert config.robot_token(r.json()["id"]) == config.robot_token(robot_id)


def test_personalities_are_kept_whole(config):
    """Long personality files are kept in full (only the window's small choices are cut short)."""
    long = "+++\nschema_version = 1\n+++\n" + "Be kind. " * 400
    config.update(personalities={"user_personalities/Kiva/profile.md": long})
    assert config.settings.personalities["user_personalities/Kiva/profile.md"] == long


def test_a_damaged_master_copy_is_never_pushed(local, config, robot_id, monkeypatch):
    """A personality file cut short in Studio's copy: the robot's is taken in, not overwritten."""
    from reachy_studio import daemon_swap, robot_conversation

    class Robot:
        def __init__(self, *a, **k):
            pass

        def close(self):
            pass

    calls = []
    whole = "+++\nschema_version = 1\n+++\nBe kind.\n"
    monkeypatch.setattr(daemon_swap, "Robot", Robot)
    def personalities(robot, op="all", params=None, put=None, startup=None):
        calls.append(put)
        files = {"user_personalities/Kiva/profile.md": whole}
        return {"result": {}, "error": None, "startup": "default", "files": files}

    monkeypatch.setattr(robot_conversation, "personalities", personalities)
    config.update(personalities={"user_personalities/Kiva/profile.md": "+++\nschema_version = 1\ndefault_"},
                  personalities_taken=True)
    local.post(f"/api/robots/{robot_id}/personalities", json={"op": "all"})
    assert calls == [None] and config.settings.personalities["user_personalities/Kiva/profile.md"] == whole


def test_pictures_switch(local, config, robot_id, fakes, monkeypatch):
    """Let AI apps take pictures: off by default, told to the robots, kept in line on connect."""
    from reachy_studio.config import Config

    for key, value in {"allowed": False, "supported": True}.items():
        monkeypatch.setitem(fakes.PHOTO, key, value)
    backed_up = {"yes": False}
    monkeypatch.setattr(robot_backup, "has_verified", lambda *a: backed_up["yes"])

    def put(allowed):
        return local.put("/api/mcp/pictures", json={"allowed": allowed}).json()

    def sync():
        return local.post(f"/api/robots/{robot_id}/settings/sync").json()

    name = config.settings.robot(robot_id).name
    assert local.get("/api/mcp/pictures").json() == {"allowed": False, "robots": [{"name": name, "result": "same"}]}

    # Never chosen here: what another Studio set on the robot is shown and left alone.
    fakes.PHOTO["allowed"] = True
    sync()
    assert fakes.PHOTO["allowed"] is True and local.get("/api/mcp/pictures").json()["allowed"] is True
    fakes.PHOTO["allowed"] = False

    # Like every change to a robot, a backup comes first.
    assert put(True)["robots"][0]["result"] == "needs_backup" and fakes.PHOTO["allowed"] is False
    assert "pictures for AI apps" in sync()["differs"]
    backed_up["yes"] = True
    assert "pictures for AI apps" in sync()["changed"] and fakes.PHOTO["allowed"] is True
    assert put(False) == {"allowed": False, "robots": [{"name": name, "result": "changed"}]}
    assert fakes.PHOTO["allowed"] is False
    assert Config(folder=config.folder, use_keyring=False).settings.mcp_pictures is False  # saved

    monkeypatch.setitem(fakes.PHOTO, "supported", False)
    assert put(True)["robots"][0]["result"] == "needs_update"
    assert local.put("/api/mcp/pictures", json={"allowed": "no"}).status_code == 400


def test_calendar_links_stay_secret(local, config):
    """The page gets names only, the settings file no link; removing one deletes it."""
    assert config.calendars() is None and local.get("/api/calendars").json() == {"calendars": []}
    url = "https://calendar.example.org/secret-token/basic.ics"
    got = local.post("/api/calendars", json={"name": "Family", "url": url})
    assert "secret-token" not in got.text and got.json()["calendars"][0]["host"] == "calendar.example.org"
    assert local.post("/api/calendars", json={"name": "Again", "url": url}).status_code == 400
    assert local.post("/api/calendars", json={"url": "nonsense"}).status_code == 400
    assert config.calendars() == [{"name": "Family", "url": url}]
    assert "secret-token" not in (config.folder / "settings.json").read_text()
    assert "secret-token" not in local.get("/api/config").text
    local.post("/api/calendars", json={"remove": got.json()["calendars"][0]["id"]})
    assert config.calendars() == [] and "secret-token" not in (config.folder / "secrets.json").read_text()


def test_saved_ai_key_only_goes_to_its_own_server(local, fakes):
    """A mistyped or strange address gets no key; the one typed with it does go there."""
    from conftest import LLM_PORT

    other = f"http://localhost:{LLM_PORT}/v1"  # another address than the saved one
    local.post("/api/models/lookup", json={"base_url": other})
    assert not fakes.LLM_REQUESTS[-1]["auth"]
    local.post("/api/models/lookup", json={"base_url": other, "api_key": "typed"})
    assert fakes.LLM_REQUESTS[-1]["auth"] == "Bearer typed"


def _fake_personalities(monkeypatch, files, slow=None):
    import threading
    import time

    from reachy_studio import daemon_swap, robot_conversation

    class Robot:
        def __init__(self, *a, **k):
            pass

        def close(self):
            pass

    lock, puts = threading.Lock(), []

    def personalities(robot, op="all", params=None, put=None, startup=None):
        time.sleep((slow or {}).get(op, 0))
        with lock:
            puts.append(put)
            if put is not None:
                files.clear()
                files.update(put)
            if op == "save":
                files[f"user_personalities/{params['name']}/profile.md"] = params["instructions"]
            if op == "delete":
                files.pop(f"{params['name']}/profile.md", None)
            return {"result": {"personalities": []}, "error": None, "files": dict(files), "startup": "default"}

    monkeypatch.setattr(daemon_swap, "Robot", Robot)
    monkeypatch.setattr(robot_conversation, "personalities", personalities)
    return puts


WHOLE = "+++\nschema_version = 1\n+++\nBe kind.\n"


def test_overlapping_personality_calls_undo_nothing(local, config, robot_id, monkeypatch):
    """A slow look at the personalities, still going on while one is saved and one deleted."""
    import threading
    import time

    _verified_backup(config, robot_id)
    old = {"user_personalities/Old/profile.md": WHOLE}
    config.update(personalities=dict(old), personalities_taken=True)
    files = dict(old)
    _fake_personalities(monkeypatch, files, {"all": 0.4})
    url = f"/api/robots/{robot_id}/personalities"
    looks = [threading.Thread(target=lambda: local.post(url, json={"op": "all"})) for _ in range(2)]
    looks[0].start()
    time.sleep(0.1)
    local.post(url, json={"op": "save", "params": {"name": "New", "instructions": WHOLE}})
    looks[1].start()
    time.sleep(0.1)
    local.post(url, json={"op": "delete", "params": {"name": "user_personalities/Old"}})
    for t in looks:
        t.join()
    assert list(files) == list(config.settings.personalities) == ["user_personalities/New/profile.md"]


def test_personalities_need_a_backup_to_change(local, config, robot_id, monkeypatch):
    """Without one Studio only looks, and keeps its own copy as it is."""
    mine = {"user_personalities/Mine/profile.md": WHOLE}
    config.update(personalities=dict(mine), personalities_taken=True)
    files = {"user_personalities/Other/profile.md": WHOLE}
    puts = _fake_personalities(monkeypatch, files)
    url = f"/api/robots/{robot_id}/personalities"
    for op in ("save", "delete", "choose", "picture"):
        r = local.post(url, json={"op": op, "params": {"name": "user_personalities/Mine", "instructions": WHOLE}})
        assert r.status_code == 409 and "backup" in r.json()["detail"], op
    assert local.post(url, json={"op": "all"}).status_code == 200
    assert puts == [None] and list(files) == ["user_personalities/Other/profile.md"]
    assert config.settings.personalities == mine


def test_settings_file_with_pictures_reads_back(config):
    from reachy_studio.config import Config

    config.update(personalities={"user_personalities/A/avatar.svg": 'x"\n\u00e9'}, view={"theme": "dark"})
    config.update(view={"theme": "light"})
    again = Config(folder=config.folder, use_keyring=False).settings
    assert again.personalities == {"user_personalities/A/avatar.svg": 'x"\n\u00e9'} and again.view == {"theme": "light"}
