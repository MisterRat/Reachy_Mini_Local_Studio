"""Reachy Mini daemon swap: switch a Reachy Mini Wireless between Pollen's
official daemon and the local-first fork, safely.

Every change follows the same steps:

1. Check: connect over SSH, confirm this is a Reachy Mini Wireless, check
   free space and (for installs) internet access on the robot.
2. Back up: copy the whole daemon environment (/venvs/mini_daemon) on the
   robot, plus a record of what was installed.
3. Install: the fork from GitHub, or Pollen's official release from PyPI.
4. Restart the daemon and verify it answers and runs the expected version.
5. If anything fails after the backup, restore the backup, restart, and
   verify again: the robot ends up exactly as it was.

The robot's factory recovery partition (/restore) is never touched.

Used by Reachy Mini Local Studio (Robots tab); also a command line:
``python -m reachy_studio.daemon_swap --help``.
"""

from __future__ import annotations

import argparse
import getpass
import hmac
import json
import os
import re
import secrets
import shlex
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import paramiko

from reachy_studio.fork_version import FORK_REF as _FORK_VERSION

__version__ = "1.0.0"

FORK_REPO = os.environ.get("REACHY_SWAP_FORK_REPO", "https://github.com/MisterRat/reachy_mini.git")
# The fork version this Studio was built and tested with (see fork_version.py).
FORK_REF = os.environ.get("REACHY_SWAP_FORK_REF") or _FORK_VERSION
DAEMON_VENV = "/venvs/mini_daemon"
APPS_VENV = "/venvs/apps_venv"
SERVICE = "reachy-mini-daemon"
EXTRAS = "wireless-version"
BACKUP_ROOT = "~/daemon-swap"
#: Earlier versions kept on the robot, to go back to (about 450 MB each, on a 14 GB card).
#: The full backups are on the computer.
KEEP_ON_ROBOT = 2
API_PORT = 8000
# A Pi 4 takes a while to bring the daemon (and its media pipeline) back up.
START_TIMEOUT_S = int(os.environ.get("REACHY_SWAP_START_TIMEOUT", "240"))
# Extra pip/uv arguments, for testing against a local package index.
EXTRA_INSTALL_ARGS = shlex.split(os.environ.get("REACHY_SWAP_INSTALL_ARGS", ""))
# Shell prefix that makes uv and the venv tools available, as the daemon's
# own launcher does.
ENV_PREFIX = "export PATH=$PATH:/opt/uv:$HOME/.local/bin; "

def _default_log() -> Path:
    from reachy_studio.config import data_dir  # the app's settings folder

    return data_dir() / "daemon-swap.log"


LOG_PATH = Path(os.environ.get("REACHY_SWAP_LOG") or _default_log())
# Where the fork's daemon reads its access token (relative to the robot user's home).
TOKEN_PATH = ".config/reachy_mini/access_token"
RELAY_PATH = ".config/reachy_mini/relay.json"
# Optional callback receiving every user-visible log line (the GUI uses it).
# Kept per thread: a robot job's log shows only that job's lines, not those of other requests.
_log_hook = threading.local()


def set_log_hook(hook: Callable[[str], None] | None) -> None:
    """Send this thread's user-visible log lines to *hook* (None: print them again)."""
    _log_hook.to = hook


class SwapError(Exception):
    """A step failed; the message is meant for the user."""


class IdentityChanged(SwapError):
    """The robot at this address isn't the one Studio knows (its SSH key is another one)."""


IDENTITY_MESSAGE = (
    "This doesn't look like the same robot: its identity (SSH key) is not the one Studio saw before, so "
    "Studio did not sign in. If you reset, reflashed or replaced the robot, that is expected: press "
    "\"Trust this robot again\" (Robots, Sign-in to the robot). If not, something else on your network may "
    "be using the robot's address.")


def log(msg: str, *, quiet: bool = False) -> None:
    now = datetime.now()
    line = f"{now:%H:%M:%S}  {msg}"
    if not quiet:
        hook = getattr(_log_hook, "to", None)
        if hook is not None:
            hook(line)
        else:
            print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{now:%Y-%m-%d} {line}\n")  # dated: lines older than 24 hours are deleted
    except OSError:
        pass


# ---------------------------------------------------------------- robot access


@dataclass
class Installed:
    version: str
    source: str  # pypi | git | editable
    git_ref: str | None = None
    git_url: str | None = None

    @property
    def is_fork(self) -> bool:
        return self.source == "git" and "pollen-robotics" not in (self.git_url or "")

    def describe(self) -> str:
        if self.source == "git":
            origin = self.git_url or "git"
            who = "local-first fork" if self.is_fork else "Pollen (git)"
            return f"{who} {self.version} from {origin} @ {self.git_ref}"
        if self.source == "editable":
            return f"developer install {self.version} (editable)"
        return f"Pollen official {self.version} (PyPI)"


_PROBE = (
    "import json; from importlib.metadata import distribution, version; "
    "d = distribution('reachy_mini'); r = {'version': version('reachy_mini'), 'source': 'pypi'}; "
    "t = d.read_text('direct_url.json'); u = json.loads(t) if t else None; "
    "r.update({'source': 'editable'} if u and u.get('dir_info', {}).get('editable') else {}); "
    "r.update({'source': 'git', 'git_ref': u.get('vcs_info', {}).get('requested_revision'), "
    "'git_url': u.get('url')} if u and 'vcs_info' in u else {}); "
    "print(json.dumps(r))"
)


SIMULATOR_MESSAGE = (
    "This is the Reachy Mini simulator, not a robot. The Robot software buttons change the "
    "software on a real Reachy Mini Wireless over SSH, and the simulator has nothing to change. "
    "Everything else in Studio works with the simulator.")
LITE_MESSAGE = (
    "This is a Reachy Mini Lite. Its robot software runs on the computer it is plugged into, "
    "not on the robot, so there is nothing to change over SSH. The Robot software buttons are "
    "for the Reachy Mini Wireless.")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def not_ssh_robot_reason(host: str, port: int = API_PORT, token: str | None = None) -> str | None:
    """Why `host` can't be changed over SSH (simulator or Lite), or None if it might be.

    Asks the daemon's own status first, so the user gets a clear answer instead of
    an SSH error. Unknown or unreachable status: None (let SSH try)."""
    status = http_json(f"http://{host}:{port}/api/daemon/status", timeout=4, token=token)
    if not status:
        return None
    if status.get("simulation_enabled") or status.get("mockup_sim_enabled"):
        return SIMULATOR_MESSAGE
    if status.get("wireless_version") is False:
        return LITE_MESSAGE
    return None


class _KnownRobot(paramiko.MissingHostKeyPolicy):
    """First connection: accept the robot's key (Studio then remembers it). Later: only that key."""

    def __init__(self, known: bool) -> None:
        self.known = known

    def missing_host_key(self, client: paramiko.SSHClient, hostname: str, key: paramiko.PKey) -> None:
        if self.known:
            raise IdentityChanged(IDENTITY_MESSAGE)


def _key_text(key: paramiko.PKey) -> str:
    return f"{key.get_name()} {key.get_base64()}"


def same_identity(host: str, host_key: str, port: int = 22, timeout: float = 3.0) -> bool | None:
    """Whether the device at *host* has this SSH identity ("type base64"); None: it couldn't be asked.

    Only the start of an SSH connection: it proves it holds the key, and nothing is sent to sign in.
    """
    kind = host_key.split(" ", 1)[0]
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            transport = paramiko.Transport(sock)
            try:
                options = transport.get_security_options()
                wanted = [k for k in options.key_types if k == kind or (kind == "ssh-rsa" and k.startswith("rsa-"))]
                if wanted:
                    options.key_types = wanted
                transport.start_client(timeout=timeout * 2)
                return hmac.compare_digest(_key_text(transport.get_remote_server_key()), host_key)
            except paramiko.ssh_exception.IncompatiblePeer:
                return False  # it has no key of that kind
            finally:
                transport.close()
    except (OSError, EOFError, paramiko.SSHException):
        return None


class Robot:
    def __init__(self, host: str, user: str, password: str, port: int = 22,
                 token: str | None = None, host_key: str = "") -> None:
        """*host_key*: the key Studio saw the first time ("type base64"); "" = never seen."""
        self.host = host
        self.user = user
        # Kept for `sudo -S` (backups read root-only files such as saved Wi-Fi networks).
        self.password = password
        # With a known identity the token waits until that has been checked (it is a real robot anyway).
        reason = not_ssh_robot_reason(host, token=None if host_key else token)
        if reason:
            raise SwapError(reason)
        self.port = port
        self.host_key = host_key
        self._ssh = self._connect()

    def _connect(self) -> paramiko.SSHClient:
        host, port, user, password = self.host, self.port, self.user, self.password
        ssh = paramiko.SSHClient()
        # The key is checked before the password is sent. Studio remembers it per robot, not
        # per address: a robot may get a new address, and reflashing it changes its key.
        if self.host_key:
            line = f"{host if port == 22 else f'[{host}]:{port}'} {self.host_key}"
            entry = paramiko.hostkeys.HostKeyEntry.from_line(line)
            if entry is not None and entry.key is not None:
                ssh.get_host_keys().add(entry.hostnames[0], entry.key.get_name(), entry.key)
        ssh.set_missing_host_key_policy(_KnownRobot(bool(self.host_key)))
        try:
            ssh.connect(host, port=port, username=user, password=password, timeout=15,
                        allow_agent=False, look_for_keys=False, banner_timeout=30, auth_timeout=30)
            # A quiet connection (the robot packing a backup) must not be dropped by a
            # router or the robot; keepalives also reveal a dead link within a minute.
            transport = ssh.get_transport()
            transport.set_keepalive(15)
            self.host_key = _key_text(transport.get_remote_server_key())
            return ssh
        except (IdentityChanged, paramiko.BadHostKeyException) as e:
            ssh.close()
            raise IdentityChanged(IDENTITY_MESSAGE) from e
        except paramiko.AuthenticationException as e:
            raise SwapError(f"SSH login to {user}@{host} was refused (wrong password?). If the password was "
                            "changed on another computer, type it under Robots, Sign-in to the robot.") from e
        except (OSError, paramiko.SSHException) as e:
            if host.lower() in _LOCAL_HOSTS:
                raise SwapError(f"Nothing answers SSH on {host} (this computer). If this is the "
                                "Reachy Mini simulator, the Robot software buttons don't apply: "
                                "they are for a real Reachy Mini Wireless.") from e
            raise SwapError(f"Cannot reach {host} over SSH (port {port}). Check that this is a "
                            f"Reachy Mini Wireless and that it is switched on and on your "
                            f"network. Details: {e}") from e

    def close(self) -> None:
        self._ssh.close()

    def reconnect(self) -> None:
        """Open a fresh SSH connection (after the old one dropped)."""
        try:
            self._ssh.close()
        except Exception:  # noqa: BLE001 - it is already broken
            pass
        self._ssh = self._connect()

    def download(self, remote: str, offset: int, write, *, stall_after: float = 60) -> None:
        """Copy the robot's file *remote* from byte *offset* on, calling write(chunk).

        SFTP with many requests in flight: several MB/s on Wi-Fi, little CPU. A link
        that delivers nothing for *stall_after* seconds raises ConnectionError, so
        the caller can reconnect and carry on from where it stopped.
        """
        try:
            with self._ssh.open_sftp() as sftp:
                sftp.get_channel().settimeout(stall_after)
                size = sftp.stat(remote).st_size
                with sftp.open(remote, "rb") as f:
                    f.seek(offset)
                    f.prefetch(size - offset, max_concurrent_requests=64)
                    while chunk := f.read(1 << 20):
                        write(chunk)
        except (OSError, EOFError, paramiko.SSHException) as e:
            raise ConnectionError(str(e) or type(e).__name__) from e

    def run(self, cmd: str, *, timeout: float = 120, check: bool = True,
            stream: bool = False) -> tuple[int, str]:
        """Run a shell command on the robot; returns (exit code, combined output)."""
        log(f"$ {cmd}", quiet=True)
        _stdin, stdout, _stderr = self._ssh.exec_command(
            f"bash -lc {shlex.quote(ENV_PREFIX + cmd)} 2>&1", timeout=timeout)
        chunks: list[str] = []
        try:
            for line in iter(stdout.readline, ""):
                chunks.append(line)
                log(f"  {line.rstrip()}", quiet=not stream)
        except TimeoutError as e:
            raise SwapError(f"Timed out after {timeout:.0f}s: {cmd}") from e
        code = stdout.channel.recv_exit_status()
        out = "".join(chunks)
        if check and code != 0:
            tail = "\n".join(out.strip().splitlines()[-15:])
            raise SwapError(f"Command failed on the robot (exit {code}): {cmd}\n{tail}")
        return code, out

    def exec_stream(self, cmd: str, out, *, stdin_text: str | None = None, timeout: float = 3600,
                    on_bytes=None) -> tuple[int, str]:
        """Run *cmd* (bash) and copy its stdout, as bytes, into the file object *out*.

        stderr is returned separately (as text), so a binary stream stays clean.
        *stdin_text* (e.g. the sudo password) is written first; *on_bytes(n)* is
        called with the running total. SwapError after *timeout* seconds without any output.
        """
        log(f"$ {cmd}", quiet=True)
        chan = self._ssh.get_transport().open_session(timeout=30)
        chan.settimeout(timeout)
        chan.exec_command(f"bash -lc {shlex.quote(ENV_PREFIX + cmd)}")
        if stdin_text is not None:
            chan.sendall(stdin_text.encode())
        chan.shutdown_write()
        err = bytearray()
        total = 0
        last = time.monotonic()
        try:
            while True:
                got = False
                if chan.recv_ready():
                    data = chan.recv(1 << 16)
                    if data:
                        out.write(data)
                        total += len(data)
                        if on_bytes:
                            on_bytes(total)
                        got = True
                if chan.recv_stderr_ready():
                    err += chan.recv_stderr(1 << 16)
                    got = True
                if got:
                    last = time.monotonic()
                else:
                    if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                        break
                    if time.monotonic() - last > timeout:
                        raise TimeoutError
                    time.sleep(0.02)
        except TimeoutError as e:
            chan.close()
            raise SwapError(f"Timed out after {timeout:.0f}s: {cmd}") from e
        code = chan.recv_exit_status()
        chan.close()
        return code, err.decode("utf-8", "replace")

    def upload(self, local: str, remote: str, on_bytes=None) -> None:
        """Copy a file to the robot over SFTP."""
        with self._ssh.open_sftp() as sftp:
            sftp.put(local, remote, callback=(lambda done, _total: on_bytes(done)) if on_bytes else None)

    # ------------------------------------------------------------ queries

    def check_is_reachy(self) -> None:
        code, _ = self.run(f"test -x {DAEMON_VENV}/bin/python", check=False)
        if code != 0:
            raise SwapError(f"{self.host} does not look like a Reachy Mini Wireless "
                            f"({DAEMON_VENV} not found)")
        code, _ = self.run(f"test -w {DAEMON_VENV}", check=False)
        if code != 0:
            raise SwapError(f"User {self.user} cannot write to {DAEMON_VENV}")

    def installed(self, venv: str = DAEMON_VENV) -> Installed:
        _, out = self.run(f"{venv}/bin/python -c {shlex.quote(_PROBE)}")
        data = json.loads(out.strip().splitlines()[-1])
        return Installed(data["version"], data["source"], data.get("git_ref"), data.get("git_url"))

    def home(self) -> str:
        if not hasattr(self, "_home"):
            self._home = self.run("printf %s \"$HOME\"")[1].strip()
        return self._home

    def supports_token(self) -> bool:
        """True if the installed daemon is a fork build with access-token support."""
        code, _ = self.run(f"ls {DAEMON_VENV}/lib/python3*/site-packages/reachy_mini/utils/access_token.py",
                           check=False)
        return code == 0

    def supports_relay(self) -> bool:
        """True if the installed daemon can use your own relay (fork with remote-access support)."""
        code, _ = self.run(f"ls {DAEMON_VENV}/lib/python3*/site-packages/reachy_mini/utils/relay_config.py",
                           check=False)
        return code == 0

    def read_file(self, path: str) -> str | None:
        with self._ssh.open_sftp() as sftp:
            try:
                with sftp.open(path, "r") as f:
                    return f.read().decode("utf-8")
            except OSError:
                return None

    def write_private_file(self, path: str, content: str) -> None:
        """Write *content* readable only by the robot user (never on a command line)."""
        self.run(f"mkdir -p {shlex.quote(path.rsplit('/', 1)[0])}")
        tmp = f"{path}.tmp"
        with self._ssh.open_sftp() as sftp:
            with sftp.open(tmp, "w") as f:
                f.write(content.encode("utf-8"))
            sftp.chmod(tmp, 0o600)
            sftp.posix_rename(tmp, path)

    def remove_file(self, path: str) -> None:
        self.run(f"rm -f {shlex.quote(path)}", check=False)

    def has_apps_venv(self) -> bool:
        return self.run(f"test -x {APPS_VENV}/bin/python", check=False)[0] == 0

    def free_kb(self, path: str) -> int:
        _, out = self.run(f"df -Pk {path} | tail -1 | awk '{{print $4}}'")
        return int(out.strip())

    def size_kb(self, path: str) -> int:
        _, out = self.run(f"du -sk {path} | cut -f1")
        return int(out.strip())

    def internet_ok(self, url: str) -> bool:
        probe = (f"import urllib.request as u; u.urlopen({url!r}, timeout=10); print('ok')")
        code, out = self.run(f"{DAEMON_VENV}/bin/python -c {shlex.quote(probe)}", check=False, timeout=30)
        return code == 0 and "ok" in out

    def installer(self, venv: str) -> list[str]:
        if self.run("command -v uv", check=False)[0] == 0:
            return ["uv", "pip", "install", "--python", f"{venv}/bin/python"]
        return [f"{venv}/bin/python", "-m", "pip", "install"]

    # ------------------------------------------------------------ actions

    def restart_daemon(self) -> None:
        # Exactly the command the robot's sudoers rule allows without a password.
        code, out = self.run(f"sudo -n systemctl restart {SERVICE}", check=False, timeout=90)
        if code not in (0, 143):
            raise SwapError(f"Could not restart the daemon (exit {code}): {out.strip()[-500:]}")


# ---------------------------------------------------------------- daemon checks


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_status(url: str, token: str | None = None, timeout: float = 5) -> tuple[int | None, dict | None]:
    """(HTTP status, JSON body) for a GET; (None, None) when unreachable."""
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with _NO_PROXY.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError, ValueError):
        return None, None


def http_json(url: str, timeout: float = 5, token: str | None = None) -> dict | None:
    code, body = http_status(url, token, timeout)
    return body if code == 200 else None


def wait_for_daemon(host: str, port: int = API_PORT, timeout_s: int = START_TIMEOUT_S,
                    token: str | None = None) -> dict:
    log(f"Waiting for the daemon to come back (up to {timeout_s}s)…")
    # Give systemd a moment to actually stop the old process.
    time.sleep(3)
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        status = http_json(f"http://{host}:{port}/api/daemon/status", token=token)
        state = status.get("state") if status else None
        if state == "error":
            raise SwapError(f"The daemon started but reports an error: {status.get('error')}")
        if state == "running":
            return status
        # Up but not "running" (e.g. stopped): accept once it is stable.
        if state and state == last:
            return status
        last = state
        time.sleep(3)
    raise SwapError(f"The daemon did not answer on http://{host}:{port} within {timeout_s}s")


# ---------------------------------------------------------------- the swap


@dataclass
class Backup:
    path: str
    installed: Installed


def make_backup(robot: Robot) -> Backup:
    current = robot.installed()
    size = robot.size_kb(DAEMON_VENV)
    robot.run(f"mkdir -p {BACKUP_ROOT}")
    free = robot.free_kb(BACKUP_ROOT)
    if free < size * 1.3 + 200_000 and prune_old_backups(robot):
        free = robot.free_kb(BACKUP_ROOT)
    if free < size * 1.3 + 200_000:
        raise SwapError(f"Not enough free space on the robot for a backup: need about "
                        f"{size * 1.3 // 1024 + 200:.0f} MB, have {free // 1024} MB. "
                        f"Delete old backups in {BACKUP_ROOT} and try again.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = f"{BACKUP_ROOT}/backup-{stamp}"
    log(f"Backing up the daemon environment ({size // 1024} MB) to {path} …")
    robot.run(f"mkdir -p {path} && cp -a {DAEMON_VENV} {path}/mini_daemon", timeout=1800)
    meta = json.dumps({"created": stamp, "installed": current.__dict__, "tool": __version__})
    robot.run(f"printf %s {shlex.quote(meta)} > {path}/info.json")
    robot.run(f"test -x {path}/mini_daemon/bin/python")
    log(f"Backup done: {current.describe()}")
    return Backup(path, current)


def list_backups(robot: Robot) -> list[Backup]:
    _, out = robot.run(f"ls -1d {BACKUP_ROOT}/backup-* 2>/dev/null || true")
    backups = []
    for path in sorted(out.split(), reverse=True):
        code, info = robot.run(f"cat {path}/info.json", check=False)
        if code != 0:
            continue
        try:
            inst = json.loads(info)["installed"]
            backups.append(Backup(path, Installed(**inst)))
        except (ValueError, KeyError, TypeError):
            continue
    return backups


def restore_backup(robot: Robot, backup: Backup) -> None:
    log(f"Restoring backup {backup.path} …")
    robot.run(f"test -x {backup.path}/mini_daemon/bin/python")
    parent = DAEMON_VENV.rsplit("/", 1)[0]
    new, old = f"{DAEMON_VENV}.swap-new", f"{DAEMON_VENV}.swap-old"
    if robot.run(f"test -w {parent}", check=False)[0] == 0:
        # Copy next to the live venv, then swap the directories: a failure
        # halfway never leaves a half-copied daemon in place.
        robot.run(f"rm -rf {new} {old} 2>/dev/null; cp -a {backup.path}/mini_daemon {new}", timeout=1800)
        robot.run(f"mv {DAEMON_VENV} {old} && mv {new} {DAEMON_VENV}")
        # Leftovers we can't delete (e.g. files the service created as another
        # user) don't matter: the swap itself is done.
        robot.run(f"rm -rf {old}", check=False)
    else:
        robot.run(f"find {DAEMON_VENV} -mindepth 1 -delete && cp -a {backup.path}/mini_daemon/. {DAEMON_VENV}/",
                  timeout=1800)


def install_fork(robot: Robot, repo: str, ref: str) -> None:
    pkg = f"reachy-mini[{EXTRAS}] @ git+{repo}@{ref}"
    base = robot.installer(DAEMON_VENV)
    log(f"Installing Studio's private robot software from {repo} @ {ref} …")
    step1 = shlex.join(base + [pkg, "--force-reinstall", "--no-deps", "--no-cache-dir"] + EXTRA_INSTALL_ARGS)
    # Then bring dependencies up to what the new version needs (no-op if fine).
    step2 = shlex.join(base + [pkg] + EXTRA_INSTALL_ARGS)
    robot.run(f"GIT_LFS_SKIP_SMUDGE=1 {step1} && GIT_LFS_SKIP_SMUDGE=1 {step2}", timeout=3600, stream=True)
    sync_apps_venv(robot, [f"reachy-mini @ git+{repo}@{ref}", "--force-reinstall", "--no-deps",
                           "--no-cache-dir"])


def install_pollen(robot: Robot, version: str | None) -> None:
    spec = f"reachy-mini[{EXTRAS}]" + (f"=={version}" if version else "")
    base = robot.installer(DAEMON_VENV)
    log(f"Installing Pollen's official daemon {version or '(latest release)'} from PyPI …")
    cmd = shlex.join(base + [spec, "--force-reinstall", "--no-deps", "--no-cache-dir"] + EXTRA_INSTALL_ARGS)
    cmd2 = shlex.join(base + [spec] + EXTRA_INSTALL_ARGS)
    robot.run(f"{cmd} && {cmd2}", timeout=3600, stream=True)
    sync_apps_venv(robot, ["reachy-mini" + (f"=={version}" if version else ""), "--force-reinstall",
                           "--no-deps", "--no-cache-dir"])


def sync_apps_venv(robot: Robot, args: list[str]) -> None:
    """Keep the apps' copy of the SDK on the same version (non-fatal, like Pollen's updater)."""
    if not robot.has_apps_venv():
        return
    log("Updating the apps environment to match …")
    cmd = shlex.join(robot.installer(APPS_VENV) + args + EXTRA_INSTALL_ARGS)
    code, out = robot.run(f"GIT_LFS_SKIP_SMUDGE=1 {cmd}", timeout=1800, check=False)
    if code != 0:
        log("Note: the apps environment could not be updated now; the robot re-syncs it at next boot.")


def sync_apps_to(robot: Robot, inst: Installed) -> None:
    """Point the apps' SDK at the same release as a restored daemon."""
    if inst.source == "git" and inst.git_url and inst.git_ref:
        url = inst.git_url if inst.git_url.startswith("git+") else f"git+{inst.git_url}"
        spec = f"reachy-mini @ {url}@{inst.git_ref}"
    elif inst.source == "pypi":
        spec = f"reachy-mini=={inst.version}"
    else:
        return
    sync_apps_venv(robot, [spec, "--force-reinstall", "--no-deps", "--no-cache-dir"])


def current_token(robot: Robot) -> str | None:
    content = robot.read_file(f"{robot.home()}/{TOKEN_PATH}")
    return content.strip() if content and content.strip() else None


def verify(robot: Robot, want_fork: bool, token: str | None = None) -> Installed:
    status = wait_for_daemon(robot.host, token=token)
    now = robot.installed()
    log(f"Daemon is up ({status.get('state')}), running {now.describe()}")
    if now.is_fork != want_fork:
        raise SwapError(f"The robot is running {now.describe()}, which is not what was installed")
    if token and now.is_fork and robot.supports_token():
        code, _ = http_status(f"http://{robot.host}:{API_PORT}/api/daemon/status")
        if code != 401:
            raise SwapError("The daemon is up but does not require the access token "
                            f"(a request without it got HTTP {code})")
        log("Access token is enforced: requests without it are refused.")
    return now


def generate_token() -> str:
    """256 random bits, URL-safe (43 characters)."""
    return secrets.token_urlsafe(32)


@dataclass
class Result:
    installed: Installed
    #: The robot's access token after the change (None: not used by this daemon).
    token: str | None = None
    #: True when this run created the token (show it to the user).
    new_token: bool = False
    backup_path: str | None = None


def change(robot: Robot, action: str, *, repo: str = FORK_REPO, ref: str = FORK_REF,
           version: str | None = None, backup_to_restore: Backup | None = None) -> Result:
    """Back up, apply the change, restart, verify; restore the backup on failure."""
    robot.check_is_reachy()
    before = robot.installed()
    log(f"Currently installed: {before.describe()}")

    if action in ("fork", "pollen"):
        target = repo if action == "fork" else "https://pypi.org/simple/reachy-mini/"
        if not EXTRA_INSTALL_ARGS and not robot.internet_ok(target):
            raise SwapError("The robot cannot reach the internet to download the daemon "
                            f"({target}). Check its Wi-Fi connection and try again.")

    token_path = f"{robot.home()}/{TOKEN_PATH}"
    old_token = current_token(robot)
    token, created = old_token, False
    backup = make_backup(robot)
    try:
        if action == "fork":
            install_fork(robot, repo, ref)
            want_fork = True
        elif action == "pollen":
            install_pollen(robot, version)
            want_fork = False
        elif action == "restore":
            assert backup_to_restore is not None
            restore_backup(robot, backup_to_restore)
            sync_apps_to(robot, backup_to_restore.installed)
            want_fork = backup_to_restore.installed.is_fork
        else:
            raise SwapError(f"unknown action {action}")
        # A fork daemon with token support must never start open to the network.
        if want_fork and robot.supports_token() and not token:
            token, created = generate_token(), True
            robot.write_private_file(token_path, token)
            log("Created a new access token for the robot.")
        robot.restart_daemon()
        now = verify(robot, want_fork, token)
    except (SwapError, paramiko.SSHException, OSError) as e:
        log(f"FAILED: {e}")
        log("Putting the robot back the way it was …")
        try:
            if created:
                robot.remove_file(token_path)
            restore_backup(robot, backup)
            robot.restart_daemon()
            verify(robot, backup.installed.is_fork, old_token)
            sync_apps_to(robot, backup.installed)
        except Exception as rollback_error:  # noqa: BLE001 - report everything
            raise SwapError(
                f"{e}\n\nRolling back ALSO failed: {rollback_error}\n"
                f"Your previous daemon is saved on the robot in {backup.path}/mini_daemon. "
                "The robot's factory recovery (/restore) was not touched.") from rollback_error
        raise SwapError(f"{e}\n\nNothing changed: the robot was restored to {backup.installed.describe()}.") from e
    log(f"Done. Previous daemon saved in {backup.path} (use 'Roll back' to return to it).")
    try:
        prune_old_backups(robot)
    except (SwapError, paramiko.SSHException, OSError) as e:  # the change itself worked
        log(f"Couldn't delete the older versions on the robot: {e}")
    uses_token = now.is_fork and robot.supports_token()
    return Result(now, token if uses_token else None, created and uses_token, backup.path)


def change_token(robot: Robot) -> str:
    """Give the robot a new access token (fork daemon only); restores the old one on failure."""
    robot.check_is_reachy()
    now = robot.installed()
    if not (now.is_fork and robot.supports_token()):
        raise SwapError(f"The robot runs {now.describe()}, which has no access token. "
                        "Install Studio's private robot software first.")
    token_path = f"{robot.home()}/{TOKEN_PATH}"
    old = current_token(robot)
    new = generate_token()
    log("Setting a new access token and restarting the daemon …")
    robot.write_private_file(token_path, new)
    try:
        robot.restart_daemon()
        verify(robot, True, new)
    except (SwapError, paramiko.SSHException, OSError) as e:
        log(f"FAILED: {e}")
        log("Putting the previous token back …")
        if old:
            robot.write_private_file(token_path, old)
        else:
            robot.remove_file(token_path)
        robot.restart_daemon()
        verify(robot, True, old)
        raise SwapError(f"{e}\n\nNothing changed: the previous token is still in use.") from e
    log("New access token is active. Update it in every app that connects to the robot.")
    return new


MIN_PASSWORD = 8


def check_new_password(new: str) -> None:
    """Refuse a password the robot couldn't use, or that is no better than the default."""
    if len(new) < MIN_PASSWORD:
        raise SwapError(f"The new password needs at least {MIN_PASSWORD} characters.")
    if len(new) > 128 or not new.isprintable() or not new.isascii():
        raise SwapError("Use letters, digits, spaces and ordinary symbols only, up to 128 characters.")
    if new != new.strip():
        raise SwapError("The new password can't start or end with a space.")


def _set_password(robot: Robot, sudo_password: str, new: str) -> tuple[int, str]:
    """Set the robot user's password (as root). Both passwords go on stdin, never on a command line."""
    import io

    # sudo takes the first line, unless it needs no password: only the "user:password" line goes on.
    script = (f'set -o pipefail; while IFS= read -r l; do case "$l" in {robot.user}:*) '
              "printf '%s\\n' \"$l\";; esac; done | chpasswd")
    out = io.BytesIO()
    code, err = robot.exec_stream(f"sudo -S -p '' bash -c {shlex.quote(script)}", out,
                                  stdin_text=f"{sudo_password}\n{robot.user}:{new}\n", timeout=60)
    return code, (out.getvalue().decode("utf-8", "replace") + err).strip()


def change_password(robot: Robot, new: str) -> None:
    """Give the robot a new SSH password, sign in with it to be sure, or put the old one back."""
    check_new_password(new)
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", robot.user):
        raise SwapError(f"Unexpected user name {robot.user!r}.")
    old = robot.password
    if new == old:
        raise SwapError("That is already the robot's password.")
    log("Setting the new password …")
    code, said = _set_password(robot, old, new)
    if code != 0:
        raise SwapError(f"The robot didn't accept the new password (exit {code}): {said[-200:]}\n\n"
                        "Nothing changed: the old password still works.")
    log("Signing in with it, to be sure …")
    try:
        Robot(robot.host, robot.user, new, robot.port, host_key=robot.host_key).close()
    except SwapError as e:
        log("That didn't work. Putting the old password back …")
        # The connection made with the old password is still open.
        if any(_set_password(robot, p, old)[0] == 0 for p in (new, old)):
            raise SwapError(f"{e}\n\nNothing changed: the old password is back.") from e
        raise SwapError(f"{e}\n\nThe old password could not be put back either: try the new one.") from e
    robot.password = new
    log("The robot has its new password.")


def set_remote_access(robot: Robot, provider: str, url: str = "", token: str | None = None) -> None:
    """Choose how the robot is reached from outside its network; restores the old setting on failure.

    provider: ``off``, ``huggingface`` (Pollen's relay, with the robot's Hugging Face
    login) or ``custom`` (your own relay at *url*, signed in with *token*).
    """
    import json as _json

    robot.check_is_reachy()
    now = robot.installed()
    if not (now.is_fork and robot.supports_relay()):
        raise SwapError(f"The robot runs {now.describe()}, which can't use your own relay. "
                        "Install (or update) Studio's private robot software first.")
    if provider not in ("off", "huggingface", "custom"):
        raise SwapError(f"Unknown remote access choice: {provider}")
    if provider == "custom" and not (url and token):
        raise SwapError("Your relay's address and key are needed (Settings, Remote access).")
    path = f"{robot.home()}/{RELAY_PATH}"
    old = robot.read_file(path)
    settings = {"provider": provider}
    if provider == "custom":
        settings.update(url=url.rstrip("/"), token=token, command_link=True)
    log({"off": "Turning remote access off …",
         "huggingface": "Using Hugging Face's relay (the robot's Hugging Face login) …",
         "custom": f"Using your relay at {url} …"}[provider])
    robot.write_private_file(path, _json.dumps(settings, indent=2) + "\n")
    access = current_token(robot)
    try:
        robot.restart_daemon()
        verify(robot, True, access)
    except (SwapError, paramiko.SSHException, OSError) as e:
        log(f"FAILED: {e}")
        log("Putting the previous setting back …")
        if old is not None:
            robot.write_private_file(path, old)
        else:
            robot.remove_file(path)
        robot.restart_daemon()
        verify(robot, True, access)
        raise SwapError(f"{e}\n\nNothing changed: the previous setting is back.") from e
    log("Done. The robot connects to the relay within a few seconds."
        if provider != "off" else "Done. The robot is reachable on your network only.")


# ---------------------------------------------------------------- console interface


def ask(prompt: str, default: str = "") -> str:
    value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return value or default


def confirm(prompt: str) -> bool:
    return ask(f"{prompt} (y/n)", "n").lower().startswith("y")


def show_token(token: str | None, new: bool = False) -> None:
    if token:
        print(f"\n{'NEW ' if new else ''}ACCESS TOKEN (keep it secret; apps need it to connect):\n\n    {token}\n")


def console() -> int:
    print(f"Reachy Mini daemon swap {__version__} (console mode)\n")
    host = ask("Robot address", "reachy-mini.local")
    user = ask("SSH user", "pollen")
    password = getpass.getpass("SSH password [root]: ") or "root"
    try:
        robot = Robot(host, user, password)
        robot.check_is_reachy()
    except SwapError as e:
        print(f"\n{e}")
        return 1
    try:
        while True:
            now = robot.installed()
            tokens = now.is_fork and robot.supports_token()
            print(f"\nInstalled now: {now.describe()}\n"
                  "  1) Install the local-first daemon\n"
                  "  2) Go back to Pollen's official daemon\n"
                  "  3) Roll back to a backup\n"
                  "  4) Delete old backups\n"
                  + ("  5) Show the access token\n  6) New access token\n" if tokens else "")
                  + "  q) Quit")
            choice = ask("Choose").lower()
            try:
                if choice == "1" and confirm(f"Install the local-first daemon on {host}? It restarts"):
                    r = change(robot, "fork", ref=ask("Branch or tag", FORK_REF))
                    show_token(r.token, r.new_token)
                elif choice == "2":
                    version = ask("Pollen version (empty = latest)", "") or None
                    if confirm(f"Install Pollen's daemon {version or '(latest)'}? It restarts"):
                        change(robot, "pollen", version=version)
                elif choice == "3":
                    backups = list_backups(robot)
                    for i, b in enumerate(backups, 1):
                        print(f"  {i}) {b.path.rsplit('/', 1)[-1]}: {b.installed.describe()}")
                    pick = ask("Restore which", "1") if backups else ""
                    if pick.isdigit() and 1 <= int(pick) <= len(backups):
                        b = backups[int(pick) - 1]
                        if confirm(f"Restore {b.installed.describe()}? It restarts"):
                            show_token(change(robot, "restore", backup_to_restore=b).token)
                elif choice == "4":
                    backups = list_backups(robot)
                    if len(backups) > 1 and confirm(f"Delete {len(backups) - 1} older backup(s)?"):
                        delete_old_backups(robot, backups)
                elif choice == "5" and tokens:
                    show_token(current_token(robot))
                elif choice == "6" and tokens and confirm("Replace the token? Apps using the old one stop working"):
                    show_token(change_token(robot), True)
                elif choice in ("q", "quit", "exit"):
                    return 0
            except SwapError as e:
                print(f"\n{e}")
    finally:
        robot.close()


def prune_old_backups(robot: Robot, keep: int = KEEP_ON_ROBOT) -> int:
    """Delete all but the *keep* newest earlier versions on the robot. Returns how many."""
    old = list_backups(robot)[keep:]
    for b in old:
        robot.run(f"rm -rf {shlex.quote(b.path)}")
    if old:
        log(f"Deleted {len(old)} older version(s) on the robot; the newest {keep} are kept there.")
    return len(old)


def delete_old_backups(robot: Robot, backups: list[Backup]) -> int:
    for b in backups[1:]:
        robot.run(f"rm -rf {shlex.quote(b.path)}")
    log(f"Deleted {len(backups) - 1} old backup(s); kept the newest.")
    return len(backups) - 1


# ---------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Switch a Reachy Mini Wireless between Pollen's daemon "
                                "and the local-first fork, with backup and automatic rollback. "
                                "No arguments: text menu.")
    p.add_argument("action", nargs="?",
                   choices=["status", "fork", "pollen", "rollback", "backups", "token", "new-token", "console"],
                   help="omit for the text menu")
    p.add_argument("--host", default="reachy-mini.local")
    p.add_argument("--user", default="pollen")
    p.add_argument("--password", default=os.environ.get("REACHY_SSH_PASSWORD"),
                   help="default: $REACHY_SSH_PASSWORD, else asked (Pollen's default is 'root')")
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--repo", default=FORK_REPO, help="fork repository (for 'fork')")
    p.add_argument("--ref", default=FORK_REF, help="fork branch or tag (for 'fork')")
    p.add_argument("--version", dest="pollen_version", help="Pollen PyPI version (for 'pollen')")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p.add_argument("--version-info", action="version", version=__version__)
    args = p.parse_args(argv)

    if args.action in (None, "console"):
        return console()

    password = args.password
    if password is None:
        password = getpass.getpass("SSH password [root]: ") or "root"
    try:
        robot = Robot(args.host, args.user, password, args.port)
    except SwapError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        robot.check_is_reachy()
        if args.action == "status":
            now = robot.installed()
            print(now.describe())
            if now.is_fork and robot.supports_token():
                print("access token:", "set" if current_token(robot) else "NOT SET")
            return 0
        if args.action == "backups":
            for b in list_backups(robot):
                print(f"{b.path}: {b.installed.describe()}")
            return 0
        if args.action == "token":
            token = current_token(robot)
            if not token:
                raise SwapError("No access token is set on the robot")
            print(token)
            return 0
        if not args.yes and not confirm(f"Change {args.host}? Its daemon restarts"):
            return 1
        if args.action == "new-token":
            show_token(change_token(robot), True)
        elif args.action == "fork":
            r = change(robot, "fork", repo=args.repo, ref=args.ref)
            show_token(r.token, r.new_token)
        elif args.action == "pollen":
            change(robot, "pollen", version=args.pollen_version)
        elif args.action == "rollback":
            backups = list_backups(robot)
            if not backups:
                raise SwapError("No backups on the robot")
            show_token(change(robot, "restore", backup_to_restore=backups[0]).token)
        return 0
    except SwapError as e:
        print(f"\n{e}", file=sys.stderr)
        return 1
    finally:
        robot.close()


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)
