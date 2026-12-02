"""Reachy Mini Local Studio backend.

Serves the web UI and relays to services the browser must not talk to
directly:

* an OpenAI-compatible LLM (chat completions + model list),
* OpenAI-compatible speech-to-text and text-to-speech endpoints,
* the robot daemon's REST API (the daemon only accepts cross-origin reads
  from localhost, so the browser reaches it through here).

API keys stay on the server. Every /api route except /api/login and
/api/session requires the app token (Authorization: Bearer <token>, or the
session cookie set by /api/login).

The camera, microphone and motion control do NOT go through this server: the
browser connects straight to the robot over WebRTC (port 8443).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

log = logging.getLogger("studio")

COOKIE = "studio_session"
HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer",
              "upgrade", "proxy-authorization", "proxy-authenticate", "host",
              "content-length", "content-encoding"}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Endpoint:
    base_url: str
    api_key: str
    model: str

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}


@dataclass
class Settings:
    app_token: str
    robot_host: str
    robot_api_port: int
    robot_signaling_port: int
    robot_token: str
    llm: Endpoint
    stt: Endpoint
    tts: Endpoint
    tts_voice: str
    tts_format: str
    system_prompt: str
    timeout_s: float
    static_dir: Path
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        llm = Endpoint(_env("LLM_BASE_URL").rstrip("/"), _env("LLM_API_KEY"), _env("LLM_MODEL"))
        # Speech endpoints default to the LLM server (Open WebUI serves all three).
        stt = Endpoint(_env("STT_BASE_URL", llm.base_url).rstrip("/"),
                       _env("STT_API_KEY", llm.api_key), _env("STT_MODEL", "whisper-1"))
        tts = Endpoint(_env("TTS_BASE_URL", llm.base_url).rstrip("/"),
                       _env("TTS_API_KEY", llm.api_key), _env("TTS_MODEL", "tts-1"))
        if _env("STT_ENABLED", "true").lower() in ("0", "false", "no", "off"):
            stt.base_url = ""
        if _env("TTS_ENABLED", "true").lower() in ("0", "false", "no", "off"):
            tts.base_url = ""
        return cls(
            app_token=_env("APP_TOKEN"),
            robot_host=_env("ROBOT_HOST", "reachy-mini.local"),
            robot_api_port=int(_env("ROBOT_API_PORT", "8000")),
            robot_signaling_port=int(_env("ROBOT_SIGNALING_PORT", "8443")),
            robot_token=_env("ROBOT_TOKEN"),
            llm=llm, stt=stt, tts=tts,
            tts_voice=_env("TTS_VOICE", "alloy"),
            tts_format=_env("TTS_FORMAT", "mp3"),
            system_prompt=_env("SYSTEM_PROMPT"),
            timeout_s=float(_env("REQUEST_TIMEOUT", "120")),
            static_dir=Path(_env("STATIC_DIR", str(Path(__file__).parent.parent / "web" / "dist"))),
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    clients: dict[int, httpx.AsyncClient] = {}

    def http() -> httpx.AsyncClient:
        """One pooled client per event loop (uvicorn has one; test clients make several)."""
        key = id(asyncio.get_running_loop())
        c = clients.get(key)
        if c is None or c.is_closed:
            c = clients[key] = httpx.AsyncClient(timeout=s.timeout_s)
        return c

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        for c in list(clients.values()):
            await c.aclose()
        clients.clear()

    app = FastAPI(title="Reachy Mini Local Studio", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.settings = s

    if not s.app_token:
        log.warning("APP_TOKEN is not set: anyone who can reach this server can use it")

    def authorized(request: Request) -> bool:
        if not s.app_token:
            return True
        token = s.app_token.encode()
        auth = request.headers.get("authorization", "")
        if auth[:7].lower() == "bearer " and hmac.compare_digest(auth[7:].strip().encode(), token):
            return True
        cookie = request.cookies.get(COOKIE, "")
        return bool(cookie) and hmac.compare_digest(cookie.encode(), token)

    def require_auth(request: Request) -> None:
        if not authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")

    auth = [Depends(require_auth)]

    # ------------------------------------------------------------ session

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/session")
    async def session(request: Request) -> dict[str, bool]:
        return {"authenticated": authorized(request), "auth_required": bool(s.app_token)}

    @app.post("/api/login")
    async def login(request: Request, response: Response) -> dict[str, bool]:
        body = await request.json()
        token = str(body.get("token", ""))
        if s.app_token and not hmac.compare_digest(token.encode(), s.app_token.encode()):
            raise HTTPException(status_code=401, detail="wrong token")
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", max_age=60 * 60 * 24 * 30)
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/config", dependencies=auth)
    async def config() -> dict[str, Any]:
        return {
            # The browser connects to the robot itself, so it needs the robot's
            # token; it only gets it after signing in to Studio.
            "robot": {"host": s.robot_host, "signalingPort": s.robot_signaling_port,
                      "token": s.robot_token or None},
            "llm": {"enabled": s.llm.enabled, "model": s.llm.model},
            "stt": {"enabled": s.stt.enabled},
            "tts": {"enabled": s.tts.enabled, "voice": s.tts_voice},
            "systemPrompt": s.system_prompt,
        }

    # ------------------------------------------------------------ LLM

    def _need(ep: Endpoint, what: str) -> None:
        if not ep.enabled:
            raise HTTPException(status_code=503, detail=f"{what} is not configured")

    async def _upstream_error(r: httpx.Response) -> JSONResponse:
        try:
            detail: Any = r.json()
        except ValueError:
            detail = r.text[:2000]
        return JSONResponse({"error": "upstream error", "status": r.status_code, "detail": detail},
                            status_code=502 if r.status_code < 500 else r.status_code)

    @app.get("/api/models", dependencies=auth)
    async def models() -> Any:
        _need(s.llm, "LLM_BASE_URL")
        try:
            r = await http().get(f"{s.llm.base_url}/models", headers=s.llm.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"LLM server unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        return r.json()

    @app.post("/api/chat", dependencies=auth)
    async def chat(request: Request) -> Any:
        _need(s.llm, "LLM_BASE_URL")
        body = await request.json()
        if not body.get("model"):
            body["model"] = s.llm.model
        url = f"{s.llm.base_url}/chat/completions"
        try:
            if body.get("stream"):
                req = http().build_request("POST", url, json=body, headers=s.llm.headers())
                r = await http().send(req, stream=True)
                if r.status_code >= 400:
                    await r.aread()
                    return await _upstream_error(r)

                async def relay():
                    try:
                        async for chunk in r.aiter_raw():
                            yield chunk
                    finally:
                        await r.aclose()

                return StreamingResponse(relay(), media_type="text/event-stream")
            r = await http().post(url, json=body, headers=s.llm.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"LLM server unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        return r.json()

    # ------------------------------------------------------------ speech

    @app.post("/api/stt", dependencies=auth)
    async def stt(request: Request) -> Any:
        _need(s.stt, "STT_BASE_URL")
        form = await request.form()
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise HTTPException(status_code=400, detail="file is required")
        data = await upload.read()
        files = {"file": (upload.filename or "speech.webm", data,
                          upload.content_type or "application/octet-stream")}
        fields = {"model": str(form.get("model") or s.stt.model)}
        if form.get("language"):
            fields["language"] = str(form.get("language"))
        try:
            r = await http().post(f"{s.stt.base_url}/audio/transcriptions",
                                  files=files, data=fields, headers=s.stt.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"speech-to-text unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        try:
            return r.json()
        except ValueError:
            return {"text": r.text}

    @app.post("/api/tts", dependencies=auth)
    async def tts(request: Request) -> Any:
        _need(s.tts, "TTS_BASE_URL")
        body = await request.json()
        text = str(body.get("input", "")).strip()
        if not text:
            raise HTTPException(status_code=400, detail="input is required")
        payload = {
            "model": body.get("model") or s.tts.model,
            "input": text[:4000],
            "voice": body.get("voice") or s.tts_voice,
            "response_format": body.get("response_format") or s.tts_format,
        }
        try:
            r = await http().post(f"{s.tts.base_url}/audio/speech", json=payload,
                                  headers=s.tts.headers())
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"text-to-speech unreachable: {e}") from e
        if r.status_code >= 400:
            return await _upstream_error(r)
        return Response(r.content, media_type=r.headers.get("content-type", "audio/mpeg"))

    # ------------------------------------------------------------ robot REST

    @app.api_route("/api/robot/{path:path}", methods=["GET", "POST", "PUT", "DELETE"],
                   dependencies=auth)
    async def robot(path: str, request: Request) -> Response:
        if ".." in path.split("/"):
            raise HTTPException(status_code=400, detail="bad path")
        url = f"http://{s.robot_host}:{s.robot_api_port}/api/{path}"
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in HOP_BY_HOP | {"cookie", "authorization", "origin", "referer"}}
        if s.robot_token:
            headers["Authorization"] = f"Bearer {s.robot_token}"
        try:
            r = await http().request(request.method, url, params=request.query_params,
                                     content=await request.body(), headers=headers)
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"robot unreachable at {url}: {e}") from e
        out = {k: v for k, v in r.headers.items() if k.lower() not in HOP_BY_HOP}
        return Response(r.content, status_code=r.status_code, headers=out)

    # ------------------------------------------------------------ web UI

    if s.static_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=s.static_dir / "assets", check_dir=False),
                  name="assets")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(s.static_dir / "index.html",
                                headers={"Cache-Control": "no-cache"})
    else:
        log.warning("web UI not found at %s (build web/ first)", s.static_dir)

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=_env("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(), host=_env("HOST", "0.0.0.0"), port=int(_env("PORT", "8080")),
                access_log=False)


if __name__ == "__main__":
    main()
