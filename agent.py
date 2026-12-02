"""ClipForge learning agent.

A small, explainable feedback loop that gets smarter with every video:

  * RECORD  — every clip the pipeline makes is logged with its features
              (energy, speech pace, hook words, structure, length, punch,
              B-roll, title/hook, topic keywords).
  * OUTCOME — you feed back real performance (views / retention / likes),
              manually or via a YouTube Studio CSV export.
  * TREND   — when online, it fetches popular recent videos for your niche
              (yt-dlp search, ranked by views) and mines title/hook patterns
              and trending keywords. You can also paste trending titles offline.
  * LEARN   — it correlates each feature with performance and nudges the
              clip-scoring weights, mines hook/title patterns that worked, and
              recommends editing settings (length, punch, B-roll).

Honest by design: it learns ONLY from the data you give it + fetched trends.
It cannot see YouTube's algorithm. With little/no data it keeps the sensible
defaults (cold start), and every adjustment is bounded and explainable.
"""
import json
import math
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

from utils import log

DB_PATH = Path(__file__).parent / "agent_knowledge.db"

# Default scoring weights (same as analyze.py). The agent nudges these.
PRIOR = {"energy": 0.30, "density": 0.30, "hooks": 0.15, "structure": 0.25}
COMPONENTS = ["energy", "density", "hooks", "structure"]

STOP = {
    "the", "a", "an", "and", "or", "but", "if", "then", "to", "of", "in", "on",
    "for", "with", "is", "are", "was", "were", "be", "it", "its", "this", "that",
    "i", "you", "he", "she", "we", "they", "my", "your", "his", "our", "their",
    "what", "when", "where", "who", "why", "how", "do", "does", "did", "not",
    "no", "yes", "can", "could", "will", "would", "should", "just", "very",
    "about", "into", "out", "up", "down", "as", "at", "by", "from", "have",
    "has", "had", "get", "got", "like", "one", "shorts", "short", "video",
    "telugu", "hindi", "podcast", "clips", "clip", "yt", "youtube", "reels",
}
LANG_KW = {"te": "telugu", "hi": "hindi", "ta": "tamil", "kn": "kannada",
           "ml": "malayalam", "mr": "marathi", "bn": "bengali", "en": ""}


# --------------------------------------------------------------------------- #
#  Storage
# --------------------------------------------------------------------------- #
def _conn():
    c = sqlite3.connect(str(DB_PATH))
    c.row_factory = sqlite3.Row
    return c


def init_db():
    c = _conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS clips(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT, clip_name TEXT, created REAL, url TEXT, source_title TEXT,
        lang TEXT, topic TEXT, start REAL, end REAL, duration REAL,
        base_score REAL, hook TEXT, title TEXT,
        features TEXT, settings TEXT);
    CREATE TABLE IF NOT EXISTS outcomes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        clip_id INTEGER, views INTEGER, retention REAL, likes INTEGER,
        comments INTEGER, shares INTEGER, recorded REAL, source TEXT);
    CREATE TABLE IF NOT EXISTS trends(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fetched REAL, region TEXT, lang TEXT, query TEXT,
        title TEXT, channel TEXT, views INTEGER, url TEXT, keywords TEXT);
    CREATE TABLE IF NOT EXISTS weights(
        feature TEXT PRIMARY KEY, weight REAL, prior REAL, corr REAL,
        n INTEGER, updated REAL);
    CREATE TABLE IF NOT EXISTS patterns(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT, value TEXT, lift REAL, count INTEGER, source TEXT, updated REAL,
        UNIQUE(kind, value));
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    c.commit()
    c.close()


def _meta_get(c, key, default=None):
    r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def _meta_set(c, key, value):
    c.execute("INSERT INTO meta(key,value) VALUES(?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


# --------------------------------------------------------------------------- #
#  Record clips + outcomes
# --------------------------------------------------------------------------- #
def record_clip(job_id, clip_name, url, source_title, lang, clip, components,
                settings, hook=None, title=None, topic_keywords=None):
    """Log one rendered clip. Never raises into the pipeline."""
    try:
        init_db()
        c = _conn()
        feats = {k: (float(v) if isinstance(v, (int, float)) else v)
                 for k, v in (components or {}).items()}
        cs, ce = float(clip.get("start", 0) or 0), float(clip.get("end", 0) or 0)
        feats["duration"] = ce - cs
        feats["punch"] = int(bool(settings.get("punch")))
        feats["broll"] = int(bool(settings.get("broll")))
        feats["tighten"] = int(bool(settings.get("tighten")))
        feats["has_hook"] = int(bool(hook))
        feats["title_len"] = len(title or "")
        cur = c.execute(
            "INSERT INTO clips(job_id,clip_name,created,url,source_title,lang,topic,"
            "start,end,duration,base_score,hook,title,features,settings) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(job_id), clip_name, time.time(), str(url), source_title, lang,
             ", ".join(topic_keywords or []), cs, ce,
             feats["duration"], float(clip.get("score") or 0), hook, title,
             json.dumps(feats, ensure_ascii=False), json.dumps(settings, ensure_ascii=False)))
        cid = cur.lastrowid
        c.commit()
        c.close()
        return cid
    except Exception as e:
        log(f"    [agent] record skipped: {e}")
        return None


def record_outcome(clip_id, views=None, retention=None, likes=None,
                   comments=None, shares=None, source="manual"):
    init_db()
    c = _conn()
    c.execute("INSERT INTO outcomes(clip_id,views,retention,likes,comments,shares,"
              "recorded,source) VALUES(?,?,?,?,?,?,?,?)",
              (clip_id, views, retention, likes, comments, shares, time.time(), source))
    c.commit()
    c.close()
    learn()  # re-learn immediately so the next clip benefits
    return True


def find_clip_by_title(title):
    init_db()
    c = _conn()
    r = c.execute("SELECT id FROM clips WHERE title=? ORDER BY created DESC LIMIT 1",
                  (title,)).fetchone()
    c.close()
    return r["id"] if r else None


def import_studio_csv(path):
    """Import a YouTube Studio 'Table data' CSV export. Matches by video title.
    Recognizes Views, Average percentage viewed (%), Likes, Comments, Shares."""
    import csv
    init_db()
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    matched, missed = 0, 0
    for row in rows:
        low = {k.lower().strip(): (v or "").strip() for k, v in row.items()}
        title = low.get("video title") or low.get("title") or low.get("content title")
        if not title:
            continue
        cid = find_clip_by_title(title)
        if not cid:
            missed += 1
            continue

        def num(*keys):
            for k in keys:
                v = low.get(k)
                if v:
                    v = v.replace(",", "").replace("%", "")
                    try:
                        return float(v)
                    except ValueError:
                        pass
            return None
        views = num("views")
        ret = num("average percentage viewed", "average percentage viewed (%)",
                  "average view duration (%)")
        likes = num("likes")
        comments = num("comments")
        shares = num("shares")
        record_outcome(cid, views=views, retention=ret, likes=likes,
                       comments=comments, shares=shares, source="csv")
        matched += 1
    return {"matched": matched, "missed": missed, "rows": len(rows)}


# --------------------------------------------------------------------------- #
#  Trends (online fetch + offline paste)
# --------------------------------------------------------------------------- #
def _tokens(text):
    return [t.lower() for t in re.findall(r"[\w']+", text or "", flags=re.UNICODE)]


def _ngrams(tokens, n):
    return [" ".join(tokens[i:i + n]) for i in range(len(tokens) - n + 1)]


def _title_tokens(text):
    """Tokens from a trend title with #hashtags stripped (they're channel noise)."""
    text = re.sub(r"#\w+", " ", text or "")
    return [t for t in _tokens(text) if len(t) > 2 and t not in STOP]


def fetch_trends(region="IN", lang="te", limit=25, query=None):
    """Fetch popular recent videos for the niche via yt-dlp search, ranked by
    views. This is a real, search-based trending sample (not the exact Trending
    tab). Stores titles + mined keywords. Requires internet."""
    import yt_dlp
    kw = LANG_KW.get(lang, lang or "")
    base_q = query or (f"{kw} podcast shorts".strip() if kw else "podcast shorts")
    q = f"ytsearch{limit}:{base_q}"
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(q, download=False)
    entries = list((info or {}).get("entries") or [])
    rows = []
    for e in entries:
        if not e:
            continue
        title = e.get("title") or ""
        if not title:
            continue
        url = e.get("url") or e.get("id") or ""
        if url and not url.startswith("http"):
            url = "https://youtu.be/" + url
        rows.append({"title": title, "channel": e.get("channel") or e.get("uploader") or "",
                     "views": int(e.get("view_count") or 0), "url": url,
                     "keywords": _title_tokens(title)})
    rows.sort(key=lambda r: r["views"], reverse=True)
    _store_trends(rows, region, lang, base_q)
    learn()
    return {"query": base_q, "count": len(rows), "top": rows[:10]}


def add_trends_manual(titles, region="IN", lang="te", views=None):
    """Offline: paste trending titles you see (one per line / list)."""
    if isinstance(titles, str):
        titles = [t for t in titles.splitlines() if t.strip()]
    rows = []
    for i, t in enumerate(titles):
        v = (views[i] if isinstance(views, (list, tuple)) and i < len(views)
             else (views if isinstance(views, int) else 0))
        rows.append({"title": t.strip(), "channel": "", "views": int(v or 0), "url": "",
                     "keywords": _title_tokens(t)})
    _store_trends(rows, region, lang, "manual")
    learn()
    return {"count": len(rows)}


def _store_trends(rows, region, lang, query):
    init_db()
    c = _conn()
    now = time.time()
    for r in rows:
        c.execute("INSERT INTO trends(fetched,region,lang,query,title,channel,views,url,keywords) "
                  "VALUES(?,?,?,?,?,?,?,?,?)",
                  (now, region, lang, query, r["title"], r["channel"], r["views"],
                   r["url"], json.dumps(r["keywords"], ensure_ascii=False)))
    c.commit()
    c.close()


# --------------------------------------------------------------------------- #
#  Learning
# --------------------------------------------------------------------------- #
def _perf(row):
    """Unified 0..1 success score: retention preferred, else log-views."""
    ret = row["retention"]
    if ret is not None:
        return max(0.0, min(1.0, ret / 100.0 if ret > 1.0 else ret))
    v = row["views"]
    if v is not None and v > 0:
        return max(0.0, min(1.0, math.log10(v + 1) / 6.0))
    return None


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx < 1e-9 or sy < 1e-9:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def _labeled():
    """Latest outcome per clip joined with its features."""
    c = _conn()
    clips = {r["id"]: r for r in c.execute("SELECT * FROM clips")}
    latest = {}
    for r in c.execute("SELECT * FROM outcomes ORDER BY recorded"):
        latest[r["clip_id"]] = r
    c.close()
    out = []
    for cid, o in latest.items():
        if cid not in clips:
            continue
        p = _perf(o)
        if p is None:
            continue
        cl = clips[cid]
        feats = json.loads(cl["features"] or "{}")
        out.append({"id": cid, "perf": p, "features": feats, "lang": cl["lang"],
                    "title": cl["title"] or "", "hook": cl["hook"] or "",
                    "topic": cl["topic"] or "", "settings": json.loads(cl["settings"] or "{}")})
    return out


def learn():
    """Recompute scoring weights + patterns + recommendations from all data."""
    init_db()
    data = _labeled()
    n = len(data)
    now = time.time()
    c = _conn()

    # ---- scoring weights: correlate each component with performance ----
    conf = n / (n + 8.0)  # shrinkage: little data -> stay near priors
    weights, corrs = {}, {}
    for comp in COMPONENTS:
        xs = [d["features"].get(comp, 0.0) for d in data]
        ys = [d["perf"] for d in data]
        r = _pearson(xs, ys) if n >= 3 else 0.0
        corrs[comp] = r
        w = PRIOR[comp] * (1.0 + 0.6 * r * conf)
        weights[comp] = max(0.05, min(0.60, w))
    s = sum(weights.values()) or 1.0
    weights = {k: round(v / s, 4) for k, v in weights.items()}
    for comp in COMPONENTS:
        c.execute("INSERT INTO weights(feature,weight,prior,corr,n,updated) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(feature) DO UPDATE SET weight=excluded.weight,corr=excluded.corr,"
                  "n=excluded.n,updated=excluded.updated",
                  (comp, weights[comp], PRIOR[comp], round(corrs[comp], 3), n, now))

    # ---- hook-word / title patterns that worked (lift vs average) ----
    c.execute("DELETE FROM patterns WHERE source='learned'")
    if n >= 3:
        mean_p = sum(d["perf"] for d in data) / n
        groups = defaultdict(list)
        for d in data:
            toks = set(_tokens(d["hook"] + " " + d["title"]))
            for t in toks:
                if len(t) > 2 and t not in STOP:
                    groups[("hookword", t)].append(d["perf"])
            for ng in _ngrams(_tokens(d["title"]), 2):
                groups[("title_ngram", ng)].append(d["perf"])
        for (kind, val), perfs in groups.items():
            if len(perfs) >= 2:
                lift = sum(perfs) / len(perfs) - mean_p
                if lift > 0.02:
                    c.execute("INSERT INTO patterns(kind,value,lift,count,source,updated) "
                              "VALUES(?,?,?,?,?,?) ON CONFLICT(kind,value) DO UPDATE SET "
                              "lift=excluded.lift,count=excluded.count,updated=excluded.updated",
                              (kind, val, round(lift, 3), len(perfs), "learned", now))

    # ---- trending keywords + n-grams from fetched/pasted trends ----
    c.execute("DELETE FROM patterns WHERE source='trend'")
    tr = list(c.execute("SELECT title, views, keywords FROM trends ORDER BY fetched DESC LIMIT 200"))
    kw_score, ng_score = Counter(), Counter()
    for r in tr:
        weight = 1.0 + math.log10((r["views"] or 0) + 1)
        toks = _title_tokens(r["title"])
        for t in set(toks):
            kw_score[t] += weight
        for ng in _ngrams(toks, 2):
            ng_score[ng] += weight
    for val, sc in kw_score.most_common(40):
        c.execute("INSERT INTO patterns(kind,value,lift,count,source,updated) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(kind,value) DO UPDATE SET lift=excluded.lift,count=excluded.count,"
                  "updated=excluded.updated", ("trend_kw", val, round(sc, 2), 1, "trend", now))
    for val, sc in ng_score.most_common(30):
        c.execute("INSERT INTO patterns(kind,value,lift,count,source,updated) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(kind,value) DO UPDATE SET lift=excluded.lift,count=excluded.count,"
                  "updated=excluded.updated", ("trend_ngram", val, round(sc, 2), 1, "trend", now))

    _meta_set(c, "last_learn", now)
    _meta_set(c, "n_labeled", n)
    c.commit()
    c.close()
    return {"n_labeled": n, "weights": weights, "correlations": corrs}


# --------------------------------------------------------------------------- #
#  What the agent recommends (used by the pipeline)
# --------------------------------------------------------------------------- #
def scoring_weights():
    """Learned 4-component weights, or defaults when cold."""
    init_db()
    c = _conn()
    rows = {r["feature"]: r["weight"] for r in c.execute("SELECT * FROM weights")}
    n = int(_meta_get(c, "n_labeled", "0") or 0)
    c.close()
    if n < 3 or len(rows) < 4:
        return dict(PRIOR)
    return {k: rows.get(k, PRIOR[k]) for k in COMPONENTS}


def trending_keywords(lang=None, limit=12):
    init_db()
    c = _conn()
    rows = c.execute("SELECT value FROM patterns WHERE kind='trend_kw' "
                     "ORDER BY lift DESC LIMIT ?", (limit,)).fetchall()
    c.close()
    return [r["value"] for r in rows]


def suggest_hook(topic_keywords=None, lang="te"):
    """A short hook candidate from learned + trending patterns, or None."""
    init_db()
    c = _conn()
    topic = set(t.lower() for t in (topic_keywords or []))
    # prefer a trending phrase that matches the clip topic
    rows = c.execute("SELECT value,lift FROM patterns WHERE kind='trend_ngram' "
                     "ORDER BY lift DESC LIMIT 60").fetchall()
    best = None
    for r in rows:
        if topic and any(t in r["value"].split() for t in topic):
            best = r["value"]
            break
    if not best:
        hw = c.execute("SELECT value FROM patterns WHERE kind='hookword' "
                       "ORDER BY lift DESC LIMIT 1").fetchone()
        best = hw["value"] if hw else (rows[0]["value"] if rows else None)
    c.close()
    return best


def recommended_settings():
    """Editing recommendations (length band, punch, B-roll) from outcomes."""
    data = _labeled()
    n = len(data)
    rec = {"n": n, "target": None, "punch": None, "broll": None, "confidence": "low"}
    if n < 4:
        return rec
    rec["confidence"] = "medium" if n < 10 else "high"
    # best duration band
    bands = [(15, 25), (25, 35), (35, 45), (45, 60), (60, 90)]
    band_perf = defaultdict(list)
    for d in data:
        dur = d["features"].get("duration", 0)
        for lo, hi in bands:
            if lo <= dur < hi:
                band_perf[(lo, hi)].append(d["perf"])
                break
    if band_perf:
        best = max(band_perf.items(), key=lambda kv: (sum(kv[1]) / len(kv[1]), len(kv[1])))
        if len(best[1]) >= 2:
            rec["target"] = round((best[0][0] + best[0][1]) / 2)
    # punch / broll lift
    for key in ("punch", "broll"):
        on = [d["perf"] for d in data if d["features"].get(key)]
        off = [d["perf"] for d in data if not d["features"].get(key)]
        if len(on) >= 2 and len(off) >= 2:
            rec[key] = (sum(on) / len(on)) > (sum(off) / len(off)) + 0.02
    return rec


def dashboard():
    init_db()
    c = _conn()
    n_clips = c.execute("SELECT COUNT(*) c FROM clips").fetchone()["c"]
    n_out = c.execute("SELECT COUNT(DISTINCT clip_id) c FROM outcomes").fetchone()["c"]
    n_trends = c.execute("SELECT COUNT(*) c FROM trends").fetchone()["c"]
    n_labeled = int(_meta_get(c, "n_labeled", "0") or 0)
    weights = {r["feature"]: {"weight": r["weight"], "corr": r["corr"]}
               for r in c.execute("SELECT * FROM weights")}
    hook_p = [dict(r) for r in c.execute(
        "SELECT value,lift,count FROM patterns WHERE kind='hookword' ORDER BY lift DESC LIMIT 8")]
    title_p = [dict(r) for r in c.execute(
        "SELECT value,lift,count FROM patterns WHERE kind='title_ngram' ORDER BY lift DESC LIMIT 8")]
    trend_kw = [r["value"] for r in c.execute(
        "SELECT value FROM patterns WHERE kind='trend_kw' ORDER BY lift DESC LIMIT 15")]
    trend_ng = [r["value"] for r in c.execute(
        "SELECT value FROM patterns WHERE kind='trend_ngram' ORDER BY lift DESC LIMIT 10")]
    recent_trends = [dict(r) for r in c.execute(
        "SELECT title,channel,views,url,lang FROM trends ORDER BY views DESC LIMIT 8")]
    c.close()
    rec = recommended_settings()

    insights = []
    if n_labeled == 0:
        insights.append("Learning hasn't started yet — add a clip's real views/retention "
                        "(Feedback) or fetch trends. Until then ClipForge uses its sensible defaults.")
    else:
        for comp in COMPONENTS:
            corr = weights.get(comp, {}).get("corr", 0)
            if abs(corr) >= 0.25:
                direction = "helps" if corr > 0 else "hurts"
                insights.append(f"'{comp}' {direction} performance (correlation {corr:+.2f}, "
                                f"n={n_labeled}) — its scoring weight is now "
                                f"{weights[comp]['weight']:.2f}.")
        if rec.get("target"):
            insights.append(f"Best clip length so far: ~{rec['target']}s "
                            f"({rec['confidence']} confidence).")
        if rec.get("punch") is not None:
            insights.append(f"Zoom punches {'help' if rec['punch'] else 'don’t help'} "
                            f"your numbers so far.")
        if rec.get("broll") is not None:
            insights.append(f"B-roll cutaways {'help' if rec['broll'] else 'don’t help'} "
                            f"your numbers so far.")
        if hook_p:
            insights.append("Hook words that worked: " + ", ".join(h["value"] for h in hook_p[:5]) + ".")
    if trend_kw:
        insights.append("Trending keywords right now: " + ", ".join(trend_kw[:8]) + ".")

    return {
        "n_clips": n_clips, "n_outcomes": n_out, "n_trends": n_trends,
        "n_labeled": n_labeled,
        "weights": weights or {k: {"weight": v, "corr": 0} for k, v in PRIOR.items()},
        "hook_patterns": hook_p, "title_patterns": title_p,
        "trending_keywords": trend_kw, "trending_phrases": trend_ng,
        "recent_trends": recent_trends, "recommendations": rec,
        "insights": insights,
        "how_it_learns": ("Learns only from the real stats you feed back + fetched trends. "
                          "It cannot see YouTube's algorithm. With little data it keeps the "
                          "defaults; every change is bounded and shown here."),
    }


# --------------------------------------------------------------------------- #
#  CLI:  python agent.py dashboard | learn | trends | feedback | import-csv
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="ClipForge learning agent")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("dashboard")
    sub.add_parser("learn")
    t = sub.add_parser("trends")
    t.add_argument("--region", default="IN")
    t.add_argument("--lang", default="te")
    t.add_argument("--limit", type=int, default=25)
    t.add_argument("--query", default=None)
    t.add_argument("--paste", default=None, help="offline: trending titles, one per line")
    f = sub.add_parser("feedback")
    f.add_argument("--clip", type=int, required=True)
    f.add_argument("--views", type=int)
    f.add_argument("--retention", type=float, help="avg % viewed (0-100)")
    f.add_argument("--likes", type=int)
    i = sub.add_parser("import-csv")
    i.add_argument("path")
    a = ap.parse_args()
    if a.cmd == "dashboard":
        print(json.dumps(dashboard(), ensure_ascii=False, indent=2))
    elif a.cmd == "learn":
        print(json.dumps(learn(), ensure_ascii=False, indent=2))
    elif a.cmd == "trends":
        if a.paste:
            print(json.dumps(add_trends_manual(a.paste, a.region, a.lang), ensure_ascii=False))
        else:
            print(json.dumps(fetch_trends(a.region, a.lang, a.limit, a.query), ensure_ascii=False, indent=2))
    elif a.cmd == "feedback":
        record_outcome(a.clip, a.views, a.retention, a.likes)
        print("recorded + re-learned")
    elif a.cmd == "import-csv":
        print(json.dumps(import_studio_csv(a.path), ensure_ascii=False))
    else:
        ap.print_help()
