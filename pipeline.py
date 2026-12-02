"""The full pipeline: download -> transcribe -> analyze -> render.
Used by both the CLI (clip.py) and the web app (webapp.py)."""
import json
import time
from pathlib import Path

import agent as agent_mod
from analyze import audio_energy, find_clips
from broll import fetch_broll, credits_text
from downloader import get_source
from metadata import build_kit, build_clip_seo, extract_keywords
from render import render_clip
from thumbnail import make_youtube_thumbnail, best_lines
from transcribe import transcribe
from utils import check_ffmpeg, fmt_ts, log, probe_duration, run, url_job_name


def run_pipeline(url, outdir="output", num=3, target=30.0, min_len=15.0, max_len=60.0,
                 model="base", device="cpu", language=None, aspect="9:16", layout="crop",
                 tighten=False, punch=False, subs=True, upper=True,
                 cookies_from_browser=None, fresh=False, manual=None,
                 job_dir=None, progress=None, max_duration=None,
                 hook_text=None, closing_quote=None, section=None,
                 bilingual=False, broll=False, max_dim=None, agent=True,
                 speaker_focus=False):
    check_ffmpeg()
    t0 = time.time()
    if job_dir:
        job_dir = Path(job_dir)
    else:
        name = url_job_name(url)
        if section:
            name += f"_sec{int(section[0])}-{int(section[1])}"
        job_dir = Path(outdir) / name
    job_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(exist_ok=True)

    def step(stage, msg):
        log(msg)
        if progress:
            try:
                progress(stage, msg)
            except Exception:
                pass

    log("=" * 62)
    log("  CLIPFORGE")
    log("=" * 62)

    if section:
        step("download", f"[1/4] Downloading only {fmt_ts(section[0])} -> {fmt_ts(section[1])} "
                         "of the long video...")
    else:
        step("download", "[1/4] Getting the video...")
    source, title = get_source(url, job_dir, cookies_from_browser, fresh, section=section)
    duration = probe_duration(source)
    if section:
        title = f"{title}  [{fmt_ts(section[0])}–{fmt_ts(section[1])}]"
    log(f"    {title}  ({fmt_ts(duration)})")
    if max_duration and duration > max_duration:
        raise RuntimeError(
            f"This video is {duration / 60:.0f} min long - the web version accepts "
            f"up to {max_duration / 60:.0f} min. Trim it first or use a shorter video.")

    need_transcript = subs or manual is None
    transcript = {"words": [], "segments": [], "language": "?"}
    if need_transcript:
        step("transcribe", f"[2/4] Transcribing locally (whisper '{model}', no API key)"
             + (" + English translation" if bilingual else "") + "...")
        transcript = transcribe(source, job_dir, model, device, language, fresh,
                                bilingual=bilingual)
    else:
        step("transcribe", "[2/4] Skipping transcription (--no-subs + manual range)")
    words = transcript["words"]

    # ---- learning agent: apply what it has learned from past videos ----
    learned_weights, agent_rec = None, {}
    if agent:
        try:
            agent_mod.init_db()
            learned_weights = agent_mod.scoring_weights()
            agent_rec = agent_mod.recommended_settings()
            # in AUTO mode, let the agent tune the target length to what worked
            if (num is None or num <= 0) and agent_rec.get("target") \
                    and agent_rec.get("confidence") != "low":
                new_target = max(min_len, min(max_len, float(agent_rec["target"])))
                if abs(new_target - target) > 1:
                    log(f"    [agent] tuning clip length {target:.0f}s -> {new_target:.0f}s "
                        f"(learned from {agent_rec['n']} rated clips)")
                    target = new_target
        except Exception as e:
            log(f"    [agent] disabled this run: {e}")
            learned_weights = None

    if manual:
        s, e = manual
        e = min(e, duration)
        clips = [{"start": s, "end": e, "score": 100.0,
                  "reasons": ["manual range"],
                  "text": " ".join(w["word"] for w in words if s <= w["start"] < e)[:400]}]
        step("analyze", f"[3/4] Using your manual range {fmt_ts(s)} -> {fmt_ts(e)}")
    else:
        step("analyze", "[3/4] Finding the best moments (energy + hooks + speech density)"
             + (" [agent-tuned]" if learned_weights else "") + "...")
        energy = audio_energy(source)
        clips = find_clips(words, energy, duration, num, target, min_len, max_len,
                           weights=learned_weights)

    # agent-suggested hook (only if the user didn't write one)
    clip_lang0 = language or transcript.get("language") or "en"
    if agent and not hook_text and clips:
        try:
            kws0 = extract_keywords(clips[0].get("text", ""), title, clip_lang0, limit=6)
            sug = agent_mod.suggest_hook(kws0, clip_lang0)
            if sug:
                hook_text = sug
                log(f"    [agent] suggested hook: {sug}")
        except Exception:
            pass

    step("render", f"[4/4] Rendering {len(clips)} clip(s)  "
         f"[{aspect}, {layout}, subs={'on' if subs else 'off'}, "
         f"tighten={'on' if tighten else 'off'}, punch={'on' if punch else 'off'}]...")
    results = []
    en_segments = transcript.get("en_segments")
    broll_credits = []
    clip_lang = language or transcript.get("language") or "en"
    for i, c in enumerate(clips, 1):
        name = f"clip_{i:02d}.mp4"
        step("render", f"[4/4] Rendering clip {i}/{len(clips)}: "
             f"{fmt_ts(c['start'])} -> {fmt_ts(c['end'])} (score {c['score']})")
        # free, properly-licensed B-roll matched to what this clip is about
        clip_broll = None
        if broll:
            kws = extract_keywords(c.get("text", ""), title, clip_lang, limit=6)
            imgs = fetch_broll(kws, job_dir / "broll", count=4, title=title)
            clip_broll = [it["path"] for it in imgs] or None
            broll_credits.extend(imgs)
        final_dur = render_clip(source, c, words, clips_dir / name,
                                aspect=aspect, layout=layout, tighten=tighten,
                                punch=punch, subs=subs, upper=upper,
                                hook_text=hook_text, closing_quote=closing_quote,
                                lang=language or transcript.get("language"),
                                en_segments=en_segments, broll_images=clip_broll,
                                max_dim=max_dim, speaker_focus=speaker_focus)
        results.append({
            "file": str(clips_dir / name),
            "thumbnail": str(clips_dir / f"clip_{i:02d}.jpg"),
            "start": c["start"], "end": c["end"],
            "duration": round(final_dur, 2),
            "score": c["score"], "reasons": c["reasons"], "text": c["text"],
            "broll": bool(clip_broll), "components": c.get("components", {}),
        })

    # ---- publishing kit: SEO title/description/keywords + YouTube thumbnail ----
    step("render", "Building YouTube SEO kit + thumbnails (offline)...")
    kit_lang = language or transcript.get("language") or "en"
    credit_url = str(url)
    if section and ("youtube.com" in credit_url or "youtu.be" in credit_url):
        credit_url += ("&" if "?" in credit_url else "?") + f"t={int(section[0])}s"
    kit = build_kit(title, credit_url, kit_lang, words, results,
                    hook=hook_text, quote=closing_quote, aspect=aspect)
    # ---- agent: blend in trending keywords learned from popular videos ----
    if agent:
        try:
            tkw = agent_mod.trending_keywords(kit_lang, limit=8)
            for k in tkw:
                if k not in kit["keywords"]:
                    kit["keywords"].append(k)
            kit["keywords"] = kit["keywords"][:24]
            kit["tags"] = ", ".join(kit["keywords"])
            kit["trending_keywords"] = tkw
        except Exception:
            pass
    # dedupe B-roll credits and attach attribution (required for CC BY)
    uniq, seen = [], set()
    for it in broll_credits:
        if it["url"] not in seen:
            seen.add(it["url"]); uniq.append(it)
    broll_credits = uniq
    if broll_credits:
        kit["description"] += "\n\n" + credits_text(broll_credits)
        kit["broll_credits"] = broll_credits
    for i, (r, c) in enumerate(zip(results, clips), 1):
        r["seo"] = build_clip_seo(r, title, credit_url, kit_lang, aspect=aspect)
        # ---- agent: remember this clip + its features so it can learn later ----
        if agent:
            try:
                settings = {"aspect": aspect, "layout": layout, "tighten": tighten,
                            "punch": punch, "subs": subs, "broll": bool(r.get("broll")),
                            "bilingual": bilingual, "speaker_focus": speaker_focus}
                kws = extract_keywords(c.get("text", ""), title, clip_lang, limit=6)
                cid = agent_mod.record_clip(job_dir.name, f"clip_{i:02d}.mp4", str(url),
                                            title, clip_lang, c, r.get("components", {}),
                                            settings, hook=hook_text, title=r["seo"]["title"],
                                            topic_keywords=kws)
                r["agent_clip_id"] = cid
            except Exception as e:
                log(f"    [agent] record skipped: {e}")
        yt_thumb = clips_dir / f"clip_{i:02d}_yt_thumb.jpg"
        try:
            # CLEAN frame from the ORIGINAL video (no burned-in captions),
            # taken a moment into the clip where the action usually is.
            clean = clips_dir / f"clip_{i:02d}_clean.jpg"
            t = c["start"] + min(2.0, max(0.2, (c["end"] - c["start"]) / 4))
            try:
                run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}",
                     "-i", str(Path(source).resolve()), "-frames:v", "1",
                     "-q:v", "2", clean.name], cwd=clips_dir)
            except Exception:
                clean = Path(r["thumbnail"])
            if not clean.exists():
                clean = Path(r["thumbnail"])
            r["clean_frame"] = str(clean)
            headline, subline = best_lines(hook=hook_text, quote=closing_quote,
                                           title=title or r["seo"]["title"],
                                           en_segments=en_segments, lang=kit_lang)
            make_youtube_thumbnail(clean, yt_thumb, headline,
                                   subline=subline, lang=kit_lang, aspect=aspect)
            r["yt_thumbnail"] = str(yt_thumb)
        except Exception as e:
            log(f"    thumbnail failed for clip {i}: {e}")
            r["yt_thumbnail"] = None

    seo_txt = [
        "CLIPFORGE — YOUTUBE PUBLISHING KIT", "=" * 40, "",
        "TITLE:", kit["title"], "",
        "DESCRIPTION (copy everything below into YouTube):", "-" * 40,
        kit["description"], "-" * 40, "",
        "TAGS / KEYWORDS (paste into the Tags box):", kit["tags"], "",
        "HASHTAGS:", " ".join(kit["hashtags"]), "",
        "NOTE:", kit["note"], "",
    ]
    if broll_credits:
        seo_txt += [credits_text(broll_credits), ""]
    for i, r in enumerate(results, 1):
        s = r.get("seo") or {}
        seo_txt += [f"--- CLIP {i:02d} ---", "Title: " + s.get("title", ""),
                    "", "Description:", s.get("description", ""),
                    "", "Tags: " + s.get("tags", ""), ""]
    (job_dir / "seo.txt").write_text("\n".join(seo_txt), encoding="utf-8")

    # Honest quality note: weak models struggle with non-English audio, and
    # music/songs have little speech to build highlights from.
    lang_detected = (transcript.get("language") or "?").lower()
    n_words = len(words)
    quality_note = None
    if subs and lang_detected not in ("en", "eng", "?") and model in ("tiny", "base"):
        quality_note = (
            f"Detected '{lang_detected}' speech, but the '{model}' Whisper model is weak for "
            "non-English languages, so subtitles and auto-picked moments may be inaccurate. "
            "For best results run ClipForge on your own PC with --model medium (or large-v3) "
            f"and --lang {lang_detected}.")
    if duration > 60 and n_words < max(20, duration / 12):
        quality_note = ((quality_note + " ") if quality_note else "") + (
            "Very little speech was detected (music/song?). Highlights are based on audio "
            "energy only, not spoken content.")

    report = {
        "title": title, "source_url": str(url), "source_duration": duration,
        "section": list(section) if section else None,
        "language": transcript.get("language"),
        "quality_note": quality_note,
        "seo": kit,
        "settings": {"aspect": aspect, "layout": layout, "tighten": tighten,
                     "punch": punch, "subs": subs, "model": model,
                     "bilingual": bilingual, "broll": broll, "agent": agent,
                     "speaker_focus": speaker_focus},
        "broll_credits": broll_credits,
        "agent_recommendations": agent_rec,
        "clips": results,
    }
    (job_dir / "clips.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    log()
    log(f"DONE in {time.time() - t0:.0f}s.  Everything is in:  {job_dir}")
    for r in results:
        log(f"  * {Path(r['file']).name}  {fmt_ts(r['duration'])}  score {r['score']}")
        log(f"      why: {'; '.join(r['reasons'])}")
        log(f"      says: {r['text'][:90]}{'...' if len(r['text']) > 90 else ''}")
    step("done", "All clips ready.")
    return report
