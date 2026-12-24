"""The books on the robot: list, add, delete (over SSH, so also while the conversation app is stopped)."""

from __future__ import annotations

import io
import json
import shlex
from typing import Any

from reachy_studio import daemon_swap
from reachy_studio.robot_conversation import APPS_VENV, INSTANCE

FOLDER = f"{INSTANCE}/books"

# Reads {"home", "folder", "add": book or None, "delete": id or None} on stdin; prints the books there then.
_BOOKS = r"""
import json, os, re, shutil, sys
from pathlib import Path
req = json.load(sys.stdin)
folder = Path(req["home"]) / req["folder"]
marks_file = folder / "bookmarks.json"

def marks():
    try:
        return json.loads(marks_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

def write(path, data):
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)

def path_of(book_id):
    if not re.fullmatch(r"[0-9a-f]{8,32}", book_id):
        raise SystemExit("not a book id")
    return folder / (book_id + ".json")

if req.get("add"):
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < 300_000_000:
        print(json.dumps({"error": "The robot's storage is almost full."})); raise SystemExit
    write(path_of(req["add"]["id"]), req["add"])
if req.get("delete"):
    path_of(req["delete"]).unlink(missing_ok=True)
    kept = {k: v for k, v in marks().items() if k != req["delete"]}
    if marks_file.exists():
        write(marks_file, kept)
out, at = [], marks()
for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
    if path == marks_file:
        continue
    try:
        book = json.loads(path.read_text(encoding="utf-8"))
        chapters = book["chapters"]
        mark = at.get(path.stem) or {}
        out.append({"id": path.stem, "bytes": path.stat().st_size, "chapters": len(chapters),
                    "chapter": mark.get("chapter", -1) + 1, "read_at": mark.get("at", 0),
                    **{k: str(book.get(k) or "") for k in ("title", "author", "series")}})
    except (OSError, ValueError, KeyError, TypeError):
        out.append({"id": path.stem, "bytes": path.stat().st_size, "chapters": 0, "chapter": 0, "read_at": 0,
                    "title": path.name + " (damaged)", "author": "", "series": ""})
print(json.dumps({"books": sorted(out, key=lambda b: (-b["read_at"], b["title"].casefold()))}))
"""


def books(robot: Any, add: dict[str, Any] | None = None, delete: str | None = None) -> list[dict[str, Any]]:
    """Return the books on the robot, after adding or deleting one."""
    req = {"home": robot.home(), "folder": FOLDER, "add": add, "delete": delete}
    buf = io.BytesIO()
    code, _err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_BOOKS)}", buf,
                                   stdin_text=json.dumps(req), timeout=180)
    try:
        answer = json.loads(buf.getvalue().decode().strip().splitlines()[-1]) if code == 0 else {}
    except (ValueError, IndexError):
        answer = {}
    if "books" not in answer:
        raise daemon_swap.SwapError(answer.get("error") or f"Couldn't reach the books on the robot (exit {code}).")
    return list(answer["books"])
