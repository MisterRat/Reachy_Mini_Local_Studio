"""Remote access: relay settings, robots through the relay, Cloudflare setup, SSH step."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import free_port, serve
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from reachy_studio import cloudflare, daemon_swap
from reachy_studio.config import HF_RELAY_URL, Config

RELAY_KEY = "relay-key"


def fake_relay() -> tuple[FastAPI, list]:
    """Stands in for the relay Worker: checks the relay key, passes robot requests on."""
    app = FastAPI()
    seen: list = []

    def ok(request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        return auth == f"Bearer {RELAY_KEY}" or auth.startswith(f"Bearer {RELAY_KEY}.")

    @app.get("/health")
    async def health():
        return {"ok": True, "app": "reachy-mini-relay", "version": "0.1.0", "relay": True, "mcp": True, "turn": True}

    @app.get("/api/robot-status")
    async def status(request: Request):
        if not ok(request):
            return JSONResponse({"detail": "Invalid token"}, 401)
        return {"robots": [{"peerId": "p1", "robotName": "desk_bot", "busy": False, "activeApp": None,
                            "meta": {"name": "desk_bot"}}]}

    @app.get("/api/robots")
    async def robots(request: Request):
        return {"robots": [{"name": "desk_bot", "since": "now"}]}

    @app.put("/speech")
    async def speech(request: Request):
        if not ok(request):
            return JSONResponse({"detail": "Invalid token"}, 401)
        seen.append({"name": "speech", "robots": (await request.json())["robots"]})
        return {"ok": True}

    @app.api_route("/robots/{name}/api/{path:path}", methods=["GET", "POST"])
    async def forward(name: str, path: str, request: Request):
        seen.append({"name": name, "path": path, "headers": dict(request.headers), "body": await request.body()})
        if not ok(request):
            return JSONResponse({"detail": "Invalid token"}, 401)
        if name != "desk_bot":
            return JSONResponse({"detail": f"Robot {name} is not connected to the relay"}, 502)
        if request.headers.get("x-reachy-token") != "robot-tok":
            return JSONResponse({"detail": "Invalid or missing access token"}, 401)
        if path == "daemon/status":
            return {"state": "running", "version": "1.9.0"}
        return {"volume": 33}

    return app, seen


@pytest.fixture(scope="module")
def relay():
    app, seen = fake_relay()
    port = free_port()
    serve(app, port)
    return f"http://127.0.0.1:{port}", seen


def test_relay_tokens(config):
    assert config.relay_token() is None and config.relay_base() is None
    config.update(remote_mode="huggingface")
    config.secrets.set("hf_token", "hf_abc")
    assert config.relay_base() == HF_RELAY_URL and config.relay_token() == "hf_abc"
    config.update(remote_mode="cloudflare", relay_url="https://r.example.workers.dev/")
    config.secrets.set("relay_key", RELAY_KEY)
    tok = config.relay_token()
    assert tok.startswith(f"{RELAY_KEY}.studio-") and tok == config.relay_token()  # stable per install
    entry = config.settings.robots[0]
    assert config.robot_relay_token(entry.id) == f"{RELAY_KEY}.robot-{entry.id}"
    assert config.relay_base() == "https://r.example.workers.dev"


def test_robot_through_the_relay(config, state, local, relay):
    url, seen = relay
    entry = config.settings.robots[0]
    config.update_robot(entry.id, connection="relay", relay_name="desk_bot")
    # Not set up yet: a clear message, no request.
    assert local.get(f"/api/robots/{entry.id}/status").json()["error"].startswith("Remote access isn't set up")
    config.update(remote_mode="cloudflare", relay_url=url)
    config.secrets.set("relay_key", RELAY_KEY)

    st = local.get(f"/api/robots/{entry.id}/status").json()
    assert st == {"reachable": True, "authorized": True, "daemon": {"state": "running", "version": "1.9.0"}}
    assert local.get("/api/robot/volume/current").json() == {"volume": 33}
    last = seen[-1]
    assert last["name"] == "desk_bot" and last["headers"]["x-reachy-token"] == "robot-tok"
    assert last["headers"]["authorization"].startswith(f"Bearer {RELAY_KEY}.studio-")

    cfg = local.get("/api/config").json()["robot"]
    assert cfg["connection"] == "relay"
    assert cfg["relay"] == {"url": url, "token": config.relay_token(), "robotName": "desk_bot", "mode": "cloudflare"}

    # A robot that isn't connected, and a wrong relay key, each get a plain message.
    config.update_robot(entry.id, relay_name="other")
    assert "not connected to your relay" in local.get(f"/api/robots/{entry.id}/status").json()["error"]
    config.update_robot(entry.id, relay_name="desk_bot")
    config.secrets.set("relay_key", "wrong")
    assert "refused the relay key" in local.get(f"/api/robots/{entry.id}/status").json()["error"]


def test_hugging_face_mode_has_no_robot_commands(config, local):
    entry = config.settings.robots[0]
    config.update_robot(entry.id, connection="relay")
    config.update(remote_mode="huggingface")
    config.secrets.set("hf_token", "hf_abc")
    assert "only video, voice and chat" in local.get(f"/api/robots/{entry.id}/status").json()["error"]
    assert local.get("/api/config").json()["robot"]["relay"]["url"] == HF_RELAY_URL


def test_remote_robot_list_and_check(config, local, relay):
    url, _ = relay
    assert local.get("/api/remote/robots").status_code == 400
    config.update(remote_mode="cloudflare", relay_url=url)
    config.secrets.set("relay_key", RELAY_KEY)
    assert local.get("/api/remote/robots").json() == {
        "robots": [{"name": "desk_bot", "busy": False, "activeApp": None, "commands": True}], "mode": "cloudflare"}
    assert local.post("/api/remote/check").json()["app"] == "reachy-mini-relay"
    config.secrets.set("relay_key", "nope")
    assert local.get("/api/remote/robots").status_code == 401


def test_relay_is_told_the_personalitys_voice(config, local, relay, monkeypatch):
    """Switching personality, or changing the voice or speed, reaches the relay's `speak` by itself."""
    import time

    from reachy_studio import daemon_swap, robot_conversation

    url, seen = relay
    entry = config.settings.robots[0]
    config.update_robot(entry.id, relay_name="desk_bot")
    config.update(tts_voice="general")
    from reachy_studio import robot_backup

    monkeypatch.setattr(robot_backup, "has_verified", lambda *a: True)

    class Robot:
        def __init__(self, *a, **k):
            pass

        def close(self):
            pass

    monkeypatch.setattr(daemon_swap, "Robot", Robot)
    monkeypatch.setattr(robot_conversation, "personalities", lambda robot, op, params, put, startup: {
        "result": {"personalities": []}, "error": None, "files": {}, "startup": startup or "default",
        "voices": {"default": "", "user_personalities/Kiva": "af_bella"}})

    def told(change) -> dict:
        before = len(seen)
        change()
        for _ in range(100):
            if new := [x for x in seen[before:] if x["name"] == "speech"]:
                return new[-1]["robots"]
            time.sleep(0.02)
        return {}

    def choose(name):
        return lambda: local.post(f"/api/robots/{entry.id}/personalities",
                                  json={"op": "choose", "params": {"name": name}})

    local.put("/api/settings", json={"tts_speed": 1.1})  # no relay: nobody to tell, and no error
    config.update(remote_mode="cloudflare", relay_url=url)
    config.secrets.set("relay_key", RELAY_KEY)
    assert told(choose("user_personalities/Kiva")) == {
        "desk_bot": {"voice": "af_bella", "fallback": "general", "speed": 1.1}}
    assert told(lambda: local.put("/api/settings", json={"tts_speed": 1.3}))["desk_bot"]["speed"] == 1.3
    assert told(choose("default"))["desk_bot"]["voice"] == "general"


def test_relay_secrets_can_be_shown_but_not_from_elsewhere(config, local, remote):
    config.secrets.set("relay_key", RELAY_KEY)
    assert local.get("/api/settings/secret/relay_key").json() == {"value": RELAY_KEY}
    assert remote.get("/api/settings/secret/relay_key").status_code == 401
    assert local.get("/api/settings/secret/hf_token").status_code == 404
    r = local.put("/api/settings", json={"secrets": {"hf_token": "hf_x"}, "remote_mode": "huggingface"})
    assert r.status_code == 200
    assert config.secrets.get("hf_token") == "hf_x" and config.settings.remote_mode == "huggingface"


# ---------------------------------------------------------------- Cloudflare setup


class FakeCloudflare:
    def __init__(self, existing: bool = False, turn_ok: bool = True, subdomain: str | None = "you") -> None:
        self.calls: list = []
        self.existing, self.turn_ok, self.subdomain = existing, turn_ok, subdomain
        self.upload: dict = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path.replace("/client/v4", ""), request.method
        self.calls.append((method, path))
        assert request.headers["authorization"] == "Bearer cf-token"
        ok = lambda result: httpx.Response(200, json={"success": True, "result": result})  # noqa: E731
        if path == "/accounts":
            return ok([{"id": "acc1", "name": "Me"}])
        if path.endswith("/workers/scripts/reachy-mini-relay/settings"):
            if self.existing:
                return ok({})
            return httpx.Response(404, json={"success": False, "errors": [{"code": 10007, "message": "not found"}]})
        if "/realtime/turn_keys" in path and getattr(self, "unwrapped", False):
            if method == "GET":
                return ok([{"uid": "old-key", "name": "reachy-mini-relay"}, {"uid": "theirs", "name": "other"}])
            if method == "DELETE":
                self.deleted = [*getattr(self, "deleted", []), path.rsplit("/", 1)[-1]]
                return ok({})
            return httpx.Response(201, json={"result": {"uid": "turn-uid2", "secret": "turn-secret2",
                                                        "name": "reachy-mini-relay"}})
        if path.endswith("/calls/turn_keys"):
            if not self.turn_ok:
                return httpx.Response(403, json={"success": False, "errors": [{"message": "Authentication error"}]})
            return ok({"uid": "turn-uid", "key": "turn-secret"})
        if path.endswith("/workers/scripts/reachy-mini-relay") and method == "PUT":
            body = request.read().decode("latin-1")
            meta = body[body.index("{"):body.index("}\r\n") + 1]
            self.upload = {"metadata": json.loads(meta), "has_code": "export" in body or "Hub" in body}
            return ok({"id": "reachy-mini-relay"})
        if path.endswith("/workers/scripts/reachy-mini-relay/secrets") and method == "PUT":
            self.secrets = {**getattr(self, "secrets", {}), json.loads(request.read())["name"]: True}
            return ok({})
        if path.endswith("/subdomain") and method == "POST":
            return ok({})
        if path.endswith("/workers/subdomain"):
            return ok({"subdomain": self.subdomain} if self.subdomain else {})
        return httpx.Response(404, json={"success": False, "errors": [{"message": f"unexpected {path}"}]})


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    js = tmp_path / "relay_worker.js"
    js.write_text("export class Hub {}; export default { fetch() {} };")
    monkeypatch.setattr(cloudflare, "worker_bundle", lambda: js)
    return js


def test_cloudflare_first_deploy(bundle):
    fake = FakeCloudflare()
    out = cloudflare.deploy("cf-token", relay_key="rk", mcp_token="mt", robot_token="rt",
                            tts={"TTS_URL": "https://tts.example/v1", "TTS_API_KEY": ""},
                            log=lambda m: None, transport=httpx.MockTransport(fake))
    assert out.url == "https://reachy-mini-relay.you.workers.dev" and out.turn and out.account_id == "acc1"
    meta = fake.upload["metadata"]
    assert meta["main_module"] == "index.js"
    assert meta["migrations"] == {"new_tag": "v1", "new_sqlite_classes": ["Hub"]}
    secrets = {b["name"]: b["text"] for b in meta["bindings"] if b["type"] == "secret_text"}
    assert secrets == {"RELAY_KEY": "rk", "MCP_TOKEN": "mt", "ROBOT_TOKEN": "rt", "TURN_KEY_ID": "turn-uid",
                       "TURN_KEY_API_TOKEN": "turn-secret", "TTS_URL": "https://tts.example/v1"}
    assert {"type": "durable_object_namespace", "name": "HUB", "class_name": "Hub"} in meta["bindings"]


def test_cloudflare_update_keeps_secrets_and_turn(bundle):
    fake = FakeCloudflare(existing=True)
    out = cloudflare.deploy("cf-token", relay_key="rk", mcp_token="mt", create_turn=False,
                            log=lambda m: None, transport=httpx.MockTransport(fake))
    meta = fake.upload["metadata"]
    assert "migrations" not in meta and meta["keep_bindings"] == ["secret_text"]
    assert ("POST", "/accounts/acc1/calls/turn_keys") not in fake.calls
    assert out.turn
    assert set(fake.secrets) == {"RELAY_KEY", "MCP_TOKEN"}  # set explicitly, so Studio's key is the relay's


def test_cloudflare_without_turn_permission_or_subdomain(bundle):
    logs: list = []
    out = cloudflare.deploy("cf-token", relay_key="rk", mcp_token="mt", log=logs.append,
                            transport=httpx.MockTransport(FakeCloudflare(turn_ok=False)))
    assert not out.turn and any("No TURN key" in m for m in logs)
    with pytest.raises(cloudflare.CloudflareError, match="workers.dev subdomain"):
        cloudflare.deploy("cf-token", relay_key="rk", mcp_token="mt", log=lambda m: None,
                          transport=httpx.MockTransport(FakeCloudflare(subdomain=None)))


def test_cloudflare_bad_token(bundle):
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"success": False, "errors": [{"message": "Invalid API Token"}]})
    with pytest.raises(cloudflare.CloudflareError, match="refused the API token"):
        cloudflare.deploy("cf-token", relay_key="rk", mcp_token="mt", log=lambda m: None,
                          transport=httpx.MockTransport(refuse))


def test_worker_bundle_found_in_dev():
    dist = Path(__file__).resolve().parent.parent / "worker" / "dist" / "index.js"
    if dist.is_file():
        assert cloudflare.worker_bundle() == dist


# ---------------------------------------------------------------- SSH step on the robot


class FakeRobot:
    host = "127.0.0.1"

    def __init__(self, fork=True, relay=True, restart_fails=False):
        self.fork, self.relay, self.restart_fails = fork, relay, restart_fails
        self.files: dict[str, str] = {"/home/pollen/.config/reachy_mini/access_token": "tok"}
        self.restarts = 0

    def check_is_reachy(self):
        pass

    def installed(self):
        if self.fork:
            return daemon_swap.Installed("1.9.0", "git", "remote-relay", "https://github.com/MisterRat/reachy_mini")
        return daemon_swap.Installed("1.9.0", "pypi")

    def supports_relay(self):
        return self.relay

    def home(self):
        return "/home/pollen"

    def read_file(self, path):
        return self.files.get(path)

    def write_private_file(self, path, content):
        self.files[path] = content

    def remove_file(self, path):
        self.files.pop(path, None)

    def restart_daemon(self):
        self.restarts += 1


def test_set_remote_access(monkeypatch):
    checks: list = []
    monkeypatch.setattr(daemon_swap, "verify", lambda robot, fork, token=None: checks.append(token))
    r = FakeRobot()
    daemon_swap.set_remote_access(r, "custom", "https://relay.example/", "rk.robot-1")
    written = json.loads(r.files["/home/pollen/.config/reachy_mini/relay.json"])
    assert written == {"provider": "custom", "url": "https://relay.example", "token": "rk.robot-1",
                       "command_link": True}
    assert r.restarts == 1 and checks == ["tok"]
    daemon_swap.set_remote_access(r, "off")
    assert json.loads(r.files["/home/pollen/.config/reachy_mini/relay.json"]) == {"provider": "off"}


def test_set_remote_access_rolls_back(monkeypatch):
    calls = {"n": 0}

    def verify(robot, fork, token=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise daemon_swap.SwapError("daemon did not come back")

    monkeypatch.setattr(daemon_swap, "verify", verify)
    r = FakeRobot()
    with pytest.raises(daemon_swap.SwapError, match="previous setting is back"):
        daemon_swap.set_remote_access(r, "custom", "https://relay.example", "rk.robot-1")
    assert "/home/pollen/.config/reachy_mini/relay.json" not in r.files and r.restarts == 2


def test_set_remote_access_needs_a_new_enough_fork():
    with pytest.raises(daemon_swap.SwapError, match="private robot software"):
        daemon_swap.set_remote_access(FakeRobot(relay=False), "custom", "https://x", "t")
    with pytest.raises(daemon_swap.SwapError, match="address and key"):
        daemon_swap.set_remote_access(FakeRobot(), "custom", "", None)


def test_automatic_connections(config, robot_id, monkeypatch):
    """This network first; if no answer, the relay when set up, else one search of this network."""
    import asyncio

    from reachy_studio import daemon_swap, discovery
    from reachy_studio.robot_api import RobotAPI

    monkeypatch.setattr(daemon_swap, "same_identity", lambda host, key, **k: host == "127.0.0.1" and key == "k robot")
    config.update_robot(robot_id, ssh_host_key="k robot")
    api = RobotAPI(config)
    home = config.settings.robot(robot_id)
    assert asyncio.run(api.check_routes()) == [] and not api.via_relay(home)  # answers here: direct

    # Moved to a new address, no relay: one search finds it there.
    searches = []
    found = discovery.Found(home.host, home.name, home.api_port)
    monkeypatch.setattr(discovery, "discover", lambda scan=True: searches.append(1) or [found])
    config.update_robot(robot_id, host="127.0.0.2", api_port=9)
    assert asyncio.run(api.check_routes()) == [robot_id] and searches == [1]
    entry = config.settings.robot(robot_id)
    assert (entry.host, entry.api_port) == (home.host, home.api_port) and not api.via_relay(entry)

    # Away, relay set up and the robot answers through it: through the relay, no search.
    config.update_robot(robot_id, host="127.0.0.2", api_port=9)
    config.update(remote_mode="cloudflare", relay_url="https://r.example.workers.dev/")
    config.secrets.set("relay_key", "k")

    async def answers(entry):
        return True

    monkeypatch.setattr(api, "_relay_answers", answers)
    assert asyncio.run(api.check_routes()) == [robot_id] and searches == [1]
    assert api.via_relay(config.settings.robot(robot_id))

    # Disable automatic connections: nothing is looked at by itself, only when Connect is pressed.
    config.update(manual_connections=True)
    api.away.clear()
    assert asyncio.run(api.check_routes()) == [] and not api.via_relay(config.settings.robot(robot_id))
    assert asyncio.run(api.check_route(config.settings.robot(robot_id), asked=True))
    assert api.via_relay(config.settings.robot(robot_id))

    # A robot that keeps failing is looked for once, not on every failed request.
    config.update(manual_connections=False)
    api.look_again()
    entry = config.settings.robot(robot_id)
    assert asyncio.run(api.check_route(entry, once=True)) is False  # (already through the relay)
    assert asyncio.run(api.check_route(entry, once=True)) is False and entry.id in api._looked


def test_turn_key_from_the_current_address():
    """Cloudflare's /realtime/turn_keys may answer without the {"result": …} envelope."""
    from reachy_studio import cloudflare

    fake = FakeCloudflare()
    fake.unwrapped = True
    cf = cloudflare.Cloudflare("cf-token", transport=httpx.MockTransport(fake))
    assert cf.turn_key("acc1") == ("turn-uid2", "turn-secret2")
    assert fake.deleted == ["old-key"]  # this relay's old key gone, someone else's kept
    fake.unwrapped, fake.turn_ok = False, False
    try:
        cf.turn_key("acc1")
    except cloudflare.CloudflareError as e:
        assert "Realtime" in str(e) and "secret" not in str(e)
    else:
        raise AssertionError("expected an error")


def test_a_second_computer_cannot_replace_the_relay_key(bundle):
    """The relay was set up elsewhere: setting it up again with a new key would lock everyone out."""
    fake = FakeCloudflare(existing=True)
    try:
        cloudflare.deploy("cf-token", relay_key="new", mcp_token="mt", new_key=True,
                          log=lambda m: None, transport=httpx.MockTransport(fake))
    except cloudflare.CloudflareError as e:
        assert "already set up" in str(e)
    else:
        raise AssertionError("expected a refusal")
    assert not getattr(fake, "upload", None)


def test_an_updated_relay_is_offered_the_voices_until_it_takes_them(config, local, monkeypatch):
    """Cloudflare can keep the relay's old code (no /speech) running for minutes after an update."""
    import time

    from reachy_studio import server

    app, answers = FastAPI(), [404, 404, 200]
    got: list = []

    @app.put("/speech")
    async def speech(request: Request):
        got.append(await request.json())
        return JSONResponse({}, answers[min(len(got), 3) - 1])

    port = free_port()
    serve(app, port)
    entry = config.settings.robots[0]
    config.update_robot(entry.id, personality="user_personalities/Kiva")
    config.update(personality_voices={"user_personalities/Kiva": "af_bella"})
    config.secrets.set("relay_key", RELAY_KEY)
    monkeypatch.setattr(server, "RELAY_RETRY_S", 0.05)
    monkeypatch.setattr(cloudflare, "deploy",
                        lambda *a, **k: cloudflare.Deployed(f"http://127.0.0.1:{port}", "acct", True))
    assert local.post("/api/remote/cloudflare", json={"apiToken": "t"}).status_code == 200
    for _ in range(100):
        if len(got) >= 3:
            break
        time.sleep(0.05)
    time.sleep(0.3)
    assert len(got) == 3 and got[-1]["robots"][entry.name]["voice"] == "af_bella"  # then it stops


def test_the_token_only_goes_to_the_robot_itself(config, robot_id, local, monkeypatch, fakes):
    """Something else at the robot's address, or the only "robot" on another network, never gets the token."""
    import asyncio

    from reachy_studio import daemon_swap, discovery
    from reachy_studio.robot_api import RobotAPI, RobotUnavailable

    api = RobotAPI(config)
    config.update_robot(robot_id, ssh_host_key="k robot")
    entry = config.settings.robot(robot_id)
    stranger = discovery.Found(entry.host, entry.name, entry.api_port)
    monkeypatch.setattr(discovery, "discover", lambda scan=True: [stranger])
    sent = []

    monkeypatch.setattr(api, "_client", lambda *a: sent.append(a))
    for answer, says in ((False, "is not"), (None, "couldn't check")):
        api.look_again()
        monkeypatch.setattr(daemon_swap, "same_identity", lambda host, key, answer=answer, **k: answer)
        with pytest.raises(RobotUnavailable, match=says):
            asyncio.run(api.request("GET", "daemon/status"))
        assert sent == [] and local.get("/api/config").json()["robot"]["token"] is None

    # Its identity never seen: the address the user gave is used, but no other one is tried.
    config.update_robot(robot_id, ssh_host_key="", host="127.0.0.2", api_port=9)
    assert asyncio.run(api.check_route(config.settings.robot(robot_id))) is False
    assert config.settings.robot(robot_id).host == "127.0.0.2"


def test_same_identity_asks_the_device_for_its_ssh_key():
    import socket
    import threading

    import paramiko

    key, other = paramiko.RSAKey.generate(2048), paramiko.RSAKey.generate(2048)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve():
        for _ in range(2):
            t = paramiko.Transport(listener.accept()[0])
            t.add_server_key(key)
            try:
                t.start_server(server=paramiko.ServerInterface(), event=threading.Event())
            except paramiko.SSHException:
                pass

    threading.Thread(target=serve, daemon=True).start()
    assert daemon_swap.same_identity("127.0.0.1", daemon_swap._key_text(key), port) is True
    assert daemon_swap.same_identity("127.0.0.1", daemon_swap._key_text(other), port) is False
    listener.close()
    assert daemon_swap.same_identity("127.0.0.1", daemon_swap._key_text(key), port) is None


def test_a_silent_robot_command_ends():
    import io

    class Channel:
        closed = False

        def settimeout(self, t): ...
        def exec_command(self, c): ...
        def shutdown_write(self): ...
        def recv_ready(self): return False
        recv_stderr_ready = exit_status_ready = recv_ready

        def close(self): self.closed = True

    channel = Channel()
    robot = daemon_swap.Robot.__new__(daemon_swap.Robot)
    transport = type("Transport", (), {"open_session": lambda s, timeout: channel})()
    robot._ssh = type("Ssh", (), {"get_transport": lambda s: transport})()
    with pytest.raises(daemon_swap.SwapError, match="Timed out"):
        robot.exec_stream("sleep", io.BytesIO(), timeout=0.2)
    assert channel.closed


def test_a_robot_job_only_logs_its_own_lines(capsys):
    import threading

    lines = []
    daemon_swap.set_log_hook(lines.append)
    try:
        t = threading.Thread(target=lambda: daemon_swap.log("another request"))
        t.start()
        t.join()
        daemon_swap.log("the job")
    finally:
        daemon_swap.set_log_hook(None)
    assert len(lines) == 1 and "the job" in lines[0]


def test_robot_tasks_say_they_need_the_home_network(monkeypatch, tmp_path):
    """Through the relay there is no SSH: refused with the reason, before anything starts."""
    from fastapi.testclient import TestClient

    from reachy_studio.server import App, create_app

    monkeypatch.setenv("REACHY_STUDIO_NO_KEYRING", "1")
    config = Config(folder=tmp_path, use_keyring=False)
    entry = config.add_robot("Zoey", "relay")
    config.update_robot(entry.id, connection="relay", relay_name="Zoey")
    with TestClient(create_app(App(config)), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 5000)) as local:
        for action in ("fork", "conversation-install", "backup", "conversation"):
            r = local.post(f"/api/robots/{entry.id}/daemon", json={"action": action})
            assert r.status_code == 400 and "home network only" in r.json()["detail"], r.text
