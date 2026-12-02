"""OpenAI-compatible model servers (chat, speech-to-text, text-to-speech),
configured in the app's Settings. API keys stay in this process."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx

from reachy_studio.config import Config


class SpeechError(Exception):
    pass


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

    def stt(self) -> Endpoint:
        s, llm = self.config.settings, self.llm()
        if not s.stt_enabled:
            return Endpoint("", None, s.stt_model)
        base = (s.stt_base_url or llm.base_url).rstrip("/")
        key = self.config.secrets.get("stt_api_key") if s.stt_base_url else llm.api_key
        return Endpoint(base, key, s.stt_model)

    def tts(self) -> Endpoint:
        s, llm = self.config.settings, self.llm()
        if not s.tts_enabled:
            return Endpoint("", None, s.tts_model)
        base = (s.tts_base_url or llm.base_url).rstrip("/")
        key = self.config.secrets.get("tts_api_key") if s.tts_base_url else llm.api_key
        return Endpoint(base, key, s.tts_model)

    # ------------------------------------------------------------ calls

    async def synthesize(self, text: str, voice: str | None = None, fmt: str | None = None) -> tuple[bytes, str]:
        """Text-to-speech; returns (audio bytes, file extension)."""
        ep = self.tts()
        if not ep.enabled:
            raise SpeechError("Text-to-speech is not set up (Settings → Speech).")
        s = self.config.settings
        fmt = fmt or s.tts_format or "mp3"
        payload = {"model": ep.model, "input": text[:4000], "voice": voice or s.tts_voice,
                   "response_format": fmt}
        try:
            r = await self.client().post(f"{ep.base_url}/audio/speech", json=payload, headers=ep.headers())
        except httpx.HTTPError as e:
            raise SpeechError(f"Text-to-speech server unreachable: {e}") from e
        if r.status_code >= 400:
            raise SpeechError(f"Text-to-speech server answered HTTP {r.status_code}: {r.text[:300]}")
        ctype = r.headers.get("content-type", "")
        ext = "wav" if "wav" in ctype else "ogg" if "ogg" in ctype else "flac" if "flac" in ctype else fmt
        return r.content, ext

    async def close(self) -> None:
        for c in list(self._clients.values()):
            await c.aclose()
        self._clients.clear()

    def describe(self) -> dict[str, Any]:
        return {"llm": self.llm().enabled, "stt": self.stt().enabled, "tts": self.tts().enabled}
