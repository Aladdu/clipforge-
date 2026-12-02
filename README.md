# ClipForge

Turn any video URL into captioned short clips — **100% on your own PC**.
No API keys, no subscriptions, no uploads. Built for Windows.

```
URL  ->  download (yt-dlp)  ->  transcribe (Whisper, local)
     ->  score best moments  ->  cut + reframe 9:16 + burn subtitles
     ->  output/<job>/clips/clip_01.mp4 ...
```

## What it does

- Accepts **any URL** yt-dlp supports: YouTube, X/Twitter, Instagram, Vimeo,
  TikTok, direct `.mp4` links... plus **local files** (`python clip.py my.mp4`)
- Finds the best moments **offline** by scoring audio energy, speech pace,
  hook words ("secret", "mistake", "never"...), questions and laughter
- **Auto clip count** (default): makes as many good clips as the video allows —
  roughly one per 45s of source, quality-filtered, max 12. Set a number to override.
- Auto-edits on by default in the web UI: jump cuts + zoom punches, so clips
  feel edited rather than raw slices
- **Word-by-word subtitles** burned in, TikTok style: big bold uppercase,
  the spoken word highlighted in gold
- Reframes to vertical **9:16** (or 1:1 / 16:9 / original)
- Optional auto-edits: `--tighten` (jump-cuts silences), `--punch` (zoom
  punch-ins), plus automatic fade in/out and loudness normalization
- Re-running the same URL **reuses** the download + transcript (fast iteration)

---

## Bilingual subtitles + B-roll (for Telugu / regional podcasts)

Two optional upgrades turn a raw podcast slice into a more original, edited Short:

- **Bilingual subtitles** — native line on top (e.g. Telugu) + an English line
  below it. The English line comes from a second offline Whisper `translate`
  pass (any language → English). Toggle **"+ English line (bilingual)"** in the
  web UI, or pass `--bilingual` on the CLI.
- **B-roll cutaways** — automatically fetches **free, properly-licensed** images
  (Wikimedia Commons: public-domain / CC0 / CC BY) matched to the clip's topic
  and inserts 2–3 short full-screen cutaways over the talking audio, with soft
  fades. Every image is **credited** (author + license + link) in the SEO
  description and `seo.txt` — required for CC BY. Toggle **"B-roll images (free
  stock)"** in the web UI, or pass `--broll`.
- **Bilingual thumbnails** — for Indic languages the cover gets a bold native
  (e.g. Telugu) headline **plus a gold English line**, in one consistent style.
  The best hook line is auto-picked (your hook → otherwise the title; the English
  line comes from the closing quote or the translation).

```powershell
clip.bat "https://youtu.be/VIDEO" --lang te --model medium --num 0 ^
         --tighten --punch --bilingual --broll ^
         --hook "రాత్రి భోజనం స్కిప్ చేయండి" --quote "Skip dinner. Fast longer."
```

> **Important — Telugu accuracy needs a bigger model.** The small `base` model
> (all that fits in a 2 GB hosted box) **cannot transcribe Telugu reliably** — it
> often outputs wrong-script gibberish. On your own PC run **`--model medium`**
> (or `large-v3`) **`--lang te`** for accurate Telugu captions; the English
> translate line is usable even on `base`. B-roll, hook banner, closing card,
> SEO kit and thumbnail work regardless of model.
>
> **Memory note:** on a 2 GB host the web app renders B-roll clips at 720×1280
> (still sharp for Shorts) so the overlays + captions fit in RAM. On your PC it
> renders full 1080×1920. Thumbnails always come from the full-res source frame.
>
> **Originality / monetization:** B-roll + captions + a hook make a clip more
> transformative, but they do **not** guarantee YouTube monetization or virality,
> and you still need the rights to the source footage. Adding your own commentary
> or reaction is the strongest originality signal. See the copyright notes in the
> generated SEO kit.

---

## 🎯 Active-speaker focus

For multi-person podcasts, ClipForge can **detect who is talking and keep the
vertical crop centered on them**, smoothly panning when the speaker changes —
instead of a fixed center crop that often frames the table or empty space.

How it works (fully offline, no model download):
- Samples frames and detects faces (OpenCV Haar cascades, bundled with opencv).
- Tracks each face and measures **mouth motion synced to the speech audio** to
  decide who is talking; favors the larger/main face and sticks to the current
  speaker unless another clearly takes over.
- Builds a smooth horizontal crop path that follows the active speaker.

Toggle **"🎯 Focus on speaker"** in the web UI (on by default), or `--speaker-focus`
on the CLI. It applies to the full-screen **crop** layout on wide (16:9) sources.

> Best-effort visual heuristic, not a deep ASD model: it can occasionally pick
> the wrong person on tricky shots. When it isn't confident (no/one face, low
> detection rate, or a source already narrower than 9:16) it **falls back to a
> normal center crop** automatically. Needs `opencv-python-headless` (in
> requirements.txt).

---

## 🧠 Learning Agent (gets smarter with every video)

ClipForge can learn from your results instead of using fixed rules. It is a small,
**explainable feedback loop** — not a black box:

1. **Record** — every clip it makes is logged with its features (audio energy,
   speech pace, hook words, clean boundaries, length, punch, B-roll, title/hook,
   topic). This happens automatically (`--no-agent` to turn it off).
2. **Outcome** — you feed back **real performance**: views, average % viewed
   (retention), likes. Enter them in the web UI's *🧠 Learning Agent* panel, or
   import a **YouTube Studio CSV** export (it matches clips by title).
3. **Trend** — when online, it fetches popular recent videos for your niche
   (yt-dlp search ranked by views) and mines title/hook patterns + trending
   keywords. Offline? Paste trending titles you see.
4. **Learn** — it correlates each feature with performance and **nudges the
   clip-scoring weights**, remembers hook/title patterns that worked, and
   **recommends editing settings** (best length, whether punch/B-roll help).
   The next clips use what it learned.

**Web UI:** open the *🧠 Learning Agent* panel — see what it has learned, rate a
clip, fetch trends, or import a CSV. **CLI:**

```powershell
python agent.py dashboard                 # what it knows + recommendations
python agent.py trends --lang te --region IN --limit 25   # fetch trending (online)
python agent.py trends --paste "Title 1\nTitle 2"         # offline trending titles
python agent.py feedback --clip 3 --views 50000 --retention 72 --likes 1200
python agent.py import-csv "Studio export.csv"
python agent.py learn                     # recompute weights + patterns
```

> **Honest by design:** the agent learns **only from the data you give it** plus
> fetched trends. It **cannot see YouTube's algorithm**, and it does not guarantee
> views or income. With little or no data it keeps the sensible defaults (cold
> start); every adjustment is bounded and shown on the dashboard. Trending search
> needs internet; everything else works fully offline. Knowledge is stored in
> `agent_knowledge.db` (delete it to reset the agent).

---

## Web UI (the easy way)

**On Windows: double-click `setup.bat` once, then double-click `web.bat`.**
Your browser opens at http://localhost:8000 — paste a link, get clips.
Keep the black window open while using it; close it to stop the app.

Manual / other systems:
```powershell
pip install -r requirements.txt -r requirements-web.txt
uvicorn webapp:app --host 0.0.0.0 --port 8000
```
Open **http://localhost:8000** — paste a URL or upload a video, watch live
progress (Download → Transcribe → Analyze → Render), preview clips in the
browser and download them. Jobs run one at a time; the rest queue up.
Limits: 30 min per video, 500 MB uploads (change in `webapp.py`).

### Running on your own PC vs the hosted preview
Same app, same features — and your PC is actually **better**:
- **Download buttons work normally** (the Arena preview pane sandboxes
  downloads; your own browser has no such restriction).
- **8 GB RAM is plenty.** The app gates big models on *free* RAM, not total:
  `medium` appears only when ~3.5 GB is actually free, `large-v3` at ~6.5 GB.
  On an 8 GB PC, **"Better (small)" is the safe, recommended pick** (~1 GB);
  close browser tabs/other apps and `medium` may unlock for best Telugu
  accuracy. If a model still can't fit, the job auto-steps down to a smaller
  one instead of crashing, and the model is freed from RAM before rendering.
  First use of a model downloads it once (needs internet), then it's cached.
- **Telugu/Hindi captions render out of the box** — on Windows the app
  uses the built-in *Nirmala UI* font; thumbnails use *Nirmala* too.
- No job-size anxiety from a tiny sandbox: your disk keeps every job.
The included `agent_knowledge.db` carries over the trends already learned
here; `demo.mp4` powers the Demo button offline.

---

## Setup (Windows, one time)

**Easy way:** double-click **`setup.bat`**. It installs FFmpeg + Python 3.12
if missing, creates the venv with the right Python, and installs everything.
Then open a NEW terminal and use `clip.bat`. The manual steps are below.

### 1. Python 3.12 (recommended — NOT 3.14/3.15)
Use **Python 3.10 – 3.13**. Brand-new versions (3.14 / 3.15) are not supported
yet by `onnxruntime` (a faster-whisper dependency), so pip fails with
`no matching distributions ... onnxruntime`.

Easiest:
```powershell
winget install --id Python.Python.3.12
```
Or download 3.12 from <https://www.python.org/downloads/release/python-31210/>
and tick **"Add python.exe to PATH"** in the installer. Having other Python
versions installed too is fine — we pick 3.12 explicitly with `py -3.12`.

### 2. FFmpeg
Open PowerShell and run:
```powershell
winget install --id Gyan.FFmpeg
```
Then **close and reopen** the terminal and check:
```powershell
ffmpeg -version
```
(No winget? Grab a build from https://www.gyan.dev/ffmpeg/builds/ , unzip,
and add its `bin` folder to your PATH.)

### 3. Project dependencies
Open a terminal **inside the project folder**.

**Command Prompt (cmd)** — note it's `activate.bat`, NOT `Activate.ps1`:
```bat
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
```

**PowerShell:**
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
If PowerShell refuses to activate the venv, run this once and retry:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Check: `python --version` should now say **3.12.x**. If you recreated the
venv after a failed attempt, delete the old one first: `rmdir /s /q .venv`.
Tip: `clip.bat` activates the venv automatically, so day-to-day you don't
need to activate anything.

---

## Use it

```powershell
# 3 vertical clips, ~30s each, with subtitles:
python clip.py "https://www.youtube.com/watch?v=VIDEO_ID"

# 5 clips of ~45s, jump-cut silences + zoom punches:
python clip.py "https://youtu.be/VIDEO_ID" --num 5 --length 45 --tighten --punch

# a local file, keep the whole frame with blurred bars:
python clip.py "C:\Videos\podcast.mp4" --layout pad

# you pick the moment yourself:
python clip.py URL --start 1:20 --end 2:05

# login-only video (Instagram / private): close the browser first, then:
python clip.py URL --cookies-from-browser chrome
```
Or double-click-friendly: `clip.bat URL --num 3` (activates the venv for you).

Results land in `output\<job>\`:
```
output/yt-VIDEOID_ab12cd34/
  clips/clip_01.mp4      <- your clips (best first)
  clips/clip_01.jpg      <- thumbnails
  clips.json             <- scores, reasons, timestamps, transcript text
  transcript.srt         <- full subtitles of the source
  source.mp4             <- downloaded video (delete to save space)
```

**First run is slow** (downloads the Whisper model, ~150 MB for `base`).
After that, transcription runs at roughly 2-6x realtime on a normal CPU.

## All options

| Flag | Default | What it does |
|---|---|---|
| `--num N` | 0 (auto) | how many clips; 0 = as many good moments as fit |
| `--length S` | 30 | target clip seconds |
| `--min / --max` | 15 / 60 | clip length bounds |
| `--model` | base | `tiny` fastest ... `small`/`medium` better subtitles |
| `--device` | cpu | `cuda` if you have an NVIDIA GPU (much faster) |
| `--lang` | auto | force language: `en`, `hi`, `te`, ... |
| `--aspect` | 9:16 | `9:16`, `1:1`, `16:9`, `source` |
| `--layout` | crop | `crop` full-screen center crop, `pad` blurred bars |
| `--tighten` | off | jump-cut silent gaps > 0.6s |
| `--punch` | off | quick zoom every 6s |
| `--no-subs` | off | no subtitles |
| `--keep-case` | off | don't UPPERCASE captions |
| `--start / --end` | - | manual clip, e.g. `--start 1:20 --end 2:05` |
| `--cookies-from-browser` | - | `chrome`, `edge`, `firefox` for login-only videos |
| `--fresh` | off | ignore cached download/transcript |

## Troubleshooting

- **pip: `no matching distributions ... onnxruntime`** -> your Python is too
  new (3.14/3.15). Install 3.12 (`winget install --id Python.Python.3.12`),
  then `rmdir /s /q .venv` and `py -3.12 -m venv .venv`, activate, reinstall.
- **`Activate.ps1` seems to do nothing / `No module named 'numpy'`** -> you're
  in cmd, not PowerShell: use `.venv\Scripts\activate.bat`, or just `clip.bat`.
- **`py -3.12` not found right after installing** -> close the terminal, open
  a new one. Still missing? Use the full path instead:
  `"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -m venv .venv`
- **`ffmpeg not found`** -> step 2, then reopen the terminal.
- **YouTube says "sign in to confirm you're not a bot"** -> add
  `--cookies-from-browser chrome` (close Chrome first), or update yt-dlp:
  `pip install -U yt-dlp`.
- **Subtitles cut off people's heads / wrong framing** -> use `--layout pad`.
- **Slow transcription** -> `--model tiny`, or `--model small --device cuda`
  on an NVIDIA GPU.
- **Bad subtitle language** -> force it: `--lang en` (or `hi`, `te`, ...).
- **Weird words in captions** -> bigger model: `--model small`.

## Hack on it

- `analyze.py` -> `HOOK_WORDS` list + scoring weights: tune for your niche
- `subtitles.py` -> caption font, size, colors, position
- `render.py` -> the ffmpeg filter graph (edits live here)
- `pipeline.py` -> `run_pipeline()` is one function; a web UI can call it as-is

### Roadmap ideas
- [x] Local web UI (paste URL, watch progress, preview clips)
- [ ] Face-tracking smart crop (keep the speaker centered)
- [ ] Optional LLM highlight picking (paste an API key)
- [ ] Emoji/keyword stickers, b-roll, background music

> Only clip content you own or have the rights to reuse.
