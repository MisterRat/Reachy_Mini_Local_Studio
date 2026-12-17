"""Face recognition setup: the models are fetched and checked here, copied to the robot, and switched on."""

import hashlib
import json
import shutil
import sys
from pathlib import Path

import httpx
import pytest

from reachy_studio import daemon_swap, robot_conversation as rc, robot_faces as rf
from test_robot_conversation import ShellRobot

posix_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the robot's shell scripts")


@pytest.fixture
def fake_models(monkeypatch):
    """Two small stand-in model files with their real-looking checksums."""
    blobs = {name: f"model {name}".encode() for name in rf.MODELS}
    monkeypatch.setattr(rf, "MODELS", {name: (f"https://models.example/{name}", hashlib.sha256(b).hexdigest())
                                       for name, b in blobs.items()})
    return blobs


def _client(blobs, bad=False):
    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=b"tampered" if bad else blobs[name])
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_models_are_checked_before_use(tmp_path, fake_models):
    lines = []
    paths = rf.fetch_models(tmp_path, lines.append, _client(fake_models))
    assert sorted(p.name for p in paths) == sorted(fake_models)
    # Second time: reused, no download.
    rf.fetch_models(tmp_path, lines.append, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert sum("Using the downloaded" in line for line in lines) == 2
    with pytest.raises(daemon_swap.SwapError, match="fingerprint"):
        rf.fetch_models(tmp_path / "other", lines.append, _client(fake_models, bad=True))


class UploadRobot(ShellRobot):
    def upload(self, local, remote):
        shutil.copyfile(local, remote)


@posix_only
def test_models_copied_and_switch_saved(tmp_path, fake_models, monkeypatch):
    monkeypatch.setattr(rf, "APPS_VENV", str(Path(sys.executable).parent.parent))
    robot = UploadRobot(tmp_path / "home")
    (tmp_path / "home").mkdir()
    lines = []
    paths = rf.fetch_models(tmp_path / "pc", lines.append, _client(fake_models))
    rf.put_models(robot, paths, lines.append)
    on_robot = tmp_path / "home" / rf.MODELS_DIR
    assert sorted(p.name for p in on_robot.iterdir()) == sorted(fake_models)
    rf.put_models(robot, paths, lines.append)
    assert sum("already on the robot" in line for line in lines) == 2

    settings = tmp_path / "home" / rc.INSTANCE / "settings.json"
    settings.write_text(json.dumps({"version": 1, "memory_enabled": True}))
    assert rf.set_enabled(robot, True) is True
    saved = json.loads(settings.read_text())
    assert saved["faces_enabled"] is True and saved["memory_enabled"] is True
    assert rf.set_enabled(robot, False) is False
