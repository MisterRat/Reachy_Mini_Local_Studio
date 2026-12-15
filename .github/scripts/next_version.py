"""Which version this build is, and whether it is released.

* A pushed tag ``vX.Y.Z``: that version, released.
* A push to main (a merged pull request): the version in ``reachy_studio/__init__.py`` if it
  has no release yet, otherwise one more than the newest release's last number. Released.
* Anything else (a pull request, a manual run): the source's version, not released.

Prints ``version=…`` and ``release=true|false`` for ``$GITHUB_OUTPUT``.
"""

from __future__ import annotations

import os
import re
import runpy
import subprocess

SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse(v: str) -> tuple[int, int, int] | None:
    m = SEMVER.match(v.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def main() -> None:
    ref = os.environ.get("GITHUB_REF", "")
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    source = runpy.run_path("reachy_studio/__init__.py")["__version__"]
    if ref.startswith("refs/tags/v"):
        print(f"version={ref.removeprefix('refs/tags/v')}\nrelease=true")
        return
    if not (event == "push" and ref == "refs/heads/main"):
        print(f"version={source}\nrelease=false")
        return
    tags = subprocess.run(["git", "tag", "--list", "v*"], capture_output=True, text=True, check=True).stdout
    released = sorted(v for v in (parse(t) for t in tags.split()) if v)
    want = parse(source)
    if want is None:
        raise SystemExit(f"reachy_studio/__init__.py has no X.Y.Z version: {source!r}")
    if want not in released and (not released or want > released[-1]):
        version = want
    else:
        major, minor, patch = released[-1]
        version = (major, minor, patch + 1)
    print("version={}.{}.{}\nrelease=true".format(*version))


if __name__ == "__main__":
    main()
