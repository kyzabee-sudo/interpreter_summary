#!/usr/bin/env python3
"""Generate one xAI TTS clip per script row, with word timestamps, for render.py.

NOT APPROVED YET: Kyler has not OK'd using the xAI key for voiceover. Do not run this until he does;
reuse existing tts/ folders instead.

  python tts_xai.py PROJECT_DIR [rows...]      # e.g. python tts_xai.py ..\\..\\inbox\\<task>\\inputs 1 2 3

PROJECT_DIR must contain script.json (rows of caption chunks) and may contain rep.json (article-specific
replacements). The key is read from the XAI_API_KEY environment variable or from tools/video/.env
(never committed, never printed). Writes PROJECT_DIR/tts/rNN.mp3 and rNN.json.
"""
import base64, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))

def load_env():
    p = os.path.join(HERE, '.env')
    if os.path.exists(p):
        for line in open(p, encoding='utf-8'):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"'))

def main():
    import requests
    load_env()
    key = os.environ.get('XAI_API_KEY')
    if not key: raise SystemExit('XAI_API_KEY not set (put it in tools/video/.env)')
    pdir = sys.argv[1]; C = json.load(open(os.path.join(pdir, 'script.json'), encoding='utf-8'))
    glob_rep = json.load(open(os.path.join(HERE, 'pronunciation', 'lds_bible.json'), encoding='utf-8'))['replace']
    art = os.path.join(pdir, 'rep.json'); art_rep = json.load(open(art, encoding='utf-8')) if os.path.exists(art) else {}
    voice = os.environ.get('XAI_VOICE', 'leo')
    rows = [int(x) for x in sys.argv[2:]] or list(range(1, len(C) + 1))
    os.makedirs(os.path.join(pdir, 'tts'), exist_ok=True)
    for i in rows:
        t = ' '.join(C[i - 1])
        tx = t.replace('’', "'").replace('“', '').replace('”', '').replace('interpreterfoundation.org', 'interpreter foundation dot org')
        words = {w.strip('.,;:!?“”"()') for w in t.split()}
        rep = {k: v for k, v in {**glob_rep, **art_rep}.items() if k in words or k.replace("'", '’') in words}
        r = requests.post('https://api.x.ai/v1/tts', headers={'Authorization': 'Bearer ' + key}, json={
            'text': tx, 'voice_id': voice, 'language': 'en', 'with_timestamps': True, 'replace': rep,
            'output_format': {'codec': 'mp3', 'sample_rate': 48000, 'bit_rate': 192000}}, timeout=180)
        if r.status_code != 200: print(i, r.status_code, r.text[:300]); sys.exit(1)
        p = r.json(); open(os.path.join(pdir, 'tts', f'r{i:02d}.mp3'), 'wb').write(base64.b64decode(p['audio']))
        rr = dict(rep); rr['interpreterfoundation.org'] = 'interpreter foundation dot org'
        json.dump({'text': t, 'rep': rr, 'ts': p['audio_timestamps'], 'dur': p['duration']},
                  open(os.path.join(pdir, 'tts', f'r{i:02d}.json'), 'w', encoding='utf-8'), ensure_ascii=False)
        print(i, round(p['duration'], 2), t[:70])

if __name__ == '__main__':
    main()
