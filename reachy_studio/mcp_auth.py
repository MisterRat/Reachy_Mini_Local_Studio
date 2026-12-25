"""Authorization for the MCP server, following the MCP spec.

Two ways in, both ``Authorization: Bearer <token>`` on every request:

1. **The MCP access token** shown in Settings. Paste it into clients that let
   you set a header (Open WebUI, Claude Code, Cursor, mcp-remote, ...).
2. **OAuth 2.1** for clients that follow the MCP authorization spec (hosted
   AI apps adding a "custom connector" by URL): the server publishes OAuth
   Protected Resource Metadata (RFC 9728) and acts as its own authorization
   server (RFC 8414 metadata, RFC 7591 dynamic client registration, PKCE,
   refresh-token rotation, RFC 8707 resource binding). The approval page asks
   for the MCP access token, so only its owner can grant access.

Issued tokens are stored hashed (SHA-256) in ``mcp_oauth.json``; regenerating
the MCP access token or using "Sign out all AI apps" revokes them all.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from reachy_studio.config import write_private

ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
PENDING_TTL = 600
SCOPE = "robot"
MAX_UNAPPROVED = 100  # apps that registered or asked, but were never allowed


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class StudioOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, folder: Path, static_token: Any, consent_path: str = "/oauth/consent") -> None:
        self._file = folder / "mcp_oauth.json"
        self._static_token = static_token  # callable -> current MCP access token
        self.consent_path = consent_path
        self._lock = threading.Lock()
        self._codes: dict[str, AuthorizationCode] = {}
        self._pending: dict[str, tuple[float, OAuthClientInformationFull, AuthorizationParams]] = {}
        self._data = self._load()

    # ---------------------------------------------------------------- storage

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for k in ("clients", "access", "refresh"):
            data.setdefault(k, {})
        return data

    def _save(self) -> None:
        tmp = self._file.with_suffix(".tmp")
        write_private(tmp, json.dumps(self._data))
        os.replace(tmp, self._file)

    def revoke_all(self) -> None:
        """Sign out every AI app that connected through OAuth."""
        with self._lock:
            self._data["access"].clear()
            self._data["refresh"].clear()
            self._codes.clear()
            self._save()

    def connected_clients(self) -> list[dict[str, Any]]:
        now = time.time()
        live = {v["client_id"] for v in self._data["refresh"].values()
                if not v.get("expires_at") or v["expires_at"] > now}
        return [{"client_id": cid, "name": c.get("client_name") or cid}
                for cid, c in self._data["clients"].items() if cid in live]

    # ---------------------------------------------------------------- clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self._data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self._lock:
            # Anyone who reaches this address may register; only those the owner approved are kept for good.
            approved = {v["client_id"] for k in ("access", "refresh") for v in self._data[k].values()}
            approved |= {c.client_id for _, c, _ in self._pending.values()}
            approved |= {c.client_id for c in self._codes.values()}
            others = [cid for cid in self._data["clients"] if cid not in approved]
            for cid in others[:max(0, len(others) - MAX_UNAPPROVED + 1)]:  # the oldest first
                del self._data["clients"][cid]
            self._data["clients"][client_info.client_id] = client_info.model_dump(mode="json")
            self._save()

    # ---------------------------------------------------------------- authorize

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        req_id = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if v[0] > now}
            for old in list(self._pending)[:max(0, len(self._pending) - MAX_UNAPPROVED + 1)]:
                del self._pending[old]
            self._pending[req_id] = (now + PENDING_TTL, client, params)
        return f"{self.consent_path}?{urlencode({'req': req_id})}"

    async def consent(self, request: Request) -> Response:
        """The approval page: the owner proves it with the MCP access token."""
        form = await request.form() if request.method == "POST" else {}
        req_id = str(form.get("req") or request.query_params.get("req") or "")
        pending = self._pending.get(req_id)
        if not pending or pending[0] < time.time():
            return HTMLResponse(_page("This approval link expired. Start the connection again "
                                      "from your AI app."), status_code=400)
        _, client, params = pending
        name = html.escape((client.client_name or client.client_id or "")[:80])
        where = urlsplit(str(params.redirect_uri))  # the part before an "@" is no address: only the host counts
        to = html.escape(where.hostname or str(params.redirect_uri)[:200])
        if request.method == "POST":
            if form.get("deny"):
                self._pending.pop(req_id, None)
                return RedirectResponse(construct_redirect_uri(
                    str(params.redirect_uri), error="access_denied", state=params.state), 302)
            token = str(form.get("token") or "").strip()
            expected = self._static_token() or ""
            if not (expected and hmac.compare_digest(token.encode(), expected.encode())):
                return HTMLResponse(_consent_form(req_id, name, to, error="That is not the MCP access token."),
                                    status_code=401)
            self._pending.pop(req_id, None)
            code = secrets.token_urlsafe(32)
            self._codes[code] = AuthorizationCode(
                code=code, scopes=params.scopes or [SCOPE], expires_at=time.time() + CODE_TTL,
                client_id=client.client_id, code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource, subject="owner")
            return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code,
                                                           state=params.state), 302)
        return HTMLResponse(_consent_form(req_id, name, to))

    # ---------------------------------------------------------------- tokens

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        code = self._codes.get(authorization_code)
        if code and code.client_id == client.client_id and code.expires_at > time.time():
            return code
        return None

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        with self._lock:
            self._data["access"][_h(access)] = {"client_id": client_id, "scopes": scopes,
                                                 "expires_at": now + ACCESS_TTL, "resource": resource}
            self._data["refresh"][_h(refresh)] = {"client_id": client_id, "scopes": scopes,
                                                   "expires_at": now + REFRESH_TTL, "resource": resource}
            # Drop expired entries.
            for kind in ("access", "refresh"):
                self._data[kind] = {k: v for k, v in self._data[kind].items() if v["expires_at"] > now}
            self._save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code already used")
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> RefreshToken | None:
        raw = self._data["refresh"].get(_h(refresh_token))
        if not raw or raw["client_id"] != client.client_id or raw["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=raw["client_id"], scopes=raw["scopes"],
                            expires_at=raw["expires_at"], resource=raw.get("resource"), subject="owner")

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        with self._lock:
            # Rotation: a refresh token works once.
            if self._data["refresh"].pop(_h(refresh_token.token), None) is None:
                raise TokenError("invalid_grant", "refresh token already used")
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        static = self._static_token()
        if static and hmac.compare_digest(token.encode(), static.encode()):
            return AccessToken(token=token, client_id="mcp-access-token", scopes=[SCOPE], subject="owner")
        raw = self._data["access"].get(_h(token))
        if not raw or raw["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=raw["client_id"], scopes=raw["scopes"],
                           expires_at=raw["expires_at"], resource=raw.get("resource"), subject="owner")

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._lock:
            self._data["access"].pop(_h(token.token), None)
            self._data["refresh"].pop(_h(token.token), None)
            self._save()


def _page(body: str) -> str:
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>Reachy Mini Local Studio</title><style>body{font:16px system-ui,sans-serif;"
            "max-width:440px;margin:60px auto;padding:0 16px;color:#1c1b19}input{width:100%;"
            "padding:8px;font:inherit;margin:8px 0}button{padding:8px 16px;font:inherit;margin-right:8px}"
            ".err{color:#b91c1c}</style>" + body)


def _consent_form(req_id: str, client_name: str, to: str, error: str = "") -> str:
    return _page(
        f"<h2>Allow {client_name} to control your robot?</h2>"
        "<p>It will be able to move the robot, change its volume, make it speak and, "
        "if you allow it in Studio, take pictures with its camera.</p>"
        f"<p>The access goes to <b>{to}</b>. The app chose its own name above, so check this "
        "address, and allow it only if you just started this from your AI app.</p>"
        "<form method=post><input type=hidden name=req value='" + html.escape(req_id) + "'>"
        "<label>Paste the <b>MCP access token</b> from Reachy Mini Local Studio (Settings → MCP):"
        "<input name=token type=password autocomplete=off autofocus required></label>"
        + (f"<p class=err>{html.escape(error)}</p>" if error else "")
        + "<button type=submit>Allow</button><button name=deny value=1 formnovalidate>Deny</button>"
        "</form>")
