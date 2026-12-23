from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_services  # noqa: E402

from reachy_studio.config import Config  # noqa: E402
from reachy_studio.server import App, create_app  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(app, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        try:
            httpx.get(f"http://127.0.0.1:{port}/", timeout=0.2, trust_env=False)
            return server
        except httpx.HTTPError:
            time.sleep(0.02)
    raise RuntimeError("server did not start")


LLM_PORT = free_port()
ROBOT_PORT = free_port()
serve(fake_services.llm, LLM_PORT)
serve(fake_services.robot_api, ROBOT_PORT)


@pytest.fixture
def fakes():
    fake_services.LLM_REQUESTS.clear()
    fake_services.ROBOT_REQUESTS.clear()
    fake_services.ROBOT_TOKEN["value"] = "robot-tok"
    yield fake_services
    fake_services.ROBOT_TOKEN["value"] = None


@pytest.fixture
def config(tmp_path, monkeypatch) -> Config:
    monkeypatch.setenv("REACHY_STUDIO_HOME", str(tmp_path))
    c = Config(folder=tmp_path, use_keyring=False)
    c.update(llm_base_url=f"http://127.0.0.1:{LLM_PORT}/v1", llm_model="fake-vision")
    c.secrets.set("llm_api_key", "llm-key")
    c.add_robot("fakebot", "127.0.0.1", api_port=ROBOT_PORT, token="robot-tok")
    return c


@pytest.fixture
def state(config) -> App:
    return App(config)


@pytest.fixture
def local(state) -> TestClient:
    """The app's own window: a client on this computer."""
    return TestClient(create_app(state), client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8765")


@pytest.fixture
def remote(state) -> TestClient:
    """A phone on the LAN."""
    return TestClient(create_app(state), client=("192.168.1.77", 50000))


@pytest.fixture
def robot_id(config) -> str:
    """The fake robot's id in Studio."""
    return config.settings.robots[0].id
