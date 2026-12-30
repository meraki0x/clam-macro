"""Dev-only: builds Clam Macro's UI images from art/logo_source.png (needs Pillow).

Run once before PyInstaller:  python make_assets.py
Outputs to assets/: logo, toggle_0..8 (slide frames), knob, card corners (each @1x/@2x), clam.ico
"""
import os
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")
ACCENT, OFF, PANEL, LINE = "#38c8ff", "#183352", "#0b1b31", (243, 236, 230)
SS = 4  # supersample factor for anti-aliased shapes


def logo_mask():
    """Line art -> crisp alpha mask, upscaled 8x (source is only 90px)."""
    src = Image.open(os.path.join(HERE, "art", "logo_source.png")).convert("RGBA")
    # opaque AND dark = line; works for transparent or white-background sources
    dark = src.convert("L").point(lambda v: 255 - v)
    alpha = Image.composite(dark, Image.new("L", src.size, 0), src.getchannel("A"))
    alpha = alpha.crop(alpha.point(lambda v: 255 if v > 40 else 0).getbbox())
    side = max(alpha.size)
    sq = Image.new("L", (side, side), 0)
    sq.paste(alpha, ((side - alpha.width) // 2, (side - alpha.height) // 2))
    big = sq.resize((side * 8, side * 8), Image.BICUBIC).filter(ImageFilter.GaussianBlur(2))
    return big.point(lambda v: 255 if v > 60 else 0)           # re-threshold = sharp edges


def tinted(mask, size, rgb):
    a = mask.resize((size, size), Image.LANCZOS)
    img = Image.new("RGBA", (size, size), rgb + (0,))
    img.putalpha(a)
    return img


ICON_SIZES = [16, 20, 24, 32, 48, 64, 128, 256]
GRAD_A, GRAD_B = (72, 226, 255), (36, 84, 230)  # sea cyan -> deep blue, top-left to bottom-right


def icon_frame(mask, size):
    """One icon size, drawn at that size (sharper than shrinking the 256 px one)."""
    S = size * SS
    h = Image.linear_gradient("L").rotate(90).resize((S, S))
    v = Image.linear_gradient("L").resize((S, S))
    diag = Image.blend(h, v, 0.5)                     # diagonal 0..255
    tile = Image.composite(Image.new("RGBA", (S, S), GRAD_B + (255,)),
                           Image.new("RGBA", (S, S), GRAD_A + (255,)), diag)
    shape = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.23), fill=255)
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    im.paste(tile, mask=shape)

    side = int(S * (0.80 if size <= 24 else 0.74))
    # thickening strokes at small sizes was tried: it turns the art into a blob, so just brighten
    m = mask.resize((side, side), Image.LANCZOS).point(lambda p: min(255, p * 2))
    off = ((S - side) // 2, (S - side) // 2)
    if size >= 48:  # soft shadow gives depth where there's room for it
        sh = Image.new("L", (S, S), 0)
        sh.paste(m, (off[0], off[1] + S // 40))
        sh = sh.filter(ImageFilter.GaussianBlur(S / 60)).point(lambda p: p * 0.45)
        im.alpha_composite(Image.merge("RGBA", (*[Image.new("L", (S, S), 20)] * 3, sh)))
    art = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    art.putalpha(m)
    im.alpha_composite(art, off)
    return im.resize((size, size), Image.LANCZOS)


def save_icon(mask, path):
    frames = [icon_frame(mask, s) for s in ICON_SIZES]
    frames[-1].save(path, sizes=[(s, s) for s in ICON_SIZES], append_images=frames[:-1])
    return frames


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    m = logo_mask()
    for f in os.listdir(OUT):  # drop images from older versions so they aren't bundled
        if f.endswith(".png") and not f.startswith(("stat_font", "slot_digits")):  # from real screenshots: keep
            os.remove(os.path.join(OUT, f))
    for k in (1, 2):
        icon_frame(m, 56 * k).save(os.path.join(OUT, f"logo@{k}x.png"))
    save_icon(m, os.path.join(OUT, "clam.ico"))
    print("assets written to", OUT)
