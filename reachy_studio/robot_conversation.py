"""The conversation app on the robot: what's installed, install ours, its settings.

The conversation runs on the robot (decision 25): our fork of Pollen's
``reachy_mini_conversation_app``. It keeps Pollen's package name, so the daemon
finds it the same way (an entry point in the apps environment) and can start it
when an antenna is touched.

* install: the release's wheel, downloaded and checked on this computer
  (:func:`fetch_wheel`), copied to the robot and installed into the apps
  environment over Pollen's copy. A fresh full backup is made first (server).
* settings: the app reads ``~/.config/reachy_mini/conversation_app/.env`` at
  start and ``settings.json`` (what its own page saved) on top. Studio keeps the
  keys it manages in the ``.env`` and the voice server in both, so its choice
  wins; everything else (personalities, voices, memory…) stays on the app's
  own settings page.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
from pathlib import Path
from typing import Any, Callable

import httpx

from reachy_studio import daemon_swap
from reachy_studio.conversation_version import CONVERSATION_REF, CONVERSATION_REPO

APP = "reachy_mini_conversation_app"
APPS_VENV = daemon_swap.APPS_VENV
INSTANCE = ".config/reachy_mini/conversation_app"  # in the robot user's home
SETTINGS_PAGE_PORT = 7860
DEFAULT_VOICE_URL = "ws://127.0.0.1:8765/v1/realtime"
# The conversation app's built-in voice server (its voice_bridge.py), on the robot itself.
BRIDGE_PORT = 8770
BRIDGE_URL = f"ws://127.0.0.1:{BRIDGE_PORT}/v1"
BRIDGE_FIELDS = ("llm_url", "llm_key", "llm_model", "stt_url", "stt_key", "stt_model",
                 "tts_url", "tts_key", "tts_model", "tts_voice")

# Studio's fields -> the app's environment variables (in the instance .env).
ENV_KEYS: dict[str, str] = {
    "voiceUrl": "HF_REALTIME_WS_URL",
    "nameMode": "REACHY_MINI_NAME_MODE",
    "nameListener": "REACHY_MINI_NAME_LISTENER",
    "name": "REACHY_MINI_NAME",
    "followUpSeconds": "REACHY_MINI_NAME_FOLLOW_UP_SECONDS",
    "searchUrl": "REACHY_MINI_SEARCH_URL",
    "weatherUrl": "REACHY_MINI_WEATHER_URL",
    "weatherLocation": "REACHY_MINI_WEATHER_LOCATION",
    "weatherPlace": "REACHY_MINI_WEATHER_PLACE",
    "weatherUnits": "REACHY_MINI_WEATHER_UNITS",
    "weatherGeocodingUrl": "REACHY_MINI_WEATHER_GEOCODING_URL",
    "speakFirst": "REACHY_MINI_SPEAK_FIRST",
    "quietHours": "REACHY_MINI_QUIET_HOURS",
    "briefing": "REACHY_MINI_BRIEFING",
    "followUps": "REACHY_MINI_FOLLOW_UPS",
    "activities": "REACHY_MINI_ACTIVITIES",
    "householdOnly": "REACHY_MINI_HOUSEHOLD_ONLY",
    "newsFeeds": "REACHY_MINI_NEWS_FEEDS",
    "timezone": "TZ",
}
BOOL_FIELDS = {"nameMode", "nameListener", "speakFirst", "briefing", "followUps", "activities"}
HOUSEHOLD_AREAS = ("calendar", "lists", "timers")  # what can be for the household only; the default: calendar
ON_UNLESS_SAID = {"speakFirst", "nameListener"}  # switches that are on when nothing was ever chosen
_QUIET = re.compile(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d")

# Run on the robot with the apps environment's Python.
_PROBE = r"""
import json, importlib.metadata as md, importlib.util as iu
try:
    v = md.version("reachy_mini_conversation_app")
except md.PackageNotFoundError:
    print(json.dumps({"installed": False})); raise SystemExit
spec = iu.find_spec("reachy_mini_conversation_app.local_first")
print(json.dumps({"installed": True, "version": v, "ours": spec is not None}))
"""

# Reads JSON {"read": bool, "values": {...}, "home": "..."} on stdin; prints the current values.
_SETTINGS = r"""
import json, os, sys
from pathlib import Path
req = json.load(sys.stdin)
keys = req["keys"]
folder = Path(req["home"]) / req["instance"]
env_path, json_path = folder / ".env", folder / "settings.json"
lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []

def parse(line):
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        return None, None
    k, _, v = s.partition("=")
    k = k.strip().removeprefix("export ").strip()
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return k, v

current = {}
for line in lines:
    k, v = parse(line)
    if k in keys.values():
        current[k] = v
saved = {}
if json_path.exists():
    try:
        saved = json.loads(json_path.read_text(encoding="utf-8")) or {}
    except ValueError:
        saved = {}

bridge_path = folder / "voice_bridge.json"
bridge = {}
if bridge_path.exists():
    try:
        bridge = json.loads(bridge_path.read_text(encoding="utf-8")) or {}
    except ValueError:
        bridge = {}
if req.get("bridge") is not None:
    folder.mkdir(parents=True, exist_ok=True)
    # A key left out (None) keeps the one already on the robot.
    bridge.update({k: v for k, v in req["bridge"].items() if v is not None})
    tmp = bridge_path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # it holds API keys
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(bridge, indent=2, sort_keys=True) + "\n")
    tmp.replace(bridge_path)

values = req.get("values")
if values is not None:
    folder.mkdir(parents=True, exist_ok=True)
    managed = set(keys.values())
    kept = [l for l in lines if parse(l)[0] not in managed and l.strip() != "# Set by Reachy Mini Local Studio"]
    while kept and not kept[-1].strip():
        kept.pop()
    block = ["", "# Set by Reachy Mini Local Studio"] if kept else ["# Set by Reachy Mini Local Studio"]
    for field, env in keys.items():
        v = values.get(field)
        if v is None or v == "":
            continue
        v = str(v).replace("\n", " ").replace('"', "")
        block.append(f'{env}="{v}"')
    if values.get("voiceUrl"):
        block.append('HF_REALTIME_CONNECTION_MODE="local"')
    tmp = env_path.with_suffix(".tmp")
    tmp.write_text("\n".join(kept + block) + "\n", encoding="utf-8")
    tmp.replace(env_path)
    # What the app's own page saved wins over the .env: keep the voice server there too.
    if values.get("voiceUrl"):
        saved.update({"hf_connection_mode": "local", "hf_ws_url": values["voiceUrl"]})
        saved.setdefault("version", 1)
        t = json_path.with_suffix(".tmp")
        t.write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        t.replace(json_path)
    current = {keys[f]: str(values[f]) for f in keys if values.get(f) not in (None, "")}
out = {f: current.get(env, "") for f, env in keys.items()}
if saved.get("hf_ws_url") and saved.get("hf_connection_mode", "local") == "local":
    out["voiceUrl"] = saved["hf_ws_url"]
out["voiceMode"] = saved.get("hf_connection_mode") or current.get("HF_REALTIME_CONNECTION_MODE") or ""
builtin = bool(bridge.get("enabled")) and out.get("voiceUrl", "").startswith(req["bridge_url"])
out["voiceSource"] = "builtin" if builtin else "server"
out["facesEnabled"] = bool(saved.get("faces_enabled"))
if builtin:
    out["voiceUrl"] = ""
print(json.dumps(out))
"""


MARKER = f"{INSTANCE}/.studio-release"  # which of our releases Studio installed


def installed(robot: Any) -> dict[str, Any]:
    """{"installed", "version", "ours", "release"} for the robot's conversation app."""
    code, out = robot.run(f"{APPS_VENV}/bin/python -c {shlex.quote(_PROBE)}", check=False)
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise daemon_swap.SwapError(f"Couldn't check the conversation app (exit {code}):\n{out[-400:]}") from None
    if data.get("ours"):
        _, rel = robot.run(f"cat {shlex.quote(robot.home() + '/' + MARKER)} 2>/dev/null", check=False)
        data["release"] = rel.strip().splitlines()[-1] if rel.strip() else ""
    return data


def _settings_call(robot: Any, values: dict[str, Any] | None,
                   bridge: dict[str, Any] | None = None) -> dict[str, Any]:
    req = {"keys": ENV_KEYS, "instance": INSTANCE, "home": robot.home(), "values": values,
           "bridge": bridge, "bridge_url": BRIDGE_URL}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_SETTINGS)}", buf,
                                  stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't {'save' if values is not None else 'read'} the "
                                    f"conversation settings (exit {code}):\n{err[-400:]}")
    data = json.loads(buf.getvalue().decode().strip().splitlines()[-1])
    for f in BOOL_FIELDS:
        said = str(data.get(f, "")).strip().lower()
        data[f] = said in {"1", "true", "yes", "on"} or (not said and f in ON_UNLESS_SAID)
    return data


def read_settings(robot: Any) -> dict[str, Any]:
    return _settings_call(robot, None)


def clean_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Keep known fields, as strings ("true"/"false" for switches)."""
    out: dict[str, Any] = {}
    for field in ENV_KEYS:
        v = values.get(field)
        if field in BOOL_FIELDS:
            missing = v in (None, "") and field in ON_UNLESS_SAID
            out[field] = "true" if missing or v in (True, "true", "1", 1) else "false"
        elif field == "followUpSeconds":
            try:
                out[field] = str(max(0, min(120, int(float(v))))) if v not in (None, "") else ""
            except (TypeError, ValueError):
                raise daemon_swap.SwapError("Follow-up window: a number of seconds, please.") from None
        else:
            out[field] = str(v or "").strip()
    if out["quietHours"] and not _QUIET.fullmatch(out["quietHours"]):
        raise daemon_swap.SwapError("Quiet hours: choose both a start and an end, or neither.")
    only = [a.strip() for a in (out["householdOnly"] or "calendar").split(",") if a.strip()]
    if not set(only) <= {*HOUSEHOLD_AREAS, "none"}:
        raise daemon_swap.SwapError("Only for the household: calendar, lists or timers.")
    out["householdOnly"] = ",".join(a for a in HOUSEHOLD_AREAS if a in only) or "none"
    feeds = out["newsFeeds"].split()
    if len(feeds) > 10 or not all(f.startswith(("https://", "http://")) and '"' not in f for f in feeds):
        raise daemon_swap.SwapError("News sources: up to 10 addresses that start with https://, one on each line.")
    out["newsFeeds"] = " ".join(feeds)
    if out["weatherUnits"] not in ("", "celsius", "fahrenheit"):
        raise daemon_swap.SwapError("Weather units: celsius or fahrenheit.")
    if out["weatherLocation"]:
        try:
            lat, lon = (float(x) for x in out["weatherLocation"].split(","))
        except ValueError:
            lat = lon = 999.0
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise daemon_swap.SwapError("Weather coordinates: latitude,longitude, e.g. 48.85,2.35. "
                                        "Or find your place by country and postal code.")
    out["voiceSource"] = "builtin" if values.get("voiceSource") == "builtin" else "server"
    if out["voiceSource"] == "builtin":
        out["voiceUrl"] = BRIDGE_URL
    url = out.get("voiceUrl", "")
    if url and not url.startswith(("ws://", "wss://")):
        raise daemon_swap.SwapError("The voice server address starts with ws:// or wss://, e.g. "
                                    "ws://192.168.1.20:8765/v1/realtime")
    return out


def write_settings(robot: Any, values: dict[str, Any], servers: dict[str, Any] | None = None) -> dict[str, Any]:
    """Save the settings; with the built-in voice server, *servers* are the AI and voice servers it uses."""
    clean = clean_settings(values)
    if clean["voiceSource"] == "builtin":
        bridge: dict[str, Any] = {"enabled": True, "port": BRIDGE_PORT}
        bridge.update({k: (servers or {}).get(k) for k in BRIDGE_FIELDS})
    else:
        bridge = {"enabled": False}
    return _settings_call(robot, clean, bridge)


# Reads {"home", "file", "servers"} on stdin; writes what differs, only while the built-in voice is
# in use. Prints whether it changed anything, never the keys.
_SERVERS = r"""
import json, os, sys
from pathlib import Path
req = json.load(sys.stdin)
path = Path(req["home"]) / req["file"]
try:
    have = json.loads(path.read_text(encoding="utf-8")) or {}
except (OSError, ValueError):
    have = {}
want = {**have, **req["servers"]}
changed = bool(have.get("enabled")) and want != have
if changed:
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(json.dumps(want, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)
print("CHANGED" if changed else "SAME")
"""


def put_servers(robot: Any, servers: dict[str, Any]) -> bool:
    """Make the built-in voice use these AI and voice servers; True if the robot had others."""
    req = {"home": robot.home(), "file": f"{INSTANCE}/voice_bridge.json",
           "servers": {k: servers[k] for k in BRIDGE_FIELDS if servers.get(k) is not None}}
    buf = io.BytesIO()
    code, _err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_SERVERS)}", buf,
                                   stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't save the AI model and voice servers on the robot (exit {code}).")
    return "CHANGED" in buf.getvalue().decode()


# ------------------------------------------------------------------ calendars

MAX_CALENDARS = 10
CALENDAR_FILE = f"{INSTANCE}/calendar.json"  # the links: secrets, readable by the app only

# Reads {"home", "file", "links"} on stdin; writes the links if they differ. Prints whether it changed them.
_CALENDARS = r"""
import json, os, sys
from pathlib import Path
req = json.load(sys.stdin)
path = Path(req["home"]) / req["file"]
want = {"links": req["links"]}
try:
    have = json.loads(path.read_text(encoding="utf-8"))
except (OSError, ValueError):
    have = {"links": []}
if have != want:
    if want["links"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(want, f)
        tmp.replace(path)
    else:
        path.unlink(missing_ok=True)
print("CHANGED" if have != want else "SAME")
"""


def clean_calendar(name: str, url: str) -> dict[str, str]:
    """Check a calendar link: {"name", "url"}."""
    name, url = " ".join(name.split())[:60], url.strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not re.fullmatch(r"https?://[^\s/]+/\S+", url) or len(url) > 1000:
        raise daemon_swap.SwapError("Paste the calendar's whole link; it starts with https:// or webcal://.")
    return {"name": name, "url": url}


def put_calendars(robot: Any, links: list[dict[str, str]]) -> bool:
    """Make the robot's calendar links these; True if they were different. (Sent on stdin, never logged.)"""
    req = {"home": robot.home(), "file": CALENDAR_FILE, "links": links}
    buf = io.BytesIO()
    code, _err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_CALENDARS)}", buf,
                                   stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't save the calendar links on the robot (exit {code}).")
    return "CHANGED" in buf.getvalue().decode()


# ------------------------------------------------------------------ global system prompt

GLOBAL_PROMPT_FILE = f"{INSTANCE}/global_prompt.txt"  # goes before every personality's own instructions

# Reads {"home", "file", "text"} on stdin; writes the text if it differs. Prints whether it changed it.
_GLOBAL_PROMPT = r"""
import json, sys
from pathlib import Path
req = json.load(sys.stdin)
path, want = Path(req["home"]) / req["file"], req["text"]
have = path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""
if have != want:
    if want:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(want + "\n", encoding="utf-8")
        tmp.replace(path)
    else:
        path.unlink(missing_ok=True)
print("CHANGED" if have != want else "SAME")
"""


def put_global_prompt(robot: Any, text: str) -> bool:
    """Make the robot's global system prompt this one; True if it was different."""
    req = {"home": robot.home(), "file": GLOBAL_PROMPT_FILE, "text": text.replace("\r\n", "\n").strip()}
    buf = io.BytesIO()
    code, _err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_GLOBAL_PROMPT)}", buf,
                                   stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't save the global system prompt on the robot (exit {code}).")
    return "CHANGED" in buf.getvalue().decode()


# ------------------------------------------------------------------ personalities

# The files the conversation app keeps the personalities you made in (inside its
# settings folder): Studio keeps the master copy of these, shared by all robots.
PERSONALITY_FOLDER = "user_personalities"
PERSONALITY_FILES = ("profile_voices.json", "profile_toolsets.json")

# Reads {"home", "instance", "put", "startup", "op", "params"} on stdin. With "put", first makes
# the robot's personality files exactly Studio's; with "startup", sets the one it starts with.
# Then runs one of the app's own personality operations (it works with the app stopped) and
# prints the result, the files afterwards and the startup personality.
_PERSONALITIES = r"""
import json, logging, sys
from pathlib import Path
req = json.load(sys.stdin)
folder = Path(req["home"]) / req["instance"]
FOLDER, FILES = req["folder"], tuple(req["files"])
logging.disable(logging.WARNING)
from reachy_mini_conversation_app.config import config
config.INSTANCE_PATH = folder
from reachy_mini_conversation_app.personality_routes import PersonalityOps, RouteError
from reachy_mini_conversation_app.startup_settings import read_startup_settings, write_startup_settings

def ours(rel):
    parts = Path(rel).parts
    return ".." not in parts and (rel in FILES or (len(parts) >= 3 and parts[0] == FOLDER))

put = req.get("put")
if put is not None:
    keep = {rel for rel in put if ours(rel)}
    root = folder / FOLDER
    if root.is_dir():
        for p in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            rel = p.relative_to(folder).as_posix()
            if p.is_file() and rel not in keep:
                p.unlink()
            elif p.is_dir() and not any(p.iterdir()):
                p.rmdir()
    for name in FILES:
        if name not in keep and (folder / name).exists():
            (folder / name).unlink()
    for rel in sorted(keep):
        t = folder / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        if not t.is_file() or t.read_text(encoding="utf-8", errors="replace") != put[rel]:
            t.write_text(put[rel], encoding="utf-8")
if req.get("startup") is not None:
    pick = req["startup"]
    write_startup_settings(folder, profile=None if pick in ("", "default") else pick)

def persist(p):
    write_startup_settings(folder, profile=p)

ops = PersonalityOps(None, lambda: None, persist_personality=persist, persist_default_personality=persist,
                     get_persisted_personality=lambda: read_startup_settings(folder).profile)
op, params = req.get("op") or "all", req.get("params") or {}
result, error = None, None
try:
    if op == "save":
        result = ops.save(params)
    elif op == "delete":
        result = ops.delete(str(params.get("name") or ""))
    elif op == "start_with":
        result = ops.set_default(str(params.get("name") or ""))
    out = ops.get_all()
    if result:
        out["done"] = result
    result = out
except RouteError as e:
    error = e.message if e.message != e.reason else e.reason.replace("_", " ")

files = {}
root = folder / FOLDER
for p in sorted(root.rglob("*")) if root.is_dir() else []:
    if p.is_file() and not p.name.startswith("."):
        try:
            files[p.relative_to(folder).as_posix()] = p.read_text(encoding="utf-8")
        except UnicodeError:
            pass
for name in FILES:
    if (folder / name).is_file():
        files[name] = (folder / name).read_text(encoding="utf-8")
# The voice each personality really talks with (Pollen's name voices only its own server has).
voices = {}
try:
    from reachy_mini_conversation_app.profile_voices import read_profile_voice
    for p in (result or {}).get("personalities", []):
        voices[p["name"]] = read_profile_voice(p["name"], folder) or ""
except Exception:
    voices = None  # an app without this: Studio goes by the list above
print(json.dumps({"result": result, "error": error, "files": files, "voices": voices,
                  "startup": read_startup_settings(folder).profile or "default"}))
"""


def profile_ok(text: str) -> bool:
    """Whether a personality's profile.md is whole (front matter opened and closed with +++)."""
    lines = [ln.strip() for ln in text.splitlines()]
    return bool(lines) and lines[0] == "+++" and "+++" in lines[1:]


def personalities(robot: Any, op: str = "all", params: dict[str, Any] | None = None,
                  put: dict[str, str] | None = None, startup: str | None = None) -> dict[str, Any]:
    """Run a personality operation on the robot, after making its copy match *put* and *startup*.

    Returns {"result": the app's personalities (as its "personalities.all"), "error",
    "files": the robot's personality files afterwards, "startup", "voices": the voice
    each one talks with ("" = the general one)}.
    """
    req = {"home": robot.home(), "instance": INSTANCE, "folder": PERSONALITY_FOLDER,
           "files": list(PERSONALITY_FILES), "put": put, "startup": startup, "op": op, "params": params or {}}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_PERSONALITIES)}", buf,
                                  stdin_text=json.dumps(req), timeout=90)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't reach the personalities on the robot (exit {code}):\n{err[-400:]}")
    out = json.loads(buf.getvalue().decode().strip().splitlines()[-1])
    if out.get("voices") is None:
        out["voices"] = {p["name"]: "" if p.get("uses_default_voice") else str(p.get("voice") or "")
                         for p in (out.get("result") or {}).get("personalities", [])}
    return out


# ------------------------------------------------------------------ personality icons

ICON_FILE = "avatar.svg"  # in a personality's folder: its own picture
MAX_ICON = 700_000
# The only kind of picture Studio makes: a PNG inside an SVG. Nothing in it can run.
_ICON = re.compile(r'<svg xmlns="http://www\.w3\.org/2000/svg" viewBox="0 0 512 512"><image width="512" height="512" '
                   r'href="data:image/png;base64,[A-Za-z0-9+/]+={0,2}"/></svg>')

# Reads {"home", "instance", "names": [...]}; prints {name: svg}.
_ICONS = r"""
import json, logging, sys
from pathlib import Path
req = json.load(sys.stdin)
logging.disable(logging.WARNING)
from reachy_mini_conversation_app.config import config
config.INSTANCE_PATH = Path(req["home"]) / req["instance"]
from reachy_mini_conversation_app.avatars import read_avatar_svg
print(json.dumps({n: read_avatar_svg(n) or "" for n in req["names"]}))
"""


def icon_ok(svg: str) -> bool:
    """Whether *svg* is a picture as Studio's own page makes them."""
    return len(svg) <= MAX_ICON and _ICON.fullmatch(svg) is not None


def personality_icons(robot: Any, names: list[str]) -> dict[str, str]:
    """Return the pictures (SVG) the conversation app has for these personalities."""
    req = {"home": robot.home(), "instance": INSTANCE, "names": names}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_ICONS)}", buf,
                                  stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't read the personalities' pictures (exit {code}):\n{err[-300:]}")
    out = json.loads(buf.getvalue().decode().strip().splitlines()[-1])
    return {str(k): str(v) for k, v in out.items() if v}


# ------------------------------------------------------------------ the app's own settings file

APP_SETTINGS_FILE = "settings.json"  # language, gestures, camera, face recognition… (the app's UI choices)

# Reads {"home", "instance", "file", "put"}; with "put", replaces the file's contents (atomically).
# Prints what the file holds afterwards ({} when there is none).
_APP_SETTINGS = r"""
import json, sys
from pathlib import Path
req = json.load(sys.stdin)
path = Path(req["home"]) / req["instance"] / req["file"]
put = req.get("put")
if put is not None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".studio-tmp")
    tmp.write_text(json.dumps(put, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
try:
    held = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
except ValueError:
    held = {}
print(json.dumps(held if isinstance(held, dict) else {}))
"""


def app_settings(robot: Any, put: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read the conversation app's own settings file on the robot (after replacing it with *put*)."""
    req = {"home": robot.home(), "instance": INSTANCE, "file": APP_SETTINGS_FILE, "put": put}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_APP_SETTINGS)}", buf,
                                  stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't reach the conversation app's settings (exit {code}):\n{err[-300:]}")
    out = json.loads(buf.getvalue().decode().strip().splitlines()[-1])
    return out if isinstance(out, dict) else {}


# ------------------------------------------------------------------ install


def release_wheel(ref: str = CONVERSATION_REF, client: httpx.Client | None = None) -> dict[str, str]:
    """{"name", "url", "sha256"} of the wheel attached to the fork release *ref*."""
    api = f"https://api.github.com/repos/{CONVERSATION_REPO}/releases/tags/{ref}"
    c = client or httpx.Client(timeout=30, follow_redirects=True)
    try:
        r = c.get(api, headers={"Accept": "application/vnd.github+json"})
    except httpx.HTTPError as e:
        raise daemon_swap.SwapError(f"Couldn't reach GitHub to get the conversation app: {e}") from e
    if r.status_code != 200:
        raise daemon_swap.SwapError(f"GitHub has no release {ref} of the conversation app "
                                    f"(HTTP {r.status_code}).")
    for a in r.json().get("assets", []):
        if a.get("name", "").endswith(".whl"):
            digest = str(a.get("digest") or "")
            return {"name": a["name"], "url": a["browser_download_url"],
                    "sha256": digest.removeprefix("sha256:")}
    raise daemon_swap.SwapError(f"Release {ref} of the conversation app has no installable file "
                                "attached yet.")


def fetch_wheel(folder: Path, emit: Callable[[str], None], ref: str = CONVERSATION_REF,
                client: httpx.Client | None = None) -> Path:
    """Download (or reuse) the release wheel into *folder*, checked against GitHub's SHA-256."""
    info = release_wheel(ref, client)
    folder = folder / ref
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / info["name"]
    if path.exists() and info["sha256"] and _sha256(path) == info["sha256"]:
        emit(f"Using the downloaded {info['name']} ({ref}).")
        return path
    emit(f"Downloading the conversation app {ref} from GitHub …")
    c = client or httpx.Client(timeout=120, follow_redirects=True)
    try:
        r = c.get(info["url"])
    except httpx.HTTPError as e:
        raise daemon_swap.SwapError(f"Download failed: {e}") from e
    if r.status_code != 200:
        raise daemon_swap.SwapError(f"Download failed (HTTP {r.status_code}).")
    data = r.content
    got = hashlib.sha256(data).hexdigest()
    if info["sha256"] and got != info["sha256"]:
        raise daemon_swap.SwapError("The downloaded file doesn't match GitHub's fingerprint; not installing it.")
    path.write_bytes(data)
    emit(f"Downloaded {info['name']} ({len(data) // 1024} KB), fingerprint checked.")
    return path


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def install(robot: Any, wheel: Path, emit: Callable[[str], None]) -> dict[str, Any]:
    """Install *wheel* into the robot's apps environment, over whatever is there."""
    before = installed(robot)
    if before.get("installed"):
        emit(f"Now on the robot: {'our' if before.get('ours') else 'Pollen’s'} conversation app "
             f"{before.get('version')}.")
    folder = f"{robot.home()}/.studio-conversation"
    remote = f"{folder}/{wheel.name}"
    robot.run(f"mkdir -p {shlex.quote(folder)}")
    emit("Copying it to the robot …")
    robot.upload(str(wheel), remote)
    pip = f"{APPS_VENV}/bin/python -m pip"
    emit("Installing it in the robot's apps environment (a minute or two) …")
    # Same dependencies as Pollen's app: replace the app only, then check.
    robot.run(f"{pip} install --disable-pip-version-check --force-reinstall --no-deps "
              f"{shlex.quote(remote)}", timeout=900)
    code, out = robot.run(f"{pip} check --disable-pip-version-check", check=False, timeout=300)
    if code != 0 and APP in out:
        emit("It needs packages the robot doesn't have yet; installing them (needs internet) …")
        robot.run(f"{pip} install --disable-pip-version-check {shlex.quote(remote)}", timeout=1800)
    robot.run(f"rm -rf {shlex.quote(folder)}", check=False)
    marker = f"{robot.home()}/{MARKER}"
    robot.run(f"mkdir -p {shlex.quote(str(Path(marker).parent))} && "
              f"echo {shlex.quote(wheel.parent.name)} > {shlex.quote(marker)}", check=False)
    now = installed(robot)
    if not (now.get("installed") and now.get("ours")):
        raise daemon_swap.SwapError("The install finished but the robot doesn't report our conversation "
                                    "app. Your backup can put things back (Backups, Restore).")
    emit(f"Installed our conversation app {now['version']} ({wheel.parent.name}).")
    return now


# Finds Pollen's own copy of the app in the robot's factory copies (/restore), for
# going back without the internet. Prints JSON {"site": ..., "version": ...} or {}.
_FACTORY = r"""
import glob, json, os
best = {}
for info in sorted(glob.glob("/restore/**/reachy_mini_conversation_app-*.dist-info", recursive=True)):
    site = os.path.dirname(info)
    if os.path.isdir(os.path.join(site, "reachy_mini_conversation_app")) and not os.path.exists(
            os.path.join(site, "reachy_mini_conversation_app", "local_first.py")):
        version = os.path.basename(info)[len("reachy_mini_conversation_app-"):-len(".dist-info")]
        best = {"site": site, "info": info, "version": version}
print(json.dumps(best))
"""


def install_pollen(robot: Any, emit: Callable[[str], None]) -> dict[str, Any]:
    """Put Pollen's own conversation app back in the robot's apps environment.

    From the robot's factory copy when it has one (no internet needed), otherwise
    Pollen's package for the same version (needs internet). Your settings,
    personalities and memories stay; only the app's code changes.
    """
    before = installed(robot)
    if before.get("installed") and not before.get("ours"):
        emit(f"The robot already has Pollen's conversation app {before.get('version')}.")
        return before
    pip = f"{APPS_VENV}/bin/python -m pip"
    _, out = robot.run(f"{APPS_VENV}/bin/python -c {shlex.quote(_FACTORY)}", check=False)
    try:
        factory = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        factory = {}
    site_code = "import sysconfig; print(sysconfig.get_paths()['purelib'])"
    _, site = robot.run(f"{APPS_VENV}/bin/python -c {shlex.quote(site_code)}")
    site = site.strip().splitlines()[-1]
    if factory.get("site"):
        emit(f"Using the robot's factory copy of Pollen's conversation app {factory['version']} …")
        robot.run(f"{pip} uninstall --disable-pip-version-check -y {APP}", check=False, timeout=300)
        src_pkg = f"{factory['site']}/reachy_mini_conversation_app"
        robot.run(f"cp -a {shlex.quote(src_pkg)} {shlex.quote(factory['info'])} {shlex.quote(site)}/",
                  timeout=300)
    else:
        version = str(before.get("version") or "").split("+")[0]
        spec = f"{APP}=={version}" if version else APP
        emit(f"No factory copy on the robot; installing Pollen's package {spec} (needs internet) …")
        robot.run(f"{pip} install --disable-pip-version-check --force-reinstall --no-deps {shlex.quote(spec)}",
                  timeout=900)
    robot.run(f"rm -f {shlex.quote(robot.home() + '/' + MARKER)}", check=False)
    now = installed(robot)
    if not now.get("installed") or now.get("ours"):
        raise daemon_swap.SwapError("Pollen's conversation app didn't come back. Your backup can put things "
                                    "back (Backups, Restore).")
    emit(f"Pollen's conversation app {now['version']} is back.")
    return now


# ---------------------------------------------------------------- small backups of the app alone
#
# Updating the conversation app only replaces its own files (pip --no-deps) and may
# change its settings, so before that a backup of just those is enough: the
# package's installed files and its settings folder (the face models are left out:
# Studio can copy them again). A few MB, not a whole-robot backup.

APP_BACKUPS = "conversation-app"  # folder in this robot's backup folder on this computer

_PACK = r"""
import io, json, sys, tarfile, hashlib, importlib.metadata as md
from pathlib import Path
req = json.load(sys.stdin)
home = Path(req["home"])
out = Path(req["out"])
paths = []
try:
    dist = md.distribution(req["package"])
    version = dist.version
    for f in dist.files or []:
        p = Path(dist.locate_file(f)).resolve()
        if p.is_file():
            paths.append(p)
except md.PackageNotFoundError:
    version = None
instance = home / req["instance"]
if instance.is_dir():
    for p in sorted(instance.rglob("*")):
        if p.is_file() and "faces/models" not in p.relative_to(instance).as_posix():
            paths.append(p)
marker = home / req["marker"]  # inside the settings folder, so already in the list
info = {"version": version, "release": marker.read_text().strip() if marker.is_file() else "",
        "files": len(paths)}
with tarfile.open(out, "w:gz") as tar:
    for p in paths:
        tar.add(str(p), arcname=str(p).lstrip("/"))
    data = json.dumps(info).encode()
    ti = tarfile.TarInfo("studio-conversation-backup.json")
    ti.size = len(data)
    tar.addfile(ti, io.BytesIO(data))
info["bytes"] = out.stat().st_size
info["sha256"] = hashlib.sha256(out.read_bytes()).hexdigest()
print(json.dumps(info))
"""

_UNPACK = r"""
import json, sys, shutil, tarfile, importlib.metadata as md
from pathlib import Path
req = json.load(sys.stdin)
archive = Path(req["archive"])
with tarfile.open(archive, "r:gz") as tar:
    names = [m for m in tar.getmembers() if m.name != "studio-conversation-backup.json"]
    for m in names:
        if m.name.startswith("/") or ".." in Path(m.name).parts or not m.isfile():
            raise SystemExit(f"refusing {m.name}")
    # The package's files as they are now go first (the ones it recorded as its own),
    # so a newer version leaves nothing behind.
    try:
        dist = md.distribution(req["package"])
        info_dir = None
        for f in dist.files or []:
            p = Path(dist.locate_file(f)).resolve()
            if p.parent.name.endswith(".dist-info"):
                info_dir = p.parent
            if p.is_file():
                p.unlink()
        if info_dir is not None and info_dir.is_dir():
            shutil.rmtree(info_dir)
    except md.PackageNotFoundError:
        pass
    if hasattr(tarfile, "data_filter"):
        tar.extractall("/", members=names, filter="data")
    else:
        tar.extractall("/", members=names)
print(json.dumps({"restored": len(names)}))
"""


def app_backups_folder(backups_root: Path, robot_id: str) -> Path:
    from reachy_studio import robot_backup

    return robot_backup.robot_folder(backups_root, robot_id) / APP_BACKUPS


def list_app_backups(backups_root: Path, robot_id: str) -> list[dict[str, Any]]:
    """This robot's conversation app backups on this computer, newest first."""
    folder = app_backups_folder(backups_root, robot_id)
    found = []
    for info_file in sorted(folder.glob("*.json"), reverse=True) if folder.is_dir() else []:
        try:
            info = json.loads(info_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        archive = info_file.with_suffix(".tar.gz")
        if archive.is_file():
            found.append({**info, "name": info_file.stem, "archive": str(archive)})
    return found


def backup_app(robot: Any, backups_root: Path, robot_id: str, emit: Callable[[str], None]) -> dict[str, Any]:
    """Back up the conversation app alone (its files and settings) to this computer, checked."""
    import hashlib
    import io
    import time

    remote = f"/tmp/studio-conversation-backup-{int(time.time())}.tar.gz"
    req = {"home": robot.home(), "instance": INSTANCE, "marker": MARKER, "package": APP, "out": remote}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_PACK)}", buf,
                                  stdin_text=json.dumps(req), timeout=300)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't back up the conversation app (exit {code}):\n{err[-300:]}")
    info = json.loads(buf.getvalue().decode().strip().splitlines()[-1])
    if not info.get("version"):
        robot.run(f"rm -f {shlex.quote(remote)}", check=False)
        emit("No conversation app on the robot yet: nothing to back up.")
        return info
    folder = app_backups_folder(backups_root, robot_id)
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y-%m-%d_%H%M%S") + f"_{info['version']}"
    archive = folder / f"{name}.tar.gz"
    with archive.open("wb") as f:
        robot.download(remote, 0, f.write)
    robot.run(f"rm -f {shlex.quote(remote)}", check=False)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != info["sha256"]:
        archive.unlink(missing_ok=True)
        raise daemon_swap.SwapError("The conversation app backup arrived damaged; nothing was changed.")
    info["created"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    (folder / f"{name}.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    emit(f"Backed up the conversation app {info['version']} and its settings "
         f"({max(1, info['bytes'] // 1024)} KB, checked).")
    from reachy_studio import backup_keep

    backup_keep.prune_app(backups_root, robot_id, emit)
    return info


def restore_app(robot: Any, backup: dict[str, Any], emit: Callable[[str], None]) -> dict[str, Any]:
    """Put a conversation app backup back on the robot: that version of the app and its settings."""
    import io

    archive = Path(backup["archive"])
    remote = f"{robot.home()}/.studio-conversation-restore.tar.gz"
    emit(f"Copying the backup of the conversation app {backup.get('version')} to the robot …")
    robot.upload(str(archive), remote)
    buf = io.BytesIO()
    req = {"archive": remote, "package": APP}
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_UNPACK)}", buf,
                                  stdin_text=json.dumps(req), timeout=600)
    robot.run(f"rm -f {shlex.quote(remote)}", check=False)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't restore the conversation app (exit {code}):\n{err[-300:]}")
    now = installed(robot)
    emit(f"Back to the conversation app {now.get('version')}"
         + (f" ({now['release']})" if now.get("release") else "") + ", with its settings.")
    return now
