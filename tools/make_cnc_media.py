"""Build the CNC mill images and video loops from the photo zips in source-media/cnc-mill/.

Run with the extracted folder as the only argument:
    python -I tools/make_cnc_media.py <folder with the extracted 2025xxxx_*.jpg/mp4>
"""
import os, sys
from fractions import Fraction
import av
from PIL import Image, ImageOps

RAW = sys.argv[1]
SITE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'site')
ART = os.path.join(SITE, 'projects', 'cnc-mill')
os.makedirs(ART, exist_ok=True)

def photo(name, out, box=1400):
    im = ImageOps.exif_transpose(Image.open(os.path.join(RAW, name + '.jpg'))).convert('RGB')
    im.thumbnail((box, box), Image.LANCZOS)
    im.save(out, quality=80, optimize=True, progressive=True)
    return im.size

def fit(im, w, h):
    """Center-crop to w:h, then resize to w x h."""
    return ImageOps.fit(im, (w, h), Image.LANCZOS)

def clip(name, out, w, h, start, dur, rot=0, crf=28):
    src = av.open(os.path.join(RAW, name + '.mp4'))
    vs = src.streams.video[0]
    vs.thread_type = 'AUTO'
    dst = av.open(out, 'w', options={'movflags': '+faststart'})
    os_ = dst.add_stream('libx264', rate=30)
    os_.width, os_.height, os_.pix_fmt = w, h, 'yuv420p'
    os_.options = {'crf': str(crf), 'preset': 'slow'}
    poster = None
    n = 0
    for fr in src.decode(vs):
        t = float(fr.pts * vs.time_base)
        if t < start:
            continue
        if t > start + dur:
            break
        if t - start < n / 30:  # 60 fps sources: keep every other frame so playback stays real-time
            continue
        im = fr.to_image()
        if rot:
            im = im.rotate(rot, expand=True)
        im = fit(im, w, h)
        if poster is None:
            poster = im
        f = av.VideoFrame.from_image(im)
        f.pts = n
        f.time_base = Fraction(1, 30)
        n += 1
        for p in os_.encode(f):
            dst.mux(p)
    for p in os_.encode():
        dst.mux(p)
    dst.close()
    src.close()
    poster.save(out[:-4] + '.jpg', quality=80, optimize=True)
    print(out, n, 'frames', os.path.getsize(out) // 1024, 'KB')

def still(name, out, t, box=1400, rot=0):
    src = av.open(os.path.join(RAW, name + '.mp4'))
    vs = src.streams.video[0]
    for fr in src.decode(vs):
        if float(fr.pts * vs.time_base) >= t:
            im = fr.to_image()
            if rot:
                im = im.rotate(rot, expand=True)
            im.thumbnail((box, box), Image.LANCZOS)
            im.save(out, quality=80, optimize=True)
            break
    src.close()

# Grid entry on the home page: gantry moving inside the enclosure.
clip('20260426_192106', os.path.join(SITE, 'media', 'cnc-gantry.mp4'), 800, 600, 2, 10, crf=27)

# Article media.
PHOTOS = {
    '01': '20250726_172536',  # tube stock
    '02': '20250726_191846',  # frame tacked together
    '03': '20250727_125038',  # drilled tube
    '04': '20250727_112224',  # drill press
    '05': '20250802_115911',  # rails on the frame
    '06': '20250802_203742',  # rails, both sides
    '07': '20250804_202939',  # machined plate
    '08': '20250804_203114',  # machined plate
    '09': '20250807_164856',  # before paint
    '10': '20250807_173400',  # painted
    '11': '20260322_220214',  # connector panels
    '12': '20260426_194333',  # in the enclosure
    '13': '20260426_194415',  # enclosure, wide
}
for k, name in PHOTOS.items():
    print(k, photo(name, os.path.join(ART, k + '.jpg')))
still('20251002_171333', os.path.join(ART, 'e1.jpg'), 2.0)
clip('20250804_183617', os.path.join(ART, 'tormach.mp4'), 960, 540, 3, 10)
clip('20250923_162714', os.path.join(ART, 'first-motion.mp4'), 540, 960, 1, 10, rot=-90)
clip('20260426_192106', os.path.join(ART, 'gantry.mp4'), 960, 540, 2, 12)
