"""生成 LearnEasy 跨平台应用图标（PNG / Windows ICO / macOS ICNS），供 PyInstaller 与 Capacitor 构建使用。"""

from __future__ import annotations

import platform
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(__file__).resolve().parent / "assets"


def draw_icon_png(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角渐变背景（#4f46e5 -> #0ea5e9）
    pad = int(size * 0.06)
    rad = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, size - pad, size - pad], radius=rad, fill=255)

    grad = Image.new("RGBA", (size, size))
    gdraw = ImageDraw.Draw(grad)
    c1 = (79, 70, 229)
    c2 = (14, 165, 233)
    for y in range(size):
        t = y / max(1, size - 1)
        rgb = tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3)) + (255,)
        gdraw.line([(0, y), (size, y)], fill=rgb)

    img.paste(grad, (0, 0), mask)

    # 绘制书本轮廓与简洁 LE 标识
    draw = ImageDraw.Draw(img)
    cx, cy = size // 2, size // 2
    bw = int(size * 0.56)
    bh = int(size * 0.42)
    left = cx - bw // 2
    top = cy - bh // 2 + int(size * 0.05)
    # 左右书页
    draw.rounded_rectangle([left, top, cx - 10, top + bh], radius=int(size * 0.04), fill=(255, 255, 255, 235))
    draw.rounded_rectangle([cx + 10, top, left + bw, top + bh], radius=int(size * 0.04), fill=(255, 255, 255, 220))
    # 书页横线
    line_color = (99, 102, 241, 180)
    lw = max(4, size // 96)
    for idx in range(3):
        ly = top + int(bh * (0.28 + idx * 0.22))
        draw.line([(left + int(bw * 0.08), ly), (cx - int(bw * 0.08), ly)], fill=line_color, width=lw)
        draw.line([(cx + int(bw * 0.08), ly), (left + bw - int(bw * 0.08), ly)], fill=line_color, width=lw)

    # 顶部智慧星光圆章
    sr = int(size * 0.13)
    sy = top - int(sr * 0.35)
    draw.ellipse([cx - sr, sy - sr, cx + sr, sy + sr], fill=(250, 204, 21, 255), outline=(255, 255, 255, 255), width=max(4, size // 64))
    # 居中写 LE
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", int(size * 0.11))
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "LE", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw / 2, sy - th / 2 - bbox[1] * 0.4), "LE", fill=(30, 27, 75, 255), font=font)
    return img


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    png_path = OUT_DIR / "icon.png"
    ico_path = OUT_DIR / "icon.ico"
    icns_path = OUT_DIR / "icon.icns"

    base = draw_icon_png(1024)
    base.save(png_path, format="PNG")
    # iOS AppIcon 不允许透明通道，平铺主题色背景输出不透明 RGB PNG
    ios_bg = Image.new("RGB", base.size, (79, 70, 229))
    ios_bg.paste(base, mask=base.split()[3])
    ios_bg.save(OUT_DIR / "icon-ios.png", format="PNG")
    base.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

    if platform.system().lower() == "darwin" and shutil.which("iconutil"):
        iconset = OUT_DIR / "icon.iconset"
        iconset.mkdir(exist_ok=True)
        for sz in (16, 32, 64, 128, 256, 512):
            base.resize((sz, sz), Image.Resampling.LANCZOS).save(iconset / f"icon_{sz}x{sz}.png")
            base.resize((sz * 2, sz * 2), Image.Resampling.LANCZOS).save(iconset / f"icon_{sz}x{sz}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
        shutil.rmtree(iconset, ignore_errors=True)
    print(f"Generated desktop icons in {OUT_DIR}")


if __name__ == "__main__":
    main()
