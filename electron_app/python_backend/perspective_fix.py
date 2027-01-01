"""perspective_fix.py — 透视校准 / 建筑竖直校正（0.12.0，v1 自动垂直）

编辑协议（`edits["perspective"]`，None = 关）：
  {"vertical": -100..100,    # 垂直透视（俯仰校正），±100 对应 ±25°
   "horizontal": -100..100,  # 水平透视（偏航校正），±100 对应 ±25°
   "scale": 0.5..2.0,        # 以画面中心缩放（默认 1.0）
   "auto_crop": true}        # 自动裁掉变换后的黑边，输出最大内接矩形

模型：EXIF 焦距（缺失默认 28mm）→ 内参 K；俯仰/偏航合成相机旋转 R，
  H = K · R⁻¹ · K⁻¹（源图 → 校正后），S 缩放后 cv2.warpPerspective。
自动裁边：低分辨率有效区 mask 上求最大内接轴对齐矩形，映射回全分辨率裁剪输出。
自动垂直（perspective_auto）：LSD（回退 Canny+Hough）提取近竖直长线段，
  以“校正后线段偏离竖直的加权中位角”为目标函数搜索俯仰角；同时由近水平线
  估计 roll 供参考。失败返回可读原因，不做猜测。

管线顺序（editor_render）：rotation/flip → rotate_deg → perspective → crop → 像素段。
"""

import math
import os
import threading
from functools import lru_cache

import numpy as np
from PIL import Image

import command_registry
from command_registry import command
from service import send_log

_MAX_TILT_DEG = 25.0
_DEFAULT_FOCAL_MM = 28.0
_CROP_MASK_MAX = 384
_FOCAL_CACHE = {}
_FOCAL_LOCK = threading.Lock()


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _num(v, default=0.0):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return default
        return f
    except (TypeError, ValueError):
        return default


def normalize_perspective(persp):
    """白名单清洗 → dict。非 dict/缺省返回 None。
    0.16.0 扩展（仅非默认时写入，旧调用返回形状保持兼容）：
      offset_x/offset_y (-1..1 画幅比例平移)、aspect (0.5..2.0 横向拉伸)、
      guides ([{type:"v"|"h", x1,y1,x2,y2}] 0-1 源图归一化坐标，最多 4 条)。
    """
    if not isinstance(persp, dict):
        return None
    v = _clamp(_num(persp.get("vertical"), 0.0), -100.0, 100.0)
    h = _clamp(_num(persp.get("horizontal"), 0.0), -100.0, 100.0)
    sc = _clamp(_num(persp.get("scale"), 1.0), 0.5, 2.0)
    ac = bool(persp.get("auto_crop", True))
    out = {"vertical": round(v, 3), "horizontal": round(h, 3),
           "scale": round(sc, 4), "auto_crop": ac}
    ox = _clamp(_num(persp.get("offset_x"), 0.0), -1.0, 1.0)
    oy = _clamp(_num(persp.get("offset_y"), 0.0), -1.0, 1.0)
    aspect = _clamp(_num(persp.get("aspect"), 1.0), 0.5, 2.0)
    if abs(ox) > 1e-6:
        out["offset_x"] = round(ox, 4)
    if abs(oy) > 1e-6:
        out["offset_y"] = round(oy, 4)
    if abs(aspect - 1.0) > 1e-4:
        out["aspect"] = round(aspect, 4)
    guides = []
    raw_guides = persp.get("guides")
    if isinstance(raw_guides, list):
        for g in raw_guides[:4]:
            if not isinstance(g, dict):
                continue
            t = str(g.get("type", "v")).strip().lower()
            t = "h" if t in ("h", "horizontal", "horiz") else "v"
            try:
                x1 = _clamp(_num(g.get("x1"), 0.0), 0.0, 1.0)
                y1 = _clamp(_num(g.get("y1"), 0.0), 0.0, 1.0)
                x2 = _clamp(_num(g.get("x2"), 0.0), 0.0, 1.0)
                y2 = _clamp(_num(g.get("y2"), 0.0), 0.0, 1.0)
            except (TypeError, ValueError):
                continue
            if abs(x2 - x1) + abs(y2 - y1) < 0.02:
                continue
            guides.append({"type": t, "x1": round(x1, 5), "y1": round(y1, 5),
                           "x2": round(x2, 5), "y2": round(y2, 5)})
    if guides:
        out["guides"] = guides
    return out


def is_perspective_active(persp):
    p = normalize_perspective(persp)
    if not p:
        return False
    if (abs(p["vertical"]) > 0.05 or abs(p["horizontal"]) > 0.05
            or abs(p["scale"] - 1.0) > 0.001):
        return True
    if p.get("guides"):
        return True
    if abs(p.get("offset_x", 0.0)) > 1e-4 or abs(p.get("offset_y", 0.0)) > 1e-4:
        return True
    if abs(p.get("aspect", 1.0) - 1.0) > 1e-4:
        return True
    return False


def _guide_homography_norm(guides):
    """引导线约束 → 归一化坐标单应 Hn（源归一化 → 校正输出归一化）。

    每条垂直引导线的源直线 l=(a,b,c) 要求校正后仍为竖直线：G=Hn⁻¹
    （输出→源）的第二列 g_y 满足 l·g_y=0；水平线要求第一列 g_x·l=0。
    加中心锚定（输出中心 → 源中心）与向 identity 的正则化，解 9 元加权
    最小二乘。共线/退化/数值失败返回 None（调用方回退旧滑杆路径）。
    """
    rows, weights = [], []
    for g in guides or []:
        try:
            x1, y1 = float(g["x1"]), float(g["y1"])
            x2, y2 = float(g["x2"]), float(g["y2"])
        except (KeyError, TypeError, ValueError):
            continue
        l0, l1, l2 = y1 - y2, x2 - x1, x1 * y2 - x2 * y1
        n = math.hypot(l0, l1)
        if n < 1e-9:
            continue
        l0, l1, l2 = l0 / n, l1 / n, l2 / n
        row = [0.0] * 9
        if g.get("type") == "h":
            row[0], row[3], row[6] = l0, l1, l2
        else:
            row[1], row[4], row[7] = l0, l1, l2
        rows.append(row)
        weights.append(3.0)
    if not rows:
        return None
    # 输出中心(0.5,0.5) 映射到源中心(0.5,0.5)（软约束，避免整体漂移）
    rows.append([0.5, 0.5, 1.0, 0.0, 0.0, 0.0, -0.25, -0.25, -0.5])
    weights.append(0.35)
    rows.append([0.0, 0.0, 0.0, 0.5, 0.5, 1.0, -0.25, -0.25, -0.5])
    weights.append(0.35)
    A = np.asarray(rows, dtype=np.float64) * np.asarray(weights, dtype=np.float64)[:, None]
    lam = 0.01
    h0 = np.eye(3).reshape(-1).astype(np.float64)
    try:
        M = A.T @ A + lam * np.eye(9)
        h = np.linalg.solve(M, lam * h0)
    except Exception:
        return None
    if not np.all(np.isfinite(h)) or abs(h[8]) < 1e-9:
        return None
    G = h.reshape(3, 3) / h[8]
    try:
        Hn = np.linalg.inv(G)
    except Exception:
        return None
    if not np.all(np.isfinite(Hn)):
        return None
    return Hn


def _transform_affine(w, h, scale=1.0, aspect=1.0, offset_x=0.0, offset_y=0.0):
    """Transform：中心缩放 × 横向 aspect 拉伸 + 画幅比例平移（输出坐标系）。"""
    cx, cy = float(w) / 2.0, float(h) / 2.0
    sc = _clamp(_num(scale, 1.0), 0.5, 2.0)
    asp = _clamp(_num(aspect, 1.0), 0.5, 2.0)
    sx, sy = sc * asp, sc
    ox = _clamp(_num(offset_x, 0.0), -1.0, 1.0) * float(w)
    oy = _clamp(_num(offset_y, 0.0), -1.0, 1.0) * float(h)
    return np.array([[sx, 0.0, cx * (1.0 - sx) + ox],
                     [0.0, sy, cy * (1.0 - sy) + oy],
                     [0.0, 0.0, 1.0]], dtype=np.float64)


def _homography_for_persp(p, w, h, focal_mm=None):
    """0.16.0 统一透视单应：guides（优先）或 vertical/horizontal → scale/aspect/offset。
    无 guides 且 Transform 为默认时与旧 `_homography_for` 完全一致。"""
    guides = p.get("guides") if isinstance(p, dict) else None
    ox = _num((p or {}).get("offset_x"), 0.0)
    oy = _num((p or {}).get("offset_y"), 0.0)
    aspect = _num((p or {}).get("aspect"), 1.0)
    if not guides and abs(ox) < 1e-9 and abs(oy) < 1e-9 and abs(aspect - 1.0) < 1e-9:
        return _homography_for(w, h, p.get("vertical", 0.0),
                               p.get("horizontal", 0.0),
                               p.get("scale", 1.0), focal_mm)
    if guides:
        Hn = _guide_homography_norm(guides)
        if Hn is not None:
            D = np.array([[float(w), 0.0, 0.0],
                          [0.0, float(h), 0.0],
                          [0.0, 0.0, 1.0]], dtype=np.float64)
            H_base = D @ Hn @ np.linalg.inv(D)
        else:
            H_base = _homography_for(w, h, p.get("vertical", 0.0),
                                     p.get("horizontal", 0.0), 1.0, focal_mm)
    else:
        H_base = _homography_for(w, h, p.get("vertical", 0.0),
                                 p.get("horizontal", 0.0), 1.0, focal_mm)
    T = _transform_affine(w, h, p.get("scale", 1.0), aspect, ox, oy)
    return T @ H_base


def _h_key(H):
    return tuple(round(float(v), 9) for v in np.asarray(H, dtype=np.float64).reshape(-1))


def _focal_px(w, h, focal_mm):
    f_mm = _clamp(_num(focal_mm, _DEFAULT_FOCAL_MM) or _DEFAULT_FOCAL_MM, 6.0, 500.0)
    return max(10.0, float(f_mm) / 36.0 * float(max(w, h)))


def _homography_for(w, h, vertical, horizontal, scale=1.0, focal_mm=None):
    """像素坐标下的 3×3 变换（源图 → 校正后，含中心缩放）。"""
    w = max(1.0, float(w))
    h = max(1.0, float(h))
    f = _focal_px(w, h, focal_mm)
    cx, cy = w / 2.0, h / 2.0
    K = np.array([[f, 0.0, cx], [0.0, f, cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    pitch = math.radians(_clamp(float(vertical), -100.0, 100.0) / 100.0 * _MAX_TILT_DEG)
    yaw = math.radians(_clamp(float(horizontal), -100.0, 100.0) / 100.0 * _MAX_TILT_DEG)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cyw, syw = math.cos(yaw), math.sin(yaw)
    # 相机旋转 R = Ry(yaw) @ Rx(pitch)（校正相机系 → 倾斜相机系）
    Rx = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]], dtype=np.float64)
    Ry = np.array([[cyw, 0.0, syw], [0.0, 1.0, 0.0], [-syw, 0.0, cyw]], dtype=np.float64)
    R = Ry @ Rx
    H = K @ np.linalg.inv(R) @ np.linalg.inv(K)
    sc = _clamp(_num(scale, 1.0), 0.5, 2.0)
    if abs(sc - 1.0) > 1e-9:
        S = np.array([[sc, 0.0, cx * (1.0 - sc)],
                      [0.0, sc, cy * (1.0 - sc)],
                      [0.0, 0.0, 1.0]], dtype=np.float64)
        H = S @ H
    return H


def _largest_rectangle(mask):
    """二值 mask（bool/0-1，HxW）中的最大面积轴对齐矩形 → (x,y,w,h) 或 None。"""
    m = np.asarray(mask, dtype=bool)
    if m.ndim != 2 or not m.any():
        return None
    rows, cols = m.shape
    heights = np.zeros(cols, dtype=np.int32)
    best_area = 0
    best = None
    for y in range(rows):
        heights = np.where(m[y], heights + 1, 0)
        stack = []
        for x in range(cols + 1):
            cur = int(heights[x]) if x < cols else 0
            start = x
            while stack and stack[-1][1] > cur:
                sx, sh = stack.pop()
                area = sh * (x - sx)
                if area > best_area:
                    best_area = area
                    best = (sx, y - sh + 1, x - sx, sh)
                start = sx
            if not stack or stack[-1][1] < cur:
                stack.append((start, cur))
    return best


@lru_cache(maxsize=128)
def _auto_crop_rect_cached(w, h, vertical, horizontal, scale, focal_mm):
    """最大内接矩形（全分辨率目标画布坐标，返回 (x0,y0,x1,y1) / None）。"""
    w, h = int(w), int(h)
    if w < 2 or h < 2:
        return (0, 0, max(1, w), max(1, h))
    try:
        import cv2
    except Exception:
        return None
    s = min(1.0, float(_CROP_MASK_MAX) / float(max(w, h)))
    lw, lh = max(16, int(round(w * s))), max(16, int(round(h * s)))
    Hl = _homography_for(lw, lh, vertical, horizontal, scale, focal_mm)
    ones = np.ones((lh, lw), dtype=np.uint8) * 255
    valid = cv2.warpPerspective(ones, Hl, (lw, lh), flags=cv2.INTER_NEAREST,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    valid = valid > 127
    if not valid.any():
        return None
    try:
        valid = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8),
                          iterations=1) > 0
    except Exception:
        pass
    rect = _largest_rectangle(valid)
    if rect is None:
        return None
    rx, ry, rw, rh = rect
    sx, sy = w / float(lw), h / float(lh)
    x0 = int(round(rx * sx))
    y0 = int(round(ry * sy))
    x1 = int(round((rx + rw) * sx))
    y1 = int(round((ry + rh) * sy))
    x0 = max(0, min(w - 1, x0))
    y0 = max(0, min(h - 1, y0))
    x1 = max(x0 + 1, min(w, x1))
    y1 = max(y0 + 1, min(h, y1))
    # 安全内缩 1px（低分辨率四舍五入误差），避免露出边缘采样黑线
    if x1 - x0 > 4:
        x0 += 1
        x1 -= 1
    if y1 - y0 > 4:
        y0 += 1
        y1 -= 1
    return (x0, y0, x1, y1)


@lru_cache(maxsize=256)
def _auto_crop_rect_H_cached(w, h, hkey):
    """任意单应 H 的最大内接矩形（全分辨率目标画布坐标 (x0,y0,x1,y1) / None）。"""
    w, h = int(w), int(h)
    if w < 2 or h < 2:
        return (0, 0, max(1, w), max(1, h))
    try:
        import cv2
    except Exception:
        return None
    H = np.asarray(hkey, dtype=np.float64).reshape(3, 3)
    s = min(1.0, float(_CROP_MASK_MAX) / float(max(w, h)))
    lw, lh = max(16, int(round(w * s))), max(16, int(round(h * s)))
    sx, sy = lw / float(w), lh / float(h)
    Ds = np.array([[sx, 0.0, 0.0], [0.0, sy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    try:
        Hl = Ds @ H @ np.linalg.inv(Ds)
    except Exception:
        return None
    ones = np.ones((lh, lw), dtype=np.uint8) * 255
    try:
        valid = cv2.warpPerspective(ones, Hl, (lw, lh), flags=cv2.INTER_NEAREST,
                                    borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    except Exception:
        return None
    valid = valid > 127
    if not valid.any():
        return None
    try:
        valid = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8),
                          iterations=1) > 0
    except Exception:
        pass
    rect = _largest_rectangle(valid)
    if rect is None:
        return None
    rx, ry, rw, rh = rect
    x0 = int(round(rx / sx))
    y0 = int(round(ry / sy))
    x1 = int(round((rx + rw) / sx))
    y1 = int(round((ry + rh) / sy))
    x0 = max(0, min(w - 1, x0))
    y0 = max(0, min(h - 1, y0))
    x1 = max(x0 + 1, min(w, x1))
    y1 = max(y0 + 1, min(h, y1))
    # 安全内缩 1px（低分辨率四舍五入误差），避免露出边缘采样黑线
    if x1 - x0 > 4:
        x0 += 1
        x1 -= 1
    if y1 - y0 > 4:
        y0 += 1
        y1 -= 1
    return (x0, y0, x1, y1)


def auto_crop_rect(w, h, persp, focal_mm=None):
    p = normalize_perspective(persp)
    if not p or not is_perspective_active(p):
        return (0, 0, int(w), int(h))
    if not p["auto_crop"]:
        return (0, 0, int(w), int(h))
    f = _clamp(_num(focal_mm, _DEFAULT_FOCAL_MM) or _DEFAULT_FOCAL_MM, 6.0, 500.0)
    H = _homography_for_persp(p, int(w), int(h), round(f, 3))
    return _auto_crop_rect_H_cached(int(w), int(h), _h_key(H))


def apply_perspective(img, persp, focal_mm=None):
    """对 PIL RGB 图像应用透视校准（含自动裁边）。identity 时原样返回。"""
    p = normalize_perspective(persp)
    if not p or not is_perspective_active(p) or img is None:
        return img
    try:
        import cv2
    except Exception:
        return img  # 无 opencv → 静默跳过（与 optics 回退口径一致）
    w, h = img.size
    if w < 2 or h < 2:
        return img
    f = focal_mm
    if f is None:
        try:
            f = img.info.get("lp_focal_mm")
        except Exception:
            f = None
    H = _homography_for_persp(p, w, h, f)
    rect = auto_crop_rect(w, h, p, focal_mm=f)
    arr = np.asarray(img.convert("RGB"))
    try:
        if p["auto_crop"] and rect is not None:
            x0, y0, x1, y1 = rect
            cw, ch = x1 - x0, y1 - y0
            if cw < 2 or ch < 2:
                return img
            T = np.array([[1.0, 0.0, -float(x0)],
                          [0.0, 1.0, -float(y0)],
                          [0.0, 0.0, 1.0]], dtype=np.float64)
            out = cv2.warpPerspective(arr, T @ H, (cw, ch),
                                      flags=cv2.INTER_LINEAR,
                                      borderMode=cv2.BORDER_REPLICATE)
        else:
            out = cv2.warpPerspective(arr, H, (w, h), flags=cv2.INTER_LINEAR,
                                      borderMode=cv2.BORDER_CONSTANT,
                                      borderValue=(0, 0, 0))
    except Exception as e:
        try:
            send_log(f"perspective_fix: warp failed: {e}", "warn")
        except Exception:
            pass
        return img
    res = Image.fromarray(out, "RGB")
    try:
        res.info = img.info.copy()
    except Exception:
        pass
    return res


def geometry_dims(w, h, rotation=0, rotate_deg=0.0):
    """rotation/flip → rotate_deg(expand) 之后的画布尺寸（透视之前）。"""
    w, h = float(w), float(h)
    try:
        rot = int(rotation or 0) % 360
    except (TypeError, ValueError):
        rot = 0
    if rot in (90, 270):
        w, h = h, w
    rd = math.radians(_num(rotate_deg, 0.0))
    if abs(rd) > 1e-6:
        c, s = abs(math.cos(rd)), abs(math.sin(rd))
        nw, nh = w * c + h * s, w * s + h * c
        w, h = math.ceil(nw - 1e-6), math.ceil(nh - 1e-6)
    return max(1, int(round(w))), max(1, int(round(h)))


def output_dims_after_perspective(w, h, persp, focal_mm=None):
    """透视（含自动裁边）之后的输出尺寸。"""
    p = normalize_perspective(persp)
    if not p or not is_perspective_active(p):
        return int(w), int(h)
    if not p["auto_crop"]:
        return int(w), int(h)
    rect = auto_crop_rect(w, h, p, focal_mm=focal_mm)
    if not rect:
        return int(w), int(h)
    x0, y0, x1, y1 = rect
    return max(1, x1 - x0), max(1, y1 - y0)


# ── 焦距 / 尺寸元数据 ────────────────────────────────────────────────────

def read_focal_mm(path):
    """读取 EXIF 焦距（mm）；RAW 用 rawpy 或内嵌缩略图 EXIF；失败 None。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), int(st.st_mtime), st.st_size)
    except OSError:
        return None
    with _FOCAL_LOCK:
        if key in _FOCAL_CACHE:
            return _FOCAL_CACHE[key]
    focal = None
    try:
        from utils import RAW_EXTS
        ext = os.path.splitext(path)[1].lower()
        if ext in RAW_EXTS:
            try:
                import rawpy
                with rawpy.imread(path) as raw:
                    other = getattr(raw, "other", None)
                    meta = getattr(raw, "metadata", None)
                    v = getattr(other, "focal_length", None) if other is not None else None
                    if v is None and meta is not None:
                        v = getattr(meta, "focal_len", None)
                    if v is not None:
                        focal = float(v)
                    if not focal:
                        thumb = raw.extract_thumb()
                        if thumb.format == rawpy.ThumbFormat.JPEG:
                            import io
                            with Image.open(io.BytesIO(thumb.data)) as im:
                                focal = _focal_from_pil(im)
            except Exception:
                pass
        else:
            with Image.open(path) as im:
                focal = _focal_from_pil(im)
    except Exception:
        focal = None
    if focal is not None and not (1.0 <= focal <= 2000.0):
        focal = None
    with _FOCAL_LOCK:
        _FOCAL_CACHE[key] = focal
    return focal


def _focal_from_pil(im):
    try:
        ex = im.getexif()
        tags = dict(ex) if ex else {}
        try:
            tags.update(dict(ex.get_ifd(0x8769)))
        except Exception:
            pass
        v = tags.get(37386)
        if v is not None:
            f = float(v)
            if f > 0:
                return f
    except Exception:
        pass
    try:
        ex = im._getexif() or {}
        v = ex.get(37386)
        if v is not None:
            return float(v)
    except Exception:
        pass
    return None


def source_dims(path):
    """与编辑器解码基准一致的原始像素尺寸（RAW 已转正；非 RAW 用 PIL 尺寸）。"""
    try:
        from utils import RAW_EXTS
        ext = os.path.splitext(path)[1].lower()
        if ext in RAW_EXTS:
            import raw_develop
            if raw_develop.AVAILABLE:
                dims = raw_develop.raw_dimensions(path)
                if dims:
                    return int(dims[0]), int(dims[1])
            return None
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        return None


# ── 自动垂直检测 ────────────────────────────────────────────────────────

def _extract_segments(gray):
    """返回 N×4 float 线段 [x1,y1,x2,y2]（不含过短线）。"""
    import cv2
    h, w = gray.shape[:2]
    segs = []
    try:
        lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
        lines = lsd.detect(gray)[0]
        if lines is not None:
            segs = [tuple(map(float, ln.reshape(-1))) for ln in lines.reshape(-1, 1, 4)]
    except Exception:
        segs = []
    if not segs:
        try:
            edges = cv2.Canny(gray, 50, 150, apertureSize=3)
            hl = cv2.HoughLinesP(edges, 1, math.pi / 360, 80,
                                 minLineLength=max(24, int(min(w, h) * 0.08)),
                                 maxLineGap=6)
            if hl is not None:
                segs = [tuple(map(float, ln.reshape(-1)))
                        for ln in hl.reshape(-1, 1, 4)]
        except Exception:
            segs = []
    out = []
    min_len = max(20.0, 0.045 * min(w, h))
    # 排除贴着画布边缘的线段（旋转 expand 后的黑边/画布边界会形成很长
    # 的伪竖直/水平线，严重污染 roll 与竖直估计）
    band = max(4.0, 0.05 * max(w, h))
    for x1, y1, x2, y2 in segs:
        ln = math.hypot(x2 - x1, y2 - y1)
        if ln < min_len:
            continue
        if ((x1 < band and x2 < band) or (x1 > w - band and x2 > w - band)
                or (y1 < band and y2 < band) or (y1 > h - band and y2 > h - band)):
            continue
        out.append([x1, y1, x2, y2])
    return np.asarray(out, dtype=np.float64).reshape(-1, 4) if out else np.zeros((0, 4), dtype=np.float64)


def _weighted_median(values, weights):
    if len(values) == 0:
        return 0.0
    order = np.argsort(values)
    v = np.asarray(values)[order]
    w = np.asarray(weights)[order]
    cum = np.cumsum(w)
    half = cum[-1] * 0.5
    idx = int(np.searchsorted(cum, half))
    idx = min(max(idx, 0), len(v) - 1)
    return float(v[idx])


def _seg_angles_after(H, segs):
    """把线段端点经 H 变换后，相对竖直/水平方向的偏角（度）。"""
    import cv2
    pts = segs.reshape(-1, 1, 2).astype(np.float64)
    if np.allclose(H, np.eye(3), atol=1e-12):
        wp = pts.reshape(-1, 2)
    else:
        wp = cv2.perspectiveTransform(pts, H).reshape(-1, 2)
    a = wp[0::2]
    b = wp[1::2]
    d = b - a
    return d


def detect_vertical(img, focal_mm=None, max_deg=_MAX_TILT_DEG):
    """分析建筑竖直轮廓，返回自动垂直建议。

    返回 {ok, vertical(滑块 -100..100), vertical_deg, residual_deg,
          initial_residual_deg, inliers, lines, confidence, roll_deg, ...}
    失败 → {ok: False, error, lines, ...}
    """
    if img is None:
        return {"ok": False, "error": "无法读取图像"}
    try:
        import cv2
    except Exception:
        return {"ok": False, "error": "透视校准需要 OpenCV"}
    w, h = img.size
    max_side = 1000
    s = min(1.0, max_side / float(max(w, h))) if max(w, h) else 1.0
    gw, gh = max(16, int(round(w * s))), max(16, int(round(h * s)))
    gray_img = img.convert("L")
    if s < 1.0:
        gray_img = gray_img.resize((gw, gh), Image.BILINEAR)
    gray = np.asarray(gray_img, dtype=np.uint8)
    segs = _extract_segments(gray)
    if len(segs) < 3:
        return {"ok": False, "error": "未检测到足够的建筑线条（需要至少 3 条较长的竖直边缘）",
                "lines": int(len(segs)), "roll_deg": None}

    x1, y1, x2, y2 = segs[:, 0], segs[:, 1], segs[:, 2], segs[:, 3]
    dx, dy = x2 - x1, y2 - y1
    lengths = np.hypot(dx, dy)
    # 水平线估 roll（先算出来：即使竖直匹配失败也可供 UI 提示/二次校正）
    roll_deg = None
    with np.errstate(divide="ignore", invalid="ignore"):
        ang_h = np.degrees(np.arctan2(np.abs(dy), np.abs(dx)))
    hmask = np.isfinite(ang_h) & (ang_h <= 12.0) & (lengths >= 20.0)
    if int(hmask.sum()) >= 3:
        hs = segs[hmask]
        hw = lengths[hmask]
        hdx = hs[:, 2] - hs[:, 0]
        hdy = hs[:, 3] - hs[:, 1]
        flip = hdx < 0
        hdx = np.where(flip, -hdx, hdx)
        hdy = np.where(flip, -hdy, hdy)
        signed = np.degrees(np.arctan2(hdy, hdx))
        med_ang = _weighted_median(signed, hw)
        roll_deg = round(-float(med_ang), 2)
    # 近竖直候选：与竖直夹角 ≤ 35°
    with np.errstate(divide="ignore", invalid="ignore"):
        ang_v = np.degrees(np.arctan2(np.abs(dx), np.abs(dy)))
    vmask = np.isfinite(ang_v) & (ang_v <= 35.0) & (lengths >= 20.0)
    segs_v = segs[vmask]
    w_v = lengths[vmask]
    if len(segs_v) < 3:
        return {"ok": False, "error": "未检测到足够的竖直建筑线条（可能画面中缺少建筑/立柱）",
                "lines": int(len(segs_v)), "roll_deg": roll_deg}
    # 只保留最长的 200 条，限制搜索耗时
    if len(segs_v) > 200:
        top = np.argsort(-w_v)[:200]
        segs_v, w_v = segs_v[top], w_v[top]

    f = focal_mm if focal_mm else _DEFAULT_FOCAL_MM
    H_img = _homography_for(gw, gh, 0.0, 0.0, 1.0, f)

    def evaluate(deg):
        H = _homography_for(gw, gh, deg / _MAX_TILT_DEG * 100.0, 0.0, 1.0, f)
        d = _seg_angles_after(H, segs_v)
        ang = np.degrees(np.arctan2(np.abs(d[:, 0]), np.abs(d[:, 1])))
        # 数值异常（消失点穿过线段）按 90° 罚
        ang = np.where(np.isfinite(ang), ang, 90.0)
        med = _weighted_median(ang, w_v)
        return med, ang

    r0, _ = evaluate(0.0)
    best_deg, best_r = 0.0, r0
    # 粗搜索 ±max_deg，步长 0.5°
    grid = np.arange(-max_deg, max_deg + 1e-6, 0.5)
    for deg in grid:
        r, _ = evaluate(float(deg))
        if r < best_r - 1e-6:
            best_r, best_deg = r, float(deg)
    # 细搜索 ±0.5°，步长 0.05°
    lo, hi = max(-max_deg, best_deg - 0.5), min(max_deg, best_deg + 0.5)
    for deg in np.arange(lo, hi + 1e-6, 0.05):
        r, _ = evaluate(float(deg))
        if r < best_r - 1e-6:
            best_r, best_deg = r, float(deg)

    # 初值已接近竖直且提升不显著（噪声级）→ 不强行给非零滑杆值
    if (r0 <= 0.6 and best_r < 0.25 and (r0 - best_r) < 0.2):
        best_deg, best_r = 0.0, r0
    if best_r >= 0.99 and r0 <= 0.9:
        best_deg, best_r = 0.0, r0
    _, ang_best = evaluate(best_deg)
    inlier_thr = max(0.8, best_r * 1.5 + 0.3)
    inl_mask = ang_best <= inlier_thr
    inliers = int(inl_mask.sum())
    inlier_ratio = float(w_v[inl_mask].sum() / max(w_v.sum(), 1e-6))
    improvement = r0 - best_r
    if (inliers < 3 or inlier_ratio < 0.6 or best_r > 1.0
            or (abs(best_deg) > 0.1 and improvement < 0.2)):
        return {"ok": False, "lines": int(len(segs_v)),
                "inliers": inliers, "inlier_ratio": round(inlier_ratio, 3),
                "residual_deg": round(best_r, 2),
                "initial_residual_deg": round(r0, 2),
                "roll_deg": roll_deg,
                "error": "未能可靠估出竖直透视（线条不一致或建筑轮廓不足）"}

    conf = max(0.0, min(1.0, inlier_ratio * (1.0 - min(best_r / 1.5, 0.9))
                      * min(1.0, inliers / 6.0)))
    return {
        "ok": True,
        "vertical": round(best_deg / _MAX_TILT_DEG * 100.0, 1),
        "vertical_deg": round(best_deg, 2),
        "residual_deg": round(best_r, 2),
        "initial_residual_deg": round(r0, 2),
        "inliers": inliers,
        "inlier_ratio": round(inlier_ratio, 3),
        "lines": int(len(segs_v)),
        "confidence": round(conf, 2),
        "roll_deg": roll_deg,
        "focal_mm": round(float(f), 1),
    }


# ── 命令层 ──────────────────────────────────────────────────────────────

@command("perspective_metrics", "editor",
         "[编辑器] 读取当前旋转/透视参数下的输出尺寸与自动裁边矩形（裁剪坐标换算用）。只读。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"},
             "edits": {"type": "object", "description": "可选，省略则用 sidecar"}},
          "required": ["path"], "additionalProperties": False})
def handle_perspective_metrics(params):
    path = params.get("path", "")
    if not path or not os.path.isfile(path):
        return {"error": "Invalid path"}
    dims = source_dims(path)
    if not dims:
        return {"error": "无法读取图像尺寸"}
    edits = params.get("edits")
    if not isinstance(edits, dict):
        try:
            from editor_render import load_edits
            edits = load_edits(path)
        except Exception:
            edits = {}
    rot_w, rot_h = geometry_dims(dims[0], dims[1],
                                 edits.get("rotation", 0),
                                 edits.get("rotate_deg", 0))
    persp = normalize_perspective(edits.get("perspective"))
    focal = read_focal_mm(path)
    active = is_perspective_active(persp)
    if active:
        rect = auto_crop_rect(rot_w, rot_h, persp, focal_mm=focal)
        out_w, out_h = output_dims_after_perspective(rot_w, rot_h, persp, focal_mm=focal)
    else:
        rect = (0, 0, rot_w, rot_h)
        out_w, out_h = rot_w, rot_h
    return {
        "ok": True,
        "source_width": dims[0], "source_height": dims[1],
        "pre_width": rot_w, "pre_height": rot_h,
        "width": out_w, "height": out_h,
        "crop_rect": list(rect) if rect else [0, 0, rot_w, rot_h],
        "cropped": bool(active and (persp or {}).get("auto_crop", True)
                        and (out_w, out_h) != (rot_w, rot_h)),
        "perspective_active": bool(active),
        "perspective": persp,
        "focal_mm": round(float(focal), 2) if focal else None,
        "effective_focal_mm": round(float(focal or _DEFAULT_FOCAL_MM), 1),
    }


@command("perspective_auto", "editor",
         "[编辑器] 自动检测建筑竖直轮廓，返回垂直透视滑杆建议值（并给出 roll 参考）。只读。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string", "description": "照片绝对路径"},
             "edits": {"type": "object", "description": "当前 edits（用于先应用旋转/水平校正再检测）"}},
          "required": ["path"], "additionalProperties": False},
         workfolder_paths=["path"])
def handle_perspective_auto(params):
    path = params.get("path", "")
    if not path or not os.path.isfile(path):
        return {"error": "Invalid path"}
    try:
        from editor_render import load_edits, _load_edit_base, _apply_geometry
        edits = params.get("edits")
        if not isinstance(edits, dict):
            edits = load_edits(path)
        else:
            full = load_edits(path)
            full.update(edits)
            edits = full
        img, _sw, _sh = _load_edit_base(path, edits, max_side=1400)
        if img is None:
            return {"error": "Failed to load image"}
        geo = {k: edits.get(k) for k in ("rotation", "flip_h", "flip_v", "rotate_deg")}
        if any(geo.values()):
            img = _apply_geometry(img, geo)
        focal = read_focal_mm(path)
        res = detect_vertical(img, focal_mm=focal)
        roll = res.get("roll_deg")
        # 先按水平线估计的 roll 旋转，再在旋转后的画面上估垂直透视；
        # 前端会同时应用 rotate_deg += roll 与 vertical（管线顺序 rotate → perspective）。
        if roll is not None and abs(roll) >= 0.25:
            try:
                from photo_s.adjust import apply_rotate
                rotated = apply_rotate(img, float(roll))
                res2 = detect_vertical(rotated, focal_mm=focal)
                if res2.get("ok"):
                    res2["roll_deg"] = round(float(roll), 2)
                    res2["roll_applied"] = True
                    res = res2
                else:
                    res["roll_deg"] = round(float(roll), 2)
            except Exception:
                pass
        if not res.get("ok"):
            return res
        res["ok"] = True
        return res
    except Exception as e:
        return {"error": f"自动垂直检测失败: {e}"}


def register_handlers():
    command_registry.register_all()
    send_log("perspective_fix module loaded (IPC via command_registry)", "info")
