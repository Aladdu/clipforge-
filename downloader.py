"""Get the source video: local file, any yt-dlp-supported URL, or a direct media link."""
import re
import sys
import urllib.request
from pathlib import Path

from utils import log, die

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts")
_last_percent = [-1]


def _hook(d):
    if d.get("status") == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        done = d.get("downloaded_bytes") or 0
        if total:
            pct = int(done * 100 / total)
            if pct >= _last_percent[0] + 10:
                _last_percent[0] = pct
                log(f"    downloading... {pct}%")
    elif d.get("status") == "finished":
        _last_percent[0] = -1
        log("    download complete, processing...")


def _direct_download(url, dest):
    log("    trying direct file download...")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
    return dest


def _cut_section(local, dest, start, end):
    """Frame-accurate cut of a local file (fast seek + re-encode)."""
    from utils import run
    log(f"    cutting section {start:.0f}s -> {end:.0f}s from local file...")
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(local),
         "-t", f"{end - start:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart", str(dest)])
    return dest


def get_source(url_or_path, job_dir, cookies_from_browser=None, fresh=False, section=None):
    """Return (video_path, title). Reuses an existing download unless fresh=True.

    section=(start,end): download ONLY that time window (for 1-4 hour videos).
    """
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    sec_name = f"section_{int(section[0])}_{int(section[1])}" if section else None
    glob_pat = f"{sec_name}.*" if section else "source.*"

    def _cached_title():
        tfile = job_dir / "title.txt"
        return tfile.read_text(encoding="utf-8").strip() if tfile.exists() else "video"

    # 1) local file -> use it in place (or cut the requested window)
    local = Path(url_or_path)
    if local.exists() and local.is_file():
        if section:
            dest = job_dir / f"{sec_name}.mp4"
            if dest.exists() and dest.stat().st_size > 0 and not fresh:
                return dest.resolve(), local.stem
            return _cut_section(local.resolve(), dest, *section).resolve(), local.stem
        return local.resolve(), local.stem

    # 2) already downloaded on a previous run?
    if not fresh:
        for f in sorted(job_dir.glob(glob_pat)):
            if f.suffix.lower() in VIDEO_EXTS and f.stat().st_size > 0:
                title = _cached_title() or "video"
                log(f"    reusing previous download: {f.name}")
                return f.resolve(), title

    # 3) yt-dlp (YouTube, X/Twitter, Instagram, Vimeo, 1000+ sites, generic pages)
    try:
        import yt_dlp
    except ImportError:
        die("yt-dlp is not installed. Run:  pip install -r requirements.txt")

    opts = {
        "outtmpl": str(job_dir / (f"{sec_name}.%(ext)s" if section else "source.%(ext)s")),
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "progress_hooks": [_hook],
    }
    if section:
        # download ONLY the requested window — a 4-hour video never hits the disk
        from yt_dlp.utils import download_range_func
        opts["download_ranges"] = download_range_func(None, [(section[0], section[1])])
        opts["force_keyframes_at_cuts"] = True
        log(f"    downloading only {section[0]:.0f}s -> {section[1]:.0f}s of the video")
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)

    title = "video"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url_or_path, download=True)
            title = (info.get("title") or "video") if info else "video"
    except Exception as e:
        # fallback: plain media URL (ends in .mp4 etc.)
        if re.search(r"\.(mp4|mov|mkv|webm|m4v)(\?|$)", url_or_path, re.I):
            _direct_download(url_or_path, job_dir / "source.mp4")
            title = Path(url_or_path.split("?")[0]).stem or "video"
        else:
            die(
                f"could not download this URL: {e}\n"
                "Tips: private/login-only videos need cookies, e.g.\n"
                "  python clip.py URL --cookies-from-browser chrome\n"
                "(close the browser first so yt-dlp can read its cookie store)"
            )

    files = [
        f for f in job_dir.glob(glob_pat)
        if f.suffix.lower() in VIDEO_EXTS and f.stat().st_size > 0
    ]
    if not files:
        die("download finished but no video file was found")
    path = max(files, key=lambda f: f.stat().st_size).resolve()
    (job_dir / "title.txt").write_text(title, encoding="utf-8")
    return path, title
