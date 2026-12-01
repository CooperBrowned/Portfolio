"""Real-time clip from Lumix V-Log footage: graded, white-balanced on a neutral area, locked to the subject.

    python -I tools/rt_grade.py CONFIG.json [preview]

  {"src": "H:/DCIM/117_PANA/P1177683.MOV", "out": "...mp4",
   "start": 0, "end": 33,                       # seconds
   "crop": [x, y, w, h],                        # source pixels (3:2 or whatever the output is)
   "work": [1344, 896], "size": [1200, 800],
   "neutral": [[x0,y0,x1,y1], ...],             # work pixels, things that are really grey (carbon weave)
   "neutral_time": 5,                           # frame used to fit the white balance
   "exposure": 1.0,
   "smooth_s": "lock",                          # "lock" = hold the subject still, or a Gaussian sigma in seconds
   "ref_frame": 400,                            # optional reference frame for the lock (default: middle)
   "trim": [a, b],                              # optional output range in seconds, relative to start
   "chroma_sigma": 2.5,                         # chroma noise reduction, Gaussian sigma in work pixels (0 = off)
   "tnr_r": 3, "tnr_s": 2.5}                    # temporal denoise on the locked frames: +-frames, s in noise sigmas

Pass 1 decodes a grey stream at the working size (CPU decode, scale_cuda) and finds SIFT features in every frame (low contrast
threshold; the laser spot and sparks masked out). Each frame is matched to the keyframes (every 12th frame) within
2.5 s, and keyframes to each other across the whole clip, with the Lowe ratio test (the periodic weave gives
ambiguous matches that drop out; dust specks, holes and cut edges remain) and RANSAC. All pairwise matches go into
one linear least-squares problem for an affine transform per frame (frame -> reference), then links the global
solution disagrees with are dropped and it is solved again. Every frame hangs off many keyframes and the keyframes
off each other, so errors don't accumulate the way chained frame-to-frame tracking does (which drifted 20-30 px,
partly from SIFT's sub-pixel bias on small motions). The result is cached next to "out".
Pass 2 decodes 10-bit at the working size (CPU decode + scale_cuda), grades, blurs chroma (the window passes almost no
blue, so the colour matrix amplifies chroma noise), warps each frame on the GPU, averages it with its locked
neighbours weighted by similarity (see emit), and pipes it to ffmpeg's NVENC encoder.
"""
import json, os, subprocess, sys, time
from collections import deque
import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image

FF = r'C:\Users\coope\tools\ffmpeg\bin\ffmpeg.exe'
dev = torch.device('cuda')
BLUE_OFF = 0.0
cfg = json.load(open(sys.argv[1]))
PREVIEW = len(sys.argv) > 2 and sys.argv[2] == 'preview'
W, H = cfg['work']; OW, OH = cfg['size']
x, y, w, h = cfg['crop']
SX, SY = round(5952 * W / w), round(3968 * H / h)
CX, CY = round(x * W / w), round(y * H / h)
t0, t1 = cfg['start'], cfg['end']


DECODE = cfg.get('decode', 'cpu')


def stream(vf, fmt, bpp, size):
    """Raw frames from ffmpeg. vf starts on the GPU (scale_cuda). Decoding is on the CPU by default, with the
    frames uploaded for scale_cuda: NVDEC mis-decoded a GOP of P1177684 (frames 303-311 at 12.6 s came out
    smeared, while the CPU decode is clean), and not even the same way every run. "decode": "nvdec" is faster."""
    hw = (['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda'] if DECODE == 'nvdec'
          else ['-init_hw_device', 'cuda=cu', '-filter_hw_device', 'cu'])
    if vf.startswith('cpu:'):             # whole chain on the CPU (proper area downscale), no upload
        hw, vf = [], vf[4:]
    elif DECODE != 'nvdec': vf = 'hwupload,' + vf
    cmd = [FF, '-v', 'error'] + hw + ['-ss', str(t0), '-to', str(t1),
           '-i', cfg['src'], '-an', '-vf', vf, '-f', 'rawvideo', '-pix_fmt', fmt, '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=size * bpp * 4)
    try:
        while True:
            b = p.stdout.read(size * bpp)
            if len(b) < size * bpp: break
            yield b
    finally:                          # also when the consumer stops early: don't leave a 6K decoder running
        if p.poll() is None: p.kill()
        p.stdout.close(); p.wait()


# ---------- pass 1: motion ----------
def features():
    """SIFT keypoints (x, y) and descriptors for every frame, at working size."""
    import cv2
    vf = f'scale_cuda={SX}:{SY}:format=nv12,hwdownload,format=nv12,crop={W}:{H}:{CX}:{CY},format=gray'
    sift = cv2.SIFT_create(5000, contrastThreshold=0.01)        # the footage is very low contrast
    clahe = cv2.createCLAHE(4.0, (8, 8))
    box = np.ones((61, 61), np.uint8)
    P, D = [], []
    for b in stream(vf, 'gray', 1, W * H):
        g = np.frombuffer(b, np.uint8).reshape(H, W)
        hot = cv2.dilate((g > np.percentile(g, 99.7)).astype(np.uint8), box)    # laser spot and sparks
        k, d = sift.detectAndCompute(clahe.apply(g), ((1 - hot) * 255).astype(np.uint8))
        P.append(np.float32([p.pt for p in k]).reshape(-1, 2))
        D.append(d if d is not None else np.zeros((0, 128), np.float32))
    return P, D


def motion():
    """Transforms frame -> reference (2x3, working pixels), from a global fit of pairwise matches. "track_model":
    "affine" (default) or "similarity". Affine is needed because the sheet is seen at a steep angle and the view
    changes slowly during the clip: with a similarity the in-focus band locked but the far edge of the sheet still
    drifted 4-7 px vertically."""
    cache = cfg['out'][:-4] + '_track.npz'
    model = cfg.get('track_model', 'affine'); NP = 6 if model == 'affine' else 4
    key = json.dumps([cfg['src'], t0, t1, cfg['work'], cfg['crop'], cfg.get('ref_frame'), model, DECODE])
    if os.path.exists(cache):
        z = np.load(cache)
        if str(z['key']) == key:
            print('motion from cache', cache); return z['T']
    import cv2
    import scipy.sparse as sp, scipy.sparse.linalg as spl
    t_start = time.time()
    P, D = features()
    N = len(P); ref = cfg.get('ref_frame', N // 2)
    print('features', N, 'frames', f'{time.time() - t_start:.0f}s', flush=True)
    Dt = [torch.from_numpy(d).to(dev) for d in D]
    Pt = [torch.from_numpy(p).to(dev) for p in P]

    def match(i, j):
        """Matches i -> j over the whole frame: Lowe ratio test (ambiguous weave matches drop out, the unique
        dust specks, hole and cut edges remain), then RANSAC with the tracking model."""
        if len(P[i]) < 40 or len(P[j]) < 40: return None
        v, ix = torch.topk(torch.cdist(Dt[i], Dt[j]), 2, dim=1, largest=False)
        ok = v[:, 0] < 0.75 * v[:, 1]
        qi = torch.nonzero(ok).flatten().cpu().numpy(); ti = ix[ok, 0].cpu().numpy()
        if len(qi) < 40: return None
        s, t = P[i][qi], P[j][ti]
        est = cv2.estimateAffine2D if model == 'affine' else cv2.estimateAffinePartial2D
        M, inl = est(s, t, method=cv2.RANSAC, ransacReprojThreshold=1.5, maxIters=5000, confidence=0.999)
        if M is None or inl.sum() < 40: return None
        inl = inl.ravel().astype(bool); s, t = s[inl], t[inl]
        e = float(np.sqrt((np.linalg.norm(s @ M[:, :2].T + M[:, 2] - t, axis=1) ** 2).mean()))
        return (s, t, e) if e < 1.0 else None

    c0, S0 = np.array([W / 2, H / 2]), W / 2                # normalised coordinates keep the solve well conditioned
    Nm = np.array([[1 / S0, 0, -c0[0] / S0], [0, 1 / S0, -c0[1] / S0], [0, 0, 1]])

    def solve(pairs, nmax=60):
        """Least squares over one transform per frame, linear in its parameters (normalised coordinates):
        matched points must land on the same reference position. Then re-gauged so frame ref is the identity.
        similarity: x' = a x - b y + c, y' = b x + a y + d;  affine: x' = a x + b y + c, y' = d x + e y + f."""
        rows, cols, vals = [], [], []
        r = 0; rng = np.random.default_rng(0)
        for (i, j), (s, t, e) in pairs.items():
            if len(s) > nmax: k = rng.choice(len(s), nmax, replace=False); s, t = s[k], t[k]
            n = len(s); wt = 1.0 / max(e, 0.3)
            for f, p, sign in ((i, s, 1.0), (j, t, -1.0)):
                p = (p - c0) / S0; X, Y = p[:, 0], p[:, 1]; o, z = np.ones(n), np.zeros(n)
                if model == 'affine': Rs = (np.stack([X, Y, o, z, z, z], 1), np.stack([z, z, z, X, Y, o], 1))
                else: Rs = (np.stack([X, -Y, o, z], 1), np.stack([Y, X, z, o], 1))
                for comp, R in enumerate(Rs):
                    rows.append(np.repeat(np.arange(n) * 2 + comp + r, NP)); cols.append(np.tile(np.arange(NP) + NP * f, n))
                    vals.append((sign * wt * R).ravel())
            r += 2 * n
        rows.append(r + np.arange(NP)); cols.append(NP * ref + np.arange(NP)); vals.append(np.full(NP, 100.0))
        b = np.zeros(r + NP); b[r:] = 100.0 * (np.array([1, 0, 0, 0, 1, 0.]) if model == 'affine' else np.array([1, 0, 0, 0.]))
        Am = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(r + NP, NP * N))
        q = spl.lsqr(Am, b, atol=1e-14, btol=1e-14, iter_lim=100000)[0].reshape(N, NP)
        if model == 'affine': Tn = np.array([[qq[:3], qq[3:], [0, 0, 1]] for qq in q])
        else: Tn = np.array([[[a, -bb, tx], [bb, a, ty], [0, 0, 1]] for a, bb, tx, ty in q])
        Tn = np.linalg.inv(Tn[ref]) @ Tn                    # exact gauge: reference = identity
        return (np.linalg.inv(Nm) @ Tn @ Nm)[:, :2]

    def resid(T, s, t, i, j):
        return float(np.sqrt((np.linalg.norm(s @ T[i][:, :2].T + T[i][:, 2] - t @ T[j][:, :2].T - T[j][:, 2], axis=1) ** 2).mean()))

    # Every frame to the keyframes within 2.5 s, and keyframes to each other at any distance: the far
    # keyframe links are what stop drift.
    keys = sorted(set(range(0, N, 12)) | {ref})
    pairs = {}
    for i in range(N):
        for kf in keys:
            if kf != i and abs(kf - i) <= 60 and (kf, i) not in pairs:
                m = match(i, kf)
                if m: pairs[(i, kf)] = m
    for a in keys:
        for b in keys:
            if b > a + 60:
                m = match(a, b)
                if m: pairs[(a, b)] = m
    T = solve(pairs)
    for rnd in range(3):                                    # drop links the global solution disagrees with
        bad = [k for k, (s, t, e) in pairs.items() if resid(T, s, t, *k) > 1.5]
        for k in bad: del pairs[k]
        T = solve(pairs)
    print('links', len(pairs), 'longest', max(abs(i - j) for i, j in pairs), f'{time.time() - t_start:.0f}s', flush=True)
    worst = np.zeros(N); deg = np.zeros(N, int)
    for (i, j), (s, t, e) in pairs.items():
        v = resid(T, s, t, i, j)
        for f in (i, j): worst[f] = max(worst[f], v); deg[f] += 1
    print(f'reference {ref}; links per frame min {deg.min()} median {int(np.median(deg))}; '
          f'worst pair residual per frame median {np.median(worst):.2f} max {worst.max():.2f} px')
    np.savez(cache, T=T, key=key, worst=worst, deg=deg)
    return T


def smooth(p, sigma):
    if sigma <= 0: return p
    k = np.arange(-int(4 * sigma), int(4 * sigma) + 1); k = np.exp(-0.5 * (k / sigma) ** 2); k /= k.sum()
    pad = len(k) // 2
    q = np.pad(p, ((pad, pad), (0, 0)), mode='edge')
    return np.stack([np.convolve(q[:, i], k, mode='valid') for i in range(p.shape[1])], 1)


def lock_crop(mats):
    """Largest output-aspect rectangle (not necessarily centred) inside every warped frame. Each warped frame is
    a convex quad, so the rectangle is inside it iff its four corners are: a linear programme in (cx, cy, s)."""
    from scipy.optimize import linprog
    a, b = OW / max(OW, OH), OH / max(OW, OH)               # half-extent per unit scale
    quad = np.array([[0, 0], [W, 0], [W, H], [0, H]], np.float64)
    Au, bu = [], []
    for A in mats:
        q = quad @ A[:, :2].T + A[:, 2]
        for k in range(4):
            p0, p1 = q[k], q[(k + 1) % 4]
            n = np.array([p1[1] - p0[1], p0[0] - p1[0]]); n /= np.linalg.norm(n)   # outward normal (clockwise in image coords)
            c = n @ p0
            Au.append([n[0], n[1], abs(n[0]) * a + abs(n[1]) * b]); bu.append(c)
    res = linprog([0, 0, -1], A_ub=Au, b_ub=bu, bounds=[(0, W), (0, H), (0, None)])
    s = res.x[2] * 0.995 - 1                                 # 1 px margin; then, among the crops that size, the one
    tx, ty = cfg.get('crop_center', [W / 2, H / 2])          # whose centre is nearest crop_center (L1, linear)
    Au2 = [[u[0], u[1], 0, 0] for u in Au] + [[1, 0, -1, 0], [-1, 0, -1, 0], [0, 1, 0, -1], [0, -1, 0, -1]]
    bu2 = [c - u[2] * s for u, c in zip(Au, bu)] + [tx, -tx, ty, -ty]
    res = linprog([0, 0, 1, 1], A_ub=Au2, b_ub=bu2, bounds=[(0, W), (0, H), (0, None), (0, None)])
    cx, cy = res.x[:2]
    cw = int(2 * s * a) // 2 * 2; ch = int(round(cw * OH / OW)) // 2 * 2
    return int(round(cx - cw / 2)), int(round(cy - ch / 2)), cw, ch


# ---------- grading ----------
def vlog_rgb(t):
    Y = t[0] / 1023.0; Cb, Cr = (t[1] - 512.0) / 896.0, (t[2] - 512.0) / 896.0
    rgb = torch.stack([Y + 1.5748 * Cr, Y - 0.1873 * Cb - 0.4681 * Cr, Y + 1.8556 * Cb])
    return torch.where(rgb < 0.181, (rgb - 0.125) / 5.6, torch.pow(10.0, (rgb - 0.598206) / 0.241514) - 0.00873)


def tone(x):
    x = torch.clamp(x, min=0)
    y = torch.clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0, 1)
    return torch.where(y <= 0.0031308, 12.92 * y, 1.055 * torch.pow(y, 1 / 2.4) - 0.055)


KR, KB = 0.2126, 0.0722
def to_ycc(img):
    Y = KR * img[0] + (1 - KR - KB) * img[1] + KB * img[2]
    return Y, torch.stack([(img[2] - Y) / (2 * (1 - KB)), (img[0] - Y) / (2 * (1 - KR))])


def from_ycc(Y, C):
    R = Y + 2 * (1 - KR) * C[1]; B = Y + 2 * (1 - KB) * C[0]
    return torch.stack([R, (Y - KR * R - KB * B) / (1 - KR - KB), B]).clamp(0, 1)


def gblur(C, sigma):
    """Separable Gaussian blur of a (c, h, w) tensor on the GPU."""
    if sigma <= 0: return C
    r = int(3 * sigma + 0.5); k = torch.exp(-0.5 * (torch.arange(-r, r + 1, device=dev, dtype=torch.float32) / sigma) ** 2)
    k = (k / k.sum()); c = C.shape[0]
    x = F.pad(C[None], (r, r, 0, 0), mode='reflect'); x = F.conv2d(x, k.view(1, 1, 1, -1).repeat(c, 1, 1, 1), groups=c)
    x = F.pad(x, (0, 0, r, r), mode='reflect'); x = F.conv2d(x, k.view(1, 1, -1, 1).repeat(c, 1, 1, 1), groups=c)
    return x[0]


def chroma_nr(img, sigma):
    """The window passes almost no blue, so the colour matrix amplifies chroma noise: blur Cb/Cr, keep luma."""
    if sigma <= 0: return img
    Y, C = to_ycc(img)
    return from_ycc(Y, gblur(C, sigma))


def noise_sigma(Y):
    """Spatial noise estimate (Immerkaer 1996): MAD-free, from a Laplacian-difference kernel; robust to texture."""
    k = torch.tensor([[1., -2., 1.], [-2., 4., -2.], [1., -2., 1.]], device=dev).view(1, 1, 3, 3)
    r = F.conv2d(Y[None, None], k)[0, 0]
    return float(np.sqrt(np.pi / 2) / 6 * r.abs().mean())


def nlm(img, Y, sigma, r=4, p=2, k=0.45):
    """Non-local means on the GPU. Every pixel becomes a weighted mean of pixels within +-r whose (2p+1)^2 luma
    patches look like its own: w = exp(-max(d - 2 sigma^2, 0) / (k sigma)^2), d = mean squared patch difference.
    Similar weave cells average together, so the noise drops while the weave edges stay."""
    if sigma <= 0: return img
    Hh, Ww = Y.shape
    Yp = F.pad(Y[None, None], (r, r, r, r), mode='reflect')[0, 0]
    Ip = F.pad(img[None], (r, r, r, r), mode='reflect')[0]
    num = torch.zeros_like(img); den = torch.zeros_like(Y)
    h2 = (k * sigma) ** 2; s2 = 2 * sigma ** 2
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            Ys = Yp[r + dy:r + dy + Hh, r + dx:r + dx + Ww]
            d = F.avg_pool2d(((Y - Ys) ** 2)[None, None], 2 * p + 1, 1, p, count_include_pad=False)[0, 0]
            w = torch.exp(-torch.clamp(d - s2, min=0) / h2)
            num += w * Ip[:, r + dy:r + dy + Hh, r + dx:r + dx + Ww]; den += w
    return num / den


def remove_cast(img, sigma, strength):
    """The carbon is neutral everywhere, so any broad colour across the frame is light, not material: subtract
    the low-frequency part of the chroma. Small coloured things (the laser glow, sparks) keep their colour."""
    if strength <= 0: return img
    Yc, C = to_ycc(img)
    return from_ycc(Yc, C - strength * gblur(C, sigma))


def frames10():
    # Area downscale on the CPU: every sensor pixel inside an output pixel is averaged (about 20 at 4.4x), which
    # takes the noise down ~4x before any denoising. scale_cuda's default is bilinear: it reads only the nearest
    # 2x2 pixels, so the noise survives and the fine weave aliases into frame-to-frame sparkle.
    if cfg.get('downscale', 'area') == 'area':
        vf = f'cpu:scale={SX}:{SY}:flags=area:in_range=pc:out_range=pc,crop={W}:{H}:{CX}:{CY},format=yuv444p16le'
    else:
        vf = f'scale_cuda={SX}:{SY}:format=p010le,hwdownload,format=p010le,crop={W}:{H}:{CX}:{CY},format=yuv444p16le'
    for b in stream(vf, 'yuv444p16le', 6, W * H):
        yield torch.from_numpy(np.frombuffer(b, np.uint16).astype(np.float32)).to(dev).reshape(3, H, W) / 64.0


def wb_gains():
    """Returns a 3x3 colour matrix. With "calib" (footage through the laser window), the calibrated window
    matrix K is used, with gains on R and G chosen so the neutral boxes come out grey (the window passes
    almost no blue, so blue can't be balanced directly). Without it, a plain white balance."""
    global t0
    keep = t0; t0 = cfg.get('neutral_time', t0)
    a = next(frames10()); t0 = keep
    lin = vlog_rgb(a)
    vals = torch.cat([lin[:, y0:y1, x0:x1].reshape(3, -1) for x0, y0, x1, y1 in cfg['neutral']], 1)
    s = vals.median(dim=1).values.double().cpu().numpy()
    if cfg.get('color') == 'none':        # camera colour as recorded: no calibration, no white balance
        print('colour correction off'); return torch.eye(3, device=dev), lin
    if 'calib' in cfg:
        K = np.array(json.load(open(cfg['calib']))['K'])
        # Unknowns: gains on R and G, and a black-level offset on blue (blue sits at the noise floor behind the
        # window, and a small offset there swings the result). Target: grey at the luminance of R and G alone.
        L = np.array([0.2126, 0.7152, 0.0722]) @ (K[:, :2] @ s[:2])
        A = np.stack([K[:, 0] * s[0], K[:, 1] * s[1], K[:, 2]], 1)
        g = np.linalg.solve(A, L * np.ones(3) - K[:, 2] * s[2])
        M = K @ np.diag([g[0], g[1], 1.0]); OFF = torch.tensor([0, 0, g[2]], dtype=torch.float32, device=dev)[:, None, None]
        print('neutral', s.round(4), 'gains', g[:2].round(3), 'blue offset', round(g[2], 4), '-> grey', (M @ (s + np.array([0, 0, g[2]]))).round(4))
        amt = cfg.get('color_amount', 1.0)   # partway correction: blend the matrix and offset toward "as recorded"
        if amt < 1.0:
            M = amt * M + (1 - amt) * np.eye(3); OFF = OFF * amt
            print(f'colour correction at {amt:.0%}')
        globals()['BLUE_OFF'] = OFF
    else:
        M = np.diag(s.mean() / s)
    return torch.tensor(M, dtype=torch.float32, device=dev), lin


def warp_affine(img, A):
    """Resample so each output pixel p (reference frame) takes the input at inverse(A) p. Pixel centres sit at
    integer coordinates (OpenCV's convention), which align_corners=False normalises as (2p + 1) / W - 1."""
    A3 = np.vstack([A, [0, 0, 1]]); Ai = np.linalg.inv(A3)
    N = np.array([[2 / W, 0, 1 / W - 1], [0, 2 / H, 1 / H - 1], [0, 0, 1]])        # pixel -> normalized
    theta = (N @ Ai @ np.linalg.inv(N))[:2]
    th = torch.tensor(theta, dtype=torch.float32, device=dev)[None]
    grid = F.affine_grid(th, (1, 3, H, W), align_corners=False)
    return F.grid_sample(img[None], grid, mode='bicubic', padding_mode='border', align_corners=False)[0]


def main():
    gains, lin = wb_gains()
    expo = cfg.get('exposure', 1.0)
    csig = cfg.get('chroma_sigma', 0)
    if PREVIEW:
        img = chroma_nr(tone(torch.einsum('ij,jhw->ihw', gains, lin + BLUE_OFF) * expo), csig)
        Image.fromarray((img * 255 + 0.5).clamp(0, 255).byte().permute(1, 2, 0).cpu().numpy()).save(cfg['out'][:-4] + '_preview.jpg', quality=88)
        print('preview written'); return
    mats = motion()
    # optional trim inside the tracked range (tracking runs over start..end, output over trim)
    f0, f1 = [round(v * 24000 / 1001) for v in cfg.get('trim', [0, (t1 - t0)])]
    f1 = min(f1, len(mats))
    mats = mats[f0:f1]
    if cfg.get('smooth_s', 'lock') != 'lock':
        # keep slow camera moves: smooth the per-frame parameters, correct only the difference
        sig = cfg['smooth_s'] * 24000 / 1001
        flat = mats.reshape(len(mats), 6)
        sm = smooth(flat, sig).reshape(-1, 2, 3)
        def comp(A, B):   # A after inverse(B)
            A3 = np.vstack([A, [0, 0, 1]]); B3 = np.vstack([B, [0, 0, 1]]); return (np.linalg.inv(B3) @ A3)[:2]
        mats = np.array([comp(mats[i], sm[i]) for i in range(len(mats))])
    xo, yo, cw, ch = lock_crop(mats)
    print(f'crop {cw}x{ch} at ({xo},{yo}) of {W}x{H} = {cw / W:.0%} wide; frames {f0}..{f1}')
    enc = subprocess.Popen([FF, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{OW}x{OH}',
                            '-r', '24000/1001', '-i', '-', '-c:v', 'h264_nvenc', '-preset', 'p7', '-tune', 'hq',
                            '-rc', 'vbr', '-cq', str(cfg.get('cq', 27)), '-b:v', '0', '-maxrate', cfg.get('maxrate', '4M'),
                            '-bufsize', '8M', '-pix_fmt', 'yuv420p', '-profile:v', 'high',
                            '-movflags', '+faststart', cfg['out']], stdin=subprocess.PIPE)
    poster = cfg.get('poster_frame', len(mats) // 2)
    R = cfg.get('tnr_r', 3); tnr_k = cfg.get('tnr_s', 2.5)
    buf = deque(maxlen=2 * R + 1)     # ring buffer of graded, locked, cropped frames: (index, rgb, luma)
    st = {'s': None, 'next': 0}

    def emit(c):
        """Temporal denoise on the locked frames: each neighbour k within +-R is averaged in per pixel with
        weight exp(-(|Y_k - Y_c| / s)^2), s = tnr_s x the luma noise. Static carbon averages down; the laser
        spot and sparks differ a lot from their neighbours, so they keep only the current frame. The luma
        difference is box-filtered 3x3 first so the weights follow the picture rather than the noise."""
        if R and st['s'] is None:     # luma noise from frame-to-frame differences (robust to sparks: MAD)
            d = torch.cat([(buf[k][2] - buf[k - 1][2]).flatten() for k in range(1, len(buf))])
            sig = float(1.4826 * d.abs().median() / 2 ** 0.5); st['s'] = tnr_k * sig
            print(f'luma noise {sig * 255:.2f}/255, tnr s = {st["s"] * 255:.2f}/255, +-{R} frames')
        cur = next(e for e in buf if e[0] == c)
        if R:
            num = cur[1].clone(); den = torch.ones_like(cur[2])
            for k, rgb, Yk in buf:
                if k == c or abs(k - c) > R: continue
                dif = F.avg_pool2d((Yk - cur[2])[None, None], 3, 1, 1, count_include_pad=False)[0, 0]
                wk = torch.exp(-(dif / st['s']) ** 2)
                num += wk * rgb; den += wk
            img = num / den
        else:
            img = cur[1]
        if cfg.get('nlm', 0):
            Yn = to_ycc(img)[0]
            if st.get('sn') is None:
                st['sn'] = noise_sigma(Yn); print(f'residual luma noise after temporal: {st["sn"] * 255:.2f}/255')
            img = nlm(img, Yn, st['sn'] * cfg['nlm'])
        img = remove_cast(img, cfg.get('cast_sigma', 60), cfg.get('cast_strength', 0))
        img = F.interpolate(img[None], size=(OH, OW), mode='bilinear', antialias=True, align_corners=False)[0]
        arr = (img * 255 + 0.5).clamp(0, 255).byte().permute(1, 2, 0).contiguous().cpu().numpy()
        enc.stdin.write(arr.tobytes())
        if c == poster: Image.fromarray(arr).save(cfg['out'][:-4] + '.jpg', quality=84, optimize=True)

    last = -1
    for n, a in enumerate(frames10()):
        if n < f0: continue
        if n >= f1: break
        i = last = n - f0
        img = chroma_nr(tone(torch.einsum('ij,jhw->ihw', gains, vlog_rgb(a) + BLUE_OFF) * expo), csig)
        img = warp_affine(img, mats[i]).clamp(0, 1)[:, yo:yo + ch, xo:xo + cw].contiguous()
        buf.append((i, img, to_ycc(img)[0]))
        while st['next'] <= i - R: emit(st['next']); st['next'] += 1
    while st['next'] <= last: emit(st['next']); st['next'] += 1
    done = st['next']
    enc.stdin.close(); enc.wait()
    print('wrote', cfg['out'], done, 'frames')


if __name__ == '__main__':
    main()
