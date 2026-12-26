"""OpenAI-compatible model servers (chat, speech-to-text, text-to-speech),
configured in the app's Settings. API keys stay in this process."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from reachy_studio.config import Config, RobotEntry

log = logging.getLogger(__name__)


class SpeechError(Exception):
    pass


def speed_field(speed: float) -> dict[str, float]:
    """The OpenAI speech "speed" field, left out at normal speed (not every server knows it)."""
    return {} if abs(speed - 1.0) < 0.01 else {"speed": speed}


@dataclass
class Endpoint:
    base_url: str
    api_key: str | None
    model: str

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}


#: What takes a picture's place for a model that can't see.
NO_PICTURE = ("[A picture was here, but this AI model can't see pictures. If it matters, say that you "
              "can't see right now; never guess what was in it.]")

_ABOUT_PICTURES = re.compile(r"multi-?modal|image|vision|picture", re.I)
_REFUSED = re.compile(r"(not|n't|no|un)[ -]?(currently )?(support|accept|allow|a (multimodal|vision))"
                      r"|only (supports? |accepts? )?text|text[- ]only|no endpoints found"
                      r"|at most 0 image|mmproj|not a (multimodal|vision)", re.I)


def refuses_pictures(text: str) -> bool:
    """Whether a server's error says that the model takes no pictures (not that one picture was wrong)."""
    if re.search(r"(expected|must be|should be|valid) (a )?(str|string)\b", text, re.I) and "list" in text.lower():
        return True  # a message with a picture is a list of parts; this one only knows plain text
    if re.search(r"format|too large|too big|size|resolution|decode|download|url", text, re.I) and \
            not re.search(r"multi-?modal|model|mmproj|endpoints", text, re.I):
        return False
    return bool(_ABOUT_PICTURES.search(text) and _REFUSED.search(text))


def has_pictures(messages: Any) -> bool:
    return any(isinstance(p, dict) and p.get("type") == "image_url"
               for m in messages or [] if isinstance(m, dict) and isinstance(m.get("content"), list)
               for p in m["content"])


def without_pictures(messages: list[Any]) -> list[Any]:
    """The same conversation in words only, for a model that can't see."""
    out: list[Any] = []
    for m in messages:
        if isinstance(m, dict) and has_pictures([m]):
            words = [str(p.get("text") or "") for p in m["content"] if isinstance(p, dict) and p.get("type") == "text"]
            m = {**m, "content": "\n".join([w for w in words if w] + [NO_PICTURE])}
        out.append(m)
    return out


def completion_from(r: httpx.Response) -> dict[str, Any]:
    """A chat completion from a server's reply: JSON, or a streamed reply (some servers,
    e.g. Open WebUI on its /api/v1 address, stream even when asked not to) put back
    together. Raises ValueError saying what came back when it is neither."""
    text = r.text
    kind = r.headers.get("content-type", "").split(";")[0]
    stripped = text.lstrip()
    if stripped.startswith("data:") or kind == "text/event-stream":
        content: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        finish = None
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            for ch in chunk.get("choices") or []:
                delta = ch.get("delta") or ch.get("message") or {}
                if delta.get("content"):
                    content.append(str(delta["content"]))
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(int(tc.get("index", len(calls))),
                                            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += fn.get("name") or ""
                    slot["function"]["arguments"] += fn.get("arguments") or ""
                finish = ch.get("finish_reason") or finish
        message: dict[str, Any] = {"role": "assistant", "content": "".join(content) or None}
        if calls:
            message["tool_calls"] = [calls[i] for i in sorted(calls)]
        return {"choices": [{"index": 0, "message": message, "finish_reason": finish or "stop"}]}
    try:
        data = json.loads(text)
    except ValueError:
        shown = " ".join(text.split())[:120] or "(empty)"
        hint = " It looks like a web page." if "html" in kind else ""
        raise ValueError(f"The server answered HTTP {r.status_code} with {kind or 'nothing'}, "
                         f"not an AI answer: {shown}.{hint}") from None
    if not isinstance(data, dict):
        raise ValueError("The server's answer isn't a chat completion.")
    return data


class Speech:
    def __init__(self, config: Config, timeout: float = 120.0) -> None:
        self.config = config
        self.timeout = timeout
        self._clients: dict[int, httpx.AsyncClient] = {}

    def client(self) -> httpx.AsyncClient:
        key = id(asyncio.get_running_loop())
        c = self._clients.get(key)
        if c is None or c.is_closed:
            c = self._clients[key] = httpx.AsyncClient(timeout=self.timeout)
        return c

    # ------------------------------------------------------------ endpoints

    def llm(self) -> Endpoint:
        s = self.config.settings
        return Endpoint(s.llm_base_url.rstrip("/"), self.config.secrets.get("llm_api_key"), s.llm_model)

    def text_only(self) -> list[str]:
        """The models on the AI server in use that turned out not to take pictures."""
        return list(self.config.settings.text_only_models.get(self.llm().base_url) or [])

    def set_text_only(self, model: str, text_only: bool) -> None:
        """Remember (or forget) that this model on this server takes no pictures."""
        base = self.llm().base_url
        names = {n for n in self.text_only() if n != model} | ({model} if text_only else set())
        known = {k: v for k, v in self.config.settings.text_only_models.items() if k != base}
        self.config.update(text_only_models={**known, **({base: sorted(names)} if names else {})})

    def _voice_base(self, own: str, llm_base: str) -> str:
        """The voice URL, or the AI model's when empty. Open WebUI serves chat under
        `/api` but speech under `/api/v1`: an AI model address ending in `/api` gets `/v1`."""
        if own:
            return own.rstrip("/")
        return llm_base + "/v1" if llm_base.endswith("/api") else llm_base

    def stt(self) -> Endpoint:
        s, llm = self.config.settings, self.llm()
        if not s.stt_enabled:
            return Endpoint("", None, s.stt_model)
        base = self._voice_base(s.stt_base_url, llm.base_url)
        key = self.config.secrets.get("stt_api_key") if s.stt_base_url else llm.api_key
        return Endpoint(base, key, s.stt_model)

    def tts(self) -> Endpoint:
        s, llm = self.config.settings, self.llm()
        if not s.tts_enabled:
            return Endpoint("", None, s.tts_model)
        base = self._voice_base(s.tts_base_url, llm.base_url)
        key = self.config.secrets.get("tts_api_key") if s.tts_base_url else llm.api_key
        return Endpoint(base, key, s.tts_model)

    # ------------------------------------------------------------ calls

    def personality_voice(self, entry: RobotEntry | None) -> str | None:
        """The voice of the personality this robot uses, or None when it has none of its own."""
        if entry is None:
            return None
        return self.config.settings.personality_voices.get(entry.personality or "default") or None

    async def synthesize(self, text: str, voice: str | None = None, fmt: str | None = None) -> tuple[bytes, str]:
        """Text-to-speech; returns (audio bytes, file extension)."""
        ep = self.tts()
        if not ep.enabled:
            raise SpeechError("Text-to-speech is not set up (Settings → Speech).")
        s = self.config.settings
        fmt = fmt or s.tts_format or "mp3"
        payload = {"model": ep.model, "input": text[:4000], "voice": voice or s.tts_voice,
                   "response_format": fmt, **speed_field(s.tts_speed)}
        try:
            r = await self.client().post(f"{ep.base_url}/audio/speech", json=payload, headers=ep.headers())
            if r.status_code in (400, 404, 422) and payload["voice"] != s.tts_voice:
                # A voice this server doesn't have: say it in the general one rather than not at all.
                log.warning("The voice server refused the voice %r; using %r", payload["voice"], s.tts_voice)
                payload["voice"] = s.tts_voice
                r = await self.client().post(f"{ep.base_url}/audio/speech", json=payload, headers=ep.headers())
        except httpx.HTTPError as e:
            raise SpeechError(f"Text-to-speech server unreachable: {e}") from e
        if r.status_code >= 400:
            raise SpeechError(f"Text-to-speech server answered HTTP {r.status_code}: {r.text[:300]}")
        ctype = r.headers.get("content-type", "")
        ext = "wav" if "wav" in ctype else "ogg" if "ogg" in ctype else "flac" if "flac" in ctype else fmt
        return r.content, ext

    async def self_test(self, part: str = "all") -> dict[str, Any]:
        """Try each configured service once with the saved settings (Settings → Test).

        *part*: "llm" (the AI model), "voice" (speech and speech recognition) or "all".

        Returns {"checks": [{name, ok (True/False/None = skipped), detail}], "audio",
        "audioType"}: the speech made by the test, so the page can play it. The speech
        is also sent to speech recognition, so no microphone is needed.
        """
        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool | None, detail: str) -> None:
            checks.append({"name": name, "ok": ok, "detail": detail})

        def took(t0: float) -> str:
            return f"{time.monotonic() - t0:.1f} s"

        def http_error(r: httpx.Response) -> str:
            return f"HTTP {r.status_code}: {r.text.strip()[:200]}"

        if part != "voice":
            llm = self.llm()
            if not llm.enabled:
                add("AI model", False, "No server URL set.")
            else:
                t0 = time.monotonic()
                try:
                    r = await self.client().get(f"{llm.base_url}/models", headers=llm.headers(), timeout=20)
                    if r.status_code >= 400:
                        add("AI model server", False, f"{llm.base_url} answered {http_error(r)}"
                            + (" (wrong or missing API key?)" if r.status_code in (401, 403) else ""))
                    else:
                        ids = [str(m.get("id")) for m in (r.json().get("data") or []) if isinstance(m, dict)]
                        if not llm.model:
                            add("AI model server", False, f"Reachable, {len(ids)} models, but no model is set.")
                        elif ids and llm.model not in ids:
                            near = ", ".join(i for i in ids if llm.model.lower() in i.lower())[:200]
                            add("AI model server", False, f"Reachable, but it has no model named "
                                f"'{llm.model}'" + (f" (did you mean {near}?)" if near else f" ({len(ids)} models)."))
                        else:
                            add("AI model server", True, f"Reachable in {took(t0)}, model '{llm.model}' found.")
                except (httpx.HTTPError, ValueError) as e:
                    add("AI model server", False, f"Can't reach {llm.base_url}: {e or type(e).__name__}")
                if llm.model:
                    t0 = time.monotonic()
                    try:
                        r = await self.client().post(
                            f"{llm.base_url}/chat/completions", headers=llm.headers(), timeout=120,
                            json={"model": llm.model, "stream": False, "max_tokens": 40,
                                  "messages": [{"role": "user", "content": "Reply with one short friendly sentence."}]})
                        if r.status_code >= 400:
                            add("AI model answers", False, http_error(r))
                        else:
                            data = completion_from(r)
                            msg = (data.get("choices") or [{}])[0].get("message") or {}
                            reply = str(msg.get("content") or "").strip()
                            add("AI model answers", bool(reply),
                                f"“{reply[:160]}” ({took(t0)})" if reply else "It answered with no text.")
                    except (httpx.HTTPError, ValueError) as e:
                        add("AI model answers", False, f"No answer: {e or type(e).__name__}")

        audio: bytes | None = None
        ctype = ""
        if part != "llm":
            tts = self.tts()
            if not tts.enabled:
                add("Speech (the robot talks)", None, "Turned off.")
            else:
                t0 = time.monotonic()
                try:
                    audio, ext = await self.synthesize("Hello! I'm Reachy, and my voice works.")
                    ctype = {"wav": "audio/wav", "ogg": "audio/ogg", "flac": "audio/flac", "opus": "audio/ogg",
                             "aac": "audio/aac"}.get(ext, "audio/mpeg")
                    add("Speech (the robot talks)", bool(audio),
                        f"{len(audio) // 1024} KB of {ext} in {took(t0)}: press play to hear it.")
                except SpeechError as e:
                    add("Speech (the robot talks)", False, str(e))

            stt = self.stt()
            if not stt.enabled:
                add("Speech recognition", None, "Turned off.")
            elif not audio:
                add("Speech recognition", None, "Needs the test speech, which didn't work.")
            else:
                t0 = time.monotonic()
                ext = ctype.split("/")[-1].replace("mpeg", "mp3")
                try:
                    r = await self.client().post(
                        f"{stt.base_url}/audio/transcriptions", headers=stt.headers(), timeout=120,
                        files={"file": (f"test.{ext}", audio, ctype)}, data={"model": stt.model})
                    if r.status_code >= 400:
                        add("Speech recognition", False, http_error(r))
                    else:
                        try:
                            text = str(r.json().get("text", "")).strip()
                        except ValueError:
                            text = r.text.strip()
                        add("Speech recognition", bool(text),
                            f"Heard the test speech as “{text[:160]}” ({took(t0)})" if text
                            else "It heard nothing in the test speech.")
                except httpx.HTTPError as e:
                    add("Speech recognition", False, f"Can't reach {stt.base_url}: {e or type(e).__name__}")

        return {"checks": checks, "audio": audio, "audioType": ctype}

    async def close(self) -> None:
        for c in list(self._clients.values()):
            await c.aclose()
        self._clients.clear()

    def describe(self) -> dict[str, Any]:
        return {"llm": self.llm().enabled, "stt": self.stt().enabled, "tts": self.tts().enabled}
