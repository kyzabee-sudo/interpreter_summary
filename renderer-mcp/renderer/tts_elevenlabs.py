#!/usr/bin/env python3
"""Generate one ElevenLabs TTS clip per script row, with timestamps, for render.py.

Drop-in alternative to tts_xai.py: writes rNN.mp3 + rNN.json in the same format
({"text", "rep", "ts": {"graph_chars", "graph_times"}, "dur"}), so render.py and check.py need no changes.

  python tts_elevenlabs.py PROJECT_DIR [rows...] [--voice VOICE_ID] [--model MODEL] [--tts-dir DIR] [--dry]

- Key: ELEVENLABS_API_KEY from the environment, or tools/video/.env (gitignored). Never printed.
- Voice/model: --voice / --model, else ELEVENLABS_VOICE / ELEVENLABS_MODEL, else Daniel / eleven_v4.
- Uses the /with-timestamps endpoint (character alignment of the text actually sent) and request stitching
  (previous_text / next_text = neighbouring rows) so the rows sound like one read.
- Spoken forms: the project's rep.json (years etc.) as in tts_xai.py. Names: values written as IPA (/.../) are
  swapped for the phonetic respelling in pronunciation/elevenlabs_respell.json (or the project's
  rep_elevenlabs.json, which wins), because eleven_v4 does not take inline IPA. Respellings are one token
  each, so the word counts render.py uses to line captions up stay correct. Captions keep normal text.
- Credits: ~1 per character sent; the script prints characters per row and the total.
- --dry prints the exact text that would be sent, without calling the API.
"""
import argparse, base64, json, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_VOICE = 'onwK4e9ZLuTAKqWW03F9'   # Daniel - Steady Broadcaster (premade, British, formal)
DEFAULT_MODEL = 'eleven_v4'

def load_env():
    p = os.path.join(HERE, '.env')
    if os.path.exists(p):
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"'))

def jload(p, default=None):
    return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else default

def build_rep(pdir):
    glob_rep = jload(os.path.join(HERE, 'pronunciation', 'lds_bible.json'))['replace']
    respell = jload(os.path.join(HERE, 'pronunciation', 'elevenlabs_respell.json'))['respell']
    art = jload(os.path.join(pdir, 'rep.json'), {})
    art_el = jload(os.path.join(pdir, 'rep_elevenlabs.json'), {})
    rep, missing = {}, []
    for k, v in {**glob_rep, **art}.items():
        if v.startswith('/'):                       # IPA: ElevenLabs needs a respelling instead
            if k in art_el: rep[k] = art_el[k]
            elif k in respell: rep[k] = respell[k]
            else: missing.append(k)
        else: rep[k] = v
    rep.update(art_el)
    for k, v in rep.items():
        if ' ' in v and not re.fullmatch(r'[a-z -]+', v):
            print('WARN multi-token respelling may misalign captions:', k, v)
    return rep, missing

def spoken(t, rep):
    words = {w.strip('.,;:!?“”"()') for w in t.split()}
    use = {k: v for k, v in rep.items() if k in words or k.replace("'", '’') in words}
    out = []
    for w in t.split():
        m = re.match(r'^([^\w]*)(.*?)([^\w’\']*)$', w); pre, core, post = m.groups()
        key = core if core in use else core.replace('’', "'") if core.replace('’', "'") in use else None
        out.append(pre + use[key] + post if key else w)
    tx = ' '.join(out).replace('’', "'").replace('“', '').replace('”', '')
    tx = tx.replace('interpreterfoundation.org', 'interpreter foundation dot org')
    use['interpreterfoundation.org'] = 'interpreter foundation dot org'
    return tx, use

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('project_dir'); ap.add_argument('rows', nargs='*', type=int)
    ap.add_argument('--voice'); ap.add_argument('--model'); ap.add_argument('--tts-dir', default='tts')
    ap.add_argument('--stability', type=float, default=0.65); ap.add_argument('--similarity', type=float, default=0.7)
    ap.add_argument('--seed', type=int, default=1803); ap.add_argument('--format', default='mp3_44100_128')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args()
    load_env()
    pdir = a.project_dir; C = jload(os.path.join(pdir, 'script.json'))
    voice = a.voice or os.environ.get('ELEVENLABS_VOICE', DEFAULT_VOICE)
    model = a.model or os.environ.get('ELEVENLABS_MODEL', DEFAULT_MODEL)
    rep, missing = build_rep(pdir)
    if missing: print('NOTE no ElevenLabs respelling for (read as written):', ', '.join(missing))
    texts = [spoken(' '.join(r), rep) for r in C]
    rows = a.rows or list(range(1, len(C) + 1))
    out = os.path.join(pdir, a.tts_dir) if not os.path.isabs(a.tts_dir) else a.tts_dir
    if a.dry:
        for i in rows: print(i, len(texts[i - 1][0]), texts[i - 1][0])
        print('chars', sum(len(texts[i - 1][0]) for i in rows)); return
    if not os.environ.get('ELEVENLABS_API_KEY'): raise SystemExit('ELEVENLABS_API_KEY not set (env or tools/video/.env)')
    from elevenlabs import ElevenLabs, VoiceSettings
    client = ElevenLabs()
    os.makedirs(out, exist_ok=True); total = 0
    for i in rows:
        tx, use = texts[i - 1]
        kw = {}
        if i > 1: kw['previous_text'] = texts[i - 2][0]
        if i < len(C): kw['next_text'] = texts[i][0]
        r = client.text_to_speech.convert_with_timestamps(
            voice, text=tx, model_id=model, output_format=a.format, seed=a.seed,
            voice_settings=VoiceSettings(stability=a.stability, similarity_boost=a.similarity), **kw)
        al = r.alignment
        chars = list(al.characters); st = list(al.character_start_times_seconds); en = list(al.character_end_times_seconds)
        if ''.join(chars) != tx: print(f'WARN row {i}: alignment text differs from the text sent')
        mp3 = os.path.join(out, f'r{i:02d}.mp3'); open(mp3, 'wb').write(base64.b64decode(r.audio_base_64))
        dur = float(os.popen(f'ffprobe -v error -show_entries format=duration -of csv=p=0 "{mp3}"').read().strip() or en[-1])
        json.dump({'text': ' '.join(C[i - 1]), 'rep': use, 'sent': tx, 'voice': voice, 'model': model,
                   'ts': {'graph_chars': chars, 'graph_times': [[s, e] for s, e in zip(st, en)]}, 'dur': dur},
                  open(os.path.join(out, f'r{i:02d}.json'), 'w', encoding='utf-8'), ensure_ascii=False)
        total += len(tx); print(i, len(tx), 'chars', round(dur, 2), 's', tx[:60], flush=True)
    print('total chars sent', total)

if __name__ == '__main__':
    main()
