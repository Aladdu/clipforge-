"""ClipForge web app.

Run:  uvicorn webapp:app --host 0.0.0.0 --port 8000
Then open http://localhost:8000  (or the Arena live preview).

Everything runs on this machine: yt-dlp download, local Whisper transcription,
ffmpeg rendering. One job runs at a time; the rest queue up.
"""
import contextlib
import io
import json
import os
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent as agent_mod
from pipeline import run_pipeline

ROOT = Path(__file__).resolve().parent
JOBS_DIR = ROOT / "web_jobs"
JOBS_DIR.mkdir(exist_ok=True)
STATIC = ROOT / "static"
DEMO = ROOT / "demo.mp4"

MAX_UPLOAD_BYTES = 500 * 1024 * 1024      # 500 MB
MAX_VIDEO_SECONDS = 30 * 60               # 30 minutes
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
def _ram_info() -> tuple:
    """(total_gb, available_gb) physical RAM, cross-platform, no psutil."""
    try:
        if os.name == "nt":
            import ctypes

            class _MSX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            m = _MSX()
            m.dwLength = ctypes.sizeof(_MSX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 1e9, m.ullAvailPhys / 1e9
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
        avail = total * 0.5
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) * 1024 / 1e9
                    break
        except OSError:
            pass
        return total, avail
    except Exception:
        return 2.0, 1.0


MODEL_ORDER = ["tiny", "base", "small", "medium", "large-v3"]


def _allowed_models() -> set:
    """Gate big models on FREE RAM (not total) — an 8 GB PC with Windows +
    browser open may only have 3 GB free, and we must not choke it.
    tiny/base/small always fit (small int8 ~1 GB). medium int8 needs ~3.5 GB
    free; large-v3 int8 needs ~6.5 GB free."""
    total, avail = _ram_info()
    models = {"tiny", "base", "small"}
    if avail >= 3.5:
        models.add("medium")
    if avail >= 6.5 and total >= 10:
        models.add("large-v3")
    return models
ASPECTS = {"9:16", "1:1", "16:9"}
LAYOUTS = {"crop", "pad"}

JOBS = {}            # id -> job dict (also persisted as job.json)
Q = queue.Queue()
LOCK = threading.Lock()


# ---------------------------------------------------------------- persistence
def _save(job):
    d = JOBS_DIR / job["id"]
    d.mkdir(exist_ok=True)
    (d / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")


def _load_previous():
    for d in sorted(JOBS_DIR.iterdir()):
        f = d / "job.json"
        if not f.exists():
            continue
        try:
            job = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if job.get("status") in ("queued", "running"):
            job["status"] = "error"
            job["error"] = "The server restarted while this job was running. Please run it again."
            _save(job)
        JOBS[job["id"]] = job


# ---------------------------------------------------------------- worker
class _LogCapture(io.TextIOBase):
    def __init__(self, job):
        self.job = job

    def write(self, s):
        if s and s.strip():
            self.job["log"].append(s.rstrip())
            del self.job["log"][:-200]
        return len(s or "")


def _worker():
    while True:
        job_id = Q.get()
        job = JOBS.get(job_id)
        if not job:
            continue
        job["status"] = "running"
        job["stage"] = "download"
        _save(job)

        def prog(stage, msg):
            job["stage"] = stage
            _save(job)

        try:
            with contextlib.redirect_stdout(_LogCapture(job)):
                report = run_pipeline(
                    job["source"], job_dir=JOBS_DIR / job_id,
                    progress=prog, max_duration=MAX_VIDEO_SECONDS,
                    **job["options"])
            for c in report["clips"]:
                c["url"] = f"/files/{job_id}/clips/{Path(c['file']).name}"
                c["thumb_url"] = f"/files/{job_id}/clips/{Path(c['thumbnail']).name}"
                if c.get("yt_thumbnail"):
                    c["yt_thumb_url"] = f"/files/{job_id}/clips/{Path(c['yt_thumbnail']).name}"
            if report.get("seo"):
                report["seo_url"] = f"/files/{job_id}/seo.txt"
            job["report"] = report
            job["status"] = "done"
            job["stage"] = "done"
        except (Exception, SystemExit) as e:
            job["status"] = "error"
            job["error"] = (str(e) or e.__class__.__name__)[:800]
        job["finished"] = time.time()
        _save(job)


# ---------------------------------------------------------------- api
app = FastAPI(title="ClipForge")


@app.on_event("startup")
def _startup():
    _load_previous()
    threading.Thread(target=_worker, daemon=True, name="clipforge-worker").start()


class Options(BaseModel):
    num: int = 0          # 0 = AUTO: as many good clips as the video allows
    length: float = 30
    aspect: str = "9:16"
    layout: str = "crop"
    tighten: bool = True  # jump-cuts so clips feel edited
    punch: bool = True    # subtle zoom punches
    subs: bool = True
    model: str = "base"
    lang: str = "auto"    # force spoken language (te, hi, en, ...)
    hook: str = ""        # top banner text, e.g. "After 11 years"
    quote: str = ""       # closing quote card text
    start: str = ""       # long videos: download only FROM this time (e.g. 1:10:00)
    end: str = ""         # ...TO this time (window must be <= 30 min)
    bilingual: bool = False  # native + English two-line subtitles
    broll: bool = False      # insert free licensed stock images mid-clip
    agent: bool = True       # learning agent: record + apply learned picks/titles
    speaker_focus: bool = True  # auto-center the vertical crop on the active speaker


class JobRequest(Options):
    url: str


def _clean_options(o: Options) -> dict:
    if not 0 <= o.num <= 12:
        raise HTTPException(400, "num must be 0 (auto) or 1-12")
    if not 10 <= o.length <= 300:
        raise HTTPException(400, "length must be 10-300 seconds")
    if o.aspect not in ASPECTS:
        raise HTTPException(400, "bad aspect")
    if o.layout not in LAYOUTS:
        raise HTTPException(400, "bad layout")
    allowed = _allowed_models()
    if o.model not in allowed:
        raise HTTPException(400, "not enough free RAM for that model — pick one of: "
                            + ", ".join(m for m in MODEL_ORDER if m in allowed))
    lang = (o.lang or "auto").strip().lower()
    target = o.length
    section = None
    s_raw, e_raw = (o.start or "").strip(), (o.end or "").strip()
    if s_raw or e_raw:
        if not (s_raw and e_raw):
            raise HTTPException(400, "Fill BOTH 'From' and 'To' (or leave both empty).")
        from utils import parse_time
        try:
            s, e = parse_time(s_raw), parse_time(e_raw)
        except SystemExit:
            raise HTTPException(400, "Times must look like 1:10:00, 12:30 or 90 (seconds).")
        if e <= s:
            raise HTTPException(400, "'To' must be after 'From'.")
        if e - s > MAX_VIDEO_SECONDS:
            raise HTTPException(400, "The From→To window must be 30 minutes or less. "
                                "Pick the best part of the long video.")
        section = (s, e)
    return {
        "section": section,
        "num": o.num, "target": target,
        "min_len": max(8.0, target * 0.5), "max_len": min(300.0, target * 1.6),
        "aspect": o.aspect, "layout": o.layout, "tighten": o.tighten,
        "punch": o.punch, "subs": o.subs, "model": o.model,
        "language": None if lang in ("", "auto") else lang,
        "hook_text": (o.hook or "").strip()[:80] or None,
        "closing_quote": (o.quote or "").strip()[:200] or None,
        "bilingual": o.bilingual, "broll": o.broll, "agent": o.agent,
        "speaker_focus": o.speaker_focus,
        # B-roll overlays need memory headroom on this 2GB host -> cap resolution
        "max_dim": 1280 if o.broll else None,
    }


def _new_job(source, label, options):
    job = {
        "id": uuid.uuid4().hex[:10],
        "source": str(source), "label": label,
        "options": options, "status": "queued", "stage": "queued",
        "log": [], "error": None, "report": None,
        "created": time.time(), "finished": None,
    }
    with LOCK:
        JOBS[job["id"]] = job
    _save(job)
    Q.put(job["id"])
    return job


@app.get("/api/health")
def health():
    return {"ok": True, "ffmpeg": shutil.which("ffmpeg") is not None,
            "queued": Q.qsize(),
            "running": sum(1 for j in JOBS.values() if j["status"] == "running"),
            "models": [m for m in MODEL_ORDER if m in _allowed_models()],
            "ram_gb": round(_ram_info()[0], 1),
            "ram_free_gb": round(_ram_info()[1], 1)}


@app.post("/api/jobs")
def create_job(req: JobRequest):
    url = req.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Please paste a full http(s) video URL, or upload a file instead.")
    return _new_job(url, url, _clean_options(req))


@app.post("/api/demo")
def demo_job(o: Options = Options()):
    if not DEMO.exists():
        raise HTTPException(404, "demo video missing")
    return _new_job(str(DEMO), "Demo video (synthetic speech)", _clean_options(o))


@app.post("/api/upload")
async def upload_job(
    file: UploadFile = File(...),
    num: int = Form(0), length: float = Form(30), aspect: str = Form("9:16"),
    layout: str = Form("crop"), tighten: bool = Form(True), punch: bool = Form(True),
    subs: bool = Form(True), model: str = Form("base"), lang: str = Form("auto"),
    hook: str = Form(""), quote: str = Form(""), start: str = Form(""), end: str = Form(""),
    bilingual: bool = Form(False), broll: bool = Form(False), agent: bool = Form(True),
    speaker_focus: bool = Form(True),
):
    opts = _clean_options(Options(num=num, length=length, aspect=aspect, layout=layout,
                                  tighten=tighten, punch=punch, subs=subs, model=model,
                                  lang=lang, hook=hook, quote=quote, start=start, end=end,
                                  bilingual=bilingual, broll=broll, agent=agent,
                                  speaker_focus=speaker_focus))
    ext = Path(file.filename or "video.mp4").suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, f"Unsupported file type '{ext}'. Use mp4, mov, mkv, webm, m4v or avi.")
    job_id = uuid.uuid4().hex[:10]
    d = JOBS_DIR / job_id
    d.mkdir(exist_ok=True)
    dest = d / f"upload{ext}"
    size = 0
    with open(dest, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(400, "File too large (max 500 MB).")
            f.write(chunk)
    job = {
        "id": job_id, "source": str(dest), "label": file.filename or dest.name,
        "options": opts, "status": "queued", "stage": "queued",
        "log": [], "error": None, "report": None,
        "created": time.time(), "finished": None,
    }
    with LOCK:
        JOBS[job_id] = job
    _save(job)
    Q.put(job_id)
    return job


def _summary(j):
    return {k: j.get(k) for k in
            ("id", "label", "status", "stage", "created", "finished", "error")} | {
        "title": (j.get("report") or {}).get("title"),
        "n_clips": len((j.get("report") or {}).get("clips", [])),
    }


@app.get("/api/jobs")
def list_jobs():
    return sorted((_summary(j) for j in JOBS.values()),
                  key=lambda s: s["created"], reverse=True)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    out = dict(j)
    out["log"] = j["log"][-80:]
    out.pop("source", None)
    return out


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    if j["status"] in ("queued", "running"):
        raise HTTPException(409, "Wait for the job to finish before deleting it.")
    with LOCK:
        JOBS.pop(job_id, None)
    shutil.rmtree(JOBS_DIR / job_id, ignore_errors=True)
    return {"ok": True}


MEDIA = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".png": "image/png", ".txt": "text/plain; charset=utf-8",
         ".zip": "application/zip", ".srt": "text/plain; charset=utf-8",
         ".ass": "text/plain; charset=utf-8"}


def _safe_job_file(job_id: str, rel: str) -> Path:
    if job_id not in JOBS or ".." in rel or rel.startswith(("/", "\\")):
        raise HTTPException(404, "not found")
    p = (JOBS_DIR / job_id / rel).resolve()
    if not str(p).startswith(str((JOBS_DIR / job_id).resolve())) or not p.is_file():
        raise HTTPException(404, "not found")
    return p


@app.api_route("/api/jobs/{job_id}/clips/{clip_name}", methods=["GET", "HEAD"])
def download_clip(job_id: str, clip_name: str, inline: int = 0):
    p = _safe_job_file(job_id, f"clips/{clip_name}")
    mt = MEDIA.get(p.suffix.lower(), "application/octet-stream")
    if inline:
        # View in a browser tab (works even when iframe download attributes are blocked)
        return FileResponse(p, media_type=mt, headers={
            "Content-Disposition": f'inline; filename="{p.name}"'})
    return FileResponse(p, filename=p.name, media_type=mt)


@app.api_route("/api/jobs/{job_id}/seo", methods=["GET", "HEAD"])
def download_seo(job_id: str, inline: int = 0):
    p = _safe_job_file(job_id, "seo.txt")
    if inline:
        return FileResponse(p, media_type="text/plain; charset=utf-8",
                            headers={"Content-Disposition": 'inline; filename="seo.txt"'})
    return FileResponse(p, filename=f"{job_id}_seo.txt", media_type="text/plain; charset=utf-8")


@app.api_route("/api/jobs/{job_id}/all.zip", methods=["GET", "HEAD"])
def download_all(job_id: str):
    """One zip with every clip + YouTube thumbnails + SEO kit."""
    import zipfile
    j = JOBS.get(job_id)
    if not j or j.get("status") != "done":
        raise HTTPException(404, "job not finished")
    d = JOBS_DIR / job_id
    zp = d / "all.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_STORED) as z:  # mp4/jpg already compressed
        clips = d / "clips"
        if clips.exists():
            for f in sorted(clips.iterdir()):
                if f.suffix.lower() in (".mp4", ".jpg", ".png"):
                    z.write(f, f"clips/{f.name}")
        seo = d / "seo.txt"
        if seo.exists():
            z.write(seo, "seo.txt")
        rep = d / "clips.json"
        if rep.exists():
            z.write(rep, "report.json")
    return FileResponse(zp, filename=f"clipforge_{job_id}.zip", media_type="application/zip")


@app.api_route("/app.zip", methods=["GET", "HEAD"])
def download_app():
    """The complete ClipForge app as a zip, so you can run it on your own PC.
    Built fresh from the source on each request (jobs/caches excluded)."""
    import zipfile
    zp = JOBS_DIR / "clipforge_app.zip"
    skip_dirs = {"web_jobs", "__pycache__", "broll", "output", ".venv", ".git"}
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(ROOT.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(ROOT)
            if any(part in skip_dirs for part in rel.parts):
                continue
            if f.suffix == ".pyc":
                continue
            z.write(f, str(rel))
    return FileResponse(zp, filename="clipforge.zip", media_type="application/zip")


# ---------------------------------------------------------------- learning agent
class Feedback(BaseModel):
    clip_id: int
    views: int | None = None
    retention: float | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None


class TrendsReq(BaseModel):
    region: str = "IN"
    lang: str = "te"
    limit: int = 25
    query: str | None = None
    paste: str | None = None   # offline: trending titles, one per line


@app.get("/api/agent")
def agent_dashboard():
    return agent_mod.dashboard()


@app.get("/api/agent/clips")
def agent_clips():
    agent_mod.init_db()
    c = agent_mod._conn()
    rows = [dict(r) for r in c.execute(
        "SELECT id, job_id, clip_name, title, lang, duration, created "
        "FROM clips ORDER BY created DESC LIMIT 100")]
    c.close()
    return rows


@app.post("/api/agent/feedback")
def agent_feedback(f: Feedback):
    if not any(v is not None for v in (f.views, f.retention, f.likes, f.comments, f.shares)):
        raise HTTPException(400, "Provide at least views or retention.")
    agent_mod.record_outcome(f.clip_id, f.views, f.retention, f.likes, f.comments, f.shares)
    return agent_mod.dashboard()


@app.post("/api/agent/trends")
def agent_trends(t: TrendsReq):
    try:
        if t.paste and t.paste.strip():
            res = agent_mod.add_trends_manual(t.paste, t.region, t.lang)
        else:
            res = agent_mod.fetch_trends(t.region, t.lang, max(5, min(50, t.limit)), t.query)
        return {"ok": True, "result": res, "dashboard": agent_mod.dashboard()}
    except Exception as e:
        raise HTTPException(502, f"Trend fetch failed: {str(e)[:200]}. "
                                 "You can paste trending titles instead (offline mode).")


@app.post("/api/agent/learn")
def agent_learn():
    return agent_mod.learn()


@app.post("/api/agent/import-csv")
async def agent_import_csv(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > 5_000_000:
        raise HTTPException(400, "CSV too large (max 5 MB).")
    tmp = JOBS_DIR / f"_studio_{uuid.uuid4().hex[:6]}.csv"
    tmp.write_bytes(data)
    try:
        res = agent_mod.import_studio_csv(str(tmp))
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "result": res, "dashboard": agent_mod.dashboard()}


app.mount("/files", StaticFiles(directory=str(JOBS_DIR)), name="files")
app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="static")
