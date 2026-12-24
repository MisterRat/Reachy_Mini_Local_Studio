"""Optional update check: asks GitHub (only) for the latest release.

Off by default; turned on in Settings. Nothing is downloaded automatically:
the app only shows that a newer version exists, with a link.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from reachy_studio import __version__

log = logging.getLogger("studio.updates")

REPO = "MisterRat/Reachy_Mini_Local_Studio"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ALL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"


def _parse(v: str) -> tuple[Any, ...]:
    """A key to compare versions by: 1.1.0-beta.2 < 1.1.0-beta.10 < 1.1.0."""
    numbers, _, pre = v.strip().lstrip("vV").partition("-")
    first = [int(p) if p.isdigit() else 0 for p in numbers.split(".")]
    first += [0] * (3 - len(first))
    return (*first, not pre, *((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".") if p))


def is_newer(latest: str, current: str = __version__) -> bool:
    return _parse(latest) > _parse(current)


def check(betas: bool = False, timeout: float = 8.0) -> dict[str, Any]:
    """Look for a newer Studio: the release GitHub calls Latest, or with *betas* the newest of all."""
    req = urllib.request.Request(ALL if betas else API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": f"reachy-mini-local-studio/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
        if betas:
            data = max((d for d in data if not d.get("draft")), key=lambda d: _parse(str(d["tag_name"])), default={})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": True, "available": False, "current": __version__, "note": "no releases yet"}
        return {"ok": False, "error": f"GitHub answered HTTP {e.code}"}
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return {"ok": False, "error": f"Could not reach GitHub: {e}"}
    tag = str(data.get("tag_name") or "")
    return {"ok": True, "current": __version__, "latest": tag.lstrip("vV"),
            "available": bool(tag) and is_newer(tag),
            "beta": bool(data.get("prerelease")), "url": data.get("html_url")}
