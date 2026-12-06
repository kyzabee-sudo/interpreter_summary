#!/usr/bin/env python3
"""Self-check a rendered video against its project + timeline, make a contact sheet and frames,
and (optionally) compare with a reference render.

  python check.py PROJECT.json --out OUTDIR [--video OUTDIR/<name>.mp4]
                  [--ref-timeline ref/timeline.json] [--ref-frames ref/frames] [--ref-duration 85.033]

Writes OUTDIR/check/report.json, OUTDIR/check/report.md, OUTDIR/check/contact.jpg,
OUTDIR/check/frames/*.jpg (start/mid/end of every scene + end card) and, with --ref-frames,
OUTDIR/check/compare/*.jpg (reference | new side by side).
It cannot hear audio: pronunciation and flow still need a human listen.
"""
import argparse, glob, json, math, os, re, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render as R

def probe(p):
    j = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels', '-of', 'json', p]))
    return j

def grab(video, t, path):
    subprocess.check_call(['ffmpeg', '-y', '-loglevel', 'error', '-ss', f'{t:.3f}', '-i', video, '-frames:v', '1', '-q:v', '2', path])
    return Image.open(path).convert('RGB')

def loudness(video):
    try:
        I, TP = R._ebur128(video); return dict(integrated_lufs=I, true_peak_db=TP)
    except Exception:
        return None

def pcm(video, sr=16000):
    raw = subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', video, '-vn', '-ac', '1', '-ar', str(sr), '-f', 's16le', '-'])
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768, sr

def edge_uniform(im, band=6):
    a = np.asarray(im, dtype=np.float32)
    out = {}
    for name, sl in dict(top=a[:band], bottom=a[-band:], left=a[:, :band], right=a[:, -band:]).items():
        out[name] = (float(sl.std()), float(sl.mean()))
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('project'); ap.add_argument('--out', required=True); ap.add_argument('--video')
    ap.add_argument('--ref-timeline'); ap.add_argument('--ref-frames'); ap.add_argument('--ref-duration', type=float)
    a = ap.parse_args()
    P = R.Project(a.project)
    name = P.P.get('output_name', 'video'); video = a.video or os.path.join(a.out, name + '.mp4')
    cdir = os.path.join(a.out, 'check'); fdir = os.path.join(cdir, 'frames'); os.makedirs(fdir, exist_ok=True)
    tl = P.timeline(); res = []
    def add(item, ok, detail=''):
        res.append(dict(item=item, ok=bool(ok), detail=detail)); print('PASS' if ok else 'FAIL', item, '-', detail)

    # 1. container / streams
    pr = probe(video); dur = float(pr['format']['duration'])
    v = [s for s in pr['streams'] if s['codec_type'] == 'video'][0]; au = [s for s in pr['streams'] if s['codec_type'] == 'audio']
    add('video stream 1080x1920 h264 30fps', v['width'] == 1080 and v['height'] == 1920 and v['codec_name'] == 'h264' and v['r_frame_rate'] == '30/1',
        f"{v['codec_name']} {v['width']}x{v['height']} {v['r_frame_rate']}")
    add('audio stream aac 48 kHz stereo', bool(au) and au[0]['codec_name'] == 'aac' and au[0]['sample_rate'] == '48000' and au[0]['channels'] == 2,
        str(au[0] if au else 'none'))
    add('duration matches timeline', abs(dur - P.TOTAL) < 0.1, f'video {dur:.3f}s vs timeline {P.TOTAL:.3f}s')
    ln = loudness(video)
    if ln: add('loudness about -14 LUFS, true peak <= -1 dB', abs(ln['integrated_lufs'] + 14) <= 0.5 and ln['true_peak_db'] <= -1.0, json.dumps(ln))
    else: add('loudness measured', False, 'could not parse ebur128 output')

    # 2. motion: exactly one move per shot, uniform rates
    zr, tzr, ps = P.c['zoom_rate'], P.c['text_zoom_rate'], P.c['pan_speed']; bad = []
    for s in tl['scenes']:
        zoom = s['z0'] != s['z1']; pan = s['c0'] != s['c1']
        if zoom and pan: bad.append(f"s{s['i']:02d} zoom+pan")
        if s['source_type'] in ('card', 'quote') and pan: bad.append(f"s{s['i']:02d} text card pans")
        if zoom:
            want = tzr if s['move'] == 'zoom_in_slow' else zr
            if abs(s['rate'] - want) > 1e-4: bad.append(f"s{s['i']:02d} zoom rate {s['rate']} != {want}")
        if pan and abs(s['pan_px'] / s['dur'] - ps) > 0.5: bad.append(f"s{s['i']:02d} pan speed {s['pan_px'] / s['dur']:.1f}")
    add('one steady linear move per shot, uniform rates (timeline)', not bad, '; '.join(bad) or f"{len(tl['scenes'])} shots ok")

    # 3. captions
    narr = ' '.join(' '.join(r) for r in P.script); capt = ' '.join(c[2] for c in P.caps)
    add('captions word-for-word match the narration script', narr.split() == capt.split(), '' if narr.split() == capt.split() else 'mismatch')
    short = [c for c in tl['caps'] if c[1] - c[0] < 1.0 - 1e-6]
    add('every caption on screen >= 1.0 s', not short, str(short[:3]))
    lay = []
    for st, en, txt, lines, size in tl['caps']:
        w, h = size; top = P.c['caption_y'] - h // 2; bot = top + h; x0 = (R.W - w) // 2
        if len(lines) > 2: lay.append(f'>2 lines: {txt}')
        if x0 < 60: lay.append(f'side margin {x0}px: {txt}')
        if top < 0 or bot > R.H: lay.append(f'outside frame: {txt}')
        if bot > tl['logo_box'][1] and x0 + w > tl['logo_box'][0]: lay.append(f'overlaps logo: {txt}')
        for ln_ in lines[:-1]:
            if ln_.split()[-1].lower().strip(',.') in R.STOP: lay.append(f'line ends on small word: {ln_}')
        if len(txt.split()) > 7: lay.append(f'>7 words ({len(txt.split())}): {txt}')
    add('caption layout (<=2 lines, >=60 px margins, inside frame, clear of logo, no dangling small words, <=7 words)', not lay, '; '.join(lay))
    lb = tl['logo_box']
    add('logo bottom-right (~36 px from right, bottom edge ~1770, ~150 px)', abs((R.W - lb[2]) - 36) <= 4 and abs(lb[3] - 1770) <= 10 and abs(lb[2] - lb[0] - 150) <= 10, str(lb))

    # 4. caption/audio sync: each caption window should contain speech; gaps between rows should be quieter
    x, sr = pcm(video)
    def rms(t0, t1):
        seg = x[int(t0 * sr):int(t1 * sr)]; return float(np.sqrt((seg ** 2).mean())) if len(seg) else 0.0
    sil = []; ref = rms(0, P.SPEECH_END)
    for st, en, txt, *_ in tl['caps']:
        r_ = rms(st, en)
        if r_ < 0.25 * ref: sil.append(f'{txt!r} rms {r_:.3f}')
    tail = rms(P.ENDSTART + 0.2, P.TOTAL - 0.05)
    add('caption/audio sync: speech under every caption, silence under end card', not sil and tail < 0.1 * ref,
        ('; '.join(sil) + ' ' if sil else '') + f'speech rms {ref:.3f}, end-card rms {tail:.4f}')

    # 5. frames: start/mid/end of each shot; letterbox check on image shots
    frames = []; lbx = []; notes = []
    for s in tl['scenes']:
        for tag, t in (('start', s['start'] + 0.12), ('mid', (s['start'] + s['end']) / 2), ('end', s['end'] - 0.12)):
            p = os.path.join(fdir, f"s{s['i']:02d}_{tag}_t{t:.2f}.jpg"); im = grab(video, t, p)
            if tag == 'mid': frames.append((f"s{s['i']:02d} {s['label']}", im))
            if s['source_type'] in ('cover', 'hpan', 'vpan', 'cover_label'):
                e = edge_uniform(im)
                # A letterbox/mat in this pipeline would be a flat DARK band (teal/black).
                # Flat LIGHT bands are normally a document's paper margin: listed for a by-eye look, not failed.
                dark = [k for k, (sd, mu) in e.items() if sd < 2.0 and mu < 90]
                light = [k for k, (sd, mu) in e.items() if sd < 2.0 and mu >= 90]
                if dark: lbx.append(f"s{s['i']:02d} {tag} flat dark edges {dark}")
                if light: notes.append(f"s{s['i']:02d} {tag} flat light edges {light} (paper margin? check by eye)")
    tend = P.TOTAL - 1.0; im_end = grab(video, tend, os.path.join(fdir, f'endcard_t{tend:.2f}.jpg')); frames.append(('end card', im_end))
    add('no letterboxing / dark borders on image shots', not lbx, '; '.join(lbx + notes))
    ecd = P.TOTAL - P.ENDSTART
    add('end card 2.5-3.0 s at the end (logo, title, URL, credits)', 2.5 <= ecd <= 3.05, f'{ecd:.2f}s; check {os.path.basename(fdir)}/endcard frame by eye')

    # contact sheet
    cols = 6; rows = math.ceil(len(frames) / cols); tw, th = 270, 480
    sheet = Image.new('RGB', (cols * tw, rows * (th + 28)), 'black'); d = ImageDraw.Draw(sheet)
    for i, (lab, im) in enumerate(frames):
        x0, y0 = (i % cols) * tw, (i // cols) * (th + 28); sheet.paste(im.resize((tw, th)), (x0, y0)); d.text((x0 + 4, y0 + th + 6), lab[:40], fill='white')
    sheet.save(os.path.join(cdir, 'contact.jpg'), quality=85)

    # 6. reference comparison
    cmp = {}
    if a.ref_duration: cmp['duration_diff_s'] = round(dur - a.ref_duration, 3)
    if a.ref_timeline:
        rt = json.load(open(a.ref_timeline, encoding='utf-8'))
        cmp['timeline_total'] = [rt['total'], round(P.TOTAL, 3)]
        cmp['rows_equal'] = rt['rows'] == [list(r) for r in tl['rows']]
        cmp['captions_equal'] = [c[:3] for c in rt['caps']] == [c[:3] for c in tl['caps']]
        keys = ['start', 'end', 'hard', 'move', 'z0', 'z1', 'c0', 'c1', 'rate', 'pan_px']
        cmp['scene_diffs'] = [dict(i=x['i'], label=x['label'], diffs={k: [x[k], y[k]] for k in keys if x.get(k) != y.get(k)})
                              for x, y in zip(rt['scenes'], tl['scenes']) if any(x.get(k) != y.get(k) for k in keys)]
        cmp['scene_count'] = [len(rt['scenes']), len(tl['scenes'])]
        add('timeline matches reference (rows, captions, shots, moves)', cmp['rows_equal'] and cmp['captions_equal'] and not cmp['scene_diffs']
            and cmp['scene_count'][0] == cmp['scene_count'][1], json.dumps({k: cmp[k] for k in ('rows_equal', 'captions_equal', 'scene_count')}))
    if a.ref_frames:
        cd = os.path.join(cdir, 'compare'); os.makedirs(cd, exist_ok=True); fd = []
        for rp in sorted(glob.glob(os.path.join(a.ref_frames, '*_t*.jpg')) + sorted(glob.glob(os.path.join(a.ref_frames, '*_t*.png')))):
            t = float(re.search(r'_t([\d.]+)\.(jpg|png)$', rp).group(1))
            ri = Image.open(rp).convert('RGB'); ni = grab(video, t, os.path.join(cd, f'new_t{t:.2f}.jpg'))
            diff = float(np.abs(np.asarray(ri, dtype=np.float32) - np.asarray(ni, dtype=np.float32)).mean())
            sbs = Image.new('RGB', (1080, 960)); sbs.paste(ri.resize((540, 960)), (0, 0)); sbs.paste(ni.resize((540, 960)), (540, 0))
            sbs.save(os.path.join(cd, f'ref_vs_new_t{t:.2f}.jpg'), quality=85)
            fd.append(dict(t=t, ref=os.path.basename(rp), mean_abs_diff=round(diff, 2)))
        cmp['frame_diffs'] = fd
        worst = max(fd, key=lambda z: z['mean_abs_diff']) if fd else None
        add('sample frames match reference (mean abs diff <= 8 on 0-255; caption-boundary frames may differ)',
            all(z['mean_abs_diff'] <= 8 for z in fd), f"{len(fd)} frames, worst {worst}")
    rep = dict(video=video, duration=dur, total=P.TOTAL, checks=res, compare=cmp, loudness=ln,
               note='Automated checks cannot hear the audio; pronunciation and flow need a human listen.')
    json.dump(rep, open(os.path.join(cdir, 'report.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    with open(os.path.join(cdir, 'report.md'), 'w', encoding='utf-8') as f:
        f.write(f'# Self-check: {os.path.basename(video)}\n\n| Check | Result | Detail |\n|---|---|---|\n')
        for r_ in res: f.write(f"| {r_['item']} | {'PASS' if r_['ok'] else 'FAIL'} | {r_['detail'].replace('|', '/')[:300]} |\n")
        if cmp.get('frame_diffs'):
            f.write('\n## Frame diffs vs reference\n\n| t (s) | reference | mean abs diff |\n|---|---|---|\n')
            for z in cmp['frame_diffs']: f.write(f"| {z['t']} | {z['ref']} | {z['mean_abs_diff']} |\n")
        f.write('\nAutomated checks cannot hear the audio; pronunciation and flow need a human listen.\n')
    print('report:', os.path.join(cdir, 'report.md'))
    return 0 if all(r_['ok'] for r_ in res) else 1

if __name__ == '__main__':
    sys.exit(main())
