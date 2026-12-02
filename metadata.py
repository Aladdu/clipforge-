"""Offline YouTube publishing kit: SEO title, description, keywords, hashtags,
and a copyright/credit note. Drafts only — no guarantee of virality.
"""
import re
from collections import Counter

STOP = {
    "the", "a", "an", "and", "or", "but", "if", "then", "than", "so", "to", "of",
    "in", "on", "for", "with", "is", "are", "was", "were", "be", "been", "being",
    "it", "its", "this", "that", "these", "those", "i", "you", "he", "she", "we",
    "they", "me", "him", "her", "us", "them", "my", "your", "his", "our", "their",
    "what", "when", "where", "who", "why", "how", "do", "does", "did", "not", "no",
    "yes", "can", "could", "will", "would", "should", "just", "very", "really",
    "about", "into", "out", "up", "down", "as", "at", "by", "from", "have", "has",
    "had", "get", "got", "like", "know", "think", "said", "say", "says", "one",
}
LANG_TAGS = {
    "te": ["telugu", "telugu video", "telugu shorts", "telugu podcast"],
    "hi": ["hindi", "hindi video", "hindi shorts", "hindi podcast"],
    "ta": ["tamil", "tamil video", "tamil shorts"],
    "kn": ["kannada", "kannada video", "kannada shorts"],
    "ml": ["malayalam", "malayalam video", "malayalam shorts"],
    "mr": ["marathi", "marathi video", "marathi shorts"],
    "bn": ["bengali", "bengali video", "bengali shorts"],
    "en": ["podcast clips", "shorts", "interview", "motivation"],
}


def _tokens(text):
    return [t.lower() for t in re.findall(r"[\w']+", text or "", flags=re.UNICODE)]


def extract_keywords(text, title="", lang="en", limit=18):
    counts = Counter()
    for t in _tokens(title):
        if len(t) > 2 and t not in STOP:
            counts[t] += 3
    for t in _tokens(text):
        if len(t) > 2 and t not in STOP and not t.isdigit():
            counts[t] += 1
    ranked = [w for w, _ in counts.most_common(limit * 2)]
    # keep a stable, deduped list
    out, seen = [], set()
    for w in ranked:
        if w not in seen:
            seen.add(w)
            out.append(w)
        if len(out) >= limit:
            break
    return out


def _first_sentences(text, max_chars=340):
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return ""
    parts = re.split(r"(?<=[.!?।])\s+", text)
    out = ""
    for p in parts:
        if len(out) + len(p) + 1 > max_chars:
            break
        out = (out + " " + p).strip()
    return out or text[:max_chars].rsplit(" ", 1)[0]


def _clean_title(text, limit=95):
    text = re.sub(r"\s+", " ", (text or "").strip())
    text = re.sub(r"[#]\w+", "", text).strip(" -|·")
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def _script_of(ch):
    o = ord(ch)
    if o < 0x250:
        return "latin"
    for name, lo, hi in (("telugu", 0xC00, 0xC7F), ("devanagari", 0x900, 0x97F),
                         ("tamil", 0xB80, 0xBFF), ("kannada", 0xC80, 0xCFF),
                         ("malayalam", 0xD00, 0xD7F), ("bengali", 0x980, 0x9FF),
                         ("arabic", 0x600, 0x6FF), ("cyrillic", 0x400, 0x4FF),
                         ("cjk", 0x4E00, 0x9FFF)):
        if lo <= o <= hi:
            return name
    return "other"


def _looks_garbled(text):
    """Weak-model transcripts mix many scripts randomly — don't use them as titles."""
    letters = [c for c in (text or "")[:120] if c.isalpha()]
    if len(letters) < 12:
        return False
    scripts = {_script_of(c) for c in letters} - {"other"}
    return len(scripts) >= 3


def make_title(source_title, best_text, hook=None, lang="en"):
    if hook and hook.strip():
        base = hook.strip()
    elif best_text and not _looks_garbled(best_text):
        base = _first_sentences(best_text, 90) or source_title or "Untitled clip"
    else:
        base = source_title or _first_sentences(best_text, 90) or "Untitled clip"
    base = _clean_title(base, 88)
    return base


def make_description(title, source_url, summary, keywords, hashtags,
                     quote=None, lang="en", credit=None):
    summary = _first_sentences(summary, 420) or title
    lines = [title, ""]
    if summary and summary != title:
        lines += [summary, ""]
    if quote and quote.strip():
        lines += [f"“{quote.strip()}”", ""]
    if source_url:
        lines += [f"Original video: {source_url}"]
    if credit:
        lines += [f"Credit: {credit}"]
    lines += [
        "",
        "Copyright & permissions:",
        "All rights belong to the original creator(s). Only upload or reuse footage you own "
        "or have permission to use. Credit the source and obtain any required license; "
        "this note does not replace permission and is not legal advice.",
        "",
        "Keywords: " + ", ".join(keywords[:15]),
        "",
        " ".join(hashtags[:6]),
    ]
    return "\n".join(lines).strip()


def build_kit(source_title, source_url, language, words, clips,
              hook=None, quote=None, aspect="9:16"):
    lang = (language or "en").lower()
    text = " ".join(w.get("word", "") for w in (words or []))
    best_text = (clips[0].get("text") if clips else "") or text
    title = make_title(source_title, best_text, hook, lang)
    kw_text = "" if _looks_garbled(best_text or text) else (best_text or text)
    keywords = extract_keywords(kw_text, source_title, lang, limit=18)
    # add a few language/niche tags, deduped
    for t in LANG_TAGS.get(lang, []):
        if t not in keywords:
            keywords.append(t)
    keywords = keywords[:20]
    hashtags = ["#Shorts" if aspect == "9:16" else "#Video"]
    for k in keywords[:4]:
        tag = "#" + re.sub(r"[^\w]", "", k)
        if len(tag) > 1 and tag not in hashtags:
            hashtags.append(tag)
    hashtags = hashtags[:6]
    description = make_description(title, source_url, kw_text,
                                   keywords, hashtags, quote=quote, lang=lang,
                                   credit=source_title)
    copyright_note = (
        "All rights belong to the original creator(s). Use only content you own or have "
        "permission to reuse; credit the source and obtain any required license."
    )
    return {
        "title": title,
        "description": description,
        "keywords": keywords,
        "tags": ", ".join(keywords),
        "hashtags": hashtags,
        "copyright_note": copyright_note,
        "language": lang,
        "note": "SEO draft — review before publishing. Metadata can help discovery but does not guarantee virality.",
    }


def build_clip_seo(clip, source_title, source_url, language, aspect="9:16"):
    lang = (language or "en").lower()
    text = clip.get("text", "")
    title = make_title(source_title, text, None, lang)
    keywords = extract_keywords("" if _looks_garbled(text) else text,
                                source_title, lang, limit=10)
    hashtags = ["#Shorts" if aspect == "9:16" else "#Video"]
    for k in keywords[:3]:
        tag = "#" + re.sub(r"[^\w]", "", k)
        if len(tag) > 1 and tag not in hashtags:
            hashtags.append(tag)
    summary = "" if _looks_garbled(text) else text
    description = make_description(title, source_url, summary, keywords, hashtags,
                                   lang=lang, credit=source_title)
    return {"title": title, "description": description,
            "tags": ", ".join(keywords), "hashtags": hashtags}
