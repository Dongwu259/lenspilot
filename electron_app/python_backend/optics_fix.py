"""optics_fix.py — 镜头校正（P4-3 / 0.9.2 补完）：手动畸变 / 倍率色差 / 暗角补偿

optics 协议（photo_editor.DEFAULT_EDITS["optics"]，None = 关）：
  {"distortion": -100..100,   # 负=收桶形 正=收枕形（0.25 系数封顶，宁欠勿过）
   "ca_r":       -100..100,   # 红色通道倍率色差（沿半径缩放）
   "ca_b":       -100..100,   # 蓝色通道倍率色差
   "ca":         -100..100,   # 旧协议：同时作用于 R/B（新数据缺省 ca_r/ca_b 时回退）
   "vig":        -100..100,   # 暗角补偿：亮度 × (1 + vig/100 · 2 · t^gamma)
   "vig_mid":      0..100}    # 暗角中点：0 = 全画面线性（旧行为），越大越集中到角部

畸变正值（收枕形）需从画面外取样，旧实现会留黑角；现在自动求缩放 s 使
角点采样恰好落在边界内（s·(1+2k·s²)=1），输出尺寸与 crop/蒙版坐标不变。
所有 remap 映射钳制到图内，色差 ±1% 不再产生边缘黑线。

需 opencv（remap）；缺失（Mac 构建无 opencv，与 HANDOVER 回退口径一致）
时静默跳过。应用位置：几何段之后、一切影调之前（光学缺陷先修）。
注意：编辑器的几何段含裁剪，因此本模块的中心取裁剪后画面中心；按全画幅
标定的 DNG/镜头档案在裁剪后会略有偏移（PhotoS CLI 是「先校正后裁剪」）。
DNG 内嵌镜头档案（OpcodeList）不在本模块，见 dng_lens.py。
"""

import numpy as np

_EPS = 1e-4


def _auto_scale(k):
    """k>0（收枕形）时求最大安全缩放 s ∈ (0,1]，使角点采样不越界。

    角点归一化坐标 (1,1) → 源坐标 s·(1+2k·s²)，令其 = 1 解 s。
    k≤0 时源半径本来就 < 输出半径，无需缩放。
    """
    if k <= _EPS:
        return 1.0
    lo, hi = 1e-3, 1.0
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if mid * (1.0 + 2.0 * k * mid * mid) > 1.0:
            hi = mid
        else:
            lo = mid
    return lo


def apply_optics(img, optics):
    if not optics or not isinstance(optics, dict):
        return img
    d = float(optics.get("distortion", 0) or 0)
    ca = float(optics.get("ca", 0) or 0)          # 旧协议：R/B 同向
    vg = float(optics.get("vig", 0) or 0)
    mid = max(0.0, min(100.0, float(optics.get("vig_mid", 0) or 0)))
    if abs(d) < 0.5 and abs(ca) < 0.5 and abs(vg) < 0.5 \
            and abs(float(optics.get("ca_r", 0) or 0)) < 0.5 \
            and abs(float(optics.get("ca_b", 0) or 0)) < 0.5:
        return img
    try:
        import cv2
    except ImportError:
        return img  # 无 opencv → 跳过（Mac 回退口径）

    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    nx = (np.arange(w, dtype=np.float32) - cx) / (w / 2.0)
    ny = (np.arange(h, dtype=np.float32) - cy) / (h / 2.0)
    X, Y = np.meshgrid(nx, ny)

    changed = False
    # 1) 畸变 + 色差（逆向映射：src = dst·s·(1 + k·r²)），合成一次 remap
    k = max(-0.25, min(0.25, d / 100.0 * 0.25))
    s = _auto_scale(k)
    Xs, Ys = X * s, Y * s
    R2s = Xs * Xs + Ys * Ys
    factor = 1.0 + k * R2s

    ca_r_amt = max(-0.02, min(0.02, float(optics.get(
        "ca_r", ca) if optics.get("ca_r") is not None else ca) / 100.0 * 0.01))
    ca_b_amt = max(-0.02, min(0.02, float(optics.get(
        "ca_b", ca) if optics.get("ca_b") is not None else ca) / 100.0 * 0.01))
    # 兼容旧数据：ca_r/ca_b 都是 0 但 ca 非 0 时按对称处理
    if not optics.get("ca_r") and not optics.get("ca_b") and ca:
        ca_r_amt = ca_b_amt = max(-0.02, min(0.02, ca / 100.0 * 0.01))

    if abs(k) > _EPS or abs(ca_r_amt) > _EPS or abs(ca_b_amt) > _EPS:
        if abs(ca_r_amt) > _EPS or abs(ca_b_amt) > _EPS:
            # 色差：R/B 通道沿半径独立缩放（G 为基准），逐通道 remap 后钳制边界
            out = np.empty_like(arr)
            for ch, amt in ((0, ca_r_amt), (1, 0.0), (2, ca_b_amt)):
                f = 1.0 + amt
                mx = np.clip(cx + Xs * factor * f * (w / 2.0), 0, w - 1)
                my = np.clip(cy + Ys * factor * f * (h / 2.0), 0, h - 1)
                out[..., ch] = cv2.remap(arr[..., ch], mx, my, cv2.INTER_LINEAR)
            arr = out
        else:
            mx = np.clip(cx + Xs * factor * (w / 2.0), 0, w - 1)
            my = np.clip(cy + Ys * factor * (h / 2.0), 0, h - 1)
            arr = cv2.remap(arr, mx, my, cv2.INTER_LINEAR)
        changed = True

    # 2) 暗角补偿：按采样源半径 r_src = r_out·s·factor 计算（k=0 时与旧版一致）
    if abs(vg) > 0.5:
        rs = factor
        R2src = R2s * rs * rs
        t = np.clip(R2src / 2.0, 0.0, 1.0)
        gamma = 1.0 + (mid / 100.0) * 3.0
        gain = 1.0 + (vg / 100.0) * 2.0 * np.power(t, gamma)
        arr = np.clip(arr.astype(np.float32) * gain[..., None], 0, 255).astype(np.uint8)
        changed = True

    if not changed:
        return img
    from PIL import Image
    out = Image.fromarray(arr)
    try:
        out.info = img.info.copy()   # 保留 EXIF/ICC（批量导出回退读取用）
    except Exception:
        pass
    return out
