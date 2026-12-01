"""Video from a Lumix raw burst (RW2), graded like Cooper's Lightroom edit, denoised on the GPU.

    python -I tools/burst_video.py CONFIG.json [preview]

  {"files": ["H:/DCIM/117_PANA/P1177507.RW2", ...],   # in order
   "full": {"out": ".../l3-liftoff-6k-30fps.mp4", "fps": 30, "slow_out": ".../l3-liftoff-6k-10fps.mp4", "slow_fps": 10},
   "web":  {"out": "site/.../liftoff.mp4", "fps": 15, "crop": [x, y, w, h], "size": [800, 600]},   # crop in sensor px
   "exposure": 0.15, "highlights": -100, "shadows": 9, "tnr": 2, "chroma_nr": 2.0}

Grade (after Cooper's ACR settings on P1177536): camera white balance, +exposure in stops, highlight recovery
as a soft shoulder, a little shadow lift, the Adobe Color tone curve, sRGB. Noise: chroma blur, and a
motion-adaptive temporal average over +-tnr frames (the camera was fixed, so still background averages
down while the rocket, flame and smoke keep only the current frame).
Raw decoding is CPU (rawpy, 2 workers, ~0.5 GB each); everything after runs on the GPU; NVENC encodes.
"""
import ctypes, json, subprocess, sys
from collections import deque
from concurrent.futures import ProcessPoolExecutor
import numpy as np

FF = r'C:\Users\coope\tools\ffmpeg\bin\ffmpeg.exe'


def develop(path):
    import rawpy
    with rawpy.imread(path) as r:
        # linear 16-bit, camera WB, no auto brightening; ~144 MB per frame
        # adjust_maximum_thr=0: use the sensor's fixed white level. LibRaw's default re-derives it from each
        # frame's brightest pixels, so a frame with a glint or flame gets scaled differently -> brightness jumps.
        return r.postprocess(use_camera_wb=True, no_auto_bright=True, gamma=(1, 1), output_bps=16, user_flip=0,
                             adjust_maximum_thr=0.0)


def free_gb():
    class MS(ctypes.Structure):
        _fields_ = [('l', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total', ctypes.c_ulonglong), ('avail', ctypes.c_ulonglong),
                    ('a', ctypes.c_ulonglong), ('b', ctypes.c_ulonglong), ('c', ctypes.c_ulonglong), ('d', ctypes.c_ulonglong), ('e', ctypes.c_ulonglong)]
    m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.avail / 2**30


def main():
    import torch
    import torch.nn.functional as F
    from PIL import Image
    cfg = json.load(open(sys.argv[1])); preview = len(sys.argv) > 2 and sys.argv[2] == 'preview'
    dev = torch.device('cuda')
    gb = free_gb(); print(f'free RAM {gb:.1f} GB')
    if gb < 6: raise SystemExit('not enough free RAM')

    # Adobe Color tone curve from the XMP (0-255 points), as a 1D LUT on the GPU
    pts = np.array([[0, 0], [22, 16], [40, 35], [127, 127], [224, 230], [240, 246], [255, 255]], float) / 255
    xs = np.linspace(0, 1, 4096); lut = torch.tensor(np.interp(xs, pts[:, 0], pts[:, 1]), dtype=torch.float32, device=dev)

    mlut = torch.tensor(np.load(cfg['match_lut']), dtype=torch.float32, device=dev) if cfg.get('match_lut') else None

    def grade(lin):
        x = lin * (2 ** cfg.get('exposure', 0.0))
        # highlights -100: compress everything above 0.5 linear into a soft shoulder (keeps sky and flame detail)
        h = -cfg.get('highlights', 0) / 100.0
        k = 0.5
        x = torch.where(x > k, k + (x - k) / (1 + h * (x - k) / (1 - k) * 1.5), x)
        # shadows +N: lift the bottom of the range a little
        s = cfg.get('shadows', 0) / 100.0
        x = x + s * 0.06 * torch.exp(-x / 0.04)
        x = torch.clamp(x, 0, 1)
        y = torch.where(x <= 0.0031308, 12.92 * x, 1.055 * torch.pow(x, 1 / 2.4) - 0.055)
        y = lut[(y * 4095).long().clamp(0, 4095)]
        # Adobe's camera profiles carry more colour than a plain sRGB matrix: a little saturation
        Y = 0.2126 * y[0] + 0.7152 * y[1] + 0.0722 * y[2]
        y = (Y + cfg.get('saturation', 1.12) * (y - Y)).clamp(0, 1)
        if mlut is not None:   # per-channel tone match to a reference edit (built by matching quantiles on one frame)
            f = y * 255; i0 = f.floor().long().clamp(0, 254); fr = f - i0
            y = torch.stack([mlut[c][i0[c]] * (1 - fr[c]) + mlut[c][i0[c] + 1] * fr[c] for c in range(3)])
        return y

    def gauss(x, sigma):
        r = int(3 * sigma + 0.5); k = torch.exp(-0.5 * (torch.arange(-r, r + 1, device=dev, dtype=torch.float32) / sigma) ** 2); k /= k.sum()
        c = x.shape[0]
        x = F.conv2d(F.pad(x[None], (r, r, 0, 0), mode='replicate'), k.view(1, 1, 1, -1).repeat(c, 1, 1, 1), groups=c)
        return F.conv2d(F.pad(x, (0, 0, r, r), mode='replicate'), k.view(1, 1, -1, 1).repeat(c, 1, 1, 1), groups=c)[0]

    def chroma_nr(img, sigma):
        if sigma <= 0: return img
        Y = 0.2126 * img[0] + 0.7152 * img[1] + 0.0722 * img[2]
        cb, cr = gauss(torch.stack([img[2] - Y, img[0] - Y]), sigma)
        r, b = Y + cr, Y + cb
        return torch.stack([r, (Y - 0.2126 * r - 0.0722 * b) / 0.7152, b])

    def luma_small(img):
        Y = (0.2126 * img[0] + 0.7152 * img[1] + 0.0722 * img[2])[None, None]
        Y = F.avg_pool2d(Y, 4)[0, 0]
        Y = Y - F.avg_pool2d(Y[None, None], 31, 1, 15)[0, 0]          # high-pass: edges, not haze
        h, w = Y.shape
        return torch.fft.rfft2(Y * (torch.hann_window(h, device=dev)[:, None] * torch.hann_window(w, device=dev)[None, :])), (h, w)

    def shift_to(ref, img):
        """Sub-pixel translation that maps img onto ref (phase correlation at 1/4 size)."""
        (R, (h, w)), (G, _) = ref, luma_small(img)
        X = R * G.conj(); X = X / (X.abs() + 1e-9); c = torch.fft.irfft2(X, s=(h, w))
        i = int(torch.argmax(c)); py, px = i // w, i % w
        def sub(a, b, m):
            d = a - 2 * m + b
            return 0.0 if abs(d) < 1e-12 else 0.5 * (a - b) / d
        m = c[py, px].item()
        sy = py + sub(c[(py - 1) % h, px].item(), c[(py + 1) % h, px].item(), m)
        sx = px + sub(c[py, (px - 1) % w].item(), c[py, (px + 1) % w].item(), m)
        if sy > h / 2: sy -= h
        if sx > w / 2: sx -= w
        return sx * 4, sy * 4

    def warp(img, sx, sy):
        _, H, W = img.shape
        th = torch.tensor([[1, 0, -2 * sx / W], [0, 1, -2 * sy / H]], dtype=torch.float32, device=dev)[None]
        grid = F.affine_grid(th, (1, 3, H, W), align_corners=False)
        return F.grid_sample(img[None], grid, mode='bicubic', padding_mode='border', align_corners=False)[0]

    ref_fft = None
    files = cfg['files'][:3] if preview else cfg['files']
    T = cfg.get('tnr', 2)
    # noise level for the temporal weights, measured on the first two frames' difference in a flat sky patch
    ring, out_full, out_web, n_out = deque(), None, None, 0

    def open_enc(path, w, h, fps, hevc):
        args = [FF, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le' if hevc else 'rgb24', '-s', f'{w}x{h}', '-r', str(fps), '-i', '-']
        if hevc:
            args += ['-c:v', 'hevc_nvenc', '-preset', 'p7', '-tune', 'hq', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-rc', 'vbr', '-cq', '14', '-b:v', '0']
        else:
            args += ['-c:v', 'h264_nvenc', '-preset', 'p7', '-tune', 'hq', '-rc', 'vbr', '-cq', '24', '-b:v', '0', '-pix_fmt', 'yuv420p']
        return subprocess.Popen(args + ['-movflags', '+faststart', path], stdin=subprocess.PIPE)

    web = cfg['web']; full = cfg['full']
    sigma_n = None
    frames_full_cpu = []   # 16-bit graded full frames are piped straight out; keep nothing big on the CPU

    def emit(center_idx):
        nonlocal out_full, out_web, n_out, sigma_n
        cur = ring[center_idx].float()
        # motion-adaptive temporal average
        if T > 0 and len(ring) > 1:
            Yc = cur.mean(0)
            if sigma_n is None:
                o = (ring[1] if center_idx == 0 else ring[0]).float()
                d = (Yc - o.mean(0))
                sigma_n = float(torch.median(d.abs())) * 1.4826 / 1.414 + 1e-4   # per-frame noise from a two-frame difference
                print('noise sigma (display units)', round(sigma_n, 4))
            acc = cur.clone(); wsum = torch.ones_like(Yc)
            for j, f in enumerate(ring):
                if j == center_idx: continue
                f = f.float(); w = torch.exp(-((f.mean(0) - Yc) / (2.0 * sigma_n)) ** 2)
                acc += f * w; wsum += w
            cur = acc / wsum
        img = chroma_nr(cur, cfg.get('chroma_nr', 2.0)).clamp(0, 1)
        H, W = img.shape[1:]
        if preview:
            Image.fromarray((img * 255 + 0.5).byte().permute(1, 2, 0).cpu().numpy()).save(full['out'][:-4] + f'_preview{n_out}.jpg', quality=92)
            x, y, w, h = web['crop']
            Image.fromarray((img[:, y:y + h, x:x + w] * 255 + 0.5).byte().permute(1, 2, 0).cpu().numpy()).resize(tuple(web['size']), Image.LANCZOS).save(web['out'][:-4] + f'_preview{n_out}.jpg', quality=90)
            n_out += 1; return
        if out_full is None:
            out_full = open_enc(full['out'], W, H, full['fps'], True)
            out_web = open_enc(web['out'], *web['size'], web['fps'], False)
        out_full.stdin.write((img * 65535 + 0.5).to(torch.int32).clamp(0, 65535).permute(1, 2, 0).contiguous().cpu().numpy().astype('<u2').tobytes())
        x, y, w, h = web['crop']
        c = F.interpolate(img[:, y:y + h, x:x + w][None], size=tuple(web['size'][::-1]), mode='bilinear', antialias=True, align_corners=False)[0]
        arr = (c * 255 + 0.5).clamp(0, 255).byte().permute(1, 2, 0).contiguous().cpu().numpy()
        out_web.stdin.write(arr.tobytes())
        if n_out == web.get('poster', len(files) // 2):
            Image.fromarray(arr).save(web['out'][:-4] + '.jpg', quality=84, optimize=True)
        n_out += 1

    with ProcessPoolExecutor(2) as ex:
        futs = deque(ex.submit(develop, f) for f in files[:2]); nxt = 2
        g = -1; start = 0; next_emit = 0          # start = global index of ring[0]
        while futs:
            raw = futs.popleft().result()
            if nxt < len(files): futs.append(ex.submit(develop, files[nxt])); nxt += 1
            lin = torch.from_numpy(raw.astype(np.float32)).to(dev).permute(2, 0, 1) / 65535.0
            del raw
            img = grade(lin); del lin
            if ref_fft is None: ref_fft = luma_small(img)
            else:
                sx, sy = shift_to(ref_fft, img); img = warp(img, sx, sy).clamp(0, 1)
                print(f'  shift {sx:+.2f} {sy:+.2f} px', flush=True)
            ring.append(img.half()); g += 1
            print(g + 1, 'developed', flush=True)
            while next_emit <= g - T:              # window +-T around next_emit is complete
                emit(next_emit - start); next_emit += 1
                while start < next_emit - T: ring.popleft(); start += 1
        while next_emit <= g:                      # tail: shorter windows
            emit(next_emit - start); next_emit += 1
            while start < next_emit - T and len(ring) > 1: ring.popleft(); start += 1
    if out_full:
        out_full.stdin.close(); out_web.stdin.close(); out_full.wait(); out_web.wait()
        # the slow version is the same frames at a lower frame rate: rewrap, no re-encode
        if full.get('slow_out'):
            subprocess.run([FF, '-v', 'error', '-y', '-itsscale', str(full['fps'] / full['slow_fps']), '-i', full['out'], '-c', 'copy', '-movflags', '+faststart', full['slow_out']], check=True)
    print('frames out', n_out)


if __name__ == '__main__':
    main()
