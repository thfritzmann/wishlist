"""Regenerate the Wishlist Researcher artwork (app icon, window icon, iOS icon).

Run from the repository root after installing Pillow:

    python assets/make_icons.py

The design is a gradient tile with a magnifying glass whose lens holds a heart:
research plus a wishlist. Sizes are downsampled from one supersampled master so
the small icons stay legible.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ASSETS = Path(__file__).resolve().parent
IOS_ICON = ASSETS.parent / "ios" / "Assets.xcassets" / "AppIcon.appiconset" / "AppIcon-1024.png"

MASTER = 2048
DARK = (21, 96, 188)
LIGHT = (10, 165, 199)
WHITE = (255, 255, 255, 255)
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def _tile(rounded: bool) -> Image.Image:
    gradient = Image.linear_gradient("L").rotate(-45, resample=Image.BICUBIC).resize((MASTER, MASTER), Image.BICUBIC)
    tile = ImageOps.colorize(gradient, black=DARK, white=LIGHT).convert("RGBA")
    if rounded:
        mask = Image.new("L", (MASTER, MASTER), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, MASTER - 1, MASTER - 1], radius=int(MASTER * 0.225), fill=255)
        tile.putalpha(mask)
        highlight = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
        ImageDraw.Draw(highlight).ellipse([-MASTER * 0.35, -MASTER * 0.55, MASTER * 0.75, MASTER * 0.45],
                                          fill=(255, 255, 255, 38))
        highlight = highlight.filter(ImageFilter.GaussianBlur(MASTER * 0.05))
        highlight.putalpha(ImageChops.multiply(highlight.getchannel("A"), mask))
    else:
        highlight = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
        ImageDraw.Draw(highlight).ellipse([-MASTER * 0.35, -MASTER * 0.55, MASTER * 0.75, MASTER * 0.45],
                                          fill=(255, 255, 255, 38))
        highlight = highlight.filter(ImageFilter.GaussianBlur(MASTER * 0.05))
    return Image.alpha_composite(tile, highlight)


def _glyph(tile: Image.Image) -> Image.Image:
    cx, cy = MASTER * 0.455, MASTER * 0.44
    r_out, r_in = MASTER * 0.245, MASTER * 0.165

    layer = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out], fill=WHITE)      # lens ring
    draw.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=(0, 0, 0, 0))  # cut the lens
    hx1, hy1 = cx + r_out * 0.72, cy + r_out * 0.72
    hx2, hy2 = MASTER * 0.795, MASTER * 0.785
    width = MASTER * 0.088
    draw.line([hx1, hy1, hx2, hy2], fill=WHITE, width=int(width))
    for px, py in ((hx1, hy1), (hx2, hy2)):
        draw.ellipse([px - width / 2, py - width / 2, px + width / 2, py + width / 2], fill=WHITE)
    tile = Image.alpha_composite(tile, layer)

    glass = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    ImageDraw.Draw(glass).ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=(255, 255, 255, 52))
    tile = Image.alpha_composite(tile, glass)

    heart = Image.new("RGBA", (MASTER, MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(heart)
    hw = r_in * 0.66
    radius = hw * 0.52
    hcy = cy + hw * 0.02
    for sx in (-1, 1):
        ox, oy = cx + sx * hw * 0.46, hcy - hw * 0.26
        draw.ellipse([ox - radius, oy - radius, ox + radius, oy + radius], fill=WHITE)
    draw.polygon([(cx - hw * 0.90, hcy - hw * 0.02),
                  (cx + hw * 0.90, hcy - hw * 0.02),
                  (cx, hcy + hw * 0.85)], fill=WHITE)
    return Image.alpha_composite(tile, heart)


def main() -> None:
    master = _glyph(_tile(rounded=True)).resize((1024, 1024), Image.LANCZOS)
    master.resize((256, 256), Image.LANCZOS).save(ASSETS / "wishlist-256.png")
    master.resize((48, 48), Image.LANCZOS).save(ASSETS / "wishlist-48.png")
    master.save(ASSETS / "wishlist-1024.png")
    master.resize((256, 256), Image.LANCZOS).save(ASSETS / "wishlist.ico", format="ICO", sizes=ICO_SIZES)

    # iOS icons are full-bleed and opaque; the system applies the rounded mask.
    IOS_ICON.parent.mkdir(parents=True, exist_ok=True)
    _glyph(_tile(rounded=False)).convert("RGB").resize((1024, 1024), Image.LANCZOS).save(IOS_ICON)
    print("Wrote", ASSETS / "wishlist.ico", "and the PNG/AppIcon artwork.")


if __name__ == "__main__":
    main()
