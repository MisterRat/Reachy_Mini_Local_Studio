"""Feelings grouped by name, a random take each time; non-feelings left out (MCP side)."""
from __future__ import annotations

import random

from reachy_studio import expressions

LIBRARY = ["relief1", "relief2", "sad1", "dance1", "dance2", "waiting", "toc-toc-toc", "wake-mini-up",
           "mini-deep-sleep", "yes1", "yes_sad1"]


def test_groups_drop_take_numbers_and_non_feelings():
    assert expressions.group_moves(LIBRARY) == {
        "relief": ["relief1", "relief2"], "sad": ["sad1"], "yes": ["yes1"], "yes_sad": ["yes_sad1"]}


def test_a_random_take_of_the_feeling():
    rng = random.Random(3)
    seen = {expressions.pick_take(LIBRARY, "Relief", rng) for _ in range(40)}
    assert seen == {"relief1", "relief2"}
    assert expressions.pick_take(LIBRARY, "relief2", rng) in {"relief1", "relief2"}
    assert expressions.pick_take(LIBRARY, "dance", rng) is None
    assert expressions.pick_take(LIBRARY, "joy", rng) is None
