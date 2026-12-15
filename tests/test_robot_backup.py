"""Full backup to this computer: made, verified, restored, against a fake robot
whose file system is a temporary folder (commands run locally, without sudo)."""

from __future__ import annotations

import gzip
import json
import os
import shutil
import subprocess
import sys

import pytest

from reachy_studio import daemon_swap, robot_backup as rb

HOME = "/home/pollen"
# The fake robot runs the robot's commands (GNU tar, stat, sha256sum) on this
# machine; a real Reachy Mini is always Linux.
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the robot's commands are Linux commands")


class LocalRobot(daemon_swap.Robot):
    """A Robot that runs its commands on this machine (no SSH)."""

    def __init__(self) -> None:  # noqa: D401 - no SSH connection
        self.host = "fake-robot"
        self.user = "pollen"
        self.password = "root"
        self._home = HOME
        self.commands: list[str] = []

    def close(self) -> None:
        pass

    def run(self, cmd, *, timeout=120, check=True, stream=False):
        self.commands.append(cmd)
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        out = p.stdout + p.stderr
        if check and p.returncode != 0:
            raise daemon_swap.SwapError(f"failed: {cmd}\n{out}")
        return p.returncode, out

    def exec_stream(self, cmd, out, *, stdin_text=None, timeout=3600, on_bytes=None):
        self.commands.append(cmd)
        p = subprocess.run(["bash", "-c", cmd], input=(stdin_text or "").encode(),
                           capture_output=True, timeout=timeout)
        out.write(p.stdout)
        if on_bytes:
            on_bytes(len(p.stdout))
        return p.returncode, p.stderr.decode()

    def upload(self, local, remote, on_bytes=None):
        shutil.copyfile(local, remote)

    def download(self, remote, offset, write, *, stall_after=60):
        with open(remote, "rb") as f:
            f.seek(offset)
            while chunk := f.read(4096):
                write(chunk)

    def reconnect(self):
        self.reconnects = getattr(self, "reconnects", 0) + 1

    def installed(self, venv=daemon_swap.DAEMON_VENV):
        return daemon_swap.Installed("1.16.0", "pypi")

    def has_apps_venv(self):
        return False

    def free_kb(self, path):
        return 10_000_000


@pytest.fixture()
def robot(tmp_path, monkeypatch):
    root = tmp_path / "robot"
    files = {
        "venvs/mini_daemon/bin/python": "daemon",
        "venvs/mini_daemon/lib/reachy_mini/__init__.py": "v = '1.16.0'\n",
        "venvs/apps_venv/lib/app.py": "app\n",
        "home/pollen/.config/reachy_mini/access_token": "secret-token\n",
        "home/pollen/.config/reachy_mini/conversation_app/.env": "NAME=Reachy\n",
        "home/pollen/.cache/big.bin": "x" * 1000,
        "home/pollen/daemon-swap/backup-1/info.json": "{}",
        "etc/NetworkManager/system-connections/Home.nmconnection": "psk=wifi-password\n",
        "etc/hostname": "reachy-mini\n",
    }
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    os.chmod(root / "etc/NetworkManager/system-connections/Home.nmconnection", 0o600)
    monkeypatch.setattr(rb, "ROOT", str(root))
    monkeypatch.setattr(rb, "SUDO", "")
    monkeypatch.setattr(rb, "TAR_FLAGS", "--numeric-owner")
    monkeypatch.setattr(daemon_swap, "LOG_HOOK", lambda line: None)
    return LocalRobot(), root


def test_backup_is_made_verified_and_listed(robot, tmp_path):
    r, _root = robot
    store = tmp_path / "pc"
    lines: list[str] = []
    b = rb.make_backup(r, store, "robot-1", "Reachy", progress=lines.append)
    assert b.verified
    m = json.loads((b.folder / rb.MANIFEST).read_text())
    assert m["verified"] and m["archive"]["sha256"] == rb.sha256_file(b.folder / rb.ARCHIVE)
    with gzip.open(b.folder / rb.FILES, "rt") as f:
        names = {x["path"] for x in json.load(f)}
    assert "etc/NetworkManager/system-connections/Home.nmconnection" in names  # root-only file
    assert "home/pollen/.config/reachy_mini/access_token" in names
    assert not any(n.startswith("home/pollen/.cache") for n in names)  # caches left out
    assert not any(n.startswith("home/pollen/daemon-swap") for n in names)
    assert [x.name for x in rb.list_local(store, "robot-1")] == [b.name]
    assert rb.has_verified(store, "robot-1") and not rb.has_verified(store, "other")
    assert any("verified" in line for line in lines)
    # Studio's working file on the robot is cleaned up.
    assert not (_root / "home/pollen" / rb.WORK).exists()


def test_damaged_copy_is_not_kept(robot, tmp_path, monkeypatch):
    r, _ = robot
    real = r.download

    def flip(remote, offset, write, **kw):
        buf = bytearray()
        real(remote, offset, buf.extend, **kw)
        buf[len(buf) // 2] ^= 0xFF
        write(bytes(buf))

    monkeypatch.setattr(r, "download", flip)
    with pytest.raises(daemon_swap.SwapError, match="doesn't match"):
        rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy")
    assert not rb.list_local(tmp_path / "pc", "robot-1")


def test_dropped_copy_carries_on_where_it_stopped(robot, tmp_path, monkeypatch):
    r, _ = robot
    monkeypatch.setattr(rb.time, "sleep", lambda s: None)
    real = r.download
    calls = []

    def flaky(remote, offset, write, **kw):
        calls.append(offset)
        if len(calls) <= 2:  # two drops, each after some bytes got through
            data = bytearray()
            real(remote, offset, data.extend, **kw)
            write(bytes(data[:100]))
            raise ConnectionError("Socket is closed")
        real(remote, offset, write, **kw)

    monkeypatch.setattr(r, "download", flaky)
    lines: list[str] = []
    b = rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy", progress=lines.append)
    assert b.verified and calls == [0, 100, 200] and r.reconnects == 2
    assert sum("connection dropped" in line for line in lines) == 2


def test_copy_gives_up_after_repeated_drops(robot, tmp_path, monkeypatch):
    r, _ = robot
    monkeypatch.setattr(rb.time, "sleep", lambda s: None)

    def dead(remote, offset, write, **kw):
        raise ConnectionError("timed out")

    monkeypatch.setattr(r, "download", dead)
    with pytest.raises(daemon_swap.SwapError, match="kept dropping"):
        rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy")
    assert not rb.list_local(tmp_path / "pc", "robot-1")


def test_restore_puts_everything_back(robot, tmp_path):
    r, root = robot
    store = tmp_path / "pc"
    b = rb.make_backup(r, store, "robot-1", "Reachy")
    # Change the robot: new daemon file, a stray file, edited settings and Wi-Fi.
    (root / "venvs/mini_daemon/lib/reachy_mini/__init__.py").write_text("v = 'fork'\n")
    (root / "venvs/mini_daemon/lib/stray.py").write_text("left over\n")
    (root / "home/pollen/.config/reachy_mini/access_token").write_text("other\n")
    (root / "etc/NetworkManager/system-connections/Home.nmconnection").write_text("psk=changed\n")
    rb.restore(r, b)
    assert (root / "venvs/mini_daemon/lib/reachy_mini/__init__.py").read_text() == "v = '1.16.0'\n"
    assert not (root / "venvs/mini_daemon/lib/stray.py").exists()  # environments swapped whole
    assert not (root / "venvs/mini_daemon.pre-restore").exists()
    assert (root / "home/pollen/.config/reachy_mini/access_token").read_text() == "secret-token\n"
    assert "wifi-password" in (root / "etc/NetworkManager/system-connections/Home.nmconnection").read_text()
    assert any("systemctl start" in c for c in r.commands)


def test_restore_refuses_a_changed_backup(robot, tmp_path):
    r, _ = robot
    b = rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy")
    with open(b.folder / rb.ARCHIVE, "ab") as f:
        f.write(b"tampered")
    with pytest.raises(daemon_swap.SwapError, match="fingerprint"):
        rb.restore(r, b)


def test_failed_unpack_puts_environments_back(robot, tmp_path, monkeypatch):
    r, root = robot
    b = rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy")
    (root / "venvs/mini_daemon/lib/marker.py").write_text("current\n")
    real = r.exec_stream

    def fail_unpack(cmd, out, **kw):
        if "-xzpf" in cmd:
            return 2, "tar: boom"
        return real(cmd, out, **kw)

    monkeypatch.setattr(r, "exec_stream", fail_unpack)
    with pytest.raises(daemon_swap.SwapError, match="Unpacking"):
        rb.restore(r, b)
    assert (root / "venvs/mini_daemon/lib/marker.py").read_text() == "current\n"
    assert not (root / "venvs/mini_daemon.pre-restore").exists()


def test_delete_local(robot, tmp_path):
    r, _ = robot
    b = rb.make_backup(r, tmp_path / "pc", "robot-1", "Reachy")
    rb.delete_local(tmp_path / "pc", "robot-1", b.name)
    assert not rb.has_verified(tmp_path / "pc", "robot-1")


def test_preflight_flags_wifi_power_saving(robot, tmp_path, monkeypatch):
    from reachy_studio import robot_wifi

    robot = robot[0]
    names = lambda: [c["name"] for c in rb.preflight(robot, tmp_path / "bk")]  # noqa: E731
    # Not on Wi-Fi (the fake robot has no NetworkManager): no Wi-Fi check at all.
    assert not any("Wi-Fi power saving" in n for n in names())
    st = {"network": "Home", "powerSave": True}
    monkeypatch.setattr(robot_wifi, "status", lambda _r: st)
    checks = rb.preflight(robot, tmp_path / "bk")
    wifi = next(c for c in checks if c["name"] == "Wi-Fi power saving is off")
    assert not wifi["ok"] and wifi["fix"] == "wifi-powersave-off"
    st["powerSave"] = False
    checks = rb.preflight(robot, tmp_path / "bk")
    wifi = next(c for c in checks if c["name"] == "Wi-Fi power saving is off")
    assert wifi["ok"] and "fix" not in wifi
