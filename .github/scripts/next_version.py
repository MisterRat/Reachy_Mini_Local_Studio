"""Which version this build is, and whether it is released.

* A pushed tag ``vX.Y.Z``: that version, released.
* A push to main (a merged pull request): a beta of the next version, ``1.1.0-beta.1``, ``1.1.0-beta.2`` …
  (GitHub shows it as a pre-release, never as Latest). Only when ``reachy_studio/__init__.py`` names a
  version that has no release yet and is newer than all of them, that version itself: the way to
  publish a finished version is to raise it there.
* Anything else (a pull request, a manual run): the source's version, not released.

Prints ``version=…``, ``release=true|false`` and ``beta=true|false`` for ``$GITHUB_OUTPUT``.
"""

from __future__ import annotations

import os
import re
import runpy
import subprocess

BETA = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)-beta\.(\d+)$")
SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse(v: str) -> tuple[int, int, int] | None:
    m = SEMVER.match(v.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


#: Betas that went out under other tags: v1.0.1, v1.0.2, v1.0.3 and v1.1.0-beta.1 are titled 1.1.0-beta.1 to beta.4.
ALREADY = {(1, 1, 0): 4}


def next_version(source: str, tags: list[str]) -> str:
    """The version a merge to main gets, from the source's version and the tags there are."""
    want = parse(source)
    if want is None:
        raise SystemExit(f"reachy_studio/__init__.py has no X.Y.Z version: {source!r}")
    released = [v for v in map(parse, tags) if v]
    if not released or want > max(released):
        return "{}.{}.{}".format(*want)
    major, minor, _patch = max(released)
    target = (major, minor + 1, 0)
    betas = [m for m in map(BETA.match, tags) if m]
    done = [int(m[4]) for m in betas if (int(m[1]), int(m[2]), int(m[3])) == target]
    return "{}.{}.{}-beta.{}".format(*target, max([ALREADY.get(target, 0), *done]) + 1)


def main() -> None:
    ref = os.environ.get("GITHUB_REF", "")
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    version, release = runpy.run_path("reachy_studio/__init__.py")["__version__"], False
    if ref.startswith("refs/tags/v"):
        version, release = ref.removeprefix("refs/tags/v"), True
    elif event == "push" and ref == "refs/heads/main":
        tags = subprocess.run(["git", "tag", "--list", "v*"], capture_output=True, text=True, check=True).stdout
        version, release = next_version(version, tags.split()), True
    print(f"version={version}\nrelease={str(release).lower()}\nbeta={str('-' in version).lower()}")


if __name__ == "__main__":
    main()
