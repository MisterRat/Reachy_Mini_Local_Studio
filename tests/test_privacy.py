"""Logs are kept 24 hours; everything kept is listed and can be deleted."""

import os
import time
from datetime import datetime, timedelta

import pytest

from reachy_studio import privacy


def test_studio_logs_older_than_a_day_are_deleted(tmp_path):
    """Old hourly files go; robot-job log lines older than 24 h (or undated) go, the rest stays."""
    old = tmp_path / "app.log.2026-12-01_10"
    old.write_text("old\n")
    two_days = time.time() - 48 * 3600
    os.utime(old, (two_days, two_days))
    recent = tmp_path / "app.log.2026-12-21_10"
    recent.write_text("recent\n")
    now = datetime.now()
    (tmp_path / "daemon-swap.log").write_text(
        f"{now - timedelta(hours=30):%Y-%m-%d %H:%M:%S}  stale\n"
        "10:00:00  undated, from an older Studio\n"
        f"{now - timedelta(hours=1):%Y-%m-%d %H:%M:%S}  fresh\n")
    privacy.prune_local_logs(tmp_path)
    assert not old.exists() and recent.exists()
    assert (tmp_path / "daemon-swap.log").read_text().splitlines()[-1].endswith("fresh")
    assert len((tmp_path / "daemon-swap.log").read_text().splitlines()) == 1


def test_whats_kept_lists_and_deletes(tmp_path):
    """Backups (people included, marked personal), logs and downloads are listed; deleting removes them."""
    (tmp_path / "settings.json").write_text("{}")
    (tmp_path / "app.log").write_text("x\n")
    conv = tmp_path / "backups" / "robot1" / "conversation-app"
    conv.mkdir(parents=True)
    (conv / "2026-12-18_105514_1.3.1.tar.gz").write_bytes(b"x" * 10)
    (conv / "2026-12-18_105514_1.3.1.json").write_text("{}")
    soft = tmp_path / "backups" / "robot1" / "2026-12-18_104511"
    soft.mkdir()
    (soft / "venv.tar").write_bytes(b"y" * 5)
    items = {i["id"]: i for i in privacy.local_inventory(tmp_path)}
    conv_id = "convbackup:robot1/2026-12-18_105514_1.3.1.tar.gz"
    assert items[conv_id]["personal"] and "People Reachy knows" in items[conv_id]["what"]
    assert items["backup:robot1/2026-12-18_104511"]["bytes"] == 5
    assert not items["settings"]["deletable"] and items["logs"]["kept"] == "24 hours"

    privacy.delete_local(tmp_path, conv_id)
    privacy.delete_local(tmp_path, "backup:robot1/2026-12-18_104511")
    privacy.delete_local(tmp_path, "logs")
    assert not list(conv.iterdir()) and not soft.exists() and (tmp_path / "app.log").read_text() == ""
    with pytest.raises(ValueError):
        privacy.delete_local(tmp_path, "backup:../../etc")
    with pytest.raises(ValueError):
        privacy.delete_local(tmp_path, "settings")


def test_reading_a_log_filters(tmp_path):
    """The log view shows the newest lines, optionally only those with a word in them."""
    (tmp_path / "app.log").write_text("a hello\nb world\nc hello\n")
    assert privacy.read_local_log(tmp_path, "studio", grep="HELLO") == ["a hello", "c hello"]
    assert privacy.read_local_log(tmp_path, "studio", limit=1) == ["c hello"]


class FakeRobot:
    password = "pw"

    def __init__(self):
        self.ran = []
        self.stdin = []

    def exec_stream(self, cmd, out, *, stdin_text=None, timeout=0):
        self.ran.append(cmd)
        self.stdin.append(stdin_text)
        return 0, ""

    def run(self, cmd, **_kw):
        self.ran.append(cmd)
        return 0, ""


def test_the_robot_log_limit_sends_the_password_on_stdin_only():
    """Root is needed for the system log: the password goes on stdin, never into the command (or a log)."""
    robot = FakeRobot()
    privacy.limit_robot_log(robot)
    assert "pw" not in robot.ran[0] and robot.stdin[0] == "pw\n"
    assert "MaxRetentionSec=24h" in robot.ran[0] and "--vacuum-time=24h" in robot.ran[0]
    with pytest.raises(ValueError):
        privacy.delete_robot_item(robot, "people")  # people are managed one by one, not here


def test_timers_and_lists_are_listed_and_deleted_by_the_robot_software():
    """They share a file the robot software holds in memory: deleting the file would bring them back."""
    commands = []

    class Robot:
        answer = "200"

        def run(self, cmd, **_):
            commands.append(cmd)
            if cmd.startswith("cd ~ && for p"):
                return 0, f"120\t{privacy.AGENDA}\n"
            if "agenda.json" in cmd:
                return 0, "0 3\n"
            return 0, self.answer if "curl" in cmd else ""

    robot = Robot()
    items = privacy.robot_inventory(robot)["items"]
    assert [i["id"] for i in items] == ["lists"] and items[0]["deletable"]
    privacy.delete_robot_item(robot, "lists")
    assert commands[-1].endswith("-X DELETE http://127.0.0.1:8000/api/agenda/lists")
    robot.answer = "000"
    with pytest.raises(RuntimeError):
        privacy.delete_robot_item(robot, "timers")


def test_only_what_is_listed_can_be_deleted(tmp_path):
    keep = tmp_path / "settings.json"
    keep.write_text("{}")
    (tmp_path / "backups" / "r1" / "b1").mkdir(parents=True)
    for bad in ("backup:../settings.json", "backup:r1", "backup:r1/..", "backup:r1/conversation-app", "backup:/r1",
                "convbackup:../settings.json", "convbackup:r1/x.json", "backup:..\\settings.json", "backup:r1/b1/x"):
        with pytest.raises(ValueError):
            privacy.delete_local(tmp_path, bad)
    assert keep.exists() and (tmp_path / "backups" / "r1" / "b1").is_dir()
    privacy.delete_local(tmp_path, "backup:r1/b1")
    assert not (tmp_path / "backups" / "r1" / "b1").exists()


def test_a_log_gone_wild_does_not_fill_the_disk(tmp_path, monkeypatch):
    import logging
    monkeypatch.setattr(privacy, "LOG_MAX_BYTES", 2000)
    handler = privacy.studio_log_handler(tmp_path)
    try:
        for _ in range(5000):
            handler.emit(logging.LogRecord("x", logging.INFO, "", 0, "again and again", None, None))
        text = (tmp_path / "app.log").read_text()
        assert len(text) < 2200 and text.count("log is full") == 1
        # The next hour's file starts empty, and logs again.
        handler.rolloverAt = int(time.time()) - 1
        handler.emit(logging.LogRecord("x", logging.INFO, "", 0, "a new hour", None, None))
        assert "a new hour" in (tmp_path / "app.log").read_text()
    finally:
        handler.close()


def test_the_robot_log_is_limited_once_and_again_when_the_limit_changes():
    class R(FakeRobot):
        conf = ""

        def run(self, cmd, **_kw):
            return 0, self.conf

    robot = R()
    assert privacy.ensure_robot_log_limit(robot) and "RuntimeMaxUse=32M" in robot.ran[0]
    robot.conf = privacy.JOURNALD_TEXT
    assert not privacy.ensure_robot_log_limit(robot) and len(robot.ran) == 1
    robot.conf = "[Journal]\nMaxRetentionSec=24h\n"  # an earlier Studio's
    assert privacy.ensure_robot_log_limit(robot)
