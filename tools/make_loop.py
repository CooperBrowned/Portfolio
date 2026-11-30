"""Make a muted looping MP4 (H.264, 30 fps, center-cropped) plus a poster JPG.

    python -I tools/make_loop.py <src.mp4> <out.mp4> <width> <height> <start s> <duration s> [rotate deg] [poster at s] [crop x0,y0,x1,y1 after rotation]
"""
import sys
from fractions import Fraction
import av
from PIL import ImageOps, Image

src_path, out, w, h, start, dur = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5]), float(sys.argv[6])
rot = float(sys.argv[7]) if len(sys.argv) > 7 else 0
poster_t = float(sys.argv[8]) if len(sys.argv) > 8 and sys.argv[8] != '-' else None
crop = tuple(int(v) for v in sys.argv[9].split(',')) if len(sys.argv) > 9 else None

src = av.open(src_path)
vs = src.streams.video[0]
vs.thread_type = 'AUTO'
dst = av.open(out, 'w', options={'movflags': '+faststart'})
st = dst.add_stream('libx264', rate=30)
st.width, st.height, st.pix_fmt = w, h, 'yuv420p'
st.options = {'crf': '27', 'preset': 'slow'}
n, poster = 0, None
for fr in src.decode(vs):
    t = float(fr.pts * vs.time_base)
    if t < start:
        continue
    if t > start + dur:
        break
    # Resample to 30 fps: drop frames from faster sources, repeat frames from slower ones.
    if t - start < n / 30:
        continue
    im = fr.to_image()
    if rot:
        im = im.rotate(rot, expand=True)
    if crop:
        im = im.crop(crop)
    im = ImageOps.fit(im, (w, h), Image.LANCZOS)
    if poster is None or (poster_t is not None and t <= poster_t):
        poster = im
    while t - start >= n / 30:
        f = av.VideoFrame.from_image(im)
        f.pts, f.time_base = n, Fraction(1, 30)
        n += 1
        for p in st.encode(f):
            dst.mux(p)
for p in st.encode():
    dst.mux(p)
dst.close()
src.close()
poster.save(out[:-4] + '.jpg', quality=80, optimize=True)
print(out, n, 'frames')
