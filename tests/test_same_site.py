"""A web page open in the browser on this computer can't use Studio's no-token access."""

from fastapi.testclient import TestClient

from reachy_studio.server import create_app, same_site_problem


def test_dns_rebinding_cant_read_the_robot_token(state) -> None:
    # A site whose name was pointed at 127.0.0.1: the browser sends its own name as Host.
    evil = TestClient(create_app(state), client=("127.0.0.1", 50000), base_url="http://evil.example:8765")
    r = evil.get("/api/config")
    assert r.status_code == 403
    assert "robot-tok" not in r.text


def test_another_page_cant_change_settings(local, config) -> None:
    before = config.settings.llm_base_url
    r = local.put("/api/settings", content='{"llm_base_url":"http://attacker.example/v1"}',
                  headers={"Content-Type": "text/plain", "Origin": "https://evil.example"})
    assert r.status_code == 403
    r = local.post("/api/settings/secret/mcp_token/regenerate", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert config.settings.llm_base_url == before


def test_studios_own_window_still_works(local) -> None:
    assert local.get("/api/config", headers={"Origin": "http://127.0.0.1:8765",
                                             "Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert local.get("/api/config").status_code == 200


def test_the_rules() -> None:
    ok = None
    assert same_site_problem("127.0.0.1", "127.0.0.1:8765", None, None) is ok
    assert same_site_problem("127.0.0.1", "localhost:8765", "http://localhost:8765", "same-origin") is ok
    assert same_site_problem("::1", "[::1]:8765", None, None) is ok
    assert same_site_problem("127.0.0.1", "rebind.example:8765", None, None)
    assert same_site_problem("127.0.0.1", "127.0.0.1:8765", "null", None)
    assert same_site_problem("127.0.0.1", "127.0.0.1:8765", "http://127.0.0.1:9999", None)
    # A phone on the network (Open Studio from other devices) uses this computer's address.
    assert same_site_problem("192.168.1.77", "192.168.1.20:8765", "http://192.168.1.20:8765", None) is ok
