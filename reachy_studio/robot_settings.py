"""The robot's own settings, with Studio's settings file as the master copy.

The robot keeps a copy of each (its software saves them, so it behaves the same
without Studio). Studio records every change it makes, and whenever it connects
it brings the robot's copy in line with its own; the first time, it takes in what
the robot has.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Item:
    """One setting: where the robot shows it, and how to set it."""

    label: str
    get_path: str
    read: Callable[[dict[str, Any]], Any]
    set_method: str
    set_path: str
    body: Callable[[Any], dict[str, Any]]


IDLE_KEYS = ("enabled", "breathing", "look_around", "antennas", "moves", "pace", "start_after_s", "time_limit_min")


def _idle(j: dict[str, Any]) -> dict[str, Any]:
    settings = j.get("settings") or {}
    return {k: settings[k] for k in IDLE_KEYS if k in settings}


ITEMS: dict[str, Item] = {
    "idle": Item("idle behaviours", "idle", _idle, "PUT", "idle", lambda v: dict(v)),
    "tracking_rate": Item("how closely it follows faces", "media/tracking/rate", lambda j: j.get("rate"),
                          "POST", "media/tracking/rate", lambda v: {"rate": v}),
    "wobbling": Item("moving its head while it talks", "media/wobbling", lambda j: j.get("enabled"),
                     "POST", "media/wobbling", lambda v: {"enabled": v}),
    "startup_volume": Item("start-up volume", "volume/startup", lambda j: j.get("volume"),
                           "POST", "volume/startup", lambda v: {"volume": v}),
    "microphone": Item("microphone level", "volume/microphone/current", lambda j: j.get("volume"),
                       "POST", "volume/microphone/set", lambda v: {"volume": v}),
    "startup_app": Item("what starts when it wakes", "apps/startup-app", lambda j: j.get("startup_app"),
                        "PUT", "apps/startup-app", lambda v: {"startup_app": v}),
    "telemetry": Item("telemetry", "telemetry", lambda j: j.get("enabled"),
                      "PUT", "telemetry", lambda v: {"enabled": v}),
}


def from_request(method: str, path: str, body: Any) -> tuple[str, Any] | None:
    """If a call to the robot changes one of these settings, return (key, new value)."""
    path = path.strip("/")
    for key, item in ITEMS.items():
        if item.set_method == method.upper() and item.set_path == path and isinstance(body, dict):
            if key == "idle":
                return key, {k: body[k] for k in IDLE_KEYS if k in body}
            field = next(iter(item.body(None)))
            if field in body:
                return key, body[field]
    return None


def same(key: str, master: Any, on_robot: Any) -> bool:
    """Whether the robot's copy already matches (idle: the keys Studio keeps)."""
    if key == "idle" and isinstance(master, dict) and isinstance(on_robot, dict):
        return all(on_robot.get(k) == v for k, v in master.items())
    return master == on_robot
