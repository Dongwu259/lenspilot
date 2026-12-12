#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen-store-art.py — 生成 Microsoft Store 上架图片（品牌 logo + 9:16 招贴 + 1:1 酷图）

输出到 electron_app/packaging/store-assets/store-art/：
  logo-300.png  logo-150.png  logo-71.png          （1:1 商店徽标）
  poster-720x1080-zh.png / -en.png                  （9:16 招贴画）
  boxart-1080x1080-zh.png / -en.png                 （1:1 酷图）

用法：python packaging/store-assets/gen-store-art.py
"""
import os
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
ICON = os.path.join(ROOT, "assets", "icon.png")
OUT = os.path.join(HERE, "store-art")

BG = (10, 13, 18)
TEXT = (245, 247, 250)
DIM = (152, 162, 179)
BLUE = (59, 130, 246)
PURPLE = (139, 92, 246)

FONT_ZH = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_ZH_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_EN = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_EN_REG = r"C:\Windows\Fonts\segoeui.ttf"


def font(path, size):
    return ImageFont.truetype(path, size)


def center_text(draw, y, text, f, fill, width):
    bb = draw.textbbox((0, 0), text, font=f)
    draw.text(((width - (bb[2] - bb[0])) / 2, y - bb[1]), text, font=f, fill=fill)


def gradient_bg(w, h):
    """竖向深色渐变 + 顶部蓝紫柔光。"""
    im = Image.new("RGB", (w, h), BG)
    top = Image.new("RGB", (1, h))
    px = top.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = (int(10 + 6 * (1 - t)), int(13 + 9 * (1 - t)), int(18 + 14 * (1 - t)))
    im = top.resize((w, h), Image.BILINEAR)
    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w * 0.18, -h * 0.28, w * 0.82, h * 0.34], fill=(38, 52, 120))
    gd.ellipse([w * 0.34, -h * 0.20, w * 0.66, h * 0.24], fill=(78, 52, 140))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(24, w // 10)))
    return Image.blend(im, glow, 0.55)


def paste_logo(canvas, size, center_y):
    icon = Image.open(ICON).convert("RGBA")
    icon = icon.resize((size, size), Image.LANCZOS)
    x = (canvas.width - size) // 2
    y = int(center_y - size / 2)
    canvas.paste(icon, (x, y), icon)


def draw_chips(draw, y, chips, width, f, max_w):
    pad_x, pad_y, gap = 18, 9, 12
    sizes = []
    for c in chips:
        bb = draw.textbbox((0, 0), c, font=f)
        sizes.append((bb[2] - bb[0] + pad_x * 2, bb[3] - bb[1] + pad_y * 2))
    total = sum(s[0] for s in sizes) + gap * (len(chips) - 1)
    x = (width - total) / 2
    for (cw, ch), c in zip(sizes, chips):
        draw.rounded_rectangle([x, y, x + cw, y + ch], radius=ch // 2,
                               outline=(84, 96, 120), width=1)
        bb = draw.textbbox((0, 0), c, font=f)
        draw.text((x + (cw - (bb[2] - bb[0])) / 2 - bb[0],
                   y + (ch - (bb[3] - bb[1])) / 2 - bb[1]), c, font=f, fill=TEXT)
        x += cw + gap


def make_logo(size):
    im = Image.new("RGB", (size, size), (13, 16, 22))
    mark = Image.open(ICON).convert("RGBA")
    inner = int(size * 0.78)
    mark = mark.resize((inner, inner), Image.LANCZOS)
    im.paste(mark, ((size - inner) // 2, (size - inner) // 2), mark)
    im.save(os.path.join(OUT, f"logo-{size}.png"), "PNG")
    print("logo-%d.png" % size)


def make_art(w, h, lang):
    im = gradient_bg(w, h)
    draw = ImageDraw.Draw(im)
    zh = lang == "zh"
    name = "Lenspilot灵摄" if zh else "Lenspilot"
    tag = "AI 摄影师工作流" if zh else "AI Photo Workflow"
    sub = ("选片 · 修图 · 调色 · 交付，一站式完成" if zh
           else "Cull · Retouch · Grade · Deliver in one app")
    chips = (["AI 选片", "一键修图", "批量调色", "客户交付"] if zh
             else ["AI Culling", "One-click Retouch", "Batch Grading", "Client Delivery"])
    footer = ("开源免费 · 模型本地运行 · 照片不出你的电脑" if zh
              else "Open source · Local AI · Your photos never leave your PC")

    f_name = font(FONT_ZH if zh else FONT_EN, int(w * 0.083))
    f_tag = font(FONT_ZH_REG if zh else FONT_EN_REG, int(w * 0.040))
    f_sub = font(FONT_ZH_REG if zh else FONT_EN_REG, int(w * 0.028))
    f_chip = font(FONT_ZH_REG if zh else FONT_EN_REG, int(w * 0.024))
    f_foot = font(FONT_ZH_REG if zh else FONT_EN_REG, int(w * 0.021))

    logo_size = int(w * 0.32)
    paste_logo(im, logo_size, h * (0.20 if h > w else 0.24))
    name_y = int(h * (0.36 if h > w else 0.44))
    center_text(draw, name_y, name, f_name, TEXT, w)
    center_text(draw, name_y + int(h * (0.085 if h > w else 0.10)), tag, f_tag, DIM, w)
    center_text(draw, name_y + int(h * (0.135 if h > w else 0.155)), sub, f_sub, DIM, w)
    draw_chips(draw, name_y + int(h * (0.195 if h > w else 0.22)), chips, w, f_chip, w)

    line_w = int(w * 0.28)
    line = Image.new("RGB", (line_w, 3))
    lp = line.load()
    for x in range(line_w):
        t = x / max(1, line_w - 1)
        color = (int(BLUE[0] + (PURPLE[0] - BLUE[0]) * t),
                 int(BLUE[1] + (PURPLE[1] - BLUE[1]) * t),
                 int(BLUE[2] + (PURPLE[2] - BLUE[2]) * t))
        for yy in range(3):
            lp[x, yy] = color
    im.paste(line, ((w - line_w) // 2, int(h * 0.895)))
    center_text(draw, int(h * 0.925), footer, f_foot, DIM, w)

    name_out = f"poster-{w}x{h}-{lang}.png" if h > w else f"boxart-{w}x{h}-{lang}.png"
    im.save(os.path.join(OUT, name_out), "PNG")
    print(name_out)


def main():
    os.makedirs(OUT, exist_ok=True)
    for s in (300, 150, 71):
        make_logo(s)
    for lang in ("zh", "en"):
        make_art(720, 1080, lang)
        make_art(1080, 1080, lang)


if __name__ == "__main__":
    main()
