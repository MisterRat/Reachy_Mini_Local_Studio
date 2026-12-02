"""Talk to the active robot's REST API (with its access token)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from reachy_studio.config import Config, RobotEntry


class RobotUnavailable(Exception):
    pass


class RobotAPI:
    def __init__(self, config: Config, timeout: float = 15.0) -> None:
        self.config = config
        self.timeout = timeout
        self._clients: dict[int, httpx.AsyncClient] = {}

    def _client(self) -> httpx.AsyncClient:
        key = id(asyncio.get_running_loop())
        c = self._clients.get(key)
        if c is None or c.is_closed:
            # trust_env=False: robots are on the LAN, never behind a proxy.
            c = self._clients[key] = httpx.AsyncClient(timeout=self.timeout, trust_env=False)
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
        url = f"http://{entry.host}:{entry.api_port}/api/{path.lstrip('/')}"
        headers = {**kw.pop("headers", {}), **self.headers(entry)}
        try:
            return await self._client().request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise RobotUnavailable(f"{entry.name} ({entry.host}) is not reachable: {e}") from e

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
