#!/usr/bin/env python3
"""AI显影 图标 v21：排印风（参考 FLUX F）。

近黑底 #0D0D0D + 白色特粗「显影」字标 + 右上一颗安全灯红点。
"""
import numpy as np
from PIL import Image, ImageDraw, ImageFont

CANVAS = 1024
B = 900
MARGIN = (CANVAS - B) // 2
BG = (13, 13, 13)
RED = (200, 40, 50)


def squircle_mask(size, a, n=5.0):
    ys, xs = np.mgrid[0:size, 0:size]
    c = size / 2
    m = (np.abs(xs - c) / a) ** n + (np.abs(ys - c) / a) ** n <= 1.0
    return Image.fromarray((m * 255).astype(np.uint8))


body = Image.new("RGB", (B, B), BG)

# 字标「显影」：Hiragino Sans GB W6（特粗黑体）
font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc",
                          int(B * 0.34), index=2)
d = ImageDraw.Draw(body)
text = "显影"
bbox = d.textbbox((0, 0), text, font=font)
tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
x = (B - tw) // 2 - bbox[0]
y = (B - th) // 2 - bbox[1]
d.text((x, y), text, font=font, fill=(245, 245, 245))

# 右上安全灯红点
dot_cx, dot_cy, dot_r = int(B * 0.78), int(B * 0.20), int(B * 0.062)
d.ellipse([dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
          fill=RED)

# 裁剪 + 边缘微高光
mask = squircle_mask(B, B / 2)
rgba = body.convert("RGBA")
rgba.putalpha(Image.composite(rgba.split()[3], Image.new("L", (B, B), 0), mask))
edge = Image.new("RGBA", (B, B), (0, 0, 0, 0))
ed = ImageDraw.Draw(edge)
ed.rounded_rectangle([0, 0, B - 1, B - 1], radius=int(B * 0.5), outline=(255, 255, 255, 16), width=2)
rgba = Image.alpha_composite(rgba, edge)

canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
canvas.alpha_composite(rgba, (MARGIN, MARGIN))
canvas.save("src/assets/logo.png")

from PIL import Image as I
I.open("src/assets/logo.png").resize((64, 64), I.LANCZOS).save("/tmp/icon_64.png")
print("图标 v21 排印版已生成")
