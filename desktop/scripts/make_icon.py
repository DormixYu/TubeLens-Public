#!/usr/bin/env python3
"""Generate desktop/build/icon.icns for TubeLens (macOS squircle app icon).

Draws a 4096px master with PIL (supersampled for smooth edges), then emits the
standard iconset and lets `iconutil` pack it into an .icns.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

BUILD_DIR = Path(__file__).resolve().parents[1] / "build"
MASTER = 4096
INK = (29, 29, 31, 255)
INK_SOFT = (29, 29, 31, 46)
ACCENT = (0, 113, 227, 255)
BODY_TOP = (252, 252, 253, 255)
BODY_BOTTOM = (238, 240, 243, 255)


def rounded_mask(size: int, box: tuple[int, int, int, int], radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    return mask


def draw_master() -> Image.Image:
    s = MASTER
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # macOS icon grid: 824pt body inside 1024pt canvas.
    margin = int(s * 100 / 1024)
    body = (margin, margin, s - margin, s - margin)
    radius = int((body[2] - body[0]) * 0.2237)

    # Soft drop shadow under the body.
    shadow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sh_mask = rounded_mask(s, (body[0], body[1] + int(s * 0.018), body[2], body[3] + int(s * 0.018)), radius)
    sh_mask = sh_mask.filter(ImageFilter.GaussianBlur(int(s * 0.022)))
    shadow.putalpha(sh_mask.point(lambda a: int(a * 0.30)))
    img = Image.alpha_composite(img, shadow)

    # Body: light glass plate with a gentle vertical tone shift.
    body_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    grad = Image.new("RGBA", (1, body[3] - body[1]))
    h = body[3] - body[1]
    for y in range(h):
        t = y / max(1, h - 1)
        grad.putpixel((0, y), tuple(int(BODY_TOP[i] + (BODY_BOTTOM[i] - BODY_TOP[i]) * t) for i in range(4)))
    grad = grad.resize((body[2] - body[0], h))
    body_layer.paste(grad, (body[0], body[1]))
    body_layer.putalpha(rounded_mask(s, body, radius))
    img = Image.alpha_composite(img, body_layer)

    # Hairline rim.
    rim = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(body, radius=radius, outline=(0, 0, 0, 26), width=max(2, s // 512))
    img = Image.alpha_composite(img, rim)

    # BrandMark (viewBox 40x40): lens circle, accent dot, play triangle, frame.
    # Scale the 40-unit grid to ~52% of the icon width and center it.
    scale = s * 0.50 / 40.0
    ox = (s - 40 * scale) / 2.0
    oy = (s - 40 * scale) / 2.0

    def P(x: float, y: float) -> tuple[float, float]:
        return (ox + x * scale, oy + y * scale)

    mark = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(mark)

    # Outer frame: rounded rect 1.5..38.5, rx 10, thin soft ink.
    fx0, fy0 = P(1.5, 1.5)
    fx1, fy1 = P(38.5, 38.5)
    d.rounded_rectangle((fx0, fy0, fx1, fy1), radius=10 * scale, outline=INK_SOFT, width=int(1.9 * scale))

    # Lens ring.
    cx, cy, r = 18.0, 20.0, 9.0
    lx0, ly0 = P(cx - r, cy - r)
    lx1, ly1 = P(cx + r, cy + r)
    d.ellipse((lx0, ly0, lx1, ly1), outline=INK, width=int(2.6 * scale))

    # Accent dot.
    dr = 3.6
    dx0, dy0 = P(cx - dr, cy - dr)
    dx1, dy1 = P(cx + dr, cy + dr)
    d.ellipse((dx0, dy0, dx1, dy1), fill=ACCENT)

    # Play triangle.
    d.polygon([P(26, 14.5), P(31.5, 20), P(26, 25.5)], fill=INK)

    # Slight blur on the mark to kill aliasing before compositing.
    mark = mark.resize((s // 2, s // 2), Image.LANCZOS).resize((s, s), Image.LANCZOS)
    img = Image.alpha_composite(img, mark)
    return img


def main() -> int:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    master = draw_master()
    master.save(BUILD_DIR / "icon.png")

    iconset = BUILD_DIR / "icon.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir()
    specs = [
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    ]
    for name, size in specs:
        master.resize((size, size), Image.LANCZOS).save(iconset / name)

    out = BUILD_DIR / "icon.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True)
    shutil.rmtree(iconset)
    print("wrote", out, out.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
