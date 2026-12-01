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

Run it with no arguments for the window, or see --help for the command line.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import shlex
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import paramiko

__version__ = "1.0.0"

FORK_REPO = os.environ.get("REACHY_SWAP_FORK_REPO", "https://github.com/MisterRat/reachy_mini.git")
FORK_REF = "main"
DAEMON_VENV = "/venvs/mini_daemon"
APPS_VENV = "/venvs/apps_venv"
SERVICE = "reachy-mini-daemon"
EXTRAS = "wireless-version"
BACKUP_ROOT = "~/daemon-swap"
API_PORT = 8000
# A Pi 4 takes a while to bring the daemon (and its media pipeline) back up.
START_TIMEOUT_S = int(os.environ.get("REACHY_SWAP_START_TIMEOUT", "240"))
# Extra pip/uv arguments, for testing against a local package index.
EXTRA_INSTALL_ARGS = shlex.split(os.environ.get("REACHY_SWAP_INSTALL_ARGS", ""))
# Shell prefix that makes uv and the venv tools available, as the daemon's
# own launcher does.
ENV_PREFIX = "export PATH=$PATH:/opt/uv:$HOME/.local/bin; "

LOG_PATH = Path(os.environ.get("REACHY_SWAP_LOG", Path.cwd() / "reachy-daemon-swap.log"))
# Where the fork's daemon reads its access token (relative to the robot user's home).
TOKEN_PATH = ".config/reachy_mini/access_token"
# Optional callback receiving every user-visible log line (the GUI uses it).
LOG_HOOK = None


class SwapError(Exception):
    """A step failed; the message is meant for the user."""


def log(msg: str, *, quiet: bool = False) -> None:
    line = f"{datetime.now():%H:%M:%S}  {msg}"
    if not quiet:
        if LOG_HOOK is not None:
            LOG_HOOK(line)
        else:
            print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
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


class Robot:
    def __init__(self, host: str, user: str, password: str, port: int = 22) -> None:
        self.host = host
        self.user = user
        self._ssh = paramiko.SSHClient()
        # Robots are reached by local name/IP and reflashing changes their key,
        # so a fixed known_hosts would only get in the way.
        self._ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self._ssh.connect(host, port=port, username=user, password=password, timeout=15,
                              allow_agent=False, look_for_keys=False)
        except paramiko.AuthenticationException as e:
            raise SwapError(f"SSH login to {user}@{host} was refused (wrong password?)") from e
        except (OSError, paramiko.SSHException) as e:
            raise SwapError(f"Cannot reach {host} over SSH: {e}") from e

    def close(self) -> None:
        self._ssh.close()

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
    log(f"Installing the local-first daemon from {repo} @ {ref} …")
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
    uses_token = now.is_fork and robot.supports_token()
    return Result(now, token if uses_token else None, created and uses_token, backup.path)


def change_token(robot: Robot) -> str:
    """Give the robot a new access token (fork daemon only); restores the old one on failure."""
    robot.check_is_reachy()
    now = robot.installed()
    if not (now.is_fork and robot.supports_token()):
        raise SwapError(f"The robot runs {now.describe()}, which has no access token. "
                        "Install the local-first daemon first.")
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


def delete_old_backups(robot: Robot, backups: list[Backup]) -> int:
    for b in backups[1:]:
        robot.run(f"rm -rf {shlex.quote(b.path)}")
    log(f"Deleted {len(backups) - 1} old backup(s); kept the newest.")
    return len(backups) - 1


# ---------------------------------------------------------------- window interface


def gui() -> int:
    import queue
    import threading
    import tkinter as tk
    from tkinter import messagebox, scrolledtext, simpledialog, ttk

    global LOG_HOOK
    lines: queue.Queue[object] = queue.Queue()
    LOG_HOOK = lines.put
    state: dict[str, object] = {"robot": None, "busy": False}

    root = tk.Tk()
    root.title(f"Reachy Mini daemon swap {__version__}")
    root.minsize(720, 520)
    pad = {"padx": 6, "pady": 4}

    conn = ttk.LabelFrame(root, text="Robot")
    conn.pack(fill="x", **pad)
    host_v = tk.StringVar(value="reachy-mini.local")
    user_v = tk.StringVar(value="pollen")
    pass_v = tk.StringVar(value="root")
    for col, (label, var, show) in enumerate([("Address", host_v, ""), ("SSH user", user_v, ""),
                                              ("SSH password", pass_v, "•")]):
        ttk.Label(conn, text=label).grid(row=0, column=col * 2, sticky="w", **pad)
        ttk.Entry(conn, textvariable=var, show=show, width=22 if col == 0 else 12).grid(
            row=0, column=col * 2 + 1, **pad)
    connect_btn = ttk.Button(conn, text="Connect")
    connect_btn.grid(row=0, column=6, **pad)

    status_v = tk.StringVar(value="Not connected.")
    ttk.Label(root, textvariable=status_v, font=("TkDefaultFont", 10, "bold")).pack(anchor="w", **pad)

    actions = ttk.Frame(root)
    actions.pack(fill="x", **pad)
    btn_fork = ttk.Button(actions, text="Install local-first daemon")
    btn_pollen = ttk.Button(actions, text="Go back to Pollen's daemon")
    btn_restore = ttk.Button(actions, text="Roll back…")
    btn_token = ttk.Button(actions, text="New access token")
    btn_clean = ttk.Button(actions, text="Delete old backups")
    for b in (btn_fork, btn_pollen, btn_restore, btn_token, btn_clean):
        b.pack(side="left", **pad)

    tokf = ttk.LabelFrame(root, text="Access token (apps on other devices need it to connect)")
    tokf.pack(fill="x", **pad)
    token_v = tk.StringVar(value="")
    token_entry = ttk.Entry(tokf, textvariable=token_v, show="•", state="readonly", width=60,
                            font=("Consolas", 10))
    token_entry.pack(side="left", fill="x", expand=True, **pad)
    show_v = tk.BooleanVar(value=False)

    def toggle_show() -> None:
        token_entry.configure(show="" if show_v.get() else "•")

    ttk.Checkbutton(tokf, text="Show", variable=show_v, command=toggle_show).pack(side="left", **pad)
    copy_btn = ttk.Button(tokf, text="Copy")
    copy_btn.pack(side="left", **pad)

    def copy_token() -> None:
        if token_v.get():
            root.clipboard_clear()
            root.clipboard_append(token_v.get())
            root.update()
            copy_btn.configure(text="Copied ✓")
            root.after(1500, lambda: copy_btn.configure(text="Copy"))

    copy_btn.configure(command=copy_token)

    logbox = scrolledtext.ScrolledText(root, height=14, state="disabled", font=("Consolas", 9))
    logbox.pack(fill="both", expand=True, **pad)

    def pump() -> None:
        while True:
            try:
                item = lines.get_nowait()
            except queue.Empty:
                break
            if callable(item):
                item()
                continue
            logbox.configure(state="normal")
            logbox.insert("end", f"{item}\n")
            logbox.see("end")
            logbox.configure(state="disabled")
        root.after(100, pump)

    def ui(fn) -> None:  # type: ignore[no-untyped-def]
        """Run fn on the Tk thread."""
        lines.put(fn)

    def set_busy(busy: bool) -> None:
        state["busy"] = busy
        refresh_buttons()

    def refresh_buttons() -> None:
        robot = state["robot"]
        connected = robot is not None and not state["busy"]
        tokens = bool(state.get("tokens"))
        for b in (btn_fork, btn_pollen, btn_restore, btn_clean):
            b.state(["!disabled"] if connected else ["disabled"])
        btn_token.state(["!disabled"] if connected and tokens else ["disabled"])
        connect_btn.state(["disabled"] if state["busy"] else ["!disabled"])

    def show_status(robot: Robot) -> None:
        now = robot.installed()
        tokens = now.is_fork and robot.supports_token()
        token = current_token(robot) if tokens else None
        def apply() -> None:
            state["tokens"] = tokens
            status_v.set(f"{robot.host}: {now.describe()}"
                         + ("" if not now.is_fork else ("  •  access token required" if token
                                                         else "  •  no access token set")))
            token_v.set(token or "")
            refresh_buttons()
        ui(apply)

    def work(fn, done=None) -> None:  # type: ignore[no-untyped-def]
        """Run fn(robot) in a worker thread; show errors in a dialog."""
        def run() -> None:
            try:
                result = fn(state["robot"])
                if done is not None:
                    ui(lambda: done(result))
                if state["robot"] is not None:
                    show_status(state["robot"])
            except SwapError as e:
                msg = str(e)
                log(msg.splitlines()[0])
                ui(lambda: messagebox.showerror("Reachy Mini daemon swap", msg))
                if state["robot"] is None:
                    ui(lambda: status_v.set("Not connected."))
                else:
                    try:
                        show_status(state["robot"])
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as e:  # noqa: BLE001
                msg = f"Unexpected error: {e}"
                log(msg)
                ui(lambda: messagebox.showerror("Reachy Mini daemon swap", msg))
            finally:
                ui(lambda: set_busy(False))
        set_busy(True)
        threading.Thread(target=run, daemon=True).start()

    def announce_token(result: Result) -> None:
        if result.token:
            token_v.set(result.token)
            if result.new_token:
                messagebox.showinfo("New access token",
                                    "The robot now requires an access token.\n\n"
                                    "Use Copy to put it in your apps (Local Studio: ROBOT_TOKEN).")

    def do_connect() -> None:
        old = state["robot"]
        if old is not None:
            old.close()
            state["robot"] = None
        host, user, pw = host_v.get().strip(), user_v.get().strip(), pass_v.get()
        def run(_robot: object) -> None:
            log(f"Connecting to {user}@{host} …")
            robot = Robot(host, user, pw)
            robot.check_is_reachy()
            state["robot"] = robot
            log("Connected.")
        status_v.set("Connecting…")
        work(run)

    def do_fork() -> None:
        ref = simpledialog.askstring("Install local-first daemon", "Branch or tag of the fork:",
                                     initialvalue=FORK_REF, parent=root)
        if ref and messagebox.askyesno("Install local-first daemon",
                                       f"Install the local-first daemon ({ref}) on {host_v.get()}?\n\n"
                                       "The current daemon is backed up first and restored "
                                       "automatically if anything fails. The robot's daemon restarts."):
            work(lambda r: change(r, "fork", ref=ref.strip()), announce_token)

    def do_pollen() -> None:
        version = simpledialog.askstring("Go back to Pollen's daemon",
                                         "Pollen version (leave empty for the latest release):",
                                         parent=root)
        if version is None:
            return
        version = version.strip() or None
        if messagebox.askyesno("Go back to Pollen's daemon",
                               f"Install Pollen's official daemon {version or '(latest)'}?\n\n"
                               "It connects to Pollen's and Hugging Face's services and has "
                               "no access token. Backed up first; the daemon restarts."):
            work(lambda r: change(r, "pollen", version=version))

    def do_restore() -> None:
        def pick(backups: list[Backup]) -> None:
            if not backups:
                messagebox.showinfo("Roll back", "There are no backups on the robot yet.")
                return
            win = tk.Toplevel(root)
            win.title("Roll back to a backup")
            lb = tk.Listbox(win, width=90, height=min(len(backups), 12))
            for b in backups:
                lb.insert("end", f"{b.path.rsplit('/', 1)[-1]}   {b.installed.describe()}")
            lb.selection_set(0)
            lb.pack(fill="both", expand=True, **pad)
            def go() -> None:
                sel = lb.curselection()
                if not sel:
                    return
                b = backups[sel[0]]
                win.destroy()
                if messagebox.askyesno("Roll back", f"Restore {b.installed.describe()}?\n\n"
                                       "The current daemon is backed up first. The daemon restarts."):
                    work(lambda r: change(r, "restore", backup_to_restore=b), announce_token)
            ttk.Button(win, text="Restore selected", command=go).pack(**pad)
        work(list_backups, pick)

    def do_token() -> None:
        if messagebox.askyesno("New access token",
                               "Replace the robot's access token?\n\nEvery app using the old token "
                               "stops working until you give it the new one."):
            def done(token: str) -> None:
                token_v.set(token)
                messagebox.showinfo("New access token", "The new token is active. Use Copy to put it in your apps.")
            work(change_token, done)

    def do_clean() -> None:
        def ask_delete(backups: list[Backup]) -> None:
            if len(backups) <= 1:
                messagebox.showinfo("Delete old backups", "Nothing to delete (the newest backup is always kept).")
            elif messagebox.askyesno("Delete old backups",
                                     f"Delete {len(backups) - 1} older backup(s), keeping the newest?"):
                work(lambda r: delete_old_backups(r, backups))
        work(list_backups, ask_delete)

    connect_btn.configure(command=do_connect)
    btn_fork.configure(command=do_fork)
    btn_pollen.configure(command=do_pollen)
    btn_restore.configure(command=do_restore)
    btn_token.configure(command=do_token)
    btn_clean.configure(command=do_clean)
    refresh_buttons()
    log("Enter the robot's address and SSH login (Pollen's defaults are filled in), then Connect.")
    root.after(100, pump)
    root.mainloop()
    if state["robot"] is not None:
        state["robot"].close()  # type: ignore[union-attr]
    return 0


# ---------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Switch a Reachy Mini Wireless between Pollen's daemon "
                                "and the local-first fork, with backup and automatic rollback. "
                                "No arguments: open the window.")
    p.add_argument("action", nargs="?",
                   choices=["status", "fork", "pollen", "rollback", "backups", "token", "new-token", "console"],
                   help="omit to open the window")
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

    if args.action is None:
        try:
            return gui()
        except ImportError:
            return console()
    if args.action == "console":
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
