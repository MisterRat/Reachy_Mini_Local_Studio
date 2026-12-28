"""Full file backup of a Reachy Mini Wireless, kept on this computer.

A backup holds everything on the robot that Studio, an app or the user can
change, so the robot can be put back exactly as it was:

* both software environments (``/venvs``: the daemon and the apps),
* the robot user's home folder (settings, access token, relay settings, the
  conversation app's memory and personalities), without caches,
* the saved Wi-Fi networks (with their passwords), the robot's name, its
  system services, Pollen's Bluetooth setup scripts and the boot settings.

How a backup is made and checked:

1. On the robot, ``tar`` packs those paths (as root, through ``sudo``, so
   root-only files such as Wi-Fi passwords are included) into one compressed
   file in the robot user's home, and ``sha256sum`` fingerprints it.
2. The file is copied to this computer and fingerprinted again: the two
   fingerprints must match, so not a byte was lost or changed on the way.
3. The copy is read back completely (gzip checks every block) and every file
   in it is listed with its own SHA-256 in ``files.json.gz``.
4. ``manifest.json`` records what was backed up, from which robot, with which
   software, and that the backup was verified. Only then does it count.

Backups live in Studio's settings folder, ``backups/<robot id>/<date>/``.
Nothing is ever deleted automatically.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import shlex
import shutil
import tarfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from reachy_studio import daemon_swap
from reachy_studio.daemon_swap import Robot


def log(msg: str) -> None:
    daemon_swap.log(msg)


def SwapError(msg: str) -> Exception:  # noqa: N802 - the swap module's error, looked up live
    return daemon_swap.SwapError(msg)

FORMAT = 1
ARCHIVE = "robot-backup.tar.gz"
MANIFEST = "manifest.json"
FILES = "files.json.gz"
# Paths below the robot's root that are backed up when present. "{home}" is the
# robot user's home folder (e.g. home/pollen).
INCLUDE = [
    "venvs",
    "{home}",
    "etc/NetworkManager/system-connections",
    "etc/hostname",
    "etc/hosts",
    "etc/systemd/system",
    "etc/sudoers.d",
    "bluetooth",
    "boot/firmware/config.txt",
    "boot/firmware/cmdline.txt",
]
# Left out: caches, Studio's own working folders, and the on-robot daemon
# copies (they are only earlier versions of /venvs/mini_daemon).
EXCLUDE = [
    "{home}/.cache",
    "{home}/.studio-backup",
    "{home}/.studio-restore",
    "{home}/daemon-swap",
    "venvs/*.pre-restore",
    "venvs/*.swap-new",
    "venvs/*.swap-old",
]
# Root of the robot's file system, and how commands get root rights. Tests
# point these at a temporary folder and run without sudo.
ROOT = "/"
SUDO = "sudo -S -p ''"
TAR_FLAGS = "--numeric-owner --acls --xattrs"
WORK = ".studio-backup"
# Times a dropped copy is picked up again from where it stopped.
COPY_RETRIES = 5
RESTORE_WORK = ".studio-restore"


@dataclass
class LocalBackup:
    folder: Path
    manifest: dict[str, Any]

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def verified(self) -> bool:
        return bool(self.manifest.get("verified")) and (self.folder / ARCHIVE).exists()

    def to_json(self) -> dict[str, Any]:
        m = self.manifest
        return {"name": self.name, "created": m.get("created"), "verified": self.verified,
                "bytes": m.get("archive", {}).get("bytes"), "files": m.get("files"),
                "software": m.get("software", {}).get("daemon"),
                "hostname": m.get("robot", {}).get("hostname"), "folder": str(self.folder)}


# ---------------------------------------------------------------- on this computer


def robot_folder(root: Path, robot_id: str) -> Path:
    safe = "".join(c for c in robot_id if c.isalnum() or c in "-_") or "robot"
    return root / safe


def list_local(root: Path, robot_id: str) -> list[LocalBackup]:
    """This robot's backups on this computer, newest first."""
    folder = robot_folder(root, robot_id)
    found = []
    if folder.is_dir():
        for d in folder.iterdir():
            try:
                manifest = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            found.append(LocalBackup(d, manifest))
    found.sort(key=lambda b: str(b.manifest.get("created", "")), reverse=True)
    return found


def has_verified(root: Path, robot_id: str) -> bool:
    return any(b.verified for b in list_local(root, robot_id))


def find_local(root: Path, robot_id: str, name: str) -> LocalBackup:
    for b in list_local(root, robot_id):
        if b.name == name:
            return b
    raise SwapError(f"There is no backup called {name} on this computer.")


def delete_local(root: Path, robot_id: str, name: str) -> None:
    shutil.rmtree(find_local(root, robot_id, name).folder)


def sha256_file(path: Path, on_bytes: Callable[[int], None] | None = None) -> str:
    h = hashlib.sha256()
    done = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
            done += len(chunk)
            if on_bytes:
                on_bytes(done)
    return h.hexdigest()


def check_archive(path: Path) -> list[dict[str, Any]]:
    """Read the whole archive (gzip checks every block); list each file with its SHA-256."""
    files = []
    try:
        with tarfile.open(path, "r:gz") as tar:
            for m in tar:
                entry: dict[str, Any] = {"path": m.name, "type": _kind(m), "mode": m.mode,
                                         "uid": m.uid, "gid": m.gid}
                if m.isfile():
                    h = hashlib.sha256()
                    f = tar.extractfile(m)
                    assert f is not None
                    size = 0
                    while chunk := f.read(1 << 20):
                        h.update(chunk)
                        size += len(chunk)
                    if size != m.size:
                        raise SwapError(f"{m.name}: {size} bytes in the backup, {m.size} expected")
                    entry.update(size=m.size, sha256=h.hexdigest())
                elif m.issym() or m.islnk():
                    entry["target"] = m.linkname
                files.append(entry)
    except (tarfile.TarError, OSError, EOFError, gzip.BadGzipFile) as e:
        raise SwapError(f"The backup file is damaged and can't be read back: {e}") from e
    if not files:
        raise SwapError("The backup file is empty.")
    return files


def _kind(m: tarfile.TarInfo) -> str:
    return ("file" if m.isfile() else "dir" if m.isdir() else "symlink" if m.issym()
            else "hardlink" if m.islnk() else "other")


def verify_local(backup: LocalBackup) -> None:
    """Check the archive still matches its fingerprint (before a restore)."""
    want = backup.manifest.get("archive", {}).get("sha256")
    path = backup.folder / ARCHIVE
    if not (want and path.exists()):
        raise SwapError(f"Backup {backup.name} is incomplete on this computer.")
    if sha256_file(path) != want:
        raise SwapError(f"Backup {backup.name} has changed on this computer since it was made "
                        "(its fingerprint no longer matches). It can't be used safely.")


# ---------------------------------------------------------------- on the robot


def _rel(path: str) -> str:
    return path.lstrip("/")


def _expand(patterns: list[str], home: str) -> list[str]:
    return [p.format(home=_rel(home)) for p in patterns]


def _sudo(robot: Robot, cmd: str, *, timeout: float = 1800) -> tuple[int, str]:
    """Run *cmd* as root (sudo -S, the robot user's password on stdin); (exit code, output)."""
    out = io.BytesIO()
    full = f"{SUDO} sh -c {shlex.quote(cmd)}" if SUDO else f"sh -c {shlex.quote(cmd)}"
    code, err = robot.exec_stream(full, out, stdin_text=robot.password + "\n", timeout=timeout)
    text = out.getvalue().decode("utf-8", "replace") + err
    if code != 0 and ("incorrect password" in text or "Sorry, try again" in text):
        raise SwapError("The robot refused the SSH password for sudo, which the backup needs to "
                        "read root-only files (Wi-Fi networks, system settings).")
    return code, text


def _facts(robot: Robot) -> dict[str, Any]:
    def first(cmd: str) -> str:
        code, out = robot.run(cmd, check=False)
        return out.strip().splitlines()[-1].strip() if code == 0 and out.strip() else ""

    facts: dict[str, Any] = {
        "hostname": first("hostname"),
        "machine_id": first("cat /etc/machine-id"),
        "os": first(". /etc/os-release && echo \"$PRETTY_NAME\""),
        "model": first("tr -d '\\0' < /proc/device-tree/model"),
    }
    software: dict[str, Any] = {}
    try:
        software["daemon"] = robot.installed().describe()
    except daemon_swap.SwapError:
        software["daemon"] = "unknown"
    if robot.has_apps_venv():
        code, out = robot.run(f"{daemon_swap.APPS_VENV}/bin/python -m pip list --format=freeze "
                              "2>/dev/null | grep -i reachy", check=False)
        software["apps"] = [line.strip() for line in out.splitlines() if "==" in line]
    return {"robot": facts, "software": software}


def _paths(robot: Robot) -> tuple[str, list[str], list[str]]:
    home = robot.home()
    include = _expand(INCLUDE, home)
    exclude = _expand(EXCLUDE, home)
    _, present_out = robot.run(" ".join(
        ["for p in"] + [shlex.quote(p) for p in include]
        + [f"; do [ -e {shlex.quote(ROOT)}/\"$p\" ] && echo \"$p\"; done; true"]))
    paths = [p for p in present_out.split() if p in include]
    if "venvs" not in paths:
        raise SwapError(f"{robot.host} does not look like a Reachy Mini Wireless (no /venvs).")
    return home, paths, exclude


def _used_kb(robot: Robot, paths: list[str], exclude: list[str]) -> int:
    _, used = _sudo(robot, "du -sk " + " ".join(f"--exclude={shlex.quote(e)}" for e in exclude)
                    + " " + " ".join(shlex.quote(f"{ROOT.rstrip('/')}/{p}") for p in paths)
                    + " | awk '{s+=$1} END {print s}'")
    try:
        return int(used.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return 0


def preflight(robot: Robot, root: Path) -> list[dict[str, Any]]:
    """Checks before a backup, each {name, ok, detail}: sign-in, root rights, space."""
    checks: list[dict[str, Any]] = [{"name": "Signed in to the robot", "ok": True,
                                     "detail": f"{robot.user}@{robot.host}"}]
    code, out = _sudo(robot, "true", timeout=60)
    checks.append({"name": "Can read the robot's root-only files (Wi-Fi networks, system settings)",
                   "ok": code == 0,
                   "detail": "" if code == 0 else "sudo refused: " + out.strip()[-200:]})
    if code != 0:
        return checks
    home, paths, exclude = _paths(robot)
    used_kb = _used_kb(robot, paths, exclude)
    need_robot = int(used_kb * 0.7 + 100_000)
    free_robot = robot.free_kb(home)
    checks.append({"name": "Room on the robot to pack the backup", "ok": free_robot >= need_robot,
                   "detail": f"{free_robot // 1024} MB free, about {need_robot // 1024} MB needed"})
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".studio-write-test"
        probe.write_text("ok")
        probe.unlink()
        free_pc = shutil.disk_usage(root).free
        need_pc = int(used_kb * 1024 * 0.7 + 200_000_000)
        checks.append({"name": "Room in the backup folder on this computer", "ok": free_pc >= need_pc,
                       "detail": f"{free_pc // 1_000_000} MB free in {root}, about "
                                 f"{need_pc // 1_000_000} MB needed"})
    except OSError as e:
        checks.append({"name": "Room in the backup folder on this computer", "ok": False,
                       "detail": f"Can't write to {root}: {e}"})
    # Power saving on the Pi's Wi-Fi makes the copy stall; the wizard offers to turn it off.
    try:
        from reachy_studio import robot_wifi
        wifi = robot_wifi.status(robot)
    except Exception:  # noqa: BLE001 - not on Wi-Fi, or no NetworkManager: nothing to check
        wifi = None
    if wifi is not None and not wifi.get("hotspot"):
        checks.append({"name": "Wi-Fi power saving is off", "ok": not wifi["powerSave"],
                       "detail": (f"on for {wifi['network']}: it makes the copy stall. Turn it off "
                                  "first (a few seconds without Wi-Fi)." if wifi["powerSave"]
                                  else f"off for {wifi['network']}"),
                       **({"fix": "wifi-powersave-off"} if wifi["powerSave"] else {})})
    checks.append({"name": "Size of the backup", "ok": True,
                   "detail": f"about {used_kb // 1024} MB of files, packed to roughly a third"})
    return checks


def make_backup(robot: Robot, root: Path, robot_id: str, robot_name: str,
                progress: Callable[[str], None] | None = None) -> LocalBackup:
    """Back the robot up to this computer and verify the copy. Raises SwapError on failure."""
    say = progress or log
    home, paths, exclude = _paths(robot)

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    folder = robot_folder(root, robot_id) / stamp
    folder.mkdir(parents=True, exist_ok=False)
    part = folder / (ARCHIVE + ".part")
    work = f"{ROOT.rstrip('/')}{home}/{WORK}"
    remote = f"{work}/{ARCHIVE}"
    try:
        say(f"Backing up {robot_name} to this computer: {', '.join('/' + p for p in paths)}")
        facts = _facts(robot)
        # Room on the robot for the packed file (it is compressed: a fraction of this).
        used_kb = _used_kb(robot, paths, exclude)
        robot.run(f"mkdir -p {shlex.quote(work)} && rm -f {shlex.quote(remote)}")
        free_kb = robot.free_kb(work)
        if used_kb and free_kb < used_kb * 0.7 + 100_000:
            raise SwapError(f"Not enough free space on the robot to pack the backup: about "
                            f"{used_kb * 0.7 // 1024 + 100:.0f} MB needed, {free_kb // 1024} MB free.")
        free_here = shutil.disk_usage(folder).free
        if used_kb and free_here < used_kb * 1024 * 0.7 + 200_000_000:
            raise SwapError(f"Not enough free space on this computer for the backup: about "
                            f"{used_kb * 0.7 / 1024 + 200:.0f} MB needed in {folder.parent}.")
        say(f"Packing about {used_kb // 1024} MB on the robot (a few minutes) …")
        excl = " ".join(f"--exclude={shlex.quote(e)}" for e in exclude)
        # tar runs as root (to read root-only files) and writes to stdout; the
        # robot user's shell saves it, so the file belongs to that user.
        tar_cmd = (f"tar -C {shlex.quote(ROOT)} {TAR_FLAGS} -czpf - {excl} -- "
                   + " ".join(shlex.quote(p) for p in paths))
        wrapped = f"{SUDO} sh -c {shlex.quote(tar_cmd)}" if SUDO else f"sh -c {shlex.quote(tar_cmd)}"
        code, out = robot.exec_stream(f"{wrapped} > {shlex.quote(remote)}", io.BytesIO(),
                                      stdin_text=robot.password + "\n", timeout=3600)
        if code != 0 and ("incorrect password" in out or "Sorry, try again" in out):
            raise SwapError("The robot refused the SSH password for sudo, which the backup needs to "
                            "read root-only files (Wi-Fi networks, system settings).")
        # GNU tar exits 1 when a file changed while it was read (a log, a history
        # file): the backup is still complete. 2 or more is a real failure.
        warnings = [line for line in out.splitlines() if line.strip()]
        if code not in (0, 1):
            raise SwapError("Packing the backup on the robot failed:\n" + "\n".join(warnings[-15:]))
        for w in warnings[-5:]:
            say(f"  note: {w}")
        robot.run(f"chmod 600 {shlex.quote(remote)}")
        _, out = robot.run(f"sha256sum {shlex.quote(remote)} && stat -c %s {shlex.quote(remote)}")
        lines = out.split()
        robot_sha, size = lines[0], int(lines[-1])
        say(f"Copying {size / 1e6:.0f} MB to this computer …")
        last = [0.0]

        def tick(done: int) -> None:
            if time.monotonic() - last[0] > 5:
                last[0] = time.monotonic()
                say(f"  {done / 1e6:.0f} of {size / 1e6:.0f} MB")

        h = hashlib.sha256()
        done = 0
        tries = 0
        with open(part, "wb") as f:
            def write(chunk: bytes) -> None:
                nonlocal done
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                tick(done)

            while done < size:
                try:
                    robot.download(remote, done, write)
                    if done < size:
                        raise ConnectionError(f"the copy stopped at {done} of {size} bytes")
                except ConnectionError as e:
                    tries += 1
                    if tries > COPY_RETRIES:
                        raise SwapError(f"The connection to the robot kept dropping while copying the "
                                        f"backup ({done / 1e6:.0f} of {size / 1e6:.0f} MB copied; last "
                                        f"error: {e}). Check the robot's Wi-Fi and try again: turning "
                                        f"Wi-Fi power saving off (Settings, Robots, Wi-Fi) usually fixes this.") from e
                    say(f"  The connection dropped at {done / 1e6:.0f} MB ({e}); reconnecting and "
                        f"carrying on ({tries} of {COPY_RETRIES}) …")
                    time.sleep(3)
                    try:
                        robot.reconnect()
                    except Exception as e2:  # noqa: BLE001 - counted as another try
                        say(f"  Reconnecting failed: {e2}")
        got = part.stat().st_size
        if got != size or h.hexdigest() != robot_sha:
            raise SwapError(f"The copy doesn't match the robot's file ({got} of {size} bytes, "
                            "fingerprint differs). Nothing was kept; try again.")
        part.rename(folder / ARCHIVE)
        say("Copy matches the robot's file exactly. Reading it back to check every file …")
        files = check_archive(folder / ARCHIVE)
        with gzip.open(folder / FILES, "wt", encoding="utf-8") as f:
            json.dump(files, f)
        manifest = {
            "format": FORMAT,
            "created": datetime.now().isoformat(timespec="seconds"),
            "studio_robot": {"id": robot_id, "name": robot_name, "address": robot.host},
            **facts,
            "user": robot.user,
            "home": home,
            "paths": ["/" + p for p in paths],
            "excluded": ["/" + e for e in exclude],
            "archive": {"name": ARCHIVE, "bytes": size, "sha256": robot_sha},
            "files": len(files),
            "file_bytes": sum(x.get("size", 0) for x in files),
            "tar_notes": warnings[-20:],
            "verified": True,
        }
        (folder / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        say(f"Backup verified: {len(files)} items, {size / 1e6:.0f} MB, saved in {folder}")
        from reachy_studio import backup_keep

        backup_keep.prune_robot(root, robot_id, say)
        return LocalBackup(folder, manifest)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        robot.run(f"rm -rf {shlex.quote(work)}", check=False)


def restore(robot: Robot, backup: LocalBackup, progress: Callable[[str], None] | None = None) -> None:
    """Put the robot back exactly as in *backup*. Its software environments are
    swapped whole: on any failure the previous ones are put back."""
    say = progress or log
    verify_local(backup)
    m = backup.manifest
    home = robot.home()
    if m.get("home") and m["home"] != home:
        raise SwapError(f"This backup is from a robot whose user folder is {m['home']}, not {home}.")
    work = f"{ROOT.rstrip('/')}{home}/{RESTORE_WORK}"
    remote = f"{work}/{ARCHIVE}"
    size = m["archive"]["bytes"]
    need_kb = (size + int(m.get("file_bytes", 0))) // 1024 + 200_000
    robot.run(f"mkdir -p {shlex.quote(work)}")
    free_kb = robot.free_kb(work)
    if free_kb < need_kb:
        raise SwapError(f"Not enough free space on the robot to restore: about {need_kb // 1024} MB "
                        f"needed, {free_kb // 1024} MB free.")
    say(f"Copying backup {backup.name} ({size / 1e6:.0f} MB) to the robot …")
    last = [0.0]

    def tick(done: int) -> None:
        if time.monotonic() - last[0] > 5:
            last[0] = time.monotonic()
            say(f"  {done / 1e6:.0f} of {size / 1e6:.0f} MB")

    try:
        robot.upload(str(backup.folder / ARCHIVE), remote, on_bytes=tick)
        _, out = robot.run(f"sha256sum {shlex.quote(remote)}")
        if out.split()[0] != m["archive"]["sha256"]:
            raise SwapError("The copy on the robot doesn't match the backup. Nothing was changed.")
        venvs = ["mini_daemon", "apps_venv"]
        base = f"{ROOT.rstrip('/')}/venvs"
        say("Stopping the robot's daemon …")
        _sudo(robot, f"systemctl stop {daemon_swap.SERVICE}", timeout=120)
        moved: list[str] = []
        try:
            for v in venvs:
                src = f"{base}/{v}"
                code, _ = _sudo(robot, f"test -e {shlex.quote(src)} && rm -rf {shlex.quote(src)}.pre-restore "
                                       f"&& mv {shlex.quote(src)} {shlex.quote(src)}.pre-restore")
                if code == 0:
                    moved.append(src)
            say("Restoring every file from the backup …")
            code, out = _sudo(robot, f"tar -C {shlex.quote(ROOT)} {TAR_FLAGS} -xzpf {shlex.quote(remote)}",
                              timeout=3600)
            if code != 0:
                raise SwapError("Unpacking the backup on the robot failed:\n"
                                + "\n".join(out.strip().splitlines()[-15:]))
        except BaseException:
            say("Putting the previous software environments back …")
            for src in moved:
                _sudo(robot, f"rm -rf {shlex.quote(src)} && mv {shlex.quote(src)}.pre-restore {shlex.quote(src)}")
            _sudo(robot, f"systemctl start {daemon_swap.SERVICE}", timeout=120)
            raise
        for src in moved:
            _sudo(robot, f"rm -rf {shlex.quote(src)}.pre-restore")
        _sudo(robot, "systemctl daemon-reload; command -v nmcli >/dev/null && nmcli connection reload; true")
        say("Starting the robot's daemon …")
        _sudo(robot, f"systemctl start {daemon_swap.SERVICE}", timeout=120)
    finally:
        robot.run(f"rm -rf {shlex.quote(work)}", check=False)
    say(f"Restored backup {backup.name}. A changed robot name or boot setting takes effect at the "
        "next restart of the robot.")
