"""Studio's colours stay readable: 4.5:1 for text, 3:1 for the outline of boxes and switches (WCAG 2)."""

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).parent.parent / "web" / "src" / "app.css").read_text(encoding="utf-8")


def _themes() -> dict[str, dict[str, str]]:
    blocks = {"light": CSS.split(":root {", 1)[1], "dark": CSS.split(":root[data-theme=dark] {", 1)[1],
              "dark by the computer": CSS.split(":root:not([data-theme=light]) {", 1)[1]}
    return {name: dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6})", b.split("}", 1)[0])) for name, b in blocks.items()}


def _rgb(colour: str) -> list[float]:
    return [int(colour[i:i + 2], 16) for i in (1, 3, 5)]


def _mix(colour: str, on: str, share: float) -> str:
    pairs = zip(_rgb(colour), _rgb(on), strict=True)
    return "#" + "".join(f"{round(a * share + b * (1 - share)):02x}" for a, b in pairs)


def _contrast(a: str, b: str) -> float:
    def light(colour: str) -> float:
        parts = [c / 255 for c in _rgb(colour)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", ["light", "dark", "dark by the computer"])
def test_colours_are_readable(theme):
    c = _themes()[theme]
    text = [("accent-text", c["accent"]), *((name, c["accent-soft"]) for name in ("text", "muted", "accent"))]
    for name in ("text", "muted", "accent", "ok", "warn", "err"):
        text += [(name, c["panel"]), (name, c["bg"])]
    text += [(n, _mix(c[n], c["panel"], 0.10)) for n in ("ok", "warn", "err")]  # the status pills
    low = [f"{n} on {b}: {_contrast(c[n], b):.2f}" for n, b in text if _contrast(c[n], b) < 4.5]
    low += [f"edge on {b}: {_contrast(c['edge'], b):.2f}" for b in (c["panel"], c["bg"]) if _contrast(c["edge"], b) < 3]
    # The knob of a switch, off (white) and on.
    low += [f"knob: {_contrast('#ffffff', c['edge']):.2f}"] if _contrast("#ffffff", c["edge"]) < 3 else []
    assert not low, "; ".join(low)
