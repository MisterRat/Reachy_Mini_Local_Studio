from __future__ import annotations

from fastapi.testclient import TestClient

from server.app import create_app

AUTH = {"Authorization": "Bearer s3cret"}


def client() -> TestClient:
    return TestClient(create_app())


def test_health_and_session_need_no_token(env):
    c = client()
    assert c.get("/healthz").json() == {"ok": True}
    assert c.get("/api/session").json() == {"authenticated": False, "auth_required": True}


def test_api_requires_token(env):
    c = client()
    for path in ("/api/config", "/api/models", "/api/robot/daemon/status"):
        assert c.get(path).status_code == 401
    assert c.get("/api/config", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/api/chat", json={"messages": []}).status_code == 401


def test_login_sets_cookie(env):
    c = client()
    assert c.post("/api/login", json={"token": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"token": "s3cret"}).status_code == 200
    assert c.get("/api/session").json()["authenticated"] is True
    assert c.get("/api/config").status_code == 200
    c.post("/api/logout")
    assert c.get("/api/config").status_code == 401


def test_config_hides_keys(env):
    body = client().get("/api/config", headers=AUTH).json()
    assert body["robot"] == {"host": "127.0.0.1", "signalingPort": 8443, "token": None}
    assert body["llm"] == {"enabled": True, "model": "fake-vision"}
    assert body["stt"]["enabled"] and body["tts"]["enabled"]
    assert "llm-key" not in str(body)


def test_models_and_chat_proxy_with_server_key(env, fakes):
    c = client()
    assert [m["id"] for m in c.get("/api/models", headers=AUTH).json()["data"]] == ["fake-vision", "fake-small"]
    r = c.post("/api/chat", headers=AUTH, json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.json()["choices"][0]["message"]["content"] == "You said: hi"
    sent = [x for x in fakes.LLM_REQUESTS if x["path"] == "/v1/chat/completions"][-1]
    assert sent["body"]["model"] == "fake-vision"  # default filled in
    assert sent["auth"] == "Bearer llm-key"


def test_chat_streaming_passthrough(env, fakes):
    r = client().post("/api/chat", headers=AUTH,
                      json={"stream": True, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert "streamed" in r.text and "[DONE]" in r.text


def test_stt_and_tts(env, fakes):
    c = client()
    r = c.post("/api/stt", headers=AUTH, files={"file": ("speech.webm", b"x" * 5000, "audio/webm")})
    assert r.json() == {"text": "hello robot"}
    sent = [x for x in fakes.LLM_REQUESTS if x["path"] == "/v1/audio/transcriptions"][-1]
    assert sent["bytes"] == 5000 and sent["model"] == "whisper-1"
    r = c.post("/api/tts", headers=AUTH, json={"input": "hello"})
    assert r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    sent = [x for x in fakes.LLM_REQUESTS if x["path"] == "/v1/audio/speech"][-1]
    assert sent["body"] == {"model": "tts-1", "input": "hello", "voice": "alloy", "response_format": "mp3"}
    assert c.post("/api/tts", headers=AUTH, json={"input": " "}).status_code == 400


def test_speech_can_be_disabled(env, monkeypatch):
    monkeypatch.setenv("STT_ENABLED", "false")
    monkeypatch.setenv("TTS_ENABLED", "no")
    c = client()
    cfg = c.get("/api/config", headers=AUTH).json()
    assert not cfg["stt"]["enabled"] and not cfg["tts"]["enabled"]
    assert c.post("/api/tts", headers=AUTH, json={"input": "x"}).status_code == 503


def test_upstream_errors_are_reported(env, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    r = client().post("/api/chat", headers=AUTH, json={"messages": []})
    assert r.status_code == 502 and "unreachable" in r.json()["detail"]


def test_robot_proxy_strips_browser_headers(env, fakes):
    c = client()
    r = c.get("/api/robot/move/recorded-move-datasets/list/pollen-robotics/reachy-mini-emotions-library",
              headers={**AUTH, "Origin": "http://evil.example"})
    assert r.json() == ["happy1", "sad1"]
    sent = fakes.ROBOT_REQUESTS[-1]
    assert sent["path"] == "move/recorded-move-datasets/list/pollen-robotics/reachy-mini-emotions-library"
    assert sent["origin"] is None and sent["auth"] is None
    r = c.post("/api/robot/volume/set", headers=AUTH, json={"volume": 30})
    assert fakes.ROBOT_REQUESTS[-1]["body"] == '{"volume":30}'
    assert c.get("/api/robot/../secret", headers=AUTH).status_code in (400, 404)


def test_robot_token(env, fakes, monkeypatch):
    monkeypatch.setenv("ROBOT_TOKEN", "robot-tok")
    c = client()
    assert c.get("/api/config", headers=AUTH).json()["robot"]["token"] == "robot-tok"
    c.get("/api/robot/daemon/status", headers=AUTH)
    assert fakes.ROBOT_REQUESTS[-1]["auth"] == "Bearer robot-tok"
    # Signed-out visitors never see it.
    assert client().get("/api/config").status_code == 401


def test_ui_is_served(env):
    r = client().get("/")
    assert r.status_code == 200 and "Reachy Mini Local Studio" in r.text
    assert client().get("/assets/app.js").status_code == 200


def test_no_token_configured_means_open(env, monkeypatch):
    monkeypatch.setenv("APP_TOKEN", "")
    c = client()
    assert c.get("/api/session").json() == {"authenticated": True, "auth_required": False}
    assert c.get("/api/config").status_code == 200
