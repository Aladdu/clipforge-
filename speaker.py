"""Active-speaker focus.

Detects faces in the clip, works out WHO is talking from mouth motion synced to
the speech audio, and produces a smooth horizontal crop path that keeps the
active speaker centered — panning when the speaker changes.

It is a best-effort *visual heuristic* (frontal/profile face detection + mouth
movement), not a deep ASD model, so it can occasionally pick the wrong person.
When it isn't confident (no/one face, low detection rate) it returns None and
the renderer falls back to a normal center crop. Fully offline (OpenCV Haar
cascades ship with opencv-python; no model download, no API key).
"""
import subprocess

import cv2
import numpy as np

from utils import log, probe_size

_FRONT = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
_PROF = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
FPS = 4          # analysis frames per second (cheap, enough for speaker turns)
AW = 640         # analysis width


def _frames(source, start, end):
    sw, sh = probe_size(source)
    h = int(round(AW * sh / sw))
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(source), "-vf", f"fps={FPS},scale={AW}:{h},format=gray",
           "-f", "rawvideo", "-"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    fsz = AW * h
    n = len(p.stdout) // fsz
    frames = np.frombuffer(p.stdout[:n * fsz], dtype=np.uint8).reshape(n, h, AW)
    return frames, AW, h


def _audio_rms(source, start, end, n):
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
           "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    x = np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    hop = max(1, int(16000 / FPS))
    out = np.zeros(n, dtype=np.float32)
    for i in range(n):
        seg = x[i * hop:(i + 1) * hop]
        if len(seg):
            out[i] = float(np.sqrt(np.mean(seg * seg) + 1e-12))
    return out


def _detect(gray):
    f = _FRONT.detectMultiScale(gray, 1.1, 6, minSize=(60, 60))
    if len(f) == 0:
        f = _PROF.detectMultiScale(gray, 1.1, 6, minSize=(60, 60))
    return [(int(x), int(y), int(w), int(h)) for (x, y, w, h) in f]


def _mouth(gray, box):
    x, y, w, h = box
    y0 = y + int(h * 0.58)
    crop = gray[max(0, y0):y + h, x:x + w]
    if crop.size == 0:
        return None
    return cv2.resize(crop, (32, 24)).astype(np.float32)


def speaker_focus_path(source, start, end):
    """Return {switches:[(t,cx_norm)...], confidence, n_faces} or None."""
    try:
        frames, aw, ah = _frames(source, start, end)
    except Exception as e:
        log(f"    [speaker] frame decode failed: {e}")
        return None
    n = len(frames)
    if n < 4:
        return None
    rms = _audio_rms(source, start, end, n)
    speech_gate = rms > (0.18 * float(rms.max()) + 1e-6)

    tracks = []          # {cx, last, mouth, motion, hits}
    per_frame = []       # list of (t, [(cx, score, track_id)])
    next_id = 0
    detected = 0
    max_area = 1.0
    for i in range(n):
        g = frames[i]
        boxes = _detect(g)
        if boxes:
            detected += 1
        dets = []
        for b in boxes:
            x, y, w, h = b
            cx = (x + w / 2) / aw
            max_area = max(max_area, w * h)
            dets.append({"cx": cx, "box": b, "mouth": _mouth(g, b), "area": w * h})
        # greedy match detections to existing tracks by center distance
        used = set()
        for d in dets:
            best, bd = None, 0.14
            for t in tracks:
                if t["id"] in used or i - t["last"] > FPS * 1.5:
                    continue
                dist = abs(t["cx"] - d["cx"])
                if dist < bd:
                    best, bd = t, dist
            if best is None:
                best = {"id": next_id, "cx": d["cx"], "last": i, "mouth": None,
                        "motion": 0.0, "hits": 0}
                next_id += 1
                tracks.append(best)
            used.add(best["id"])
            motion = 0.0
            if best["mouth"] is not None and d["mouth"] is not None:
                motion = float(np.mean(np.abs(d["mouth"] - best["mouth"]))) / 255.0
            best["mouth"] = d["mouth"]
            best["cx"] = 0.6 * best["cx"] + 0.4 * d["cx"]
            best["last"] = i
            best["hits"] += 1
            best["motion"] = 0.5 * best["motion"] + 0.5 * motion
            size_w = 0.5 + 0.5 * (d["area"] / max_area)   # favor the main/larger face
            d["score"] = best["motion"] * (0.45 + 0.55 * float(speech_gate[i])) * size_w
            d["id"] = best["id"]
        per_frame.append((i / FPS, [(d["cx"], d["score"], d["id"]) for d in dets]))

    confidence = detected / n
    if confidence < 0.30:
        log(f"    [speaker] low face detection ({confidence:.0%}) -> center crop")
        return None

    # choose the active speaker per frame (highest mouth-motion score)
    chosen, last_cx, last_id = [], 0.5, None
    for t, dets in per_frame:
        if not dets:
            chosen.append((t, last_cx, last_id))
            continue
        dets_sorted = sorted(dets, key=lambda d: d[1], reverse=True)
        cx, score, tid = dets_sorted[0]
        # hysteresis: stay on the current speaker unless a challenger clearly dominates
        if last_id is not None and tid != last_id:
            cur = next((d for d in dets if d[2] == last_id), None)
            cur_score = cur[1] if cur else 0.0
            if score < max(0.015, cur_score * 1.35):
                cx, tid = (cur[0], last_id) if cur else (last_cx, last_id)
        last_cx, last_id = cx, tid
        chosen.append((t, cx, tid))

    # smooth centers (moving average ~1s) then collapse to switch points
    cs = np.array([c[1] for c in chosen], dtype=np.float32)
    k = FPS
    sm = np.array([cs[max(0, i - k):i + k + 1].mean() for i in range(len(cs))])
    switches = [(0.0, round(float(sm[0]), 4))]
    for i in range(1, len(sm)):
        if abs(sm[i] - switches[-1][1]) > 0.10:
            # sustained change? confirm it holds for ~0.5s
            j = min(len(sm) - 1, i + FPS // 2)
            if abs(sm[j] - sm[i]) < 0.06:
                switches.append((round(i / FPS, 3), round(float(sm[i]), 4)))
    n_faces = len({tid for _, _, tid in chosen if tid is not None})
    log(f"    [speaker] {n_faces} face(s), {len(switches) - 1} speaker turn(s), "
        f"detection {confidence:.0%}")
    return {"switches": switches, "confidence": round(confidence, 3), "n_faces": n_faces}


def crop_filter(source, W, H, focus):
    """ffmpeg crop+scale fragment that follows the speaker horizontally.
    Returns None if the source isn't wider than the target aspect."""
    sw, sh = probe_size(source)
    ar = W / H
    if sw / sh < ar:           # source already taller/narrower -> not horizontal
        return None
    crop_h = sh
    crop_w = int(round(sh * ar))
    crop_w = max(2, min(sw, crop_w))
    sw_list = focus["switches"]
    terms = [f"{sw_list[0][1]:.4f}"]
    for idx in range(1, len(sw_list)):
        ti, ci = sw_list[idx]
        prev = sw_list[idx - 1][1]
        terms.append(f"({ci - prev:.4f})/(1+exp(-(t-{ti:.3f})/0.35))")
    cx = "(" + "+".join(terms) + ")"
    xexpr = f"max(0,min(iw-{crop_w},{cx}*iw-{crop_w}/2))"
    return (f"crop=w={crop_w}:h={crop_h}:x='{xexpr}':y=0,"
            f"scale={W}:{H}")
