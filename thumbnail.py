"""Generate YouTube thumbnails from a clip frame + headline.

Shorts (9:16) get a full-bleed VERTICAL 1080x1920 cover with a bold bottom
headline; wide videos get a 1280x720 cover with a left headline.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
INDIC_FONTS = [
    "/usr/share/fonts/truetype/noto/NotoSansTelugu-Bold.ttf",
    "/usr/share/fonts/truetype/lohit-telugu/Lohit-Telugu.ttf",
    "C:/Windows/Fonts/Nirmala.ttf",
]
INDIC_LANGS = {"te", "hi", "ta", "kn", "ml", "mr", "bn", "ne"}

# aspect -> output size
SIZES = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1280, 720)}


def _font(size, indic=False):
    paths = INDIC_FONTS + FONT_CANDIDATES if indic else FONT_CANDIDATES
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def short_headline(text, limit=46):
    """Thumbnails need a punchy short line, not a full SEO title."""
    text = " ".join((text or "").split()).strip(" -|·")
    if len(text) <= limit:
        return text or "Watch this"
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or text[:limit]) + "…"


def _mostly_latin(text):
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return False
    return sum(1 for c in letters if ord(c) < 0x250) / len(letters) > 0.6


def best_lines(hook=None, quote=None, title=None, en_segments=None, lang="en"):
    """Auto-pick the best thumbnail lines: a native headline + an English line.

    The hook is the punchiest line, so it wins; otherwise the title. For Indic
    languages we add a short English line (from the quote or the translation)."""
    lang = (lang or "en").lower()
    headline = short_headline(hook or title or "Watch this", 40)
    subline = None
    if lang in INDIC_LANGS:
        cand = None
        if quote and _mostly_latin(quote):
            cand = quote.replace("…", ".").split(".")[0].strip()
        if not cand and en_segments:
            segs = [s.get("text", "").strip() for s in en_segments if s.get("text")]
            segs = [s for s in segs if 4 <= len(s) <= 44 and _mostly_latin(s)]
            if segs:
                cand = min(segs, key=len)        # shortest = punchiest
        if cand:
            subline = short_headline(cand, 44)
    return headline, subline


def _wrap(draw, text, font, max_width, max_lines=3):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
            if len(lines) == max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines or [text[:20]]


def _cover(img, W, H):
    scale = max(W / img.width, H / img.height)
    img = img.resize((max(W, int(img.width * scale)), max(H, int(img.height * scale))),
                     Image.LANCZOS)
    left = (img.width - W) // 2
    top = int((img.height - H) * 0.30)  # bias upward: faces sit above center
    return img.crop((left, top, left + W, top + H))


def make_youtube_thumbnail(frame_path, out_path, headline, subline=None,
                           lang="en", aspect="9:16", size=None):
    """Vertical Shorts cover (default) or 16:9 / 1:1 cover, with bold headline."""
    W, H = size or SIZES.get(aspect, (1080, 1920))
    vertical = H >= W
    try:
        img = Image.open(frame_path).convert("RGB")
    except Exception:
        img = Image.new("RGB", (W, H), (16, 20, 30))
    img = _cover(img, W, H)
    # make it pop
    img = ImageEnhance.Color(img).enhance(1.15)
    img = ImageEnhance.Contrast(img).enhance(1.07)
    img = ImageEnhance.Sharpness(img).enhance(1.1)

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    if vertical:
        # bottom scrim so the headline reads over any frame
        start = int(H * 0.52)
        for y in range(start, H):
            t = (y - start) / (H - start)
            od.line([(0, y), (W, y)], fill=(6, 9, 15, int(225 * t ** 1.3)))
        # light top scrim for a small kicker
        for y in range(0, int(H * 0.16)):
            od.line([(0, y), (W, y)], fill=(6, 9, 15, int(120 * (1 - y / (H * 0.16)))))
    else:
        for x in range(W):
            alpha = int(210 * max(0.0, 1.0 - x / (W * 0.75)))
            od.line([(x, 0), (x, H)], fill=(6, 9, 15, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    d = ImageDraw.Draw(img)

    indic = (lang or "").lower() in INDIC_LANGS
    headline = short_headline(headline)
    if vertical:
        fs = int(W * (0.072 if indic else 0.080))
        max_w = int(W * 0.84)
        x = int(W * 0.075)
    else:
        fs = int(H * (0.085 if indic else 0.095))
        max_w = int(W * 0.55)
        x = int(W * 0.065)
    font = _font(fs, indic)
    # English line always uses a bold Latin font (one consistent style), gold accent
    small = _font(max(30, int(fs * 0.50)), False)
    stroke = max(4, fs // 14)
    lines = _wrap(d, headline, font, max_w, 3)
    line_h = int(fs * 1.22)
    block_h = line_h * len(lines)
    sub_h = int(fs * 0.80) if subline else 0
    if vertical:
        y = H - int(H * 0.075) - block_h - sub_h
    else:
        y = int(H * 0.20)

    tops, bottoms = [], []
    for ln in lines:
        bbox = d.textbbox((x, y), ln, font=font, stroke_width=stroke)
        tops.append(bbox[1]); bottoms.append(bbox[3])
        d.text((x, y), ln, font=font, fill=(255, 255, 255),
               stroke_width=stroke, stroke_fill=(0, 0, 0))
        y += line_h
    # red accent bar aligned to the real glyph extents
    if tops:
        bar_w = max(8, int(W * 0.011))
        d.rectangle([x - bar_w - int(W * 0.022), min(tops) - 4,
                     x - int(W * 0.022), max(bottoms) + 4], fill=(229, 57, 53))
    if subline:
        sub_lines = _wrap(d, short_headline(subline, 44), small, max_w, 2)
        sy = y + int(fs * 0.22)
        for sl in sub_lines:
            d.text((x, sy), sl, font=small, fill=(255, 215, 0),
                   stroke_width=max(3, stroke // 2), stroke_fill=(0, 0, 0))
            sy += int(fs * 0.58)

    out_path = Path(out_path)
    img.save(out_path, "JPEG", quality=92)
    return str(out_path)
