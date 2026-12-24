from __future__ import annotations

import io
import json
import runpy
import sys
from pathlib import Path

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


def test_betas_come_before_their_version():
    order = ["1.0.0", "1.0.3", "1.1.0-beta.1", "1.1.0-beta.2", "1.1.0-beta.10", "1.1.0", "1.1.1"]
    for older, newer in zip(order, order[1:], strict=False):
        assert updates.is_newer(newer, older) and not updates.is_newer(older, newer)
    assert not updates.is_newer("v1.1.0-beta.1", "1.1.0-beta.1")


def test_betas_are_only_told_about_when_asked(monkeypatch):
    latest = {"tag_name": "v1.0.0", "html_url": "l", "prerelease": False}
    releases = [{"tag_name": "v1.1.0-beta.9", "prerelease": True}, latest, {"tag_name": "v9.0.0", "draft": True},
                {"tag_name": "v1.1.0-beta.10", "html_url": "b", "prerelease": True}]
    monkeypatch.setattr(updates, "is_newer", lambda tag: updates._parse(tag) > updates._parse("1.0.0"))
    monkeypatch.setattr(updates.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(
        json.dumps(latest if req.full_url.endswith("/latest") else releases).encode()))
    assert not updates.check()["available"]
    found = updates.check(betas=True)
    assert found["available"] and found["beta"] and (found["latest"], found["url"]) == ("1.1.0-beta.10", "b")


def test_a_merge_is_a_beta_until_the_version_is_raised():
    script = Path(__file__).parents[1] / ".github" / "scripts" / "next_version.py"
    next_version = runpy.run_path(str(script))["next_version"]
    tags = ["v0.2.65", "v1.0.0", "v1.0.3"]
    assert next_version("1.0.0", tags) == "1.1.0-beta.5"  # the first four have other tags
    tags += ["v1.1.0-beta.1", "v1.1.0-beta.9", "v1.1.0-beta.10"]
    assert next_version("1.0.0", tags) == "1.1.0-beta.11"
    assert next_version("1.0.4", tags) == "1.0.4"  # an urgent fix
    assert next_version("1.1.0", tags) == "1.1.0"
    assert next_version("1.1.0", [*tags, "v1.1.0"]) == "1.2.0-beta.1"
