#!/usr/bin/env python3
"""Faceless narrated short-video renderer (1080x1920, 30 fps).

Generic port of the Benson v5 renderer (render_v5.py). Everything article-specific
lives in a project JSON (see README.md and the Benson example in the handoff inbox).

Usage (run from anywhere; paths in the project file are relative to the project file):
  python render.py PROJECT.json --out OUTDIR            # full render: video + narration + mux + caption txt
  python render.py PROJECT.json --out OUTDIR --dry      # timeline only (OUTDIR/timeline.json)
  python render.py PROJECT.json --out OUTDIR --preview [t1 t2 ...]   # still frames to OUTDIR/preview/
  python render.py PROJECT.json --out OUTDIR --jobs 4   # parallel render workers (default: cpu count, max 8)

Inputs per row i (1-based): TTS_DIR/rNN.mp3 and TTS_DIR/rNN.json, where the json is
{"text": <caption text of the row>, "rep": {word: spoken/IPA replacement}, "ts": {"graph_chars": [...],
"graph_times": [[start, end], ...]}} as written by tts_xai.py.
"""
import argparse, glob, json, math, os, re, shutil, subprocess, sys
from multiprocessing import Pool
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
if os.environ.get('FFMPEG_DIR'):  # optional: folder holding ffmpeg(.exe)/ffprobe(.exe)
    os.environ['PATH'] = os.environ['FFMPEG_DIR'] + os.pathsep + os.environ['PATH']
W, H, FPS = 1080, 1920, 30
BW, BH = 1350, 2400            # working canvas (frames are resized down to W x H)

DEFAULTS = dict(
    gap=0.12, crossfade=0.35, caption_y=1275, end_hold=0.4, endcard=3.0,
    zoom_rate=0.012, text_zoom_rate=0.006, pan_speed=24,
    crf=20, preset='medium',
    brand=[16, 52, 57], brand_top=[22, 66, 72], brand_bot=[8, 26, 30], brand_deep=[8, 28, 32],
    ink=[245, 242, 235], ink_dim=[186, 210, 208], ink_head=[212, 196, 150],
    logo=os.path.join(HERE, 'assets', 'interpreter_logo.png'),
    logo_size=150, logo_margin_right=36, logo_bottom=1770,
    caption_max_width=880, caption_min_dur=1.0, caption_tail=0.25, caption_snap=0.3,
    caption_font_max=64, caption_font_min=48,
    lead_in=0.12,  # a phrase-triggered shot starts this many seconds before the named word
    audio_bitrate='160k',
)
STOP = set('a an the of in on at to for from with by into and or but as than that which who this its his her is are was'.split())

def is_small_word(w):
    """True when `w` (ignoring case and surrounding punctuation/quotes) is an article/preposition/conjunction from STOP."""
    return re.sub(r"^\W+|\W+$", '', w.replace('\u00a0', ' ')).lower() in STOP

def ends_on_small_word(line):
    ws = line.split()
    return bool(ws) and is_small_word(ws[-1])

def split_caption(ws, textlen, mw, hard_w=None):
    """Choose a 2-line split of the words `ws` (a protected name joined with NBSP counts as one word).
    Line 1 never ends on a small word (a/an/the/and/at/of/...) when any other split is available.
    Returns (lines, fits) or None (fewer than 2 words). `fits` is True when the chosen split (incl. a 200 px penalty
    for a 1-word line) is within `mw`. With `hard_w` (last-resort font size) a non-dangling split that is merely
    inside the frame (<= hard_w) is still preferred over a dangling one."""
    cands = []
    for s in range(1, len(ws)):
        a, b = ' '.join(ws[:s]), ' '.join(ws[s:]); w = max(textlen(a), textlen(b))
        cands.append((w + (200 if s == 1 or s == len(ws) - 1 else 0), w, is_small_word(ws[s - 1]), [a, b]))
    if not cands: return None
    good = [c for c in cands if not c[2]]
    if good:
        best = min(good, key=lambda c: c[0])
        if best[0] <= mw: return best[3], True
        if hard_w is not None:
            inside = [c for c in good if c[1] <= hard_w]
            if inside: return min(inside, key=lambda c: c[0])[3], False
        return best[3], False
    return min(cands, key=lambda c: c[0])[3], False

FONT_DIR = os.path.join(HERE, 'fonts')
MONT = os.path.join(FONT_DIR, 'Montserrat-VariableFont_wght.ttf')
SERIF = os.path.join(FONT_DIR, 'EBGaramond-VariableFont_wght.ttf')
SERIFI = os.path.join(FONT_DIR, 'EBGaramond-Italic-VariableFont_wght.ttf')
_fc = {}
def mont(sz, w='ExtraBold'):
    k = ('m', sz, w)
    if k not in _fc:
        f = ImageFont.truetype(MONT, sz); f.set_variation_by_name(w); _fc[k] = f
    return _fc[k]
def serif(sz, it=False):
    k = ('s', sz, it)
    if k not in _fc:
        f = ImageFont.truetype(SERIFI if it else SERIF, sz)
        try: f.set_variation_by_name('Medium')
        except Exception: pass
        _fc[k] = f
    return _fc[k]

def ffprobe_dur(p):
    return float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', p]))

def tup(x): return tuple(int(v) for v in x)

def effect_renderer():
    import importlib.util
    spec = importlib.util.spec_from_file_location("interpreter_editorial_motion", os.path.join(HERE, "editorial_motion.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# These coordinates match app.documentary's fully revealed approval still.
DOC_BG = (12, 39, 44)
DOC_GOLD = (226, 201, 142)
DOC_RIGHT = (551, 344, 1005, 1192)
DOC_HIGHLIGHTS = ((100, 1038, 504, 1152), (576, 1038, 980, 1152))
DOC_PANEL = (24, 60, 65)
DOC_CAPTION_Y = 1395

def documentary_frame(base, now, reveal, emphasis=None):
    """Mask parts of the approval still until their approved word cues."""
    def progress(at, seconds):
        if at is None:
            return 1.
        t = min(max((now - at) / seconds, 0.), 1.)
        return t * t * (3 - 2 * t)
    r, h = progress(reveal, .50), progress(emphasis, .32)
    if r == h == 1:
        return base
    out = base.copy()
    d = ImageDraw.Draw(out)
    for x0, y0, x1, y1 in DOC_HIGHLIGHTS:
        hide = min(x1, round(x0 + (x1 - x0) * h))
        if hide < x1:
            d.rectangle((hide, y0, x1, y1), fill=DOC_PANEL)
    if r < 1:
        x0, y0, x1, y1 = DOC_RIGHT
        edge = round(x0 + (x1 - x0) * r)
        d.rectangle((edge, y0, x1, y1), fill=DOC_BG)
        if r > 0:
            d.line((edge, y0 + 5, edge, y1 - 5), fill=DOC_GOLD, width=4)
    return out

class Project:
    def __init__(self, path):
        self.path = os.path.abspath(path); self.dir = os.path.dirname(self.path)
        P = json.load(open(self.path, encoding='utf-8'))
        self.P = P
        c = dict(DEFAULTS); c.update(P.get('settings', {})); self.c = c
        self.script = P['script'] if isinstance(P['script'], list) else json.load(open(self.rel(P['script']), encoding='utf-8'))
        self.tts_dir = self.rel(P.get('tts_dir', 'tts'))
        self.images_dir = self.rel(P.get('images_dir', 'images'))
        self.title = P.get('title', [])
        if isinstance(self.title, str): self.title = [self.title]
        self.credits = P.get('credits', [])
        self.url = P.get('url', 'interpreterfoundation.org')
        self.series = P.get('series_line', 'Interpreting Interpreter')
        self.nobreak = P.get('nobreak', [])
        self.extra_counts = P.get('spoken_word_counts', {})
        self.merge = P.get('merge_captions', [])
        self.cards = P.get('cards', {})
        self.logo_path = self.rel(c['logo']) if not os.path.isabs(c['logo']) else c['logo']
        self.LOGO = Image.open(self.logo_path).convert('RGBA')
        self._dark = {}; self._capc = {}; self._end = None
        self.build_rows(); self.build_scenes(); self.build_caps(); self.build_logo()

    def rel(self, p):
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(self.dir, p))
    def img(self, p):
        q = os.path.join(self.images_dir, p)
        return q if os.path.exists(q) else self.rel(p)

    # ---------- timing ----------
    def build_rows(self):
        rows = []; t = 0.0; c = self.c
        for i in range(1, len(self.script) + 1):
            d = json.load(open(os.path.join(self.tts_dir, f'r{i:02d}.json'), encoding='utf-8'))
            sw = spoken_words(d); rep = d.get('rep', {})
            words = []; k = 0
            for w in d['text'].split():
                core = re.sub(r"^[^\w]+|[^\w’']+$", "", w).replace('’', "'")
                if core in rep: n = len(rep[core].split())
                elif core in self.extra_counts: n = int(self.extra_counts[core])
                elif w.rstrip(',.;:') in self.extra_counts: n = int(self.extra_counts[w.rstrip(',.;:')])
                else: n = 1
                seg = sw[k:k + n]
                if not seg: raise SystemExit(f'align fail row {i} word {w!r} k={k} spoken={len(sw)}')
                k += n; words.append((w, seg[0][1] + t, seg[-1][2] + t))
            if k != len(sw): print('WARN align', i, 'k', k, 'spoken', len(sw), [x[0] for x in sw[k:]])
            dd = ffprobe_dur(os.path.join(self.tts_dir, f'r{i:02d}.mp3'))
            rows.append(dict(i=i, start=t, dur=dd, words=words)); t += dd + c['gap']
        self.rows = rows
        self.SPEECH_END = t - c['gap']
        self.ENDSTART = self.SPEECH_END + c['end_hold']
        self.TOTAL = self.ENDSTART + c['endcard']

    def at(self, r, phrase):
        ws = [re.sub(r'\W', '', w[0]).lower() for w in r['words']]; p = phrase.lower().split()
        for j in range(len(ws)):
            if ws[j:j + len(p)] == p: return r['words'][j][1] - self.c['lead_in']
        raise SystemExit(f'phrase not found in row {r["i"]}: {phrase!r}')

    # ---------- backgrounds / sources ----------
    def darkbg(self, size=None):
        w, h = size or (BW, BH)
        top = np.array(self.c['brand_top'], dtype=np.float32); bot = np.array(self.c['brand_bot'], dtype=np.float32)
        t = np.linspace(0, 1, h, dtype=np.float32)[:, None]
        col = (top * (1 - t) + bot * t).astype(np.uint8)
        return Image.fromarray(np.repeat(col[:, None, :], w, axis=1), mode='RGB')
    def dark_cached(self, size=None):
        key = size or (BW, BH)
        if key not in self._dark: self._dark[key] = self.darkbg(key)
        return self._dark[key].copy()

    def cover_base(self, path, cx=0.5, cy=0.5, box=None):
        im = Image.open(path).convert('RGB')
        if box:
            w, h = im.size; im = im.crop((int(w * box[0]), int(h * box[1]), int(w * box[2]), int(h * box[3])))
        iw, ih = im.size; s = max(BW / iw, BH / ih)
        rw, rh = int(round(iw * s)), int(round(ih * s))
        im = im.resize((rw, rh), Image.LANCZOS)
        x = cx * rw - BW / 2; y = cy * rh - BH / 2
        if x < -0.51 or y < -0.51 or x + BW > rw + 0.51 or y + BH > rh + 0.51:
            raise SystemExit(f'cover would clamp {path} cx={cx} cy={cy} x={x:.1f} y={y:.1f} base={rw}x{rh}')
        x = min(max(x, 0), rw - BW); y = min(max(y, 0), rh - BH)
        return im.crop((int(round(x)), int(round(y)), int(round(x)) + BW, int(round(y)) + BH))
    def hpan_base(self, path):
        im = Image.open(path).convert('RGB'); w = int(round(im.width * BH / im.height))
        return im.resize((w, BH), Image.LANCZOS)
    def vpan_base(self, path):
        im = Image.open(path).convert('RGB'); h = int(round(im.height * BW / im.width))
        return im.resize((BW, h), Image.LANCZOS)

    def wrap(self, d, text, font, maxw):
        out = []
        for frag in text.splitlines() or [""]:
            cur = ""
            for w in frag.split():
                cc = (cur + " " + w).strip()
                if d.textlength(cc, font=font) <= maxw: cur = cc
                else:
                    if cur: out.append(cur)
                    cur = w
            if cur: out.append(cur)
        return out
    def qcard(self, quote, attr, head=None):
        c = self.c; bg = self.dark_cached(); d = ImageDraw.Draw(bg); x0, x1 = 130, BW - 130
        fs = 104
        while True:
            f = serif(fs); L = self.wrap(d, quote, f, x1 - x0 - 60); lh = int(fs * 1.2)
            if lh * len(L) < 900 or fs <= 72: break
            fs -= 4
        fa = mont(50, 'SemiBold'); LA = self.wrap(d, attr, fa, x1 - x0 - 60)
        hh = (100 if head else 0) + lh * len(L) + 40 + 64 * len(LA)
        y = max(200, int(820 - hh / 2))
        if head:
            d.text((BW / 2, y), head.upper(), font=mont(46, 'Bold'), fill=tup(c['ink_head']), anchor='ma'); y += 70
            d.line((BW / 2 - 160, y, BW / 2 + 160, y), fill=(80, 120, 124), width=2); y += 50
        for ln in L: d.text((BW / 2, y), ln, font=f, fill=tup(c['ink']), anchor='ma'); y += lh
        y += 40
        for ln in LA: d.text((BW / 2, y), ln, font=fa, fill=tup(c['ink_dim']), anchor='ma'); y += 64
        return bg
    def noted(self, bg, a, y=360):
        d = ImageDraw.Draw(bg); f = mont(48, 'Bold')
        for ln in self.wrap(d, a, f, BW - 260):
            tw = d.textlength(ln, font=f)
            d.rounded_rectangle((BW / 2 - tw / 2 - 28, y - 12, BW / 2 + tw / 2 + 28, y + 62), radius=16,
                                fill=tup(self.c['brand_deep']), outline=(186, 210, 208), width=2)
            d.text((BW / 2, y + 25), ln, font=f, fill='white', anchor='mm'); y += 88
        return bg

    def make_source(self, src):
        """src: {"type": "cover"|"cover_label"|"hpan"|"vpan"|"quote"|"card", ...}"""
        if isinstance(src, str): src = {'type': 'card', 'card': src}
        t = src['type']
        if t == 'card':
            card = dict(self.cards[src['card']]); card.setdefault('type', 'quote'); return self.make_source(card)
        if t == 'cover':
            return self.cover_base(self.img(src['image']), src.get('cx', .5), src.get('cy', .5), src.get('box'))
        if t == 'cover_label':
            return self.noted(self.cover_base(self.img(src['image']), src.get('cx', .5), src.get('cy', .5), src.get('box')),
                              src['label'], y=src.get('label_y', 360))
        if t == 'hpan': return self.hpan_base(self.img(src['image']))
        if t == 'vpan': return self.vpan_base(self.img(src['image']))
        if t == 'quote': return self.qcard(src['text'], src.get('attr', ''), src.get('head'))
        raise SystemExit(f'unknown source type {t}')

    # ---------- scenes + motion ----------
    def build_scenes(self):
        R = {r['i']: r for r in self.rows}; sc = []
        for k, s in enumerate(self.P['scenes']):
            r = s['row']; ph = s.get('at')
            st = R[r]['start'] if not ph else self.at(R[r], ph)
            if k == 0: st = 0.0
            sc.append(dict(spec=s, src=s['source'], hard=bool(s.get('hard', False)), start=st,
                           kind=s.get('move', 'zoom_in'), label=s.get('label', f'scene {k}')))
        for k, s in enumerate(sc): s['end'] = sc[k + 1]['start'] if k + 1 < len(sc) else self.ENDSTART
        self._base_size = {}
        self._effects = effect_renderer() if any(s['spec'].get('documentary_effect') for s in sc) else None
        for s in sc:
            self.attach_motion(s)
            anim = s['spec'].get('documentary_animation')
            if anim:
                row = R[s['spec']['row']]
                reveal = self.at(row, anim['reveal_at']) + self.c['lead_in']
                emphasis = self.at(row, anim['emphasis_at']) + self.c['lead_in'] if anim.get('emphasis_at') else None
                if not s['start'] <= reveal < s['end'] - .55 or emphasis is not None and not reveal + .50 <= emphasis < s['end'] - .35:
                    raise SystemExit(f"{s['label']}: documentary cues leave too little time to reveal both panels")
                s['documentary_times'] = (reveal, emphasis)
            effect = s['spec'].get('documentary_effect')
            if effect:
                row = R[s['spec']['row']]
                times = [self.at(row, x) + self.c['lead_in'] for x in effect['cues']]
                lengths = self._effects.effect_lengths(effect['name'], effect['geometry'], len(times))
                if (not times or len(lengths) != len(times) or times[0] < s['start'] - 1e-6 or
                        times[-1] + lengths[-1] > s['end'] or
                        any(b-a < length for a,b,length in zip(times,times[1:],lengths))):
                    raise SystemExit(f"{s['label']}: documentary effect cues leave too little time to finish")
                s['effect_times'] = times
        self.scenes = sc

    def base_size(self, s):
        t = s['src']['type'] if isinstance(s['src'], dict) else 'card'
        if t in ('hpan', 'vpan'):
            key = json.dumps(s['src'], sort_keys=True)
            if key not in self._base_size:
                im = Image.open(self.img(s['src']['image']))
                if t == 'hpan': self._base_size[key] = (int(round(im.width * BH / im.height)), BH)
                else: self._base_size[key] = (BW, int(round(im.height * BW / im.width)))
            return self._base_size[key]
        return (BW, BH)

    def attach_motion(self, s):
        c = self.c; dur = max(s['end'] - s['start'], 0.01); kind = s['kind']; spec = s['spec']
        bw, bh = self.base_size(s); pan_px = 0
        if kind in ('zoom_in', 'zoom_out', 'text_zoom', 'static'):
            rate = {'zoom_in': c['zoom_rate'], 'zoom_out': c['zoom_rate'], 'text_zoom': c['text_zoom_rate'], 'static': 0}[kind]
            rate = spec.get('rate', rate)
            if kind == 'zoom_out': z0, z1 = 1 + rate * dur, 1.0
            else: z0, z1 = 1.0, 1 + rate * dur
            c0 = c1 = (.5, .5)
        elif kind in ('pan_left', 'pan_right', 'pan_up', 'pan_down'):
            horiz = kind in ('pan_left', 'pan_right'); fwd = kind in ('pan_right', 'pan_down')
            base_len = bw if horiz else bh; cw = float(BW if horiz else BH); avail = base_len - cw
            travel = spec.get('speed', c['pan_speed']) * dur
            if travel > avail - 2: raise SystemExit(f'{s["label"]}: pan travel {travel:.0f} exceeds available {avail:.0f}')
            x0 = spec.get('x0')
            if x0 is None:
                lo = (avail - travel) / 2
                x0, x1 = (lo, lo + travel) if fwd else (lo + travel, lo)
            else:
                x1 = x0 + travel if fwd else x0 - travel
                if min(x0, x1) < 0 or max(x0, x1) + cw > base_len: raise SystemExit(f'{s["label"]}: pan path out of bounds')
            a0 = (x0 + cw / 2) / base_len; a1 = (x1 + cw / 2) / base_len
            c0, c1 = ((a0, .5), (a1, .5)) if horiz else ((.5, a0), (.5, a1)); z0 = z1 = 1.0
            pan_px = round(abs(a1 - a0) * base_len, 1)
        else:
            raise SystemExit(f'unknown move {kind}')
        s['m'] = (z0, z1, c0, c1)
        s['move'] = 'zoom_in_slow' if kind == 'text_zoom' else kind
        s['dur'] = round(dur, 2)
        s['motion'] = dict(move=s['move'], z0=round(z0, 4), z1=round(z1, 4), c0=[round(c0[0], 4), round(c0[1], 4)],
                           c1=[round(c1[0], 4), round(c1[1], 4)], dur=s['dur'],
                           rate=round(abs(z1 - z0) / dur, 5) if z1 != z0 else 0, pan_px=pan_px)

    def frame(self, s, base, u):
        z0, z1, c0, c1 = s['m']; z = z0 + (z1 - z0) * u
        cx = c0[0] + (c1[0] - c0[0]) * u; cy = c0[1] + (c1[1] - c0[1]) * u
        bw, bh = base.size; cw = BW / z; ch = BH / z; x = cx * bw - cw / 2; y = cy * bh - ch / 2
        eps = 0.51
        if x < -eps or y < -eps or x + cw > bw + eps or y + ch > bh + eps:
            raise RuntimeError(f"edge clamp {s['label']} u={u:.3f}")
        x = min(max(x, 0), bw - cw); y = min(max(y, 0), bh - ch)
        return base.resize((W, H), Image.BICUBIC, box=(x, y, x + cw, y + ch))

    # ---------- captions ----------
    def build_caps(self):
        c = self.c; words = [w for r in self.rows for w in r['words']]; caps = []; k = 0
        for row in self.script:
            for cap in row:
                n = len(cap.split()); seg = words[k:k + n]; k += n
                caps.append([seg[0][1], seg[-1][2] + c['caption_tail'], cap])
        assert k == len(words), ('caption words != spoken words', k, len(words))
        for a, b in self.merge:
            for j in range(len(caps) - 1):
                if caps[j][2] == a and caps[j + 1][2] == b:
                    caps[j][2] = a + ' ' + b; caps[j][1] = caps[j + 1][1]; caps.pop(j + 1); break
        for j in range(len(caps)):
            nx = caps[j + 1][0] if j + 1 < len(caps) else self.ENDSTART
            caps[j][1] = min(max(caps[j][1], caps[j][0] + 0.9), nx)
            if nx - caps[j][1] < c['caption_snap']: caps[j][1] = nx
        i = 0; md = c['caption_min_dur']
        while i < len(caps):
            if caps[i][1] - caps[i][0] < md:
                need = caps[i][0] + md; nx = caps[i + 1] if i + 1 < len(caps) else None
                if nx is None or nx[1] - need >= md:
                    caps[i][1] = need
                    if nx is not None: nx[0] = max(nx[0], need)
                else:
                    pv = caps[i - 1]
                    if i > 0 and caps[i][1] - md - pv[0] >= md: pv[1] = caps[i][1] - md; caps[i][0] = pv[1]
                    else: print('SHORT CUE', caps[i])
            i += 1
        self.caps = caps

    def capimg(self, txt):
        if txt in self._capc: return self._capc[txt]
        c = self.c; d = ImageDraw.Draw(Image.new('RGBA', (1, 1))); T = txt.upper().rstrip(',;:')
        for nm in self.nobreak:  # applied in listed order (put longer names first)
             T = T.replace(nm.upper(), nm.upper().replace(' ', '\u00a0'))
        ws = T.split(' '); mw = c['caption_max_width']
        fs = c['caption_font_max']; floor = c.get('caption_font_floor', 40)
        while True:
            f = mont(fs)
            if d.textlength(T, font=f) <= mw: lines = [T.replace('\u00a0', ' ')]; break
            hard_w = W - 2 * 60 - 64 if fs <= c['caption_font_min'] else None   # >=60 px side margins incl. the 64 px box padding
            r = split_caption(ws, lambda t: d.textlength(t, font=f), mw, hard_w)
            if r is None: lines = [T.replace('\u00a0', ' ')]; break
            lines = [x.replace('\u00a0', ' ') for x in r[0]]
            if r[1]: break
            # not fitting at this size: shrink to the normal minimum; below it only to rescue a dangling small word
            # (e.g. "AT / INTERPRETERFOUNDATION.ORG." fits on one line at 40 px, never at 48 px)
            if fs - 2 < c['caption_font_min'] and not ends_on_small_word(lines[0]): break
            if fs - 2 < floor: break
            fs -= 2
        if fs < c['caption_font_min'] and len(lines) > 1 and ends_on_small_word(lines[0]):   # rescue failed: keep the normal size
            fs = c['caption_font_min']; f = mont(fs)
            lines = [x.replace('\u00a0', ' ') for x in split_caption(ws, lambda t: d.textlength(t, font=f), mw, W - 2 * 60 - 64)[0]]
        lh = int(fs * 1.25); tw = max(d.textlength(x, font=f) for x in lines); bw, bh = int(tw + 64), lh * len(lines) + 36
        im = Image.new('RGBA', (bw, bh), (0, 0, 0, 0)); dd = ImageDraw.Draw(im)
        dd.rounded_rectangle((0, 0, bw - 1, bh - 1), radius=16, fill=tup(c['brand_deep']) + (245,), outline=(186, 210, 208, 180), width=2)
        for j, x in enumerate(lines): dd.text((bw / 2, 18 + j * lh + lh / 2), x, font=f, fill=(255, 255, 255), anchor='mm')
        self._capc[txt] = (im, lines); return self._capc[txt]

    # ---------- logo + end card ----------
    def build_logo(self):
        c = self.c; n = c['logo_size']; self.logo = self.LOGO.resize((n, n), Image.LANCZOS)
        self.PAD = 24; al = Image.new('L', (n + 2 * self.PAD, n + 2 * self.PAD), 0); al.paste(self.logo.split()[3], (self.PAD, self.PAD))
        def shadow(op, r):
            x = Image.new('RGBA', al.size, (0, 0, 0, 255))
            x.putalpha(al.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(r)).point(lambda a: min(255, int(a * op)))); return x
        self.sh = Image.alpha_composite(shadow(1.0, 10), shadow(0.9, 3))
        self.LX, self.LY = W - c['logo_margin_right'] - n, c['logo_bottom'] - n
    def stamp_logo(self, fr):
        fr.alpha_composite(self.sh, (self.LX - self.PAD + 3, self.LY - self.PAD + 4)); fr.alpha_composite(self.logo, (self.LX, self.LY))
    def endcard(self):
        c = self.c; im = self.darkbg((W, H)); d = ImageDraw.Draw(im)
        lg = self.LOGO.resize((240, 240), Image.LANCZOS); im.paste(lg, ((W - 240) // 2, 230), lg)
        y = 560
        for line in self.title: d.text((W / 2, y), line, font=serif(72), fill=(255, 255, 255), anchor='ma'); y += 90
        y += 50
        d.rounded_rectangle((140, y - 10, W - 140, y + 90), radius=20, fill=(255, 255, 255))
        d.text((W / 2, y + 40), self.url, font=mont(50, 'Bold'), fill=tup(c['brand']), anchor='mm'); y += 150
        d.text((W / 2, y), self.series, font=mont(40, 'SemiBold'), fill=(220, 232, 230), anchor='ma')
        y = 1220; fc = mont(42, 'SemiBold')
        for l2 in self.credits: d.text((W / 2, y), l2, font=fc, fill=(205, 222, 219), anchor='ma'); y += 50
        return im

    # ---------- compose ----------
    def compose(self, tt, cache):
        XF = self.c['crossfade']
        if tt >= self.ENDSTART:
            if self._end is None: self._end = self.endcard()
            fr = self._end.copy().convert('RGBA'); self.stamp_logo(fr); return fr.convert('RGB')
        fr = None; sc = self.scenes; caption_y = self.c['caption_y']
        for k, s in enumerate(sc):
            lo = s['start'] - (0 if s['hard'] else XF / 2)
            hi = s['end'] + (0 if (k + 1 < len(sc) and sc[k + 1]['hard']) else XF / 2)
            if not (lo <= tt < hi): continue
            dur = s['end'] - s['start']; u = min(max((tt - s['start']) / dur, 0), 1) if dur > 0 else 0
            if 'documentary_times' in s:
                # The documentary card is already full-frame; keep composition and text pixel-aligned.
                key = ('documentary', k)
                if key not in cache:
                    cache[key] = Image.open(self.img(s['src']['image'])).convert('RGB').resize((W, H))
                im = documentary_frame(cache[key], tt, *s['documentary_times'])
                caption_y = DOC_CAPTION_Y
            elif 'effect_times' in s:
                effect = s['spec']['documentary_effect']
                key = ('effect', k)
                if key not in cache:
                    if effect.get('image_source', effect['name'] == 'archive_spotlight'):
                        cache[key] = self.frame(s, self.make_source(s['src']), 0)
                    else:
                        cache[key] = Image.open(self.img(s['src']['image'])).convert('RGB').resize((W, H))
                im = self._effects.paint(cache[key], effect['name'], tt, s['effect_times'], effect['geometry'])
                caption_y = DOC_CAPTION_Y
            else:
                if k not in cache: cache[k] = self.make_source(s['src'])
                im = self.frame(s, cache[k], u)
            if fr is None: fr = im
            else: fr = Image.blend(fr, im, min(max((tt - (s['start'] - XF / 2)) / XF, 0), 1))
        if fr is None:
            if 0 not in cache: cache[0] = self.make_source(sc[0]['src'])
            fr = self.frame(sc[0], cache[0], 0)
        fr = fr.convert('RGBA')
        for st, en, txt in self.caps:
            if st <= tt < en:
                ci, _ = self.capimg(txt); fr.alpha_composite(ci, ((W - ci.width) // 2, caption_y - ci.height // 2)); break
        self.stamp_logo(fr)
        return fr.convert('RGB')

    def timeline(self):
        return dict(total=self.TOTAL, speech_end=self.SPEECH_END, endcard_start=self.ENDSTART,
                    zoom_rate=self.c['zoom_rate'], text_zoom_rate=self.c['text_zoom_rate'], pan_speed_px_s=self.c['pan_speed'],
                    logo_box=[self.LX, self.LY, self.LX + self.c['logo_size'], self.LY + self.c['logo_size']],
                    caption_y=self.c['caption_y'],
                    rows=[(r['i'], round(r['start'], 2), round(r['dur'], 2)) for r in self.rows],
                    caps=[[round(a, 2), round(b, 2), t, self.capimg(t)[1], list(self.capimg(t)[0].size)] for a, b, t in self.caps],
                    scenes=[dict(i=i, start=round(s['start'], 2), end=round(s['end'], 2), hard=s['hard'], label=s['label'],
                                 source_type=(s['src']['type'] if isinstance(s['src'], dict) else 'card'),
                                 **s['motion'],
                                 **({'editorial_effect': s['spec']['documentary_effect']['name'],
                                     'effect_times': [round(t, 3) for t in s['effect_times']],
                                     'caption_y': DOC_CAPTION_Y} if 'effect_times' in s else {}))
                            for i, s in enumerate(self.scenes)])

def spoken_words(d):
    out = []; cur = ''; st = en = None
    for ch, (a, b) in zip(d['ts']['graph_chars'], d['ts']['graph_times']):
        if ch.isspace():
            if cur: out.append((cur, st, en)); cur = ''
        else:
            if not cur: st = a
            cur += ch; en = b
    if cur: out.append((cur, st, en))
    return out

# ---------- workers ----------
_PRJ = None
def _init(path):
    global _PRJ; _PRJ = Project(path)
def _render_part(args):
    a, b, idx, outdir = args; P = _PRJ; cache = {}
    part = os.path.join(outdir, 'parts', f'p{idx:02d}.mp4')
    p = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS),
                          '-i', '-', '-c:v', 'libx264', '-preset', P.c['preset'], '-crf', str(P.c['crf']), '-pix_fmt', 'yuv420p', part],
                         stdin=subprocess.PIPE)
    for fno in range(a, b): p.stdin.write(P.compose(fno / FPS, cache).tobytes())
    p.stdin.close(); rc = p.wait(); print('part', idx, 'rc', rc, a, b, flush=True)
    return rc

def _ebur128(path):
    err = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', path, '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr
    summ = err[err.rfind('Summary:'):]
    I = float(re.search(r'I:\s+(-?[\d.]+) LUFS', summ).group(1))
    tp = re.findall(r'Peak:\s+(-?[\d.]+|-inf) dBFS', summ)
    return I, (float(tp[-1]) if tp else None)

def build_narration(P, outdir):
    """Concatenate row clips with GAP silence, pad to TOTAL, then master like master_audio.sh:
    mono->stereo, gain to -14 LUFS integrated, limiter so true peak <= -1 dBTP, AAC 48 kHz stereo 160k."""
    c = P.c; n = len(P.rows); inputs = []; fl = []
    for r in P.rows: inputs += ['-i', os.path.join(P.tts_dir, f'r{r["i"]:02d}.mp3')]
    for j, r in enumerate(P.rows):
        pad = c['gap'] if j + 1 < n else 0
        fl.append(f'[{j}:a]aresample=48000,pan=stereo|c0=c0|c1=c0,apad=pad_dur={pad:.3f}[a{j}]')
    fl.append(''.join(f'[a{j}]' for j in range(n)) + f'concat=n={n}:v=0:a=1,apad=whole_dur={P.TOTAL:.3f},atrim=0:{P.TOTAL:.3f}[out]')
    raw = os.path.join(outdir, 'narr_raw.wav'); out = os.path.join(outdir, 'narr.m4a')
    subprocess.check_call(['ffmpeg', '-y', '-loglevel', 'error', *inputs, '-filter_complex', ';'.join(fl), '-map', '[out]',
                           '-c:a', 'pcm_s16le', '-ar', '48000', raw])
    I0, _ = _ebur128(raw); G = -14 - I0
    # Gain toward -14 LUFS; the limiter ceiling steps down if AAC encoding pushes true peak above -1 dBTP.
    for adj, lim in ((0, 0.79), (0.3, 0.79), (0.6, 0.79), (0.9, 0.79), (0.3, 0.74), (0.6, 0.70), (0.9, 0.66), (1.2, 0.62)):
        subprocess.check_call(['ffmpeg', '-y', '-loglevel', 'error', '-i', raw, '-af',
            f'aresample=192000,volume={G + adj:.2f}dB,alimiter=limit={lim}:level=false:attack=1:release=60,aresample=48000',
            '-c:a', 'aac', '-b:a', c['audio_bitrate'], '-ar', '48000', '-ac', '2', out])
        I, TP = _ebur128(out); print(f'master adj {adj} limit {lim}: I={I} LUFS TP={TP} dBFS', flush=True)
        if abs(I + 14) <= 0.3 and (TP is None or TP <= -1.0): break
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('project'); ap.add_argument('--out', required=True)
    ap.add_argument('--dry', action='store_true'); ap.add_argument('--preview', nargs='*')
    ap.add_argument('--jobs', type=int, default=min(8, os.cpu_count() or 2))
    ap.add_argument('--audio-only', action='store_true', help='re-master narration and re-mux onto an existing video_silent.mp4')
    ap.add_argument('--name', default=None, help='output base name (default: project "output_name" or "video")')
    a = ap.parse_args()
    for tool in ('ffmpeg', 'ffprobe'):
        if not shutil.which(tool): raise SystemExit(f'{tool} not found on PATH (see README: winget install Gyan.FFmpeg)')
    os.makedirs(a.out, exist_ok=True)
    P = Project(a.project)
    tl = P.timeline(); json.dump(tl, open(os.path.join(a.out, 'timeline.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    print('TOTAL', round(P.TOTAL, 3), 'caps', len(P.caps), 'min cap', round(min(b - x for x, b, _ in P.caps), 2))
    for s in tl['scenes']: print(f"  s{s['i']:02d} {s['start']:6.2f}-{s['end']:6.2f}  {s['move']:12s} {s['label']}")
    if a.dry: return
    if a.preview is not None:
        pv = os.path.join(a.out, 'preview'); os.makedirs(pv, exist_ok=True)
        times = [float(x) for x in a.preview]
        if not times:
            for s in P.scenes:
                times += [s['start'] + 0.12, (s['start'] + s['end']) / 2, s['end'] - 0.12]
            times += [P.TOTAL - 1.0]
        cache = {}
        for tt in times:
            P.compose(tt, cache).save(os.path.join(pv, f't{tt:.2f}.jpg'), quality=90)
        print('wrote', len(times), 'preview frames to', pv); return
    name = a.name or P.P.get('output_name', 'video')
    os.makedirs(os.path.join(a.out, 'parts'), exist_ok=True)
    N = int(round(P.TOTAL * FPS)); k = max(1, a.jobs); step = math.ceil(N / k)
    jobs = [(i * step, min(N, (i + 1) * step), i, a.out) for i in range(k) if i * step < N]
    silent = os.path.join(a.out, 'video_silent.mp4')
    if a.audio_only:
        if not os.path.exists(silent): raise SystemExit('--audio-only needs an earlier full render in --out')
    else:
        with Pool(len(jobs), initializer=_init, initargs=(P.path,)) as pl: rcs = pl.map(_render_part, jobs)
        if any(rcs): raise SystemExit(f'render part failed: {rcs}')
        lst = os.path.join(a.out, 'list.txt')
        with open(lst, 'w') as f:
            for j in jobs: f.write(f"file 'parts/p{j[2]:02d}.mp4'\n")
        subprocess.check_call(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', silent])
    narr = build_narration(P, a.out)
    final = os.path.join(a.out, name + '.mp4')
    subprocess.check_call(['ffmpeg', '-y', '-loglevel', 'error', '-i', silent, '-i', narr, '-map', '0:v', '-map', '1:a', '-c:v', 'copy',
                           '-c:a', 'copy', '-movflags', '+faststart', '-t', f'{N / FPS:.3f}', final])
    if P.P.get('post_caption'):
        open(os.path.join(a.out, name + ' - caption.txt'), 'w', encoding='utf-8').write(P.P['post_caption'] + '\n')
    print('WROTE', final, round(ffprobe_dur(final), 3), 's')

if __name__ == '__main__':
    main()

