"""optics_profile.py — 通用镜头档案光学模型（0.15.0）

编辑协议 edits["optics_profile"]（快照，渲染不依赖外部档案文件）：
  {"id", "name", "source", "make", "model", "lens", "focal", "aperture",
   "distortion": {"k1": .., "k2": .., "k3": ..},   # 逆映射 r_src = r*scale*(1+k1*r²+k2*r⁴+k3*r⁶)
   "tca": {"r": [a, b], "b": [a, b]},              # 通道径向缩放 1+a*r²+b*r⁴（绿为基准）
   "vignette": {"k1": .., "k2": .., "k3": ..}}     # 补偿增益 1+v1*r²+v2*r⁴+v3*r⁶

r 按半对角线归一化（画幅角点 r≈1）。畸变/TCA 用 cv2.remap（float32 或 8-bit）；
自动缩放保证正向畸变不露黑角。旧 edits["optics"] 手动滑杆保持原语义（后置微调）。
"""

import math

import numpy as np


def _num(v, default=0.0):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _coeffs(prof):
    d = prof.get("distortion") if isinstance(prof, dict) else None
    t = prof.get("tca") if isinstance(prof, dict) else None
    v = prof.get("vignette") if isinstance(prof, dict) else None
    d = d if isinstance(d, dict) else {}
    t = t if isinstance(t, dict) else {}
    v = v if isinstance(v, dict) else {}

    def pair(x):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            return _num(x[0]), _num(x[1])
        return 0.0, 0.0

    return {
        "k1": max(-2.0, min(2.0, _num(d.get("k1"), 0.0))),
        "k2": max(-2.0, min(2.0, _num(d.get("k2"), 0.0))),
        "k3": max(-2.0, min(2.0, _num(d.get("k3"), 0.0))),
        "tr": pair(t.get("r")), "tb": pair(t.get("b")),
        "v1": max(-2.0, min(2.0, _num(v.get("k1"), 0.0))),
        "v2": max(-2.0, min(2.0, _num(v.get("k2"), 0.0))),
        "v3": max(-2.0, min(2.0, _num(v.get("k3"), 0.0))),
    }


def is_profile_active(prof):
    if not isinstance(prof, dict):
        return False
    c = _coeffs(prof)
    return any(abs(c[k]) > 1e-6 for k in
               ("k1", "k2", "k3", "v1", "v2", "v3")) or \
        abs(c["tr"][0]) > 1e-7 or abs(c["tr"][1]) > 1e-7 or \
        abs(c["tb"][0]) > 1e-7 or abs(c["tb"][1]) > 1e-7


def _maps(h, w, c):
    """生成每个通道的 (map_x, map_y, gain) 或 None（identity）。"""
    cx, cy = w / 2.0, h / 2.0
    half_diag = 0.5 * math.hypot(float(w), float(h))
    nx = (np.arange(w, dtype=np.float32) - cx) / np.float32(half_diag)
    ny = (np.arange(h, dtype=np.float32) - cy) / np.float32(half_diag)
    X, Y = np.meshgrid(nx, ny)
    r2 = X * X + Y * Y
    k1, k2, k3 = c["k1"], c["k2"], c["k3"]
    factor = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
    factor = np.clip(factor, 0.2, 4.0)
    fc = 1.0 + k1 + k2 + k3
    scale = (1.0 / fc) if fc > 1.0 else 1.0
    scale = max(0.2, min(2.0, scale))
    base_x = X * scale * factor * half_diag
    base_y = Y * scale * factor * half_diag
    if (abs(c["tr"][0]) + abs(c["tr"][1]) + abs(c["tb"][0]) + abs(c["tb"][1])) > 1e-10:
        maps = []
        for ar, br in (c["tr"], (0.0, 0.0), c["tb"]):
            f = 1.0 + ar * r2 + br * r2 * r2
            f = np.clip(f, 0.5, 2.0)
            maps.append((cx + base_x * f, cy + base_y * f))
    else:
        maps = [(cx + base_x, cy + base_y)] * 3
    vig = None
    if abs(c["v1"]) + abs(c["v2"]) + abs(c["v3"]) > 1e-7:
        gain = 1.0 + c["v1"] * r2 + c["v2"] * r2 * r2 + c["v3"] * r2 * r2 * r2
        vig = np.clip(gain, 0.1, 4.0).astype(np.float32)
    return maps, vig


def apply_optics_profile_float(arr, prof):
    """float32 HxWx3 0..1 → 应用镜头档案（畸变/TCA/暗角）。"""
    if not is_profile_active(prof):
        return arr
    try:
        import cv2
    except Exception:
        return arr
    h, w = arr.shape[:2]
    c = _coeffs(prof)
    maps, vig = _maps(h, w, c)
    same = (maps[0] is maps[1] and maps[1] is maps[2])
    if same:
        mx = np.clip(maps[0][0], 0, w - 1).astype(np.float32)
        my = np.clip(maps[0][1], 0, h - 1).astype(np.float32)
        out = cv2.remap(np.ascontiguousarray(arr), mx, my, cv2.INTER_LINEAR)
    else:
        out = np.empty_like(arr)
        for ch in range(3):
            mx = np.clip(maps[ch][0], 0, w - 1).astype(np.float32)
            my = np.clip(maps[ch][1], 0, h - 1).astype(np.float32)
            out[..., ch] = cv2.remap(np.ascontiguousarray(arr[..., ch]), mx, my,
                                     cv2.INTER_LINEAR)
    if vig is not None:
        out = out * vig[..., None]
    return np.clip(out, 0.0, 1.0).astype(np.float32, copy=False)


def apply_optics_profile_pil(img, prof):
    """PIL Image → 应用镜头档案（8-bit 路径；float 核心 + 量化）。"""
    if not is_profile_active(prof):
        return img
    try:
        import cv2
    except Exception:
        return img
    info = {}
    try:
        info = dict(img.info)
    except Exception:
        pass
    arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
    h, w = arr.shape[:2]
    c = _coeffs(prof)
    maps, vig = _maps(h, w, c)
    same = (maps[0] is maps[1] and maps[1] is maps[2])
    try:
        if same:
            mx = np.clip(maps[0][0], 0, w - 1).astype(np.float32)
            my = np.clip(maps[0][1], 0, h - 1).astype(np.float32)
            out = cv2.remap(np.ascontiguousarray(arr), mx, my, cv2.INTER_LINEAR)
        else:
            out = np.empty_like(arr)
            for ch in range(3):
                mx = np.clip(maps[ch][0], 0, w - 1).astype(np.float32)
                my = np.clip(maps[ch][1], 0, h - 1).astype(np.float32)
                out[..., ch] = cv2.remap(np.ascontiguousarray(arr[..., ch]), mx, my,
                                         cv2.INTER_LINEAR)
        if vig is not None:
            out = np.clip(out.astype(np.float32) * vig[..., None], 0, 255).astype(np.uint8)
    except Exception:
        return img
    from PIL import Image
    res = Image.fromarray(out, "RGB")
    res.info = info
    return res
