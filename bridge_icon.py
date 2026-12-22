# -*- coding: utf-8 -*-
"""PC Bridge 트레이/설치 아이콘 그리기 (Pillow)."""
from PIL import Image, ImageDraw, ImageFont

COLORS = {"idle": (46, 160, 67), "running": (31, 111, 235), "paused": (215, 140, 20), "stopped": (200, 40, 40)}
_font = {}


def make_icon_image(state: str = "idle", size: int = 64):
    s = size / 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2 * s, 2 * s, 62 * s, 62 * s), radius=14 * s, fill=COLORS.get(state, COLORS["idle"]))
    key = int(36 * s)
    if key not in _font:
        try:
            _font[key] = ImageFont.truetype("segoeuib.ttf", key)
        except Exception:
            _font[key] = ImageFont.load_default()
    d.text((32 * s, 30 * s), "G", fill="white", font=_font[key], anchor="mm")
    d.polygon([(14 * s, 52 * s), (24 * s, 47 * s), (24 * s, 57 * s)], fill="white")
    d.polygon([(50 * s, 52 * s), (40 * s, 47 * s), (40 * s, 57 * s)], fill="white")
    if state == "paused":
        d.rectangle((44 * s, 6 * s, 48 * s, 20 * s), fill="white")
        d.rectangle((52 * s, 6 * s, 56 * s, 20 * s), fill="white")
    return img


def save_ico(path):
    big = make_icon_image("idle", 256)
    big.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
