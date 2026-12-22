"""Talk to the active robot's REST API (with its access token)."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import quote

import httpx

from reachy_studio.config import Config, RobotEntry


class RobotUnavailable(Exception):
    pass


class RobotAPI:
    def __init__(self, config: Config, timeout: float = 15.0) -> None:
        self.config = config
        self.timeout = timeout
        self._clients: dict[tuple[int, bool], httpx.AsyncClient] = {}
        #: Robots set up on the home network that can't be reached there right now
        #: (robot id -> since when): Studio reaches them through your relay instead.
        self.away: dict[str, float] = {}
        self._misses: dict[str, int] = {}

    # ------------------------------------------------------------------ route
    #
    # Home or away. Nothing is sent on a timer: Studio looks (one connection attempt
    # per robot) only when it starts, when this computer's network changes, when it
    # wakes from sleep, and when a direct request to the robot fails.

    def relay_ready(self) -> bool:
        """Whether your relay is set up, so a robot can be reached through it."""
        return bool(self.config.relay_base() and self.config.relay_token())

    def via_relay(self, entry: RobotEntry) -> bool:
        """Whether Studio reaches *entry* through the relay right now.

        A robot set up "through my relay" always is. One set up on the home network is
        when "Always use my relay" is on, or while it can't be reached directly (you're
        away), as long as your relay is set up.
        """
        if entry.connection == "relay":
            return True
        if not self.relay_ready():
            return False
        return bool(self.config.settings.always_relay) or entry.id in self.away

    async def _local_answers(self, entry: RobotEntry, timeout: float = 2.0) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(entry.host, entry.api_port), timeout)
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        return True

    async def check_route(self, entry: RobotEntry) -> bool:
        """Look once whether *entry* answers on this network. Returns whether its route changed."""
        if entry.connection == "relay" or not entry.host or entry.host == "relay":
            return False
        before = self.via_relay(entry)
        if await self._local_answers(entry):
            self.away.pop(entry.id, None)
        else:
            self.away.setdefault(entry.id, time.time())
        return self.via_relay(entry) != before

    async def check_routes(self) -> list[str]:
        """Look once at every home-network robot. Returns the ids whose route changed."""
        return [e.id for e in list(self.config.settings.robots) if await self.check_route(e)]

    @staticmethod
    def network_identity() -> str:
        """This computer's address on its current network (sends nothing: a UDP "connect" only picks a route)."""
        import socket

        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("192.0.2.1", 9))  # a documentation-only address: never contacted
                return str(sock.getsockname()[0])
        except OSError:
            return ""

    async def watch_routes(self, every: float = 10.0) -> None:
        """Look again when the network changes or the computer wakes up (runs for the life of the server).

        Only this computer's own network settings are read every few seconds; nothing
        goes out on the network unless they change.
        """
        seen, tick = None, time.time()
        while True:
            now, here = time.time(), self.network_identity()
            woke = now - tick > every * 6  # the loop slept far longer than asked: the computer was asleep
            if here != seen or woke:
                if seen is not None:
                    await asyncio.sleep(3)  # let a new network settle
                try:
                    await self.check_routes()
                except Exception:  # noqa: BLE001 - never stop watching
                    pass
                seen = here
            tick = time.time()
            await asyncio.sleep(every)

    def relay_name(self, entry: RobotEntry) -> str:
        """The name your relay knows the robot by (its one name)."""
        return entry.relay_name or entry.name or "reachy_mini"

    def _client(self, relay: bool = False) -> httpx.AsyncClient:
        key = (id(asyncio.get_running_loop()), relay)
        c = self._clients.get(key)  # type: ignore[call-overload]
        if c is None or c.is_closed:
            # Robots on the LAN are never behind a proxy (trust_env=False); the
            # relay is on the internet, where the system's proxy settings apply.
            c = self._clients[key] = httpx.AsyncClient(timeout=self.timeout, trust_env=relay)  # type: ignore[index]
        return c

    def robot(self, robot_id: str | None = None) -> RobotEntry:
        entry = self.config.settings.robot(robot_id)
        if entry is None:
            raise RobotUnavailable("No robot selected. Add one in the Robots tab.")
        return entry

    def headers(self, entry: RobotEntry) -> dict[str, str]:
        token = self.config.robot_token(entry.id)
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def request(self, method: str, path: str, *, robot_id: str | None = None,
                      **kw: Any) -> httpx.Response:
        entry = self.robot(robot_id)
        if self.via_relay(entry):
            return await self._through_relay(entry, method, path, **kw)
        url = f"http://{entry.host}:{entry.api_port}/api/{path.lstrip('/')}"
        headers = {**kw.pop("headers", {}), **self.headers(entry)}
        try:
            return await self._client().request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
            # Not answering directly: away from home? Then go through your relay.
            if self.relay_ready() and isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)) \
                    and await self.check_route(entry):
                return await self._through_relay(entry, method, path, **kw)
            raise RobotUnavailable(f"{entry.name} ({entry.host}) is not reachable: {e}") from e

    async def _through_relay(self, entry: RobotEntry, method: str, path: str, **kw: Any) -> httpx.Response:
        """Reach the robot's API through your relay's command link (Cloudflare mode)."""
        s = self.config.settings
        if s.remote_mode == "huggingface":
            raise RobotUnavailable("Studio's dashboard and MCP can't reach the robot through Hugging Face's "
                                   "relay (only video, voice and chat can). Use your own relay, or reach "
                                   "the robot on your network.")
        base, token = self.config.relay_base(), self.config.relay_token()
        if s.remote_mode != "cloudflare" or not base or not token:
            raise RobotUnavailable("Remote access isn't set up (Settings, Remote access).")
        name = quote(self.relay_name(entry), safe="")
        url = f"{base}/robots/{name}/api/{path.lstrip('/')}"
        headers = {**kw.pop("headers", {}), "Authorization": f"Bearer {token}"}
        robot_token = self.config.robot_token(entry.id)
        if robot_token:
            headers["X-Reachy-Token"] = robot_token
        try:
            r = await self._client(relay=True).request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise RobotUnavailable(f"Your relay ({base}) is not reachable: {e}") from e
        if r.status_code == 502 and "not connected to the relay" in r.text:
            raise RobotUnavailable(f"{entry.name} is not connected to your relay (is it on and online?)")
        if r.status_code == 401 and '"Invalid token"' in r.text:
            # The relay's own refusal (the robot's says "Invalid or missing access token").
            raise RobotUnavailable("Your relay refused the relay key (Settings, Remote access).")
        return r

    async def json(self, method: str, path: str, **kw: Any) -> Any:
        r = await self.request(method, path, **kw)
        if r.status_code == 401:
            raise RobotUnavailable("The robot refused the access token (set it in the Robots tab).")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise RobotUnavailable(f"Robot answered HTTP {r.status_code}: {str(detail)[:300]}")
        try:
            return r.json()
        except ValueError:
            return {"text": r.text}

    async def status(self, robot_id: str | None = None) -> dict[str, Any]:
        """Reachability summary for the UI (never raises)."""
        try:
            entry = self.robot(robot_id)
        except RobotUnavailable as e:
            return {"reachable": False, "error": str(e)}
        try:
            r = await self.request("GET", "daemon/status", robot_id=entry.id, timeout=4)
        except RobotUnavailable as e:
            return {"reachable": False, "error": str(e)}
        if r.status_code == 401:
            return {"reachable": True, "authorized": False,
                    "error": "Access token missing or wrong"}
        try:
            data = r.json()
        except ValueError:
            data = {}
        return {"reachable": True, "authorized": r.status_code < 400, "daemon": data}

    async def close(self) -> None:
        for c in list(self._clients.values()):
            await c.aclose()
        self._clients.clear()
