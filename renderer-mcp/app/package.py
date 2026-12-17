"""Step 2: render a whole reel from a validated "render package" (rows of narration + images), with server-side ElevenLabs TTS.

Flow: validate (sync, inside the render_package call: text limits, character budget, every image downloaded + decoded)
      -> background job: per-row TTS (ElevenLabs Daniel by default) -> project.json for the vendored render.py -> render -> MP4.
No caller-supplied path ever reaches the filesystem: images are saved as img_NN.<ext>, audio as rNN.mp3, in a fresh job folder.
"""
import base64, binascii, importlib.util, io, ipaddress, json, logging, math, os, re, shutil, socket, subprocess, sys, threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlparse
import httpx
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from .config import Config
from .credits import normalize_credits
from . import renderer as R
from . import review as RV
from .tts_cache import TTSCache, cache_key
from .documentary import Graphic, compose, materialize_package
from .effect_catalog import EditorialEffect

log = logging.getLogger("renderer-mcp.package")
Image.MAX_IMAGE_PIXELS = 80_000_000

DANIEL = "onwK4e9ZLuTAKqWW03F9"           # ElevenLabs "Daniel - Steady Broadcaster" (the voice of fixtures/benson/tts_daniel)
VOICES = {"daniel": DANIEL}
MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_v4")
TTS_SEED, TTS_FORMAT = 1803, "mp3_44100_128"
TTS_VOICE_SETTINGS = {"stability": 0.65, "similarity_boost": 0.7}
MAX_ROWS, MAX_SHOTS_PER_ROW, MAX_IMAGES = 20, 4, 30
MAX_ROW_CHARS, MAX_IMAGE_BYTES, MAX_AUDIO_BYTES, MAX_DATA_URI_BYTES = 700, 15 * 2**20, 20 * 2**20, 2 * 2**20
FETCH_TIMEOUT, FETCH_BUDGET = 20, 120
WORD_TARGET = (230, 300)
STOP = set("a an the of in on at to for from with by into and or but as than that which who this its his her is are was".split())
MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down", "static")
Motion = Literal["zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down", "static"]


# ---------------------------------------------------------------- input schema
class FileRef(BaseModel):
    """A file ChatGPT attaches (openai/fileParams)."""
    model_config = ConfigDict(extra="allow")
    download_url: str = Field(description="Temporary download URL supplied by ChatGPT.")
    file_id: str = Field(description="ChatGPT file id.")
    mime_type: str | None = Field(default=None, description="MIME type, if known.")
    file_name: str | None = Field(default=None, description="Original file name, if known.")


class Quote(BaseModel):
    text: str = Field(description="Exact quote/excerpt shown on a dark-teal card (max 320 characters).")
    attribution: str = Field(default="", description="Source line under the quote (max 140 characters).")
    heading: str | None = Field(default=None, description="Optional small heading above the quote (max 40 characters).")


class Shot(BaseModel):
    graphic: Graphic | None = Field(default=None, description="Experimental documentary editorial graphic. Instead of image or quote; requires package.style=documentary.")
    effect: EditorialEffect | None = Field(default=None, description="Use archive_spotlight or custom_recipe on a static image; use graphic.effect for graphics.")
    at: str = Field(description="Phrase copied from this row's on-screen caption text; the shot starts just before it.")
    image: str | None = Field(default=None, description="Image reference (same forms as Row.image). Give image or quote.")
    quote: Quote | None = Field(default=None, description="Show a quote card instead of an image.")
    motion: Motion | None = Field(default=None, description="Camera move; default zoom_in (text_zoom for quotes).")


class Row(BaseModel):
    graphic: Graphic | None = Field(default=None, description="Experimental documentary editorial graphic. Instead of image or quote; requires package.style=documentary.")
    effect: EditorialEffect | None = Field(default=None, description="Use archive_spotlight or custom_recipe on a static image; use graphic.effect for graphics.")
    narration: str = Field(description="What the voice says for this row (one or two sentences).")
    caption: str | None = Field(default=None, description="On-screen caption text if it differs from the narration (e.g. '1803' vs 'eighteen oh three'). Normally omit.")
    image: str | None = Field(default=None, description="Main image: an https:// URL, 'file:<file_name>' or 'file:<index>' for a file in `files`, or a small data:image/...;base64 URI. Required unless `quote` is given.")
    quote: Quote | None = Field(default=None, description="Use a quote card as the main visual instead of an image.")
    motion: Motion | None = Field(default=None, description="Camera move for the main image: zoom_in (default), zoom_out, pan_left/right (needs a wide image), pan_up/down (needs a tall image), static.")
    extra_shots: list[Shot] = Field(default_factory=list, description="Up to 3 more shots within this row, each starting at a caption phrase.")
    audio: str | None = Field(default=None, description="Existing-audio override for this row (https URL or 'file:<name>' MP3/M4A/WAV). Skips TTS for the row; caption timing is then estimated.")


class Package(BaseModel):
    style: Literal["classic", "documentary"] = Field(default="classic", description="Opt-in documentary editorial graphics; classic packages remain unchanged.")
    title: str = Field(description="Article/reel title, shown on the end card (max 70 characters).")
    slug: str | None = Field(default=None, description="Short file-name slug, e.g. 'benson-skeptic'. Default: derived from title.")
    rows: list[Row] = Field(description="Ordered script rows (1-20). Aim for 230-300 words total (90-120 s).")
    voice: str = Field(default="daniel", description="'daniel' (default) or an ElevenLabs voice_id.")
    credits: str = Field(default="", description="Image credits for the end card (max ~300 characters; wrapped automatically).")
    end_card_url: str = Field(default="interpreterfoundation.org", description="URL shown on the end card.")
    series_line: str = Field(default="Interpreting Interpreter", description="Series line on the end card.")
    post_caption: str | None = Field(default=None, description="Social post caption (returned with the result).")
    nobreak: list[str] = Field(default_factory=list, description="Names that must never be split across caption lines (longest first).")
    pronunciations: dict[str, str] = Field(default_factory=dict, description="Word -> phonetic respelling for the voice, e.g. {'Asael': 'Ay-sul'}. Captions keep the normal spelling.")
    allow_repeated_images: bool = Field(default=False, description="Leave false. Only set true when Kyler has said the same picture really should repeat; otherwise a package that reuses one picture (e.g. the article title page) on many shots is rejected.")


class PackageError(ValueError):
    pass


# ---------------------------------------------------------------- helpers
def _tts_module(cfg: Config):
    spec = importlib.util.spec_from_file_location("tts_elevenlabs", cfg.renderer_dir / "tts_elevenlabs.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def slugify(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", s.lower()).strip("-")
    return (s[:60].strip("-") or "reel")


def chunk_caption(text: str, maxw: int = 6, nobreak: list[str] = ()) -> list[str]:
    toks = text.split(); phrases = []; cur = []
    for t in toks:
        cur.append(t)
        if re.search(r"[.,;:!?—–)]$", t) or t in ("—", "–"):
            phrases.append(cur); cur = []
    if cur: phrases.append(cur)
    out = []
    for ph in phrases:
        n = math.ceil(len(ph) / maxw); size = math.ceil(len(ph) / n); cuts = list(range(size, len(ph), size))
        for c in range(len(cuts)):   # don't end a caption on "and", "the", "of" ...: move the cut one word earlier
            k = cuts[c]
            if ph[k - 1].lower().strip(",.;:") in STOP and k - 1 > (cuts[c - 1] if c else 0) + 1: cuts[c] = k = k - 1
            low = [re.sub(r"\W", "", w).lower() for w in ph]
            for nb in nobreak:   # never cut inside a protected name
                q = [re.sub(r"\W", "", w).lower() for w in nb.split()]
                for a in range(len(ph) - len(q) + 1):
                    if low[a:a + len(q)] == q and a < k < a + len(q):
                        prev = cuts[c - 1] if c else 0; nxt = cuts[c + 1] if c + 1 < len(cuts) else len(ph)
                        cuts[c] = k = a if a > prev else (a + len(q) if a + len(q) < nxt else k)
        for a, b in zip([0] + cuts, cuts + [len(ph)]): out.append(ph[a:b])
    merged = []
    for ch in out:   # fold 1-word fragments into a neighbour when it stays short
        if merged and (len(ch) == 1 or len(merged[-1]) == 1) and len(merged[-1]) + len(ch) <= maxw + 1:
            merged[-1] = merged[-1] + ch
        else:
            merged.append(ch)
    return [" ".join(c) for c in merged]


def norm_words(s: str) -> list[str]:
    return [w for w in (re.sub(r"\W", "", x).lower() for x in s.split()) if w] if s else []


def phrase_in(words: list[str], phrase: list[str]) -> bool:
    return any(words[j:j + len(phrase)] == phrase for j in range(len(words)))


def wrap_lines(text: str, width: int) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        if len(cur) + len(w) + 1 > width and cur: out.append(cur); cur = w
        else: cur = (cur + " " + w).strip()
    if cur: out.append(cur)
    return out


# ---------------------------------------------------------------- fetching
class Fetcher:
    def __init__(self, cfg: Config, files: list[FileRef], sample_dir: Path, deadline: float):
        self.cfg = cfg; self.files = files; self.sample_dir = sample_dir; self.deadline = deadline
        self.allow_local = os.environ.get("ALLOW_LOCAL_FETCH") == "1"   # local tests only

    def _check_host(self, url: str):
        u = urlparse(url)
        if u.scheme != "https" and not (self.allow_local and u.scheme == "http"):
            raise PackageError("must be an https:// URL")
        if not u.hostname or u.username:
            raise PackageError("bad URL")
        try:
            infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            raise PackageError(f"host {u.hostname} does not resolve")
        for inf in infos:
            ip = ipaddress.ip_address(inf[4][0])
            if not ip.is_global and not (self.allow_local and ip.is_loopback):
                raise PackageError(f"host {u.hostname} is not a public address")

    def get_url(self, url: str, limit: int) -> tuple[bytes, str]:
        for _ in range(4):
            self._check_host(url)
            left = self.deadline - time.time()
            if left <= 1: raise PackageError("download time budget exhausted")
            with httpx.Client(timeout=min(FETCH_TIMEOUT, left), follow_redirects=False, headers={"User-Agent": "renderer-mcp/3 (+https://github.com/kyzabee-sudo/interpreter_summary; Interpreter Foundation reel renderer) python-httpx"}) as c:
                with c.stream("GET", url) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"]); continue
                    if r.status_code != 200: raise PackageError(f"HTTP {r.status_code}")
                    if int(r.headers.get("content-length") or 0) > limit: raise PackageError(f"larger than {limit // 2**20} MB")
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > limit: raise PackageError(f"larger than {limit // 2**20} MB")
                        if time.time() > self.deadline: raise PackageError("download timed out")
                    return bytes(buf), r.headers.get("content-type", "")
        raise PackageError("too many redirects")

    def resolve(self, ref: str, limit: int) -> bytes:
        ref = ref.strip()
        if ref.startswith("file:"):
            key = ref[5:].strip(); f = None
            if key.isdigit() and int(key) < len(self.files): f = self.files[int(key)]
            else: f = next((x for x in self.files if (x.file_name or "") == key or x.file_id == key), None)
            if not f: raise PackageError(f"no attached file named {key!r} (files: {[x.file_name or x.file_id for x in self.files]})")
            return self.get_url(f.download_url, limit)[0]
        if ref.startswith("data:"):
            m = re.match(r"^data:([\w/+.-]+);base64,(.*)$", ref, re.S)
            if not m: raise PackageError("data URI must be data:<mime>;base64,<data>")
            try: b = base64.b64decode(m.group(2), validate=False)
            except binascii.Error: raise PackageError("invalid base64")
            if len(b) > MAX_DATA_URI_BYTES: raise PackageError("base64 images are limited to 2 MB; use an https URL or an attached file")
            return b
        if ref.startswith("sample:"):   # built-in Benson fixture files (for tests / get_sample_package)
            name = ref[7:]
            p = (self.sample_dir / name).resolve()
            if self.sample_dir.resolve() not in p.parents or not p.is_file(): raise PackageError("unknown sample file")
            return p.read_bytes()
        if ref.startswith(("https://", "http://")):
            return self.get_url(ref, limit)[0]
        raise PackageError("use an https:// URL, file:<name>, file:<index>, or a data: URI")


def decode_image(b: bytes) -> tuple[str, tuple[int, int]]:
    try:
        im = Image.open(io.BytesIO(b)); fmt = im.format; size = im.size; im.verify()
    except Image.DecompressionBombError:
        raise PackageError("image has too many pixels (max 80 MP)")
    except Exception:
        raise PackageError("not a readable image")
    if fmt not in ("JPEG", "PNG", "WEBP"): raise PackageError(f"unsupported image type {fmt}; use JPEG, PNG or WebP")
    return {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt], size


# ---------------------------------------------------------------- job manager
class Jobs:
    def __init__(self, cfg: Config, store=None):
        self.cfg = cfg; self.store = store; self.lock = threading.Lock(); self.busy: str | None = None; self.jobs: dict[str, dict] = {}
        self.day = time.strftime("%Y-%m-%d"); self.chars_today = 0
        self.max_chars = int(os.environ.get("MAX_TTS_CHARS_PER_JOB", "3000"))
        self.max_day = int(os.environ.get("MAX_TTS_CHARS_PER_DAY", "15000"))

    def acquire(self, what: str) -> bool:
        with self.lock:
            if self.busy: return False
            self.busy = what; return True

    def release(self):
        with self.lock: self.busy = None

    def budget(self, chars: int):
        with self.lock:
            d = time.strftime("%Y-%m-%d")
            if d != self.day: self.day, self.chars_today = d, 0
            if self.chars_today + chars > self.max_day:
                raise PackageError(f"daily voice budget reached on this server ({self.chars_today}/{self.max_day} characters today)")
            self.chars_today += chars


def _voice_id(v: str) -> str:
    v = (v or "daniel").strip()
    if v.lower() in VOICES: return VOICES[v.lower()]
    if re.fullmatch(r"[A-Za-z0-9]{16,40}", v): return v
    raise PackageError(f"voice must be 'daniel' or an ElevenLabs voice_id, got {v!r}")


def validate(cfg: Config, jobs: Jobs, pkg: Package, files: list[FileRef]) -> dict:
    """Checks everything that can be checked before spending credits. Downloads images into a new job folder. Raises PackageError."""
    errs, warns = [], []
    if not pkg.title.strip() or len(pkg.title) > 70: errs.append("title: 1-70 characters")
    if not 1 <= len(pkg.rows) <= MAX_ROWS: errs.append(f"rows: 1-{MAX_ROWS} rows required (got {len(pkg.rows)})")
    if len(files) > MAX_IMAGES: errs.append(f"files: at most {MAX_IMAGES}")
    credits_text = normalize_credits(pkg.credits)   # the article title page is the Foundation's own: never "rights unverified"
    if len(credits_text) > 320: errs.append("credits: max 320 characters")
    credit_lines = wrap_lines(credits_text, 40)
    if len(credit_lines) > 8: errs.append("credits: too long for the end card (max 8 lines of ~40 characters)")
    if len(pkg.end_card_url) > 40 or len(pkg.series_line) > 40: errs.append("end_card_url / series_line: max 40 characters")
    if len(pkg.pronunciations) > 60 or any(len(k) > 40 or len(v) > 60 or not k.strip() for k, v in pkg.pronunciations.items()):
        errs.append("pronunciations: max 60 entries, short words only")
    try: voice = _voice_id(pkg.voice)
    except PackageError as e: errs.append(str(e)); voice = DANIEL
    if errs: raise PackageError("; ".join(errs))

    shots_all = [s for row in pkg.rows for s in [row, *row.extra_shots]]
    if sum(bool(s.effect or (s.graphic and (s.graphic.animation or s.graphic.effect))) for s in shots_all) > 2:
        raise PackageError("use at most two animated documentary scenes per video")
    chosen_effects = [s.effect or (s.graphic.effect if s.graphic else None) for s in shots_all]
    if sum(e is not None and e.name == "custom_recipe" for e in chosen_effects) > 1:
        raise PackageError("use at most one custom recipe per video")
    for shot in shots_all:
        if shot.effect and (pkg.style != "documentary" or shot.effect.name not in ("archive_spotlight", "custom_recipe") or
                            not shot.image or shot.graphic or shot.quote or shot.motion not in (None, "static")):
            raise PackageError("shot-level effect requires archive_spotlight or custom_recipe on a static image in documentary mode")
    try:
        pkg, graphic_labels = materialize_package(pkg, cfg.renderer_dir / "fonts" / "Montserrat-VariableFont_wght.ttf")
    except (ValueError, OSError) as e:
        raise PackageError(str(e)) from e

    tts = _tts_module(cfg); job_id = uuid.uuid4().hex; job = cfg.jobs_dir / job_id
    cfg.jobs_dir.mkdir(parents=True, exist_ok=True); R.cleanup_old_jobs(cfg); job.mkdir()
    try:
        if pkg.pronunciations: (job / "rep_elevenlabs.json").write_text(json.dumps(pkg.pronunciations, ensure_ascii=False), encoding="utf-8")
        rep, _ = tts.build_rep(str(job))
        rows, total_chars, total_words, refs = [], 0, 0, {}
        for i, r in enumerate(pkg.rows, 1):
            p = f"row {i}: "
            nar = " ".join(r.narration.split()); cap = " ".join((r.caption or r.narration).split())
            if not nar: errs.append(p + "narration is empty"); continue
            if len(nar) > MAX_ROW_CHARS: errs.append(p + f"narration is {len(nar)} characters (max {MAX_ROW_CHARS}; split the row)")
            if len(cap) > MAX_ROW_CHARS: errs.append(p + "caption too long")
            if not norm_words(cap): errs.append(p + "caption has no words")
            if bool(r.image) == bool(r.quote): errs.append(p + "give exactly one of image or quote")
            if len(r.extra_shots) > MAX_SHOTS_PER_ROW - 1: errs.append(p + f"at most {MAX_SHOTS_PER_ROW - 1} extra_shots")
            cw = [re.sub(r"\W", "", x).lower() for x in cap.split()]; last = -1   # same normalisation render.py uses for `at`
            for k, s in enumerate(r.extra_shots, 1):
                ph = norm_words(s.at)
                if not ph or not phrase_in(cw, ph): errs.append(p + f"extra_shots[{k}].at {s.at!r} is not in the row's caption text"); continue
                pos = next(j for j in range(len(cw)) if cw[j:j + len(ph)] == ph)
                if pos == 0: errs.append(p + f"extra_shots[{k}].at must not be the row's first words (that is the main shot)")
                if pos <= last: errs.append(p + f"extra_shots[{k}] must come later in the row than the previous shot")
                last = pos
                if bool(s.image) == bool(s.quote): errs.append(p + f"extra_shots[{k}]: give exactly one of image or quote")
            shots = [r, *r.extra_shots]
            def cue_matches(phrase):
                words = norm_words(phrase)
                return [j for j in range(len(cw)) if words and cw[j:j + len(words)] == words]
            for j, shot in enumerate(shots):
                anim = shot.graphic.animation if shot.graphic else None
                effect = shot.effect or (shot.graphic.effect if shot.graphic else None)
                if not (anim or effect):
                    continue
                lo = cue_matches(shot.at) if j else [-1]
                hi = cue_matches(shots[j + 1].at) if j + 1 < len(shots) else [len(cw)]
                phrases = effect.cues if effect else [anim.reveal_at] + ([anim.emphasis_at] if anim.emphasis_at else [])
                cues = [cue_matches(cue) for cue in phrases]
                positions = [lo, *cues, hi]
                if any(len(pos) != 1 for pos in positions) or any(a[0] >= b[0] for a, b in zip(positions, positions[1:])):
                    errs.append(p + "animation cues must be unique, ordered, and within the graphic shot or image shot")
                if r.audio:
                    warns.append(p + "animated scene uses estimated cues for uploaded audio; review sync in playback")
            for q in [r.quote] + [s.quote for s in r.extra_shots]:
                if q and (not q.text.strip() or len(q.text) > 320 or len(q.attribution) > 140 or len(q.heading or "") > 40):
                    errs.append(p + "quote: text 1-320, attribution <= 140, heading <= 40 characters")
            spoken, use = tts.spoken(nar, rep)
            chars = 0 if r.audio else len(spoken)
            total_chars += chars; total_words += len(nar.split())
            rows.append(dict(i=i, narration=nar, caption=cap, spoken=spoken, use=use, same=(r.caption is None or cap == nar), chars=chars, row=r))
            for ref in [r.image] + [s.image for s in r.extra_shots]:
                if ref: refs.setdefault(ref.strip(), None)
        if total_chars > jobs.max_chars:
            errs.append(f"voice text is {total_chars} characters; the per-job cap is {jobs.max_chars} (about 300 words)")
        if len(refs) > MAX_IMAGES: errs.append(f"at most {MAX_IMAGES} distinct images")
        if errs: raise PackageError("; ".join(errs))
        if not WORD_TARGET[0] <= total_words <= WORD_TARGET[1]:
            warns.append(f"{total_words} words total; the target for a 90-120 s reel is {WORD_TARGET[0]}-{WORD_TARGET[1]}")

        # --- download + decode every image / override audio (parallel, total time budget) ---
        fetch = Fetcher(cfg, files, cfg.fixture_dir, time.time() + FETCH_BUDGET)
        (job / "images").mkdir(); (job / "tts").mkdir()
        def grab_img(item):
            n, ref = item
            try:
                b = fetch.resolve(ref, MAX_IMAGE_BYTES); ext, size = decode_image(b)
                name = f"img_{n:02d}.{ext}"; (job / "images" / name).write_bytes(b)
                try: fp = RV.fingerprint(b)
                except Exception: fp = None
                return ref, dict(name=name, size=size, fp=fp, graphic_label=graphic_labels.get(ref)), None
            except PackageError as e: return ref, None, str(e)
            except Exception as e: return ref, None, f"download failed ({type(e).__name__})"
        def grab_audio(row):
            try:
                b = fetch.resolve(row["row"].audio, MAX_AUDIO_BYTES)
                f = job / "tts" / f"src{row['i']:02d}"; f.write_bytes(b)
                mp3 = job / "tts" / f"r{row['i']:02d}.mp3"
                pr = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-t", "60", "-ac", "1", "-ar", "44100", "-b:a", "128k", str(mp3)],
                                    capture_output=True, timeout=60)
                f.unlink(missing_ok=True)
                if pr.returncode != 0: return row["i"], "audio could not be decoded"
                return row["i"], None
            except PackageError as e: return row["i"], str(e)
            except Exception as e: return row["i"], f"audio download failed ({type(e).__name__})"
        with ThreadPoolExecutor(4) as ex:
            img_res = list(ex.map(grab_img, list(enumerate(refs.keys(), 1))))
            aud_res = list(ex.map(grab_audio, [r for r in rows if r["row"].audio]))
        for ref, info, err in img_res:
            if err: errs.append(f"image {ref[:90] + ('…' if len(ref) > 90 else '')}: {err}")
            else:
                refs[ref] = info
                if min(info["size"]) < 600: warns.append(f"image {info['name']} is only {info['size'][0]}x{info['size'][1]}; it will look soft")
        for i, err in aud_res:
            if err: errs.append(f"row {i} audio: {err}")
        if errs: raise PackageError("; ".join(errs))
        # --- picture variety: the same picture (e.g. the article title page) on most shots is almost always a mistake ---
        shot_refs = []
        for row in rows:
            r = row["row"]
            if r.image: shot_refs.append((f"row {row['i']} shot 1", r.image.strip()))
            for k, sh in enumerate(r.extra_shots, 2):
                if sh.image: shot_refs.append((f"row {row['i']} shot {k}", sh.image.strip()))
        hashes = {ref: info["fp"] for ref, info in refs.items() if info and info.get("fp") is not None}
        variety = RV.image_variety([(l, ref) for l, ref in shot_refs if ref in hashes], hashes)
        if variety["problems"]:
            msg = "picture variety: " + "; ".join(variety["problems"])
            if pkg.allow_repeated_images: warns.append(msg)
            else: raise PackageError(msg + ". Give each shot its own topical image (see search_images), or set allow_repeated_images only if Kyler asked for the repeat")
        elif variety["repeated"]: warns.append("some pictures repeat: " + "; ".join(", ".join(r["shots"]) for r in variety["repeated"]))
        effects = [{"row": i, "shot": j, **(s.effect or s.graphic.effect).model_dump(exclude_none=True)}
                   for i, row in enumerate(pkg.rows, 1) for j, s in enumerate([row, *row.extra_shots], 1)
                   if s.effect or (s.graphic and s.graphic.effect)]
        meta = dict(job_id=job_id, title=pkg.title.strip(), slug=slugify(pkg.slug or pkg.title), voice=voice, rows=len(rows),
                    editorial_effects=effects,
                    words=total_words, tts_chars=total_chars, warnings=warns, credit_lines=credit_lines, image_variety=variety)
        return dict(job=job, meta=meta, rows=rows, refs=refs, pkg=pkg)
    except Exception:
        shutil.rmtree(job, ignore_errors=True); raise


# ---------------------------------------------------------------- TTS
def row_cache_key(voice: str, spoken: str, prev: str | None, nxt: str | None) -> str:
    return cache_key(voice_id=voice, model_id=MODEL, output_format=TTS_FORMAT, seed=TTS_SEED, voice_settings=TTS_VOICE_SETTINGS,
                     text=spoken, previous_text=prev, next_text=nxt)


def eleven_tts(key: str, voice: str, text: str, prev: str | None, nxt: str | None) -> tuple[bytes, list, list, int]:
    body = {"text": text, "model_id": MODEL, "seed": TTS_SEED, "voice_settings": dict(TTS_VOICE_SETTINGS)}
    if prev: body["previous_text"] = prev
    if nxt: body["next_text"] = nxt
    last = None
    for attempt in range(3):
        try:
            r = httpx.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/with-timestamps?output_format={TTS_FORMAT}",
                           headers={"xi-api-key": key}, json=body, timeout=120)
        except httpx.HTTPError as e:
            last = f"network error {type(e).__name__}"; time.sleep(2 * (attempt + 1)); continue
        if r.status_code == 200:
            d = r.json(); al = d["alignment"]
            return (base64.b64decode(d["audio_base64"]), al["characters"],
                    list(zip(al["character_start_times_seconds"], al["character_end_times_seconds"])), int(r.headers.get("character-cost") or len(text)))
        try: msg = r.json().get("detail", {}); msg = msg.get("message") if isinstance(msg, dict) else str(msg)
        except Exception: msg = r.text[:200]
        last = f"ElevenLabs HTTP {r.status_code}: {msg}"
        if r.status_code not in (429, 500, 502, 503, 504): break
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(last)


def spoken_word_times(chars: list, times: list) -> list[tuple[float, float]]:
    out, st, en, cur = [], None, None, False
    for ch, (a, b) in zip(chars, times):
        if ch.isspace():
            if cur: out.append((st, en)); cur = False
        else:
            if not cur: st = a; cur = True
            en = b
    if cur: out.append((st, en))
    return out


def caption_times(row: dict, S: list[tuple[float, float]] | None, dur: float) -> list[tuple[float, float]]:
    """Timing for each on-screen caption word. Exact when the narration is the caption (respellings counted), else proportional."""
    C = row["caption"].split()
    if not S:   # override audio without timestamps: spread by character length over the clip
        lens = [len(w) + 1 for w in C]; tot = sum(lens); t0, t1 = 0.1, max(dur - 0.15, 0.3); out = []; acc = 0
        for L in lens:
            a = t0 + (t1 - t0) * acc / tot; acc += L; out.append((a, t0 + (t1 - t0) * acc / tot))
        return out
    if row["same"]:
        use = row["use"]; counts = []
        for w in C:
            m = re.match(r"^([^\w]*)(.*?)([^\w’']*)$", w); core = m.group(2)
            key = core if core in use else core.replace("’", "'") if core.replace("’", "'") in use else None
            counts.append(len(use[key].split()) if key else 1)
        if sum(counts) == len(S):
            out = []; k = 0
            for n in counts: out.append((S[k][0], S[k + n - 1][1])); k += n
            return out
    out = []; n, m = len(C), len(S)
    for j in range(n):
        a = min(m - 1, j * m // n); b = max(a, min(m - 1, (j + 1) * m // n - 1)); out.append((S[a][0], S[b][1]))
    return out


# ---------------------------------------------------------------- project + render
def _source(ref_or_quote, refs, motion):
    if isinstance(ref_or_quote, Quote):
        q = ref_or_quote
        return {"type": "quote", "text": q.text, "attr": q.attribution, "head": q.heading}, "text_zoom" if motion in (None, "zoom_in") else motion
    name = refs[ref_or_quote.strip()]["name"]; mv = motion or "zoom_in"
    t = "hpan" if mv in ("pan_left", "pan_right") else "vpan" if mv in ("pan_up", "pan_down") else "cover"
    return {"type": t, "image": name}, mv


def build_project(cfg: Config, v: dict, fallback: set) -> Path:
    job, meta, pkg = v["job"], v["meta"], v["pkg"]; scenes = []; script = []
    for row in v["rows"]:
        r = row["row"]; script.append(chunk_caption(row["caption"], nobreak=pkg.nobreak))
        shots = [(None, r.quote or r.image, r.motion)] + [(s.at, s.quote or s.image, s.motion) for s in r.extra_shots]
        for k, (at, what, motion) in enumerate(shots):
            shot = [r, *r.extra_shots][k]
            label = f"row {row['i']} shot {k + 1}"
            src, mv = _source(what, v["refs"], motion)
            if label in fallback: src = {"type": "cover", "image": src["image"]}; mv = "zoom_in"
            sc = {"row": row["i"], "source": src, "move": mv, "label": label}
            if at: sc["at"] = " ".join(norm_words(at))
            anim = shot.graphic.animation if shot.graphic else None
            if anim:
                sc["documentary_animation"] = {"reveal_at": " ".join(norm_words(anim.reveal_at))}
                if anim.emphasis_at:
                    sc["documentary_animation"]["emphasis_at"] = " ".join(norm_words(anim.emphasis_at))
                sc["hard"] = True
            else:
                effect = shot.effect or (shot.graphic.effect if shot.graphic else None)
                if effect:
                    geo = {}
                    if shot.graphic and effect.name in ("timeline_steps", "quote_underline", "quote_isolate"):
                        compose(shot.graphic, cfg.renderer_dir / "fonts" / "Montserrat-VariableFont_wght.ttf", geo)
                    if effect.region:
                        geo["region"] = effect.region
                    if effect.steps:
                        geo["steps"] = [step.model_dump() for step in effect.steps]
                    if shot.effect:
                        sc["move"] = "static"
                    sc["documentary_effect"] = {"name": effect.name, "cues": [" ".join(norm_words(c)) for c in effect.cues],
                                                "geometry": geo, "image_source": bool(shot.effect)}
                    sc["hard"] = True
                elif scenes and (scenes[-1].get("documentary_animation") or scenes[-1].get("documentary_effect")):
                    sc["hard"] = True
            scenes.append(sc)
    title_lines = wrap_lines(meta["title"], 24)[:3]
    P = {"output_name": "video", "post_caption": pkg.post_caption or f"Interpreting Interpreter: {meta['title']}",
         "script": script, "tts_dir": "tts", "images_dir": "images", "title": title_lines, "url": pkg.end_card_url,
         "series_line": pkg.series_line, "credits": meta["credit_lines"], "nobreak": sorted(pkg.nobreak, key=len, reverse=True)[:40],
         "settings": {"logo": str((cfg.renderer_dir / "assets" / "interpreter_logo.png").resolve())}, "cards": {}, "scenes": scenes}
    out = job / "project.json"; out.write_text(json.dumps(P, ensure_ascii=False, indent=1), encoding="utf-8"); return out


def run_job(cfg: Config, jobs: Jobs, v: dict, eleven_key: str):
    job, meta = v["job"], v["meta"]; st = jobs.jobs[meta["job_id"]]
    t0 = time.time()
    try:
        # ---- TTS (reuse cached narration when voice, model, settings, spoken text and neighbouring rows are unchanged) ----
        st.update(state="voice", progress=0.02); used = 0; rows = v["rows"]; hits = misses = 0
        cache = TTSCache(jobs.store)
        st.update(tts_cache_hits=0, tts_cache_misses=0)
        for n, row in enumerate(rows):
            i = row["i"]; mp3 = job / "tts" / f"r{i:02d}.mp3"
            if row["row"].audio:
                S = None
            else:
                prev = rows[n - 1]["spoken"] if n > 0 else None; nxt = rows[n + 1]["spoken"] if n + 1 < len(rows) else None
                ck = row_cache_key(meta["voice"], row["spoken"], prev, nxt)
                cached = cache.get(ck, mp3)
                if cached is not None:
                    chars, times = cached["characters"], [tuple(t) for t in cached["times"]]; hits += 1
                    log.info("package job %s row %d: reused cached narration %s", meta["job_id"], i, ck[:12])
                else:
                    misses += 1
                    if not eleven_key: raise RuntimeError("The server has no ElevenLabs key configured.")
                    jobs.budget(row["chars"])   # daily voice budget counts only newly synthesized characters
                    audio, chars, times, cost = eleven_tts(eleven_key, meta["voice"], row["spoken"], prev, nxt)
                    mp3.write_bytes(audio); used += cost
                S = spoken_word_times(chars, times)
                st.update(tts_chars_used=used, tts_cache_hits=hits, tts_cache_misses=misses)
            dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp3)], text=True))
            ct = caption_times(row, S, dur); words = row["caption"].split()
            gc, gt = [], []
            for w, (a, b) in zip(words, ct):
                for ch in w: gc.append(ch); gt.append([a, b])
                gc.append(" "); gt.append([b, b])
            (job / "tts" / f"r{i:02d}.json").write_text(json.dumps({"text": row["caption"], "rep": {}, "sent": row["spoken"],
                "voice": meta["voice"], "model": MODEL, "ts": {"graph_chars": gc[:-1], "graph_times": gt[:-1]}, "dur": dur}, ensure_ascii=False), encoding="utf-8")
            if not row["row"].audio and cached is None:
                cache.put(ck, mp3, {"characters": list(chars), "times": [list(t) for t in times], "dur": dur,
                                   "sent": row["spoken"], "voice": meta["voice"], "model": MODEL})
            st.update(rows_voiced=n + 1, progress=round(0.02 + 0.28 * (n + 1) / len(rows), 3))
        # ---- timeline dry run; pans that do not fit fall back to a zoom ----
        st.update(state="layout"); fallback = set(); out = job / "out"
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(job), "LANG": "C.UTF-8"}
        for _ in range(MAX_ROWS * MAX_SHOTS_PER_ROW):
            proj = build_project(cfg, v, fallback)
            pr = subprocess.run([sys.executable, str(cfg.renderer_dir / "render.py"), str(proj), "--out", str(out), "--dry"],
                                cwd=job, capture_output=True, text=True, timeout=120, env=env)
            if pr.returncode == 0: break
            msg = (pr.stdout + pr.stderr).strip().splitlines()[-1:] or ["?"]
            m = re.search(r"(row \d+ shot \d+): pan (travel|path)", msg[0])
            if m and m.group(1) not in fallback:
                fallback.add(m.group(1)); meta["warnings"].append(f"{m.group(1)}: image not wide/tall enough for that pan, used zoom_in instead"); continue
            raise RuntimeError("layout failed: " + msg[0][:300])
        tl = json.loads((out / "timeline.json").read_text()) if (out / "timeline.json").exists() else {}
        # ---- render ----
        st.update(state="rendering", progress=0.32, video_seconds=round(tl.get("total", 0), 1))
        nj = max(1, cfg.render_jobs)
        p = subprocess.Popen([sys.executable, str(cfg.renderer_dir / "render.py"), str(proj), "--out", str(out), "--name", "video", "--jobs", str(nj)],
                             cwd=job, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        lines = []; done = 0
        for line in p.stdout:
            lines.append(line.rstrip())
            if line.startswith("part "): done += 1; st["progress"] = round(0.32 + 0.6 * done / nj, 3)
            if time.time() - t0 > cfg.render_timeout * 2: p.kill()
        rc = p.wait(); (job / "render.log").write_text("\n".join(lines), encoding="utf-8")
        mp4 = out / "video.mp4"
        if rc != 0 or not mp4.exists(): raise RuntimeError("render failed: " + " | ".join(lines[-6:])[:400])
        final = job / f"{meta['slug']}.mp4"; shutil.move(str(mp4), final); shutil.rmtree(out, ignore_errors=True)
        info = R._probe(final)
        meta.update(file=final.name, **info, render_seconds=round(time.time() - t0, 1), tts_chars_used=used,
                    tts_cache_hits=hits, tts_cache_misses=misses)
        (job / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        if jobs.store is not None: jobs.store.upload_job(job, meta["job_id"], final.name)  # best effort; links then survive scale-to-zero
        st.update(state="done", progress=1.0, result=info, finished=time.time())
        log.info("package job %s done: %.1fs video, %d chars, tts cache %d hit/%d miss, %.0fs", meta["job_id"], info["duration_seconds"], used, hits, misses, time.time() - t0)
    except Exception as e:
        log.warning("package job %s failed: %s", meta["job_id"], e)
        st.update(state="failed", error=str(e)[:600], finished=time.time())
    finally:
        jobs.release()

