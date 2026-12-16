"""Is anything wrong with the robot? Its software's error, and motors reporting a fault.

The robot software checks its motors every second and writes faults to its log
("Motor 'stewart_3' hardware errors: ['Overheating Error']"); they aren't in its
REST API. Studio reads the last lines of that log through the robot's log
stream (``/api/logs/ws/daemon``) and keeps the recent faults.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import websockets

#: The robot's motors, as its software names them.
MOTORS = ("body_rotation", "stewart_1", "stewart_2", "stewart_3", "stewart_4", "stewart_5", "stewart_6",
          "right_antenna", "left_antenna")

_FAULT = re.compile(r"Motor '([a-z0-9_]+)' hardware errors: \[(.*)\]")
#: Faults older than this are history, not a problem now.
RECENT = timedelta(minutes=10)


def _when(line: str) -> datetime | None:
    """The time journalctl's ``short-iso`` output puts first, e.g. ``2026-12-16T06:50:01-0600``."""
    first = line.split(" ", 1)[0]
    try:
        t = datetime.fromisoformat(first)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def motor_faults(lines: list[str], now: datetime | None = None) -> dict[str, list[str]]:
    """Recent faults per motor from log lines (the newest report for each motor wins)."""
    now = now or datetime.now(timezone.utc)
    out: dict[str, list[str]] = {}
    for line in lines:
        m = _FAULT.search(line)
        if not m or m[1] not in MOTORS:
            continue
        t = _when(line)
        if t is not None and now - t > RECENT:
            continue
        out[m[1]] = [e.strip().strip("'\"") for e in m[2].split(",") if e.strip().strip("'\"")]
    return out


async def read_log(url: str, headers: dict[str, str], seconds: float = 2.0) -> list[str]:
    """The lines the robot's log stream sends in *seconds* (it starts with its last 100)."""
    lines: list[str] = []
    async with websockets.connect(url, additional_headers=headers, open_timeout=seconds,
                                  close_timeout=0.5, max_size=2**20) as ws:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while (left := end - loop.time()) > 0:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=left)
            except (asyncio.TimeoutError, websockets.ConnectionClosed):
                break
            text = msg.decode("utf-8", "replace") if isinstance(msg, bytes) else msg
            lines.extend(x for x in text.splitlines() if x.strip())
    return lines


def software_error(status: dict[str, Any] | None) -> str | None:
    """The robot software's own error from ``/api/daemon/status``, if any."""
    if not status:
        return None
    backend = status.get("backend_status") or {}
    return status.get("error") or (backend.get("error") if isinstance(backend, dict) else None)
