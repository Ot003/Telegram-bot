"""Plan the pictures for an episode and find the ones that already exist.

For every scene we want `shots_per_scene` stills. Lookup order per shot:
  1. episodes/<ep>/images/s01_1.png     (made for this exact shot)
  2. assets/locations/<location>.png    (reusable background for that place)
  3. an auto-made title card            (so the episode always renders)

shotlist.json lists every image with a ready-to-use AI prompt, including
the character "look" text from cast.json so faces/outfits stay consistent.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .common import ASSETS, cast_config, location_of, save_json, show_config, slug

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp")
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def font(size: int, bold: bool = True):
    try:
        return ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size)
    except OSError:
        return ImageFont.load_default()


def _find(base: Path) -> Path | None:
    for ext in IMG_EXT:
        if (p := base.with_suffix(ext)).exists():
            return p
    return None


def plan(episode: dict, ep_dir: Path) -> list[dict]:
    show, cast = show_config(), cast_config()
    n = int(show.get("shots_per_scene", 3))
    style = show.get("art_style", "")
    shots = []
    for si, scene in enumerate(episode["scenes"], 1):
        place = location_of(scene["heading"])
        talkers = [l for l in scene["lines"] if l["speaker"] not in ("ACTION", "NARRATOR")]
        present = list(dict.fromkeys(l["speaker"] for l in talkers))
        # Split the scene into n beats; each beat gets the action/dialogue it contains.
        chunk = max(1, -(-len(scene["lines"]) // n))
        beats = [scene["lines"][i : i + chunk] for i in range(0, len(scene["lines"]), chunk)][:n] or [[]]
        for bi, beat in enumerate(beats, 1):
            in_beat = list(dict.fromkeys(l["speaker"] for l in beat if l["speaker"] not in ("ACTION", "NARRATOR"))) or present
            looks = [f"{c.title().replace("'S", "'s")}: {cast[c]['look']}" for c in in_beat if cast.get(c, {}).get("look")]
            action = " ".join(l["text"] for l in beat if l["speaker"] == "ACTION")[:300]
            gist = " ".join(f'{l["speaker"].title().replace("'S", "'s")} says "{l["text"]}"' for l in beat if l["speaker"] != "ACTION")[:300]
            prompt = ". ".join(
                p for p in [
                    style,
                    f"Location: {place.title().replace("'S", "'s")} ({scene['heading'].title().replace("'S", "'s")})",
                    f"Characters in frame: {', '.join(c.title().replace("'S", "'s") for c in in_beat)}" if in_beat else "Establishing shot, no characters",
                    "; ".join(looks),
                    f"Action: {action}" if action else (f"Moment: {gist}" if gist else ""),
                    "No text, no captions, no watermark",
                ] if p
            )
            name = f"s{si:02d}_{bi}"
            found = _find(ep_dir / "images" / name) or _find(ASSETS / "locations" / slug(place))
            shots.append({
                "scene": si, "shot": bi, "file": f"images/{name}.png", "location": place,
                "characters": in_beat, "prompt": prompt, "have": str(found) if found else None,
            })
    save_json(ep_dir / "shotlist.json", shots)
    return shots


def placeholder(text: str, sub: str, out: Path, size=(1920, 1080)) -> Path:
    """A clean gradient card used when no image exists yet."""
    w, h = size
    top, bottom = (38, 28, 60), (190, 110, 60)
    strip = Image.new("RGB", (1, 256))
    for y in range(256):
        t = y / 255
        strip.putpixel((0, y), tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)))
    img = strip.resize(size, Image.BILINEAR)
    d = ImageDraw.Draw(img)
    title_font, sub_font = font(int(h * 0.08)), font(int(h * 0.035), bold=False)
    lines = textwrap.wrap(text, 28) or [text]
    y = h * 0.40 - len(lines) * h * 0.05
    for ln in lines:
        d.text((w / 2, y), ln, font=title_font, fill="white", anchor="mm", stroke_width=3, stroke_fill=(0, 0, 0))
        y += h * 0.1
    if sub:
        d.text((w / 2, y + h * 0.03), sub, font=sub_font, fill=(255, 235, 210), anchor="mm")
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out


def fit_16x9(src: Path, out: Path, size=(1920, 1080)) -> Path:
    """Fit any image to the frame (blurred fill instead of black bars)."""
    w, h = size
    im = Image.open(src).convert("RGB")
    bg = im.copy()
    scale = max(w / bg.width, h / bg.height)
    bg = bg.resize((int(bg.width * scale) + 1, int(bg.height * scale) + 1)).crop((0, 0, w, h)).filter(ImageFilter.GaussianBlur(30))
    scale = min(w / im.width, h / im.height)
    fg = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)
    bg.paste(fg, ((w - fg.width) // 2, (h - fg.height) // 2))
    out.parent.mkdir(parents=True, exist_ok=True)
    bg.save(out)
    return out
