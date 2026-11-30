"""
Draws the HexQuest app icon: a gold-rimmed hexagon holding a little map of seven hex tiles (the six player
colours around a golden centre). Writes Assets/Icon/hexquest_icon.png (1024 px, transparent corners), which
Unity uses for the game's .exe, window and taskbar (see Assets/Editor/BuildStandalone.cs), and
Assets/Icon/hexquest_icon_256.png for documentation.

    backend/.venv/Scripts/python tools/make_icon.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "Assets" / "Icon"
SIZE, SS = 1024, 4
PLAYERS = ["#1F6BFF", "#FF2E2E", "#FFC400", "#16C24F", "#B03CFF", "#00D2D2"]


def rgb(h, a=255):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def hexagon(cx, cy, r, rot=90.0):
    """Pointy-top hexagon (rot=90) as a point list."""
    return [(cx + r * math.cos(math.radians(rot + 60 * k)), cy + r * math.sin(math.radians(rot + 60 * k)))
            for k in range(6)]


def vertical_gradient(size, top, bottom):
    g = Image.new("RGBA", (1, 256))
    for y in range(256):
        t = y / 255.0
        g.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(4)))
    return g.resize(size, Image.BILINEAR)


def masked(layer, mask):
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.paste(layer, (0, 0), mask)
    return out


def poly_mask(size, pts):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    return m


def tile(canvas, cx, cy, r, colour):
    """One bevelled hex tile: darker rim, coloured face, light top-left glint."""
    size = canvas.size
    base = rgb(colour)
    dark = tuple(int(c * 0.55) for c in base[:3]) + (255,)
    light = tuple(min(255, int(c + (255 - c) * 0.45)) for c in base[:3]) + (255,)
    canvas.alpha_composite(masked(Image.new("RGBA", size, dark), poly_mask(size, hexagon(cx, cy, r))))
    face = vertical_gradient(size, light, base)
    canvas.alpha_composite(masked(face, poly_mask(size, hexagon(cx, cy - r * 0.04, r * 0.84))))
    glint = Image.new("RGBA", size, (255, 255, 255, 0))
    d = ImageDraw.Draw(glint)
    d.polygon(hexagon(cx - r * 0.18, cy - r * 0.30, r * 0.30), fill=(255, 255, 255, 70))
    canvas.alpha_composite(glint.filter(ImageFilter.GaussianBlur(r * 0.12)))


def main():
    S = SIZE * SS
    c = S / 2
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    size = img.size

    # soft drop shadow
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon(hexagon(c, c + S * 0.025, S * 0.47), fill=(0, 0, 0, 150))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(S * 0.02)))

    # gold rim (outer) with a highlight-to-amber gradient, then a dark inner line
    gold = vertical_gradient(size, rgb("#FFE9A3"), rgb("#B9781C"))
    img.alpha_composite(masked(gold, poly_mask(size, hexagon(c, c, S * 0.47))))
    img.alpha_composite(masked(Image.new("RGBA", size, rgb("#5A3608")), poly_mask(size, hexagon(c, c, S * 0.425))))

    # night-blue field
    field = vertical_gradient(size, rgb("#24345E"), rgb("#0B1022"))
    img.alpha_composite(masked(field, poly_mask(size, hexagon(c, c, S * 0.41))))

    # a faint glow behind the map
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([c - S * 0.25, c - S * 0.25, c + S * 0.25, c + S * 0.25], fill=(255, 210, 120, 70))
    img.alpha_composite(masked(glow.filter(ImageFilter.GaussianBlur(S * 0.06)), poly_mask(size, hexagon(c, c, S * 0.41))))

    # seven tiles: a flat-packed pointy-top cluster (centre + 6 neighbours)
    r = S * 0.112
    step = r * math.sqrt(3) * 1.04
    tile(img, c, c, r, "#F5C451")
    for k in range(6):
        a = math.radians(30 + 60 * k)
        tile(img, c + step * math.cos(a), c + step * math.sin(a), r, PLAYERS[k])

    # a small banner on the golden centre tile (the hero's flag)
    flag = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(flag)
    px, py = c - r * 0.18, c - r * 0.48
    d.rectangle([px, py, px + r * 0.07, py + r * 0.95], fill=rgb("#3B2410"))
    d.polygon([(px + r * 0.07, py), (px + r * 0.55, py + r * 0.17), (px + r * 0.07, py + r * 0.36)],
              fill=rgb("#FFF4D6"))
    img.alpha_composite(flag)

    icon = img.resize((SIZE, SIZE), Image.LANCZOS)
    OUT.mkdir(parents=True, exist_ok=True)
    icon.save(OUT / "hexquest_icon.png")
    icon.resize((256, 256), Image.LANCZOS).save(OUT / "hexquest_icon_256.png")
    print("wrote", OUT / "hexquest_icon.png")


if __name__ == "__main__":
    main()
