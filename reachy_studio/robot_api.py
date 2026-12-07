"""Talk to the active robot's REST API (with its access token)."""

from __future__ import annotations

import asyncio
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
        if entry.connection == "relay":
            return await self._through_relay(entry, method, path, **kw)
        url = f"http://{entry.host}:{entry.api_port}/api/{path.lstrip('/')}"
        headers = {**kw.pop("headers", {}), **self.headers(entry)}
        try:
            return await self._client().request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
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
        name = quote(entry.relay_name or "reachy_mini", safe="")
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
