"""Small shared helpers: logging, ffmpeg calls, time parsing."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


def log(msg=""):
    print(msg, flush=True)


def die(msg):
    sys.exit(f"[error] {msg}")


def check_ffmpeg():
    """Make sure ffmpeg + ffprobe are installed and on PATH."""
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            die(
                f"'{tool}' was not found on your PATH.\n"
                "Install FFmpeg first (see README, step 2), then reopen your terminal.\n"
                "  Windows:  winget install --id Gyan.FFmpeg"
            )


def run(cmd, cwd=None):
    """Run a command, raise with the stderr tail if it fails."""
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "command failed: " + " ".join(str(c) for c in cmd) + "\n" + proc.stderr[-2500:]
        )
    return proc.stdout


def probe_duration(path):
    out = run([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json", str(path),
    ])
    return float(json.loads(out)["format"]["duration"])


def probe_size(path):
    """Return (width, height) of the first video stream."""
    out = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "json", str(path),
    ])
    st = json.loads(out)["streams"][0]
    return int(st["width"]), int(st["height"])


def parse_time(value):
    """Accept '83', '1:23', '01:02:03.5' -> seconds (float)."""
    parts = str(value).strip().split(":")
    try:
        parts = [float(p) for p in parts]
    except ValueError:
        die(f"could not understand time '{value}' (use seconds or MM:SS)")
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def fmt_ts(t):
    """Seconds -> 'MM:SS.s' for console output."""
    t = max(0.0, float(t))
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


def slugify(text, maxlen=32):
    text = re.sub(r"[^a-zA-Z0-9]+", "-", str(text)).strip("-").lower()
    return text[:maxlen].strip("-") or "video"


def url_job_name(url_or_path):
    """Stable, filesystem-safe folder name for a source, so re-running the
    same URL reuses the download + transcript instead of redoing the work."""
    import hashlib
    import urllib.parse

    key = str(url_or_path)
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    p = Path(key)
    if p.exists():
        return f"{slugify(p.stem)}_{h}"
    parsed = urllib.parse.urlparse(key)
    if "youtube.com" in parsed.netloc or "youtu.be" in parsed.netloc:
        q = urllib.parse.parse_qs(parsed.query)
        vid = q.get("v", [None])[0] or parsed.path.strip("/").split("/")[-1]
        return f"yt-{slugify(vid, 20)}_{h}"
    tail = parsed.path.rstrip("/").split("/")[-1] or parsed.netloc
    return f"{slugify(parsed.netloc, 14)}-{slugify(tail, 18)}_{h}"
