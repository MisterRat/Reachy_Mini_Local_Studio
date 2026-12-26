"""Stand-ins for the services Studio talks to, for tests and local demos.

* FakeLLM: an OpenAI-compatible server (models, chat completions with tool
  calls, audio transcriptions, audio speech).
* FakeRobotAPI: the bits of the daemon REST API Studio relays.

Run standalone: `python tests/fake_services.py` (LLM on :9100).
"""

from __future__ import annotations

import io
import json
import math
import struct
import wave

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, Response

llm = FastAPI()
LLM_REQUESTS: list[dict] = []


def _wav(seconds: float = 0.4, freq: float = 440.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n)))
    return buf.getvalue()


@llm.get("/v1/models")
def models(request: Request):
    LLM_REQUESTS.append({"path": "/v1/models", "auth": request.headers.get("authorization")})
    return {"object": "list", "data": [{"id": "fake-vision"}, {"id": "fake-small"}]}


@llm.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    LLM_REQUESTS.append({"path": "/v1/chat/completions", "body": body,
                         "auth": request.headers.get("authorization")})
    msgs = body["messages"]
    if any(isinstance(m.get("content"), list) for m in msgs):
        # Models that take no pictures, in the words of real servers.
        if body.get("model") == "text-only":
            return JSONResponse({"detail": "Multimodal data provided, but "
                                           " model does not support multimodal requests."}, status_code=400)
        if body.get("model") == "plain-text":
            return JSONResponse({"detail": "expected string or bytes-like object, got 'list'"}, 400)
        if body.get("model") == "bad-day":
            return JSONResponse({"detail": "Internal error"}, status_code=500)
    last = msgs[-1]
    if body.get("stream"):
        chunk = {"choices": [{"delta": {"content": "streamed"}}]}
        return Response(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n", media_type="text/event-stream")
    text = last["content"] if isinstance(last["content"], str) else " ".join(
        p.get("text", "") for p in last["content"] if isinstance(p, dict))
    if last["role"] == "user" and "look left" in text.lower():
        return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "move_head", "arguments": json.dumps({"roll": 0, "pitch": 0, "yaw": 30})}},
            {"id": "call_2", "type": "function", "function": {"name": "look", "arguments": "{}"}},
        ]}, "finish_reason": "tool_calls"}]}
    saw_image = any(isinstance(m.get("content"), list) and any(
        p.get("type") == "image_url" for p in m["content"]) for m in msgs)
    reply = "I looked left and I can see the room." if saw_image else f"You said: {text}"
    return {"choices": [{"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}]}


@llm.get("/webpage/models")
def webpage_models():
    return {"object": "list", "data": [{"id": "fake-vision"}]}


@llm.post("/webpage/chat/completions")
async def webpage_chat():
    # Some servers answer an unknown address with their web page (HTTP 200).
    return Response("<!doctype html><html><body>App</body></html>", media_type="text/html")


@llm.post("/streamy/chat/completions")
async def streamy_chat(request: Request):
    # A server that streams even when asked not to (stream: false).
    parts = [{"choices": [{"delta": {"role": "assistant", "content": "Hello "}}]},
             {"choices": [{"delta": {"content": "there."}, "finish_reason": "stop"}]}]
    body = "".join(f"data: {json.dumps(p)}\n\n" for p in parts) + "data: [DONE]\n\n"
    return Response(body, media_type="text/event-stream")


@llm.post("/v1/audio/transcriptions")
async def transcriptions(request: Request):
    form = await request.form()
    f = form.get("file")
    data = await f.read() if hasattr(f, "read") else b""
    LLM_REQUESTS.append({"path": "/v1/audio/transcriptions", "bytes": len(data),
                         "model": form.get("model")})
    return {"text": "hello robot"}


@llm.get("/v1/audio/voices")
async def voices_list():
    return {"voices": ["am_fenrir", "af_heart", "bm_george"]}


@llm.post("/v1/audio/speech")
async def speech(request: Request):
    body = await request.json()
    LLM_REQUESTS.append({"path": "/v1/audio/speech", "body": body})
    if not body.get("input"):
        return JSONResponse({"error": "no input"}, status_code=400)
    return Response(_wav(), media_type="audio/wav")


robot_api = FastAPI()
ROBOT_REQUESTS: list[dict] = []


ROBOT_TOKEN: dict[str, str | None] = {"value": None}
IDLE: dict = {"supported": True, "settings": {"enabled": False, "breathing": True, "look_around": True,
                                              "antennas": True, "moves": False, "pace": "normal",
                                              "start_after_s": 30,
                                              "time_limit_min": 0}}


#: What the fake robot's log stream sends (journalctl short-iso lines); tests change it.
ROBOT_LOG: list[str] = []
ROBOT_NAME: dict[str, str] = {"value": "fakebot"}
SOUNDS: list[str] = ["chime.wav"]
#: What the fake robot's camera gives (no jpeg: this error).
PHOTO: dict = {"jpeg": b"\xff\xd8fake photo\xff\xd9", "status": 503, "detail": "The robot's camera is not running.",
               "allowed": False, "supported": True}
#: The fake robot's own saved settings (robot_settings.py's items).
KEPT: dict = {"rate": "balanced", "startup_volume": 75, "mic": 80, "startup_app": None, "telemetry": False}


@robot_api.websocket("/logs/ws/daemon")
async def robot_log(ws: WebSocket):
    token = ROBOT_TOKEN["value"]
    if token and ws.headers.get("authorization") != f"Bearer {token}":
        await ws.close(code=4401)
        return
    await ws.accept()
    for line in ROBOT_LOG:
        await ws.send_text(line)
    try:
        while True:
            await ws.receive_text()
    except Exception:  # noqa: BLE001 - the client left
        pass


@robot_api.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def robot_echo(path: str, request: Request):
    token = ROBOT_TOKEN["value"]
    if token and request.headers.get("authorization") != f"Bearer {token}":
        return JSONResponse({"detail": "access token required"}, status_code=401,
                            headers={"WWW-Authenticate": 'Bearer realm="reachy-mini"'})
    ROBOT_REQUESTS.append({"method": request.method, "path": path, "query": dict(request.query_params),
                           "origin": request.headers.get("origin"),
                           "auth": request.headers.get("authorization"),
                           "body": (await request.body()).decode(errors="replace")})
    if path == "apps/current-app-status" and "running" in KEPT:
        return {"info": {"name": "reachy_mini_conversation_app"}, "state": KEPT["running"]}
    if path == "apps/stop-current-app" and "running" in KEPT:
        KEPT["running"] = "done"
    if path == "idle" and IDLE["supported"]:
        if request.method == "PUT":
            import json as _json
            IDLE["settings"].update(_json.loads(await request.body() or b"{}"))
        return {"settings": IDLE["settings"], "status": {"state": "waiting", "reason": "Starts after 30 s"}}
    if path == "idle":
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if path.startswith("move/recorded-move-datasets/list/"):
        return (["chicken_peck", "simple_nod"] if "dances" in path else
                ["amazed1", "cheerful1", "relief1", "relief2", "sad1", "sad2", "thoughtful1", "thoughtful2",
                 "dance1", "waiting", "toc-toc-toc", "wake-mini-up", "yes1", "no1"])
    if path.startswith("move/play/recorded-move-dataset/"):
        return {"uuid": "move-1"}
    if path in ("media/tracking/rate", "media/wobbling", "volume/startup", "volume/microphone/current",
                "volume/microphone/set", "apps/startup-app", "telemetry"):
        import json as _json
        body = _json.loads(await request.body() or b"{}") if request.method != "GET" else {}
        if path == "media/tracking/rate":
            KEPT["rate"] = body.get("rate", KEPT["rate"])
            return {"rate": KEPT["rate"]}
        if path == "media/wobbling":
            KEPT["wobbling"] = body.get("enabled", KEPT.get("wobbling", False))
            return {"enabled": KEPT["wobbling"]}
        if path == "volume/startup":
            KEPT["startup_volume"] = body.get("volume", KEPT["startup_volume"])
            return {"volume": KEPT["startup_volume"]}
        if path.startswith("volume/microphone"):
            KEPT["mic"] = body.get("volume", KEPT["mic"])
            return {"volume": KEPT["mic"]}
        if path == "apps/startup-app":
            KEPT["startup_app"] = body.get("startup_app", KEPT["startup_app"]) if body else KEPT["startup_app"]
            return {"startup_app": KEPT["startup_app"]}
        KEPT["telemetry"] = body.get("enabled", KEPT["telemetry"])
        return {"enabled": KEPT["telemetry"], "disabled_by_env": KEPT.get("telemetry_blocked", False)}
    if path == "daemon/robot-name":
        if request.method == "POST":
            import json as _json
            ROBOT_NAME["value"] = _json.loads(await request.body() or b"{}").get("name", "")
        return {"name": ROBOT_NAME["value"]}
    if path == "media/sounds" and request.method == "GET":
        return {"files": SOUNDS}
    if path == "media/sounds/upload":
        form = await request.form()
        name = getattr(form.get("file"), "filename", "") or "upload.wav"
        SOUNDS.append(name)
        return {"status": "ok", "path": f"/tmp/reachy_mini_sounds/{name}"}
    if path.startswith("media/sounds/") and request.method == "DELETE":
        name = path.rsplit("/", 1)[-1]
        if name in SOUNDS:
            SOUNDS.remove(name)
        return {"status": "ok"}
    if path == "camera/photo/allowed" and PHOTO["supported"]:
        if request.method == "PUT":
            PHOTO["allowed"] = json.loads(await request.body())["allowed"]
        return {"allowed": PHOTO["allowed"]}
    if path.startswith("camera/photo") and not PHOTO["supported"]:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if path == "camera/photo" and not PHOTO["allowed"]:
        return JSONResponse({"detail": "Taking pictures is turned off"}, status_code=403)
    if path == "camera/photo":
        return (Response(PHOTO["jpeg"], media_type="image/jpeg") if PHOTO["jpeg"] else
                JSONResponse({"detail": PHOTO["detail"]}, status_code=PHOTO["status"]))
    if path == "daemon/restart":
        return {"job_id": "restart-1"}
    canned = {
        "daemon/status": {"state": "running", "robot_name": "fakebot", "version": "9.9.9"},
        "state/present_head_pose": {"x": 0.01, "y": 0.0, "z": 0.02, "roll": 0.0, "pitch": 0.1, "yaw": 0.0},
        "state/present_antenna_joint_positions": [0.5, -0.5],
        "state/present_body_yaw": 0.25,
        "move/running": [{"uuid": "u1"}],
        "volume/current": {"volume": 40},
        "volume/microphone/current": {"volume": 70, "platform": "linux", "device": "fake"},
        "state/doa": {"angle": 1.1, "speech_detected": True},
        "state/full": {
            # Head turned 0.3 rad left and a little tilted, 5 mm above its resting height.
            "head_pose": {"m": [0.9506, -0.3022, -0.0715, 0.0, 0.294, 0.9499, -0.1058, 0.0,
                                0.0998, 0.0795, 0.9918, 0.005, 0.0, 0.0, 0.0, 1.0]},
            "body_yaw": 0.25, "antennas_position": [0.5, -0.5],
            "doa": {"angle": 1.1, "speech_detected": True},
        },
    }
    if path in canned and request.method == "GET":
        return canned[path]
    return {"ok": True, "path": path}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(llm, host="127.0.0.1", port=9100, log_level="warning")
