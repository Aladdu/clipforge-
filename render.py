"""Cut + reframe + caption + auto-edit each clip with one ffmpeg command.

Auto-edits available:
  * tighten : jump-cuts out silent gaps (>0.6s between words)
  * punch   : quick zoom "punch-in" every 6 seconds
  * fades   : 0.25s fade in/out
  * loudnorm: broadcast-style loudness for social feeds
"""
import json
from pathlib import Path

import speaker as speaker_mod
from subtitles import write_ass, write_card_ass
from broll import plan_windows
from utils import log, run, probe_size

ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}


def compute_keeps(words, start, end, gap=0.6, pad=0.12):
    """Segments of the clip to KEEP when tightening (cuts silent gaps)."""
    wic = [w for w in words if start - 0.05 <= w["start"] < end]
    if not wic:
        return [(start, end)]
    keeps = []
    cur_start = max(start, wic[0]["start"] - 0.15)
    prev_end = wic[0]["end"]
    for w in wic[1:]:
        if w["start"] - prev_end > gap:
            keeps.append((cur_start, min(prev_end + pad, end)))
            cur_start = max(start, w["start"] - pad)
        prev_end = max(prev_end, w["end"])
    keeps.append((cur_start, min(prev_end + 0.2, end)))
    # merge overlaps / drop slivers
    merged = []
    for a, b in keeps:
        if b - a < 0.05:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged or [(start, end)]


def make_time_map(keeps):
    """Map original-video time -> tightened-clip time."""
    def tmap(t):
        acc = 0.0
        for a, b in keeps:
            if t <= a:
                return acc
            if t >= b:
                acc += b - a
            else:
                return acc + (t - a)
        return acc
    return tmap


def render_clip(source, clip, words, out_path, aspect="9:16", layout="crop",
                tighten=False, punch=False, subs=True, upper=True, fps=30,
                hook_text=None, closing_quote=None, closing_duration=3.0, lang=None,
                en_segments=None, broll_images=None, max_dim=None, speaker_focus=False):
    """Render one clip. Returns final duration in seconds."""
    out_path = Path(out_path)
    work = out_path.parent
    start, end = float(clip["start"]), float(clip["end"])

    keeps = compute_keeps(words, start, end) if (tighten and words) else [(start, end)]
    duration = sum(b - a for a, b in keeps)
    # Safety: if jump-cuts would remove most of the clip (sparse/no speech detected,
    # e.g. a music break), keep the full window instead of collapsing to a 1s sliver.
    if tighten and words and duration < max(3.0, 0.55 * (end - start)):
        keeps = [(start, end)]
        duration = end - start
    tmap = make_time_map(keeps)
    if duration < 0.3:
        raise RuntimeError("clip became too short after tightening")

    # output size
    if aspect == "source":
        w, h = probe_size(source)
        scale = min(1.0, 1080 / max(w, h))
        W, H = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    else:
        W, H = ASPECTS[aspect]

    # Memory cap: on the 2GB host, B-roll overlays + punch + ass at 1080x1920 OOM.
    # Cap the larger dimension (e.g. 1280 -> 720x1280 vertical) to fit. Thumbnails
    # still come from the full-res source frame, so cover quality is unaffected.
    if max_dim and max(W, H) > max_dim:
        r = max_dim / max(W, H)
        W, H = int(W * r) // 2 * 2, int(H * r) // 2 * 2

    # subtitles + optional hook banner (relative to the FINAL timeline)
    ass_name = out_path.stem + ".ass"
    have_subs = False
    wic = [w for w in words if start - 0.05 <= w["start"] < end] if (subs and words) else []
    # English segments that overlap this clip (original-video time)
    en_ic = None
    if en_segments and subs:
        en_ic = [s for s in en_segments if s["end"] > start and s["start"] < end]
        if not en_ic:
            en_ic = None
    if wic or hook_text:
        have_subs = write_ass(wic, work / ass_name, width=W, height=H,
                              upper=upper, time_map=tmap,
                              hook_text=hook_text, duration=duration, lang=lang,
                              en_segments=en_ic)

    # ---- build the ffmpeg filter graph ----
    fc = []
    n = len(keeps)
    if n == 1:
        fc.append("[0:v]setpts=PTS-STARTPTS,fps=%d[vbase]" % fps)
        fc.append("[0:a]asetpts=PTS-STARTPTS[abase]")
    else:
        vlabels, alabels, pairs = [], [], []
        fc.append("[0:v]split=%d%s" % (n, "".join(f"[vs{i}]" for i in range(n))))
        fc.append("[0:a]asplit=%d%s" % (n, "".join(f"[as{i}]" for i in range(n))))
        for i, (a, b) in enumerate(keeps):
            ra, rb = a - start, b - start
            fc.append(f"[vs{i}]trim=start={ra:.3f}:end={rb:.3f},setpts=PTS-STARTPTS[vt{i}]")
            fc.append(f"[as{i}]atrim=start={ra:.3f}:end={rb:.3f},asetpts=PTS-STARTPTS[at{i}]")
            pairs.append(f"[vt{i}][at{i}]")
        fc.append("".join(pairs) + f"concat=n={n}:v=1:a=1[vc][abase]")
        fc.append(f"[vc]fps={fps}[vbase]")

    # reframe
    if aspect == "source":
        fc.append(f"[vbase]scale={W}:{H}[vref]")
    elif layout == "pad":
        fc.append("[vbase]split[bg][fg]")
        fc.append(f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase,"
                  f"crop={W}:{H},boxblur=16:2[bg2]")
        fc.append(f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease[fg2]")
        fc.append("[bg2][fg2]overlay=(W-w)/2:(H-h)/2[vref]")
    else:  # crop (full-screen vertical)
        speaker_cf = None
        if speaker_focus:
            try:
                focus = speaker_mod.speaker_focus_path(source, start, end)
                if focus:
                    # remap speaker-turn times onto the (possibly tightened) timeline
                    focus["switches"] = [(tmap(start + ts), cx) for ts, cx in focus["switches"]]
                    speaker_cf = speaker_mod.crop_filter(source, W, H, focus)
            except Exception as e:
                log(f"    [speaker] focus skipped: {e}")
        if speaker_cf:
            fc.append(f"[vbase]{speaker_cf}[vref]")
        else:
            fc.append(f"[vbase]scale={W}:{H}:force_original_aspect_ratio=increase,"
                      f"crop={W}:{H}[vref]")

    # ---- B-roll cutaways: full-screen licensed images over the talking audio ----
    # Each image is pre-rendered to a short bounded clip first. (A looped image
    # input floods ffmpeg's overlay frame queue and OOMs the 2GB host; a bounded
    # video segment does not.)
    extra_inputs = []
    broll_tmp = []
    vlabel = "vref"
    windows = plan_windows(duration) if broll_images else []
    pairs = list(zip(broll_images or [], windows))
    for idx, (img, (t0, t1)) in enumerate(pairs):
        win = t1 - t0
        br_clip = out_path.stem + f"_br{idx}.mp4"
        run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", f"{win:.3f}",
             "-i", str(Path(img).resolve()),
             "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,"
                    f"crop={W}:{H},setsar=1,fps={fps},format=yuv420p,"
                    f"fade=t=in:st=0:d=0.35,fade=t=out:st={max(0.0, win - 0.35):.3f}:d=0.35",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-t", f"{win:.3f}", br_clip], cwd=work)
        broll_tmp.append(br_clip)
        inp = idx + 1  # input 0 is the main video
        extra_inputs += ["-i", br_clip]
        fc.append(f"[{inp}:v]setpts=PTS-STARTPTS+{t0}/TB[br{idx}]")
        nxt = f"vbr{idx}"
        fc.append(f"[{vlabel}][br{idx}]overlay=enable='between(t,{t0},{t1})':"
                  f"eof_action=pass[{nxt}]")
        vlabel = nxt
    if pairs:
        log(f"    {len(pairs)} B-roll cutaway(s) inserted")

    chain = []
    if hook_text:
        bx, by = int(W * 0.028), int(H * 0.045)
        bw, bh = max(6, int(W * 0.009)), int(H * 0.034)
        chain.append(f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color=0xE53935:t=fill")
    if punch:
        chain.append(
            "zoompan=z='if(lt(mod(on/%d,6),0.35),1.07,1.0)':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=%dx%d:fps=%d"
            % (fps, W, H, fps))
    fade_out = max(0.0, duration - 0.25)
    chain.append("fade=t=in:st=0:d=0.25")
    chain.append(f"fade=t=out:st={fade_out:.3f}:d=0.25")
    if have_subs:
        chain.append(f"ass={ass_name}")  # relative name + cwd avoids Windows path escaping
    fc.append(f"[{vlabel}]" + ",".join(chain) + "[vout]")
    fc.append("[abase]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,"
              f"afade=t=out:st={max(0.0, duration - 0.2):.3f}:d=0.2[aout]")

    main_name = out_path.stem + "_main.mp4" if closing_quote else out_path.name
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(source),
        *extra_inputs,
        "-filter_complex", ";".join(fc),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", str(fps),
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        main_name,
    ]
    run(cmd, cwd=work)
    for tmp in broll_tmp:
        try:
            (work / tmp).unlink()
        except OSError:
            pass

    total = duration
    if closing_quote:
        total += _append_closing_card(work, out_path, main_name, W, H, fps,
                                      closing_quote, closing_duration, lang)

    # thumbnail for previews / web UI later
    try:
        run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", out_path.name,
             "-frames:v", "1", "-q:v", "3", out_path.stem + ".jpg"], cwd=work)
    except Exception:
        pass
    return total


def _append_closing_card(work, out_path, main_name, W, H, fps, quote, card_dur, lang=None):
    """Render a black closing-quote card and concat it after the main clip."""
    stem = out_path.stem
    card_ass, card_mp4 = stem + "_card.ass", stem + "_card.mp4"
    write_card_ass(quote, work / card_ass, width=W, height=H, duration=card_dur, lang=lang)
    run(["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"color=c=0x0b0e14:s={W}x{H}:r={fps}:d={card_dur}",
         "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={card_dur}",
         "-vf", f"ass={card_ass}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-r", str(fps),
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
         "-t", f"{card_dur}", card_mp4], cwd=work)
    listfile = stem + "_concat.txt"
    (work / listfile).write_text(f"file '{main_name}'\nfile '{card_mp4}'\n", encoding="utf-8")
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listfile,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart", out_path.name], cwd=work)
    for tmp in (main_name, card_mp4, card_ass, listfile):
        try:
            (work / tmp).unlink()
        except OSError:
            pass
    return card_dur
