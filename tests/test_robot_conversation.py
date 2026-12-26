"""The conversation app on the robot: settings files, the installed check, the wheel download."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from reachy_studio import daemon_swap, robot_conversation as rc


class ShellRobot:
    """Runs the robot-side scripts on this machine, with *home* as the robot user's home."""

    def __init__(self, home: Path) -> None:
        self._home = home

    def home(self) -> str:
        return str(self._home)

    def run(self, cmd, *, timeout=120, check=True, stream=False):
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr

    def exec_stream(self, cmd, out, *, stdin_text=None, timeout=3600, on_bytes=None):
        p = subprocess.run(["bash", "-c", cmd], input=(stdin_text or "").encode(),
                           capture_output=True, timeout=timeout)
        out.write(p.stdout)
        return p.returncode, p.stderr.decode()


# The robot-side scripts need bash and a POSIX venv layout, like the robot.
posix_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the robot's shell scripts")


@pytest.fixture
def robot(tmp_path, monkeypatch):
    # The robot-side scripts run with this test's Python instead of the apps venv's.
    monkeypatch.setattr(rc, "APPS_VENV", str(Path(sys.executable).parent.parent))
    return ShellRobot(tmp_path)


@posix_only
def test_settings_round_trip_keeps_the_rest(robot, tmp_path):
    folder = tmp_path / rc.INSTANCE
    folder.mkdir(parents=True)
    (folder / ".env").write_text('OPENAI_KEY=keep-me\nREACHY_MINI_NAME="Old"\n# a comment\n')
    (folder / "settings.json").write_text(json.dumps({"version": 1, "hf_connection_mode": "deployed",
                                                      "memory_enabled": True}))
    assert rc.read_settings(robot)["name"] == "Old"

    saved = rc.write_settings(robot, {"voiceUrl": "ws://voice-server:8765/v1/realtime", "nameMode": True,
                                      "name": "Luna", "followUpSeconds": "12", "timezone": "Etc/UTC"})
    assert saved["voiceUrl"] == "ws://voice-server:8765/v1/realtime" and saved["nameMode"] is True
    env = (folder / ".env").read_text()
    assert "OPENAI_KEY=keep-me" in env and "# a comment" in env
    assert 'REACHY_MINI_NAME="Luna"' in env and "Old" not in env
    assert 'REACHY_MINI_NAME_MODE="true"' in env and 'HF_REALTIME_CONNECTION_MODE="local"' in env
    assert 'TZ="Etc/UTC"' in env and "REACHY_MINI_SEARCH_URL" not in env
    js = json.loads((folder / "settings.json").read_text())
    # The voice server wins over what the app's own page saved; the rest is kept.
    assert js["hf_connection_mode"] == "local" and js["hf_ws_url"] == "ws://voice-server:8765/v1/realtime"
    assert js["memory_enabled"] is True

    again = rc.read_settings(robot)
    assert again["name"] == "Luna" and again["followUpSeconds"] == "12" and again["nameMode"] is True
    # Saving twice doesn't pile up Studio's block.
    rc.write_settings(robot, {"name": "Luna"})
    assert (folder / ".env").read_text().count("# Set by Reachy Mini Local Studio") == 1


@posix_only
def test_weather_place_units_and_other_places_reach_the_robot(robot, tmp_path):
    rc.write_settings(robot, {"weatherUrl": "https://api.open-meteo.com", "weatherLocation": "48.85,2.35",
                              "weatherPlace": "Paris", "weatherUnits": "fahrenheit",
                              "weatherGeocodingUrl": "https://geocoding-api.open-meteo.com"})
    env = (tmp_path / rc.INSTANCE / ".env").read_text()
    assert 'REACHY_MINI_WEATHER_PLACE="Paris"' in env and 'REACHY_MINI_WEATHER_UNITS="fahrenheit"' in env
    assert 'REACHY_MINI_WEATHER_GEOCODING_URL="https://geocoding-api.open-meteo.com"' in env
    assert rc.read_settings(robot)["weatherUnits"] == "fahrenheit"
    for bad in ({"weatherLocation": "90210"}, {"weatherLocation": "95,10"}, {"weatherUnits": "kelvin"}):
        with pytest.raises(daemon_swap.SwapError):
            rc.clean_settings(bad)


@posix_only
def test_speaking_first_is_on_until_switched_off(robot, tmp_path):
    assert rc.read_settings(robot)["speakFirst"] is True and rc.clean_settings({})["speakFirst"] == "true"
    saved = rc.write_settings(robot, {"speakFirst": False, "quietHours": "22:00-07:00"})
    assert saved["speakFirst"] is False
    env = (tmp_path / rc.INSTANCE / ".env").read_text()
    assert 'REACHY_MINI_SPEAK_FIRST="false"' in env and 'REACHY_MINI_QUIET_HOURS="22:00-07:00"' in env
    # Settings saved by an older Studio, and the robot's, count as the same: no needless restart.
    same = rc.clean_settings({"speakFirst": "false", "quietHours": "22:00-07:00"})
    assert rc.clean_settings(rc.read_settings(robot)) == same
    for bad in ("22:00-", "10pm-7am", "24:00-07:00"):
        with pytest.raises(daemon_swap.SwapError):
            rc.clean_settings({"quietHours": bad})


@posix_only
def test_bad_settings_are_refused(robot):
    with pytest.raises(daemon_swap.SwapError, match="ws://"):
        rc.write_settings(robot, {"voiceUrl": "http://voice-server:8765"})
    with pytest.raises(daemon_swap.SwapError, match="seconds"):
        rc.write_settings(robot, {"followUpSeconds": "soon"})


@posix_only
def test_installed_check(robot):
    # Not installed in the test environment.
    assert rc.installed(robot) == {"installed": False}


def _transport(asset_bytes: bytes, digest: str | None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            assets = [{"name": "reachy_mini_conversation_app-1.3.1-py3-none-any.whl",
                       "browser_download_url": "https://github.com/dl/app.whl",
                       "digest": f"sha256:{digest}" if digest else None}]
            return httpx.Response(200, json={"assets": assets})
        return httpx.Response(200, content=asset_bytes)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_wheel_checks_the_fingerprint(tmp_path):
    data = b"wheel bytes"
    good = hashlib.sha256(data).hexdigest()
    lines: list[str] = []
    path = rc.fetch_wheel(tmp_path, lines.append, ref="v9-local", client=_transport(data, good))
    assert path.read_bytes() == data and path.parent.name == "v9-local"
    # Second time: reused, not downloaded again.
    rc.fetch_wheel(tmp_path, lines.append, ref="v9-local", client=_transport(b"other", good))
    assert any("Using the downloaded" in line for line in lines)
    with pytest.raises(daemon_swap.SwapError, match="fingerprint"):
        rc.fetch_wheel(tmp_path / "x", lines.append, ref="v9-local", client=_transport(data, "0" * 64))


def test_release_without_wheel():
    def handler(request):
        return httpx.Response(200, json={"assets": []})
    with pytest.raises(daemon_swap.SwapError, match="no installable file"):
        rc.release_wheel("v1-local", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_completion_from_streamed_tool_calls():
    from reachy_studio.speech import completion_from

    import json as _json

    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                                                "function": {"name": "look", "arguments": '{"a"'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ":1}"}}]},
                      "finish_reason": "tool_calls"}]},
    ]
    body = "".join(f"data: {_json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    msg = completion_from(httpx.Response(200, text=body, headers={"content-type": "text/event-stream"}))["choices"][0]
    assert msg["finish_reason"] == "tool_calls"
    assert msg["message"]["tool_calls"] == [{"id": "c1", "type": "function",
                                             "function": {"name": "look", "arguments": '{"a":1}'}}]


class ScriptedRobot:
    """Answers each command from a script: (substring, (exit code, output)); records what ran."""

    def __init__(self, script):
        self.script, self.ran = script, []

    def home(self):
        return "/home/pollen"

    def run(self, cmd, *, timeout=120, check=True, stream=False):
        self.ran.append(cmd)
        for key, answer in self.script:
            if key in cmd:
                return answer() if callable(answer) else answer
        return 0, ""


def _probe_answers(states):
    """The installed probe answers these states in turn."""
    it = iter(states)
    return lambda: (0, json.dumps(next(it)))


def test_pollen_comes_back_from_the_factory_copy():
    factory = {"site": "/restore/venvs/apps_venv/lib/python3.12/site-packages",
               "info": "/restore/venvs/apps_venv/lib/python3.12/site-packages/"
                       "reachy_mini_conversation_app-1.3.1.dist-info", "version": "1.3.1"}
    robot = ScriptedRobot([
        ("glob.glob", (0, json.dumps(factory))),
        ("sysconfig", (0, "/venvs/apps_venv/lib/python3.12/site-packages\n")),
        ("md.version", _probe_answers([{"installed": True, "version": "1.3.1", "ours": True},
                                       {"installed": True, "version": "1.3.1", "ours": False}])),
        ("cat ", (0, "v1.3.1-local.3\n")),
    ])
    lines = []
    found = rc.install_pollen(robot, lines.append)
    assert found == {"installed": True, "version": "1.3.1", "ours": False}
    assert any("pip uninstall" in c for c in robot.ran)
    assert any(c.startswith("cp -a ") and "/venvs/apps_venv/lib/python3.12/site-packages/" in c for c in robot.ran)
    assert not any("pip install" in c for c in robot.ran)
    assert any(c.startswith("rm -f ") and rc.MARKER in c for c in robot.ran)
    assert "factory copy" in lines[0]


def test_pollen_comes_back_from_its_package_without_a_factory_copy():
    robot = ScriptedRobot([
        ("glob.glob", (0, "{}")),
        ("sysconfig", (0, "/venvs/apps_venv/lib/python3.12/site-packages\n")),
        ("md.version", _probe_answers([{"installed": True, "version": "1.3.1", "ours": True},
                                       {"installed": True, "version": "1.3.1", "ours": False}])),
    ])
    rc.install_pollen(robot, lambda _l: None)
    assert any("pip install" in c and "reachy_mini_conversation_app==1.3.1" in c for c in robot.ran)


def test_pollen_back_fails_loudly_when_ours_stays():
    robot = ScriptedRobot([
        ("glob.glob", (0, "{}")),
        ("sysconfig", (0, "/x\n")),
        ("md.version", (0, json.dumps({"installed": True, "version": "1.3.1", "ours": True}))),
    ])
    with pytest.raises(daemon_swap.SwapError, match="backup"):
        rc.install_pollen(robot, lambda _l: None)


@posix_only
def test_builtin_voice_writes_the_bridge_settings(robot, tmp_path):
    """The built-in voice: the app talks to its own voice server, which gets Studio's servers; keys stay private."""
    folder = tmp_path / rc.INSTANCE
    servers = {"llm_url": "http://ai.example/v1", "llm_key": "llm-secret", "llm_model": "my-model",
               "stt_url": "http://ai.example/v1", "stt_key": "llm-secret", "stt_model": "whisper-1",
               "tts_url": "http://voice.example/v1", "tts_key": "tts-secret", "tts_model": "kokoro",
               "tts_voice": "am_fenrir"}
    saved = rc.write_settings(robot, {"voiceSource": "builtin", "name": "Luna"}, servers)
    assert saved["voiceSource"] == "builtin" and saved["voiceUrl"] == ""
    bridge_file = folder / "voice_bridge.json"
    bridge = json.loads(bridge_file.read_text())
    assert bridge["enabled"] is True and bridge["port"] == rc.BRIDGE_PORT
    assert bridge["llm_model"] == "my-model" and bridge["tts_key"] == "tts-secret"
    assert (bridge_file.stat().st_mode & 0o777) == 0o600
    js = json.loads((folder / "settings.json").read_text())
    assert js["hf_ws_url"] == rc.BRIDGE_URL and js["hf_connection_mode"] == "local"
    assert rc.read_settings(robot)["voiceSource"] == "builtin"
    # Another AI model picked in Studio while the robot was off: brought over the next time, once.
    assert rc.put_servers(robot, servers) is False
    assert rc.put_servers(robot, {**servers, "llm_model": "other-model"}) is True
    bridge = json.loads(bridge_file.read_text())
    assert bridge["llm_model"] == "other-model" and bridge["enabled"] is True and bridge["tts_key"] == "tts-secret"
    assert (bridge_file.stat().st_mode & 0o777) == 0o600
    # Back to an own speech-to-speech server: the bridge is switched off, its servers are kept.
    saved = rc.write_settings(robot, {"voiceSource": "server", "voiceUrl": "ws://voice-server:8765/v1/realtime"})
    assert saved["voiceSource"] == "server" and saved["voiceUrl"] == "ws://voice-server:8765/v1/realtime"
    bridge = json.loads(bridge_file.read_text())
    assert bridge["enabled"] is False and bridge["llm_key"] == "llm-secret"
    assert rc.put_servers(robot, {**servers, "llm_model": "third"}) is False  # not in use: left alone


def _fake_installed_app(site: Path, version: str) -> None:
    """A tiny installed package standing in for the conversation app (files + dist-info with RECORD)."""
    pkg = site / "studio_fake_app"
    pkg.mkdir(parents=True, exist_ok=True)
    for old in site.glob("studio_fake_app-*.dist-info"):
        shutil.rmtree(old)
    (pkg / "__init__.py").write_text(f"VERSION = {version!r}\n")
    if version == "2.0":
        (pkg / "new_in_two.py").write_text("x = 1\n")
    info = site / f"studio_fake_app-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: studio_fake_app\nVersion: {version}\n")
    files = [p for p in pkg.rglob("*") if p.is_file()] + [info / "METADATA"]
    record = [f"{p.relative_to(site).as_posix()},," for p in files] + [f"{info.name}/RECORD,,"]
    (info / "RECORD").write_text("\n".join(record) + "\n")
    (info / "INSTALLER").write_text("pip\n")


@posix_only
def test_small_backup_and_undo_of_the_app(tmp_path, monkeypatch):
    """Before an update only the app's files and settings are backed up, and Undo puts that version back."""
    site = tmp_path / "site"
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    python = venv / "bin" / "python"
    python.write_text(f"#!/bin/sh\nPYTHONPATH={site} exec {sys.executable} \"$@\"\n")
    python.chmod(0o755)
    monkeypatch.setattr(rc, "APPS_VENV", str(venv))
    monkeypatch.setattr(rc, "APP", "studio_fake_app")
    home = tmp_path / "home"
    robot = ShellRobotWithFiles(home)
    settings = home / rc.INSTANCE
    (settings / "faces" / "models").mkdir(parents=True)
    (settings / "settings.json").write_text('{"version": 1, "name": "one"}')
    (settings / "faces" / "models" / "big.onnx").write_bytes(b"0" * 1000)
    _fake_installed_app(site, "1.0")
    root = tmp_path / "backups"
    lines = []

    info = rc.backup_app(robot, root, "robot1", lines.append)
    assert info["version"] == "1.0" and "faces/models" not in str(lines)
    saved = rc.list_app_backups(root, "robot1")
    assert len(saved) == 1 and saved[0]["version"] == "1.0"

    # The update: version 2.0 with a new file, and changed settings.
    _fake_installed_app(site, "2.0")
    (settings / "settings.json").write_text('{"version": 1, "name": "two"}')
    monkeypatch.setattr(rc, "installed", lambda r: {"installed": True, "version": "1.0", "ours": True})
    rc.restore_app(robot, saved[0], lines.append)
    assert (site / "studio_fake_app" / "__init__.py").read_text() == "VERSION = '1.0'\n"
    assert not (site / "studio_fake_app" / "new_in_two.py").exists()  # nothing of 2.0 left behind
    assert json.loads((settings / "settings.json").read_text())["name"] == "one"
    assert (settings / "faces" / "models" / "big.onnx").exists()  # the models stay
    assert [p.name for p in site.glob("studio_fake_app-*.dist-info")] == ["studio_fake_app-1.0.dist-info"]


class ShellRobotWithFiles(ShellRobot):
    def download(self, remote, offset, write, *, stall_after=60):
        with open(remote, "rb") as f:
            f.seek(offset)
            write(f.read())

    def upload(self, local, remote, on_bytes=None):
        shutil.copyfile(local, remote)


@posix_only
def test_household_choices_reach_the_robot(robot, tmp_path):
    """Off and calendar-only by default; "nothing" is a choice of its own; feeds one per line."""
    clean = rc.clean_settings({})
    assert (clean["briefing"], clean["followUps"], clean["householdOnly"]) == ("false", "false", "calendar")
    assert clean["activities"] == "false"
    assert clean["nameListener"] == "true"  # on unless switched off
    assert rc.clean_settings({"nameListener": False})["nameListener"] == "false"
    saved = rc.write_settings(robot, {"briefing": True, "householdOnly": "none",
                                      "newsFeeds": "https://example.org/a.xml\nhttps://example.org/b.xml"})
    assert saved["briefing"] is True and saved["followUps"] is False
    env = (tmp_path / rc.INSTANCE / ".env").read_text()
    assert 'REACHY_MINI_HOUSEHOLD_ONLY="none"' in env
    assert 'REACHY_MINI_NEWS_FEEDS="https://example.org/a.xml https://example.org/b.xml"' in env
    assert rc.clean_settings({"householdOnly": "timers,calendar"})["householdOnly"] == "calendar,timers"
    for bad in ({"householdOnly": "doors"}, {"newsFeeds": "example.org"}, {"newsFeeds": "file:///etc/passwd"}):
        with pytest.raises(daemon_swap.SwapError):
            rc.clean_settings(bad)


@posix_only
def test_global_prompt_is_kept_whole_on_the_robot(robot, tmp_path):
    file = tmp_path / rc.GLOBAL_PROMPT_FILE
    assert rc.put_global_prompt(robot, "") is False and not file.exists()
    text = 'Always use "short" sentences.\nNo lists: été.'
    assert rc.put_global_prompt(robot, f"  {text}\n".replace("\n", "\r\n")) is True
    assert file.read_text(encoding="utf-8") == text + "\n"
    assert rc.put_global_prompt(robot, text) is False
    assert rc.put_global_prompt(robot, "") is True and not file.exists()


@posix_only
def test_calendar_links_are_private_on_the_robot(robot, tmp_path):
    link = rc.clean_calendar("  My   family ", "webcal://calendar.example.org/secret/basic.ics")
    assert link == {"name": "My family", "url": "https://calendar.example.org/secret/basic.ics"}
    assert rc.put_calendars(robot, []) is False
    assert rc.put_calendars(robot, [link]) is True and rc.put_calendars(robot, [link]) is False
    file = tmp_path / rc.CALENDAR_FILE
    assert json.loads(file.read_text()) == {"links": [link]} and file.stat().st_mode & 0o777 == 0o600
    assert rc.put_calendars(robot, []) is True and not file.exists()
    for bad in ("", "calendar.example.org/x.ics", "file:///etc/passwd", "https://example.org", "https://a b/c"):
        with pytest.raises(daemon_swap.SwapError):
            rc.clean_calendar("", bad)
