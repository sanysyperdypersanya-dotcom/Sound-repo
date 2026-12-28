"""Малює packaging/sound2mp3.ico у стилі favicon.svg (потрібен Pillow, лише для збірки)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
MASTER = 1024
BG = "#0F172A"
GREEN = "#22C55E"
DARK = "#0F172A"


def render() -> Image.Image:
    scale = MASTER / 32  # координати як у favicon.svg (viewBox 0 0 32 32)
    img = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def rrect(x: float, y: float, w: float, h: float, r: float, fill: str) -> None:
        draw.rounded_rectangle(
            [round(x * scale), round(y * scale), round((x + w) * scale) - 1, round((y + h) * scale) - 1],
            radius=round(r * scale),
            fill=fill,
        )

    rrect(0, 0, 32, 32, 8, BG)
    rrect(3, 3, 26, 26, 7, GREEN)
    for x, y, w, h in ((8, 13, 3, 6), (12.5, 9, 3, 14), (17, 6, 3, 20), (21.5, 11, 3, 10)):
        rrect(x, y, w, h, 1.5, DARK)
    return img


def main() -> None:
    master = render()
    sizes = [256, 128, 64, 48, 32, 24, 16]
    frames = [master.resize((s, s), Image.LANCZOS) for s in sizes]
    out = HERE / "sound2mp3.ico"
    frames[0].save(out, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[1:])
    png = HERE / "sound2mp3-256.png"
    frames[0].save(png)
    print("saved", out, out.stat().st_size, "bytes; preview", png)


if __name__ == "__main__":
    main()
