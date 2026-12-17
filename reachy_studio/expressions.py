"""The robot's recorded feelings, grouped: "relief1" and "relief2" are both "relief".

Same rules as the web UI (web/src/expressions.ts): a feeling is named without its
take number, a random take plays each time, and moves that aren't feelings
(dances, waiting, knocking, waking and sleeping) are left out.
"""

from __future__ import annotations

import random
import re

NOT_FEELINGS = frozenset({"dance", "waiting", "toc-toc-toc", "mini-deep-sleep", "wake-mini-up",
                          "write-tag", "switch-personality"})


def group_key(name: str) -> str:
    """``relief2`` -> ``relief``."""
    return re.sub(r"[_-]?\d+$", "", name.lower())


def group_moves(names: list[str]) -> dict[str, list[str]]:
    """Feelings -> their takes, both sorted; non-feelings left out."""
    groups: dict[str, list[str]] = {}
    for name in sorted(names):
        key = group_key(name)
        if key and key not in NOT_FEELINGS:
            groups.setdefault(key, []).append(name)
    return dict(sorted(groups.items()))


def pick_take(names: list[str], feeling: str, rng: random.Random | None = None) -> str | None:
    """A random take of *feeling* (also accepts one exact take's name), or None."""
    groups = group_moves(names)
    key = group_key(feeling.strip())
    if key in groups:
        return (rng or random).choice(groups[key])
    return None
