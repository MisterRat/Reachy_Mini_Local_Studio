"""MCP server authorization: bearer token always, OAuth 2.1 when switched on."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import free_port, serve

from reachy_studio.mcp_server import build_mcp_app

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _client(port: int) -> httpx.Client:
    return httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10)


def _init(c: httpx.Client, token: str | None) -> httpx.Response:
    h = dict(MCP_HEADERS)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return c.post("/mcp", json=INIT, headers=h)


@pytest.fixture
def mcp_server(state):
    servers = []

    def start(**settings):
        state.config.secrets.set("mcp_token", "static-mcp-token")
        state.config.update(**settings)
        port = free_port()
        servers.append(serve(build_mcp_app(state.config, state.robots, state.speech, oauth=state.oauth), port))
        return _client(port)

    yield start
    for s in servers:
        s.should_exit = True


def test_bearer_only(mcp_server):
    c = mcp_server()
    assert c.get("/healthz").status_code == 200
    r = _init(c, None)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer ")
    assert _init(c, "wrong").status_code == 401
    # The spec forbids tokens in the query string; X-API-Key is not standard.
    assert c.post("/mcp?token=static-mcp-token", json=INIT, headers=MCP_HEADERS).status_code == 401
    assert c.post("/mcp", json=INIT, headers={**MCP_HEADERS, "X-API-Key": "static-mcp-token"}).status_code == 401
    assert _init(c, "static-mcp-token").status_code == 200
    # No OAuth endpoints unless switched on.
    assert c.get("/.well-known/oauth-authorization-server").status_code == 401


def test_oauth_needs_https_url_but_bearer_still_works(mcp_server):
    c = mcp_server(mcp_oauth=True, mcp_public_url="http://not-https.example")
    assert _init(c, "static-mcp-token").status_code == 200
    assert c.get("/.well-known/oauth-authorization-server").status_code == 401


def test_oauth_flow(mcp_server, state):
    c = mcp_server(mcp_oauth=True, mcp_public_url="https://reachy.example.com/")

    # The bearer token keeps working with OAuth on.
    assert _init(c, "static-mcp-token").status_code == 200

    # Unauthenticated: 401 pointing at the protected resource metadata (RFC 9728).
    r = _init(c, None)
    assert r.status_code == 401
    assert "resource_metadata=" in r.headers["www-authenticate"]
    prm = c.get("/.well-known/oauth-protected-resource/mcp").json()
    assert prm["resource"] == "https://reachy.example.com/mcp"
    meta = c.get("/.well-known/oauth-authorization-server").json()
    # The resource metadata points at our own authorization server (RFC 9728 / 8414).
    assert [a.rstrip("/") for a in prm["authorization_servers"]] == ["https://reachy.example.com"]
    assert meta["issuer"].rstrip("/") == "https://reachy.example.com"
    assert meta["token_endpoint"] == "https://reachy.example.com/token"
    assert "S256" in meta["code_challenge_methods_supported"]

    # Dynamic client registration (RFC 7591).
    redirect = "http://localhost:5555/callback"
    reg = c.post("/register", json={"redirect_uris": [redirect], "client_name": "Test AI",
                                     "token_endpoint_auth_method": "none",
                                     "grant_types": ["authorization_code", "refresh_token"]})
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]

    # Authorization code + PKCE.
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get("/authorize", params={"response_type": "code", "client_id": client_id,
                                    "redirect_uri": redirect, "code_challenge": challenge,
                                    "code_challenge_method": "S256", "state": "xyz",
                                    "resource": "https://reachy.example.com/mcp"})
    assert r.status_code == 302
    consent_url = r.headers["location"]
    page = c.get(consent_url)
    assert page.status_code == 200 and "Test AI" in page.text
    req = parse_qs(urlparse(consent_url).query)["req"][0]

    assert c.post("/oauth/consent", data={"req": req, "token": "nope"}).status_code == 401
    r = c.post("/oauth/consent", data={"req": req, "token": "static-mcp-token"})
    assert r.status_code == 302
    back = parse_qs(urlparse(r.headers["location"]).query)
    assert back["state"] == ["xyz"]
    code = back["code"][0]

    tok = c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": redirect, "client_id": client_id,
                                 "code_verifier": verifier})
    assert tok.status_code == 200, tok.text
    access, refresh = tok.json()["access_token"], tok.json()["refresh_token"]
    assert _init(c, access).status_code == 200
    # A code works once.
    assert c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                  "redirect_uri": redirect, "client_id": client_id,
                                  "code_verifier": verifier}).status_code == 400

    # Refresh rotation.
    r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": refresh,
                               "client_id": client_id})
    assert r.status_code == 200, r.text
    access2 = r.json()["access_token"]
    assert _init(c, access2).status_code == 200
    assert c.post("/token", data={"grant_type": "refresh_token", "refresh_token": refresh,
                                  "client_id": client_id}).status_code == 400

    assert [x["name"] for x in state.oauth.connected_clients()] == ["Test AI"]
    # Nothing secret is stored in plain text.
    assert access2 not in (state.config.folder / "mcp_oauth.json").read_text()

    # "Sign out all AI apps".
    state.oauth.revoke_all()
    assert _init(c, access2).status_code == 401
    assert _init(c, "static-mcp-token").status_code == 200


def test_consent_deny(mcp_server):
    c = mcp_server(mcp_oauth=True, mcp_public_url="https://reachy.example.com")
    redirect = "http://localhost:5555/cb"
    client_id = c.post("/register", json={"redirect_uris": [redirect],
                                          "token_endpoint_auth_method": "none"}).json()["client_id"]
    r = c.get("/authorize", params={"response_type": "code", "client_id": client_id,
                                    "redirect_uri": redirect, "code_challenge": "x" * 43,
                                    "code_challenge_method": "S256", "state": "s"})
    req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]
    r = c.post("/oauth/consent", data={"req": req, "deny": "1"})
    assert r.status_code == 302 and "error=access_denied" in r.headers["location"]


def test_regenerating_token_signs_out_oauth_apps(local, state):
    state.oauth._data["access"]["x"] = {"client_id": "c", "scopes": [], "expires_at": 9e12}
    local.post("/api/settings/secret/mcp_token/regenerate")
    assert state.oauth._data["access"] == {}
    info = local.get("/api/mcp/oauth").json()
    assert info["enabled"] is False and info["problem"]


def test_tools_listed(mcp_server):
    c = mcp_server()
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
               headers={**MCP_HEADERS, "Authorization": "Bearer static-mcp-token",
                        "MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 200
    names = {t["name"] for t in __import__("json").loads(
        [ln for ln in r.text.splitlines() if ln.startswith("data:")][0][5:])["result"]["tools"]}
    assert {"move_head", "move_antennas", "speak", "play_emotion", "wake_up"} <= names


def test_speak_uses_the_personalitys_voice(mcp_server, state, fakes):
    c = mcp_server()
    entry = state.config.settings.robots[0]

    def speak() -> dict:
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                 "params": {"name": "speak", "arguments": {"text": "hello"}}},
                   headers={**MCP_HEADERS, "Authorization": "Bearer static-mcp-token",
                            "MCP-Protocol-Version": "2025-06-18"})
        assert r.status_code == 200, r.text
        return [x["body"] for x in fakes.LLM_REQUESTS if x["path"].endswith("/audio/speech")][-1]

    state.config.update(tts_voice="general", tts_speed=1.2,
                        personality_voices={"default": "", "user_personalities/Kiva": "af_bella(.1)+zf_xiaoni(.9)"})
    assert speak()["voice"] == "general"  # no personality read from the robot yet
    state.config.update_robot(entry.id, personality="user_personalities/Kiva")
    asked = speak()
    assert asked["voice"] == "af_bella(.1)+zf_xiaoni(.9)" and asked["speed"] == 1.2
    state.config.update_robot(entry.id, personality="default")
    assert speak()["voice"] == "general"  # one with no voice of its own


def _take_picture(c) -> dict:
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                             "params": {"name": "take_picture", "arguments": {}}},
               headers={**MCP_HEADERS, "Authorization": "Bearer static-mcp-token",
                        "MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 200, r.text
    body = r.text.split("data:", 1)[1] if r.headers["content-type"].startswith("text/event-stream") else r.text
    return json.loads(body)["result"]


def test_take_picture(mcp_server, state, fakes, monkeypatch):
    c = mcp_server()
    # Off on the robot (nobody chose yet), then off in Studio: no picture either way.
    monkeypatch.setitem(fakes.PHOTO, "allowed", False)
    assert "turned off" in json.loads(_take_picture(c)["content"][0]["text"])["error"]
    monkeypatch.setitem(fakes.PHOTO, "allowed", True)
    state.config.update(mcp_pictures=False)
    (text,) = _take_picture(c)["content"]
    assert "turned off" in json.loads(text["text"])["error"]

    state.config.update(mcp_pictures=True)
    text, picture = _take_picture(c)["content"]
    assert json.loads(text["text"])["ok"] is True
    assert picture["type"] == "image" and picture["mimeType"] == "image/jpeg"
    assert base64.b64decode(picture["data"]) == fakes.PHOTO["jpeg"]

    # No picture: the AI app is told why.
    monkeypatch.setitem(fakes.PHOTO, "jpeg", None)
    (text,) = _take_picture(c)["content"]
    assert "camera is not running" in json.loads(text["text"])["error"]
    # Robot software from before GET /api/camera/photo.
    monkeypatch.setitem(fakes.PHOTO, "supported", False)
    (text,) = _take_picture(c)["content"]
    assert "update it in Studio" in json.loads(text["text"])["error"]


def test_strangers_registrations_are_limited_and_the_page_says_where_access_goes(tmp_path):
    import asyncio
    import stat
    import sys

    from mcp.server.auth.provider import AuthorizationParams
    from mcp.shared.auth import OAuthClientInformationFull

    from reachy_studio import mcp_auth

    p = mcp_auth.StudioOAuthProvider(tmp_path, lambda: "secret")

    def app(n):
        return OAuthClientInformationFull(client_id=f"c{n}", client_name="Claude",
                                          redirect_uris=["https://claude.ai@evil.example/cb"])

    async def go():
        await p.register_client(app("good"))
        p._issue("cgood", ["robot"], None)
        for n in range(300):
            await p.register_client(app(n))
        return await p.authorize(app(299), AuthorizationParams(
            state="s", scopes=["robot"], code_challenge="x", redirect_uri="https://claude.ai@evil.example/cb",
            redirect_uri_provided_explicitly=True))

    asked = asyncio.run(go())
    kept = p._data["clients"]
    assert len(kept) == mcp_auth.MAX_UNAPPROVED + 1 and "cgood" in kept and "c299" in kept and "c0" not in kept
    from starlette.requests import Request

    page = asyncio.run(p.consent(Request({"type": "http", "method": "GET", "headers": [], "path": "/",
                                          "query_string": asked.split("?")[1].encode()}))).body.decode()
    assert "<b>evil.example</b>" in page
    if sys.platform != "win32":
        assert stat.S_IMODE(next(tmp_path.glob("mcp_oauth.json")).stat().st_mode) == 0o600
