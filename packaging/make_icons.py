"""Draw the app icon (same robot face as the tray icon) as .png, .ico and .icns."""

from pathlib import Path

from PIL import Image, ImageDraw

# Studio's lavender (the --accent colour of the light theme).
LAVENDER = (139, 111, 214, 255)


def draw(size: int = 1024) -> Image.Image:
    s = size / 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((8 * s, 14 * s, 56 * s, 62 * s), fill=LAVENDER)
    d.ellipse((20 * s, 30 * s, 30 * s, 40 * s), fill="white")
    d.ellipse((34 * s, 30 * s, 44 * s, 40 * s), fill="white")
    d.line((22 * s, 16 * s, 16 * s, 2 * s), fill=LAVENDER, width=int(4 * s))
    d.line((42 * s, 16 * s, 48 * s, 2 * s), fill=LAVENDER, width=int(4 * s))
    return img


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "build"
    out.mkdir(exist_ok=True)
    img = draw()
    img.save(out / "icon.png")
    img.save(out / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.save(out / "icon.icns")
    print(f"icons written to {out}")
