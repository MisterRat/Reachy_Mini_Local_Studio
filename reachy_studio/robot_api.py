"""Talk to the active robot's REST API (with its access token)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

from reachy_studio.config import Config, RobotEntry


IDENTITY_RETRY_S = 5.0  # a robot whose identity couldn't be checked isn't asked again right away


class RobotUnavailable(Exception):
    """The robot can't be reached, or refused the request (*status*: its HTTP answer)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RobotAPI:
    def __init__(self, config: Config, timeout: float = 15.0) -> None:
        self.config = config
        self.timeout = timeout
        self._clients: dict[tuple[int, bool], httpx.AsyncClient] = {}
        #: Robots set up on the home network that can't be reached there right now
        #: (robot id -> since when): Studio reaches them through your relay instead.
        self.away: dict[str, float] = {}
        #: Robots already looked for since the last start, network change, wake or
        #: Connect: a robot that keeps failing isn't looked for (or searched for) again.
        self._looked: set[str] = set()
        #: Whether the device at a robot's address was seen to be that robot:
        #: robot id -> (address, SSH identity, answer, when). Forgotten when the network changes.
        self._identity: dict[str, tuple[str, str, bool | None, float]] = {}
        self._identity_lock = threading.Lock()

    # ------------------------------------------------------------------ route
    #
    # Home or away, automatically (unless "Disable automatic connections" is on).
    # Nothing is sent on a timer: Studio looks only when it starts, when this
    # computer's network changes, when it wakes from sleep, and when a direct request
    # to the robot fails. Each look: one connection attempt on this network; if that
    # fails, one request through your relay when it's set up, or else one search of
    # this network for the robot (it may have a new address).

    def relay_ready(self) -> bool:
        """Whether your relay is set up, so a robot can be reached through it."""
        return bool(self.config.relay_base() and self.config.relay_token())

    def automatic(self) -> bool:
        return not self.config.settings.manual_connections

    def via_relay(self, entry: RobotEntry) -> bool:
        """Whether Studio reaches *entry* through the relay right now.

        A robot set up "through my relay" always is. One set up on the home network is
        while it can't be reached directly but answers through your relay (you're away).
        """
        if entry.connection == "relay":
            return True
        return entry.id in self.away and self.relay_ready()

    async def _local_answers(self, entry: RobotEntry, timeout: float = 2.0) -> bool:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(entry.host, entry.api_port), timeout)
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        return await self.is_robot(entry)

    # The access token gives full control of the robot, so it only goes to the robot itself:
    # on another network, or after a new address, something else may be answering there.

    async def is_robot(self, entry: RobotEntry) -> bool:
        """Whether *entry*'s address may be sent its access token: its SSH identity is the one Studio knows.

        Without a token there is nothing to protect; without a known identity there is
        nothing to compare (the user gave the address and the token).
        """
        if not entry.ssh_host_key or not self.config.robot_token(entry.id):
            return True
        return await asyncio.to_thread(self._check_identity, entry.id, entry.host, entry.ssh_host_key) is True

    def _check_identity(self, robot_id: str, host: str, key: str) -> bool | None:
        with self._identity_lock:
            seen = self._identity.get(robot_id)
            if seen and seen[:2] == (host, key) and (seen[2] or time.monotonic() - seen[3] < IDENTITY_RETRY_S):
                return seen[2]
            from reachy_studio import daemon_swap

            answer = daemon_swap.same_identity(host, key)
            self._identity[robot_id] = (host, key, answer, time.monotonic())
            return answer

    def _not_the_robot(self, entry: RobotEntry) -> str:
        seen = self._identity.get(entry.id)
        if seen and seen[2] is False:
            return (f"The device at {entry.host} is not {entry.name}: its identity (SSH key) is another one, so "
                    "Studio didn't send it the access token. If you reset or replaced the robot, press "
                    "\"Trust this robot again\" (Robots, Sign-in to the robot).")
        return f"{entry.name} ({entry.host}) is not reachable: Studio couldn't check that it is your robot."

    async def _relay_answers(self, entry: RobotEntry) -> bool:
        try:
            r = await self._through_relay(entry, "GET", "daemon/status", timeout=8)
        except RobotUnavailable:
            return False
        return r.status_code < 500

    async def _search(self, entry: RobotEntry) -> bool:
        """Search this network once for the robot; if it has a new address, use it. Returns whether found."""
        from reachy_studio import daemon_swap, discovery

        found = await asyncio.to_thread(discovery.discover, True)
        # Never take the address of another robot Studio knows (two entries for one robot).
        taken = {(r.host, r.api_port) for r in self.config.settings.robots if r.id != entry.id}
        found = [f for f in found if (f.host, f.api_port) not in taken]
        if entry.ssh_host_key:  # what a device calls itself proves nothing: its SSH identity does
            same = await asyncio.gather(*(asyncio.to_thread(daemon_swap.same_identity, f.host, entry.ssh_host_key)
                                          for f in found))
            found = [f for f, ok in zip(found, same, strict=True) if ok]
        elif self.config.robot_token(entry.id):
            return False  # no way to tell whether it's the robot: its token stays here
        named = [f for f in found if f.name.strip().lower() == entry.name.strip().lower()]
        pick = named[0] if named else (found[0] if len(found) == 1 else None)
        if pick is None:
            return False
        if (pick.host, pick.api_port) != (entry.host, entry.api_port):
            self.config.update_robot(entry.id, host=pick.host, api_port=pick.api_port)
        return True

    def look_again(self) -> None:
        """Forget what was looked at: the next failure looks again (network change, wake, Connect)."""
        self._looked.clear()
        self._identity.clear()

    async def check_route(self, entry: RobotEntry, *, once: bool = False, asked: bool = False) -> bool:
        """Look how to reach *entry*. Returns whether its route (or address) changed.

        With *once* (a failed request), only if it wasn't looked at since the last
        start, network change, wake or Connect. *asked*: Connect was pressed (also
        with automatic connections off).
        """
        if not (asked or self.automatic()) or entry.connection == "relay" or not entry.host or entry.host == "relay":
            return False
        if once and entry.id in self._looked:
            return False
        self._looked.add(entry.id)
        before = (self.via_relay(entry), entry.host)
        if await self._local_answers(entry):
            self.away.pop(entry.id, None)
        elif self.relay_ready():
            if await self._relay_answers(entry):
                self.away.setdefault(entry.id, time.time())
            else:
                self.away.pop(entry.id, None)  # not there either: it stays as it was set up
        else:
            self.away.pop(entry.id, None)
            await self._search(entry)
        after = self.config.settings.robot(entry.id)
        return (self.via_relay(entry), after.host if after else entry.host) != before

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
            if (here != seen or woke) and self.automatic():
                self.look_again()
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
            raise RobotUnavailable("No robot selected. Add one in Settings, Robots.")
        return entry

    def headers(self, entry: RobotEntry) -> dict[str, str]:
        token = self.config.robot_token(entry.id)
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def request(self, method: str, path: str, *, robot_id: str | None = None,
                      **kw: Any) -> httpx.Response:
        entry = self.robot(robot_id)
        if self.via_relay(entry):
            return await self._through_relay(entry, method, path, **kw)
        if not await self.is_robot(entry):
            moved = await self.check_route(entry, once=True)
            entry = self.robot(entry.id)
            if moved and self.via_relay(entry):
                return await self._through_relay(entry, method, path, **kw)
            if not moved or not await self.is_robot(entry):
                raise RobotUnavailable(self._not_the_robot(entry))
        url = f"http://{entry.host}:{entry.api_port}/api/{path.lstrip('/')}"
        headers = {**kw.pop("headers", {}), **self.headers(entry)}
        try:
            return await self._client().request(method, url, headers=headers, **kw)
        except httpx.HTTPError as e:
            # Not answering directly: away from home? Then go through your relay.
            if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)) and await self.check_route(entry, once=True):
                entry = self.robot(entry.id)
                if self.via_relay(entry):
                    return await self._through_relay(entry, method, path, **kw)
                url = f"http://{entry.host}:{entry.api_port}/api/{path.lstrip('/')}"  # found at a new address
                try:
                    return await self._client().request(method, url, headers=headers, **kw)
                except httpx.HTTPError:
                    pass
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

    async def answer(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """The robot's answer to a request; raises RobotUnavailable when it refused."""
        r = await self.request(method, path, **kw)
        if r.status_code == 401:
            raise RobotUnavailable("The robot refused the access token (set it in Settings, Robots, Advanced).", 401)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise RobotUnavailable(f"Robot answered HTTP {r.status_code}: {str(detail)[:300]}", r.status_code)
        return r

    async def json(self, method: str, path: str, **kw: Any) -> Any:
        r = await self.answer(method, path, **kw)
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
