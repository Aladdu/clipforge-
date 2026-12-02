"""Pick the best moments WITHOUT any API key.

Scores candidate windows using:
  * audio energy + dynamics (loud, lively sections)
  * speech density (people talk fast when they're excited)
  * hook words / questions / laughter in the transcript
  * clean sentence boundaries (clips that start & end on complete thoughts)

Then greedily picks the top non-overlapping windows.
"""
import math
import re
import subprocess

import numpy as np

from utils import log

# Words that often signal a "hook". Edit this list to match your niche!
HOOK_WORDS = {
    "secret", "secrets", "mistake", "mistakes", "never", "always", "stop",
    "warning", "truth", "crazy", "insane", "unbelievable", "shocking",
    "money", "free", "rich", "million", "billion", "best", "worst",
    "why", "how", "imagine", "listen", "remember", "problem", "solution",
    "change", "love", "hate", "win", "fail", "failed", "failure", "success",
    "hack", "hacks", "trick", "tips", "nobody", "everybody", "everyone",
    "biggest", "fastest", "easiest", "hardest", "important", "dangerous",
    "actually", "literally", "honestly", "finally", "suddenly", "realize",
    "learned", "lesson", "story", "fight", "argue", "drama", "exposed",
}
LAUGH_RE = re.compile(r"haha|hehe|lol|\(laughs?\)|\[laughs?\]|laughter", re.I)
SENT_END_RE = re.compile(r"[.!?][\"')\]]?$")
BIN = 0.5  # seconds per analysis bin
# Default scoring weights; the learning agent can nudge these per channel.
PRIOR_WEIGHTS = {"energy": 0.30, "density": 0.30, "hooks": 0.15, "structure": 0.25}


def audio_energy(path, sr=16000):
    """Decode audio with ffmpeg and return per-bin RMS energy (BIN-second bins)."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn",
         "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(1, dtype=np.float32)
    x = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    hop = int(BIN * sr)
    n = max(1, len(x) // hop)
    sq = x[: n * hop].reshape(n, hop)
    return np.sqrt((sq * sq).mean(axis=1) + 1e-12)


def _prefix(a):
    return np.concatenate([[0.0], np.cumsum(a, dtype=np.float64)])


def _win_sum(prefix, t0, t1, nbins):
    i0 = max(0, min(nbins, int(t0 / BIN)))
    i1 = max(i0, min(nbins, int(t1 / BIN)))
    return float(prefix[i1] - prefix[i0])


def _sigmoid(z):
    return 1.0 / (1.0 + math.exp(-max(-8.0, min(8.0, z))))


def find_clips(words, energy, duration, num=3, target=30.0, min_len=15.0, max_len=60.0,
               weights=None):
    """Return [{start,end,score,reasons,text,components}] sorted best-first.

    num <= 0 means AUTO: keep every good non-overlapping moment (score >= 55),
    up to roughly one clip per 45s of source video (max 12).
    weights: optional learned 4-component weights from the agent (cold start =
    the sensible defaults)."""
    W = dict(PRIOR_WEIGHTS)
    if weights:
        for k in PRIOR_WEIGHTS:
            if k in weights:
                W[k] = weights[k]
        s = sum(W.values()) or 1.0
        W = {k: v / s for k, v in W.items()}
    auto = num is None or num <= 0
    if auto:
        # fewer, better clips: ~1 per minute of source, higher quality bar
        cap = max(1, min(8, int(duration // 60)))
        threshold = 62.0
    else:
        cap, threshold = num, None
    if duration <= max_len:
        # short video: just take the whole thing (still scored for the report)
        return [{
            "start": 0.0, "end": duration, "score": 100.0,
            "reasons": ["video is shorter than the max clip length"],
            "text": " ".join(w["word"] for w in words)[:400],
            "components": {"energy": 0.5, "density": 0.5, "hooks": 0.0,
                           "structure": 1.0, "wps": 0.0, "questions": 0, "laughs": 0},
        }]

    nb = max(1, len(energy))
    e_mean = float(energy.mean())
    e_std = float(energy.std()) + 1e-6

    # per-bin word / hook / laughter / question counts
    wc = np.zeros(nb)
    kw = np.zeros(nb)
    lw = np.zeros(nb)
    qw = np.zeros(nb)
    for w in words:
        b = max(0, min(nb - 1, int(((w["start"] + w["end"]) / 2) / BIN)))
        wc[b] += 1
        clean = re.sub(r"[^a-z']", "", w["word"].lower())
        if clean in HOOK_WORDS:
            kw[b] += 1
        if LAUGH_RE.search(w["word"]):
            lw[b] += 1
        if "?" in w["word"]:
            qw[b] += 1

    p_e, p_wc, p_kw, p_lw, p_qw = map(_prefix, (energy, wc, kw, lw, qw))
    p_e2 = _prefix(energy ** 2)

    # sentence boundaries from punctuation + pauses
    starts, ends = [], []
    for i, w in enumerate(words):
        prev_gap = w["start"] - words[i - 1]["end"] if i else 999
        prev_sent = bool(SENT_END_RE.search(words[i - 1]["word"])) if i else True
        if i == 0 or prev_gap > 0.4 or prev_sent:
            starts.append(w["start"])
        nxt_gap = words[i + 1]["start"] - w["end"] if i + 1 < len(words) else 999
        if SENT_END_RE.search(w["word"]) or nxt_gap > 0.45 or i == len(words) - 1:
            ends.append(w["end"])
    if not starts:  # no speech at all -> grid of candidate starts
        starts = list(np.arange(0, max(0.0, duration - min_len), max(3.0, target / 3)))
        ends = []

    def score_window(s, e, snapped_start, snapped_end):
        dur = e - s
        if dur < min_len * 0.8:
            return None
        n_b = max(1, int(dur / BIN))
        mean_e = _win_sum(p_e, s, e, nb) / n_b
        var_e = max(0.0, _win_sum(p_e2, s, e, nb) / n_b - mean_e ** 2)
        z_mean = (mean_e - e_mean) / e_std
        z_dyn = (math.sqrt(var_e) - float(np.std(energy))) / e_std
        energy_score = 0.6 * _sigmoid(z_mean) + 0.4 * _sigmoid(z_dyn)

        n_words = _win_sum(p_wc, s, e, nb)
        wps = n_words / dur
        density = math.exp(-((wps - 2.6) / 1.4) ** 2) if words else 0.0

        hooks = _win_sum(p_kw, s, e, nb)
        laughs = _win_sum(p_lw, s, e, nb)
        questions = _win_sum(p_qw, s, e, nb)
        hook_score = min(1.0, hooks / 3.0 + laughs * 0.5 + questions * 0.15)

        structure = (0.5 if snapped_start else 0.0) + (0.5 if snapped_end else 0.0)
        # Language-agnostic weights: energy + speech pace + clean boundaries matter
        # most; English hook words are only a small bonus (works for Telugu/Hindi too).
        # The agent can reweight these from real performance (W = learned or default).
        total = 100 * (W["energy"] * energy_score + W["density"] * density
                       + W["hooks"] * hook_score + W["structure"] * structure)

        # Speech gate: a very low word-rate means music/silence, not a talking highlight.
        speechish = (wps >= 0.8) if words else False
        if words and not speechish:
            total *= 0.35

        reasons = []
        if words and not speechish:
            reasons.append("mostly music/silence - weak highlight")
        if hook_score > 0.35:
            hits = [w["word"] for w in words
                    if s <= w["start"] < e and re.sub(r"[^a-z']", "", w["word"].lower()) in HOOK_WORDS]
            reasons.append("hook words: " + ", ".join(dict.fromkeys(hits))[:60] if hits else "questions/laughter")
        if energy_score > 0.6:
            reasons.append("high audio energy")
        if density > 0.7:
            reasons.append("fast-paced speech")
        if structure == 1.0:
            reasons.append("clean sentence boundaries")
        text = " ".join(w["word"] for w in words if s <= w["start"] < e)
        return {"start": round(s, 2), "end": round(e, 2), "score": round(total, 1),
                "reasons": reasons or ["balanced section"], "text": text[:400],
                "components": {"energy": round(float(energy_score), 3),
                               "density": round(float(density), 3),
                               "hooks": round(float(hook_score), 3),
                               "structure": round(float(structure), 3),
                               "wps": round(float(wps), 2),
                               "questions": float(questions), "laughs": float(laughs)}}

    # build candidates: sentence starts x a few lengths, ends snapped to sentences
    candidates = []
    step = max(3.0, target / 3)
    grid = list(np.arange(0, duration - min_len, step))
    all_starts = sorted(set([round(s, 2) for s in starts] + [round(g, 2) for g in grid]))
    for s in all_starts:
        if s > duration - min_len * 0.8:
            continue
        lo, hi = s + min_len, min(s + max_len, duration)
        if hi - s < min_len * 0.8:
            continue
        snap_ends = [e for e in ends if lo <= e <= hi]
        snap_ends.sort(key=lambda e: abs(e - (s + target)))
        tried = set()
        for e in snap_ends[:3] + [min(s + target, duration)]:
            key = round(e, 1)
            if key in tried:
                continue
            tried.add(key)
            c = score_window(s, e, s in starts or any(abs(s - x) < 0.01 for x in starts),
                             any(abs(e - x) < 0.15 for x in ends))
            if c:
                candidates.append(c)

    candidates.sort(key=lambda c: c["score"], reverse=True)

    # greedy non-max suppression: keep best, skip anything overlapping it
    picked = []
    for c in candidates:
        if threshold is not None and c["score"] < threshold:
            break  # sorted best-first: everything below is weaker
        ok = True
        for p in picked:
            overlap = min(c["end"], p["end"]) - max(c["start"], p["start"])
            if overlap > 0.3 * min(c["end"] - c["start"], p["end"] - p["start"]):
                ok = False
                break
        if ok:
            picked.append(c)
        if len(picked) >= cap:
            break

    if not picked and candidates:  # keep at least the single best moment
        picked = [candidates[0]]
    if not picked:  # extremely short/quiet edge case
        picked = [{"start": 0.0, "end": min(duration, target), "score": 50.0,
                   "reasons": ["fallback"], "text": "",
                   "components": {"energy": 0.0, "density": 0.0, "hooks": 0.0,
                                  "structure": 0.0, "wps": 0.0, "questions": 0, "laughs": 0}}]
    mode = f"auto (cap {cap}, quality bar {threshold:.0f})" if auto else f"top {num}"
    log(f"    scored {len(candidates)} candidate windows, picked {len(picked)} [{mode}]")
    return picked
