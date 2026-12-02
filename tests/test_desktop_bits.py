from __future__ import annotations

import sys

import pytest

from reachy_studio import autostart, updates
from reachy_studio.config import Config, Settings


def test_version_compare():
    assert updates.is_newer("v0.2.0", "0.1.9") and not updates.is_newer("0.1.0", "0.1.0")
    assert updates.is_newer("1.0.0", "0.9.9-beta")


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="Linux autostart file")
def test_linux_autostart(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert not autostart.is_enabled()
    autostart.set_enabled(True)
    text = (tmp_path / "autostart" / f"{autostart.APP_ID}.desktop").read_text()
    assert "--minimized" in text and autostart.is_enabled()
    autostart.set_enabled(False)
    assert not autostart.is_enabled()


def test_settings_survive_junk(tmp_path):
    (tmp_path / "settings.json").write_text("{not json")
    c = Config(folder=tmp_path, use_keyring=False)
    assert c.settings == Settings()
    assert (tmp_path / "settings.broken.json").exists()


def test_secret_file_is_private(tmp_path):
    c = Config(folder=tmp_path, use_keyring=False)
    c.secrets.set("mcp_token", "x")
    if sys.platform != "win32":
        assert oct((tmp_path / "secrets.json").stat().st_mode & 0o777) == "0o600"
    assert "x" not in (tmp_path / "settings.json").read_text() if (tmp_path / "settings.json").exists() else True
