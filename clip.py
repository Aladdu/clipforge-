#!/usr/bin/env python3
"""ClipForge - turn any video URL into captioned short clips, 100% locally.

Examples:
  python clip.py "https://www.youtube.com/watch?v=XXXX"
  python clip.py "https://x.com/.../video/..." --num 5 --length 45
  python clip.py my_video.mp4 --layout pad --tighten --punch
  python clip.py URL --start 1:20 --end 2:05          (manual clip)
"""
import argparse
import sys

from pipeline import run_pipeline
from utils import parse_time, die


def main():
    ap = argparse.ArgumentParser(
        prog="clip.py",
        description="URL in -> captioned vertical clips out. No API keys, runs on your machine.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog="Re-running the same URL reuses the download + transcript. Use --fresh to redo.",
    )
    ap.add_argument("url", help="video URL (YouTube, X, Instagram, direct .mp4, ...) or a local file path")
    ap.add_argument("--num", type=int, default=0,
                    help="how many clips to make (0 = auto: as many good moments as fit)")
    ap.add_argument("--length", type=float, default=30, help="target clip length in seconds")
    ap.add_argument("--min", dest="min_len", type=float, default=15, help="minimum clip length")
    ap.add_argument("--max", dest="max_len", type=float, default=60, help="maximum clip length")
    ap.add_argument("--model", default="base",
                    choices=["tiny", "base", "small", "medium", "large-v3"],
                    help="whisper model: bigger = better subtitles but slower")
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"],
                    help="cuda = NVIDIA GPU (much faster transcription)")
    ap.add_argument("--lang", default=None,
                    help="force language code (e.g. en, hi, te); default: auto-detect")
    ap.add_argument("--aspect", default="9:16", choices=["9:16", "1:1", "16:9", "source"],
                    help="output shape")
    ap.add_argument("--layout", default="crop", choices=["crop", "pad"],
                    help="crop = full-screen center crop; pad = blurred bars, keeps whole frame")
    ap.add_argument("--tighten", action="store_true", help="jump-cut silent gaps (>0.6s)")
    ap.add_argument("--punch", action="store_true", help="quick zoom punch-in every 6s")
    ap.add_argument("--no-subs", action="store_true", help="skip subtitles")
    ap.add_argument("--bilingual", action="store_true",
                    help="add an offline English translation as a second subtitle line")
    ap.add_argument("--broll", action="store_true",
                    help="insert free, properly-licensed stock images as mid-clip cutaways")
    ap.add_argument("--no-agent", action="store_true",
                    help="disable the learning agent (don't record/apply learned picks & titles)")
    ap.add_argument("--speaker-focus", action="store_true",
                    help="auto-detect who is talking and center the vertical crop on them")
    ap.add_argument("--keep-case", action="store_true", help="keep original casing (default: UPPERCASE captions)")
    ap.add_argument("--hook", default=None, help="top banner text, e.g. 'After 11 years'")
    ap.add_argument("--quote", default=None, help="closing quote card text at the end of each clip")
    ap.add_argument("--start", help="manual clip start (e.g. 1:20) - skips auto-analysis")
    ap.add_argument("--end", help="manual clip end (e.g. 2:05)")
    ap.add_argument("--section-start", help="long videos: download only FROM this time (e.g. 1:10:00)")
    ap.add_argument("--section-end", help="long videos: download only TO this time (max 30 min window on web)")
    ap.add_argument("--cookies-from-browser", metavar="BROWSER",
                    help="chrome / edge / firefox - for login-only videos (close the browser first)")
    ap.add_argument("--outdir", default="output", help="where results go")
    ap.add_argument("--fresh", action="store_true", help="re-download and re-transcribe even if cached")
    args = ap.parse_args()

    manual = None
    if args.start or args.end:
        if not (args.start and args.end):
            die("--start and --end must be used together")
        manual = (parse_time(args.start), parse_time(args.end))
        if manual[1] <= manual[0]:
            die("--end must be after --start")

    if args.min_len > args.max_len:
        die("--min must be <= --max")

    section = None
    if args.section_start or args.section_end:
        if not (args.section_start and args.section_end):
            die("--section-start and --section-end must be used together")
        section = (parse_time(args.section_start), parse_time(args.section_end))
        if section[1] <= section[0]:
            die("--section-end must be after --section-start")

    try:
        run_pipeline(
            args.url, outdir=args.outdir, num=args.num,
            target=args.length, min_len=args.min_len, max_len=args.max_len,
            model=args.model, device=args.device, language=args.lang,
            aspect=args.aspect, layout=args.layout,
            tighten=args.tighten, punch=args.punch,
            subs=not args.no_subs, upper=not args.keep_case,
            cookies_from_browser=args.cookies_from_browser,
            fresh=args.fresh, manual=manual,
            hook_text=args.hook, closing_quote=args.quote, section=section,
            bilingual=args.bilingual, broll=args.broll, agent=not args.no_agent,
            speaker_focus=args.speaker_focus,
        )
    except KeyboardInterrupt:
        print("\nstopped.")
        sys.exit(130)
    except RuntimeError as e:
        die(str(e))


if __name__ == "__main__":
    main()
