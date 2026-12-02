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


def _parse(v: str) -> tuple[int, ...]:
    parts = []
    for p in v.lstrip("vV").split("-")[0].split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str = __version__) -> bool:
    return _parse(latest) > _parse(current)


def check(timeout: float = 8.0) -> dict[str, Any]:
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"reachy-mini-local-studio/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": True, "available": False, "current": __version__, "note": "no releases yet"}
        return {"ok": False, "error": f"GitHub answered HTTP {e.code}"}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "error": f"Could not reach GitHub: {e}"}
    tag = str(data.get("tag_name") or "")
    return {"ok": True, "current": __version__, "latest": tag.lstrip("vV"),
            "available": bool(tag) and is_newer(tag), "url": data.get("html_url")}
