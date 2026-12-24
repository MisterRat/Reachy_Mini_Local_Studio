"""Signing in to the robot: its identity is checked before the password is sent; changing the password."""

import os
import socket
import subprocess
import sys
import threading

import paramiko
import pytest

from reachy_studio import daemon_swap as swap

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="runs the robot's shell scripts")


class FakeRobot(paramiko.ServerInterface):
    """An SSH server like the robot's: one user, a password sudo and chpasswd share, commands run by bash."""

    def __init__(self, tmp_path):
        self.passfile = tmp_path / "password"
        self.passfile.write_text("root")
        self.key = paramiko.ECDSAKey.generate()
        self.tried = []
        self.refuse_new = False
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        self.nopasswd = tmp_path / "nopasswd"
        (bin_ / "sudo").write_text(f'''#!/bin/bash
[ "$1 $2" = "-S -p" ] && shift 3
if [ ! -e "{self.nopasswd}" ]; then
  IFS= read -r p; [ "$p" = "$(cat "{self.passfile}")" ] || {{ echo "Sorry, try again." >&2; exit 1; }}
fi
exec "$@"
''')
        (bin_ / "chpasswd").write_text(f'''#!/bin/bash
IFS= read -r l; IFS= read -r extra && exit 9
[ "${{l%%:*}}" = pollen ] || exit 8
printf %s "${{l#*:}}" > "{self.passfile}"
''')
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.path = f"{bin_}:{os.environ['PATH']}"
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                t = paramiko.Transport(conn)
            except OSError:
                continue
            t.add_server_key(self.key)
            try:
                t.start_server(server=self)
            except (paramiko.SSHException, EOFError, OSError):
                pass

    def check_auth_password(self, username, password):
        self.tried.append(password)
        good = password == self.passfile.read_text() and not (self.refuse_new and password != "root")
        return paramiko.AUTH_SUCCESSFUL if good and username == "pollen" else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        def go():
            data = b""
            while chunk := channel.recv(4096):
                data += chunk
            cmd = command.decode().replace("bash -lc", "bash -c", 1)
            p = subprocess.run(["bash", "-c", cmd], input=data, capture_output=True,
                               env={**os.environ, "PATH": self.path})
            channel.sendall(p.stdout)
            channel.sendall_stderr(p.stderr)
            channel.send_exit_status(p.returncode)
            channel.close()
        threading.Thread(target=go, daemon=True).start()
        return True


@pytest.fixture
def ssh(tmp_path, monkeypatch):
    monkeypatch.setattr(swap, "not_ssh_robot_reason", lambda host, token=None: None)
    monkeypatch.setattr(swap, "LOG_PATH", tmp_path / "jobs.log")
    server = FakeRobot(tmp_path)
    yield server
    server.sock.close()


def connect(ssh, password="root", host_key=""):
    return swap.Robot("127.0.0.1", "pollen", password, ssh.port, host_key=host_key)


def test_identity_is_remembered_and_another_machine_gets_no_password(ssh):
    robot = connect(ssh)
    known = robot.host_key
    robot.close()
    assert known.startswith("ecdsa-")
    connect(ssh, host_key=known).close()

    ssh.tried.clear()
    ssh.key = paramiko.ECDSAKey.generate()  # same kind of key, another machine
    with pytest.raises(swap.IdentityChanged, match="Trust this robot again"):
        connect(ssh, "secret-one", known)
    ssh.key = paramiko.RSAKey.generate(2048)  # another kind of key
    with pytest.raises(swap.IdentityChanged):
        connect(ssh, "secret-one", known)
    assert ssh.tried == []


@pytest.mark.parametrize("nopasswd", [False, True])
def test_change_password(ssh, tmp_path, nopasswd):
    if nopasswd:
        ssh.nopasswd.touch()
    robot = connect(ssh)
    new = "it's: a $new \"one\""
    swap.change_password(robot, new)
    assert ssh.passfile.read_text() == new and robot.password == new
    robot.close()
    connect(ssh, new).close()
    assert new not in (tmp_path / "jobs.log").read_text()


def test_password_that_does_not_work_is_undone(ssh):
    robot = connect(ssh)
    ssh.refuse_new = True
    with pytest.raises(swap.SwapError, match="old password is back"):
        swap.change_password(robot, "a-good-password")
    robot.close()
    assert ssh.passfile.read_text() == "root"


@pytest.mark.parametrize("bad", ["short", "with\nnewline", " spaces around ", "pässword-long", "x" * 129])
def test_unusable_passwords_are_refused(bad):
    with pytest.raises(swap.SwapError):
        swap.check_new_password(bad)


def test_studio_uses_and_saves_the_password_that_worked(local, config, monkeypatch):
    entry = config.settings.robots[0]
    used = []

    class Robot:
        host_key = "ssh-ed25519 AAAA"

        def __init__(self, host, user, password, port=22, token=None, host_key=""):
            used.append((password, host_key))
            if password == "wrong":
                raise swap.SwapError("refused")

        def close(self):
            pass
    monkeypatch.setattr(swap, "Robot", Robot)
    from reachy_studio import robot_wifi
    monkeypatch.setattr(robot_wifi, "status", lambda r: {})
    monkeypatch.setattr(robot_wifi, "networks", lambda r, rescan=False: [])

    def ask(**body):
        return local.post(f"/api/robots/{entry.id}/wifi", json=body)

    def robot():
        return local.get("/api/robots").json()["robots"][0]
    ask()
    assert used[-1] == ("root", "") and robot()["sshDefault"] and robot()["sshKnown"] and not robot()["sshSaved"]
    ask(sshPassword="wrong")
    assert not robot()["sshSaved"]
    ask(sshPassword="my-own-one")
    ask()
    assert used[-1] == ("my-own-one", "ssh-ed25519 AAAA")
    assert robot()["sshSaved"] and not robot()["sshDefault"]
    assert "my-own-one" not in (config.folder / "settings.json").read_text()
    local.post(f"/api/robots/{entry.id}/trust-again")
    assert not robot()["sshKnown"] and not robot()["sshSaved"]
