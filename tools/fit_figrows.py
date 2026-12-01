"""Size figure rows from the real media dimensions.

    python -I tools/fit_figrows.py

- Two-up rows (.figrow.n2): sets style="--cols: Afr Bfr" from each picture's aspect ratio, so both
  pictures come out the same height with nothing cropped. Drops the old cropping classes (even, portrait).
- Single rows (.figrow.n1): a figure whose picture is narrower than MIN_W gets class "native" and
  style="--w: Npx", so it shows at its own size, centred, instead of being upscaled.
Idempotent: safe to run again after adding figures.
"""
import glob, os, re, subprocess
from PIL import Image

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SITE = os.path.join(ROOT, 'site')
FFPROBE = r'C:\Users\coope\tools\ffmpeg\bin\ffprobe.exe'
MIN_W = 760
_cache = {}


def dims(page_dir, src):
    path = os.path.normpath(os.path.join(SITE, src.lstrip('/')) if src.startswith('/') else os.path.join(page_dir, src))
    if path not in _cache:
        if path.lower().endswith('.mp4'):
            out = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                                  '-of', 'csv=p=0', path], capture_output=True, text=True).stdout.strip()
            w, h = (int(v) for v in out.split(',')[:2])
        else:
            with Image.open(path) as im:
                w, h = im.size
        _cache[path] = (w, h)
    return _cache[path]


MEDIA = re.compile(r'<(?:img|video)\b[^>]*?\bsrc="([^"]+)"')
ROW = re.compile(r'<div class="figrow ([^"]*)"(?: style="[^"]*")?>(.*?)</div>\s*(?=\n)', re.S)


def fix_row(page_dir, m):
    classes, body = m.group(1).split(), m.group(2)
    srcs = MEDIA.findall(body)
    if 'n2' in classes and len(srcs) == 2:
        ars = [w / h for w, h in (dims(page_dir, s) for s in srcs)]
        classes = [c for c in classes if c not in ('even', 'portrait')]
        cols = ' '.join(f'{a:.3f}fr' for a in ars)
        return f'<div class="figrow {" ".join(classes)}" style="--cols: {cols}">{body}</div>'
    if 'n1' in classes and len(srcs) == 1 and '<figure class="tall"' not in body:
        w, _ = dims(page_dir, srcs[0])
        body = re.sub(r'<figure(?: class="native" style="--w: \d+px")?>', '<figure>', body, count=1)
        if w < MIN_W:
            body = body.replace('<figure>', f'<figure class="native" style="--w: {w + 2}px">', 1)
        return f'<div class="figrow {" ".join(classes)}">{body}</div>'
    return m.group(0)


for f in sorted(glob.glob(os.path.join(SITE, '**', 'index.html'), recursive=True)):
    t = open(f, encoding='utf-8').read()
    # vframe wrappers are divs too: match rows by their own closing tag, one row per line
    lines = t.split('\n')
    changed = False
    for i, line in enumerate(lines):
        if '<div class="figrow ' not in line:
            continue
        new = ROW.sub(lambda m: fix_row(os.path.dirname(f), m), line + '\n')[:-1]
        if new != line:
            lines[i] = new; changed = True
    if changed:
        open(f, 'w', encoding='utf-8', newline='\n').write('\n'.join(lines))
        print('ok ', os.path.relpath(f, SITE))
