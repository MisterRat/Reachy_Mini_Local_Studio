"""What Studio and the robot keep, for how long, and deleting it.

People use a cloud-free Reachy for privacy, so everything kept is listed with
its size, can be looked at, and can be deleted. Logs are for debugging only:
they are kept 24 hours on the robot (its system log) and on this computer
(Studio's logs), then deleted. The one kind of personal data kept for good is
People Reachy knows (face recognition), which the user manages person by person.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import shlex
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

logger = logging.getLogger(__name__)

KEEP_LOGS_H = 24
# Robot: systemd-journald keeps its log 24 h (one file per hour, so old hours can go).
LOG_MAX_BYTES = 2_000_000  # an hour of Studio's own log; about 30 kB is normal
JOURNALD_CONF = "/etc/systemd/journald.conf.d/50-reachy-privacy.conf"
JOURNALD_TEXT = (
    "# Reachy Mini Local Studio: logs are for debugging, kept 24 hours.\n"
    "[Journal]\nMaxRetentionSec=24h\nMaxFileSec=1h\nRuntimeMaxUse=32M\nSystemMaxUse=32M\n"
)
APP_DIR = ".config/reachy_mini/conversation_app"
AGENDA = ".config/reachy_mini/agenda.json"
_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")


# ---------------------------------------------------------------- this computer


class _HourlyLog(logging.handlers.TimedRotatingFileHandler):
    """A new file every hour, and no more than LOG_MAX_BYTES in one: a log gone wild can't fill the disk."""

    full = False

    def emit(self, record: logging.LogRecord) -> None:
        if self.stream is not None and not self.shouldRollover(record):
            if self.stream.tell() >= LOG_MAX_BYTES:
                if not self.full:
                    self.full = True
                    self.stream.write("This hour's log is full; the rest of the hour isn't logged.\n")
                    self.flush()
                return
        else:
            self.full = False
        super().emit(record)


def studio_log_handler(folder: Path) -> logging.Handler:
    """Studio's log: a new file every hour, the last 24 kept (so at most a day)."""
    for noisy in ("httpx", "paramiko"):  # a line for every request and sign-in
        logging.getLogger(noisy).setLevel(logging.WARNING)
    handler = _HourlyLog(
        folder / "app.log", when="H", interval=1, backupCount=KEEP_LOGS_H, encoding="utf-8")
    return handler


def prune_local_logs(folder: Path, now: float | None = None) -> None:
    """Delete Studio's log lines and files older than 24 hours."""
    now = time.time() if now is None else now
    cutoff = now - KEEP_LOGS_H * 3600
    for old in folder.glob("app.log.*"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    swap = folder / "daemon-swap.log"
    if swap.is_file():
        try:
            kept = [line for line in swap.read_text(encoding="utf-8", errors="replace").splitlines()
                    if (t := _line_time(line)) is not None and t >= cutoff]
            swap.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
        except OSError as e:
            logger.warning("Couldn't trim %s: %s", swap, e)


def _line_time(line: str) -> float | None:
    m = _STAMP.match(line)
    if not m:
        return None
    try:
        return datetime.fromisoformat(m.group(1).replace("T", " ")).timestamp()
    except ValueError:
        return None


def read_local_log(folder: Path, name: str, grep: str = "", limit: int = 2000) -> list[str]:
    """Return the last *limit* lines of Studio's log ("studio") or robot-job log ("jobs")."""
    if name == "jobs":
        files = [folder / "daemon-swap.log"]
    else:
        files = sorted(folder.glob("app.log.*"), key=lambda p: p.stat().st_mtime) + [folder / "app.log"]
    lines: list[str] = []
    for f in files:
        try:
            lines += f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
    if grep:
        g = grep.lower()
        lines = [line for line in lines if g in line.lower()]
    return lines[-limit:]


def delete_local_logs(folder: Path) -> None:
    """Delete Studio's logs now (the open one is emptied)."""
    for f in folder.glob("app.log.*"):
        f.unlink(missing_ok=True)
    for name in ("app.log", "daemon-swap.log"):
        f = folder / name
        if f.is_file():
            f.write_text("", encoding="utf-8")


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def _when(name: str) -> str:
    """ "2026-12-18_105514_1.3.1.tar.gz" -> "18 Dec 2026, 10:55"."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})", name)
    if not m:
        return name
    return datetime(*map(int, m.groups())).strftime("%d %b %Y, %H:%M").lstrip("0")


def local_inventory(folder: Path) -> list[dict[str, Any]]:
    """Everything Studio keeps on this computer, with what it is."""
    items: list[dict[str, Any]] = []

    def add(item_id: str, name: str, what: str, path: Path, kept: str, *, deletable: bool = True,
            personal: bool = False) -> None:
        if path.exists():
            items.append({"id": item_id, "name": name, "what": what, "path": str(path), "bytes": _size(path),
                          "kept": kept, "deletable": deletable, "personal": personal})

    add("settings", "Settings", "Your robots, AI and voice server addresses and Studio's choices. Passwords and "
        "keys are in Windows Credential Manager (or your system's keyring), not here.",
        folder / "settings.json", "Until you change them", deletable=False)
    logs = [p for p in [folder / "app.log", *folder.glob("app.log.*"), folder / "daemon-swap.log"] if p.exists()]
    if logs:
        items.append({"id": "logs", "name": "Studio's logs", "what": "What Studio did and what went wrong, for "
                      "debugging; robot jobs too.", "path": str(folder), "bytes": sum(_size(p) for p in logs),
                      "kept": "24 hours", "deletable": True, "personal": False, "view": ["studio", "jobs"]})
    backups = folder / "backups"
    if backups.is_dir():
        for robot in sorted(p for p in backups.iterdir() if p.is_dir()):
            for b in sorted(p for p in robot.iterdir() if p.is_dir() and p.name != "conversation-app"):
                add(f"backup:{robot.name}/{b.name}", f"Robot software backup, {_when(b.name)}",
                    "A copy of the robot's software (and its saved Wi-Fi networks) from before an update, "
                    "to undo it. Can still hold what you deleted on the robot since: people, "
                    "timers, lists.", b, "Until you delete it")
            conv = robot / "conversation-app"
            for t in sorted(conv.glob("*.tar.gz")) if conv.is_dir() else []:
                add(f"convbackup:{robot.name}/{t.name}", f"Conversation app backup, {_when(t.name)}",
                    "The conversation app and its settings from before an update, including People Reachy "
                    "knows (their faceprints and what Reachy remembers about them) and "
                    "the calendar links. Can still hold what you deleted on the robot since.", t, "The last 5",
                    personal=True)
    add("downloads", "Downloads", "Robot software and conversation app installers, and the two face models "
        "(no personal data).", folder / "downloads", "Until you delete them")
    add("webview", "Studio window's cache", "Files the Studio window keeps to open faster (it is drawn by "
        "Windows' built-in web engine). No settings: deleting it changes nothing.", folder / "webview",
        "Until you delete it")
    return items


def delete_local(folder: Path, item_id: str) -> None:
    """Delete one thing from local_inventory()."""
    if item_id == "logs":
        delete_local_logs(folder)
        return
    kind, _, rest = item_id.partition(":")
    if rest:  # "backup:<robot>/<its folder>" or "convbackup:<robot>/<its file>", as local_inventory() names them
        parts = rest.split("/")
        if len(parts) != 2 or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts) or (
                parts[1] == "conversation-app" if kind == "backup" else not parts[1].endswith(".tar.gz")):
            raise ValueError(f"Nothing called {item_id!r} can be deleted.")
    base = folder / "backups"
    targets = {
        "backup": base / rest,
        "convbackup": base / rest.replace("/", "/conversation-app/", 1),
        "downloads": folder / "downloads",
        "webview": folder / "webview",
    }
    path = targets.get(kind if rest else item_id)
    if path is None:
        raise ValueError(f"Nothing called {item_id!r} can be deleted.")
    path = path.resolve()
    if folder.resolve() not in path.parents:
        raise ValueError("That isn't in Studio's folder.")
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
        meta = path.with_name(path.name.removesuffix(".tar.gz") + ".json")
        meta.unlink(missing_ok=True)


# ---------------------------------------------------------------- the robot

ROBOT_ITEMS: dict[str, dict[str, Any]] = {
    "people": {"name": "People Reachy knows", "path": f"{APP_DIR}/faces/people.json", "kept": "Until you delete them",
               "what": "Each person's name, faceprints (numbers worked out from a face, never pictures) and what "
               "Reachy remembers about them; messages waiting for them and what Reachy will ask them about (both "
               "deleted once said, or after 30 days). Manage them person by person in "
               "Conversation app, People Reachy knows.",
               "personal": True, "deletable": False},
    "calendar": {"name": "Calendar links", "path": f"{APP_DIR}/calendar.json", "kept": "Until you remove them",
                 "what": "The secret links Reachy reads your calendars with. The events themselves are read when "
                 "needed and never kept. Deleting removes the links from Studio too.",
                 "personal": True, "deletable": True},
    "heard": {"name": "Recordings of what Reachy heard", "path": f"{APP_DIR}/heard", "kept": "24 hours, last 10",
              "what": "Only while sound recording is switched on: the last few things Reachy heard, to check its mic.",
              "personal": True, "deletable": True},
    "oldmemory": {"name": "Old general memory", "path": f"{APP_DIR}/memory.v1.json", "kept": "Not used any more",
                  "what": "Facts about \"the user\" from before memories were kept per person.", "personal": True,
                  "deletable": True},
    "timers": {"name": "Timers, alarms and reminders", "path": AGENDA, "agenda": "items",
               "kept": "Until they have rung and been heard; repeating ones until you delete them",
               "what": "What you asked Reachy to remind you of, and when. See them on the Reachy tab.",
               "personal": True, "deletable": True},
    "lists": {"name": "Lists and notes", "path": AGENDA, "agenda": "lists", "kept": "Until you delete them",
              "what": "Your shopping, to-do and other lists. See them on the Reachy tab.",
              "personal": True, "deletable": True},
    "books": {"name": "Books and bookmarks", "path": f"{APP_DIR}/books", "kept": "Until you delete them",
              "what": "The books Reachy reads aloud, and the place in each. Delete them one by one on the Media tab.",
              "personal": True, "deletable": True},
    "settings": {"name": "Conversation app settings", "path": APP_DIR, "kept": "Until you change them",
                 "what": "The app's choices, personalities you made and the voice bridge settings (AI, speech and "
                 "voice server addresses and keys).", "personal": False, "deletable": False},
    "shell": {"name": "Command history", "path": ".bash_history", "kept": "Until deleted",
              "what": "Commands run on the robot over SSH (by you, Studio or support tools).",
              "personal": False, "deletable": True},
    "caches": {"name": "Caches", "path": ".cache", "kept": "Until deleted",
               "what": "Downloaded models and installers (speech detection, gestures). No personal data; "
               "deleting them means downloading again.", "personal": False, "deletable": True},
}


def _sudo(robot: Any, script: str) -> str:
    """Run *script* as root on the robot (the SSH password is sent on stdin, never logged)."""
    import io

    out = io.BytesIO()
    code, err = robot.exec_stream(f"sudo -S -p '' sh -c {shlex.quote(script)}", out,
                                  stdin_text=robot.password + "\n", timeout=120)
    text = out.getvalue().decode("utf-8", "replace") + err
    if code != 0:
        raise RuntimeError(f"The robot refused (exit {code}): {text.strip()[-300:]}")
    return text


def robot_log(robot: Any, grep: str = "", limit: int = 2000) -> list[str]:
    """The robot software's and the conversation app's log, last 24 hours."""
    cmd = f"journalctl -u reachy-mini-daemon --since -{KEEP_LOGS_H}h -o short-iso --no-pager -q"
    if grep:
        cmd += f" | grep -i -F -- {shlex.quote(grep)}"
    _code, out = robot.run(f"{cmd} | tail -n {int(limit)}", check=False, timeout=60)
    return out.splitlines()


def robot_inventory(robot: Any) -> dict[str, Any]:
    """What the robot keeps, with sizes, and whether its log is limited to 24 hours."""
    paths = " ".join(dict.fromkeys(shlex.quote(i["path"]) for i in ROBOT_ITEMS.values()))
    _c, du = robot.run(f"cd ~ && for p in {paths}; do [ -e \"$p\" ] && du -sb \"$p\"; done", check=False)
    sizes = {}
    for line in du.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[0].isdigit():
            sizes[parts[1].strip()] = int(parts[0])
    _c, people = robot.run(f"python3 -c \"import json;print(len(json.load(open('{APP_DIR}/faces/people.json'))"
                           ".get('people',[])))\" 2>/dev/null", check=False)
    _c, journal = robot.run("journalctl --disk-usage 2>/dev/null", check=False)
    _c, limit = robot.run(f"cat {JOURNALD_CONF} 2>/dev/null", check=False)
    _c, oldest = robot.run("journalctl -o short-iso --no-pager -q | head -n 1", check=False)
    _c, agenda = robot.run(f"python3 -c \"import json;a=json.load(open('{AGENDA}'));"
                           "print(len(a['items']),sum(map(len,a['lists'].values())))\" 2>/dev/null", check=False)
    counts = dict(zip(("items", "lists"), agenda.split(), strict=False))
    items = []
    for item_id, it in ROBOT_ITEMS.items():
        if "agenda" in it and counts.get(it["agenda"], "0") == "0":
            continue  # the robot's timers and lists share a file: show the ones that hold something
        if it["path"] in sizes:
            entry = {"id": item_id, **it, "bytes": sizes[it["path"]]}
            if item_id == "people" and people.strip().isdigit():
                entry["count"] = int(people.strip())
            items.append(entry)
    m = re.search(r"take up ([\d.]+\s*\w+)", journal)
    return {
        "items": items,
        "log": {"size": m.group(1) if m else "", "limited": limit.strip() == JOURNALD_TEXT.strip(),
                "oldest": oldest.strip()[:25]},
    }


def limit_robot_log(robot: Any) -> None:
    """Keep the robot's system log 24 hours (and delete what's older now)."""
    folder = PurePosixPath(JOURNALD_CONF).parent  # a robot path, also when Studio runs on Windows
    # (Studio 0.2.43-0.2.44 on Windows made a stray empty "etcsystemdjournald.conf.d" in the home folder.)
    _sudo(robot, "rmdir etcsystemdjournald.conf.d 2>/dev/null; "
          f"mkdir -p {folder} && printf %s {shlex.quote(JOURNALD_TEXT)} > {JOURNALD_CONF}"
          f" && systemctl restart systemd-journald && journalctl --rotate && journalctl --vacuum-time={KEEP_LOGS_H}h")


def ensure_robot_log_limit(robot: Any) -> bool:
    """Limit the robot's system log if it isn't yet (or not in today's way). Returns whether it changed."""
    _c, now = robot.run(f"cat {JOURNALD_CONF} 2>/dev/null", check=False)
    if now.strip() == JOURNALD_TEXT.strip():
        return False
    limit_robot_log(robot)
    return True


def delete_robot_log(robot: Any) -> None:
    """Delete the robot's system log now."""
    _sudo(robot, "journalctl --rotate && journalctl --vacuum-time=1s")


def delete_robot_item(robot: Any, item_id: str) -> None:
    """Delete one deletable thing from ROBOT_ITEMS."""
    it = ROBOT_ITEMS.get(item_id)
    if it is None or not it["deletable"]:
        raise ValueError(f"{item_id!r} can't be deleted here.")
    if "agenda" in it:
        # The robot software holds these too, and would write them back: it deletes them itself.
        # (On the robot no access token is needed.)
        _c, out = robot.run("curl -s -m 10 -o /dev/null -w '%{http_code}' -X DELETE "
                            f"http://127.0.0.1:8000/api/agenda/{it['agenda']}", check=False)
        if out.strip()[-3:] != "200":
            raise RuntimeError("The robot software didn't answer; try again when it runs.")
        return
    robot.run(f"cd ~ && rm -rf -- {shlex.quote(it['path'])}", timeout=120)


def cutoff_text(now: datetime | None = None) -> str:
    """When logs older than now are deleted from, for showing."""
    return f"{((now or datetime.now()) - timedelta(hours=KEEP_LOGS_H)):%Y-%m-%d %H:%M}"
