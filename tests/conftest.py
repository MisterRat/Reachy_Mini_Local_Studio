from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_services  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        try:
            httpx.get(f"http://127.0.0.1:{port}/", timeout=0.2)
            return
        except httpx.HTTPError:
            time.sleep(0.02)
    raise RuntimeError("server did not start")


LLM_PORT = _free_port()
ROBOT_PORT = _free_port()
_serve(fake_services.llm, LLM_PORT)
_serve(fake_services.robot_api, ROBOT_PORT)


@pytest.fixture
def fakes():
    fake_services.LLM_REQUESTS.clear()
    fake_services.ROBOT_REQUESTS.clear()
    return fake_services


@pytest.fixture
def env(monkeypatch):
    values = {
        "APP_TOKEN": "s3cret",
        "LLM_BASE_URL": f"http://127.0.0.1:{LLM_PORT}/v1",
        "LLM_API_KEY": "llm-key",
        "LLM_MODEL": "fake-vision",
        "ROBOT_HOST": "127.0.0.1",
        "ROBOT_API_PORT": str(ROBOT_PORT),
        "STATIC_DIR": str(ROOT / "web" / "dist"),
    }
    for k in ("STT_BASE_URL", "TTS_BASE_URL", "STT_ENABLED", "TTS_ENABLED", "SYSTEM_PROMPT", "ROBOT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    return values
