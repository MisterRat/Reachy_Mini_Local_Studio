"""Settings and secrets.

Settings live in a JSON file in the per-user app data folder. Secrets (robot
access tokens, API keys, the MCP token, the Studio remote-access token) go to
the operating system's credential store via ``keyring`` (Windows Credential
Manager, macOS Keychain, Linux Secret Service). If no credential store is
available they fall back to ``secrets.json`` next to the settings, readable
only by the user.
"""

from __future__ import annotations

import json
import logging
import os
import secrets as _secrets
import sys
import threading
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("studio.config")

APP_NAME = "ReachyMiniLocalStudio"
KEYRING_SERVICE = "Reachy Mini Local Studio"


def data_dir() -> Path:
    """Per-user folder for settings, logs and fallback secrets."""
    override = os.environ.get("REACHY_STUDIO_HOME")
    if override:
        path = Path(override)
    elif sys.platform == "win32":
        path = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        path = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "reachy-mini-local-studio"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_private(path: Path, text: str) -> None:
    """Write a file only this user can read, from its first moment on."""
    path.unlink(missing_ok=True)  # a leftover would keep its old permissions
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text)


def new_token() -> str:
    """256 random bits, URL-safe (43 characters)."""
    return _secrets.token_urlsafe(32)


# ---------------------------------------------------------------- secrets


class SecretStore:
    """OS credential store with a private-file fallback."""

    def __init__(self, folder: Path, use_keyring: bool = True) -> None:
        self._file = folder / "secrets.json"
        self._lock = threading.Lock()
        self._keyring = None
        if use_keyring and not os.environ.get("REACHY_STUDIO_NO_KEYRING"):
            try:
                import keyring
                from keyring.backends import fail

                if not isinstance(keyring.get_keyring(), fail.Keyring):
                    keyring.get_password(KEYRING_SERVICE, "__probe__")
                    self._keyring = keyring
            except Exception as e:  # noqa: BLE001 - any backend problem: use the file
                log.info("credential store unavailable (%s); using %s", e, self._file)

    @property
    def backend(self) -> str:
        return "credential store" if self._keyring else f"file {self._file}"

    def _read_file(self) -> dict[str, str]:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_file(self, data: dict[str, str]) -> None:
        tmp = self._file.with_suffix(".tmp")
        write_private(tmp, json.dumps(data, indent=1))
        os.replace(tmp, self._file)

    def get(self, key: str) -> str | None:
        if self._keyring:
            try:
                return self._keyring.get_password(KEYRING_SERVICE, key)
            except Exception as e:  # noqa: BLE001
                log.warning("credential store read failed: %s", e)
        with self._lock:
            return self._read_file().get(key)

    def set(self, key: str, value: str | None) -> None:
        if not value:
            self.delete(key)
            return
        if self._keyring:
            try:
                self._keyring.set_password(KEYRING_SERVICE, key, value)
                return
            except Exception as e:  # noqa: BLE001
                log.warning("credential store write failed (%s); using the file", e)
        with self._lock:
            data = self._read_file()
            data[key] = value
            self._write_file(data)

    def delete(self, key: str) -> None:
        if self._keyring:
            try:
                self._keyring.delete_password(KEYRING_SERVICE, key)
            except Exception:  # noqa: BLE001 - already absent
                pass
        with self._lock:
            data = self._read_file()
            if key in data:
                del data[key]
                self._write_file(data)


# ---------------------------------------------------------------- settings


@dataclass
class RobotEntry:
    id: str
    name: str
    host: str
    api_port: int = 8000
    signaling_port: int = 8443
    #: How Studio reaches it: "local" (its address on your network) or "relay"
    #: (through the remote access relay, from anywhere).
    connection: str = "local"
    #: The robot's name on the relay (its daemon's robot name); empty = "reachy_mini".
    relay_name: str = ""
    #: What its robot software is, last time Studio looked over SSH: the local-first
    #: release tag (e.g. "v1.16.0-local"), "pollen 1.16.0", or "" (not checked yet).
    software_ref: str = ""
    #: Its conversation app, last time Studio looked: our release tag, "pollen", "none" or "".
    conversation_release: str = ""
    #: Where its conversation app gets its voice: "builtin" (the app's own voice server, fed
    #: with Studio's AI and voice settings, kept in step) or "server" (an address the user gave).
    conversation_voice: str = ""
    #: Studio's copy of its conversation settings (the robot keeps a copy of these):
    #: name mode, follow-up time, voice server, search, weather, time zone…
    conversation_settings: dict[str, Any] = field(default_factory=dict)
    #: The personality it uses (and starts with); "" until Studio has read it from the robot.
    personality: str = ""
    #: Studio's copy of the robot's own settings (idle behaviours, follow rate, start-up
    #: volume, microphone, what starts on wake, telemetry): see robot_settings.py.
    robot_settings: dict[str, Any] = field(default_factory=dict)
    #: Studio's copy of the conversation app's own settings file (language, gestures,
    #: camera, face recognition, …): the app keeps a copy on the robot.
    app_settings: dict[str, Any] = field(default_factory=dict)
    #: The robot's SSH key ("type base64"), remembered the first time Studio signed in:
    #: another key at its address is another machine, and gets no password.
    ssh_host_key: str = ""
    #: It still has Pollen's default SSH password, last time Studio signed in.
    ssh_default_password: bool = False

    @classmethod
    def create(cls, name: str, host: str, api_port: int = 8000, signaling_port: int = 8443) -> RobotEntry:
        return cls(uuid.uuid4().hex[:12], name or host, host, api_port, signaling_port)


DEFAULT_GLOBAL_PROMPT = ("Avoid long explanations or filler words. If unsure, admit it briefly and offer help. "
                         "Keep safety in mind when giving guidance.")


@dataclass
class Settings:
    """Everything the user can change. Secrets are NOT stored here."""

    robots: list[RobotEntry] = field(default_factory=list)
    active_robot: str | None = None

    # Language model / speech (OpenAI-compatible). Keys live in the secret store.
    llm_base_url: str = ""
    llm_model: str = ""
    stt_enabled: bool = True
    stt_base_url: str = ""  # empty = same as the LLM
    stt_model: str = "whisper-1"
    tts_enabled: bool = True
    tts_base_url: str = ""  # empty = same as the LLM
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"
    tts_format: str = "mp3"
    tts_speed: float = 1.0  # 0.5 (slow) to 2.0 (fast); sent to the speech server only when not 1.0
    #: The Global System Prompt: goes before every personality's own instructions ("" = none).
    system_prompt: str = DEFAULT_GLOBAL_PROMPT
    #: False in from_json's data = saved before the prompt was global: an empty one gets the default.
    system_prompt_global: bool = True

    # This app's own web server (the window uses it on localhost).
    ui_port: int = 8765
    #: Let phones/other PCs open Studio (requires the Studio token from them).
    ui_remote_access: bool = False

    # MCP server (Streamable HTTP at /mcp). Clients always get in with
    # ``Authorization: Bearer <MCP token>``, on the LAN or over the internet.
    mcp_enabled: bool = False
    mcp_port: int = 8346
    #: "Let AI apps take pictures": every robot keeps a copy and enforces it, also for the
    #: relay's MCP. None = never chosen in this Studio: the robots are left as they are (off,
    #: unless another Studio turned it on).
    mcp_pictures: bool | None = None
    #: Optional extra: OAuth 2.1 sign-in for AI apps that can't send a token.
    #: Needs mcp_public_url (an https:// address that reaches this server).
    mcp_oauth: bool = False
    #: The public https:// address of this MCP server (tunnel / reverse proxy /
    #: own domain), without /mcp. Only used for OAuth.
    mcp_public_url: str = ""
    #: Optional: serve the MCP over HTTPS directly with your own certificate.
    mcp_tls_cert: str = ""
    mcp_tls_key: str = ""

    # Remote access: reach robots from anywhere through a relay.
    #: "off", "huggingface" (Pollen's relay, Hugging Face login) or "cloudflare"
    #: (your own relay Worker). Keys live in the secret store.
    remote_mode: str = "off"
    #: Your relay's address, e.g. https://reachy-mini-relay.you.workers.dev
    relay_url: str = ""
    #: Random id of this Studio install on the relay (each device needs its own).
    device_id: str = ""
    #: Your relay has a TURN key (set when Studio deployed it).
    relay_turn: bool = False

    # Backups of robots (full copies made before any change to a robot).
    #: Folder they are saved in; empty = "backups" in Studio's settings folder.
    backup_folder: str = ""
    #: The setup wizard has been completed once (it opens by itself until then).
    setup_done: bool = False

    # Desktop behaviour
    close_to_tray: bool = True
    start_minimized: bool = False
    start_with_os: bool = False
    check_updates: bool = False
    #: Also tell about beta versions of Studio (GitHub's pre-releases).
    beta_updates: bool = False
    #: Off (default): Studio connects by itself. It tries the robot on this network;
    #: if it doesn't answer, your relay when one is set up, otherwise it searches this
    #: network once (the robot may have a new address). On: Studio connects and
    #: searches only when you press Connect.
    manual_connections: bool = False

    #: The Studio window's own choices (Quick settings switches, theme, layout,
    #: chat model): kept here so deleting the window's browser data loses nothing.
    view: dict[str, str] = field(default_factory=dict)

    #: The calendars Reachy may read: id, name and server. The links are in the secret store.
    #: None: never set here, so a robot's own links are left alone.
    calendars: list[dict[str, str]] | None = None

    #: Your Calibre library (its Content server), to add books from. The password is in the secret store.
    calibre_url: str = ""
    calibre_user: str = ""

    #: The personalities you made, shared by all robots, as the files the conversation
    #: app keeps them in (path in its settings folder -> text). The robots keep a copy.
    personalities: dict[str, str] = field(default_factory=dict)
    #: Whether Studio has taken them in from a robot yet (the first time it looked).
    personalities_taken: bool = False
    #: The voice each personality talks with, as the conversation app last said ("" = the
    #: general voice above). Used by the `speak` tool; the app works it out itself.
    personality_voices: dict[str, str] = field(default_factory=dict)

    #: AI models that turned out not to take pictures: server address -> model names. Studio
    #: learns this from the server's own answer, so there is no built-in list.
    text_only_models: dict[str, list[str]] = field(default_factory=dict)

    def robot(self, robot_id: str | None = None) -> RobotEntry | None:
        rid = robot_id or self.active_robot
        return next((r for r in self.robots if r.id == rid), None)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Settings:
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        if not data.get("system_prompt_global"):  # from before it was global: empty was never a choice
            values["system_prompt"] = str(data.get("system_prompt") or "").strip() or DEFAULT_GLOBAL_PROMPT
            values["system_prompt_global"] = True
        view = dict(values.get("view") or {})
        typed_model = view.pop("model", None)  # the typed chat once had a model of its own
        if typed_model is not None:
            values["view"] = view
            values["llm_model"] = str(values.get("llm_model") or "").strip() or str(typed_model)
        values["robots"] = [RobotEntry(**{k: v for k, v in r.items()
                                          if k in {f.name for f in fields(RobotEntry)}})
                            for r in data.get("robots", []) if isinstance(r, dict)]
        return cls(**values)


SECRET_KEYS = ("llm_api_key", "stt_api_key", "tts_api_key", "mcp_token", "ui_token",
               # Remote access: your relay's key, your Hugging Face token, the relay's MCP token.
               "relay_key", "hf_token", "relay_mcp_token")

HF_RELAY_URL = "https://pollen-robotics-reachy-mini-central.hf.space"


class Config:
    """Thread-safe settings + secrets, persisted on every change."""

    def __init__(self, folder: Path | None = None, use_keyring: bool = True) -> None:
        self.folder = folder or data_dir()
        self.folder.mkdir(parents=True, exist_ok=True)
        self._file = self.folder / "settings.json"
        self._lock = threading.RLock()
        self.secrets = SecretStore(self.folder, use_keyring)
        self.settings = self._load()
        self._listeners: list[Any] = []
        self._personalities_text: tuple[dict[str, str], str] | None = None

    def _load(self) -> Settings:
        try:
            return Settings.from_json(json.loads(self._file.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError, TypeError) as e:
            backup = self._file.with_suffix(".broken.json")
            log.warning("settings unreadable (%s); starting fresh, old file kept as %s", e, backup)
            try:
                os.replace(self._file, backup)
            except OSError:
                pass
            return Settings()

    def _as_text(self) -> str:
        """The settings file. The personalities (megabytes, with pictures) are only written out anew when changed."""
        mine = self.settings.personalities
        if self._personalities_text is None or self._personalities_text[0] is not mine:
            self._personalities_text = (mine, json.dumps(mine))
        here = uuid.uuid4().hex
        text = json.dumps({**self.settings.to_json(), "personalities": here}, indent=2)
        return text.replace(f'"{here}"', self._personalities_text[1], 1)

    def save(self) -> None:
        with self._lock:
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(self._as_text(), encoding="utf-8")
            os.replace(tmp, self._file)
        for fn in list(self._listeners):
            try:
                fn(self.settings)
            except Exception:  # noqa: BLE001
                log.exception("settings listener failed")

    def on_change(self, fn) -> None:  # type: ignore[no-untyped-def]
        self._listeners.append(fn)

    def update(self, **changes: Any) -> Settings:
        with self._lock:
            known = {f.name for f in fields(Settings)} - {"robots"}
            for k, v in changes.items():
                if k in known:
                    current = getattr(self.settings, k)
                    if isinstance(current, bool):
                        v = bool(v)
                    elif isinstance(current, int) and not isinstance(current, bool):
                        v = int(v)
                    elif isinstance(current, float):
                        v = float(v)
                        if k == "tts_speed":
                            v = round(min(2.0, max(0.5, v)), 2)
                    elif isinstance(current, dict):
                        v = dict(v or {})
                        if k == "view":  # the window's small choices; nothing else is ever cut short
                            v = {str(a)[:60]: str(b)[:500] for a, b in v.items()}
                    elif isinstance(current, str):
                        v = "" if v is None else str(v).strip()
                    setattr(self.settings, k, v)
        self.save()
        return self.settings

    # ---------------------------------------------------------- robots

    def robot_token(self, robot_id: str) -> str | None:
        return self.secrets.get(f"robot:{robot_id}")

    def set_robot_token(self, robot_id: str, token: str | None) -> None:
        self.secrets.set(f"robot:{robot_id}", token)

    def calendars(self) -> list[dict[str, str]] | None:
        """The calendars Reachy may read, with their links (secrets); None: never set in this Studio."""
        if self.settings.calendars is None:
            return None
        return [{"name": c["name"], "url": url} for c in self.settings.calendars
                if (url := self.secrets.get(f"calendar:{c['id']}"))]

    def add_calendar(self, name: str, url: str) -> None:
        """Keep a calendar link: each in a secret of its own (Windows limits how long one may be)."""
        entry = {"id": uuid.uuid4().hex[:8], "name": name, "host": urlsplit(url).hostname or ""}
        self.secrets.set(f"calendar:{entry['id']}", url)
        self.update(calendars=[*(self.settings.calendars or []), entry])

    def remove_calendars(self, ids: list[str]) -> None:
        for i in ids:
            self.secrets.delete(f"calendar:{i}")
        self.update(calendars=[c for c in self.settings.calendars or [] if c["id"] not in ids])

    def ssh_password(self, robot_id: str) -> str | None:
        """The robot's SSH password, once it isn't Pollen's default any more."""
        return self.secrets.get(f"robot-ssh:{robot_id}")

    def set_ssh_password(self, robot_id: str, password: str | None) -> None:
        self.secrets.set(f"robot-ssh:{robot_id}", password)

    def add_robot(self, name: str, host: str, api_port: int = 8000, signaling_port: int = 8443,
                  token: str | None = None) -> RobotEntry:
        with self._lock:
            entry = RobotEntry.create(name, host, api_port, signaling_port)
            self.settings.robots.append(entry)
            if not self.settings.active_robot:
                self.settings.active_robot = entry.id
        if token:
            self.set_robot_token(entry.id, token)
        self.save()
        return entry

    def update_robot(self, robot_id: str, **changes: Any) -> RobotEntry:
        with self._lock:
            entry = self.settings.robot(robot_id)
            if entry is None:
                raise KeyError(robot_id)
            for k in ("name", "host", "relay_name", "software_ref", "conversation_release", "conversation_voice",
                      "ssh_host_key"):
                if k in changes and changes[k] is not None:
                    setattr(entry, k, str(changes[k]).strip())
            if changes.get("personality") is not None:
                entry.personality = str(changes["personality"]).strip()
            if changes.get("ssh_default_password") is not None:
                entry.ssh_default_password = bool(changes["ssh_default_password"])
            if isinstance(changes.get("robot_settings"), dict):
                entry.robot_settings = dict(changes["robot_settings"])
            if isinstance(changes.get("app_settings"), dict):
                entry.app_settings = dict(changes["app_settings"])
            if isinstance(changes.get("conversation_settings"), dict):
                entry.conversation_settings = dict(changes["conversation_settings"])
            if changes.get("connection") in ("local", "relay"):
                entry.connection = changes["connection"]
            for k in ("api_port", "signaling_port"):
                if k in changes and changes[k] is not None:
                    setattr(entry, k, int(changes[k]))
        if "token" in changes:
            self.set_robot_token(robot_id, changes["token"] or None)
        self.save()
        return entry

    def remove_robot(self, robot_id: str) -> None:
        with self._lock:
            self.settings.robots = [r for r in self.settings.robots if r.id != robot_id]
            if self.settings.active_robot == robot_id:
                self.settings.active_robot = self.settings.robots[0].id if self.settings.robots else None
        self.secrets.delete(f"robot:{robot_id}")
        self.secrets.delete(f"robot-ssh:{robot_id}")
        self.save()

    # ---------------------------------------------------------- remote access

    def relay_base(self) -> str | None:
        """The relay's address for the current remote access mode (None: off / not set up)."""
        mode = self.settings.remote_mode
        if mode == "huggingface":
            return HF_RELAY_URL
        if mode == "cloudflare" and self.settings.relay_url:
            return self.settings.relay_url.rstrip("/")
        return None

    def _device_id(self) -> str:
        if not self.settings.device_id:
            with self._lock:
                self.settings.device_id = uuid.uuid4().hex[:12]
            self.save()
        return self.settings.device_id

    def relay_token(self, device: str | None = None) -> str | None:
        """Bearer token for the relay: the Hugging Face token, or ``<relay key>.<device>``.

        Like Hugging Face's relay, ours keeps one peer per token, so every device
        (this Studio, each robot) signs in with its own suffix.
        """
        mode = self.settings.remote_mode
        if mode == "huggingface":
            return self.secrets.get("hf_token")
        key = self.secrets.get("relay_key")
        if mode != "cloudflare" or not key:
            return None
        return f"{key}.{device or 'studio-' + self._device_id()}"

    def robot_relay_token(self, robot_id: str) -> str | None:
        key = self.secrets.get("relay_key")
        return f"{key}.robot-{robot_id}" if key else None

    def ensure_token(self, key: str) -> str:
        """Return the secret *key*, creating a random one if missing (MCP / UI tokens)."""
        token = self.secrets.get(key)
        if not token:
            token = new_token()
            self.secrets.set(key, token)
        return token
