"""MCP server: lets AI clients (Open WebUI, Claude, ...) control the robot.

Standard MCP Streamable HTTP at ``http(s)://<host>:<mcp_port>/mcp``.

Every request needs ``Authorization: Bearer <token>``. The MCP access token
shown in Settings always works, on the LAN or over the internet. Optionally
(Settings → "Also allow OAuth sign-in") the server also speaks the MCP
authorization spec (OAuth 2.1, see :mod:`reachy_studio.mcp_auth`) for AI apps
that can only be given a URL. Tools act on the robot selected in the Robots
tab (or a named one), using that robot's own access token.
"""

from __future__ import annotations

import hmac
import json
import math
from typing import Annotated, Any

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from reachy_studio import __version__, expressions
from reachy_studio.config import Config
from reachy_studio.mcp_auth import SCOPE, StudioOAuthProvider
from reachy_studio.robot_api import RobotAPI, RobotUnavailable
from reachy_studio.speech import Speech, SpeechError

EMOTIONS_DATASET = "pollen-robotics/reachy-mini-emotions-library"
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
ACT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
Deg = Annotated[float, Field(ge=-180, le=180)]
PICTURES_OFF = ("Taking pictures is turned off for AI apps. The robot's owner can turn it on in Studio "
                "(AI & connections, Let AI apps take pictures).")
NO_PHOTO = ("This robot's software can't take pictures for AI apps yet: update it in Studio "
            "(Robots, Robot software).")

INSTRUCTIONS = (
    "Control a Reachy Mini robot: a small expressive desktop robot with a head that looks "
    "around, a camera, two antennas, a rotating body and a speaker. Angles are in degrees. Head: roll tilts "
    "sideways (positive = right), pitch nods (positive = look down), yaw turns (positive = left). "
    "Call wake_up first if the robot is asleep. Use speak to talk out loud through the robot, "
    "and take_picture to see what is in front of it. "
    "This server reaches the robots itself, wherever you are: you never need a robot's network "
    "address. Leave `robot` empty to use the selected robot, or give a name from list_robots."
)


def _err(e: Exception) -> str:
    return json.dumps({"ok": False, "error": str(e)})


def build_mcp(config: Config, robots: RobotAPI, speech: Speech, **kw: Any) -> MCPServer:
    mcp = MCPServer("reachy-mini", title="Reachy Mini", version=__version__, instructions=INSTRUCTIONS, **kw)

    def rid(robot: str | None) -> str | None:
        if not robot:
            return None
        r = robot.strip().lower()
        for entry in config.settings.robots:
            if r in (entry.id.lower(), entry.name.lower(), entry.host.lower()):
                return entry.id
        raise RobotUnavailable(f"No robot named {robot!r}. Known: "
                               + ", ".join(e.name for e in config.settings.robots))

    async def call(method: str, path: str, robot: str | None = None, **kw: Any) -> str:
        try:
            return json.dumps(await robots.json(method, path, robot_id=rid(robot), **kw))
        except RobotUnavailable as e:
            return _err(e)


    @mcp.tool(annotations=READ)
    async def list_robots() -> str:
        """List the robots this server can control by name, and which one is selected.

        Pass a name as `robot` to the other tools (or leave it empty for the selected one);
        this server connects to the robot itself, so no address is needed or given.
        """
        s = config.settings
        return json.dumps([{"name": r.name, "selected": r.id == s.active_robot} for r in s.robots])

    @mcp.tool(annotations=READ)
    async def robot_status(robot: str | None = None) -> str:
        """Whether the robot is reachable, and its daemon status."""
        try:
            return json.dumps(await robots.status(rid(robot)))
        except RobotUnavailable as e:
            return _err(e)

    @mcp.tool(annotations=READ)
    async def get_pose(robot: str | None = None) -> str:
        """Current head orientation (degrees), antennas (degrees) and body rotation (degrees)."""
        try:
            r = rid(robot)
            head = await robots.json("GET", "state/present_head_pose", robot_id=r)
            ants = await robots.json("GET", "state/present_antenna_joint_positions", robot_id=r)
            body = await robots.json("GET", "state/present_body_yaw", robot_id=r)
        except RobotUnavailable as e:
            return _err(e)
        deg = lambda v: round(math.degrees(float(v)), 1)  # noqa: E731
        return json.dumps({
            "head": {k: deg(head[k]) for k in ("roll", "pitch", "yaw")} if isinstance(head, dict) else head,
            "antennas": {"right": deg(ants[0]), "left": deg(ants[1])} if isinstance(ants, list) else ants,
            "body_yaw": deg(body) if isinstance(body, (int, float)) else body,
        })

    @mcp.tool(annotations=ACT)
    async def wake_up(robot: str | None = None) -> str:
        """Wake the robot up (motors on, head up)."""
        return await call("POST", "move/play/wake_up", robot)

    @mcp.tool(annotations=ACT)
    async def go_to_sleep(robot: str | None = None) -> str:
        """Put the robot to sleep (head down, motors relaxed)."""
        return await call("POST", "move/play/goto_sleep", robot)

    @mcp.tool(annotations=ACT)
    async def move_head(roll: Annotated[float, Field(ge=-30, le=30)] = 0,
                        pitch: Annotated[float, Field(ge=-30, le=30)] = 0,
                        yaw: Annotated[float, Field(ge=-60, le=60)] = 0,
                        duration: Annotated[float, Field(gt=0, le=10)] = 1.0,
                        robot: str | None = None) -> str:
        """Turn the head smoothly to an orientation (degrees). 0,0,0 looks straight ahead."""
        try:
            r = rid(robot)
            cur = await robots.json("GET", "state/present_head_pose", robot_id=r)
        except RobotUnavailable as e:
            return _err(e)
        pose = {k: float(cur.get(k, 0)) for k in ("x", "y", "z")} if isinstance(cur, dict) else {}
        pose.update(roll=math.radians(roll), pitch=math.radians(pitch), yaw=math.radians(yaw))
        return await call("POST", "move/goto", robot,
                          json={"head_pose": pose, "duration": duration, "interpolation": "minjerk"})

    @mcp.tool(annotations=ACT)
    async def move_antennas(right: Deg, left: Deg,
                            duration: Annotated[float, Field(gt=0, le=10)] = 0.6,
                            robot: str | None = None) -> str:
        """Move the antennas (degrees, 0 = upright). Expressive: perk up when happy, droop when sad."""
        return await call("POST", "move/goto", robot, json={
            "antennas": [math.radians(right), math.radians(left)], "duration": duration})

    @mcp.tool(annotations=ACT)
    async def turn_body(yaw: Annotated[float, Field(ge=-160, le=160)],
                        duration: Annotated[float, Field(gt=0, le=10)] = 1.5,
                        robot: str | None = None) -> str:
        """Rotate the whole body (degrees, positive = left)."""
        return await call("POST", "move/goto", robot,
                          json={"body_yaw": math.radians(yaw), "duration": duration})

    @mcp.tool(annotations=READ)
    async def list_emotions(robot: str | None = None) -> str:
        """Feelings the robot can act out (see play_emotion)."""
        try:
            names = await robots.json("GET", f"move/recorded-move-datasets/list/{EMOTIONS_DATASET}",
                                      robot_id=rid(robot))
            return json.dumps(list(expressions.group_moves(names or [])))
        except (RobotUnavailable, KeyError, TypeError) as e:
            return _err(e)

    @mcp.tool(annotations=ACT)
    async def play_emotion(name: str, robot: str | None = None) -> str:
        """Act out a feeling with the robot's body (one of list_emotions); a random take plays each time."""
        try:
            r = rid(robot)
            names = await robots.json("GET", f"move/recorded-move-datasets/list/{EMOTIONS_DATASET}", robot_id=r)
            take = expressions.pick_take(names or [], name)
            if take is None:
                return _err(ValueError(f"unknown feeling {name!r}; see list_emotions"))
            return await call("POST", f"move/play/recorded-move-dataset/{EMOTIONS_DATASET}/{take}", robot)
        except (RobotUnavailable, KeyError, TypeError) as e:
            return _err(e)

    @mcp.tool(annotations=ACT)
    async def stop_moves(robot: str | None = None) -> str:
        """Stop every running move."""
        try:
            r = rid(robot)
            running = await robots.json("GET", "move/running", robot_id=r)
            for m in running or []:
                await robots.json("POST", "move/stop", robot_id=r, json={"uuid": m["uuid"]})
            return json.dumps({"ok": True, "stopped": len(running or [])})
        except (RobotUnavailable, KeyError, TypeError) as e:
            return _err(e)

    @mcp.tool(annotations=READ)
    async def get_volume(robot: str | None = None) -> str:
        """Speaker volume (0-100)."""
        return await call("GET", "volume/current", robot)

    @mcp.tool(annotations=ACT)
    async def set_volume(volume: Annotated[int, Field(ge=0, le=100)], robot: str | None = None) -> str:
        """Set the speaker volume (0-100)."""
        return await call("POST", "volume/set", robot, json={"volume": volume})

    @mcp.tool(annotations=ACT)
    async def speak(text: Annotated[str, Field(min_length=1, max_length=2000)],
                    robot: str | None = None) -> str:
        """Say something out loud through the robot's speaker (uses the app's text-to-speech server)."""
        try:
            r = rid(robot)
            # In the voice of the personality this robot uses, like when it talks on its own.
            audio, ext = await speech.synthesize(text, speech.personality_voice(robots.robot(r)))
            name = f"mcp_speech.{ext}"
            await robots.json("POST", "media/sounds/upload", robot_id=r,
                              files={"file": (name, audio, "application/octet-stream")})
            await robots.json("POST", "media/play_sound", robot_id=r, json={"file": name})
            return json.dumps({"ok": True, "said": text})
        except (RobotUnavailable, SpeechError) as e:
            return _err(e)

    @mcp.tool(annotations=READ, structured_output=False)
    async def take_picture(robot: str | None = None) -> Any:
        """Take a picture with the robot's camera and look at it.

        Shows what is in front of the robot right now. Turn the head or body first to look
        somewhere else: the picture is taken once the move is done. Use it whenever someone
        asks what you see, or shows you something.
        """
        if config.settings.mcp_pictures is False:
            return _err(RobotUnavailable(PICTURES_OFF))
        try:
            photo = await robots.answer("GET", "camera/photo", robot_id=rid(robot))
        except RobotUnavailable as e:
            known = {403: PICTURES_OFF, 404: NO_PHOTO}.get(e.status or 0)  # 403: the robot's own copy says no
            return _err(RobotUnavailable(known) if known else e)
        # Handed straight to the AI app: Studio keeps no copy.
        return [json.dumps({"ok": True, "picture": "attached: what the robot sees right now"}),
                Image(data=photo.content, format="jpeg")]

    return mcp


def _http_app(mcp: MCPServer) -> Any:
    """Streamable HTTP, stateless (no sessions to lose when the app restarts).

    DNS-rebinding protection is off because clients reach us by LAN address,
    tunnel or domain names we can't list; every request needs a token anyway.
    """
    return mcp.streamable_http_app(
        stateless_http=True, host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


class BearerAuth:
    """ASGI wrapper used when OAuth is off: require ``Authorization: Bearer``.

    Per the MCP spec the token is only accepted in the Authorization header
    (never the query string); failures get a 401 with ``WWW-Authenticate``.
    """

    def __init__(self, app: Any, get_token: Any) -> None:
        self.app = app
        self.get_token = get_token

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] == "/healthz":
            await _send(send, 200, b'{"ok":true}')
            return
        if scope["type"] == "http":
            token = (self.get_token() or "").encode()
            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            auth = headers.get(b"authorization", b"")
            presented = auth[7:].strip() if auth[:7].lower() == b"bearer " else b""
            if not token or not presented or not hmac.compare_digest(presented, token):
                err = b"invalid_token" if presented else b"invalid_request"
                await _send(send, 401, b'{"error":"' + err + b'"}', [
                    (b"www-authenticate", b'Bearer realm="reachy-mini-mcp", error="' + err + b'"')])
                return
        await self.app(scope, receive, send)


async def _send(send: Any, status: int, body: bytes, extra: list | None = None) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), *(extra or [])]})
    await send({"type": "http.response.body", "body": body})


def oauth_problem(config: Config) -> str | None:
    """Why OAuth can't be switched on with the current settings (None = fine)."""
    url = config.settings.mcp_public_url.strip()
    if not url:
        return "Enter the public https:// address of the MCP server to use OAuth."
    if not url.lower().startswith("https://"):
        return "The public address must start with https:// (OAuth requires HTTPS)."
    return None


def build_mcp_app(config: Config, robots: RobotAPI, speech: Speech,
                  oauth: StudioOAuthProvider | None = None) -> Any:
    """The MCP ASGI app. With ``oauth`` (and a valid public URL) it also
    serves the OAuth endpoints; the MCP access token keeps working either way."""
    get_token = lambda: config.secrets.get("mcp_token")  # noqa: E731
    s = config.settings
    if not (s.mcp_oauth and oauth and oauth_problem(config) is None):
        return BearerAuth(_http_app(build_mcp(config, robots, speech)), get_token)

    base = s.mcp_public_url.strip().rstrip("/")
    mcp = build_mcp(config, robots, speech, auth_server_provider=oauth, auth=AuthSettings(
        issuer_url=base, resource_server_url=f"{base}/mcp", required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True), validate_token_resource=False))

    @mcp.custom_route(oauth.consent_path, methods=["GET", "POST"])
    async def consent(request: Request) -> Response:
        return await oauth.consent(request)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> Response:
        return JSONResponse({"ok": True})

    return _http_app(mcp)
