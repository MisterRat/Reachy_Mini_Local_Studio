"""Set up (or update) your own relay on Cloudflare from Studio.

With a Cloudflare API token the user creates once (permissions: *Workers
Scripts: Edit*, and *Realtime / Calls: Edit* for the video relay), this:

1. finds the account (or uses the one given),
2. uploads the relay Worker bundled with Studio, with its Durable Object,
3. stores its secrets: the relay key, the MCP token, the robot's access token,
   a TURN key, and optionally the text-to-speech server for the MCP `speak` tool,
4. turns on its ``workers.dev`` address and returns it.

The API token is used for this run only; Studio does not keep it.
Everything goes to the user's own Cloudflare account.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

API = "https://api.cloudflare.com/client/v4"
SCRIPT_NAME = "reachy-mini-relay"
COMPATIBILITY_DATE = "2026-11-01"


class CloudflareError(Exception):
    pass


@dataclass
class Deployed:
    url: str
    account_id: str
    turn: bool


def worker_bundle() -> Path:
    """The relay Worker's built JavaScript (shipped inside the app, or worker/dist when developing)."""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(getattr(sys, "_MEIPASS", "")) / "index.js")
    here = Path(__file__).resolve().parent
    candidates += [here / "relay_worker.js", here.parent / "worker" / "dist" / "index.js"]
    for c in candidates:
        if c.is_file():
            return c
    raise CloudflareError("The relay Worker isn't bundled with this build of Studio "
                          "(developers: run `npm run build` in worker/).")


class Cloudflare:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url=API, timeout=60, transport=transport,
                                  headers={"Authorization": f"Bearer {token.strip()}"})

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, path: str, **kw) -> dict | list | None:  # type: ignore[no-untyped-def]
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise CloudflareError(f"Cloudflare is not reachable: {e}") from e
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or not body.get("success", r.status_code < 400):
            errors = "; ".join(str(e.get("message", e)) for e in body.get("errors", [])) or r.text[:300]
            if r.status_code in (401, 403):
                raise CloudflareError(f"Cloudflare refused the API token for this step ({errors}). "
                                      "Check its permissions (see the setup guide).")
            raise CloudflareError(f"Cloudflare: {errors} (HTTP {r.status_code})")
        return body.get("result")

    def account(self, account_id: str | None) -> str:
        if account_id:
            return account_id.strip()
        accounts = self._call("GET", "/accounts", params={"per_page": 50}) or []
        if not accounts:
            raise CloudflareError("This API token can't see any Cloudflare account.")
        if len(accounts) > 1:
            names = ", ".join(f"{a.get('name')} ({a.get('id')})" for a in accounts)  # type: ignore[union-attr]
            raise CloudflareError(f"The token can see several accounts; enter the Account ID to use: {names}")
        return accounts[0]["id"]  # type: ignore[index]

    def script_exists(self, account_id: str) -> bool:
        try:
            self._call("GET", f"/accounts/{account_id}/workers/scripts/{SCRIPT_NAME}/settings")
            return True
        except CloudflareError as e:
            if "10007" in str(e) or "not found" in str(e).lower() or "HTTP 404" in str(e):
                return False
            raise

    def turn_key(self, account_id: str) -> tuple[str, str]:
        """Create a Realtime TURN key: (key id, key secret). Raises CloudflareError saying why it couldn't.

        Cloudflare's current address is /realtime/turn_keys (the older /calls/turn_keys
        still works on many accounts); its answer may or may not be wrapped in
        {"result": …}, and calls the secret "secret" (older: "key"). Keys this relay
        made before are deleted first, so setting up again leaves only one. Nothing
        Cloudflare sends back is ever put in a message: it holds the secret.
        """
        last = "no answer"
        for base in (f"/accounts/{account_id}/realtime/turn_keys", f"/accounts/{account_id}/calls/turn_keys"):
            self._delete_old_turn_keys(base)
            try:
                r = self._http.post(base, json={"name": SCRIPT_NAME})
            except httpx.HTTPError as e:
                raise CloudflareError(f"Cloudflare is not reachable: {type(e).__name__}") from e
            try:
                body = r.json()
            except ValueError:
                body = {}
            got = body.get("result") if isinstance(body.get("result"), dict) else body
            secret = got.get("secret") or got.get("key") if isinstance(got, dict) else None
            if r.status_code < 400 and isinstance(got, dict) and got.get("uid") and secret:
                return str(got["uid"]), str(secret)
            codes = [str(e.get("code")) for e in (body.get("errors") or []) if isinstance(e, dict)]
            last = f"HTTP {r.status_code}" + (f", Cloudflare error {', '.join(codes)}" if codes else "")
            if r.status_code in (401, 403):
                last = f"the API token may not create TURN keys: add Realtime — Edit ({last})"
            elif r.status_code < 400:
                last = f"Cloudflare's answer had no key in the expected place ({last})"
        raise CloudflareError(last)

    def _delete_old_turn_keys(self, base: str) -> None:
        """Delete TURN keys this relay made before (named like it): only the new one is used."""
        try:
            r = self._http.get(base)
            body = r.json() if r.status_code < 400 else {}
        except (httpx.HTTPError, ValueError):
            return
        keys = body.get("result") if isinstance(body, dict) else None
        for k in keys if isinstance(keys, list) else []:
            if isinstance(k, dict) and k.get("name") == SCRIPT_NAME and k.get("uid"):
                try:
                    self._http.delete(f"{base}/{k['uid']}")
                except httpx.HTTPError:
                    pass

    def upload(self, account_id: str, secrets: dict[str, str], first_time: bool) -> None:
        bindings = [{"type": "durable_object_namespace", "name": "HUB", "class_name": "Hub"}]
        bindings += [{"type": "secret_text", "name": k, "text": v} for k, v in secrets.items() if v]
        metadata: dict = {
            "main_module": "index.js",
            "compatibility_date": COMPATIBILITY_DATE,
            "bindings": bindings,
            "observability": {"enabled": False},  # Cloudflare would keep a log of every request for days
        }
        if first_time:
            # SQLite-backed Durable Objects: the kind the free plan offers.
            metadata["migrations"] = {"new_tag": "v1", "new_sqlite_classes": ["Hub"]}
        else:
            # Updating: secrets not given again (e.g. the TURN key) stay as they are.
            metadata["keep_bindings"] = ["secret_text"]
        files = {
            "metadata": (None, json.dumps(metadata), "application/json"),
            "index.js": ("index.js", worker_bundle().read_bytes(), "application/javascript+module"),
        }
        self._call("PUT", f"/accounts/{account_id}/workers/scripts/{SCRIPT_NAME}", files=files)
        if not first_time:
            # Set each secret explicitly too: with keep_bindings, an old secret of the same
            # name could otherwise stay, and the relay would refuse Studio's key.
            for k, v in secrets.items():
                if v:
                    self._call("PUT", f"/accounts/{account_id}/workers/scripts/{SCRIPT_NAME}/secrets",
                               json={"name": k, "text": v, "type": "secret_text"})

    def workers_dev_url(self, account_id: str) -> str:
        self._call("POST", f"/accounts/{account_id}/workers/scripts/{SCRIPT_NAME}/subdomain",
                   json={"enabled": True, "previews_enabled": False})
        sub = self._call("GET", f"/accounts/{account_id}/workers/subdomain") or {}
        name = sub.get("subdomain") if isinstance(sub, dict) else None
        if not name:
            raise CloudflareError("Your Cloudflare account has no workers.dev subdomain yet: open "
                                  "Workers & Pages in the Cloudflare dashboard once to create it, then retry.")
        return f"https://{SCRIPT_NAME}.{name}.workers.dev"


def deploy(api_token: str, *, relay_key: str, mcp_token: str, robot_token: str | None = None,
           tts: dict[str, str] | None = None, account_id: str | None = None, create_turn: bool = True,
           new_key: bool = False,
           log: Callable[[str], None] = print, transport: httpx.BaseTransport | None = None) -> Deployed:
    """Create or update the relay Worker on the user's Cloudflare account."""
    cf = Cloudflare(api_token, transport)
    try:
        log("Checking the Cloudflare API token …")
        acct = cf.account(account_id)
        first = not cf.script_exists(acct)
        if not first and new_key:
            # Another computer set this relay up: a new key here would lock it (and the robots) out.
            raise CloudflareError("Your relay is already set up (from another computer). Don't set it up "
                                  "again here: paste its relay address and relay key (Copy buttons on that "
                                  "computer's Studio) in the fields above instead.")
        secrets = {"RELAY_KEY": relay_key, "MCP_TOKEN": mcp_token}
        if robot_token:
            secrets["ROBOT_TOKEN"] = robot_token
        turn = None
        if first or create_turn:
            log("Creating a TURN key for the video relay …")
            try:
                turn = cf.turn_key(acct)
            except CloudflareError as e:
                log(f"No TURN key ({e}): video works when a direct connection is possible, "
                    "but not through strict firewalls.")
        if turn:
            secrets["TURN_KEY_ID"], secrets["TURN_KEY_API_TOKEN"] = turn
        for k, v in (tts or {}).items():
            if v:
                secrets[k] = v
        log(("Creating" if first else "Updating") + f" the Worker '{SCRIPT_NAME}' …")
        cf.upload(acct, secrets, first)
        log("Turning on its workers.dev address …")
        url = cf.workers_dev_url(acct)
        log(f"Your relay: {url}")
        return Deployed(url, acct, bool(turn) or (not first and not create_turn))
    finally:
        cf.close()


def check_relay(url: str, timeout: float = 10) -> dict:
    """GET <relay>/health (public)."""
    with httpx.Client(timeout=timeout) as c:
        r = c.get(url.rstrip("/") + "/health")
    r.raise_for_status()
    data = r.json()
    if data.get("app") != "reachy-mini-relay":
        raise CloudflareError("That address answers, but it is not a Reachy Mini relay.")
    return data
