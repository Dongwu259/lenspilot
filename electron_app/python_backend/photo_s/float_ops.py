"""photo_s/float_ops.py — float32 编辑算子（0.15.0 16-bit 渲染管线）

画布约定：float32 HxWx3，sRGB 编码显示域 [0,1]（与既有 8-bit 管线同观感）。
每个函数输入/输出新数组或原地返回，阶段末 clip 到 [0,1]（与旧管线的
Image.fromarray(uint8) 语义对齐，但保留 float 精度不做 8-bit 量化）。

设计：本模块实现既有 photo_s 算子的 float 等价物；8-bit 管线保持不动，
由 smoke_test/test_0_15_float.py 做逐算子 parity 约束。依赖 8-bit 第三方
算法（NLM/SCUNet/xphoto/inpaint/spots）以「8-bit 结果差分回贴」处理。
"""

import os

import numpy as np

from .grade import (
    _HSL_CENTERS, _HSL_SIGMA, _hue_distance_deg, _zone_mask,
    _point_color_mask, _parse_levels, _smoothstep,
    _to_hsv, _from_hsv,
)
from . import autotone as _auto_tone


def clip01(x):
    return np.clip(x, 0.0, 1.0)


def luma(arr):
    return (0.299 * arr[..., 0] + 0.587 * arr[..., 1]
            + 0.114 * arr[..., 2])


def _blur2d(x, radius):
    """float32 2-D Gaussian blur（cv2；失败回退手写可分离核）。"""
    try:
        import cv2
        return cv2.GaussianBlur(np.ascontiguousarray(x, dtype=np.float32),
                                (0, 0), float(max(1e-3, radius)))
    except Exception:
        r = max(1, int(round(float(radius) * 3)))
        k = np.exp(-0.5 * (np.arange(-r, r + 1) / max(1e-6, float(radius))) ** 2)
        k = (k / k.sum()).astype(np.float32)
        p = np.pad(x.astype(np.float32), ((r, r), (0, 0)), mode="edge")
        tmp = sum(k[i] * p[i:i + x.shape[0]] for i in range(2 * r + 1))
        p2 = np.pad(tmp, ((0, 0), (r, r)), mode="edge")
        return sum(k[i] * p2[:, i:i + x.shape[1]] for i in range(2 * r + 1))


def _blur3(arr, radius):
    return np.stack([_blur2d(arr[..., c], radius) for c in range(3)], -1)


# ── 基础影调 ─────────────────────────────────────────────────────────────────

def exposure(arr, ev=0.0):
    ev = float(ev or 0.0)
    if abs(ev) < 1e-4:
        return arr
    return clip01(arr * (1.0 + ev * 0.8))


def contrast(arr, factor=1.0):
    factor = float(factor if factor is not None else 1.0)
    if abs(factor - 1.0) < 1e-4:
        return arr
    mean = float(luma(arr).mean())
    return clip01(mean + (arr - mean) * max(0.0, factor))


def saturation(arr, factor=1.0):
    factor = float(factor if factor is not None else 1.0)
    if abs(factor - 1.0) < 1e-4:
        return arr
    g = luma(arr)[..., None]
    return clip01(g + (arr - g) * max(0.0, factor))


def warmth(arr, w=0.0):
    w = float(w or 0.0)
    if abs(w) < 1e-4:
        return arr
    out = arr.copy()
    if w > 0:
        out[..., 0] = clip01(arr[..., 0] * (1.0 + w * 0.3))
        out[..., 2] = clip01(arr[..., 2] * (1.0 - w * 0.3))
    else:
        a = abs(w)
        out[..., 2] = clip01(arr[..., 2] * (1.0 + a * 0.3))
        out[..., 0] = clip01(arr[..., 0] * (1.0 - a * 0.3))
    return out


def shadows_highlights(arr, shadows=0.0, highlights=0.0):
    sh = float(shadows or 0.0)
    hl = float(highlights or 0.0)
    if abs(sh) < 1e-4 and abs(hl) < 1e-4:
        return arr
    lum = luma(arr)
    sm = np.clip(1.0 - lum * 2.0, 0.0, 1.0)
    hm = np.clip(lum * 2.0 - 1.0, 0.0, 1.0)
    out = arr
    if abs(sh) > 1e-4:
        out = out + sh * 0.5 * sm[..., None]
    if abs(hl) > 1e-4:
        out = out - hl * 0.5 * hm[..., None]
    return clip01(out)


def whites_blacks(arr, whites=0.0, blacks=0.0):
    w = max(-1.0, min(1.0, float(whites or 0.0)))
    b = max(-1.0, min(1.0, float(blacks or 0.0)))
    if abs(w) < 1e-4 and abs(b) < 1e-4:
        return arr
    lum = luma(arr)
    out = arr
    if abs(w) > 1e-4:
        wm = _smoothstep(0.55, 1.0, lum)[..., None]
        scale = w * 0.35 * wm
        out = out + scale * ((1.0 - out) if w > 0 else out)
    if abs(b) > 1e-4:
        bm = (1.0 - _smoothstep(0.0, 0.45, lum))[..., None]
        scale = b * 0.35 * bm
        out = out + scale * ((1.0 - out) if b > 0 else out)
    return clip01(out)


# ── 锐化 / 局部对比 ──────────────────────────────────────────────────────────

def sharpen(arr, amount=0.0, radius=1.0, detail=25.0, masking=0.0):
    try:
        amount = max(0.0, min(150.0, float(amount or 0.0)))
        radius = max(0.1, min(3.0, float(1.0 if radius is None else radius)))
        detail = max(0.0, min(100.0, float(25.0 if detail is None else detail)))
        masking = max(0.0, min(100.0, float(masking or 0.0)))
    except (TypeError, ValueError):
        return arr
    if amount < 1e-4:
        return arr
    lum = luma(arr) * 255.0
    blur = _blur2d(lum, radius)
    base = lum - blur
    if detail > 0.01:
        fine_r = max(0.3, radius * 0.5)
        base = base + (detail / 100.0) * 0.5 * (lum - _blur2d(lum, fine_r))
    if masking > 0.01:
        gx = np.zeros_like(lum)
        gy = np.zeros_like(lum)
        gx[:, 1:-1] = (lum[:, 2:] - lum[:, :-2]) * 0.5
        gy[1:-1, :] = (lum[2:, :] - lum[:-2, :]) * 0.5
        grad = np.sqrt(gx * gx + gy * gy)
        hi = float(np.percentile(grad, 90)) if grad.size else 0.0
        t = (masking / 100.0) * max(hi, 1.0) * 0.6
        span = max(0.5, 0.25 * t + 0.5)
        tmask = _smoothstep(t, t + span, grad).astype(np.float32)
    else:
        tmask = 1.0
    delta = (amount / 100.0) * tmask * base
    return clip01(arr + delta[..., None] / 255.0)


def legacy_sharpness(arr, sharpness=0.0):
    """旧单滑杆 sharpness（PIL UnsharpMask(radius, percent, threshold=2) 等价）。"""
    s = float(sharpness or 0.0)
    if s <= 1e-3:
        return arr
    radius = max(0.5, s * 2.0)
    percent = int(s * 150)
    if percent <= 0:
        return arr
    rgb255 = arr * 255.0
    blur = _blur3(rgb255, radius)
    diff = rgb255 - blur
    gate = np.abs(diff) * 255.0 / 255.0  # diff in 0..255 units
    mask = (gate > 2.0).astype(np.float32)
    out = rgb255 + (percent / 100.0) * diff * mask
    return clip01(out / 255.0)


def _usm_contrast(arr, amount, radius):
    amount = float(amount or 0.0)
    if abs(amount) < 1e-4:
        return arr
    lum = luma(arr) * 255.0
    delta = lum - _blur2d(lum, radius)
    return clip01(arr + amount * delta[..., None] / 255.0)


def clarity(arr, amount=0.0):
    return _usm_contrast(arr, max(-1.0, min(1.0, float(amount or 0.0))), 60.0)


def texture(arr, amount=0.0):
    return _usm_contrast(arr, max(-1.0, min(1.0, float(amount or 0.0))), 4.0)


def export_sharpen(arr, amount=1.0):
    amount = float(amount or 0.0)
    if abs(amount) < 1e-4:
        return arr
    max_dim = max(arr.shape[0], arr.shape[1])
    radius = min(3.0, max(0.3, 0.5 + max_dim / 4000.0))
    return _usm_contrast(arr, amount, radius)


# ── LOG / LUT / WB / 色调 ────────────────────────────────────────────────────

def log_curve(arr, curve):
    key = str(curve or "").upper()
    if not key:
        return arr
    from .logcurve import LOG_CURVES, _srgb_oetf
    spec = LOG_CURVES.get(key)
    if not spec:
        raise ValueError(f"unsupported log curve {curve!r}")
    decode = spec["decode"]
    v = np.clip(arr, 0.0, 1.0)
    out = np.empty_like(v, dtype=np.float32)
    # 向量化逐通道求值（log 曲线的分段常数判断用 np.where 实现更快，但各曲线
    # 函数是标量 python；按唯一值/LUT 求值可避免逐像素调用）
    # 256 级解码 + 线性插值足够（sRGB 编码曲线平滑），精度与 8-bit LUT 一致且更细。
    grid = np.linspace(0.0, 1.0, 4097, dtype=np.float32)
    vals = np.array([max(0.0, min(1.0, decode(float(x)))) for x in grid],
                    dtype=np.float32)
    vals = np.array([max(0.0, min(1.0, _srgb_oetf(float(x)))) for x in vals],
                    dtype=np.float32)
    for c in range(3):
        out[..., c] = np.interp(v[..., c], grid, vals)
    return clip01(out)


def lut(arr, path):
    if not path or not os.path.exists(path):
        return arr
    from .lut import load_cube
    kind, size, table = load_cube(path)
    if kind == "1d":
        n = table.shape[0]
        grid = np.linspace(0.0, 1.0, n, dtype=np.float32)
        out = np.empty_like(arr, dtype=np.float32)
        for c in range(3):
            out[..., c] = np.interp(arr[..., c], grid, table[:, c])
        return clip01(out)
    n = table.shape[0]
    pos = np.clip(arr, 0.0, 1.0) * (n - 1)
    lo = np.floor(pos).astype(np.int32)
    hi = np.minimum(lo + 1, n - 1)
    frac = (pos - lo)[..., np.newaxis]
    r_lo, g_lo, b_lo = lo[..., 0], lo[..., 1], lo[..., 2]
    r_hi, g_hi, b_hi = hi[..., 0], hi[..., 1], hi[..., 2]
    fr, fg, fb = frac[..., 0, 0], frac[..., 1, 0], frac[..., 2, 0]
    c000 = table[b_lo, g_lo, r_lo]
    c001 = table[b_lo, g_lo, r_hi]
    c010 = table[b_lo, g_hi, r_lo]
    c011 = table[b_lo, g_hi, r_hi]
    c100 = table[b_hi, g_lo, r_lo]
    c101 = table[b_hi, g_lo, r_hi]
    c110 = table[b_hi, g_hi, r_lo]
    c111 = table[b_hi, g_hi, r_hi]
    c00 = c000 + (c001 - c000) * fr[..., None]
    c01 = c010 + (c011 - c010) * fr[..., None]
    c10 = c100 + (c101 - c100) * fr[..., None]
    c11 = c110 + (c111 - c110) * fr[..., None]
    c0 = c00 + (c01 - c00) * fg[..., None]
    c1 = c10 + (c11 - c10) * fg[..., None]
    return clip01(c0 + (c1 - c0) * fb[..., None])


def white_balance(arr, temp=None, tint=0.0, reference=None):
    gains = None
    if reference:
        try:
            from .adjust import _reference_gains
            gains = _reference_gains(reference)
        except Exception:
            return arr
    elif temp:
        try:
            from .adjust import _temperature_gains
            gains = _temperature_gains(float(temp))
        except (TypeError, ValueError):
            return arr
    if tint:
        t = max(-1.0, min(1.0, float(tint) / 100.0))
        gr, gg, gb = gains if gains is not None else (1.0, 1.0, 1.0)
        gains = (gr * (1.0 + 0.35 * t), gg * (1.0 - 0.35 * t),
                 gb * (1.0 + 0.35 * t))
    if gains is None:
        return arr
    g = np.asarray(gains, dtype=np.float32)
    return clip01(arr * g[None, None, :])


_SEPIA = np.array([[0.393, 0.769, 0.189],
                   [0.349, 0.686, 0.168],
                   [0.272, 0.534, 0.131]], dtype=np.float32)


def tone_adjustments(arr, grayscale=False, sepia=False):
    if grayscale:
        g = (0.299 * arr[..., 0] + 0.587 * arr[..., 1]
             + 0.114 * arr[..., 2])
        return np.repeat(g[..., None], 3, axis=2)
    if sepia:
        return clip01(arr @ _SEPIA.T)
    return arr


# ── 校准 / 色阶 / 曲线 ───────────────────────────────────────────────────────

def calibration(arr, cal):
    if not cal or not isinstance(cal, dict):
        return arr
    from calibration import (_SIGMA, _HUE_SCALE, _SAT_SCALE, _PRIMARIES)
    out = arr
    touched = False
    hue, sat, val = _to_hsv(out)
    hue_deg = hue * 360.0
    hue_shift = np.zeros_like(hue)
    sat_mult = np.ones_like(sat)
    for key_prefix, center in _PRIMARIES:
        h100 = float(cal.get(f"{key_prefix}_hue", 0) or 0)
        s100 = float(cal.get(f"{key_prefix}_sat", 0) or 0)
        if abs(h100) < 0.5 and abs(s100) < 0.5:
            continue
        touched = True
        dist = np.abs(_hue_distance_deg(hue_deg, center))
        w = np.exp(-(dist ** 2) / (2.0 * _SIGMA ** 2))
        hue_shift += (h100 * _HUE_SCALE) * w
        sat_mult *= (1.0 + s100 * _SAT_SCALE * w)
    if touched:
        hue = np.mod(hue + hue_shift / 360.0, 1.0)
        sat = np.clip(sat * np.clip(sat_mult, 0.2, 3.0), 0.0, 1.0)
        out = _from_hsv(hue, sat, val)
    t = float(cal.get("shadows_tint", 0) or 0)
    if abs(t) >= 0.5:
        luma_ = luma(out)
        shadow = np.clip(1.0 - luma_ * 2.2, 0.0, 1.0)[..., None]
        amt = (abs(t) / 100.0) * 0.25
        if t < 0:
            delta = np.stack([-0.5 * amt + np.zeros_like(out[..., 0]),
                              np.full_like(out[..., 0], amt),
                              -0.5 * amt + np.zeros_like(out[..., 0])], -1)
        else:
            delta = np.stack([np.full_like(out[..., 0], amt),
                              -amt + np.zeros_like(out[..., 0]),
                              np.full_like(out[..., 0], amt)], -1)
        out = clip01(out + delta * shadow)
    return clip01(out)


def levels(arr, black=0.0, white=255.0, gamma=1.0):
    try:
        black, white, gamma = _parse_levels(f"{black},{white},{gamma}")
    except Exception:
        return arr
    if black <= 0.0 and white >= 255.0 and gamma == 1.0:
        return arr
    b, w = black / 255.0, white / 255.0
    t = np.clip((arr - b) / max(1e-6, (w - b)), 0.0, 1.0)
    return clip01(np.power(t, 1.0 / gamma, dtype=np.float32))


def _curve_eval(points, x01):
    """PCHIP monotone curve evaluated as a 65536-entry float LUT (16-bit exact)."""
    pts = sorted((float(a), float(b)) for a, b in points)
    deduped = []
    for x, y in pts:
        if deduped and x == deduped[-1][0]:
            deduped[-1] = (x, y)
        else:
            deduped.append((x, y))
    xs = [p[0] for p in deduped]
    ys = [p[1] for p in deduped]
    if xs[0] > 0.0:
        xs = [0.0] + xs
        ys = [ys[0]] + ys
    if xs[-1] < 255.0:
        xs = xs + [255.0]
        ys = ys + [ys[-1]]
    xs = np.asarray(xs, dtype=np.float64)
    ys = np.asarray(ys, dtype=np.float64)
    n = len(xs)
    dx = np.diff(xs)
    dy = np.diff(ys)
    m = np.zeros(n)
    if n == 2:
        m[:] = dy[0] / dx[0]
    else:
        m[1:-1] = 0.5 * (dy[:-1] / dx[:-1] + dy[1:] / dx[1:])
        for i in range(1, n - 1):
            if dy[i - 1] * dy[i] <= 0:
                m[i] = 0.0
            else:
                a, b = dy[i - 1] / dx[i - 1], dy[i] / dx[i]
                w1, w2 = 2.0 * dx[i] + dx[i - 1], dx[i] + 2.0 * dx[i - 1]
                denom = w1 / a + w2 / b
                m[i] = (w1 + w2) / denom if denom else 0.0
        m[0] = dy[0] / dx[0]
        m[-1] = dy[-1] / dx[-1]
    n_lut = 65536
    xq = np.linspace(0.0, 255.0, n_lut, dtype=np.float64)
    idx = np.clip(np.searchsorted(xs, xq) - 1, 0, n - 2)
    h = dx[idx]
    t = (xq - xs[idx]) / h
    h00 = (1.0 + 2.0 * t) * (1.0 - t) ** 2
    h10 = t * (1.0 - t) ** 2
    h01 = t * t * (3.0 - 2.0 * t)
    h11 = t * t * (t - 1.0)
    out = (h00 * ys[idx] + h10 * h * m[idx]
           + h01 * ys[idx + 1] + h11 * h * m[idx + 1])
    lut = np.clip(out / 255.0, 0.0, 1.0).astype(np.float32)
    inp = np.clip(np.asarray(x01, dtype=np.float32), 0.0, 1.0)
    ii = np.rint(inp * (n_lut - 1)).astype(np.int32)
    return lut[ii]

def curves(arr, channel_points):
    if not channel_points:
        return arr
    out = arr.copy()
    if "rgb" in channel_points:
        for c in range(3):
            out[..., c] = _curve_eval(channel_points["rgb"], arr[..., c])
    for c, ch in enumerate(("r", "g", "b")):
        if ch in channel_points:
            out[..., c] = _curve_eval(channel_points[ch], arr[..., c])
    return clip01(out)


# ── 色彩（vibrance/HSL/grading/wheels/dehaze） ────────────────────────────────

def vibrance(arr, amount=0.0):
    amount = max(-1.0, min(1.0, float(amount or 0.0)))
    if abs(amount) < 1e-4:
        return arr
    hue, sat, val = _to_hsv(arr)
    new_sat = sat + (1.0 - sat) * amount if amount > 0 else sat * (1.0 + amount)
    new_sat = np.clip(new_sat, 0.0, 1.0)
    new_sat[sat < 1e-3] = 0.0
    return clip01(_from_hsv(hue, new_sat, val))


def hsl(arr, adjustments):
    if not adjustments:
        return arr
    hue, sat, val = _to_hsv(arr)
    hue_deg = hue * 360.0
    hue_shift = np.zeros_like(hue)
    sat_shift = np.zeros_like(sat)
    lum_shift = np.zeros_like(val)
    for color, triple in adjustments.items():
        if color not in _HSL_CENTERS:
            continue
        dh, ds, dl = (list(triple) + [0, 0, 0])[:3]
        center = _HSL_CENTERS[color]
        dist = np.abs(_hue_distance_deg(hue_deg, center))
        mask = np.exp(-(dist ** 2) / (2.0 * _HSL_SIGMA ** 2))
        hue_shift += (float(dh) / 360.0) * mask
        sat_shift += float(ds) * mask
        lum_shift += float(dl) * mask
    return clip01(_from_hsv(np.mod(hue + hue_shift, 1.0),
                           np.clip(sat + sat_shift, 0.0, 1.0),
                           np.clip(val + lum_shift, 0.0, 1.0)))


def color_grading(arr, shadows=None, midtones=None, highlights=None):
    zones = {"shadows": shadows, "midtones": midtones, "highlights": highlights}
    if not any(z is not None for z in zones.values()):
        return arr
    hue, sat, val = _to_hsv(arr)
    hue_shift = np.zeros_like(hue)
    sat_shift = np.zeros_like(sat)
    lum_shift = np.zeros_like(val)
    for zone, zval in zones.items():
        if zval is None:
            continue
        try:
            hue_deg, sat_strength = zval[0], zval[1]
            lum_strength = zval[2] if len(zval) > 2 else 0.0
        except Exception:
            continue
        strength = max(-1.0, min(1.0, float(sat_strength)))
        lum_strength = max(-1.0, min(1.0, float(lum_strength)))
        if abs(strength) < 1e-4 and abs(lum_strength) < 1e-4:
            continue
        target = ((float(hue_deg) % 360.0) / 360.0) % 1.0
        mask = _zone_mask(zone, val)
        if abs(strength) >= 1e-4:
            delta = ((target - hue + 0.5) % 1.0) - 0.5
            hue_shift += delta * abs(strength) * mask
            sat_shift += strength * mask
        if abs(lum_strength) >= 1e-4:
            lum_shift += lum_strength * mask
    return clip01(_from_hsv(np.mod(hue + hue_shift, 1.0),
                           np.clip(sat + sat_shift, 0.0, 1.0),
                           np.clip(val + lum_shift, 0.0, 1.0)))


def point_color(arr, targets):
    if not targets:
        return arr
    hue, sat, val = _to_hsv(arr)
    hue_deg = hue * 360.0
    hue_shift = np.zeros_like(hue)
    sat_shift = np.zeros_like(sat)
    lum_shift = np.zeros_like(val)
    for t in targets:
        try:
            r, g, b, dh, ds, dl, rng = t
        except Exception:
            continue
        if dh == 0.0 and ds == 0.0 and dl == 0.0:
            continue
        mask = _point_color_mask(hue_deg, sat, val, r, g, b, rng)
        hue_shift += (dh / 360.0) * mask
        sat_shift += ds * mask
        lum_shift += dl * mask
    if not (hue_shift.any() or sat_shift.any() or lum_shift.any()):
        return arr
    return clip01(_from_hsv(np.mod(hue + hue_shift, 1.0),
                           np.clip(sat + sat_shift, 0.0, 1.0),
                           np.clip(val + lum_shift, 0.0, 1.0)))


def color_wheels(arr, wheels):
    try:
        from . import color_wheels as cw
        active = cw.normalize_color_wheels(wheels)
        if not active:
            return arr
        lin = cw._srgb_to_linear(np.clip(arr, 0.0, 1.0))
        L, a, b = cw._linear_to_oklab(lin)
        dL = np.zeros_like(L)
        da = np.zeros_like(a)
        db = np.zeros_like(b)
        masks = cw._zone_masks(L)
        for zone, (hue, sat, lum) in active.items():
            ang = np.float32(np.deg2rad(hue))
            c, s = np.float32(np.cos(ang)), np.float32(np.sin(ang))
            w = np.ones_like(L) if zone == "offset" else masks[zone]
            if abs(sat) >= 1e-4:
                da += np.float32(sat * cw._CHROMA_GAIN) * c * w
                db += np.float32(sat * cw._CHROMA_GAIN) * s * w
            if abs(lum) >= 1e-4:
                dL += np.float32(lum * cw._LUM_GAIN) * w
        L2 = np.clip(L + dL, 0.0, 1.0)
        r2, g2, b2 = cw._oklab_to_linear(L2, a + da, b + db)
        lin2 = np.clip(np.stack([r2, g2, b2], axis=-1), 0.0, 1.0)
        return clip01(cw._linear_to_srgb(lin2))
    except Exception:
        return arr


def dehaze(arr, amount=0.0):
    amount = max(-1.0, min(1.0, float(amount or 0.0)))
    if abs(amount) < 1e-4:
        return arr
    dark = np.min(arr, axis=-1)
    flat = dark.reshape(-1)
    k = max(1, int(flat.size * 0.001))
    idx = np.argpartition(flat, -k)[-k:]
    A = arr.reshape(-1, 3)[idx].mean(axis=0) + 1e-6
    w = 0.95
    t = 1.0 - w * dark / max(float(A.max()), 1e-6)
    t_ref = np.clip(_blur2d(np.clip(t, 0.0, 1.0).astype(np.float32), 8.0),
                    0.1, 1.0)
    if amount > 0:
        J = (arr - A) / t_ref[..., None] + A
        out = arr + (J - arr) * amount
    else:
        out = arr * (1.0 + amount) + A * (-amount)
    return clip01(out)


def vignette(arr, amount=0.5, midpoint=0.5, feather=0.5):
    amount = float(amount or 0.0)
    if not amount:
        return arr
    h, w = arr.shape[:2]
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    nx = (x - (w - 1) / 2.0) / max(w / 2.0, 1.0)
    ny = (y - (h - 1) / 2.0) / max(h / 2.0, 1.0)
    r = np.sqrt(nx ** 2 + ny ** 2)
    e1 = min(1.0, midpoint + feather)
    mask = 1.0 - amount * _smoothstep(midpoint, e1, r)
    return clip01(arr * mask[..., None].astype(np.float32))


def grain(arr, amount=0.1, size=1.0, seed=None):
    amount = float(amount or 0.0)
    if not amount:
        return arr
    h, w = arr.shape[:2]
    if seed is None:
        seed = (w * 73856093) ^ (h * 19349663)
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal((h, w)).astype(np.float32)
    if size > 1.0:
        from PIL import Image, ImageFilter
        noise_img = Image.fromarray(
            (np.clip(noise * 127.5 + 127.5, 0, 255)).astype(np.uint8), "L")
        noise_img = noise_img.filter(ImageFilter.GaussianBlur(radius=size - 1.0))
        noise = (np.asarray(noise_img, dtype=np.float32) - 127.5) / 127.5
    lum = np.clip(np.max(arr, axis=-1), 0.0, 1.0)
    weight = np.clip(1.0 - np.abs(lum - 0.5) * 1.4, 0.0, 1.0)
    out = arr + (noise * weight)[..., None] * amount * 0.15
    return clip01(out)


def auto_exposure(arr, target=0.45):
    try:
        target = max(0.01, min(0.99, float(target)))
    except (TypeError, ValueError):
        return arr
    from PIL import Image
    base8 = np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
    sample = Image.fromarray(base8, "RGB").convert("L")
    sample.thumbnail((128, 128))
    px = list(sample.getdata())
    cur = (sum(px) / len(px) / 255.0) if px else 0.5
    if cur <= 0:
        return arr
    return clip01(arr * (target / cur))


# ── 自动色阶 / 光学（旧滑杆） ──────────────────────────────────────────────────

def auto_levels(arr, clip_percent=2.0):
    arr = clip01(arr)
    from PIL import Image
    base8 = np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
    sample = Image.fromarray(base8, "RGB").convert("L")
    sample.thumbnail((256, 256))
    hist = sample.histogram()
    total = sum(hist)
    if total == 0:
        return arr
    cut = total * clip_percent / 100.0
    lo = 0
    acc = 0
    for i, c in enumerate(hist):
        acc += c
        if acc >= cut:
            lo = i
            break
    hi = 255
    acc = 0
    for i in range(255, -1, -1):
        acc += hist[i]
        if acc >= cut:
            hi = i
            break
    if hi <= lo:
        return arr
    x = arr * 255.0
    return clip01((x - lo) / float(hi - lo))


def defringe(arr, purple=0.0, green=0.0):
    try:
        p = max(0.0, min(100.0, float(purple or 0.0)))
        g = max(0.0, min(100.0, float(green or 0.0)))
    except (TypeError, ValueError):
        return arr
    if p < 1e-3 and g < 1e-3:
        return arr
    hue, sat, val = _to_hsv(arr)
    hue_deg = hue * 360.0
    t = np.zeros_like(hue)
    sat_gate = _smoothstep(0.12, 0.45, sat)
    val_gate = _smoothstep(0.15, 0.55, val)
    if p > 1e-3:
        dist = np.abs(_hue_distance_deg(hue_deg, 300.0))
        hm = np.exp(-(dist ** 2) / (2.0 * 35.0 ** 2))
        t = np.maximum(t, (p / 100.0) * hm * sat_gate * val_gate)
    if g > 1e-3:
        dist = np.abs(_hue_distance_deg(hue_deg, 120.0))
        hm = np.exp(-(dist ** 2) / (2.0 * 30.0 ** 2))
        t = np.maximum(t, (g / 100.0) * hm * sat_gate * val_gate)
    return clip01(_from_hsv(hue, np.clip(sat * (1.0 - t), 0.0, 1.0), val))


def optics_profile(arr, prof):
    """0.15.0 镜头档案（畸变/TCA/暗角）float 路径。"""
    try:
        from optics_profile import apply_optics_profile_float
        return apply_optics_profile_float(arr, prof)
    except Exception:
        return arr


def optics_legacy(arr, optics):
    """旧 optics 滑杆（distortion / ca / vig / vig_mid）的 float 等价实现。"""
    if not optics or not isinstance(optics, dict):
        return arr
    d = float(optics.get("distortion", 0) or 0)
    ca = float(optics.get("ca", 0) or 0)
    vg = float(optics.get("vig", 0) or 0)
    mid = max(0.0, min(100.0, float(optics.get("vig_mid", 0) or 0)))
    ca_r = optics.get("ca_r")
    ca_b = optics.get("ca_b")
    ca_r = float(ca_r if ca_r is not None else ca)
    ca_b = float(ca_b if ca_b is not None else ca)
    if abs(d) < 0.5 and abs(ca_r) < 0.5 and abs(ca_b) < 0.5 and abs(vg) < 0.5:
        return arr
    try:
        import cv2
    except Exception:
        return arr
    h, w = arr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    nx = (np.arange(w, dtype=np.float32) - cx) / (w / 2.0)
    ny = (np.arange(h, dtype=np.float32) - cy) / (h / 2.0)
    X, Y = np.meshgrid(nx, ny)
    from optics_fix import _auto_scale
    k = max(-0.25, min(0.25, d / 100.0 * 0.25))
    s = _auto_scale(k)
    Xs, Ys = X * s, Y * s
    R2s = Xs * Xs + Ys * Ys
    factor = 1.0 + k * R2s
    ca_r_amt = max(-0.02, min(0.02, ca_r / 100.0 * 0.01))
    ca_b_amt = max(-0.02, min(0.02, ca_b / 100.0 * 0.01))
    out = arr
    if abs(k) > 1e-4 or abs(ca_r_amt) > 1e-4 or abs(ca_b_amt) > 1e-4:
        if abs(ca_r_amt) > 1e-4 or abs(ca_b_amt) > 1e-4:
            out = np.empty_like(arr)
            for ch, amt in ((0, ca_r_amt), (1, 0.0), (2, ca_b_amt)):
                f = 1.0 + amt
                mx = np.clip(cx + Xs * factor * f * (w / 2.0), 0, w - 1).astype(np.float32)
                my = np.clip(cy + Ys * factor * f * (h / 2.0), 0, h - 1).astype(np.float32)
                out[..., ch] = cv2.remap(np.ascontiguousarray(arr[..., ch]), mx, my,
                                         cv2.INTER_LINEAR)
        else:
            mx = np.clip(cx + Xs * factor * (w / 2.0), 0, w - 1).astype(np.float32)
            my = np.clip(cy + Ys * factor * (h / 2.0), 0, h - 1).astype(np.float32)
            out = cv2.remap(np.ascontiguousarray(arr), mx, my, cv2.INTER_LINEAR)
    if abs(vg) > 0.5:
        rs = factor
        R2src = R2s * rs * rs
        t = np.clip(R2src / 2.0, 0.0, 1.0)
        gamma = 1.0 + (mid / 100.0) * 3.0
        gain = 1.0 + (vg / 100.0) * 2.0 * np.power(t, gamma)
        out = clip01(out * gain[..., None].astype(np.float32))
    return clip01(out)


# ── 8-bit 算法边界（差分回贴） ─────────────────────────────────────────────────

def _delta_8bit(arr, fn):
    """在 uint8 视图上运行旧算法，把 delta 以 float 加回画布。"""
    from PIL import Image
    base8 = np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
    try:
        out = fn(Image.fromarray(base8, "RGB"))
        out8 = np.asarray(out.convert("RGB"), dtype=np.uint8)
    except Exception:
        return arr
    delta = (out8.astype(np.float32) - base8.astype(np.float32)) / 255.0
    return clip01(arr + delta)


def noise_reduction(arr, nr):
    if not isinstance(nr, dict):
        return arr
    lum = float(nr.get("luminance") or 0.0)
    col = float(nr.get("color") or 0.0)
    if lum <= 1e-3 and col <= 1e-3:
        return arr
    det = float(nr.get("detail") if nr.get("detail") is not None else 50.0)
    con = float(nr.get("contrast") or 0.0)

    def _fn(img):
        from .denoise import apply_noise_reduction, apply_denoise
        try:
            return apply_noise_reduction(img, luminance=lum, color=col,
                                         detail=det, contrast=con)
        except Exception:
            return apply_denoise(img, strength=max(lum, col) / 5.0)

    return _delta_8bit(arr, _fn)


def denoise_legacy(arr, denoise=0):
    d = float(denoise or 0)
    if d <= 0:
        return arr

    def _fn(img):
        if d >= 15:
            try:
                from scunet_denoise import apply_scunet
                return apply_scunet(img, strength=d)
            except Exception:
                pass
        from .denoise import apply_denoise
        return apply_denoise(img, strength=d)

    return _delta_8bit(arr, _fn)


def spots(arr, spots=None, redeye=None):
    if not (spots or redeye):
        return arr

    def _fn(img):
        from local_spots import apply_spots
        return apply_spots(img, spots, redeye)

    return _delta_8bit(arr, _fn)


# ── 局部蒙版 ────────────────────────────────────────────────────────────────

def _local_adjustments(arr, adj):
    """14 项局部调整的 float 版本（语义同 local_masks._apply_local_adjustments）。"""
    ev = float(adj.get("exposure", 0.0) or 0.0)
    if abs(ev) > 1e-3:
        arr = exposure(arr, ev)
    ct = float(adj.get("contrast", 1.0) or 1.0)
    if abs(ct - 1.0) > 1e-3:
        arr = contrast(arr, ct)
    sat = float(adj.get("saturation", 1.0) or 1.0)
    if abs(sat - 1.0) > 1e-3:
        arr = saturation(arr, sat)
    w = float(adj.get("warmth", 0.0) or 0.0)
    if abs(w) > 1e-3:
        arr = warmth(arr, w)
    tint = float(adj.get("tint", 0.0) or 0.0)
    if abs(tint) > 1e-3:
        out = arr.copy()
        out[..., 1] = clip01(arr[..., 1] * (1.0 - 0.25 * tint))
        arr = out
    arr = shadows_highlights(arr, adj.get("shadows", 0.0), adj.get("highlights", 0.0))
    wb = float(adj.get("whites", 0.0) or 0.0)
    bb = float(adj.get("blacks", 0.0) or 0.0)
    if abs(wb) > 1e-3 or abs(bb) > 1e-3:
        arr = whites_blacks(arr, wb, bb)
    sp = float(adj.get("sharpness", 0.0) or 0.0)
    if sp > 1e-3:
        arr = legacy_sharpness(arr, sp)
    for key, fn in (("clarity", clarity), ("texture", texture),
                    ("dehaze", dehaze), ("vibrance", vibrance)):
        v = float(adj.get(key, 0.0) or 0.0)
        if abs(v) > 1e-3:
            arr = fn(arr, v)
    return arr


def masks(arr, masks_list):
    if not masks_list or not isinstance(masks_list, list):
        return arr
    from PIL import Image
    import local_masks as lm
    out = arr
    for m in masks_list:
        try:
            if not isinstance(m, dict):
                continue
            comps = lm._mask_components(m)
            if not (m.get("type") in lm.MASK_TYPES
                    or any(c.get("type") in lm.MASK_TYPES for c in comps)):
                continue
            adj = {}
            for k, v in (m.get("adjustments") or {}).items():
                if k not in lm.ADJ_DEFAULTS:
                    continue
                v = float(v)
                if abs(v - lm.ADJ_DEFAULTS[k]) > 1e-4:
                    adj[k] = v
            if not adj:
                continue
            amt_raw = m.get("amount", 1.0)
            amount = min(2.0, max(0.0, float(1.0 if amt_raw is None else amt_raw)))
            if amount <= 1e-3:
                continue
            if abs(amount - 1.0) > 1e-3:
                adj = {k: lm.ADJ_DEFAULTS[k] + (v - lm.ADJ_DEFAULTS[k]) * amount
                       for k, v in adj.items()}
            h, w = out.shape[:2]
            need_px = any(c.get("type") in lm._PIXEL_TYPES for c in comps)
            rgb01 = out if need_px else None
            pil_img = None
            if any(c.get("type") in ("subject", "background") for c in comps):
                base8 = np.clip(np.rint(out * 255.0), 0, 255).astype(np.uint8)
                pil_img = Image.fromarray(base8, "RGB")
            mask = lm._mask_array(h, w, m, rgb01, pil_img)
            if mask is None:
                continue
            if bool(m.get("invert")):
                mask = 1.0 - mask
            adjusted = _local_adjustments(out, adj)
            out = clip01(out * (1.0 - mask[..., None]) + adjusted * mask[..., None])
        except Exception:
            continue
    return out


# ── auto-tone 参数应用（9 字段；local 蒙版由编辑器 masks 路径处理） ──────────

def apply_auto_tone(arr, params):
    if not isinstance(params, dict):
        return arr
    opts = params.get("options") or {}
    for field in _auto_tone._ORDER:
        if field not in opts or _auto_tone._is_neutral(field, opts[field]):
            continue
        v = float(opts[field])
        if field == "contrast":
            arr = contrast(arr, v)
        elif field == "saturation":
            arr = saturation(arr, v)
        elif field == "wb_temp":
            arr = white_balance(arr, temp=v)
        elif field == "wb_tint":
            arr = white_balance(arr, tint=v)
        elif field == "exposure":
            arr = exposure(arr, v)
        elif field == "clarity":
            arr = clarity(arr, v)
        elif field == "texture":
            arr = texture(arr, v)
        elif field == "dehaze":
            arr = dehaze(arr, v)
        elif field == "vibrance":
            arr = vibrance(arr, v)
    return arr
