#!/usr/bin/env python3
"""Generate AppIcon.icns: a notebook page with a waveform across it.

Follows the macOS icon grid — a rounded-rect app tile inset within the canvas,
rather than a full-bleed square, so it sits correctly next to system apps.
"""
from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
CANVAS = 1024

BG_TOP = (56, 104, 214)
BG_BOTTOM = (32, 62, 150)
PAGE = (252, 252, 250)
RULE = (214, 222, 236)
WAVE = (48, 96, 205)
SPINE = (222, 74, 62)


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def vertical_gradient(size: int, top: tuple, bottom: tuple) -> Image.Image:
    grad = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(size - 1, 1)
        grad.putpixel((0, y), tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return grad.resize((size, size))


def build() -> Image.Image:
    # The tile occupies ~82% of the canvas, matching Apple's icon template.
    tile = round(CANVAS * 0.82)
    radius = round(tile * 0.225)

    icon = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    body = vertical_gradient(tile, BG_TOP, BG_BOTTOM).convert("RGBA")
    body.putalpha(rounded_mask(tile, radius))

    d = ImageDraw.Draw(body)

    # Notebook page, slightly narrower than the tile with a red spine on the left.
    margin_x = round(tile * 0.20)
    margin_y = round(tile * 0.15)
    page = [margin_x, margin_y, tile - margin_x, tile - margin_y]
    d.rounded_rectangle(page, radius=round(tile * 0.045), fill=PAGE)

    spine_w = round(tile * 0.035)
    d.rounded_rectangle(
        [margin_x, margin_y, margin_x + spine_w * 2, tile - margin_y],
        radius=round(tile * 0.045),
        fill=SPINE,
    )
    d.rectangle([margin_x + spine_w, margin_y, margin_x + spine_w * 2, tile - margin_y], fill=SPINE)

    # Ruled lines, with a gap in the middle where the waveform sits.
    text_left = margin_x + round(tile * 0.10)
    text_right = tile - margin_x - round(tile * 0.06)
    line_w = max(2, round(tile * 0.012))
    rows = [0.26, 0.36, 0.63, 0.73]
    for frac in rows:
        y = margin_y + (tile - 2 * margin_y) * frac
        right = text_right if frac not in (0.36, 0.73) else text_left + (text_right - text_left) * 0.62
        d.line([text_left, y, right, y], fill=RULE, width=line_w)

    # Waveform: symmetric bars around the page's midline.
    mid_y = tile / 2
    heights = [0.16, 0.34, 0.62, 0.95, 0.68, 0.42, 0.80, 0.52, 0.26, 0.13]
    span = text_right - text_left
    bar_w = max(3, round(tile * 0.028))
    gap = (span - bar_w * len(heights)) / (len(heights) - 1)
    max_h = (tile - 2 * margin_y) * 0.20
    for i, h in enumerate(heights):
        x = text_left + i * (bar_w + gap)
        # Ease the extremes so the shape reads as speech rather than a bar chart.
        amp = max_h * math.pow(h, 0.85)
        d.rounded_rectangle(
            [x, mid_y - amp, x + bar_w, mid_y + amp],
            radius=bar_w / 2,
            fill=WAVE,
        )

    icon.paste(body, ((CANVAS - tile) // 2, (CANVAS - tile) // 2), body)
    return icon


def main() -> int:
    icon = build()
    iconset = HERE / "AppIcon.iconset"
    iconset.mkdir(exist_ok=True)

    for size in (16, 32, 128, 256, 512):
        icon.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
        icon.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")

    out = HERE / "AppIcon.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True)
    for f in iconset.iterdir():
        f.unlink()
    iconset.rmdir()
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
