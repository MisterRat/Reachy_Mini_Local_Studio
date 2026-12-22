"""How many backups Studio keeps on this computer.

For the robot software and for the conversation app, each: the most recent
backup of each day there was a change, five in all. A backup that holds exactly
what the one before it held adds no change, so only the newer of the two is
kept: every distinct state stays, and the newest backup is never the one removed.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

KEEP = 5
PART_AGE_S = 24 * 3600  # an unfinished robot backup older than this is a leftover


@dataclass
class Kept:
    day: str  # YYYY-MM-DD
    when: str  # sortable
    signature: Callable[[], str]
    delete: Callable[[], None]


def choose(items: list[Kept], keep: int = KEEP) -> list[Kept]:
    """Return the items to delete: all but the latest of each day, days without a change, and beyond *keep*."""
    latest: dict[str, Kept] = {}
    drop = []
    for it in sorted(items, key=lambda i: i.when):
        if it.day in latest:
            drop.append(latest[it.day])
        latest[it.day] = it
    kept: list[Kept] = []
    last_sig = None
    for it in sorted(latest.values(), key=lambda i: i.when):
        sig = it.signature()
        if kept and sig == last_sig:
            drop.append(kept.pop())  # no change since the one before: the newer copy will do
        kept.append(it)
        last_sig = sig
    drop += kept[:-keep] if len(kept) > keep else []
    return drop


def _robot_signature(folder: Path) -> str:
    try:
        with gzip.open(folder / "files.json.gz", "rt", encoding="utf-8") as f:
            files = json.load(f)
    except (OSError, ValueError):
        return f"unreadable:{folder.name}"
    h = hashlib.sha256()
    for e in sorted(files, key=lambda e: e.get("path", "")):
        h.update(f"{e.get('path')}\0{e.get('type')}\0{e.get('sha256', e.get('target', ''))}\n".encode())
    return h.hexdigest()


def _app_signature(archive: Path) -> str:
    h = hashlib.sha256()
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = sorted((m for m in tar if m.name != "studio-conversation-backup.json"), key=lambda m: m.name)
            for m in members:
                h.update(m.name.encode() + b"\0")
                if m.isfile():
                    f = tar.extractfile(m)
                    h.update(hashlib.sha256(f.read() if f else b"").digest())
    except (tarfile.TarError, OSError, EOFError):
        return f"unreadable:{archive.name}"
    return h.hexdigest()


def prune_robot(root: Path, robot_id: str, log: Callable[[str], None] = lambda m: None) -> list[str]:
    """Apply the rule to this robot's robot software backups. Returns the names deleted."""
    from reachy_studio import robot_backup

    folder = robot_backup.robot_folder(root, robot_id)
    if not folder.is_dir():
        return []
    gone = []
    for d in folder.iterdir():  # unfinished leftovers (a failed or stopped backup)
        if d.is_dir() and d.name != "conversation-app" and not (d / "manifest.json").exists() \
                and time.time() - d.stat().st_mtime > PART_AGE_S:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(d.name)
    items = [Kept(day=b.name[:10], when=str(b.manifest.get("created") or b.name),
                  signature=lambda b=b: _robot_signature(b.folder),
                  delete=lambda b=b: shutil.rmtree(b.folder, ignore_errors=True))
             for b in robot_backup.list_local(root, robot_id) if b.verified]
    for it in choose(items):
        it.delete()
        gone.append(it.when)
    if gone:
        log(f"Kept the robot software backups to one a day with changes, {KEEP} in all "
            f"(removed {len(gone)}).")
    return gone


def prune_app(root: Path, robot_id: str, log: Callable[[str], None] = lambda m: None) -> list[str]:
    """Apply the rule to this robot's conversation app backups. Returns the names deleted."""
    from reachy_studio import robot_conversation

    def deleter(archive: Path) -> Callable[[], None]:
        def go() -> None:
            archive.unlink(missing_ok=True)
            archive.with_suffix("").with_suffix(".json").unlink(missing_ok=True)
        return go

    items = [Kept(day=b["name"][:10], when=str(b.get("created") or b["name"]),
                  signature=lambda a=Path(b["archive"]): _app_signature(a), delete=deleter(Path(b["archive"])))
             for b in robot_conversation.list_app_backups(root, robot_id)]
    gone = []
    for it in choose(items):
        it.delete()
        gone.append(it.when)
    if gone:
        log(f"Kept the conversation app backups to one a day with changes, {KEEP} in all "
            f"(removed {len(gone)}).")
    return gone
