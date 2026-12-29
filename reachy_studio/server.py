"""The app's local web server: serves the UI and its API.

The window talks to it on 127.0.0.1. With "remote access" on, other devices
on the LAN can open Studio too, but must sign in with the Studio token;
requests from this computer never need it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import ipaddress
import json
import logging
import platform
import re
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from reachy_studio import (
    __version__,
    backup_keep,
    books,
    cloudflare,
    daemon_swap,
    discovery,
    places,
    privacy,
    robot_backup,
    robot_books,
    robot_conversation,
    robot_faces,
    robot_health,
    robot_settings,
    robot_wifi,
    updates,
)
from reachy_studio.config import SECRET_KEYS, Config, Settings, new_token
from reachy_studio.jobs import Jobs
from reachy_studio.mcp_auth import StudioOAuthProvider
from reachy_studio.mcp_server import oauth_problem
from reachy_studio.robot_api import RobotAPI, RobotUnavailable
from reachy_studio.speech import (
    Endpoint, Speech, completion_from, has_pictures, refuses_pictures, speed_field, without_pictures,
)

log = logging.getLogger("studio.server")

COOKIE = "studio_session"
HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
              "proxy-authorization", "proxy-authenticate", "host", "content-length", "content-encoding"}


def static_dir() -> Path:
    """web/dist in a checkout; bundled 'web' folder in a packaged build."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "web"
    return Path(__file__).resolve().parent.parent / "web" / "dist"


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host in ("localhost", "testclient-local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _loopback_name(host_header: str) -> bool:
    """Whether a Host header names this computer (127.0.0.1, localhost or [::1], any port)."""
    name = host_header.strip().lower()
    if name.startswith("["):
        name = name[1:].split("]", 1)[0]
    elif name.count(":") == 1:
        name = name.split(":", 1)[0]
    return name in ("localhost", "testclient-local") or _is_loopback(name)


def same_site_problem(client: str | None, host_header: str, origin: str | None,
                      fetch_site: str | None) -> str | None:
    """Why a request must be refused as coming from another web site (None = it's fine).

    Requests from this computer get in without the Studio token, so a web page open
    in the browser here must not be able to use that: by DNS rebinding (a site's name
    pointed at 127.0.0.1, so its pages read Studio's answers) or by sending requests
    from its own page (cross-site request forgery).
    """
    if _is_loopback(client) and not _loopback_name(host_header):
        return "another site's name points at this computer"
    if fetch_site == "cross-site":
        return "a request from another web site"
    if origin is not None:
        netloc = urlsplit(origin).netloc.lower() if origin != "null" else ""
        if netloc != host_header.strip().lower():
            return "a request from another web page"
    return None


# After an update, Cloudflare can keep the relay's old code running for up to 5 minutes
# while robots are connected: Studio keeps offering it the voices until the new code takes them.
RELAY_UPDATE_S = 420.0
RELAY_RETRY_S = 15.0

class App:
    """Shared state for the server, the MCP server and the desktop shell."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.robots = RobotAPI(config)
        self.speech = Speech(config)
        self.jobs = Jobs()
        #: Books converted but not on the robot yet, by id (in memory only).
        self.opened_books: dict[str, dict[str, Any]] = {}
        #: OAuth sign-ins of AI apps to the MCP server (used only if enabled).
        self.oauth = StudioOAuthProvider(config.folder, lambda: config.secrets.get("mcp_token"))
        self.update_info: dict[str, Any] | None = None
        #: Set by the desktop shell: current MCP server state for the UI.
        self.mcp_state: dict[str, Any] = {"running": False}
        #: Set by the desktop shell: bring the window to the front.
        self.on_show: Any = None
        #: Set by the desktop shell when it has a window: pick_folder(start) -> path or None.
        self.pick_folder: Any = None


def create_app(state: App) -> FastAPI:
    config = state.config
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        # Away from home, robots set up on the home network are reached through your relay.
        watch = asyncio.create_task(state.robots.watch_routes())

        def keep_backups() -> None:  # one a day with changes, five each (also for older backups)
            for r in list(s().robots):
                try:
                    backup_keep.prune_robot(backups_root(), r.id)
                    backup_keep.prune_app(backups_root(), r.id)
                except Exception:  # noqa: BLE001 - never stop Studio starting
                    logging.getLogger("studio").exception("Tidying the backups of %s", r.name)

        asyncio.get_running_loop().run_in_executor(None, keep_backups)
        try:
            yield
        finally:
            watch.cancel()

    app = FastAPI(title="Reachy Mini Local Studio", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

    def s() -> Settings:
        return config.settings

    @app.middleware("http")
    async def same_site_only(request: Request, call_next: Any) -> Any:
        problem = same_site_problem(request.client.host if request.client else None,
                                    request.headers.get("host", ""), request.headers.get("origin"),
                                    request.headers.get("sec-fetch-site"))
        if problem:
            log.warning("Refused %s %s: %s", request.method, request.url.path, problem)
            return JSONResponse({"detail": "Refused: " + problem + "."}, status_code=403)
        return await call_next(request)

    # ------------------------------------------------------------ auth

    def authorized(request: Request) -> bool:
        client = request.client.host if request.client else None
        if _is_loopback(client):
            return True
        token = config.secrets.get("ui_token")
        if not (s().ui_remote_access and token):
            return False
        auth = request.headers.get("authorization", "")
        presented = auth[7:].strip() if auth[:7].lower() == "bearer " else request.cookies.get(COOKIE, "")
        return bool(presented) and hmac.compare_digest(presented.encode(), token.encode())

    def require_auth(request: Request) -> None:
        if not authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")

    auth = [Depends(require_auth)]

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "app": "reachy-mini-local-studio", "version": __version__}

    @app.get("/api/session")
    async def session(request: Request) -> dict[str, bool]:
        client = request.client.host if request.client else None
        return {"authenticated": authorized(request), "auth_required": not _is_loopback(client)}

    @app.post("/api/login")
    async def login(request: Request, response: Response) -> dict[str, bool]:
        token = str((await request.json()).get("token", ""))
        expected = config.secrets.get("ui_token") or ""
        if not (s().ui_remote_access and expected and hmac.compare_digest(token.encode(), expected.encode())):
            raise HTTPException(status_code=401, detail="wrong token")
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", max_age=60 * 60 * 24 * 30)
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # ------------------------------------------------------------ chat config

    @app.get("/api/config", dependencies=auth)
    async def chat_config() -> dict[str, Any]:
        entry = s().robot()
        robot = None
        if entry:
            # The page connects with this token by itself: only once it is sure where that goes.
            sure = state.robots.via_relay(entry) or await state.robots.is_robot(entry)
            entry = s().robot(entry.id) or entry
            robot = {"id": entry.id, "name": entry.name, "host": entry.host,
                     "signalingPort": entry.signaling_port,
                     "token": config.robot_token(entry.id) if sure else None,
                     "connection": "relay" if state.robots.via_relay(entry) else "local", "relay": None,
                     "away": entry.id in state.robots.away and entry.connection != "relay",
                     "softwareRef": entry.software_ref, "conversationRelease": entry.conversation_release,
                     "conversationVoice": entry.conversation_voice}
            if state.robots.via_relay(entry):
                # The browser SDK's relay mode: same protocol for Hugging Face and your Worker.
                robot["relay"] = {"url": config.relay_base(), "token": config.relay_token(),
                                  "robotName": state.robots.relay_name(entry),
                                  "mode": s().remote_mode}
        st = state.speech
        return {
            "robot": robot,
            "manualConnections": bool(s().manual_connections),
            "llm": {"enabled": st.llm().enabled, "model": s().llm_model, "textOnly": st.text_only()},
            "stt": {"enabled": st.stt().enabled},
            "tts": {"enabled": st.tts().enabled, "voice": s().tts_voice, "speed": s().tts_speed},
            "systemPrompt": s().system_prompt,
            # The versions this Studio installs on robots (for the "update ready" notice).
            "versions": {"software": daemon_swap.FORK_REF, "conversation": robot_conversation.CONVERSATION_REF},
        }

    # ------------------------------------------------------------ LLM relay

    def _need(ep: Endpoint, what: str) -> None:
        if not ep.enabled:
            raise HTTPException(status_code=503, detail=f"{what} is not set up (Settings)")

    async def _upstream_error(r: httpx.Response) -> JSONResponse:
        try:
            detail: Any = r.json()
        except ValueError:
            detail = r.text[:2000]
        return JSONResponse({"error": "upstream error", "status": r.status_code, "detail": detail},
                            status_code=502 if r.status_code < 500 else r.status_code)

    @app.get("/api/models", dependencies=auth)
    async def models() -> Any:
        ep = state.speech.llm()
        _need(ep, "The language model")
        try:
            r = await state.speech.client().get(f"{ep.base_url}/models", headers=ep.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Model server unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        return r.json()

    @app.get("/api/voices", dependencies=auth)
    async def voices() -> dict[str, Any]:
        """The voices the voice server offers (Kokoro-FastAPI and others: GET /audio/voices). Never raises."""
        ep = state.speech.tts()
        if not ep.base_url:
            return {"voices": [], "error": "No voice server is set up (Settings, AI & connections)."}
        try:
            r = await state.speech.client().get(f"{ep.base_url}/audio/voices", headers=ep.headers(), timeout=15)
        except httpx.HTTPError as e:
            return {"voices": [], "error": f"Can't reach the voice server: {e or type(e).__name__}"}
        if r.status_code >= 400:
            return {"voices": [], "error": f"The voice server answered HTTP {r.status_code} for its voice list."}
        try:
            data = r.json()
        except ValueError:
            return {"voices": [], "error": "The voice server didn't send a voice list."}
        items = data.get("voices", data.get("data", [])) if isinstance(data, dict) else data
        names = sorted({str(v.get("id") or v.get("name") or "") if isinstance(v, dict) else str(v)
                        for v in items or []} - {""})
        return {"voices": names, "error": None if names else "The voice server lists no voices."}

    @app.post("/api/faces/analyze", dependencies=auth)
    async def faces_analyze(request: Request) -> dict[str, Any]:
        """Face work for the robot: a JPEG photo in, face boxes and faceprints out (nothing kept)."""
        jpeg = await request.body()
        if not jpeg:
            raise HTTPException(400, "Send the photo as the request body.")
        folder = config.folder / "downloads" / "faces"
        try:
            from reachy_studio import face_engine

            if not all((folder / name).is_file() for name in face_engine.MODEL_SHA256):
                await asyncio.to_thread(robot_faces.fetch_models, folder, lambda _m: None)
            found = await asyncio.to_thread(face_engine.analyze_jpeg, folder, jpeg)
        except Exception as e:  # noqa: BLE001 - the page falls back to letting the robot do it
            raise HTTPException(503, f"Studio couldn't do the face work: {e}") from e
        return {"faces": found}

    @app.post("/api/models/lookup", dependencies=auth)
    async def models_lookup(request: Request) -> dict[str, Any]:
        """Model names on a server, for Settings → AI model: the URL and key typed on the
        page (not saved yet), else the saved ones. Never raises: the page shows the reason.
        The saved key only ever goes to the server it was saved for."""
        body = await request.json() if await request.body() else {}
        saved = state.speech.llm()
        base = str(body.get("base_url") or "").strip().rstrip("/") or saved.base_url
        key = str(body.get("api_key") or "").strip() or (saved.api_key if base == saved.base_url else "")
        if not base:
            return {"models": [], "error": "Enter the server URL first."}
        if not base.startswith(("http://", "https://")):
            return {"models": [], "error": "The server URL starts with http:// or https://."}
        ep = Endpoint(base, key, "")
        try:
            r = await state.speech.client().get(f"{ep.base_url}/models", headers=ep.headers(), timeout=15)
        except httpx.HTTPError as e:
            return {"models": [], "error": f"Can't reach {base}: {e or type(e).__name__}"}
        if r.status_code >= 400:
            hint = " (type this server's API key)" if r.status_code in (401, 403) and not key else \
                " (check the API key)" if r.status_code in (401, 403) else ""
            return {"models": [], "error": f"{base} answered HTTP {r.status_code}{hint}"}
        try:
            data = r.json()
        except ValueError:
            return {"models": [], "error": f"{base}/models didn't answer with a model list."}
        items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
        names = sorted({str(m.get("id") or m.get("name")) if isinstance(m, dict) else str(m)
                        for m in items or [] if m} - {"None", ""})
        return {"models": names, "error": None if names else "The server lists no models."}

    @app.post("/api/models/pictures", dependencies=auth)
    async def models_pictures(request: Request) -> dict[str, Any]:
        """Settings -> "Try pictures again": forget that a model couldn't see (it may have been updated)."""
        state.speech.set_text_only(str((await request.json()).get("model") or ""), False)
        return {"textOnly": state.speech.text_only()}

    @app.post("/api/chat", dependencies=auth)
    async def chat(request: Request) -> Any:
        ep = state.speech.llm()
        _need(ep, "The language model")
        body = await request.json()
        if not body.get("model"):
            body["model"] = ep.model
        url = f"{ep.base_url}/chat/completions"
        client = state.speech.client()
        model = str(body["model"])
        blind, skipped = model in state.speech.text_only(), False
        if blind and has_pictures(body.get("messages")):
            body["messages"] = without_pictures(body["messages"])

        def answer(r: httpx.Response) -> dict[str, Any]:
            return {**completion_from(r), "textOnly": blind, "pictureSkipped": skipped}

        try:
            if body.get("stream"):
                r = await client.send(client.build_request("POST", url, json=body, headers=ep.headers()),
                                      stream=True)
                if r.status_code >= 400:
                    await r.aread()
                    return await _upstream_error(r)

                async def relay():  # type: ignore[no-untyped-def]
                    try:
                        async for chunk in r.aiter_raw():
                            yield chunk
                    finally:
                        await r.aclose()

                return StreamingResponse(relay(), media_type="text/event-stream")
            r = await client.post(url, json=body, headers=ep.headers())
            failed = r.status_code >= 400 and r.status_code not in (401, 403, 404, 429)
            if failed and has_pictures(body.get("messages")):
                # Ask again in words only. Remember it only when the server says that the model can't see.
                again = await client.post(url, json={**body, "messages": without_pictures(body["messages"])},
                                          headers=ep.headers())
                if again.status_code < 400:
                    skipped = True
                    if refuses_pictures(r.text):
                        blind = True
                        state.speech.set_text_only(model, True)
                        log.info("The AI model %s takes no pictures; not sending it any from now on", model)
                    r = again
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Model server unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        try:
            return answer(r)
        except ValueError as e:
            # Open WebUI answers chat at /api/chat/completions; its /api/v1 address (the one
            # its speech uses) can answer chat with its web page. Try that once.
            if ep.base_url.endswith("/api/v1") and not body.get("stream"):
                try:
                    r2 = await client.post(f"{ep.base_url[:-3]}/chat/completions", json=body,
                                           headers=ep.headers())
                    if r2.status_code < 400:
                        return answer(r2)
                except (httpx.HTTPError, ValueError):
                    pass
            raise HTTPException(status_code=502, detail=str(e)) from None

    @app.post("/api/test-ai", dependencies=auth)
    async def test_ai(part: str = "all") -> dict[str, Any]:
        """Settings → Test: try the AI model ("llm"), the voice ("voice") or both, once."""
        if part not in ("all", "llm", "voice"):
            raise HTTPException(status_code=400, detail="part is llm, voice or all")
        result = await state.speech.self_test(part)
        audio = result.pop("audio")
        result["audio"] = base64.b64encode(audio).decode() if audio else None
        return result

    @app.post("/api/stt", dependencies=auth)
    async def stt(request: Request) -> Any:
        ep = state.speech.stt()
        _need(ep, "Speech-to-text")
        form = await request.form()
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise HTTPException(status_code=400, detail="file is required")
        files = {"file": (upload.filename or "speech.webm", await upload.read(),
                          upload.content_type or "application/octet-stream")}
        fields = {"model": str(form.get("model") or ep.model)}
        if form.get("language"):
            fields["language"] = str(form.get("language"))
        try:
            r = await state.speech.client().post(f"{ep.base_url}/audio/transcriptions",
                                                 files=files, data=fields, headers=ep.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Speech-to-text unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        try:
            return r.json()
        except ValueError:
            return {"text": r.text}

    @app.post("/api/tts", dependencies=auth)
    async def tts(request: Request) -> Any:
        ep = state.speech.tts()
        _need(ep, "Text-to-speech")
        body = await request.json()
        text = str(body.get("input", "")).strip()
        if not text:
            raise HTTPException(status_code=400, detail="input is required")
        payload = {"model": body.get("model") or ep.model, "input": text[:4000],
                   "voice": body.get("voice") or s().tts_voice,
                   "response_format": body.get("response_format") or s().tts_format,
                   **speed_field(float(body["speed"]) if body.get("speed") is not None else s().tts_speed)}
        try:
            r = await state.speech.client().post(f"{ep.base_url}/audio/speech", json=payload,
                                                 headers=ep.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Text-to-speech unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        return Response(r.content, media_type=r.headers.get("content-type", "audio/mpeg"))

    # ------------------------------------------------------------ active robot REST relay

    @app.api_route("/api/robot/{path:path}", methods=["GET", "POST", "PUT", "DELETE"], dependencies=auth)
    async def robot_proxy(path: str, request: Request) -> Response:
        if ".." in path.split("/"):
            raise HTTPException(status_code=400, detail="bad path")
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in HOP_BY_HOP | {"cookie", "authorization", "origin", "referer"}}
        try:
            r = await state.robots.request(request.method, path, params=request.query_params,
                                           content=await request.body(), headers=headers)
        except RobotUnavailable as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        if r.status_code < 300 and request.method in ("POST", "PUT") and s().active_robot:
            try:
                changed = robot_settings.from_request(request.method, path, json.loads(await request.body() or b"null"))
            except ValueError:
                changed = None
            if changed:
                remember(s().active_robot, *changed)
        out = {k: v for k, v in r.headers.items() if k.lower() not in HOP_BY_HOP}
        return Response(r.content, status_code=r.status_code, headers=out)

    def remember(robot_id: str, key: str, value: Any) -> None:
        """Keep a change to one of the robot's own settings in Studio's master copy."""
        entry = s().robot(robot_id)
        if entry is None:
            return
        if key == "idle" and isinstance(value, dict):
            value = {**(entry.robot_settings.get("idle") or {}), **value}
        config.update_robot(robot_id, robot_settings={**entry.robot_settings, key: value})

    @app.post("/api/robots/{robot_id}/look", dependencies=auth)
    async def robot_look(robot_id: str) -> dict[str, Any]:
        """Connect pressed: look again how to reach the robot (also with automatic connections off)."""
        entry = get_entry(robot_id)
        state.robots.look_again()
        await state.robots.check_route(entry, asked=True)
        return {"viaRelay": state.robots.via_relay(s().robot(robot_id) or entry)}

    async def may_change_robot(entry: Any) -> bool:
        """Whether Studio may change the robot's settings now (a verified backup comes first)."""
        return (state.robots.via_relay(entry) or robot_backup.has_verified(backups_root(), entry.id)
                or await nothing_to_back_up(entry))

    async def robot_pictures(entry: Any) -> bool | str:
        """Whether the robot lets AI apps take pictures, or why Studio can't tell."""
        try:
            r = await state.robots.request("GET", "camera/photo/allowed", robot_id=entry.id, timeout=6)
            if r.status_code == 404:
                return "needs_update"  # software from before pictures: it can't take any
            return bool(r.json()["allowed"]) if r.status_code < 300 else "failed"
        except RobotUnavailable:
            return "unreachable"
        except (ValueError, KeyError, TypeError):
            return "failed"

    async def tell_pictures(entry: Any, allowed: bool) -> str:
        """Give the robot its copy of "Let AI apps take pictures"; returns how it went."""
        now = await robot_pictures(entry)
        if isinstance(now, str):
            return now
        if now == allowed:
            return "same"
        if not await may_change_robot(entry):
            return "needs_backup"
        try:
            w = await state.robots.request("PUT", "camera/photo/allowed", robot_id=entry.id,
                                           json={"allowed": allowed}, timeout=6)
        except RobotUnavailable:
            return "unreachable"
        return "changed" if w.status_code < 300 else "failed"

    @app.get("/api/mcp/pictures", dependencies=auth)
    async def pictures_get() -> dict[str, Any]:
        """The switch "Let AI apps take pictures", and what each robot has."""
        entries = list(s().robots)
        found = await asyncio.gather(*(robot_pictures(e) for e in entries))
        chosen = s().mcp_pictures
        return {"allowed": any(f is True for f in found) if chosen is None else chosen,
                # Never chosen here: Studio changes nothing on the robots, so there is nothing to report.
                "robots": [{"name": e.name, "result": "same" if chosen is None or f == chosen else
                            f if isinstance(f, str) else "differs"}
                           for e, f in zip(entries, found, strict=True)]}

    @app.put("/api/mcp/pictures", dependencies=auth)
    async def pictures_put(request: Request) -> dict[str, Any]:
        """Turn pictures for AI apps on or off, on every robot, at once.

        A robot that can't be told now gets it the next time Studio connects to it.
        """
        allowed = (await request.json()).get("allowed")
        if not isinstance(allowed, bool):
            raise HTTPException(400, "allowed must be true or false")
        config.update(mcp_pictures=allowed)
        entries = list(s().robots)
        results = await asyncio.gather(*(tell_pictures(e, allowed) for e in entries))
        return {"allowed": allowed, "robots": [{"name": e.name, "result": r}
                                               for e, r in zip(entries, results, strict=True)]}

    @app.post("/api/robots/{robot_id}/settings/sync", dependencies=auth)
    async def robot_settings_sync(robot_id: str) -> dict[str, Any]:
        """Bring the robot's own settings in line with Studio's master copy.

        The first time Studio sees a setting it takes in the robot's value. A change
        needs a verified backup (like every change to the robot); without one, Studio
        says what differs and changes nothing.
        """
        entry = get_entry(robot_id)
        taken, changed, differs, missing = [], [], [], []
        may_change = await may_change_robot(entry)
        master = dict(entry.robot_settings)
        for key, item in robot_settings.ITEMS.items():
            try:
                r = await state.robots.request("GET", item.get_path, robot_id=robot_id, timeout=6)
            except RobotUnavailable as e:
                raise HTTPException(status_code=502, detail=str(e)) from e
            if r.status_code >= 400:
                missing.append(item.label)  # this robot's software doesn't have it
                continue
            on_robot = item.read(r.json())
            if key == "telemetry" and r.json().get("disabled_by_env"):
                # Blocked by our robot software, and Studio shows no switch for it. "On" chosen
                # before must not come back to life if the robot returns to Pollen's software.
                master[key] = False
            if key not in master:
                master[key] = on_robot
                taken.append(item.label)
            elif not robot_settings.same(key, master[key], on_robot):
                if not may_change:
                    differs.append(item.label)
                    continue
                w = await state.robots.request(item.set_method, item.set_path, robot_id=robot_id,
                                               json=item.body(master[key]), timeout=10)
                (changed if w.status_code < 300 else differs).append(item.label)
        config.update_robot(robot_id, robot_settings=master)
        if s().mcp_pictures is not None:
            result = await tell_pictures(entry, s().mcp_pictures)
            if result == "changed":
                changed.append("pictures for AI apps")
            elif result == "needs_backup":
                differs.append("pictures for AI apps")
        return {"taken": taken, "changed": changed, "differs": differs, "missing": missing,
                "needsBackup": bool(differs) and not may_change}

    # ------------------------------------------------------------ robots

    def robot_json(entry: Any) -> dict[str, Any]:
        return {"id": entry.id, "name": entry.name, "host": entry.host, "apiPort": entry.api_port,
                "signalingPort": entry.signaling_port, "tokenSet": bool(config.robot_token(entry.id)),
                "active": entry.id == s().active_robot, "connection": entry.connection,
                "relayName": entry.relay_name, "viaRelay": state.robots.via_relay(entry),
                "sshSaved": bool(config.ssh_password(entry.id)), "sshKnown": bool(entry.ssh_host_key),
                "sshDefault": entry.ssh_default_password}

    def get_entry(robot_id: str) -> Any:
        entry = s().robot(robot_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="no such robot")
        return entry

    def ssh_robot(entry: Any, b: dict[str, Any], host: str | None = None) -> daemon_swap.Robot:
        """Sign in to the robot over SSH: with the password typed, else the saved one, else Pollen's default.

        Remembers the robot's identity the first time, and a typed password once it has worked.
        """
        typed, saved = str(b.get("sshPassword") or ""), config.ssh_password(entry.id)
        password = typed or saved or "root"
        robot = daemon_swap.Robot(host or entry.host, str(b.get("sshUser") or "pollen"), password,
                                  token=config.robot_token(entry.id), host_key=entry.ssh_host_key)
        key = getattr(robot, "host_key", "") or ""
        default = password == "root"
        if key != entry.ssh_host_key or default != entry.ssh_default_password:
            config.update_robot(entry.id, ssh_host_key=key, ssh_default_password=default)
        if typed and typed != (saved or "root"):
            config.set_ssh_password(entry.id, None if default else typed)
        return robot

    @app.post("/api/robots/{robot_id}/trust-again", dependencies=auth)
    async def robots_trust_again(robot_id: str) -> dict[str, Any]:
        """The robot was reset, reflashed or replaced: forget its identity and its saved password."""
        entry = get_entry(robot_id)
        entry.ssh_host_key = ""
        config.set_ssh_password(robot_id, None)
        config.save()
        return robot_json(entry)

    @app.get("/api/places", dependencies=auth)
    async def places_search(country: str = "", q: str = "") -> dict[str, Any]:
        """Places for the weather, by country and postal code or town (asks Open-Meteo)."""
        try:
            return {"places": await asyncio.to_thread(places.search, country, q)}
        except places.PlaceError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    @app.get("/api/robots", dependencies=auth)
    async def robots_list() -> dict[str, Any]:
        return {"robots": [robot_json(r) for r in s().robots], "active": s().active_robot}

    def refuse_this_computer(host: str) -> None:
        """The robot is never this computer: localhost would make Studio (and its MCP) talk to itself."""
        h = host.strip().strip("[]").lower()
        try:
            loop = ipaddress.ip_address(h).is_loopback
        except ValueError:
            loop = h in ("localhost", "localhost.localdomain") or h.endswith(".localhost")
        if loop:
            raise HTTPException(status_code=400, detail=f"{host} is this computer, not the robot. Use the robot's "
                                "address on your network (for example reachy-mini.local).")

    @app.post("/api/robots", dependencies=auth)
    async def robots_add(request: Request) -> dict[str, Any]:
        b = await request.json()
        host = str(b.get("host", "")).strip()
        relay = b.get("connection") == "relay"
        if not host and not relay:
            raise HTTPException(status_code=400, detail="host is required")
        refuse_this_computer(host)
        token = b.get("token") or None
        if relay and not token:
            # The same robot, already known on the home network: through the relay it needs the same token.
            name = str(b.get("relayName") or b.get("name") or "").strip().lower()
            twin = next((r for r in s().robots if r.connection != "relay" and r.name.strip().lower() == name), None)
            token = config.robot_token(twin.id) if twin else None
        entry = config.add_robot(str(b.get("name") or host), host or "relay", int(b.get("apiPort") or 8000),
                                 int(b.get("signalingPort") or 8443), token)
        if relay:
            entry = config.update_robot(entry.id, connection="relay",
                                        relay_name=str(b.get("relayName") or b.get("name") or ""))
        return robot_json(entry)

    @app.put("/api/robots/{robot_id}", dependencies=auth)
    async def robots_update(robot_id: str, request: Request) -> dict[str, Any]:
        get_entry(robot_id)
        b = await request.json()
        if b.get("host"):
            refuse_this_computer(str(b["host"]))
        changes = {"name": b.get("name"), "host": b.get("host"), "api_port": b.get("apiPort"),
                   "signaling_port": b.get("signalingPort"), "connection": b.get("connection"),
                   "relay_name": b.get("relayName")}
        if "token" in b:
            changes["token"] = b["token"]
        return robot_json(config.update_robot(robot_id, **changes))

    @app.delete("/api/robots/{robot_id}", dependencies=auth)
    async def robots_delete(robot_id: str) -> dict[str, bool]:
        get_entry(robot_id)
        config.remove_robot(robot_id)
        return {"ok": True}

    @app.post("/api/robots/{robot_id}/select", dependencies=auth)
    async def robots_select(robot_id: str) -> dict[str, bool]:
        get_entry(robot_id)
        config.update(active_robot=robot_id)
        return {"ok": True}

    @app.get("/api/robots/{robot_id}/status", dependencies=auth)
    async def robots_status(robot_id: str) -> dict[str, Any]:
        get_entry(robot_id)
        return await state.robots.status(robot_id)

    @app.get("/api/robots/{robot_id}/health", dependencies=auth)
    async def robot_health_check(robot_id: str) -> dict[str, Any]:
        """The robot software's error and recent motor faults (from its log)."""
        entry = get_entry(robot_id)
        out: dict[str, Any] = {"reachable": False, "error": None, "motors": {}, "log": False}
        try:
            r = await state.robots.request("GET", "daemon/status", robot_id=robot_id, timeout=5)
        except RobotUnavailable as e:
            out["detail"] = str(e)
            return out
        out["reachable"] = r.status_code == 200
        if r.status_code == 200:
            out["error"] = robot_health.software_error(r.json())
        if not state.robots.via_relay(entry) and await state.robots.is_robot(entry):
            url = f"ws://{entry.host}:{entry.api_port}/logs/ws/daemon"
            try:
                lines = await robot_health.read_log(url, state.robots.headers(entry))
                out["motors"], out["log"] = robot_health.motor_faults(lines), True
            except Exception as e:  # noqa: BLE001 - an older robot, no log stream: just no motor details
                log.debug("robot log stream: %s", e)
        return out

    @app.put("/api/robots/{robot_id}/name", dependencies=auth)
    async def robot_rename(robot_id: str, request: Request) -> dict[str, Any]:
        """Rename the robot (its own name, which other apps see too) and Studio's entry for it."""
        entry = get_entry(robot_id)
        name = str((await request.json()).get("name") or "").strip()
        if not name or len(name) > 64:
            raise HTTPException(status_code=400, detail="A name of 1 to 64 characters, please.")
        try:
            r = await state.robots.request("POST", "daemon/robot-name", robot_id=robot_id, json={"name": name},
                                           timeout=10)
        except RobotUnavailable as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        if r.status_code == 404:
            raise HTTPException(status_code=409, detail="This robot's software can't be renamed (it's too old).")
        if r.status_code != 200:
            raise HTTPException(status_code=502, detail=f"The robot said {r.status_code}: {r.text[:200]}")
        stored = r.json().get("name") or name
        changes: dict[str, Any] = {"name": stored}
        # The relay finds the robot by its own name: keep Studio's copy in step.
        if entry.relay_name:  # one name: the relay finds the robot by it too
            changes["relay_name"] = stored
        config.update_robot(robot_id, **changes)
        return {"name": stored}

    @app.get("/api/robots/{robot_id}/token", dependencies=auth)
    async def robots_token(robot_id: str) -> dict[str, Any]:
        get_entry(robot_id)
        return {"token": config.robot_token(robot_id)}

    # ------------------------------------------------------------ remote access

    IDLE_MISSING = ("This robot's software has no idle behaviours. They come with Studio's private robot software "
                    "(Robot software, below): install it, or update it if it is already installed.")

    @app.get("/api/robots/{robot_id}/idle", dependencies=auth)
    async def robot_idle(robot_id: str) -> dict[str, Any]:
        get_entry(robot_id)
        try:
            r = await state.robots.request("GET", "idle", robot_id=robot_id, timeout=6)
        except RobotUnavailable as e:
            return {"supported": False, "reachable": False, "detail": str(e)}
        if r.status_code == 404:
            return {"supported": False, "reachable": True, "detail": IDLE_MISSING}
        if r.status_code == 401:
            return {"supported": False, "reachable": True,
                    "detail": "The robot refused the access token (set it above)."}
        if r.status_code >= 400:
            return {"supported": False, "reachable": True, "detail": f"Robot answered HTTP {r.status_code}"}
        return {"supported": True, "reachable": True, **r.json()}

    @app.put("/api/robots/{robot_id}/idle", dependencies=auth)
    async def robot_idle_set(robot_id: str, request: Request) -> dict[str, Any]:
        entry = get_entry(robot_id)
        if not await nothing_to_back_up(entry):
            require_backup(entry)
        b = await request.json()
        allowed = {"enabled", "breathing", "look_around", "antennas", "moves", "pace", "start_after_s",
                   "time_limit_min"}
        body = {k: v for k, v in (b or {}).items() if k in allowed}
        try:
            r = await state.robots.request("PUT", "idle", robot_id=robot_id, json=body, timeout=8)
            if r.status_code < 300:
                remember(robot_id, "idle", body)
        except RobotUnavailable as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        if r.status_code == 404:
            raise HTTPException(status_code=409, detail=IDLE_MISSING)
        if r.status_code == 401:
            raise HTTPException(status_code=502, detail="The robot refused the access token (set it above).")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise HTTPException(status_code=400, detail=f"The robot refused these settings: {str(detail)[:300]}")
        return {"supported": True, "reachable": True, **r.json()}

    @app.post("/api/robots/{robot_id}/wifi", dependencies=auth)
    async def robot_wifi_now(robot_id: str, request: Request) -> dict[str, Any]:
        """The robot's Wi-Fi now (network, power saving as applied) and the networks it sees."""
        entry = get_entry(robot_id)
        b = await request.json() if (await request.body()) else {}
        if state.robots.via_relay(entry):
            return {"supported": False, "detail": "Wi-Fi settings need the robot on your network (SSH)."}
        if state.jobs.busy:
            return {"supported": False, "busy": True, "detail": "Another robot task is running."}

        def read() -> dict[str, Any]:
            robot = ssh_robot(entry, b)
            try:
                return {"supported": True, "wifi": robot_wifi.status(robot),
                        "networks": robot_wifi.networks(robot, rescan=bool(b.get("rescan")))}
            finally:
                robot.close()

        try:
            return await asyncio.to_thread(read)
        except daemon_swap.SwapError as e:
            return {"supported": False, "detail": str(e)}
        except Exception as e:  # noqa: BLE001 - SSH failures are shown, not raised
            return {"supported": False, "detail": f"Couldn't reach the robot over SSH: {e}"}

    # ------------------------------------------------------------ privacy: what's kept, logs

    @app.get("/api/privacy/local", dependencies=auth)
    async def privacy_local() -> dict[str, Any]:
        """Everything Studio keeps on this computer."""
        return {"items": await asyncio.to_thread(privacy.local_inventory, config.folder),
                "keep_logs_h": privacy.KEEP_LOGS_H}

    @app.get("/api/privacy/log/{name}", dependencies=auth)
    async def privacy_local_log(name: str, grep: str = "", limit: int = 2000) -> dict[str, Any]:
        """Studio's own log ("studio") or its robot-job log ("jobs"), last 24 hours."""
        if name not in ("studio", "jobs"):
            raise HTTPException(404, "No such log.")
        return {"lines": await asyncio.to_thread(privacy.read_local_log, config.folder, name, grep,
                                                 max(1, min(limit, 20000)))}

    @app.post("/api/privacy/local/delete", dependencies=auth)
    async def privacy_local_delete(request: Request) -> dict[str, Any]:
        """Delete one thing Studio keeps (logs, a backup, downloads, browser data)."""
        b = await request.json()
        try:
            await asyncio.to_thread(privacy.delete_local, config.folder, str(b.get("id") or ""))
        except (ValueError, OSError) as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    personalities_lock = threading.Lock()

    @app.post("/api/robots/{robot_id}/personalities", dependencies=auth)
    async def robot_personalities(robot_id: str, request: Request) -> dict[str, Any]:
        """The personalities: Studio's settings file has the master copy, the robot a copy.

        Every call first makes the robot's copy match Studio's (the first time, Studio takes
        in the robot's instead), then does *op*: "all" (just list), "save", "delete", or
        "choose" (the personality this robot uses and starts with).
        """
        entry = get_entry(robot_id)
        b = await request.json() if (await request.body()) else {}
        op = str(b.get("op") or "all")
        if op not in ("all", "save", "delete", "choose", "picture"):
            raise HTTPException(400, f"Unknown operation {op!r}.")
        if state.robots.via_relay(entry):
            raise HTTPException(400, "Personalities need the robot on your network (SSH).")
        params = b.get("params") if isinstance(b.get("params"), dict) else {}
        picture = str(params.get("svg") or "")
        whose = str(params.get("name") or "")
        if op == "picture":
            if not re.fullmatch(rf"{robot_conversation.PERSONALITY_FOLDER}/[^/\\]+", whose) or whose.endswith("/.."):
                raise HTTPException(400, "Only your own personalities can have another picture.")
            if picture and not robot_conversation.icon_ok(picture):
                raise HTTPException(400, "That picture can't be used.")
        if op != "all":
            require_backup(entry)
            if state.jobs.busy:
                raise HTTPException(409, "Another robot task is running; try again when it has finished.")

        def work() -> dict[str, Any]:
            # One at a time: each call starts from what the one before it left, so none undoes another.
            with personalities_lock:
                return change_personalities()

        def change_personalities() -> dict[str, Any]:
            st = config.settings
            put = dict(st.personalities) if st.personalities_taken else None
            if put is not None and not all(robot_conversation.profile_ok(t) for rel, t in put.items()
                                           if rel.endswith("profile.md")):
                # A damaged copy (Studio 0.2.48-0.2.55 cut files at 500 characters): never push
                # it over the robot's; take the robot's in instead.
                put = None
            if op == "all" and (state.jobs.busy or not robot_backup.has_verified(backups_root(), entry.id)):
                # Only look: nothing on the robot may change now.
                robot = ssh_robot(entry, b)
                try:
                    out = robot_conversation.personalities(robot, "all", {}, None, None)
                finally:
                    robot.close()
                if put is None:  # Studio has no good copy: it takes the robot's in
                    config.update(personalities=out["files"], personalities_taken=True)
                    config.update_robot(entry.id, personality=out["startup"])
                return {**(out.get("result") or {}), "startup": out["startup"]}
            startup = entry.personality or None
            if op == "choose":
                startup = str(params.get("name") or "") or "default"
            robot = ssh_robot(entry, b)
            try:
                if op == "picture":
                    if put is None:  # Studio has no copy yet: take the robot's in first
                        put = dict(robot_conversation.personalities(robot, "all", {}, None, startup)["files"])
                    if f"{whose}/profile.md" not in put:
                        raise HTTPException(404, "That personality isn't there any more.")
                    put.pop(f"{whose}/{robot_conversation.ICON_FILE}", None)
                    if picture:
                        put[f"{whose}/{robot_conversation.ICON_FILE}"] = picture
                out = robot_conversation.personalities(robot, "all" if op in ("choose", "picture") else op, params,
                                                       put, startup)
            finally:
                robot.close()
            # What the robot has now is what Studio had plus this change: keep it as the master copy.
            config.update(personalities=out["files"], personalities_taken=True)
            if out.get("voices"):
                config.update(personality_voices=out["voices"])
            config.update_robot(entry.id, personality=out["startup"])
            if out.get("error"):
                raise HTTPException(400, str(out["error"]))
            return {**(out.get("result") or {}), "startup": out["startup"]}

        try:
            result = await asyncio.to_thread(work)
        except daemon_swap.SwapError as e:
            raise HTTPException(502, str(e)) from None
        tell_relay_voices()
        return result

    @app.post("/api/robots/{robot_id}/personality-icons", dependencies=auth)
    async def robot_personality_icons(robot_id: str, request: Request) -> dict[str, Any]:
        """The personalities' pictures: {"icons": {name: svg}} for {"icons": {name: the app's id for it}}.

        Your own come from Studio's copy of the personality. The ones that come with the app are
        read from the robot once and kept, so they show with the robot off too.
        """
        entry = get_entry(robot_id)
        b = await request.json()
        wanted = {str(n): str(i) for n, i in (b.get("icons") or {}).items() if isinstance(n, str)}
        folder = config.folder / "icons"
        mine = config.settings.personalities
        icons: dict[str, str] = {}
        missing: dict[str, str] = {}
        for name, icon in wanted.items():
            own = mine.get(f"{name}/{robot_conversation.ICON_FILE}")
            if own:
                icons[name] = own
            elif re.fullmatch(r"[a-z0-9_-]{1,60}", icon):  # the app's own ones: "victorian-butler"
                kept = folder / f"{icon}.svg"
                if kept.is_file():
                    icons[name] = kept.read_text(encoding="utf-8")
                else:
                    missing[name] = icon
        if missing and not state.robots.via_relay(entry):
            def read() -> dict[str, str]:
                robot = ssh_robot(entry, b)
                try:
                    return robot_conversation.personality_icons(robot, sorted(missing))
                finally:
                    robot.close()

            try:
                got = await asyncio.to_thread(read)
            except Exception as e:  # noqa: BLE001 - only pictures: the names are shown without them
                log.info("No personality pictures from the robot: %s", e)
                got = {}
            for name, svg in got.items():
                if name in missing and svg.lstrip().startswith("<") and len(svg) <= 2_000_000:
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / f"{missing[name]}.svg").write_text(svg, encoding="utf-8")
                    icons[name] = svg
        return {"icons": icons}

    @app.post("/api/robots/{robot_id}/app-settings/keep", dependencies=auth)
    async def robot_app_settings_keep(robot_id: str, request: Request) -> dict[str, Any]:
        """Keep, in Studio's master copy, a change Studio just made through the app (language, …)."""
        entry = get_entry(robot_id)
        if state.robots.via_relay(entry):
            return {"kept": False}  # no SSH: kept the next time Studio is on the home network
        b = await request.json() if (await request.body()) else {}

        def work() -> dict[str, Any]:
            robot = ssh_robot(entry, b)
            try:
                held = robot_conversation.app_settings(robot)
            finally:
                robot.close()
            config.update_robot(entry.id, app_settings=held)
            return {"kept": True}

        try:
            return await asyncio.to_thread(work)
        except daemon_swap.SwapError as e:
            raise HTTPException(502, str(e)) from None

    # ------------------------------------------------------------ books

    def keep_opened(book: dict[str, Any]) -> dict[str, Any]:
        """Hold a converted book (in memory) until it is added or others are opened; return its preview."""
        state.opened_books.pop(book["id"], None)
        state.opened_books[book["id"]] = book
        while len(state.opened_books) > 5:
            state.opened_books.pop(next(iter(state.opened_books)))
        return books.summary(book)

    def calibre() -> books.Calibre:
        return books.Calibre(s().calibre_url, s().calibre_user, config.secrets.get("calibre_password") or "")

    @app.post("/api/books/open", dependencies=auth)
    async def book_open(request: Request) -> dict[str, Any]:
        """Convert a book file from this computer; it goes to the robot with the job "book-add"."""
        upload = (await request.form()).get("file")
        if upload is None or isinstance(upload, str):
            raise HTTPException(400, "file is required")
        data = await upload.read(books.MAX_FILE + 1)
        try:
            return keep_opened(await asyncio.to_thread(books.convert, upload.filename or "", data))
        except books.BookError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/books/calibre", dependencies=auth)
    async def calibre_get(q: str = "", library: str = "", offset: int = 0) -> dict[str, Any]:
        """Your Calibre library: {"url", "user", "passwordSet", "libraries", "library", "total", "books"}."""
        out: dict[str, Any] = {"url": s().calibre_url, "user": s().calibre_user,
                               "passwordSet": bool(config.secrets.get("calibre_password"))}
        if not s().calibre_url:
            return out

        def look() -> dict[str, Any]:
            c = calibre()
            libraries = c.libraries()
            chosen = library if library in libraries else next(iter(libraries))
            return {"libraries": libraries, "library": chosen, **c.search(q.strip()[:200], chosen, max(0, offset))}

        try:
            return {**out, **await asyncio.to_thread(look)}
        except books.BookError as e:
            return {**out, "error": str(e)}

    @app.post("/api/books/calibre", dependencies=auth)
    async def calibre_set(request: Request) -> dict[str, Any]:
        """{"url", "user", "password"} (a password left out stays) or {"open": id, "library"} converts a book."""
        b = await request.json()
        try:
            if "open" in b:
                return keep_opened(await asyncio.to_thread(calibre().book, int(b["open"]), str(b.get("library") or "")))
            url = str(b.get("url") or "").strip().rstrip("/")
            if url:
                books.Calibre(url)
            if url != s().calibre_url or b.get("password") is not None:  # never send it to another address
                config.secrets.set("calibre_password", str(b.get("password") or ""))
            config.update(calibre_url=url, calibre_user=str(b.get("user") or "") if url else "")
        except books.BookError as e:
            raise HTTPException(400, str(e)) from None
        return {"ok": True}

    # ------------------------------------------------------------ calendars

    def calendar_names() -> dict[str, Any]:
        """The calendars, without their links: whoever has a link can read the calendar."""
        return {"calendars": config.settings.calendars or []}

    @app.get("/api/calendars", dependencies=auth)
    async def calendars_get() -> dict[str, Any]:
        return calendar_names()

    @app.post("/api/calendars", dependencies=auth)
    async def calendars_change(request: Request) -> dict[str, Any]:
        """{"name", "url"} adds a calendar, {"remove": id} takes one away; the job "calendars" tells the robot."""
        b = await request.json()
        if "remove" in b:
            config.remove_calendars([str(b["remove"])])
            return calendar_names()
        try:
            new = robot_conversation.clean_calendar(str(b.get("name") or ""), str(b.get("url") or ""))
        except daemon_swap.SwapError as e:
            raise HTTPException(400, str(e)) from None
        have = config.calendars() or []
        if any(c["url"] == new["url"] for c in have):
            raise HTTPException(400, "That calendar is already there.")
        if len(have) >= robot_conversation.MAX_CALENDARS:
            raise HTTPException(400, f"At most {robot_conversation.MAX_CALENDARS} calendars.")
        config.add_calendar(new["name"] or "Calendar", new["url"])
        return calendar_names()

    @app.post("/api/robots/{robot_id}/privacy", dependencies=auth)
    async def privacy_robot(robot_id: str, request: Request) -> dict[str, Any]:
        """The robot: what it keeps, its log, limiting the log to 24 hours, deleting."""
        entry = get_entry(robot_id)
        b = await request.json() if (await request.body()) else {}
        action = str(b.get("action") or "inventory")
        if state.robots.via_relay(entry):
            raise HTTPException(400, "This needs the robot on your network (SSH).")
        if state.jobs.busy:
            raise HTTPException(409, "Another robot task is running; try again when it has finished.")

        def work() -> dict[str, Any]:
            robot = ssh_robot(entry, b)
            try:
                if action == "log":
                    return {"lines": privacy.robot_log(robot, str(b.get("grep") or ""),
                                                       max(1, min(int(b.get("limit") or 2000), 20000)))}
                if action == "limit-log":
                    privacy.limit_robot_log(robot)
                elif action == "delete-log":
                    privacy.delete_robot_log(robot)
                elif action == "delete":
                    privacy.delete_robot_item(robot, str(b.get("id") or ""))
                    if b.get("id") == "calendar":  # or Studio would put them back
                        config.remove_calendars([c["id"] for c in config.settings.calendars or []])
                elif action != "inventory":
                    raise ValueError(f"Unknown action {action!r}.")
                return privacy.robot_inventory(robot)
            finally:
                robot.close()

        try:
            return await asyncio.to_thread(work)
        except (daemon_swap.SwapError, ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e)) from e

    # ------------------------------------------------------------ conversation app (on the robot)

    CONV = robot_conversation.APP

    async def _robot_call(robot_id: str, method: str, path: str, **kw: Any) -> Any:
        """A daemon REST call for the Conversation tab: JSON, or HTTPException with a plain reason."""
        try:
            r = await state.robots.request(method, path, robot_id=robot_id, timeout=kw.pop("timeout", 15), **kw)
        except RobotUnavailable as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        if r.status_code == 401:
            raise HTTPException(status_code=502,
                                detail="The robot refused the access token (Settings, Robots, Advanced).")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise HTTPException(status_code=400 if r.status_code < 500 else 502,
                                detail=f"The robot said: {str(detail)[:300]}")
        try:
            return r.json()
        except ValueError:
            return None

    @app.get("/api/robots/{robot_id}/conversation", dependencies=auth)
    async def conversation_state(robot_id: str) -> dict[str, Any]:
        """What runs now, whether an antenna touch starts the conversation."""
        entry = get_entry(robot_id)
        out: dict[str, Any] = {"app": CONV, "release": robot_conversation.CONVERSATION_REF,
                               "settingsPage": f"http://{entry.host}:{robot_conversation.SETTINGS_PAGE_PORT}/"}
        try:
            cur = await _robot_call(robot_id, "GET", "apps/current-app-status", timeout=6)
        except HTTPException as e:
            return {**out, "reachable": False, "detail": e.detail}
        info = (cur or {}).get("info") or {}
        out["running"] = {"name": info.get("name"), "state": (cur or {}).get("state")} if cur else None
        try:
            out["wakeApp"] = (await _robot_call(robot_id, "GET", "apps/startup-app", timeout=6)).get("startup_app")
        except HTTPException:
            out["wakeApp"] = None
        token = config.robot_token(robot_id)
        if token and await state.robots.is_robot(entry):
            out["settingsPage"] += f"?token={token}"
        return {**out, "reachable": True}

    @app.post("/api/robots/{robot_id}/conversation/{what}", dependencies=auth)
    async def conversation_control(robot_id: str, what: str, request: Request) -> dict[str, Any]:
        """start / stop the conversation app; wake (antenna touch) on/off; privacy (nothing runs, asleep)."""
        entry = get_entry(robot_id)
        b = await request.json() if (await request.body()) else {}
        if what == "start":
            await _robot_call(robot_id, "POST", f"apps/start-app/{CONV}", timeout=60)
        elif what == "stop":
            await _robot_call(robot_id, "POST", "apps/stop-current-app", timeout=30)
        elif what == "privacy":
            # Asleep isn't enough by itself: an app that still runs goes on listening.
            cur = await _robot_call(robot_id, "GET", "apps/current-app-status", timeout=6)
            if cur and cur.get("state") in ("starting", "running"):
                await _robot_call(robot_id, "POST", "apps/stop-current-app", timeout=30)
            await _robot_call(robot_id, "POST", "move/play/goto_sleep", timeout=10)
        elif what == "wake":
            if not await nothing_to_back_up(entry):
                require_backup(entry)
            await _robot_call(robot_id, "PUT", "apps/startup-app",
                              json={"startup_app": CONV if b.get("on") else None}, timeout=60)
            remember(robot_id, "startup_app", CONV if b.get("on") else None)
        else:
            raise HTTPException(status_code=404, detail="unknown")
        return await conversation_state(robot_id)

    @app.get("/api/remote/robots", dependencies=auth)
    async def remote_robots() -> dict[str, Any]:
        """Robots online on the relay (to add or check them in the Robots tab)."""
        base, token = config.relay_base(), config.relay_token()
        if not base or not token:
            raise HTTPException(status_code=400, detail="Remote access isn't set up (Settings, Remote access)")
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(f"{base}/api/robot-status", headers={"Authorization": f"Bearer {token}"})
                linked: set[str] = set()
                if s().remote_mode == "cloudflare":
                    rl = await c.get(f"{base}/api/robots", headers={"Authorization": f"Bearer {token}"})
                    if rl.status_code == 200:
                        linked = {x.get("name") for x in rl.json().get("robots", [])}
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"The relay is not reachable: {e}") from e
        if r.status_code == 401:
            raise HTTPException(status_code=401, detail="The relay refused the key / token")
        if r.status_code != 200:
            raise HTTPException(status_code=502, detail=f"The relay answered HTTP {r.status_code}")
        robots = [{"name": x.get("robotName") or (x.get("meta") or {}).get("name") or "reachy_mini",
                   "busy": bool(x.get("busy")), "activeApp": x.get("activeApp"),
                   "commands": (x.get("robotName") or "") in linked}
                  for x in r.json().get("robots", [])]
        return {"robots": robots, "mode": s().remote_mode}

    def push_relay_voices() -> bool | None:
        """Tell your relay which voice and speed its MCP `speak` tool uses for each robot.

        None: nothing to tell. False: the relay didn't take it (not reachable, or an older one).
        """
        base, token = config.relay_base(), config.relay_token()
        if s().remote_mode != "cloudflare" or not base or not token or not state.speech.tts().enabled:
            return None
        # Only robots whose personality this Studio knows: another Studio may know the others.
        voices = {state.robots.relay_name(e): {
            "voice": state.speech.personality_voice(e) or s().tts_voice,
            "fallback": s().tts_voice, "speed": s().tts_speed}
            for e in s().robots if (e.personality or "default") in s().personality_voices}
        if not voices:
            return None
        try:
            r = httpx.put(f"{base}/speech", json={"robots": voices}, timeout=10,
                          headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError:
            return False
        return r.status_code < 300

    def tell_relay_voices(for_s: float = 0) -> None:
        """The same, without making anyone wait for it; keeps trying for *for_s* seconds."""
        def run() -> None:
            end = time.monotonic() + for_s
            while push_relay_voices() is False and time.monotonic() < end:
                time.sleep(RELAY_RETRY_S)

        threading.Thread(target=run, name="relay-voices", daemon=True).start()

    @app.post("/api/remote/check", dependencies=auth)
    async def remote_check() -> dict[str, Any]:
        url = s().relay_url
        if not url:
            raise HTTPException(status_code=400, detail="Enter your relay's address first")
        try:
            return await asyncio.to_thread(cloudflare.check_relay, url)
        except (httpx.HTTPError, cloudflare.CloudflareError) as e:
            raise HTTPException(status_code=502, detail=f"Not reachable as a relay: {e}") from e

    @app.post("/api/remote/cloudflare", dependencies=auth)
    async def remote_cloudflare(request: Request) -> dict[str, Any]:
        """Create / update your relay Worker on Cloudflare (runs as a job)."""
        b = await request.json()
        api_token = str(b.get("apiToken") or "").strip()
        if not api_token:
            raise HTTPException(status_code=400, detail="A Cloudflare API token is needed")
        account_id = str(b.get("accountId") or "").strip() or None
        share_tts = bool(b.get("shareTts"))

        def run(emit) -> Any:  # type: ignore[no-untyped-def]
            relay_key = config.secrets.get("relay_key") or ""
            new_key = not relay_key  # this Studio never had the relay's key
            if new_key:
                relay_key = new_token()  # kept only once the relay has it
            mcp_token = config.ensure_token("relay_mcp_token")
            entry = s().robot()
            tts = None
            if share_tts:
                ep = state.speech.tts()
                tts = {"TTS_URL": ep.base_url, "TTS_API_KEY": ep.api_key or "",
                       "TTS_MODEL": s().tts_model, "TTS_VOICE": s().tts_voice, "TTS_FORMAT": s().tts_format}
            result = cloudflare.deploy(api_token, relay_key=relay_key, mcp_token=mcp_token,
                                       robot_token=config.robot_token(entry.id) if entry else None,
                                       tts=tts, account_id=account_id, create_turn=not s().relay_turn,
                                       new_key=new_key, log=emit)
            if new_key:
                config.secrets.set("relay_key", relay_key)
            config.update(remote_mode="cloudflare", relay_url=result.url, relay_turn=result.turn)
            tell_relay_voices(for_s=RELAY_UPDATE_S)
            emit("Saved in Settings. Next: Settings, Robots → your robot → Advanced → "
                 "Set up remote access on the robot.")
            return {"url": result.url, "turn": result.turn}

        try:
            job = state.jobs.start("Set up your relay on Cloudflare", run)
        except RuntimeError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        return {"job": job.id}

    @app.post("/api/discover", dependencies=auth)
    async def discover(request: Request) -> dict[str, Any]:
        b = await request.json() if await request.body() else {}
        in_range: bool | None = None
        if b.get("hotspotOnly"):  # quick: has this computer joined a robot's hotspot by now?
            one = await asyncio.to_thread(discovery.probe_hotspot)
            found = [one] if one else []
        else:
            found, in_range = await asyncio.gather(
                asyncio.to_thread(discovery.discover, bool(b.get("scan", True))),
                asyncio.to_thread(discovery.hotspot_in_range))

        async def known_id(f: discovery.Found) -> str | None:
            """Which of Studio's robots this is."""
            at_home = [r for r in s().robots if r.connection != "relay"]
            if f.host != discovery.HOTSPOT_HOST:
                return next((r.id for r in at_home if r.host == f.host), None)
            # Every robot has this same address on its hotspot: only its identity tells which it is.
            for r in at_home:
                if r.ssh_host_key and await asyncio.to_thread(daemon_swap.same_identity, f.host, r.ssh_host_key):
                    return r.id
            return next((r.id for r in at_home if r.host == f.host and not r.ssh_host_key), None)

        ids = [await known_id(f) for f in found]
        return {"found": [{**f.to_json(), "known": i is not None, "knownId": i}
                          for f, i in zip(found, ids, strict=True)],
                "hotspot": {"ssid": discovery.HOTSPOT_SSID, "password": discovery.HOTSPOT_PASSWORD,
                            "inRange": in_range}}

    # ------------------------------------------------------------ full backups (on this computer)

    def backups_root() -> Path:
        chosen = s().backup_folder.strip()
        return Path(chosen).expanduser() if chosen else config.folder / "backups"
    NEED_BACKUP = ("Studio changes nothing on a robot until a verified backup of it is on this "
                   "computer. Press \"Back up now\" (Settings, Robots, Backups on this computer) first.")

    def require_backup(entry: Any) -> None:
        # Robots reached through a relay can't be backed up (no SSH); they were
        # backed up on the home network before the relay was set up.
        if not state.robots.via_relay(entry) and not robot_backup.has_verified(backups_root(), entry.id):
            raise HTTPException(status_code=409, detail=NEED_BACKUP)

    async def nothing_to_back_up(entry: Any) -> bool:
        """True for the simulator and a Lite: no robot computer to back up."""
        st = await state.robots.status(entry.id)
        d = st.get("daemon") or {}
        return bool(d.get("simulation_enabled") or d.get("mockup_sim_enabled")
                    or d.get("wireless_version") is False)

    @app.get("/api/robots/{robot_id}/backups", dependencies=auth)
    async def robot_backups(robot_id: str) -> dict[str, Any]:
        entry = get_entry(robot_id)
        items = [b.to_json() for b in robot_backup.list_local(backups_root(), entry.id)]
        required = not state.robots.via_relay(entry) and not await nothing_to_back_up(entry)
        return {"backups": items, "verified": any(b["verified"] for b in items),
                "folder": str(robot_backup.robot_folder(backups_root(), entry.id)),
                "root": str(backups_root()), "required": required}

    @app.post("/api/pick-folder", dependencies=auth)
    async def pick_folder(request: Request) -> dict[str, Any]:
        """Open the system's folder picker (desktop window only)."""
        b = await request.json()
        picker = getattr(state, "pick_folder", None)
        if picker is None:
            return {"supported": False, "path": None}
        path = await asyncio.to_thread(picker, str(b.get("start") or backups_root()))
        return {"supported": True, "path": path}

    @app.delete("/api/robots/{robot_id}/backups/{name}", dependencies=auth)
    async def robot_backup_delete(robot_id: str, name: str) -> dict[str, Any]:
        entry = get_entry(robot_id)
        if state.jobs.busy:
            raise HTTPException(status_code=409, detail="Wait for the current robot task to finish.")
        try:
            robot_backup.delete_local(backups_root(), entry.id, name)
        except daemon_swap.SwapError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        return {"ok": True}

    # ------------------------------------------------------------ daemon management (SSH)

    def bridge_servers() -> dict[str, Any]:
        """Studio's AI, speech recognition and voice settings, for the robot's built-in voice server."""
        st, sp = s(), state.speech
        llm = sp.llm()
        if not llm.base_url:
            raise daemon_swap.SwapError("Set up the AI model first (Settings, AI & connections).")
        if not st.llm_model:
            raise daemon_swap.SwapError("Pick the AI model first (Settings, AI & connections, Model).")
        # The same addresses and keys Studio itself uses (an empty speech URL means the AI model's server).
        stt_url = sp._voice_base(st.stt_base_url, llm.base_url)
        tts_url = sp._voice_base(st.tts_base_url, llm.base_url)
        return {
            "llm_url": llm.base_url, "llm_key": llm.api_key or "", "llm_model": st.llm_model,
            "stt_url": stt_url, "stt_model": st.stt_model,
            "stt_key": (config.secrets.get("stt_api_key") if st.stt_base_url else llm.api_key) or "",
            "tts_url": tts_url, "tts_model": st.tts_model, "tts_voice": st.tts_voice,
            "tts_key": (config.secrets.get("tts_api_key") if st.tts_base_url else llm.api_key) or "",
        }

    @app.post("/api/robots/{robot_id}/daemon", dependencies=auth)
    async def daemon_action(robot_id: str, request: Request) -> dict[str, Any]:
        entry = get_entry(robot_id)
        b = await request.json()
        action = b.get("action")
        titles = {"fork": "Install Studio's private robot software", "pollen": "Go back to Pollen's robot software",
                  "restore": "Roll back to a backup", "new-token": "New access token",
                  "status": "Check the robot's software", "backups": "List backups",
                  "delete-backups": "Delete old backups", "remote": "Set up remote access on the robot",
                  "backup": "Back up the robot to this computer",
                  "backup-check": "Check the robot is ready for a backup",
                  "restore-full": "Restore the robot from a backup on this computer",
                  "wifi": "Check the robot's Wi-Fi",
                  "wifi-powersave-off": "Turn Wi-Fi power saving off",
                  "wifi-powersave-on": "Turn Wi-Fi power saving on",
                  "wifi-join": "Move the robot to another Wi-Fi network",
                  "conversation": "Check the conversation app on the robot",
                  "conversation-install": "Install the conversation app on the robot",
                  "conversation-pollen": "Put Pollen's conversation app back on the robot",
                  "conversation-settings": "Save the conversation settings on the robot",
                  "conversation-undo": "Put back the conversation app from before",
                  "ssh-password": "Change the robot's password",
                  "calendars": "Save the calendar links on the robot",
                  "books": "Look at the books on the robot",
                  "book-add": "Put a book on the robot",
                  "book-delete": "Delete a book from the robot",
                  "faces-on": "Turn on face recognition on the robot",
                  "faces-off": "Turn off face recognition on the robot"}
        if action not in titles:
            raise HTTPException(status_code=400, detail="unknown action")
        # Anything that changes the robot needs a verified backup on this computer first.
        # Wi-Fi power saving is the exception: one network setting, easy to switch
        # back, and turning it off is often what lets a backup finish at all.
        changes = {"fork", "pollen", "restore", "new-token", "remote", "delete-backups", "restore-full",
                   "conversation-install", "conversation-pollen", "conversation-settings", "wifi-join",
                   "faces-on", "faces-off", "conversation-undo", "ssh-password", "calendars",
                   "book-add", "book-delete"}
        if action in changes:
            require_backup(entry)
        if action == "restore-full":
            try:
                chosen = robot_backup.find_local(backups_root(), entry.id, str(b.get("backup") or ""))
            except daemon_swap.SwapError as e:
                raise HTTPException(status_code=404, detail=str(e)) from e

        def remember_software(now: Any) -> None:
            """Note the robot's software version, for the "update ready" notice."""
            ref = (now.git_ref or "") if now.is_fork else f"pollen {now.version}" if now.source == "pypi" else ""
            config.update_robot(entry.id, software_ref=ref)

        def run(emit) -> Any:  # type: ignore[no-untyped-def]
            daemon_swap.set_log_hook(emit)
            robot = None
            try:
                if state.robots.via_relay(entry):
                    raise daemon_swap.SwapError(
                        "The Robot software buttons work over SSH on your home network. This "
                        "robot is set to connect through your relay; add it by its address on "
                        "your network to use them.")
                robot = ssh_robot(entry, b)
                robot.check_is_reachy()

                def http_robot(method: str, path: str) -> Any:
                    url = f"http://{entry.host}:{entry.api_port}/api/{path}"
                    tok = config.robot_token(entry.id)
                    with httpx.Client(timeout=60, trust_env=False) as c:
                        r = c.request(method, url, headers={"Authorization": f"Bearer {tok}"} if tok else {})
                    if r.status_code >= 400:
                        raise daemon_swap.SwapError(f"The robot said HTTP {r.status_code}: {r.text[:200]}")
                    return r.json() if r.content else None

                def conv_running() -> bool:
                    try:
                        cur = http_robot("GET", "apps/current-app-status") or {}
                    except (daemon_swap.SwapError, httpx.HTTPError):
                        return False
                    return ((cur.get("info") or {}).get("name") == CONV
                            and str(cur.get("state", "")).lower() not in ("stopped", "error", "done"))

                def stop_conv() -> None:
                    """Stop the conversation app and wait until it has.

                    The robot can answer with an error (HTTP 400) and still stop the app:
                    "No app is currently running" while it is already stopping, or an
                    asyncio error when the app was started from Studio's data channel.
                    What counts is whether the app stops, so wait for that either way.
                    """
                    try:
                        http_robot("POST", "apps/stop-current-app")
                    except daemon_swap.SwapError as e:
                        emit(f"The robot answered: {str(e)[:120]}. Waiting for the app to stop.")
                    for _ in range(50):
                        if not conv_running():
                            return
                        time.sleep(0.5)
                    raise daemon_swap.SwapError("The conversation app didn't stop; try again in a moment.")

                def restart_conv() -> None:
                    """Restart the conversation app: stop it (however the robot answers), then start it."""
                    stop_conv()
                    http_robot("POST", f"apps/start-app/{CONV}")

                def backup() -> robot_backup.LocalBackup:
                    made = robot_backup.make_backup(robot, backups_root(), entry.id, entry.name, emit)
                    # A robot that is connected and backed up is set up, however the
                    # backup was started (the wizard may have been closed meanwhile).
                    if not s().setup_done:
                        config.update(setup_done=True)
                    return made

                if action == "status":
                    now = robot.installed()
                    tokens = now.is_fork and robot.supports_token()
                    token = daemon_swap.current_token(robot) if tokens else None
                    if token:
                        config.set_robot_token(entry.id, token)
                    emit(f"Installed: {now.describe()}")
                    remember_software(now)
                    made = None
                    if b.get("autoBackup", True) and not robot_backup.has_verified(backups_root(), entry.id):
                        emit("There is no backup of this robot on this computer yet: making one now.")
                        made = backup().name
                    return {"installed": now.describe(), "fork": now.is_fork, "tokenSupport": tokens,
                            "tokenSet": bool(token), "backup": made}
                if action == "ssh-password":
                    new = str(b.get("newPassword") or "")
                    daemon_swap.change_password(robot, new)
                    config.set_ssh_password(entry.id, new)
                    config.update_robot(entry.id, ssh_default_password=False)
                    emit(f"Studio keeps it in this computer's {config.secrets.backend}. On another computer, "
                         "type it once under Robots, Sign-in to the robot.")
                    return {"passwordChanged": True}
                if action == "backup":
                    return {"backup": backup().name}
                def sync_conversation_settings(robot: Any, current: dict[str, Any],
                                               restart: bool = False) -> dict[str, Any]:
                    """Studio's settings file has the master copy: bring the robot's in line with it.

                    The first time (nothing in the file yet), Studio takes in the robot's.
                    """
                    master = dict(entry.conversation_settings)
                    try:
                        on_robot: dict[str, Any] | None = robot_conversation.clean_settings(current)
                    except daemon_swap.SwapError:
                        on_robot = None  # something Studio can't use: the master copy replaces it
                    saved = current
                    if not master:
                        if on_robot is not None:
                            config.update_robot(entry.id, conversation_settings=on_robot)
                    elif robot_conversation.clean_settings({**master, "name": entry.name}) != on_robot:
                        master["name"] = entry.name
                        emit("Bringing the robot's conversation settings in line with Studio's …")
                        servers = bridge_servers() if master.get("voiceSource") == "builtin" else None
                        saved = robot_conversation.write_settings(robot, master, servers)
                        restart = True
                    if restart and conv_running():
                        emit("Restarting the conversation app so it uses them …")
                        restart_conv()
                    return saved

                def sync_app_settings(robot: Any) -> bool:
                    """The same for the app's own choices (language, gestures, camera, faces…).

                    Returns whether the robot's copy was changed (the app then needs a restart).
                    """
                    on_robot = robot_conversation.app_settings(robot)
                    master = dict(entry.app_settings)
                    if not master:
                        config.update_robot(entry.id, app_settings=on_robot or {"version": 1})
                        return False
                    if master == on_robot:
                        return False
                    emit("Bringing the conversation app's language, gestures, camera and face settings "
                         "in line with Studio's …")
                    robot_conversation.app_settings(robot, put=master)
                    return True

                if action == "conversation":
                    found = robot_conversation.installed(robot)
                    emit("Conversation app: " + (
                        "not installed" if not found.get("installed") else
                        f"{'ours' if found.get('ours') else 'Pollen’s'} {found.get('version')}"
                        + (f" ({found['release']})" if found.get("release") else "")))
                    config.update_robot(entry.id, conversation_release=(
                        "none" if not found.get("installed") else
                        str(found.get("release") or "") if found.get("ours") else "pollen"))
                    current = robot_conversation.read_settings(robot)
                    if found.get("installed") and robot_backup.has_verified(backups_root(), entry.id):
                        app_changed = sync_app_settings(robot)
                        links = config.calendars()
                        if links is not None and found.get("ours"):
                            app_changed = robot_conversation.put_calendars(robot, links) or app_changed
                        if found.get("ours"):
                            app_changed = robot_conversation.put_global_prompt(robot, s().system_prompt) or app_changed
                            own_voice = current.get("voiceSource") == "builtin"
                            ready = own_voice and state.speech.llm().base_url and s().llm_model
                            if ready and robot_conversation.put_servers(robot, bridge_servers()):
                                emit("The robot has your current AI model and voice servers now.")
                                app_changed = True
                        current = sync_conversation_settings(robot, current, restart=app_changed)
                    config.update_robot(entry.id, conversation_voice=current.get("voiceSource") or "server")
                    return {"conversation": found, "settings": current,
                            "appBackups": [{k: x.get(k) for k in ("name", "version", "release", "bytes", "created")}
                                           for x in robot_conversation.list_app_backups(backups_root(), entry.id)]}
                if action == "conversation-install":
                    wheel = robot_conversation.fetch_wheel(config.folder / "downloads" / "conversation", emit)
                    # Only the app's own files and settings change: a backup of those is enough.
                    emit("First, a backup of the conversation app as it is now …")
                    robot_conversation.backup_app(robot, backups_root(), entry.id, emit)
                    running = conv_running()
                    if running:
                        emit("Stopping the conversation app …")
                        stop_conv()
                    found = robot_conversation.install(robot, wheel, emit)
                    config.update_robot(entry.id, conversation_release=str(found.get("release") or "")
                                        or robot_conversation.CONVERSATION_REF)
                    if running:
                        emit("Starting it again …")
                        http_robot("POST", f"apps/start-app/{CONV}")
                    return {"conversation": found, "settings": robot_conversation.read_settings(robot)}
                if action == "conversation-pollen":
                    emit("First, a backup of the conversation app as it is now …")
                    robot_conversation.backup_app(robot, backups_root(), entry.id, emit)
                    running = conv_running()
                    if running:
                        emit("Stopping the conversation app …")
                        stop_conv()
                    found = robot_conversation.install_pollen(robot, emit)
                    config.update_robot(entry.id, conversation_release="pollen")
                    if running:
                        emit("Starting it again …")
                        http_robot("POST", f"apps/start-app/{CONV}")
                    return {"conversation": found, "settings": robot_conversation.read_settings(robot)}
                if action == "conversation-undo":
                    saved = robot_conversation.list_app_backups(backups_root(), entry.id)
                    wanted = str(b.get("backup") or "")
                    picked = next((x for x in saved if x["name"] == wanted), None) if wanted else (
                        saved[0] if saved else None)
                    if picked is None:
                        raise daemon_swap.SwapError("There is no backup of the conversation app on this computer yet.")
                    running = conv_running()
                    if running:
                        emit("Stopping the conversation app …")
                        stop_conv()
                    found = robot_conversation.restore_app(robot, picked, emit)
                    config.update_robot(entry.id, conversation_release=str(found.get("release") or "")
                                        if found.get("ours") else "pollen")
                    if running:
                        emit("Starting it again …")
                        http_robot("POST", f"apps/start-app/{CONV}")
                    return {"conversation": found, "settings": robot_conversation.read_settings(robot)}
                if action == "conversation-settings":
                    wanted = b.get("settings") or {}
                    servers = bridge_servers() if wanted.get("voiceSource") == "builtin" else None
                    if servers is not None:
                        emit("Reachy's built-in voice uses your AI model, speech recognition and voice "
                             "from Settings, AI & connections.")
                    wanted["name"] = entry.name  # Reachy has one name: the robot's
                    saved = robot_conversation.write_settings(robot, wanted, servers)
                    robot_conversation.put_global_prompt(robot, s().system_prompt)
                    config.update_robot(entry.id, conversation_voice=saved.get("voiceSource") or "server",
                                        conversation_settings=robot_conversation.clean_settings(wanted))
                    emit("Saved on the robot.")
                    if conv_running():
                        emit("Restarting the conversation app so it uses them …")
                        restart_conv()
                    return {"settings": saved}
                if action in ("books", "book-add", "book-delete"):
                    if action == "books":
                        return {"books": robot_books.books(robot)}
                    before = len(robot_books.books(robot))
                    if action == "book-add":
                        book = state.opened_books.get(str(b.get("book") or ""))
                        if book is None:
                            raise daemon_swap.SwapError("Open the book again first.")
                        book = {**book, **{k: str(b[k]).strip()[:200] for k in ("title", "author") if b.get(k)}}
                        emit(f"Copying {book['title']} to the robot …")
                        there = robot_books.books(robot, add=book)
                        state.opened_books.pop(book["id"], None)
                    else:
                        there = robot_books.books(robot, delete=str(b.get("book") or ""))
                    if bool(before) != bool(there) and conv_running():  # reading is offered once there is a book
                        emit("Restarting the conversation app so it knows …")
                        restart_conv()
                    emit("Done.")
                    return {"books": there}
                if action == "calendars":
                    if robot_conversation.put_calendars(robot, config.calendars() or []) and conv_running():
                        emit("Restarting the conversation app so it uses them …")
                        restart_conv()
                    emit("Saved on the robot.")
                    return {"calendars": len(config.calendars() or [])}
                if action in ("faces-on", "faces-off"):
                    on = action == "faces-on"
                    if on:
                        models = robot_faces.fetch_models(config.folder / "downloads" / "faces", emit)
                        robot_faces.put_models(robot, models, emit)
                    enabled = robot_faces.set_enabled(robot, on)
                    config.update_robot(entry.id, app_settings=robot_conversation.app_settings(robot))
                    emit("Face recognition is on: Reachy greets people and remembers them."
                         if enabled else "Face recognition is off. The people Reachy knows are kept.")
                    if conv_running():
                        emit("Restarting the conversation app so it uses it …")
                        restart_conv()
                    return {"faces": enabled}
                if action == "wifi":
                    st = robot_wifi.status(robot)
                    emit(robot_wifi.describe(st))
                    return {"wifi": st}
                if action == "wifi-join":
                    _, mid = robot.run("cat /etc/machine-id", check=False)
                    _, hn = robot.run("hostname", check=False)
                    machine_id, hostname = mid.strip(), hn.strip()
                    on_own_hotspot = entry.host == discovery.HOTSPOT_HOST

                    def find_robot(_hint: str | None) -> daemon_swap.Robot:
                        """Sign in to this robot again, wherever it is now (same machine id)."""
                        hosts = [entry.host]
                        if hostname:
                            try:
                                hosts.append(socket.gethostbyname(f"{hostname}.local"))
                            except OSError:
                                pass
                        if on_own_hotspot:  # its new address isn't known yet, nor when this computer is back
                            hosts += [f.host for f in discovery.discover(True, 2.0)]
                        for h in dict.fromkeys(hosts):
                            try:
                                r = ssh_robot(entry, b, h)
                            except Exception:  # noqa: BLE001, S112 - try the next address
                                continue
                            _, got = r.run("cat /etc/machine-id", check=False)
                            if got.strip() == machine_id:
                                if h != entry.host:
                                    config.update_robot(entry.id, host=h)
                                    emit(f"The robot's address is now {h}; Studio updated it.")
                                return r
                            r.close()
                        raise daemon_swap.SwapError("not found yet")

                    result = robot_wifi.switch_network(robot, str(b.get("ssid") or ""),
                                                       str(b.get("wifiPassword") or ""), emit, find_robot)
                    new_robot = result.pop("robot", None)
                    if new_robot is not None:
                        try:
                            result["wifi"] = robot_wifi.status(new_robot)
                        finally:
                            new_robot.close()
                    if not result.get("ok"):
                        raise daemon_swap.SwapError(
                            f"The robot couldn't use {b.get('ssid')}"
                            + (f"; it's back on {robot_wifi.where_back(result)}." if result.get("back") else ".")
                            + " Check the password, or pick a stronger network.")
                    return result
                if action in ("wifi-powersave-off", "wifi-powersave-on"):
                    return {"wifi": robot_wifi.set_power_save(robot, action.endswith("-on"), emit)}
                if action == "backup-check":
                    checks = robot_backup.preflight(robot, backups_root())
                    for c in checks:
                        emit(f"{'OK  ' if c['ok'] else 'FIX '} {c['name']}: {c['detail']}")
                    return {"checks": checks, "ok": all(c["ok"] for c in checks)}
                if action == "restore-full":
                    try:
                        emit("First, a fresh backup of the robot as it is now …")
                        backup()
                    except daemon_swap.SwapError as e:
                        emit(f"The fresh backup failed ({str(e).splitlines()[0]}). Restoring anyway, "
                             "since the robot may need it.")
                    robot_backup.restore(robot, chosen, emit)
                    token = daemon_swap.current_token(robot)
                    daemon_swap.wait_for_daemon(entry.host, token=token)
                    config.set_robot_token(entry.id, token)
                    return {"restored": chosen.name, "token": token}
                if action in ("fork", "pollen", "restore", "new-token", "remote"):
                    emit("First, a fresh backup of the robot to this computer …")
                    backup()
                if action == "backups":
                    return {"backups": [{"path": x.path, "name": x.path.rsplit("/", 1)[-1],
                                         "installed": x.installed.describe()}
                                        for x in daemon_swap.list_backups(robot)]}
                if action == "delete-backups":
                    return {"deleted": daemon_swap.delete_old_backups(robot, daemon_swap.list_backups(robot))}
                if action == "remote":
                    mode = s().remote_mode
                    provider = {"cloudflare": "custom", "huggingface": "huggingface"}.get(mode, "off")
                    daemon_swap.set_remote_access(robot, provider, config.relay_base() or "",
                                                  config.robot_relay_token(entry.id))
                    return {"remote": provider}
                if action == "new-token":
                    token = daemon_swap.change_token(robot)
                    config.set_robot_token(entry.id, token)
                    return {"token": token, "new": True}
                if action == "fork":
                    result = daemon_swap.change(robot, "fork", ref=str(b.get("ref") or daemon_swap.FORK_REF))
                elif action == "pollen":
                    result = daemon_swap.change(robot, "pollen", version=b.get("version") or None)
                else:
                    wanted = str(b.get("backup") or "")
                    backups = daemon_swap.list_backups(robot)
                    match = next((x for x in backups if x.path == wanted or x.path.endswith("/" + wanted)), None)
                    if match is None:
                        raise daemon_swap.SwapError("That backup no longer exists on the robot")
                    result = daemon_swap.change(robot, "restore", backup_to_restore=match)
                # Keep the app's copy of the token in step with the robot.
                config.set_robot_token(entry.id, result.token)
                remember_software(result.installed)
                try:
                    if privacy.ensure_robot_log_limit(robot):
                        emit("The robot's log is kept 24 hours from now on, 32 MB at most.")
                except Exception as e:  # noqa: BLE001 - the change itself worked
                    emit(f"Couldn't limit the robot's log: {str(e).splitlines()[0]}")
                return {"installed": result.installed.describe(), "token": result.token,
                        "new": result.new_token}
            finally:
                daemon_swap.set_log_hook(None)
                if robot is not None:
                    robot.close()

        try:
            job = state.jobs.start(titles[action], run, robot=entry.id, action=action)
        except RuntimeError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        return {"job": job.id}

    @app.get("/api/jobs/current", dependencies=auth)
    async def job_current() -> dict[str, Any]:
        """The robot task running now, so a screen opened later can follow it."""
        job = state.jobs.current()
        return {"job": job.to_json() if job else None}

    @app.get("/api/jobs/{job_id}", dependencies=auth)
    async def job_status(job_id: str, since: int = 0) -> dict[str, Any]:
        job = state.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="no such job")
        return job.to_json(since)

    # ------------------------------------------------------------ settings

    def settings_json() -> dict[str, Any]:
        data = s().to_json()
        data.pop("robots", None)
        data["secretsSet"] = {k: bool(config.secrets.get(k)) for k in SECRET_KEYS}
        return data

    @app.get("/api/view", dependencies=auth)
    async def view_get() -> dict[str, Any]:
        """The Studio window's own choices (Quick settings switches, theme, layout…)."""
        return {"view": dict(s().view)}

    @app.put("/api/view", dependencies=auth)
    async def view_put(request: Request) -> dict[str, Any]:
        """Change some of the window's choices; the others stay."""
        b = await request.json()
        if not isinstance(b, dict):
            raise HTTPException(status_code=400, detail="Send an object of choices.")
        merged = {**s().view, **{str(k): str(v) for k, v in b.items()}}
        if len(merged) > 200:
            raise HTTPException(status_code=400, detail="Too many choices.")
        config.update(view=merged)
        return {"view": dict(s().view)}

    @app.get("/api/settings", dependencies=auth)
    async def settings_get() -> dict[str, Any]:
        return settings_json()

    @app.put("/api/settings", dependencies=auth)
    async def settings_put(request: Request) -> dict[str, Any]:
        b = await request.json()
        for key, value in (b.pop("secrets", None) or {}).items():
            if key in SECRET_KEYS and key not in ("mcp_token", "ui_token"):
                config.secrets.set(key, value or None)
        b.pop("active_robot", None)
        if b.get("mcp_enabled"):
            config.ensure_token("mcp_token")
        if b.get("ui_remote_access"):
            config.ensure_token("ui_token")
        config.update(**b)
        if any(k.startswith("tts_") for k in b):
            tell_relay_voices()
        return settings_json()

    @app.get("/api/settings/secret/{key}", dependencies=auth)
    async def settings_secret(key: str) -> dict[str, Any]:
        if key not in ("mcp_token", "ui_token", "relay_key", "relay_mcp_token"):
            raise HTTPException(status_code=404)
        return {"value": config.secrets.get(key)}

    @app.post("/api/settings/secret/{key}/regenerate", dependencies=auth)
    async def settings_regenerate(key: str) -> dict[str, Any]:
        if key not in ("mcp_token", "ui_token"):
            raise HTTPException(status_code=404)
        config.secrets.delete(key)
        if key == "mcp_token":
            state.oauth.revoke_all()  # a new token signs out every OAuth-connected AI app
        return {"value": config.ensure_token(key)}

    @app.get("/api/mcp/oauth", dependencies=auth)
    async def mcp_oauth_info() -> dict[str, Any]:
        base = config.settings.mcp_public_url.strip().rstrip("/")
        return {"enabled": config.settings.mcp_oauth, "problem": oauth_problem(config),
                "url": f"{base}/mcp" if base else None, "clients": state.oauth.connected_clients()}

    @app.post("/api/mcp/oauth/signout-all", dependencies=auth)
    async def mcp_oauth_signout() -> dict[str, Any]:
        state.oauth.revoke_all()
        return {"ok": True}

    # ------------------------------------------------------------ app info

    @app.get("/api/app", dependencies=auth)
    async def app_info() -> dict[str, Any]:
        lan = _local_ips()
        return {
            "version": __version__, "platform": platform.system(), "secretStore": config.secrets.backend,
            "lanAddresses": lan, "mcp": state.mcp_state, "update": state.update_info,
            "settingsFolder": str(config.folder),
        }

    @app.post("/api/app/show")
    async def app_show(request: Request) -> dict[str, bool]:
        """A second copy of the app asks this one to show its window."""
        client = request.client.host if request.client else None
        if not _is_loopback(client):
            raise HTTPException(status_code=403)
        if state.on_show:
            state.on_show()
        return {"ok": True}

    @app.post("/api/app/check-update", dependencies=auth)
    async def app_check_update() -> dict[str, Any]:
        state.update_info = await asyncio.to_thread(updates.check, s().beta_updates)
        return state.update_info or {}

    # ------------------------------------------------------------ web UI

    root = static_dir()
    if root.is_dir():
        app.mount("/assets", StaticFiles(directory=root / "assets", check_dir=False), name="assets")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})
    else:
        log.warning("web UI not found at %s (build web/ first)", root)

    return app


def _local_ips() -> list[str]:
    import socket

    ips: set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            ips.add(sock.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))
