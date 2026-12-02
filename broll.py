"""Free, properly-licensed stock B-roll for mid-clip cutaways.

Source: Wikimedia Commons API (no API key). We only accept Public domain,
CC0 and CC BY (no NC / ND / SA) so monetized YouTube use stays clean, and we
collect attribution for the video description.
"""
import hashlib
import json
import random
import re
import urllib.parse
import urllib.request
from pathlib import Path

from utils import log

UA = {"User-Agent": "ClipForge/1.0 (offline clip editor; educational use)"}
API = "https://commons.wikimedia.org/w/api.php"
# licenses safe for monetized reuse (attribution kept for CC BY)
OK_LIC = re.compile(r"^(public domain|pd|cc0|cc by(?![- ](?:sa|nc|nd))|attribution$)", re.I)
BAD_TITLE = re.compile(r"\b(logo|icon|flag|coat of arms|map of|diagram|chart|seal|stamp|signature)\b", re.I)
FALLBACK_QUERIES = ["podcast microphone", "conversation people", "city street night", "nature landscape"]


def _strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s or "")).strip()


def search_commons(query, limit=6):
    params = {
        "action": "query", "generator": "search",
        "gsrsearch": f"filetype:bitmap {query}", "gsrnamespace": "6",
        "gsrlimit": str(limit * 3), "prop": "imageinfo",
        "iiprop": "url|extmetadata|size", "iiurlwidth": "1280", "format": "json",
    }
    url = API + "?" + urllib.parse.urlencode(params)
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.load(r)
    except Exception as e:
        log(f"    b-roll search failed for '{query}': {e}")
        return []
    out = []
    for p in ((data.get("query") or {}).get("pages") or {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        em = ii.get("extmetadata") or {}
        lic = _strip_html((em.get("LicenseShortName") or {}).get("value"))
        title = p.get("title", "")
        thumb = ii.get("thumburl") or ii.get("url")
        if not thumb or not lic or not OK_LIC.match(lic):
            continue
        if BAD_TITLE.search(title):
            continue
        if (ii.get("thumbwidth") or 0) < 500:
            continue
        out.append({
            "title": title.replace("File:", ""),
            "url": thumb,
            "author": _strip_html((em.get("Artist") or {}).get("value"))[:80] or "Unknown",
            "license": lic,
            "source": ii.get("descriptionurl") or "",
        })
        if len(out) >= limit:
            break
    return out


def _download(item, dest_dir):
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(item["url"].encode()).hexdigest()[:16]
    dest = dest_dir / f"{key}.jpg"
    meta = dest_dir / f"{key}.json"
    if dest.exists() and meta.exists():
        item = json.loads(meta.read_text(encoding="utf-8"))
        item["path"] = str(dest)
        return item
    try:
        req = urllib.request.Request(item["url"], headers=UA)
        with urllib.request.urlopen(req, timeout=40) as r:
            blob = r.read(12 * 1024 * 1024)
        dest.write_bytes(blob)
        from PIL import Image
        with Image.open(dest) as im:
            im.verify()
        item["path"] = str(dest)
        meta.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
        return item
    except Exception as e:
        log(f"    b-roll download failed: {e}")
        dest.unlink(missing_ok=True)
        return None


def fetch_broll(keywords, dest_dir, count=4, title=""):
    """Try clip keywords first, then title words, then generic topics."""
    queries = [k for k in (keywords or []) if len(k) > 2][:4]
    queries += [w for w in re.findall(r"[A-Za-z]{4,}", title or "")][:2]
    queries += FALLBACK_QUERIES
    found, seen = [], set()
    for q in queries:
        if len(found) >= count:
            break
        for item in search_commons(q, limit=count):
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            got = _download(item, dest_dir)
            if got:
                found.append(got)
            if len(found) >= count:
                break
    log(f"    b-roll: {len(found)} licensed image(s) ready")
    return found


def plan_windows(duration, count=None):
    """Cutaway windows on the FINAL clip timeline: skip the hook (first 3s)
    and the ending (last 2s), ~3s each, evenly spread."""
    if duration < 12:
        return []
    if count is None:
        count = min(5, max(1, int(duration // 12)))
    lo, hi = 3.0, duration - 2.0
    span = hi - lo
    if span < 4:
        return []
    win = min(3.0, span / count * 0.6)
    rng = random.Random(42)
    out = []
    for i in range(count):
        center = lo + span * (i + 0.5) / count + rng.uniform(-0.7, 0.7)
        t0 = max(lo, min(hi - win, center - win / 2))
        out.append((round(t0, 2), round(t0 + win, 2)))
    return out


def credits_text(items):
    lines = ["B-roll images (free licenses):"]
    for it in items:
        lines.append(f"• {it['title']} — {it['author']} ({it['license']}) {it['source']}")
    return "\n".join(lines)
