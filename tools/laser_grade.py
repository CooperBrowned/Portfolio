"""Timelapse from Lumix V-Log footage shot through the laser's tinted window: graded, de-tinted, stabilized.

    python -I tools/laser_grade.py CONFIG.json

The config gives the source, the window to sample and the colour references:

  {"src": "...P1188159.MOV", "out": "site/projects/laser-pcbs/laser-copper.mp4",
   "start": 30, "end": 1380, "frames": 300,              # sampled evenly -> a 10 s loop at 30 fps
   "crop": [x, y, w, h],                                 # in source pixels, 4:3
   "work": [1120, 840], "size": [800, 600],              # working size (stabilization margin), output size
   "neutral": [[x0,y0,x1,y1], ...],                      # in work pixels: things that are really grey (the bed)
   "colors": [{"box": [x0,y0,x1,y1], "target": [r,g,b]}, ...],   # target sRGB 0-255 from photos outside the laser
   "exposure": 1.0, "stabilize": true, "ref_frame": 0,
   "mask_band": [x0,y0,x1,y1,halfwidth]}                 # optional, in output pixels: inpaint (e.g. an order code)

GPU: NVDEC decodes and scale_cuda crops/scales in ffmpeg; the grade, the alignment search and the warp run in
PyTorch on CUDA; x264 encodes. Decoding stays 10-bit (p010 -> 16-bit) so the log curve has headroom.
"""
import json, os, subprocess, sys
import numpy as np
import torch
import torch.nn.functional as F
import av
from fractions import Fraction
from PIL import Image

FF = r'C:\Users\coope\tools\ffmpeg\bin\ffmpeg.exe'
FP = r'C:\Users\coope\tools\ffmpeg\bin\ffprobe.exe'
dev = torch.device('cuda')
cfg = json.load(open(sys.argv[1]))
PREVIEW = len(sys.argv) > 2 and sys.argv[2] == 'preview'
W, H = cfg['work']
OW, OH = cfg['size']


# ---------- decode: evenly spaced frames, 10-bit, cropped and scaled on the GPU ----------
def times():
    n, t0, t1 = cfg['frames'], cfg['start'], cfg['end']
    return [t0 + (t1 - t0) * i / max(1, n - 1) for i in range(n)]


def decode(t):
    x, y, w, h = cfg['crop']
    cmd = [FF, '-v', 'error', '-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda', '-ss', f'{t:.3f}', '-i', cfg['src'],
           '-frames:v', str(cfg.get('avg_frames', 1)), '-an', '-vf',
           f'scale_cuda={round(5952 * W / w)}:{round(3968 * H / h)}:format=p010le,hwdownload,format=p010le,'
           f'crop={W}:{H}:{round(x * W / w)}:{round(y * H / h)},format=yuv444p16le',
           '-f', 'rawvideo', '-']
    return subprocess.run(cmd, capture_output=True).stdout


def frames(ts=None):
    """Seek to each time and decode one frame. A few ffmpegs run at once, but at most `jobs` frames are in
    flight: each 6K HEVC decode takes ~1.1 GB of RAM, so an unbounded pool runs the machine out of memory."""
    from concurrent.futures import ThreadPoolExecutor
    from collections import deque
    ts = ts if ts is not None else times()
    jobs = min(cfg.get('jobs', 3), 3)
    free_gb()
    with ThreadPoolExecutor(jobs) as ex:
        q = deque(); it = iter(enumerate(ts))
        for _ in range(jobs):
            nxt = next(it, None)
            if nxt: q.append((nxt[0], ex.submit(decode, nxt[1])))
        while q:
            i, fut = q.popleft(); raw = fut.result()
            nxt = next(it, None)
            if nxt: q.append((nxt[0], ex.submit(decode, nxt[1])))
            a = np.frombuffer(raw, np.uint16)
            n = a.size // (W * H * 3)
            if n == 0:
                print('short frame at', ts[i], a.size); continue
            yield i, a[:n * W * H * 3].reshape(n, 3, H, W)


def free_gb(need=6.0):
    """Refuse to start if the machine is short on RAM (keeps a reserve for everything else)."""
    import ctypes
    class MS(ctypes.Structure):
        _fields_ = [('l', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total', ctypes.c_ulonglong), ('avail', ctypes.c_ulonglong),
                    ('tp', ctypes.c_ulonglong), ('ap', ctypes.c_ulonglong), ('tv', ctypes.c_ulonglong), ('av', ctypes.c_ulonglong), ('x', ctypes.c_ulonglong)]
    m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    gb = m.avail / 2**30
    print(f'free RAM {gb:.1f} GB')
    if gb < need: raise SystemExit(f'only {gb:.1f} GB free; need {need} GB')


# ---------- V-Log -> scene linear (Panasonic V-Log curve) ----------
def yuv_to_vlog_rgb(a):
    t = torch.from_numpy(a.astype(np.float32)).to(dev) / 64.0          # 10-bit code values
    Y = t[0] / 1023.0
    Cb, Cr = (t[1] - 512.0) / 896.0, (t[2] - 512.0) / 896.0
    r = Y + 1.5748 * Cr
    g = Y - 0.1873 * Cb - 0.4681 * Cr
    b = Y + 1.8556 * Cb
    return torch.stack([r, g, b])


def vlog_to_linear(v):
    return torch.where(v < 0.181, (v - 0.125) / 5.6, torch.pow(10.0, (v - 0.598206) / 0.241514) - 0.00873)


def srgb_to_linear(c):
    c = np.asarray(c, np.float64) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_mean(a):
    """Average a burst of consecutive frames in linear light: the board is still over half a second, so noise
    drops by sqrt(n) and nothing smears (the laser spot becomes a short streak)."""
    acc = None
    for f in a:
        l = vlog_to_linear(yuv_to_vlog_rgb(f))
        acc = l if acc is None else acc + l
    return acc / len(a)


def gauss_blur(x, sigma):
    r = int(3 * sigma + 0.5); k = torch.arange(-r, r + 1, device=dev, dtype=torch.float32)
    k = torch.exp(-0.5 * (k / sigma) ** 2); k = k / k.sum()
    c = x.shape[0]
    x = F.conv2d(F.pad(x[None], (r, r, 0, 0), mode='replicate'), k.view(1, 1, 1, -1).repeat(c, 1, 1, 1), groups=c)
    x = F.conv2d(F.pad(x, (0, 0, r, r), mode='replicate'), k.view(1, 1, -1, 1).repeat(c, 1, 1, 1), groups=c)
    return x[0]


def chroma_nr(img, sigma):
    """Blur colour, keep luma: the noise left after rebuilding blue is mostly colour speckle."""
    if sigma <= 0: return img
    Y = 0.2126 * img[0] + 0.7152 * img[1] + 0.0722 * img[2]
    cb, cr = gauss_blur(torch.stack([img[2] - Y, img[0] - Y]), sigma)
    r, b = Y + cr, Y + cb
    g = (Y - 0.2126 * r - 0.0722 * b) / 0.7152
    return torch.stack([r, g, b])


def tone(x):
    # Filmic shoulder (Narkowicz ACES fit), then sRGB encode
    x = torch.clamp(x, min=0)
    y = (x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14)
    y = torch.clamp(y, 0, 1)
    return torch.where(y <= 0.0031308, 12.92 * y, 1.055 * torch.pow(y, 1 / 2.4) - 0.055)


def box_mean(lin, b):
    x0, y0, x1, y1 = b
    return lin[:, y0:y1, x0:x1].reshape(3, -1).median(dim=1).values.double().cpu().numpy()


# ---------- colour fit, on the reference frame ----------
def fit_colour(lin):
    """Colour through the tinted window.

    Calibration clip ("colors" given): white balance on the neutral boxes, then a 3x3 that keeps neutrals
    neutral and moves each reference colour to its target chromaticity. The combined matrix K and the corrected
    colour of each "anchors" box go to "calib_out".
    Other clips ("calib" given): the same K, with gains on R and G chosen so this clip's anchor boxes come out
    as they did in the calibration clip (same window and lights; this absorbs exposure and small lighting
    differences). Blue is left alone: the window passes almost none, so there is nothing to match.
    Returns K (3x3) applied to linear RGB."""
    lum = np.array([0.2126, 0.7152, 0.0722])
    if 'calib' in cfg:
        cal = json.load(open(cfg['calib'])); K = np.array(cal['K'])
        rows, tg = [], []
        for name, boxes in cfg['anchors'].items():
            s = np.mean([box_mean(lin, b) for b in boxes], axis=0)
            rows.append(np.stack([K[:, 0] * s[0], K[:, 1] * s[1]], 1)); tg.append(np.array(cal['anchors'][name]) - K[:, 2] * s[2])
        g = np.linalg.lstsq(np.concatenate(rows), np.concatenate(tg), rcond=None)[0]
        print('anchor gains', np.round(g, 3))
        return torch.tensor(K @ np.diag([g[0], g[1], 1.0]), dtype=torch.float32, device=dev), None
    neu = np.mean([box_mean(lin, b) for b in cfg['neutral']], axis=0)
    wb = neu.mean() / neu
    src, dst = [np.ones(3)], [np.ones(3)]
    for c in cfg.get('colors', []):
        s = box_mean(lin, c['box']) * wb
        tgt = srgb_to_linear(c['target'])
        tgt = tgt * (s @ lum) / (tgt @ lum)
        src.append(s / (s @ lum)); dst.append(tgt / (s @ lum))
    S, D = np.array(src), np.array(dst)
    M = (np.eye(3) + np.linalg.pinv(S) @ (D - S)).T
    K = M @ np.diag(wb)
    if 'calib_out' in cfg:
        anchors = {name: list(K @ np.mean([box_mean(lin, b) for b in boxes], axis=0)) for name, boxes in cfg.get('anchors', {}).items()}
        json.dump({'K': K.tolist(), 'anchors': anchors}, open(cfg['calib_out'], 'w'), indent=1)
        print('anchors', {k: np.round(v, 4) for k, v in anchors.items()})
    return torch.tensor(K, dtype=torch.float32, device=dev), neu


# ---------- alignment: translation by FFT phase correlation, refined to sub-pixel ----------
def gray_feat(img):
    g = img.mean(0)
    g = torch.clamp(g, max=torch.quantile(g[::8, ::8].flatten(), 0.98))   # ignore the laser spot and glare
    g = g - F.avg_pool2d(g[None, None], 31, 1, 15)[0, 0]                     # high-pass: edges, holes
    win = torch.hann_window(g.shape[0], device=dev)[:, None] * torch.hann_window(g.shape[1], device=dev)[None, :]
    return g * win


def shift_between(ref_f, f):
    R = torch.fft.rfft2(ref_f); G = torch.fft.rfft2(f)
    X = R * G.conj(); X = X / (X.abs() + 1e-9)
    c = torch.fft.irfft2(X, s=ref_f.shape)
    idx = torch.argmax(c); h, w = c.shape
    py, px = int(idx // w), int(idx % w)
    def sub(a, b, cc):  # parabola fit
        d = a - 2 * cc + b
        return 0.0 if abs(d) < 1e-12 else 0.5 * (a - b) / d
    dy = sub(c[(py - 1) % h, px].item(), c[(py + 1) % h, px].item(), c[py, px].item())
    dx = sub(c[py, (px - 1) % w].item(), c[py, (px + 1) % w].item(), c[py, px].item())
    sy = py + dy; sx = px + dx
    if sy > h / 2: sy -= h
    if sx > w / 2: sx -= w
    return sx, sy   # shift that moves f onto ref


def warp(img, sx, sy):
    _, h, w = img.shape
    theta = torch.tensor([[1, 0, -2 * sx / w], [0, 1, -2 * sy / h]], dtype=torch.float32, device=dev)[None]
    grid = F.affine_grid(theta, (1, 3, h, w), align_corners=False)
    return F.grid_sample(img[None], grid, mode='bilinear', padding_mode='border', align_corners=False)[0]


def main():
    out = cfg['out']
    graded, shifts = [], []
    WB = M = None; ref_feat = None; expo = cfg.get('exposure', 1.0)
    # Fit the colour on one frame where everything is visible (pads opened), then grade all frames with it
    _, a = next(frames([cfg.get('fit_time', cfg['end'])]))
    K, neu = fit_colour(linear_mean(a))
    ts = times()
    if PREVIEW:
        ts = [ts[0], ts[len(ts) // 2], cfg.get('fit_time', ts[-1])]
    for i, a in frames(ts):
        lin = linear_mean(a)
        c = torch.einsum('ij,jhw->ihw', K, lin) * expo
        img = chroma_nr(tone(c), cfg.get('chroma_nr', 2.5))
        if cfg.get('stabilize', True):
            f = gray_feat(img)
            if ref_feat is None: ref_feat = f
            sx, sy = shift_between(ref_feat, f)
            shifts.append((sx, sy))
        if PREVIEW:
            Image.fromarray((torch.clamp(img, 0, 1) * 255 + 0.5).byte().permute(1, 2, 0).cpu().numpy()).save(f'{out[:-4]}_preview{i}.jpg', quality=88)
            continue
        graded.append(img.half())            # keep on the GPU; ~6 MB a frame at 1120x840
        if i % 25 == 0: print(i, 'frames', flush=True)
    if PREVIEW:
        print('preview shifts', np.round(shifts, 2)); return
    sh = np.array(shifts) if shifts else np.zeros((len(graded), 2))
    print('shift x: %.1f..%.1f  y: %.1f..%.1f px' % (sh[:, 0].min(), sh[:, 0].max(), sh[:, 1].min(), sh[:, 1].max()))
    # Crop a 4:3 window inside what every frame covers once shifted
    mx = np.ceil(np.abs(sh[:, 0]).max()) + 2; my = np.ceil(np.abs(sh[:, 1]).max()) + 2
    s = min((W - 2 * mx) / W, (H - 2 * my) / H)
    cw, ch = int(W * s) // 4 * 4, int(H * s) // 3 * 3
    cw = min(cw, ch * 4 // 3); ch = cw * 3 // 4
    x0, y0 = (W - cw) // 2, (H - ch) // 2
    print('crop', cw, ch, 'from', W, H)
    dst = av.open(out, 'w', options={'movflags': '+faststart'})
    st = dst.add_stream('libx264', rate=30); st.width, st.height, st.pix_fmt = OW, OH, 'yuv420p'
    st.options = {'crf': str(cfg.get('crf', 24)), 'preset': 'slow'}
    band = cfg.get('mask_band'); mask = None
    wband = cfg.get('mask_band_work'); wmask = None
    poster_at = cfg.get('poster', len(graded) // 2)
    for n, img in enumerate(graded):
        img = img.float()
        if wband:   # inpaint in working pixels, before the stabilizing shift/crop, so it doesn't depend on them
            import cv2
            if wmask is None:
                wmask = np.zeros((H, W), np.uint8); bx0, by0, bx1, by1, hw = wband
                cv2.line(wmask, (bx0, by0), (bx1, by1), 255, 2 * hw)
            u8 = (torch.clamp(img, 0, 1) * 255 + 0.5).byte().permute(1, 2, 0).contiguous().cpu().numpy()
            u8 = cv2.inpaint(u8, wmask, 7, cv2.INPAINT_TELEA)
            img = torch.from_numpy(u8).to(dev).permute(2, 0, 1).float() / 255
        if shifts: img = warp(img, *sh[n])
        img = img[:, y0:y0 + ch, x0:x0 + cw]
        img = F.interpolate(img[None], size=(OH, OW), mode='bilinear', antialias=True, align_corners=False)[0]
        arr = (torch.clamp(img, 0, 1) * 255 + 0.5).byte().permute(1, 2, 0).contiguous().cpu().numpy()
        if band:
            import cv2
            if mask is None:
                mask = np.zeros((OH, OW), np.uint8); bx0, by0, bx1, by1, hw = band
                cv2.line(mask, (bx0, by0), (bx1, by1), 255, 2 * hw)
            arr = cv2.inpaint(arr, mask, 5, cv2.INPAINT_TELEA)
        fr = av.VideoFrame.from_ndarray(arr, format='rgb24'); fr.pts, fr.time_base = n, Fraction(1, 30)
        for p in st.encode(fr): dst.mux(p)
        if n == poster_at: Image.fromarray(arr).save(out[:-4] + '.jpg', quality=82, optimize=True)
    for p in st.encode(): dst.mux(p)
    dst.close()
    print(out, len(graded), 'frames')


if __name__ == '__main__':
    main()
