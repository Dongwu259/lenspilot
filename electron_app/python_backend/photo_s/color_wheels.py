"""photo_s/color_wheels.py — 四色轮混色（0.12.0）

编辑协议（`edits["color_wheels"]`，None = 关；旧 `color_grading` 保留原语义）：
  {"shadows": [hue, sat, lum], "midtones": [...], "highlights": [...],
   "offset": [hue, sat, lum]}
  hue: 0..360（OKLab a/b 平面角度，0°=+a 红/品方向，90°=+b 黄方向）
  sat: -1..1（色轮半径/色度强度；>0 沿 hue 推色度，<0 反向）
  lum: -1..1（OKLab L 加减，0 = 不变）

算法：sRGB → 线性 → OKLab；按 OKLab L 用软分区（shadows/midtones/highlights
构成单位分解，边界不跳变）分别叠加 a/b 色度向量与 L 偏移；offset 全图权重 1；
回 OKLab → 线性 sRGB → 色域裁剪 [0,1] → sRGB 编码。identity（无有效区域）
严格返回原 Image 对象。RGBA alpha 与 img.info（EXIF/ICC）保留。
"""

import numpy as np
from PIL import Image

__all__ = ["apply_color_wheels", "normalize_color_wheels", "ZONES"]

ZONES = ("shadows", "midtones", "highlights", "offset")
_CHROMA_GAIN = 0.12   # sat=1 时 OKLab a/b 平面偏移量
_LUM_GAIN = 0.22      # lum=1 时 OKLab L 偏移量


def _num(v, default=0.0):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _parse_entry(v):
    """[hue, sat[, lum]] 或 {hue,sat,lum} → (hue, sat, lum)（已钳制）。"""
    if isinstance(v, dict):
        hue = _num(v.get("hue"), 0.0)
        sat = _num(v.get("sat"), 0.0)
        lum = _num(v.get("lum"), 0.0)
    elif isinstance(v, (list, tuple)) and len(v) >= 2:
        hue = _num(v[0], 0.0)
        sat = _num(v[1], 0.0)
        lum = _num(v[2], 0.0) if len(v) > 2 else 0.0
    else:
        return None
    hue = hue % 360.0
    sat = max(-1.0, min(1.0, sat))
    lum = max(-1.0, min(1.0, lum))
    return hue, sat, lum


def normalize_color_wheels(wheels):
    """清洗为 {zone: [hue, sat, lum]}，只保留有效（sat/lum 非零）区域。"""
    if not isinstance(wheels, dict):
        return {}
    out = {}
    for z in ZONES:
        if z not in wheels:
            continue
        e = _parse_entry(wheels.get(z))
        if e is None:
            continue
        hue, sat, lum = e
        if abs(sat) < 1e-4 and abs(lum) < 1e-4:
            continue
        out[z] = [round(hue, 3), round(sat, 5), round(lum, 5)]
    return out



# ── LUT 加速（1024px 预览 <200ms；误差远低于 1 个 8-bit 电平） ──────────
_ENC_N = 16384
_CBRT_N = 16384


def _build_luts():
    v = np.arange(256, dtype=np.float32) / np.float32(255.0)
    dec = np.where(v <= 0.04045, v / np.float32(12.92),
                   np.power((v + np.float32(0.055)) / np.float32(1.055),
                            np.float32(2.4))).astype(np.float32)
    t = np.linspace(0.0, 1.0, _ENC_N + 1, dtype=np.float32)
    enc = np.where(t <= 0.0031308, t * np.float32(12.92),
                   np.float32(1.055) * np.power(t, np.float32(1.0 / 2.4))
                   - np.float32(0.055))
    enc8 = np.rint(np.clip(enc, 0.0, 1.0) * 255.0).astype(np.uint8)
    c = np.cbrt(np.linspace(0.0, 1.0, _CBRT_N + 1, dtype=np.float32)).astype(np.float32)
    return dec, enc8, c


_SRGB_DEC_LUT, _SRGB_ENC_LUT, _CBRT_LUT = _build_luts()


def _srgb8_to_linear_lut(arr8):
    return _SRGB_DEC_LUT[arr8]


def _linear_to_srgb8_lut(lin):
    idx = np.rint(np.clip(lin, 0.0, 1.0) * np.float32(_ENC_N)).astype(np.int32)
    return _SRGB_ENC_LUT[idx]


def _cbrt_fast(x):
    idx = np.rint(np.clip(x, 0.0, 1.0) * np.float32(_CBRT_N)).astype(np.int32)
    return _CBRT_LUT[idx]


def _srgb_to_linear(x):
    return np.where(x <= 0.04045, x / 12.92,
                    np.power((np.maximum(x, 0.0) + 0.055) / 1.055, 2.4)).astype(np.float32)


def _linear_to_srgb(x):
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92,
                    1.055 * np.power(x, 1.0 / 2.4) - 0.055).astype(np.float32)


def _linear_to_oklab(lin):
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l = r * np.float32(0.4122214708) + g * np.float32(0.5363325363) + b * np.float32(0.0514459929)
    m = r * np.float32(0.2119034982) + g * np.float32(0.6806995451) + b * np.float32(0.1073969566)
    s = r * np.float32(0.0883024619) + g * np.float32(0.2817188376) + b * np.float32(0.6299787005)
    l_ = _cbrt_fast(l)
    m_ = _cbrt_fast(m)
    s_ = _cbrt_fast(s)
    L = l_ * np.float32(0.2104542553) + m_ * np.float32(0.7936177850) - s_ * np.float32(0.0040720468)
    a = l_ * np.float32(1.9779984951) - m_ * np.float32(2.4285922050) + s_ * np.float32(0.4505937099)
    bb = l_ * np.float32(0.0259040371) + m_ * np.float32(0.7827717662) - s_ * np.float32(0.8086757660)
    return L.astype(np.float32), a.astype(np.float32), bb.astype(np.float32)


def _oklab_to_linear(L, a, b):
    l_ = L + a * np.float32(0.3963377774) + b * np.float32(0.2158037573)
    m_ = L - a * np.float32(0.1055613458) - b * np.float32(0.0638541728)
    s_ = L - a * np.float32(0.0894841775) - b * np.float32(1.2914855480)
    l = l_ * l_ * l_
    m = m_ * m_ * m_
    s = s_ * s_ * s_
    r = l * np.float32(4.0767416621) - m * np.float32(3.3077115913) + s * np.float32(0.2309699292)
    g = -l * np.float32(1.2684380046) + m * np.float32(2.6097574011) - s * np.float32(0.3413193965)
    bb = -l * np.float32(0.0041960863) - m * np.float32(0.7034186147) + s * np.float32(1.7076147010)
    return r.astype(np.float32), g.astype(np.float32), bb.astype(np.float32)


def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _zone_masks(L):
    """OKLab L → 三区软 mask（shadows + midtones + highlights = 1）。"""
    t1 = _smoothstep(0.18, 0.52, L)
    t2 = _smoothstep(0.52, 0.86, L)
    m_sh = 1.0 - t1
    m_hi = t2
    m_mid = np.maximum(0.0, 1.0 - m_sh - m_hi)
    return {"shadows": m_sh.astype(np.float32),
            "midtones": m_mid.astype(np.float32),
            "highlights": m_hi.astype(np.float32)}


def apply_color_wheels(img: Image.Image, wheels) -> Image.Image:
    """应用四色轮：OKLab 线性域分区加色度/亮度 + offset；identity 返回原图。"""
    active = normalize_color_wheels(wheels)
    if not active:
        return img
    if img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA")
    alpha = img.getchannel("A") if img.mode == "RGBA" else None
    arr8 = np.asarray(img.convert("RGB"), dtype=np.uint8)
    lin = _srgb8_to_linear_lut(arr8)
    L, a, b = _linear_to_oklab(lin)
    dL = np.zeros_like(L)
    da = np.zeros_like(a)
    db = np.zeros_like(b)
    masks = _zone_masks(L)
    for zone, (hue, sat, lum) in active.items():
        ang = np.float32(np.deg2rad(hue))
        c, s = np.float32(np.cos(ang)), np.float32(np.sin(ang))
        w = np.ones_like(L) if zone == "offset" else masks[zone]
        if abs(sat) >= 1e-4:
            da += np.float32(sat * _CHROMA_GAIN) * c * w
            db += np.float32(sat * _CHROMA_GAIN) * s * w
        if abs(lum) >= 1e-4:
            dL += np.float32(lum * _LUM_GAIN) * w
    L2 = np.clip(L + dL, 0.0, 1.0)
    a2 = a + da
    b2 = b + db
    r2, g2, b2l = _oklab_to_linear(L2, a2, b2)
    lin2 = np.stack([r2, g2, b2l], axis=-1)
    # 色域裁剪（线性 sRGB [0,1]）
    np.clip(lin2, 0.0, 1.0, out=lin2)
    out = Image.fromarray(_linear_to_srgb8_lut(lin2), "RGB")
    if alpha is not None:
        out.putalpha(alpha)
    try:
        out.info = img.info.copy()
    except Exception:
        pass
    return out
