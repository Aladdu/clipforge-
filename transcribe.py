"""Local speech-to-text with faster-whisper. Runs fully offline after the
one-time model download. Produces word-level timestamps (needed for captions).
Optional bilingual mode adds an offline English translation pass."""
import json
import subprocess

import numpy as np

from utils import log, fmt_ts, probe_duration, die


def decode_audio_array(path, sr=16000):
    """Decode any media file to mono float32 @ 16kHz using ffmpeg.
    (We feed whisper a raw array so we don't depend on PyAV version quirks.)"""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn",
         "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0 or not proc.stdout:
        die("could not decode audio from the video (is the file valid?)")
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def _srt_time(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        s, ms = s + 1, 999
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segments, path):
    lines = []
    for i, seg in enumerate(segments, 1):
        lines += [str(i), f"{_srt_time(seg['start'])} --> {_srt_time(seg['end'])}",
                  seg["text"].strip(), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def transcribe(source, job_dir, model_size="base", device="cpu", language=None, fresh=False,
               bilingual=False):
    """Return {language, words:[{start,end,word}], segments:[...], en_segments?}.

    bilingual=True runs a second offline pass with whisper task='translate'
    (any language -> English) and stores it as 'en_segments' for the 2nd line.
    """
    cache = job_dir / "transcript.json"
    cached = None
    if cache.exists() and not fresh:
        cached = json.loads(cache.read_text(encoding="utf-8"))
        have_en = cached.get("en_segments") is not None or cached.get("language") == "en"
        if not bilingual or have_en:
            log("    reusing previous transcript (use --fresh to redo)")
            return cached
        log("    transcript cached; adding the English translation pass...")

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        die("faster-whisper is not installed. Run:  pip install -r requirements.txt")

    compute = "int8" if device == "cpu" else "float16"
    log(f"    loading whisper model '{model_size}' ({device})... first run downloads it")
    # Low-RAM safety net: if the model can't fit in memory, step down a size
    # instead of crashing the whole job (8 GB PCs often have only ~3 GB free).
    _ladder = ["large-v3", "medium", "small", "base", "tiny"]
    model = None
    while model is None:
        try:
            model = WhisperModel(model_size, device=device, compute_type=compute)
        except Exception as e:
            msg = str(e).lower()
            if ("memory" in msg or "alloc" in msg or "bad_alloc" in msg) and model_size in _ladder:
                smaller = _ladder[_ladder.index(model_size) + 1:]
                if smaller:
                    log(f"    not enough RAM for '{model_size}' — falling back to '{smaller[0]}'")
                    model_size = smaller[0]
                    continue
            raise

    duration = probe_duration(source)
    audio = decode_audio_array(source)

    # If we already have the native transcript cached, reuse it and only add EN.
    if cached is not None:
        words, segments = cached["words"], cached["segments"]
        detected = cached.get("language", "?")
    else:
        log(f"    transcribing {fmt_ts(duration)} of audio...")

        def run_pass(vad):
            segments_iter, info = model.transcribe(
                audio, word_timestamps=True, vad_filter=vad, language=language,
                condition_on_previous_text=False,
            )
            log(f"    detected language: {info.language} (p={info.language_probability:.2f})")
            words, segments = [], []
            next_report = 30.0
            for seg in segments_iter:
                segments.append({"start": seg.start, "end": seg.end, "text": seg.text.strip()})
                for w in (seg.words or []):
                    token = w.word.strip()
                    if token:
                        words.append({"start": round(w.start, 3), "end": round(w.end, 3), "word": token})
                if seg.end >= next_report:
                    log(f"    transcribed up to {fmt_ts(seg.end)} / {fmt_ts(duration)}")
                    next_report += 30.0
            return words, segments, info

        words, segments, info = run_pass(vad=True)
        if not words and duration > 5:
            log("    no speech found with the voice filter - retrying without it (music/singing?)...")
            words, segments, info = run_pass(vad=False)
        detected = info.language

    transcript = {"language": detected, "words": words, "segments": segments}

    # ---- offline English translation pass (for the bilingual 2nd line) ----
    if bilingual and detected != "en":
        log("    translating to English (offline whisper 'translate' pass)...")
        en_segments = []
        try:
            seg_iter, _ = model.transcribe(
                audio, task="translate", vad_filter=True, language=language,
                condition_on_previous_text=False,
            )
            for seg in seg_iter:
                txt = seg.text.strip()
                if txt:
                    en_segments.append({"start": seg.start, "end": seg.end, "text": txt})
        except Exception as e:
            log(f"    translation pass failed ({e}); English line will be skipped")
        transcript["en_segments"] = en_segments
        log(f"    English translation: {len(en_segments)} segments")
    elif bilingual and detected == "en":
        transcript["en_segments"] = segments  # already English

    cache.write_text(json.dumps(transcript, ensure_ascii=False, indent=1), encoding="utf-8")
    write_srt(segments, job_dir / "transcript.srt")
    log(f"    done: {len(words)} words, {len(segments)} segments")
    # Free the model NOW so ffmpeg rendering gets the RAM back (8 GB PCs).
    del model
    import gc
    gc.collect()
    return transcript
