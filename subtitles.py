"""Generate .ass subtitle files: short chunks, big bold text, and the word
currently being spoken highlighted in gold (CapCut / TikTok style)."""
import os
import re

GOLD = "&H00D7FF&"   # ASS colors are BGR: this is RGB(255, 215, 0)
WHITE = "&H00FFFFFF&"
SENT_BREAK = re.compile(r"[.!?][\"')\]]?$")


def ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _escape(text):
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def build_chunks(words, max_words=5, max_chars=30, max_gap=0.7, max_dur=2.8):
    """Group words into short caption lines (bounded by word count AND width)."""
    chunks, cur = [], []
    for w in words:
        cur_len = sum(len(x["word"]) + 1 for x in cur)
        if cur and (w["start"] - cur[-1]["end"] > max_gap
                    or w["start"] - cur[0]["start"] > max_dur
                    or cur_len + len(w["word"]) > max_chars):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if len(cur) >= max_words or SENT_BREAK.search(w["word"]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def font_for_lang(lang):
    lang = (lang or "").lower()
    if os.name == "nt":
        # Windows ships Nirmala UI (covers Telugu/Devanagari/Tamil/Kannada/
        # Malayalam/Bengali) and Urdu Typesetting — Noto/Lohit are Linux fonts.
        if lang in ("te", "hi", "mr", "ne", "ta", "kn", "ml", "bn"):
            return "Nirmala UI"
        if lang == "ur":
            return "Urdu Typesetting"
        return "Arial"
    return {
        "te": "Noto Sans Telugu", "hi": "Noto Sans Devanagari",
        "mr": "Noto Sans Devanagari", "ne": "Noto Sans Devanagari",
        "ta": "Lohit Tamil", "kn": "Lohit Kannada", "ml": "Lohit Malayalam",
        "bn": "Lohit Bengali", "ur": "Noto Nastaliq Urdu",
    }.get(lang, "Arial")


EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\uFE0F\u200D]")


def strip_emoji(text):
    """Installed caption fonts have no emoji glyphs — drop them instead of tofu."""
    return re.sub(r"\s{2,}", " ", EMOJI_RE.sub("", text or "")).strip()


def _clean_words(words):
    """Drop pure-punctuation / hallucinated '...' tokens that have no letters."""
    out = []
    for w in words or []:
        tok = (w.get("word") or "").strip()
        if tok and re.search(r"\w", tok, flags=re.UNICODE):
            out.append(w)
    return out


def write_ass(words, path, width=1080, height=1920, upper=True,
              fontsize=None, margin_v=None, time_map=None,
              hook_text=None, duration=None, lang=None, fontname=None,
              en_segments=None):
    """words: [{start,end,word}] in ORIGINAL video time.
    time_map: optional fn(original_t) -> clip time (used when silences were cut).
    hook_text: optional persistent top-left banner (reference-Short style).
    en_segments: optional [{start,end,text}] English translation -> 2nd line.
    """
    words = _clean_words(words)
    hook_text = strip_emoji(hook_text) or None
    if not words and not hook_text:
        return False
    tmap = time_map or (lambda t: t)
    lang = (lang or "").lower()
    indic = lang in ("te", "hi", "mr", "ne", "ta", "kn", "ml", "bn", "ur")
    fontname = fontname or font_for_lang(lang)
    fontsize = fontsize or max(28, int(height * (0.040 if indic else 0.043)))
    margin_v = margin_v if margin_v is not None else (
        int(height * 0.22) if height > width else int(height * 0.07))
    hook_fs = max(30, int(height * 0.034))
    hook_mv = int(height * 0.045)

    # Bilingual: native line on top, English line below it.
    bilingual = bool(en_segments) and lang != "en"
    en_fs = max(24, int(height * 0.030))
    en_margin_v = margin_v
    if bilingual:
        margin_v = margin_v + int(height * 0.052)  # lift the native line up

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{fontname},{fontsize},{WHITE},{WHITE},&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,{max(3, fontsize // 11)},1,2,60,60,{margin_v},1
Style: CapEn,Arial,{en_fs},&H00E8F0FF&,&H00E8F0FF&,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,{max(2, en_fs // 12)},1,2,60,60,{en_margin_v},1
Style: Hook,{fontname},{hook_fs},{WHITE},{WHITE},&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,{max(3, hook_fs // 12)},2,7,{int(width * 0.055)},60,{hook_mv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events = []
    if hook_text and duration:
        events.append(
            f"Dialogue: 1,0:00:00.00,{ass_time(duration)},Hook,,0,0,0,,{_escape(hook_text)}")
    prev_end = 0.0
    max_width = width - 120  # keep clear of the frame edges
    chunks = build_chunks(words, max_words=4 if indic else 5,
                          max_chars=26 if indic else 30)
    for chunk in chunks:
        texts = [_escape(w["word"].upper() if (upper and not indic) else w["word"]) for w in chunk]
        times = [(tmap(w["start"]), tmap(w["end"])) for w in chunk]
        chunk_end = times[-1][1] + 0.12
        # safety net: if a line is still too wide, shrink it to fit
        plain = " ".join(texts)
        est_width = 0.60 * fontsize * len(plain)
        fit = ""
        if est_width > max_width:
            scale = max(50, int(100 * max_width / est_width))
            fit = "{\\fscx%d\\fscy%d}" % (scale, scale)
        for i in range(len(chunk)):
            start = max(prev_end, times[i][0])
            end = times[i + 1][0] if i + 1 < len(chunk) else chunk_end
            end = max(end, start + 0.06)
            prev_end = end
            parts = []
            for j, t in enumerate(texts):
                if j == i:
                    parts.append("{\\c" + GOLD + "}" + t + "{\\c" + WHITE + "}")
                else:
                    parts.append(t)
            events.append(
                f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,,0,0,0,,{fit}{' '.join(parts)}"
            )

    # ---- English second line (sentence-level, synced by timestamp) ----
    if bilingual:
        for seg in en_segments:
            txt = strip_emoji(seg.get("text", ""))
            if not txt:
                continue
            s, e = tmap(seg["start"]), tmap(seg["end"])
            if duration is not None:
                s, e = min(s, duration), min(e, duration)
            if e <= s:
                continue
            # keep the English line to a readable length
            if len(txt) > 90:
                txt = txt[:90].rsplit(" ", 1)[0] + "…"
            events.append(
                f"Dialogue: 0,{ass_time(s)},{ass_time(e)},CapEn,,0,0,0,,{_escape(txt)}")

    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return True


def write_card_ass(quote, path, width=1080, height=1920, duration=3.0, lang=None):
    """A centered closing-quote card (black screen + quote), reference style."""
    quote = strip_emoji(quote)
    fs = max(30, int(height * 0.042))
    margin = int(width * 0.12)
    fontname = font_for_lang(lang)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Quote,{fontname},{fs},{WHITE},{WHITE},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,{margin},{margin},0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,{ass_time(duration)},Quote,,0,0,0,,{{\\fad(300,300)}}{_escape(quote)}
"""
    path.write_text(header, encoding="utf-8")
    return True
