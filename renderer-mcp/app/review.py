"""review_render: automated look-through and listen-through of a finished reel, readable over MCP.

 * runs the bundled renderer/check.py (layout, loudness, caption/audio sync, logo, end card, contact sheet, frames);
 * checks the speech pace per row from the saved TTS data (works with no extra permission);
 * transcribes the MP4's audio with ElevenLabs Scribe and compares it with what the voice was told to say (needs the
   `speech_to_text` permission on the ElevenLabs key; if missing, that one check is reported as skipped, nothing else fails);
 * reports how varied the shots' images are (same picture on many shots is flagged).
Everything is addressed by job_id; no caller path ever reaches the filesystem.
"""
import difflib, hashlib, json, logging, math, os, re, shutil, subprocess, sys, threading, time
from pathlib import Path
from typing import Callable
import httpx
from PIL import Image, ImageDraw
from .config import Config

log = logging.getLogger("renderer-mcp.review")
STT_MODEL = os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v2")
WER_PASS = 0.08          # share of spoken words the transcript may miss/replace before the listen-through fails
PACE_RANGE = (1.4, 3.6)  # words per second of speech, per row (Daniel runs ~2.5)
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


# ------------------------------------------------------------------ text helpers
def _two(n: int) -> str:
    return _ONES[n] if n < 20 else _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])


_ORD = dict(one="first", two="second", three="third", five="fifth", eight="eighth", nine="ninth", twelve="twelfth")


def _ordinal(words: str) -> str:
    head, sep, last = words.rpartition("-") if "-" in words.split(" ")[-1] else words.rpartition(" ")
    last = _ORD.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
    return f"{head}{sep}{last}"


def num_to_words(n: int, year: bool = True) -> str:
    """Spoken form of a whole number; 1100-2099 read as years ('eighteen oh three') unless year=False."""
    if year and (1100 <= n <= 2099 and n % 100 != 0 or 1100 <= n <= 1999 and n % 100 == 0):
        a, b = divmod(n, 100)
        return _two(a) + " " + ("hundred" if b == 0 else ("oh " + _ONES[b]) if b < 10 else _two(b))
    if n < 100: return _two(n)
    if n < 1000: return _ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + _two(n % 100))
    if n < 1_000_000: return num_to_words(n // 1000) + " thousand" + ("" if n % 1000 == 0 else " " + num_to_words(n % 1000))
    return str(n)


def norm_tokens(text: str) -> list[str]:
    """Lowercase words: digits spoken, punctuation and hyphens dropped, curly quotes straightened."""
    text = text.replace("’", "'").replace("‘", "'").replace("—", " ").replace("–", " ")
    text = re.sub(r"(\d),(\d{3})", r"\1\2", text)
    text = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: _ordinal(num_to_words(int(m.group(1)), year=False)), text)
    text = re.sub(r"\d+", lambda m: " " + num_to_words(int(m.group())) + " ", text)
    out = []
    for w in text.lower().split():
        w = re.sub(r"[^a-z0-9' ]", "", w.replace("-", ""))
        w = w.strip("'")
        if w: out.append(w)
    return out


def compare_transcript(reference: str, heard: str, ignore: set[str] = frozenset(), words_times: list | None = None) -> dict:
    """Word-level diff of what the voice was told to say (`reference`) against what a transcription heard.
    `ignore`: normalized tokens that are phonetic respellings (expected to differ)."""
    ref, hyp = norm_tokens(reference), norm_tokens(heard)
    sm = difflib.SequenceMatcher(a=ref, b=hyp, autojunk=False)
    issues, bad = [], 0
    for tag, a0, a1, b0, b1 in sm.get_opcodes():
        if tag == "equal": continue
        exp, got = ref[a0:a1], hyp[b0:b1]
        if exp and all(t in ignore for t in exp):
            continue   # respelled name: the transcript is expected to differ
        n = max(len(exp), len(got)) if tag == "replace" else len(exp) if tag == "delete" else len(got)
        bad += n
        issues.append(dict(kind={"replace": "different", "delete": "missing from audio", "insert": "extra in audio"}[tag],
                           expected=" ".join(exp), heard=" ".join(got), around=" ".join(ref[max(0, a0 - 4):a0] + ["…"] + ref[a1:a1 + 3])))
    wer = bad / max(1, len(ref))
    return dict(reference_words=len(ref), heard_words=len(hyp), word_error_rate=round(wer, 3), differences=issues[:25],
                differences_total=len(issues), ok=wer <= WER_PASS)


# ------------------------------------------------------------------ images
def dhash(im: Image.Image) -> int:
    g = im.convert("L").resize((9, 8), Image.LANCZOS); px = list(g.tobytes()); v = 0
    for r in range(8):
        for c in range(8): v = (v << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return v


def fingerprint(b: bytes) -> int:
    import io
    return dhash(Image.open(io.BytesIO(b)))


def group_same(hashes: dict[str, int], dist: int = 5) -> list[list[str]]:
    """Group keys whose 64-bit difference hashes are within `dist` bits (same picture at another size/crop/format)."""
    groups: list[list[str]] = []
    for k, h in hashes.items():
        for g in groups:
            if bin(hashes[g[0]] ^ h).count("1") <= dist: g.append(k); break
        else: groups.append([k])
    return groups


def image_variety(shots: list[tuple[str, str]], hashes: dict[str, int]) -> dict:
    """shots: [(label, image key)] in order. Returns counts and problems for repeated pictures."""
    if not shots: return dict(shots=0, distinct_images=0, repeated=[], ok=True, problems=[])
    key_group = {}
    for gi, g in enumerate(group_same(hashes)):
        for k in g: key_group[k] = gi
    use: dict[int, list[str]] = {}
    for label, key in shots: use.setdefault(key_group[key], []).append(label)
    n, d = len(shots), len(use)
    repeated = [dict(shots=v, count=len(v)) for v in use.values() if len(v) > 1]
    problems = []
    for r in repeated:
        if r["count"] > 2 and n >= 5: problems.append(f"the same picture is on {r['count']} shots ({', '.join(r['shots'][:6])})")
    if n >= 5 and d < math.ceil(0.6 * n):
        problems.append(f"only {d} different {'picture' if d == 1 else 'pictures'} across {n} shots; aim for a different, topical picture on almost every shot "
                        "(the article title page belongs on the end/outro row only)")
    return dict(shots=n, distinct_images=d, repeated=repeated, problems=problems, ok=not problems)


# ------------------------------------------------------------------ speech to text
def transcribe(key: str, path: Path, model: str = STT_MODEL) -> dict:
    """ElevenLabs speech-to-text. Returns {'text', 'words'} or raises PermissionError('speech_to_text') / RuntimeError."""
    last = None
    for m in (model, "scribe_v1") if model != "scribe_v1" else (model,):
        with open(path, "rb") as f:
            r = httpx.post("https://api.elevenlabs.io/v1/speech-to-text", headers={"xi-api-key": key},
                           data={"model_id": m, "language_code": "en", "timestamps_granularity": "word", "tag_audio_events": "false"},
                           files={"file": (path.name, f, "audio/mpeg")}, timeout=300)
        if r.status_code == 200:
            d = r.json(); return dict(text=d.get("text", ""), words=[w for w in d.get("words", []) if w.get("type", "word") == "word"], model=m)
        try: det = r.json().get("detail", {})
        except Exception: det = {}
        msg = det.get("message", "") if isinstance(det, dict) else str(det)
        if r.status_code in (401, 403) and ("permission" in msg.lower() or "speech_to_text" in msg):
            raise PermissionError("speech_to_text")
        last = f"ElevenLabs HTTP {r.status_code}: {msg[:160]}"
        if r.status_code not in (400, 404, 422): break   # try the older model only when the model id is the problem
    raise RuntimeError(last or "transcription failed")


# ------------------------------------------------------------------ the review
def _jpeg_bytes(path: Path, max_w: int, q: int) -> bytes:
    import io
    im = Image.open(path).convert("RGB")
    if im.width > max_w: im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
    b = io.BytesIO(); im.save(b, "JPEG", quality=q); return b.getvalue()


def _speech_pace(job: Path) -> dict:
    rows, bad = [], []
    for f in sorted((job / "tts").glob("r*.json")):
        try: d = json.loads(f.read_text(encoding="utf-8"))
        except Exception: continue
        n = len(norm_tokens(d.get("sent") or d.get("text", ""))); dur = float(d.get("dur") or 0)
        if not n or dur <= 0: continue
        wps = n / max(dur - 0.25, 0.3); rows.append(dict(row=f.stem[1:], words=n, seconds=round(dur, 2), words_per_second=round(wps, 2)))
        if not PACE_RANGE[0] <= wps <= PACE_RANGE[1]: bad.append(f"row {int(f.stem[1:])}: {wps:.1f} words/s")
    return dict(ok=not bad, rows=rows, detail="; ".join(bad) or f"{len(rows)} rows within {PACE_RANGE[0]}-{PACE_RANGE[1]} words/s")


def run_review(cfg: Config, job_id: str, eleven_key: str = "", stt: Callable[[str, Path], dict] | None = None) -> dict:
    """Blocking. Writes <job>/review/review.json and returns it. `stt` is injectable for tests."""
    job = cfg.jobs_dir / job_id
    meta = json.loads((job / "meta.json").read_text(encoding="utf-8"))
    video = job / meta["file"]; proj = job / "project.json"
    if not video.is_file() or not proj.is_file(): raise FileNotFoundError("render output is gone (the server may have recycled it); render again")
    out = job / "review"; shutil.rmtree(out, ignore_errors=True); out.mkdir()
    # 1. bundled self-check (does not need the key)
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(job), "LANG": "C.UTF-8"}
    pr = subprocess.run([sys.executable, str(cfg.renderer_dir / "check.py"), str(proj), "--out", str(out), "--video", str(video)],
                        cwd=job, capture_output=True, text=True, timeout=420, env=env)
    rep_f = out / "check" / "report.json"
    if not rep_f.exists(): raise RuntimeError("check.py failed: " + (pr.stdout + pr.stderr).strip()[-400:])
    rep = json.loads(rep_f.read_text(encoding="utf-8")); checks = rep["checks"]
    # 2. shots + image variety
    P = json.loads(proj.read_text(encoding="utf-8")); shots, hashes, names = [], {}, {}
    for sc in P["scenes"]:
        src = sc["source"]
        if src.get("type") == "quote": shots.append((sc["label"] + " (quote card)", None)); continue
        f = job / "images" / src["image"]
        if f.exists() and f.name not in hashes:
            try: hashes[f.name] = fingerprint(f.read_bytes())
            except Exception: pass
        if f.name in hashes: shots.append((sc["label"], f.name))
    var = image_variety([s for s in shots if s[1]], hashes)
    checks.append(dict(item="picture variety (no title page / one picture repeated across the reel)", ok=var["ok"],
                       detail="; ".join(var["problems"]) or f"{var['distinct_images']} different pictures across {var['shots']} image shots"))
    # 3. speech pace + 4. listen-through
    pace = _speech_pace(job); checks.append(dict(item="speech pace per row", ok=pace["ok"], detail=pace["detail"]))
    listen = dict(performed=False)
    try:
        if not eleven_key and stt is None: raise PermissionError("no ElevenLabs key configured on the server")
        mp3 = out / "audio_for_transcript.mp3"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3)], check=True, timeout=120)
        tr = (stt or (lambda k, p: transcribe(k, p)))(eleven_key, mp3)
        ref = " ".join(json.loads(f.read_text(encoding="utf-8")).get("sent", "") for f in sorted((job / "tts").glob("r*.json")))
        rep_map = {}
        try: rep_map = json.loads((job / "rep_elevenlabs.json").read_text(encoding="utf-8"))
        except Exception: pass
        ignore = {t for v in rep_map.values() for t in norm_tokens(str(v))} | {"".join(norm_tokens(str(v))) for v in rep_map.values()}
        cmp = compare_transcript(ref, tr["text"], ignore)
        listen = dict(performed=True, model=tr.get("model"), transcript=tr["text"], **cmp)
        checks.append(dict(item="listen-through: transcript of the audio matches the script the voice was given", ok=cmp["ok"],
                           detail=f"{cmp['word_error_rate']*100:.1f}% of {cmp['reference_words']} words differ" + (f"; first: {cmp['differences'][0]}" if cmp["differences"] else "")))
    except PermissionError as e:
        listen = dict(performed=False, skipped=("The ElevenLabs API key on the server lacks the speech_to_text permission; enable it in the ElevenLabs "
                      "dashboard (API keys > this key > Speech to Text) to turn on the audio-to-script check." if str(e) == "speech_to_text" else str(e)))
    except Exception as e:
        listen = dict(performed=False, skipped=f"transcription failed: {str(e)[:200]}")
    # 5. frames for the reviewer: mid frame of each shot + end card
    frames = sorted((out / "check" / "frames").glob("*_mid_t*.jpg")) + sorted((out / "check" / "frames").glob("endcard_t*.jpg"))
    result = dict(job_id=job_id, title=meta.get("title"), duration_seconds=meta.get("duration_seconds"), passed=all(c["ok"] for c in checks),
                  checks=checks, failed=[c["item"] for c in checks if not c["ok"]],
                  shots=[dict(shot=l, image=k) for l, k in shots], image_variety=var, speech_pace=pace["rows"], listen_through=listen,
                  frames=[f.name for f in frames], finished=time.time(),
                  note=("Automated review. It checks layout, loudness, caption/audio sync, logo, end card, picture variety, speech pace and "
                        + ("the audio transcript against the script. " if listen.get("performed") else "(audio transcript check skipped, see listen_through.skipped). ")
                        + "Pronunciation taste and picture relevance still need a human look and listen."))
    (out / "review.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def images_for_reply(cfg: Config, job_id: str, max_frames: int = 6) -> list[tuple[str, bytes]]:
    """(label, jpeg bytes): contact sheet first, then up to `max_frames` evenly spaced mid-shot frames (+ the end card)."""
    out = cfg.jobs_dir / job_id / "review"; res = []
    cs = out / "check" / "contact.jpg"
    if cs.exists(): res.append(("contact sheet (middle of every shot, then the end card; labels under each tile)", _jpeg_bytes(cs, 1620, 80)))
    fr = sorted((out / "check" / "frames").glob("*_mid_t*.jpg")); end = sorted((out / "check" / "frames").glob("endcard_t*.jpg"))
    if max_frames > 0 and fr:
        k = min(max_frames, len(fr)); pick = [fr[round(i * (len(fr) - 1) / max(1, k - 1))] for i in range(k)] if k > 1 else [fr[0]]
        for f in dict.fromkeys(pick + end[:1]):
            res.append((f"frame {f.stem}", _jpeg_bytes(f, 405, 72)))
    return res


class Reviews:
    """Background review jobs (one per job_id). Results persist in <job>/review/review.json, so repeat calls are free."""
    def __init__(self, cfg: Config):
        self.cfg = cfg; self.lock = threading.Lock(); self.state: dict[str, dict] = {}

    def start(self, job_id: str, key: str, force: bool = False) -> dict:
        with self.lock:
            st = self.state.get(job_id)
            if st and st["state"] == "running": return st
            f = self.cfg.jobs_dir / job_id / "review" / "review.json"
            if f.exists() and not force and not (st and st["state"] == "failed"):
                st = dict(state="done", result=json.loads(f.read_text(encoding="utf-8")), started=time.time()); self.state[job_id] = st; return st
            st = dict(state="running", started=time.time()); self.state[job_id] = st
        def work():
            try: st.update(state="done", result=run_review(self.cfg, job_id, key))
            except Exception as e:
                log.warning("review %s failed: %s", job_id, e); st.update(state="failed", error=str(e)[:500])
        threading.Thread(target=work, daemon=True).start(); return st
