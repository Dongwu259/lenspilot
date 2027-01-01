"""panorama_merge.py — 全景拼接（0.13.0）

把多张有重叠的照片自动合成为全景图：
  1. 解码：RAW 走 raw_develop 线性（camera WB）；普通图片反 sRGB；预览阶段用降采样。
  2. 配准：SIFT（回退 AKAZE/ORB）+ ratio test + RANSAC 单应；按顺序邻接/隔一配对，
     不连通时尝试全配对；参考帧取中间帧，生成树链式传递。
  3. 投影：auto / perspective（单应链）/ cylindrical（圆柱）/ spherical（球面）。
     焦距优先 EXIF 35mm 等效，否则由单应矩阵估计，兜底 28mm。
  4. 融合：预览分辨率上按重叠区中位亮度比求每帧曝光增益（可关）；线性域距离变换
     权重加权融合（接缝平滑过渡）；自动裁边（最大内接矩形 + 1% 安全边）。
  5. 输出：16-bit sRGB TIFF + JPEG 预览 + 配方 JSON；条带合成控制内存；绝不覆盖。
  6. 命令：detect_panorama_groups / merge_panorama_preview / merge_panorama /
     merge_panorama_batch；进度事件 panorama_progress；task_cancel 取消。

旧调用 photo_merge.handle_merge_panorama 委托到本模块（返回 path 为 JPEG 预览）。
"""

import base64
import io
import json
import math
import os
import time
from collections import OrderedDict, deque

import numpy as np
from PIL import Image, ImageOps

import command_registry
from command_registry import command
from service import send_event, send_log
import raw_develop
import task_cancel

try:
    import cv2
    _CV2 = True
except Exception:  # pragma: no cover - 缺 opencv 的降级路径
    cv2 = None
    _CV2 = False

_PANO_MIN, _PANO_MAX = 2, 30
_PANO_WARN_N = 20
_PREVIEW_INPUT_MAX = 1100
_PREVIEW_OUTPUT_MAX = 1400
_GROUP_PREVIEW_MAX = 640
_TILE_ROWS = 256
_MAX_OUTPUT_PIXELS = 200_000_000
_MAX_PREVIEW_CANVAS_PIXELS = 30_000_000
_DEFAULT_F35 = 28.0
_FULL_FRAME_DIAG_MM = math.sqrt(36.0 * 36.0 + 24.0 * 24.0)  # 43.2666mm
_PROJECTIONS = ("auto", "perspective", "cylindrical", "spherical")
_MEMORY_BUDGET = max(256, int(os.environ.get("LP_PANO_MEMORY_MB", "1500"))) * 1024 * 1024


class PanoramaError(Exception):
    """带机器可读 code 的全景错误。"""

    def __init__(self, message, code="stitch_failed"):
        super().__init__(message)
        self.code = code


# ── 通用小工具 ──────────────────────────────────────────────────────────

def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise PanoramaError("已取消", "cancelled")


def _emit_progress(task_id, payload):
    try:
        data = dict(payload or {})
        if task_id:
            data["task_id"] = task_id
        send_event("panorama_progress", data, noblock=True)
    except Exception:
        pass


def _progress_adapter(task_id):
    def _cb(phase, done, total, message=""):
        _emit_progress(task_id, {
            "phase": phase, "done": done, "total": total, "message": message,
        })
    return _cb


def _prog(progress_cb, phase, done, total, message=""):
    if progress_cb:
        try:
            progress_cb(phase, done, total, message)
        except Exception:
            pass


def _normalize_projection(value):
    v = str(value or "auto").strip().lower()
    alias = {
        "": "auto", "auto": "auto",
        "perspective": "perspective", "plane": "perspective", "flat": "perspective",
        "persp": "perspective",
        "cylindrical": "cylindrical", "cyl": "cylindrical", "cylinder": "cylindrical",
        "spherical": "spherical", "sph": "spherical", "sphere": "spherical",
    }
    if v not in alias:
        raise PanoramaError(
            f"不支持的投影方式: {value}（可选 auto/cylindrical/spherical/perspective）",
            "bad_params")
    return alias[v]


def _luma_rgb(lin):
    return (lin[..., 0] * np.float32(0.2126) + lin[..., 1] * np.float32(0.7152)
            + lin[..., 2] * np.float32(0.0722)).astype(np.float32)


def _tone_map(rad, anchor, soft=True):
    """线性合并结果 →（可选软肩）→ sRGB 编码 float32 0..1。"""
    x = np.maximum(rad.astype(np.float32) * np.float32(anchor), 0.0)
    if soft:
        knee = np.float32(0.75)
        over = x > knee
        if over.any():
            x[over] = knee + (1.0 - knee) * np.tanh((x[over] - knee) / (1.0 - knee))
    np.clip(x, 0.0, 1.0, out=x)
    return raw_develop.linear_to_srgb(x)


def _num(v):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _parse_date(s):
    if not s:
        return None
    s = str(s).strip().strip("\x00")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y:%m:%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return time.mktime(time.strptime(s[:19], fmt))
        except Exception:
            continue
    return None


# ── 元数据 ──────────────────────────────────────────────────────────────

def _is_raw(path):
    return os.path.splitext(str(path))[1].lower() in raw_develop.RAW_EXTS


def _pil_exif(path):
    tags = {}
    exif_bytes = b""
    try:
        with Image.open(path) as img:
            exif_bytes = img.info.get("exif") or b""
            ex = img.getexif()
            if ex:
                for k, v in ex.items():
                    tags[int(k)] = v
                try:
                    for k, v in ex.get_ifd(0x8769).items():
                        tags[int(k)] = v
                except Exception:
                    pass
    except Exception:
        pass
    return tags, exif_bytes


def _read_meta(path):
    """拍摄时间 / 相机 / 焦距信息；失败字段为 None（时间兜底 mtime）。"""
    out = {
        "path": path, "time": None, "time_src": None, "camera": None,
        "focal_mm": None, "focal35": None, "exif_bytes": b"",
        "orientation": 1, "raw": _is_raw(path),
    }
    if out["raw"]:
        try:
            import hdr_merge as _hdr
            sm = _hdr._read_shot_meta(path)
            out["time"] = sm.get("time")
            out["time_src"] = sm.get("time_src")
            out["camera"] = sm.get("camera")
            out["focal_mm"] = sm.get("focal")
        except Exception:
            pass
        try:
            import rawpy
            with rawpy.imread(path) as raw:
                thumb = raw.extract_thumb()
                if thumb and thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(io.BytesIO(thumb.data)) as im:
                        ex = im.getexif()
                        tags = dict(ex) if ex else {}
                        try:
                            tags.update(dict(ex.get_ifd(0x8769)))
                        except Exception:
                            pass
                        f35 = _num(tags.get(41989))
                        if f35:
                            out["focal35"] = f35
                        if out["focal_mm"] is None:
                            out["focal_mm"] = _num(tags.get(37386))
                        if not out["camera"]:
                            mk = str(tags.get(271) or "").strip()
                            md = str(tags.get(272) or "").strip()
                            out["camera"] = f"{mk} {md}".strip() or None
                        if out["time"] is None:
                            t = _parse_date(tags.get(36867) or tags.get(36868)
                                            or tags.get(306))
                            if t:
                                out["time"] = t
                                out["time_src"] = "exif"
                        out["orientation"] = int(_num(tags.get(274)) or 1)
        except Exception:
            pass
    else:
        tags, exif_bytes = _pil_exif(path)
        out["exif_bytes"] = exif_bytes
        out["focal_mm"] = _num(tags.get(37386))
        out["focal35"] = _num(tags.get(41989))
        mk = str(tags.get(271) or "").strip()
        md = str(tags.get(272) or "").strip()
        out["camera"] = f"{mk} {md}".strip() or None
        t = _parse_date(tags.get(36867) or tags.get(36868) or tags.get(306))
        if t:
            out["time"] = t
            out["time_src"] = "exif"
        out["orientation"] = int(_num(tags.get(274)) or 1)
    if out["time"] is None:
        try:
            out["time"] = float(os.path.getmtime(path))
            out["time_src"] = "mtime"
        except Exception:
            out["time"] = None
    return out


# ── 图像读取（预览 / 全尺寸） ───────────────────────────────────────────

def _downscale_linear(lin, max_side):
    h, w = lin.shape[:2]
    s = min(1.0, float(max_side) / float(max(w, h))) if max(w, h) else 1.0
    if s >= 1.0:
        return lin.astype(np.float32)
    nw, nh = max(8, int(round(w * s))), max(8, int(round(h * s)))
    if _CV2:
        out = cv2.resize(lin, (nw, nh), interpolation=cv2.INTER_AREA)
    else:
        out = np.asarray(Image.fromarray((np.clip(lin, 0, 1) * 255).astype(np.uint8))
                         .resize((nw, nh), Image.BILINEAR), np.float32) / 255.0
    return out.astype(np.float32)


def _full_dims(path):
    """EXIF 方向转正后的全尺寸 (w, h)。"""
    if _is_raw(path):
        d = raw_develop.raw_dimensions(path)
        if d:
            return (int(d[0]), int(d[1]))
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            return (int(im.size[0]), int(im.size[1]))
    except Exception:
        pass
    if os.path.splitext(path)[1].lower() in (".tif", ".tiff"):
        try:
            import tifffile
            with tifffile.TiffFile(path) as tf:
                shape = tf.pages[0].shape
                if len(shape) >= 2:
                    return (int(shape[1]), int(shape[0]))
        except Exception:
            pass
    d = raw_develop.raw_dimensions(path)
    if d:
        return (int(d[0]), int(d[1]))
    return None


def _load_preview_linear(path, max_side, cancel_check=None):
    """返回 (linear float32 preview [0..1], full_w, full_h)。"""
    _check_cancel(cancel_check)
    if os.path.splitext(path)[1].lower() in (".tif", ".tiff"):
        # 0.16.0：16-bit TIFF（HDR 全景的 HDR 中间片）走 16-bit 线性解码
        arr16, meta = raw_develop.load_linear(path, cancel_check=cancel_check)
        if arr16 is None:
            if meta == "cancelled":
                raise PanoramaError("已取消", "cancelled")
            raise PanoramaError(
                f"无法读取 {os.path.basename(path)}: {meta}", "decode_failed")
        full_h, full_w = int(arr16.shape[0]), int(arr16.shape[1])
        lin = arr16.astype(np.float32) / 65535.0
        lin = _downscale_linear(lin, max_side)
        return lin.astype(np.float32), int(full_w), int(full_h)
    if _is_raw(path):
        try:
            arr, meta = raw_develop.decode_linear(path, cancel_check=cancel_check,
                                                  half_size=True)
        except TypeError:
            arr, meta = raw_develop.decode_linear(path, cancel_check=cancel_check)
        if arr is None:
            if meta == "cancelled":
                raise PanoramaError("已取消", "cancelled")
            raise PanoramaError(
                f"RAW 解码失败: {os.path.basename(path)}（{meta}）", "decode_failed")
        fd = _full_dims(path) or (int(arr.shape[1]) * 2, int(arr.shape[0]) * 2)
        lin = arr.astype(np.float32) / 65535.0
        lin = _downscale_linear(lin, max_side)
        return lin.astype(np.float32), int(fd[0]), int(fd[1])
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode != "RGB":
                im = im.convert("RGB")
            full_w, full_h = int(im.size[0]), int(im.size[1])
            s = min(1.0, float(max_side) / float(max(full_w, full_h))) \
                if max(full_w, full_h) else 1.0
            if s < 1.0:
                im = im.resize((max(8, int(round(full_w * s))),
                                max(8, int(round(full_h * s)))), Image.BILINEAR)
            arr8 = np.asarray(im, dtype=np.uint8)
        lin = raw_develop.srgb_to_linear(arr8.astype(np.float32) / 255.0)
        return lin.astype(np.float32), full_w, full_h
    except Exception:
        # 16-bit TIFF 等 PIL 不稳的格式 → 走 raw_develop.load_linear
        try:
            arr16, meta = raw_develop.load_linear(path, cancel_check=cancel_check)
        except Exception as e:
            raise PanoramaError(f"无法读取 {os.path.basename(path)}: {e}",
                                "decode_failed")
        if arr16 is None:
            if meta == "cancelled":
                raise PanoramaError("已取消", "cancelled")
            raise PanoramaError(
                f"无法读取 {os.path.basename(path)}: {meta}", "decode_failed")
        full_h, full_w = int(arr16.shape[0]), int(arr16.shape[1])
        lin = arr16.astype(np.float32) / 65535.0
        lin = _downscale_linear(lin, max_side)
        return lin.astype(np.float32), full_w, full_h


# ── 特征与匹配 ──────────────────────────────────────────────────────────

def _detector_kind():
    if not _CV2:
        raise PanoramaError("全景拼接需要 opencv（当前环境缺失）", "no_opencv")
    if hasattr(cv2, "SIFT_create"):
        return "SIFT"
    if hasattr(cv2, "AKAZE_create"):
        return "AKAZE"
    return "ORB"


def _to_gray_u8(lin):
    disp = raw_develop.linear_to_srgb(np.clip(lin, 0.0, 1.0))
    u8 = np.rint(np.clip(disp, 0.0, 1.0) * 255.0).astype(np.uint8)
    if u8.ndim == 3 and u8.shape[2] >= 3:
        return cv2.cvtColor(u8[..., :3], cv2.COLOR_RGB2GRAY)
    return u8


def _detect_features(gray, kind, nfeatures=3000):
    try:
        if kind == "SIFT":
            det = cv2.SIFT_create(nfeatures=nfeatures)
            norm = cv2.NORM_L2
        elif kind == "AKAZE":
            det = cv2.AKAZE_create()
            norm = cv2.NORM_HAMMING
        else:
            det = cv2.ORB_create(nfeatures=max(2000, nfeatures), fastThreshold=10)
            norm = cv2.NORM_HAMMING
        kps, desc = det.detectAndCompute(gray, None)
    except Exception:
        return None
    if kps is None or desc is None or len(kps) < 8:
        return None
    pts = np.array([kp.pt for kp in kps], dtype=np.float32)
    return {"pts": pts, "desc": desc, "norm": norm}


def _pair_homography(fa, fb, dims_i, dims_j, min_inliers=12, min_overlap=0.08):
    """估计 H 把 j(fb) 映射到 i(fa)；失败返回 None。"""
    if fa is None or fb is None or fa["norm"] != fb["norm"]:
        return None
    wi, hi = dims_i
    wj, hj = dims_j
    try:
        matcher = cv2.BFMatcher(fa["norm"])
        raw = matcher.knnMatch(fb["desc"], fa["desc"], k=2)  # query j -> train i
    except Exception:
        return None
    good = []
    for pair in raw:
        if len(pair) >= 2:
            if pair[0].distance < 0.75 * pair[1].distance:
                good.append(pair[0])
        elif len(pair) == 1:
            good.append(pair[0])
    if len(good) < 8:
        return None
    src = np.float32([fb["pts"][m.queryIdx] for m in good]).reshape(-1, 1, 2)
    dst = np.float32([fa["pts"][m.trainIdx] for m in good]).reshape(-1, 1, 2)
    try:
        H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    except Exception:
        return None
    if H is None or mask is None:
        return None
    mask = mask.ravel().astype(bool)
    inl = int(mask.sum())
    if inl < min_inliers:
        return None
    ratio = inl / float(len(good))
    if ratio < 0.2:
        return None
    H = H.astype(np.float64)
    if not np.all(np.isfinite(H)):
        return None
    # 中心雅可比：缩放/镜像 sanity
    c = np.array([wj / 2.0, hj / 2.0, 1.0])
    c2 = H @ c
    if abs(c2[2]) < 1e-9:
        return None
    c2 = c2[:2] / c2[2]
    eps = 1.0

    def _mp(x, y):
        v = H @ np.array([x, y, 1.0])
        if abs(v[2]) < 1e-12:
            return None
        return v[:2] / v[2]

    p0 = _mp(wj / 2.0, hj / 2.0)
    px = _mp(wj / 2.0 + eps, hj / 2.0)
    py = _mp(wj / 2.0, hj / 2.0 + eps)
    if p0 is None or px is None or py is None:
        return None
    det = float((px[0] - p0[0]) * (py[1] - p0[1]) - (px[1] - p0[1]) * (py[0] - p0[0]))
    if not math.isfinite(det) or det <= 1e-6:
        return None
    scale = math.sqrt(det)
    if scale < 0.2 or scale > 5.0:
        return None
    # 采样网格估计重叠比例
    gx, gy = np.meshgrid(np.linspace(0, wj - 1, 16), np.linspace(0, hj - 1, 16))
    pts = np.stack([gx.ravel(), gy.ravel(), np.ones(gx.size)], 0)
    q = H @ pts
    den = q[2:3].copy()
    den[np.abs(den) < 1e-9] = 1e-9
    q = q[:2] / den
    inside = ((q[0] >= 0) & (q[0] <= wi - 1)
              & (q[1] >= 0) & (q[1] <= hi - 1))
    overlap = float(inside.mean())
    if overlap < min_overlap:
        return None
    return {"H": H, "inliers": inl, "ratio": ratio, "overlap": overlap,
            "matches": len(good)}


def _K(f, w, h):
    return np.array([[f, 0.0, w / 2.0], [0.0, f, h / 2.0], [0.0, 0.0, 1.0]],
                    dtype=np.float64)


def _focal_from_edge(H, dims_i, dims_j):
    """由单应矩阵估计归一化焦距 k = f_px / diag（K^-1 H K 应接近旋转）。"""
    wi, hi = dims_i
    wj, hj = dims_j
    di = math.hypot(wi, hi)
    dj = math.hypot(wj, hj)
    best_k, best_err = None, 1e9
    for k in np.geomspace(0.25, 2.5, 90):
        Ki = _K(float(k) * di, wi, hi)
        Kj = _K(float(k) * dj, wj, hj)
        try:
            M = np.linalg.inv(Ki) @ H @ Kj
        except Exception:
            continue
        # 单应矩阵只确定到尺度；sR 的 Frobenius 范数 = s*sqrt(3)
        n = float(np.linalg.norm(M))
        if n < 1e-12:
            continue
        M = M / np.float64(n / math.sqrt(3.0))
        E = M @ M.T - np.eye(3)
        err = float(np.sum(E * E))
        if err < best_err:
            best_err, best_k = err, float(k)
    if best_k is None or best_err > 0.08:
        return None
    return best_k


def _rot_from_h(H, Ki, Kj):
    """R ≈ proj_SO3(Ki^-1 H Kj)"""
    M = np.linalg.inv(Ki) @ H @ Kj
    n = float(np.linalg.norm(M))
    if n > 1e-12:
        M = M / n
    U, S, Vt = np.linalg.svd(M)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1.0
        R = U @ Vt
    return R


def _estimate_focal_norm(edges, dims, metas):
    for m in metas or []:
        f35 = m.get("focal35")
        if f35:
            try:
                f35 = float(f35)
            except (TypeError, ValueError):
                continue
            if 5.0 <= f35 <= 300.0:
                return f35 / _FULL_FRAME_DIAG_MM, "exif", f35
    est = []
    for e in edges:
        k = _focal_from_edge(e["H"], dims[e["i"]], dims[e["j"]])
        if k is not None:
            est.append(k)
    if est:
        k = float(np.median(est))
        k = max(0.2, min(2.5, k))
        return k, "estimated", k * _FULL_FRAME_DIAG_MM
    k = _DEFAULT_F35 / _FULL_FRAME_DIAG_MM
    return k, "default", _DEFAULT_F35


# ── 几何估计 ────────────────────────────────────────────────────────────

def _border_points(w, h, n=8):
    pts = []
    for k in range(n + 1):
        t = k / float(n)
        x = t * (w - 1)
        y = t * (h - 1)
        pts.extend([(x, 0.0), (x, h - 1.0), (0.0, y), (w - 1.0, y)])
    return pts


def _frame_map_canvas(geom, fi, U, V):
    """输出画布坐标 (U,V)（预览参考帧像素尺度）→ 帧 fi 的预览像素坐标。"""
    c = geom["canvas"]
    fr = geom["frames"][fi]
    mode = geom["mode"]
    if mode == "perspective":
        rx = U + np.float32(c["ox"])
        ry = V + np.float32(c["oy"])
        H = fr["H_ref_to_i"]
        den = H[2, 0] * rx + H[2, 1] * ry + H[2, 2]
        den = np.where(np.abs(den) < 1e-9, 1e-9, den)
        sx = (H[0, 0] * rx + H[0, 1] * ry + H[0, 2]) / den
        sy = (H[1, 0] * rx + H[1, 1] * ry + H[1, 2]) / den
        return sx.astype(np.float32), sy.astype(np.float32)
    f_out = geom["f_out"]
    pu = (U + np.float32(c["ox"])) / np.float32(f_out)
    pv = (V + np.float32(c["oy"])) / np.float32(f_out)
    if mode == "cylindrical":
        dx = np.sin(pu)
        dy = pv
        dz = np.cos(pu)
    else:  # spherical
        cl = np.cos(pv)
        dx = np.sin(pu) * cl
        dy = np.sin(pv)
        dz = np.cos(pu) * cl
    R = fr["R_i_from_r"]
    ix = R[0, 0] * dx + R[0, 1] * dy + R[0, 2] * dz
    iy = R[1, 0] * dx + R[1, 1] * dy + R[1, 2] * dz
    iz = R[2, 0] * dx + R[2, 1] * dy + R[2, 2] * dz
    iz = np.where(np.abs(iz) < 1e-9, 1e-9, iz)
    f = fr["f"]
    w = fr["w"]
    h = fr["h"]
    sx = f * (ix / iz) + w / 2.0
    sy = f * (iy / iz) + h / 2.0
    return sx.astype(np.float32), sy.astype(np.float32)


def _estimate_geometry(previews, metas, projection, cancel_check=None,
                       progress_cb=None):
    """previews: [{lin,w,h,full_w,full_h}] → geometry dict。"""
    n = len(previews)
    if not _CV2:
        raise PanoramaError("全景拼接需要 opencv（当前环境缺失）", "no_opencv")
    kind = _detector_kind()
    dims = [(p["w"], p["h"]) for p in previews]
    grays = [_to_gray_u8(p["lin"]) for p in previews]
    feats = []
    for i in range(n):
        _check_cancel(cancel_check)
        feats.append(_detect_features(grays[i], kind))
        _prog(progress_cb, "match", i + 1, n + 1, "features")
    if sum(1 for f in feats if f is not None) < 2:
        raise PanoramaError("照片特征太少，无法自动配准（请确认照片清晰且有足够细节）",
                            "stitch_failed")

    def _try_pair(i, j):
        res = _pair_homography(feats[i], feats[j], dims[i], dims[j])
        if res is not None:
            res["i"], res["j"] = i, j
        return res

    pairs = []
    seen = set()

    def _add_pair(i, j):
        if i == j or i < 0 or j < 0 or i >= n or j >= n:
            return
        key = (min(i, j), max(i, j))
        if key in seen:
            return
        seen.add(key)
        pairs.append(key)

    for i in range(n - 1):
        _add_pair(i, i + 1)
    for i in range(n - 2):
        _add_pair(i, i + 2)

    edges = []
    total_match = max(1, len(pairs))
    for k, (i, j) in enumerate(pairs):
        _check_cancel(cancel_check)
        res = _try_pair(i, j)  # H maps j -> i
        if res is not None:
            edges.append(res)
        _prog(progress_cb, "match", min(n + 1, n + 1 + k), n + 1 + total_match,
              f"{os.path.basename(previews[i]['path'])}↔"
              f"{os.path.basename(previews[j]['path'])}")

    ref = n // 2

    def _connected(edge_list):
        adj = [[] for _ in range(n)]
        for e in edge_list:
            i, j, H = e["i"], e["j"], e["H"]
            adj[i].append((j, H))
            try:
                adj[j].append((i, np.linalg.inv(H)))
            except Exception:
                pass
        seen_nodes = {ref}
        q = deque([ref])
        while q:
            u = q.popleft()
            for v, _H in adj[u]:
                if v not in seen_nodes:
                    seen_nodes.add(v)
                    q.append(v)
        return len(seen_nodes) == n, seen_nodes

    conn, seen_nodes = _connected(edges)
    if not conn and n <= 10:
        all_pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
        # 把未尝试的配对补上（最多再试 30 对）
        extra = 0
        for (i, j) in all_pairs:
            if (i, j) in seen:
                continue
            if extra >= 30:
                break
            extra += 1
            seen.add((i, j))
            res = _try_pair(i, j)
            if res is not None:
                edges.append(res)
        conn, seen_nodes = _connected(edges)
    if not conn:
        bad = [os.path.basename(previews[i]["path"]) for i in range(n) if i not in seen_nodes]
        raise PanoramaError(
            "拼接失败：照片 " + "、".join(bad[:4])
            + " 与其它照片重叠不足（需要约 15% 以上重叠，并按拍摄顺序排列）",
            "disconnected")

    if not edges:
        raise PanoramaError(
            "拼接失败：相邻照片没有足够重叠（需要约 15% 以上重叠，并按拍摄顺序排列）",
            "low_overlap")

    k_norm, focal_src, focal_mm = _estimate_focal_norm(edges, dims, metas)
    frames = []
    for i in range(n):
        w, h = dims[i]
        frames.append({
            "w": w, "h": h, "path": previews[i]["path"],
            "f": k_norm * math.hypot(w, h),
            "diag": math.hypot(w, h),
        })

    # 邻接表（含旋转）
    adj = [[] for _ in range(n)]
    for e in edges:
        i, j, H = e["i"], e["j"], e["H"]
        Ki = _K(frames[i]["f"], frames[i]["w"], frames[i]["h"])
        Kj = _K(frames[j]["f"], frames[j]["w"], frames[j]["h"])
        R_ij = _rot_from_h(H, Ki, Kj)  # maps j camera -> i camera
        adj[i].append((j, H, R_ij, e))
        try:
            Hinv = np.linalg.inv(H)
        except Exception:
            continue
        adj[j].append((i, Hinv, R_ij.T, e))

    Hr = [None] * n
    Rr = [None] * n
    Hr[ref] = np.eye(3)
    Rr[ref] = np.eye(3)
    q = deque([ref])
    tree_edges = []
    while q:
        i = q.popleft()
        for (j, H_i_j, R_i_j, e) in adj[i]:
            if Hr[j] is not None:
                continue
            H_new = Hr[i] @ H_i_j
            if abs(H_new[2, 2]) > 1e-12:
                H_new = H_new / H_new[2, 2]
            Hr[j] = H_new
            Rr[j] = Rr[i] @ R_i_j
            tree_edges.append(e)
            q.append(j)
    if any(x is None for x in Hr):
        bad = [os.path.basename(previews[i]["path"]) for i in range(n) if Hr[i] is None]
        raise PanoramaError(
            "拼接失败：照片 " + "、".join(bad[:4]) + " 与其它照片重叠不足",
            "disconnected")

    # 投影选择
    proj = _normalize_projection(projection)
    warnings = []
    if n > _PANO_WARN_N:
        warnings.append(f"照片较多（{n} 张），合成耗时与内存占用较高")
    if focal_src == "estimated":
        warnings.append(f"未读取到焦距 EXIF，焦距由画面估计（约 {focal_mm:.0f}mm）")
    elif focal_src == "default":
        warnings.append("未读取到焦距 EXIF，使用默认 28mm 焦距（可切换平面投影）")

    # 角点方向范围（用于 auto 投影与画布）
    ref_w, ref_h = dims[ref]
    f_out = frames[ref]["f"]
    lons, lats = [], []
    for i in range(n):
        w, h = dims[i]
        f = frames[i]["f"]
        for (x, y) in _border_points(w, h, 6):
            d_i = np.array([(x - w / 2.0) / f, (y - h / 2.0) / f, 1.0])
            d_i /= np.linalg.norm(d_i)
            d_r = Rr[i] @ d_i
            hist = math.hypot(d_r[0], d_r[2])
            if d_r[2] <= 1e-3 or hist <= 1e-9:
                continue
            lons.append(math.atan2(d_r[0], d_r[2]))
            lats.append(math.atan2(d_r[1], hist))
    if lons:
        span_h = math.degrees(max(lons) - min(lons))
        span_v = math.degrees(max(lats) - min(lats))
    else:
        span_h = span_v = 0.0
    if proj == "auto":
        if span_v > 60.0:
            proj = "spherical"
        elif span_h > 55.0:
            proj = "cylindrical"
        else:
            proj = "perspective"

    canvas = None
    if proj == "perspective":
        xs, ys = [], []
        ok_corners = 0
        for i in range(n):
            w, h = dims[i]
            for (x, y) in ((0.0, 0.0), (w - 1.0, 0.0), (w - 1.0, h - 1.0),
                           (0.0, h - 1.0)):
                v = Hr[i] @ np.array([x, y, 1.0])
                if abs(v[2]) < 1e-9:
                    continue
                xs.append(float(v[0] / v[2]))
                ys.append(float(v[1] / v[2]))
                ok_corners += 1
        if ok_corners < 4 or not xs:
            raise PanoramaError("拼接失败：平面投影参数估计失败，请尝试自动/圆柱投影",
                                "stitch_failed")
        ox = math.floor(min(xs)) - 1
        oy = math.floor(min(ys)) - 1
        cw = int(math.ceil(max(xs)) + 1 - ox)
        ch = int(math.ceil(max(ys)) + 1 - oy)
        canvas = {"ox": float(ox), "oy": float(oy), "w": cw, "h": ch}
    else:
        us, vs = [], []
        for i in range(n):
            w, h = dims[i]
            f = frames[i]["f"]
            for (x, y) in _border_points(w, h, 8):
                d_i = np.array([(x - w / 2.0) / f, (y - h / 2.0) / f, 1.0])
                d_i /= np.linalg.norm(d_i)
                d_r = Rr[i] @ d_i
                hist = math.hypot(d_r[0], d_r[2])
                if d_r[2] <= 1e-3 or hist <= 1e-9:
                    continue
                lon = math.atan2(d_r[0], d_r[2])
                if proj == "cylindrical":
                    us.append(f_out * lon)
                    vs.append(f_out * (d_r[1] / hist))
                else:
                    lat = math.atan2(d_r[1], hist)
                    us.append(f_out * lon)
                    vs.append(f_out * lat)
        if not us:
            raise PanoramaError("拼接失败：投影参数估计失败（照片视角可能超出范围）",
                                "stitch_failed")
        if (max(us) - min(us)) > f_out * math.radians(300):
            raise PanoramaError("拼接失败：照片覆盖角度过大，无法投影到单一画面",
                                "too_large")
        ox = math.floor(min(us)) - 1
        oy = math.floor(min(vs)) - 1
        cw = int(math.ceil(max(us)) + 1 - ox)
        ch = int(math.ceil(max(vs)) + 1 - oy)
        canvas = {"ox": float(ox), "oy": float(oy), "w": cw, "h": ch}
    if canvas["w"] <= 0 or canvas["h"] <= 0:
        raise PanoramaError("拼接失败：输出画布为空", "stitch_failed")
    if canvas["w"] * canvas["h"] > _MAX_PREVIEW_CANVAS_PIXELS:
        raise PanoramaError("拼接失败：投影范围过大，请改用自动/圆柱/球面投影或减少照片",
                            "too_large")

    for i in range(n):
        fr = frames[i]
        fr["R_r_from_i"] = Rr[i]
        fr["R_i_from_r"] = Rr[i].T
        if proj == "perspective":
            try:
                fr["H_ref_to_i"] = np.linalg.inv(Hr[i])
            except Exception:
                fr["H_ref_to_i"] = np.eye(3)
        else:
            fr["H_ref_to_i"] = None

    overlap_min = min(float(e["overlap"]) for e in tree_edges) if tree_edges \
        else min(float(e["overlap"]) for e in edges)
    if overlap_min < 0.2:
        warnings.append(f"部分照片重叠较低（最低 {overlap_min * 100:.0f}%），接缝处可能错位")
    # 方向不一致警告
    oris = [int((m or {}).get("orientation") or 1) for m in (metas or [])]
    if any(o != oris[0] for o in oris):
        warnings.append("照片方向标记不一致，请确认横竖方向")
    _prog(progress_cb, "estimate", 1, 1, proj)
    geom = {
        "mode": proj, "ref": ref, "frames": frames, "canvas": canvas,
        "f_out": f_out, "focal_norm": k_norm, "focal_mm": focal_mm,
        "focal_src": focal_src, "edges": edges, "overlap_min": overlap_min,
        "warnings": warnings, "dims": dims,
        "span_h": span_h, "span_v": span_v,
    }
    return geom


# ── 预览渲染 / 增益 / 裁边 ──────────────────────────────────────────────

def _preview_render(geom, previews, exposure_match, cancel_check=None,
                    progress_cb=None, max_side=_PREVIEW_OUTPUT_MAX):
    """在预览画布上 warp + 曝光匹配 + 融合 + 自动裁边。返回 plan dict。"""
    n = len(previews)
    cw, ch = geom["canvas"]["w"], geom["canvas"]["h"]
    ps = min(1.0, float(max_side) / float(max(cw, ch, 1)))
    out_w = max(8, int(round(cw * ps)))
    out_h = max(8, int(round(ch * ps)))
    us = np.arange(out_w, dtype=np.float32) / np.float32(ps)
    vs = np.arange(out_h, dtype=np.float32) / np.float32(ps)
    U = us[None, :]
    V = vs[:, None]
    warped = []
    valid = []
    for i in range(n):
        _check_cancel(cancel_check)
        fr = geom["frames"][i]
        w, h = fr["w"], fr["h"]
        sx, sy = _frame_map_canvas(geom, i, U, V)
        sx = np.broadcast_to(sx, (out_h, out_w))
        sy = np.broadcast_to(sy, (out_h, out_w))
        ok = (np.isfinite(sx) & np.isfinite(sy)
              & (sx >= 0.5) & (sx <= w - 1.5)
              & (sy >= 0.5) & (sy <= h - 1.5))
        mx = np.where(ok, sx, 0.0).astype(np.float32)
        my = np.where(ok, sy, 0.0).astype(np.float32)
        lin = previews[i]["lin"]
        if _CV2:
            wp = cv2.remap(lin, mx, my, cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        else:
            wp = np.zeros((out_h, out_w, 3), np.float32)
        wp = wp.astype(np.float32) * ok[..., None]
        warped.append(wp)
        valid.append(ok)
        _prog(progress_cb, "warp", i + 1, n, os.path.basename(previews[i]["path"]))

    # 曝光匹配
    gains = np.ones(n, dtype=np.float32)
    gain_warnings = []
    if exposure_match and n >= 2:
        rows, rhs = [], []
        for e in geom["edges"]:
            i, j = e["i"], e["j"]
            m = valid[i] & valid[j]
            if int(m.sum()) < 200:
                continue
            li = _luma_rgb(warped[i][m])
            lj = _luma_rgb(warped[j][m])
            sel = (li > 0.01) & (lj > 0.01) & (li < 0.95) & (lj < 0.95)
            if int(sel.sum()) < 100:
                continue
            ri = float(np.median(li[sel]))
            rj = float(np.median(lj[sel]))
            if ri <= 1e-6 or rj <= 1e-6:
                continue
            row = np.zeros(n, dtype=np.float64)
            row[j] = 1.0
            row[i] = -1.0
            rows.append(row)
            rhs.append(math.log(ri / rj))
        if rows:
            A = np.vstack(rows)
            b = np.array(rhs, dtype=np.float64)
            lam = 1e-3
            A2 = np.vstack([A, math.sqrt(lam) * np.eye(n)])
            b2 = np.concatenate([b, np.zeros(n)])
            try:
                x, *_ = np.linalg.lstsq(A2, b2, rcond=None)
                x = x - float(np.mean(x))
                if float(np.max(x) - np.min(x)) > math.log(2.0):
                    gain_warnings.append(
                        "帧间曝光差较大（>1EV），已限制曝光匹配增益（可在素材中关闭曝光匹配）")
                gains = np.exp(np.clip(x, math.log(0.5), math.log(2.0))).astype(np.float32)
            except Exception:
                gains = np.ones(n, dtype=np.float32)

    # 距离变换权重
    weights = []
    for i in range(n):
        vm = valid[i].astype(np.uint8)
        if _CV2:
            wgt = cv2.distanceTransform(vm, cv2.DIST_L2, 3).astype(np.float32)
        else:
            wgt = vm.astype(np.float32)
        weights.append(wgt)

    # 加权融合
    acc = np.zeros((out_h, out_w, 3), np.float32)
    wsum = np.zeros((out_h, out_w), np.float32)
    for i in range(n):
        _check_cancel(cancel_check)
        wv = weights[i] * np.float32(gains[i])
        acc += warped[i] * wv[..., None]
        wsum += weights[i]
    blend = acc / np.maximum(wsum, 1e-6)[..., None]
    blend[wsum <= 1e-6] = 0.0
    union = wsum > 1e-6
    if not bool(union.any()):
        raise PanoramaError("拼接失败：照片之间没有有效重叠，无法生成全景", "low_overlap")

    crop_rect = _crop_rect(union, True)
    crop_enabled_rect = _crop_rect(union, False)
    # 用面积校验（自动裁边矩形必须有效）
    if crop_rect is None or crop_rect[2] < 2 or crop_rect[3] < 2:
        crop_rect = crop_enabled_rect
    # 色调锚点
    ref_idx = geom["ref"]
    if geom.get("any_raw", False):
        target = 0.18
    else:
        target = float(np.median(_luma_rgb(previews[ref_idx]["lin"])))
        if target <= 1e-4:
            target = 0.18
    med = float(np.median(_luma_rgb(blend[union])))
    if med <= 1e-6:
        raise PanoramaError("拼接失败：照片之间没有有效重叠，无法生成全景", "low_overlap")
    tone_scale = max(0.05, min(20.0, target / med))

    # 预览显示编码（默认按自动裁边矩形显示；auto_crop=false 时由调用方重渲染全画布）
    display_rect = crop_rect
    enc = _tone_map(blend, tone_scale, soft=bool(geom.get("any_raw", False)))
    x, y, w, h = display_rect
    prev_img = np.rint(np.clip(enc[y:y + h, x:x + w], 0.0, 1.0) * 255.0).astype(np.uint8)
    plan = {
        "ps": ps, "out_w": out_w, "out_h": out_h,
        "weights": weights, "gains": gains, "valid_count": n,
        "crop_rect": crop_rect,          # 自动裁边矩形（预览渲染像素）
        "display_rect": display_rect,
        "tone_scale": float(tone_scale),
        "warnings": list(geom["warnings"]) + gain_warnings,
        "preview_img": prev_img,
        "any_raw": bool(geom.get("any_raw", False)),
    }
    return plan


def _largest_rectangle(mask):
    """二值 mask 最大内接轴对齐矩形 (x,y,w,h)；复用 perspective_fix 的实现。"""
    from perspective_fix import _largest_rectangle as _lr
    return _lr(mask)


def _crop_rect(union_mask, auto_crop, margin=0.01):
    """返回预览渲染像素坐标的裁切矩形 (x,y,w,h)。"""
    h, w = union_mask.shape[:2]
    if not auto_crop:
        return (0, 0, int(w), int(h))
    m = union_mask
    scale = 1.0
    if max(w, h) > 700:
        scale = 700.0 / float(max(w, h))
        nw, nh = max(8, int(round(w * scale))), max(8, int(round(h * scale)))
        if _CV2:
            small = cv2.resize(union_mask.astype(np.uint8), (nw, nh),
                               interpolation=cv2.INTER_NEAREST) > 0
        else:
            small = union_mask[::max(1, int(round(1 / scale))),
                               ::max(1, int(round(1 / scale)))]
        rect = _largest_rectangle(small)
        if rect is None:
            return None
        sx, sy, sw, sh = rect
        inv = 1.0 / scale
        x = int(round(sx * inv))
        y = int(round(sy * inv))
        rw = int(round(sw * inv))
        rh = int(round(sh * inv))
    else:
        rect = _largest_rectangle(union_mask)
        if rect is None:
            return None
        x, y, rw, rh = [int(v) for v in rect]
    x = max(0, min(w - 1, x))
    y = max(0, min(h - 1, y))
    rw = max(1, min(w - x, rw))
    rh = max(1, min(h - y, rh))
    mx = int(round(rw * margin))
    my = int(round(rh * margin))
    if rw - 2 * mx >= 2 and rh - 2 * my >= 2:
        x += mx
        y += my
        rw -= 2 * mx
        rh -= 2 * my
    return (x, y, rw, rh)


# ── 全分辨率渲染 ────────────────────────────────────────────────────────

class _FrameCache:
    def __init__(self, budget):
        self.budget = int(budget)
        self.od = OrderedDict()
        self.bytes = 0

    def get(self, path, cancel_check=None):
        if path in self.od:
            self.od.move_to_end(path)
            return self.od[path]
        arr, meta = raw_develop.load_linear(path, cancel_check=cancel_check)
        if arr is None:
            if meta == "cancelled":
                raise PanoramaError("已取消", "cancelled")
            raise PanoramaError(
                f"无法读取 {os.path.basename(path)}: {meta}", "decode_failed")
        nbytes = int(arr.nbytes)
        if nbytes <= self.budget:
            while self.od and self.bytes + nbytes > self.budget:
                _k, v = self.od.popitem(last=False)
                self.bytes -= int(v.nbytes)
            self.od[path] = arr
            self.bytes += nbytes
        return arr


def _upright_exif(exif_bytes, orientation):
    if not exif_bytes:
        return b""
    if int(orientation or 1) == 1:
        return exif_bytes
    try:
        import piexif
        d = piexif.load(exif_bytes)
        d.setdefault("0th", {})[274] = 1
        return piexif.dump(d)
    except Exception:
        return b""


def _unique_base(dest_dir, stem, suffix="_pano"):
    n = 0
    while True:
        base = f"{stem}{suffix}" if n == 0 else f"{stem}{suffix}_{n}"
        exts = (".tif", ".jpg", ".pano.json")
        if not any(os.path.exists(os.path.join(dest_dir, base + ext)) for ext in exts):
            return base
        n += 1


def _save_outputs(paths, dest_dir, out16, geom, plan, metas, full_canvas,
                  crop_full, overlap_min):
    os.makedirs(dest_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(paths[0]))[0]
    base = _unique_base(dest_dir, stem, "_pano")
    tif_path = os.path.join(dest_dir, base + ".tif")
    jpg_path = os.path.join(dest_dir, base + ".jpg")
    recipe_path = os.path.join(dest_dir, base + ".pano.json")
    written = []
    try:
        import tifffile
        tifffile.imwrite(tif_path, out16, photometric="rgb")
        written.append(tif_path)
        # JPEG 预览：长边 ≤2048，16-bit sRGB → 8-bit
        oh, ow = out16.shape[:2]
        arr8 = np.rint(out16.astype(np.float32) / 257.0).astype(np.uint8)
        max_side = 2048
        if max(oh, ow) > max_side:
            s = max_side / float(max(oh, ow))
            nw, nh = max(1, int(round(ow * s))), max(1, int(round(oh * s)))
            if _CV2:
                arr8 = cv2.resize(arr8, (nw, nh), interpolation=cv2.INTER_AREA)
            else:
                arr8 = np.asarray(Image.fromarray(arr8).resize((nw, nh), Image.LANCZOS))
        img = Image.fromarray(arr8, "RGB")
        kw = {"quality": 92, "optimize": True}
        exif_bytes = b""
        if metas:
            exif_bytes = _upright_exif(metas[0].get("exif_bytes") or b"",
                                       metas[0].get("orientation", 1))
        if exif_bytes:
            kw["exif"] = exif_bytes
        img.save(jpg_path, "JPEG", **kw)
        written.append(jpg_path)
        recipe = {
            "version": 1,
            "projection": geom["mode"],
            "focal_mm": round(float(geom["focal_mm"]), 2),
            "focal_src": geom["focal_src"],
            "count": len(paths),
            "width": int(ow), "height": int(oh),
            "full_canvas": {"width": int(full_canvas[0]), "height": int(full_canvas[1])},
            "crop": {"x": int(crop_full[0]), "y": int(crop_full[1]),
                     "width": int(crop_full[2]), "height": int(crop_full[3])},
            "reference_index": int(geom["ref"]),
            "overlap_min": round(float(overlap_min), 4),
            "gains": [round(float(g), 4) for g in plan["gains"]],
            "warnings": plan.get("warnings", []),
            "sources": [os.path.basename(p) for p in paths],
            "created_at": int(time.time()),
        }
        with open(recipe_path, "w", encoding="utf-8") as f:
            json.dump(recipe, f, ensure_ascii=False, indent=2)
        written.append(recipe_path)
    except Exception as e:
        for w in written:
            try:
                os.remove(w)
            except OSError:
                pass
        raise PanoramaError(f"写入全景输出失败: {e}", "write_failed")
    return tif_path, jpg_path, recipe_path


def _render_full(paths, geom, plan, full_dims, cancel_check=None, progress_cb=None):
    n = len(paths)
    ref_idx = geom["ref"]
    cw, ch = geom["canvas"]["w"], geom["canvas"]["h"]
    ref_prev_w = geom["frames"][ref_idx]["w"]
    ref_full_w, ref_full_h = full_dims[ref_idx]
    q = float(ref_full_w) / float(max(1, ref_prev_w))
    ps = float(plan["ps"])
    # 预览裁切矩形（预览渲染像素）→ 全分辨率画布坐标
    cx, cy, crw, crh = plan["crop_rect"]
    full_canvas = (max(1, int(round(cw * q))), max(1, int(round(ch * q))))
    fx0 = int(round(cx / ps * q))
    fy0 = int(round(cy / ps * q))
    fw = int(round(crw / ps * q))
    fh = int(round(crh / ps * q))
    fx0 = max(0, min(full_canvas[0] - 1, fx0))
    fy0 = max(0, min(full_canvas[1] - 1, fy0))
    fw = max(1, min(full_canvas[0] - fx0, fw))
    fh = max(1, min(full_canvas[1] - fy0, fh))
    if fw * fh > _MAX_OUTPUT_PIXELS:
        raise PanoramaError(
            f"拼接失败：输出尺寸过大（{fw}×{fh}，约 {fw * fh / 1e6:.0f}MP），"
            "请减少照片数量或关闭自动裁边以外的选项", "too_large")
    out16 = np.empty((fh, fw, 3), dtype=np.uint16)
    cache = _FrameCache(_MEMORY_BUDGET)
    n_bands = (fh + _TILE_ROWS - 1) // _TILE_ROWS
    us_full = (fx0 + np.arange(fw, dtype=np.float32)) / np.float32(q)  # 预览画布坐标
    U = us_full[None, :]
    for bi, y0 in enumerate(range(0, fh, _TILE_ROWS)):
        _check_cancel(cancel_check)
        y1 = min(fh, y0 + _TILE_ROWS)
        rows = y1 - y0
        vs_full = (fy0 + np.arange(y0, y1, dtype=np.float32)) / np.float32(q)
        V = vs_full[:, None]
        acc = np.zeros((rows, fw, 3), np.float32)
        wsum = np.zeros((rows, fw), np.float32)
        up_map = np.broadcast_to((U * np.float32(ps)),
                                 (rows, fw)).astype(np.float32)
        vp_map = np.broadcast_to((V * np.float32(ps)),
                                 (rows, fw)).astype(np.float32)
        for i in range(n):
            _check_cancel(cancel_check)
            fr = geom["frames"][i]
            fw_i, fh_i = full_dims[i]
            p_i = float(fr["w"]) / float(max(1, fw_i))
            sx, sy = _frame_map_canvas(geom, i, U, V)
            sx = np.broadcast_to(sx, (rows, fw)).astype(np.float32)
            sy = np.broadcast_to(sy, (rows, fw)).astype(np.float32)
            fx = sx / np.float32(p_i)
            fy = sy / np.float32(p_i)
            ok = (np.isfinite(fx) & np.isfinite(fy)
                  & (fx >= 0.5) & (fx <= fw_i - 1.5)
                  & (fy >= 0.5) & (fy <= fh_i - 1.5))
            if not bool(ok.any()):
                continue
            wgt_map = plan["weights"][i]
            if _CV2:
                wgt = cv2.remap(wgt_map, up_map, vp_map, cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            else:
                wgt = np.zeros((rows, fw), np.float32)
            wgt = np.asarray(wgt, np.float32) * ok
            if float(wgt.max()) <= 1e-6:
                continue
            frame16 = cache.get(paths[i], cancel_check=cancel_check)
            h_act, w_act = int(frame16.shape[0]), int(frame16.shape[1])
            if w_act != fw_i or h_act != fh_i:
                # 实际全尺寸与探测略有差异（RAW half_size 边界），按实际尺寸重算映射
                fx = fx * (float(fw_i) / float(w_act))
                fy = fy * (float(fh_i) / float(h_act))
            mapx = np.where(ok, fx, 0.0).astype(np.float32)
            mapy = np.where(ok, fy, 0.0).astype(np.float32)
            if _CV2:
                band16 = cv2.remap(frame16, mapx, mapy, cv2.INTER_LINEAR,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            else:
                band16 = np.zeros((rows, fw, 3), np.uint16)
            band = band16.astype(np.float32) / 65535.0
            band *= (np.float32(plan["gains"][i]) * wgt)[..., None]
            acc += band
            wsum += wgt
        blend = acc / np.maximum(wsum, 1e-6)[..., None]
        blend[wsum <= 1e-6] = 0.0
        enc = _tone_map(blend, plan["tone_scale"], soft=bool(plan.get("any_raw", False)))
        out16[y0:y1] = np.rint(np.clip(enc, 0.0, 1.0) * 65535.0).astype(np.uint16)
        _prog(progress_cb, "blend", bi + 1, n_bands, f"{y0}-{y1}")
    crop_full = (fx0, fy0, fw, fh)
    return out16, full_canvas, crop_full


# ── 核心流程 ────────────────────────────────────────────────────────────

def _validate_paths(paths, min_count=_PANO_MIN, max_count=_PANO_MAX):
    if not isinstance(paths, list):
        raise PanoramaError("缺少照片列表", "need_two")
    clean = [p for p in paths if isinstance(p, str) and p.strip()]
    if len(clean) < min_count:
        raise PanoramaError(f"全景至少需要 {min_count} 张照片", "need_two")
    if len(clean) > max_count:
        raise PanoramaError(
            f"全景最多支持 {max_count} 张照片（当前 {len(clean)} 张）", "too_many")
    for p in clean:
        if not os.path.isfile(p):
            raise PanoramaError(f"文件不存在: {p}", "decode_failed")
    return clean


def _prepare_plan(paths, projection, auto_crop, exposure_match, cancel_check=None,
                  progress_cb=None):
    metas = [_read_meta(p) for p in paths]
    previews = []
    n = len(paths)
    for i, p in enumerate(paths):
        _check_cancel(cancel_check)
        lin, fw, fh = _load_preview_linear(p, _PREVIEW_INPUT_MAX, cancel_check)
        previews.append({
            "path": p, "lin": lin, "w": int(lin.shape[1]), "h": int(lin.shape[0]),
            "full_w": fw, "full_h": fh,
        })
        _prog(progress_cb, "decode", i + 1, n, os.path.basename(p))
    _check_cancel(cancel_check)
    geom = _estimate_geometry(previews, metas, projection, cancel_check, progress_cb)
    geom["any_raw"] = any(m.get("raw") for m in metas)
    plan = _preview_render(geom, previews, exposure_match, cancel_check, progress_cb)
    # auto_crop=false 时最终输出/预览用全画布
    if not auto_crop:
        h, w = plan["out_h"], plan["out_w"]
        plan["crop_rect"] = (0, 0, int(w), int(h))
        plan["display_rect"] = (0, 0, int(w), int(h))
    return {
        "metas": metas, "previews": previews, "geom": geom, "plan": plan,
        "full_w": [int(p["full_w"]) for p in previews],
        "full_h": [int(p["full_h"]) for p in previews],
    }


def preview_panorama(paths, projection="auto", auto_crop=True, exposure_match=True,
                     task_id="", progress_cb=None):
    """低分辨率预览；不写文件。"""
    paths = _validate_paths(paths)
    if not _CV2:
        raise PanoramaError("全景拼接需要 opencv（当前环境缺失）", "no_opencv")
    projection = _normalize_projection(projection)
    cancel = (lambda: task_cancel.is_cancelled(task_id)) if task_id else None
    try:
        state = _prepare_plan(paths, projection, auto_crop, exposure_match,
                              cancel_check=cancel, progress_cb=progress_cb)
        geom, plan = state["geom"], state["plan"]
        _check_cancel(cancel)
        if auto_crop:
            img8 = plan["preview_img"]
            rect = plan["display_rect"]
        else:
            # 以全画布重新渲染预览
            img8, rect = _render_preview_full_canvas(state, cancel, progress_cb)
        buf = io.BytesIO()
        Image.fromarray(img8, "RGB").save(buf, "JPEG", quality=90, optimize=True)
        data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        # 预计全尺寸
        ref_idx = geom["ref"]
        q = float(state["full_w"][ref_idx]) / float(max(1, geom["frames"][ref_idx]["w"]))
        ps = float(plan["ps"])
        cx, cy, crw, crh = (plan["crop_rect"] if auto_crop else (0, 0, plan["out_w"], plan["out_h"]))
        est_w = max(1, int(round(crw / ps * q)))
        est_h = max(1, int(round(crh / ps * q)))
        _prog(progress_cb, "encode", 1, 1, "preview")
        return {
            "ok": True,
            "preview": data_url,
            "width": int(img8.shape[1]),
            "height": int(img8.shape[0]),
            "full_width": est_w,
            "full_height": est_h,
            "est": {"width": est_w, "height": est_h},
            "projection_used": geom["mode"],
            "focal_mm": round(float(geom["focal_mm"]), 1),
            "focal_src": geom["focal_src"],
            "overlap_min": round(float(geom["overlap_min"]), 3),
            "count": len(paths),
            "warnings": plan["warnings"],
        }
    finally:
        pass


def _render_preview_full_canvas(state, cancel, progress_cb):
    """auto_crop=false 时重渲染全画布预览（不裁边）。"""
    geom = state["geom"]
    previews = state["previews"]
    plan = state["plan"]
    # 复用 _preview_render 但跳过裁边：重新调用会重算；用内部逻辑直接渲染
    # 为简化：调用 _preview_render 后使用 blend? 未返回 blend；这里按 crop_rect 之外再取全画布
    # 通过临时把 union 全裁边：直接重算一次（尺寸受限）
    n = len(previews)
    cw, ch = geom["canvas"]["w"], geom["canvas"]["h"]
    ps = plan["ps"]
    out_w, out_h = plan["out_w"], plan["out_h"]
    us = np.arange(out_w, dtype=np.float32) / np.float32(ps)
    vs = np.arange(out_h, dtype=np.float32) / np.float32(ps)
    U = us[None, :]
    V = vs[:, None]
    acc = np.zeros((out_h, out_w, 3), np.float32)
    wsum = np.zeros((out_h, out_w), np.float32)
    for i in range(n):
        _check_cancel(cancel)
        fr = geom["frames"][i]
        w, h = fr["w"], fr["h"]
        sx, sy = _frame_map_canvas(geom, i, U, V)
        sx = np.broadcast_to(sx, (out_h, out_w))
        sy = np.broadcast_to(sy, (out_h, out_w))
        ok = (np.isfinite(sx) & np.isfinite(sy)
              & (sx >= 0.5) & (sx <= w - 1.5) & (sy >= 0.5) & (sy <= h - 1.5))
        mx = np.where(ok, sx, 0.0).astype(np.float32)
        my = np.where(ok, sy, 0.0).astype(np.float32)
        wp = cv2.remap(previews[i]["lin"], mx, my, cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        wp = wp.astype(np.float32) * ok[..., None]
        wgt = cv2.distanceTransform(ok.astype(np.uint8), cv2.DIST_L2, 3).astype(np.float32)
        wv = wgt * np.float32(plan["gains"][i])
        acc += wp * wv[..., None]
        wsum += wgt
    blend = acc / np.maximum(wsum, 1e-6)[..., None]
    blend[wsum <= 1e-6] = 0.0
    enc = _tone_map(blend, plan["tone_scale"], soft=bool(plan.get("any_raw", False)))
    img8 = np.rint(np.clip(enc, 0.0, 1.0) * 255.0).astype(np.uint8)
    return img8, (0, 0, out_w, out_h)


def merge_panorama(paths, dest_dir=None, projection="auto", auto_crop=True,
                   exposure_match=True, task_id="", progress_cb=None):
    """全分辨率全景合成，返回结果 dict；失败抛 PanoramaError。"""
    paths = _validate_paths(paths)
    if not _CV2:
        raise PanoramaError("全景拼接需要 opencv（当前环境缺失）", "no_opencv")
    projection = _normalize_projection(projection)
    dest_dir = str(dest_dir or "").strip() or os.path.dirname(os.path.abspath(paths[0]))
    cancel = (lambda: task_cancel.is_cancelled(task_id)) if task_id else None
    try:
        state = _prepare_plan(paths, projection, auto_crop, exposure_match,
                              cancel_check=cancel, progress_cb=progress_cb)
        geom, plan, metas = state["geom"], state["plan"], state["metas"]
        _check_cancel(cancel)
        # 实际全尺寸
        full_dims = []
        for i, p in enumerate(paths):
            fd = _full_dims(p)
            if fd is None:
                fd = (state["full_w"][i], state["full_h"][i])
            full_dims.append((int(fd[0]), int(fd[1])))
        out16, full_canvas, crop_full = _render_full(
            paths, geom, plan, full_dims, cancel_check=cancel, progress_cb=progress_cb)
        _check_cancel(cancel)
        _prog(progress_cb, "encode", 1, 1, "write")
        tif_path, jpg_path, recipe_path = _save_outputs(
            paths, dest_dir, out16, geom, plan, metas, full_canvas, crop_full,
            geom["overlap_min"])
        return {
            "ok": True,
            "path": jpg_path,
            "tiff_path": tif_path,
            "recipe_path": recipe_path,
            "width": int(out16.shape[1]),
            "height": int(out16.shape[0]),
            "count": len(paths),
            "projection_used": geom["mode"],
            "focal_mm": round(float(geom["focal_mm"]), 1),
            "focal_src": geom["focal_src"],
            "overlap_min": round(float(geom["overlap_min"]), 3),
            "crop": {"x": int(crop_full[0]), "y": int(crop_full[1]),
                     "width": int(crop_full[2]), "height": int(crop_full[3])},
            "warnings": plan["warnings"],
            "bit_depth": 16,
            "mode": geom["mode"],
        }
    finally:
        pass


def merge_panorama_batch(groups, dest_dir="", projection="auto", auto_crop=True,
                         exposure_match=True, task_id="", progress_cb=None):
    """按组批量合成；失败组不影响其它组。"""
    groups = groups or []
    total = len(groups)
    results, failed = [], []
    cancelled = False

    def _cancelled():
        return bool(task_id and task_cancel.is_cancelled(task_id))

    for gi, g in enumerate(groups):
        if _cancelled():
            cancelled = True
            break
        _prog(progress_cb, "group", gi, total, f"{gi + 1}/{total}")
        gpaths = g.get("paths") if isinstance(g, dict) else g
        gproj = (g.get("projection") if isinstance(g, dict) else None) or projection
        gcrop = g.get("auto_crop") if isinstance(g, dict) and g.get("auto_crop") is not None \
            else auto_crop
        gexp = g.get("exposure_match") if isinstance(g, dict) and \
            g.get("exposure_match") is not None else exposure_match
        dd = dest_dir or (os.path.dirname(gpaths[0]) if isinstance(gpaths, list) and gpaths else "")
        try:
            res = merge_panorama(
                gpaths, dest_dir=dd, projection=gproj, auto_crop=gcrop,
                exposure_match=gexp, task_id=task_id,
                progress_cb=progress_cb)
            res["group_index"] = gi + 1
            results.append(res)
        except PanoramaError as e:
            failed.append({"group_index": gi + 1, "paths": gpaths,
                           "error": str(e), "code": e.code})
            send_log(f"pano batch group {gi + 1} failed: {e}", "warn")
        except Exception as e:
            failed.append({"group_index": gi + 1, "paths": gpaths,
                           "error": str(e), "code": "stitch_failed"})
            send_log(f"pano batch group {gi + 1} failed: {e}", "warn")
    if task_id:
        task_cancel.clear(task_id)
    _prog(progress_cb, "done", len(results), total, "done")
    return {
        "ok": True, "cancelled": cancelled, "processed": len(results),
        "failed": len(failed), "results": results,
        "failed_groups": failed[:20], "total_groups": total,
    }


# ── 自动分组 ────────────────────────────────────────────────────────────

def detect_panorama_groups(paths, time_window=30.0, min_overlap=0.12,
                           max_group=20):
    """按拍摄时间/相机/焦距 + 邻接重叠度识别全景组。只读。"""
    if not isinstance(paths, list) or not paths:
        raise PanoramaError("缺少 paths", "bad_params")
    clean = []
    seen = set()
    for p in paths:
        if not isinstance(p, str) or not p:
            continue
        k = os.path.normcase(os.path.abspath(p))
        if k in seen:
            continue
        seen.add(k)
        if os.path.isfile(p):
            clean.append(p)
    if not clean:
        raise PanoramaError("没有有效照片", "bad_params")
    if not _CV2:
        raise PanoramaError("全景拼接需要 opencv（当前环境缺失）", "no_opencv")

    metas = [_read_meta(p) for p in clean]
    for m in metas:
        m["_sort_t"] = m["time"] if m["time"] is not None else float("inf")
    metas.sort(key=lambda m: (m["_sort_t"], os.path.basename(m["path"]).lower()))

    def _cam(m):
        return (m.get("camera") or "").strip().lower()

    def _focal(m):
        v = m.get("focal35") or None
        return float(v) if v else None

    # 按时间/相机/焦距切成候选连续段
    runs = []
    cur = []
    for m in metas:
        if not cur:
            cur = [m]
            continue
        prev = cur[-1]
        break_run = False
        if prev["time"] is not None and m["time"] is not None:
            if abs(float(m["time"]) - float(prev["time"])) > float(time_window):
                break_run = True
        if _cam(prev) and _cam(m) and _cam(prev) != _cam(m):
            break_run = True
        fp, fm = _focal(prev), _focal(m)
        if fp and fm and abs(fp - fm) / max(fp, fm) > 0.05:
            break_run = True
        if break_run:
            runs.append(cur)
            cur = [m]
        else:
            cur.append(m)
    if cur:
        runs.append(cur)

    kind = _detector_kind()
    preview_cache = {}
    feat_cache = {}

    def _get_preview(p):
        if p in preview_cache:
            return preview_cache[p]
        try:
            lin, fw, fh = _load_preview_linear(p, _PREVIEW_INPUT_MAX, None)
        except Exception:
            preview_cache[p] = None
            return None
        # 小图用于匹配
        lin_s = _downscale_linear(lin, _GROUP_PREVIEW_MAX)
        preview_cache[p] = {"lin": lin_s, "w": int(lin_s.shape[1]),
                            "h": int(lin_s.shape[0])}
        return preview_cache[p]

    def _get_feat(p):
        if p in feat_cache:
            return feat_cache[p]
        pv = _get_preview(p)
        if pv is None:
            feat_cache[p] = None
            return None
        feat_cache[p] = _detect_features(_to_gray_u8(pv["lin"]), kind, nfeatures=2500)
        return feat_cache[p]

    groups = []
    for run in runs:
        if len(run) < 2:
            continue
        chain = []
        chain_overlaps = []
        for idx in range(1, len(run)):
            a, b = run[idx - 1], run[idx]
            pa, pb = _get_preview(a["path"]), _get_preview(b["path"])
            fa, fb = _get_feat(a["path"]), _get_feat(b["path"])
            res = None
            if pa and pb and fa and fb:
                res = _pair_homography(fa, fb, (pa["w"], pa["h"]), (pb["w"], pb["h"]),
                                       min_inliers=20, min_overlap=float(min_overlap))
            if res is not None and float(res["overlap"]) >= float(min_overlap):
                if not chain:
                    chain = [a]
                    chain_overlaps = []
                chain.append(b)
                chain_overlaps.append(float(res["overlap"]))
                if len(chain) >= int(max_group):
                    groups.append((chain, chain_overlaps))
                    chain = []
                    chain_overlaps = []
                    # 下一组从 b 重新起链：跳过 idx+1 中 a 已是 b 的重复衔接
                    # 把 b 预置进新链，保证下一张能与 b 配对
                    chain = [b]
            else:
                if len(chain) >= 2:
                    groups.append((chain, chain_overlaps))
                chain = [b]
                chain_overlaps = []
        if len(chain) >= 2:
            groups.append((chain, chain_overlaps))

    out_groups = []
    for gi, (chain, overlaps) in enumerate(groups):
        focal_vals = [x for x in (_focal(m) for m in chain) if x]
        times = [m["time"] for m in chain if m["time"] is not None]
        out_groups.append({
            "id": gi + 1,
            "paths": [m["path"] for m in chain],
            "count": len(chain),
            "start_time": float(times[0]) if times else None,
            "time_span": round(float(max(times) - min(times)), 2)
            if len(times) >= 2 else 0.0,
            "focal_mm": round(float(np.median(focal_vals)), 1) if focal_vals else None,
            "camera": next((m["camera"] for m in chain if m.get("camera")), None),
            "overlap_min": round(float(min(overlaps)), 3) if overlaps else None,
        })
    photos = [{
        "path": m["path"], "time": m["time"], "time_src": m.get("time_src"),
        "focal_mm": m.get("focal35") or m.get("focal_mm"),
        "camera": m.get("camera"),
    } for m in metas]
    return {"ok": True, "photos": photos, "groups": out_groups,
            "warnings": [] if out_groups else
            ["没有识别到全景组（需要 2 张以上时间相近、画面有 15% 以上重叠的照片）"]}


# ── IPC handlers ────────────────────────────────────────────────────────

def _wrap(fn):
    try:
        return fn()
    except PanoramaError as e:
        out = {"error": str(e), "code": e.code}
        if e.code == "cancelled":
            out["cancelled"] = True
        return out
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "已取消", "code": "cancelled", "cancelled": True}
        return {"error": f"拼接失败：{e}", "code": "stitch_failed"}
    except Exception as e:
        import traceback
        send_log(f"panorama failed: {e}\n{traceback.format_exc()}", "error")
        return {"error": f"拼接失败：{e}", "code": "stitch_failed"}


@command("detect_panorama_groups", "editor",
         "[合成] 自动识别全景组：按拍摄时间、同相机、焦距与邻接画面重叠度把"
         "2 张以上可拼接照片分组并排序。只读。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "time_window": {"type": "number", "description": "相邻照片最大间隔秒数，默认 30"},
             "min_overlap": {"type": "number", "description": "最小重叠比例 0-1，默认 0.12"},
             "max_group": {"type": "integer", "description": "每组最多张数，默认 20"}},
          "required": ["paths"], "additionalProperties": False},
         agent_tool=True)
def handle_detect_panorama_groups(params):
    paths = params.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return {"error": "缺少 paths", "code": "bad_params"}
    return _wrap(lambda: detect_panorama_groups(
        paths,
        time_window=float(params.get("time_window", 30.0) or 30.0),
        min_overlap=float(params.get("min_overlap", 0.12) or 0.12),
        max_group=int(params.get("max_group", 20) or 20),
    ))


@command("merge_panorama_preview", "editor",
         "[合成] 全景拼接低分辨率预览（不写文件）：自动配准/投影/曝光匹配/自动裁边，"
         "返回 JPEG data URL、采用的投影、焦距来源、重叠率与预计输出尺寸。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                       "description": "2-30 张有重叠的照片（支持 RAW）"},
             "projection": {"type": "string",
                            "description": "auto/cylindrical/spherical/perspective（默认 auto）"},
             "auto_crop": {"type": "boolean", "description": "自动裁边，默认 true"},
             "exposure_match": {"type": "boolean", "description": "曝光匹配，默认 true"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False})
def handle_merge_panorama_preview(params):
    paths = params.get("paths") or []
    task_id = str(params.get("task_id") or "")
    try:
        return _wrap(lambda: preview_panorama(
            paths,
            projection=params.get("projection", "auto"),
            auto_crop=bool(params.get("auto_crop", True)),
            exposure_match=bool(params.get("exposure_match", True)),
            task_id=task_id,
            progress_cb=_progress_adapter(task_id),
        ))
    finally:
        if task_id:
            task_cancel.clear(task_id)


@command("merge_panorama", "editor",
         "[合成] 全景拼接：自动配准 + 投影（自动/圆柱/球面/平面）+ 曝光匹配 + 接缝融合 + "
         "自动裁边；RAW 16-bit 线性输入，输出 <stem>_pano.tif（16-bit）+ .jpg 预览 + "
         ".pano.json 配方，绝不覆盖已有文件。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                       "description": "2-30 张有重叠的照片（按拍摄顺序，支持 RAW）"},
             "dest_dir": {"type": "string", "description": "输出目录，默认首图所在目录"},
             "projection": {"type": "string",
                            "description": "auto/cylindrical/spherical/perspective（默认 auto）"},
             "auto_crop": {"type": "boolean", "description": "自动裁边，默认 true"},
             "exposure_match": {"type": "boolean", "description": "曝光匹配，默认 true"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False},
         destructive=True, agent_tool=True)
def handle_merge_panorama(params):
    paths = params.get("paths") or []
    dest_dir = str(params.get("dest_dir") or "").strip() or None
    task_id = str(params.get("task_id") or "")
    try:
        return _wrap(lambda: merge_panorama(
            paths, dest_dir=dest_dir,
            projection=params.get("projection", "auto"),
            auto_crop=bool(params.get("auto_crop", True)),
            exposure_match=bool(params.get("exposure_match", True)),
            task_id=task_id,
            progress_cb=_progress_adapter(task_id),
        ))
    finally:
        if task_id:
            task_cancel.clear(task_id)


@command("merge_panorama_batch", "editor",
         "[合成] 批量全景：对多组重叠照片逐组合成（带进度/取消）。",
         params_schema={"type": "object", "properties": {
             "groups": {"type": "array", "items": {"type": "object"},
                        "description": "[{paths:[...], projection?, auto_crop?, exposure_match?}]"},
             "paths": {"type": "array", "items": {"type": "string"},
                       "description": "给了 groups 则忽略；否则先自动识别全景组"},
             "dest_dir": {"type": "string", "description": "输出目录，默认各首图目录"},
             "projection": {"type": "string"},
             "auto_crop": {"type": "boolean"},
             "exposure_match": {"type": "boolean"},
             "time_window": {"type": "number"},
             "min_overlap": {"type": "number"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": [], "additionalProperties": False},
         destructive=True)
def handle_merge_panorama_batch(params):
    task_id = str(params.get("task_id") or "")
    dest_dir = str(params.get("dest_dir") or "").strip()
    projection = _normalize_projection(params.get("projection", "auto"))
    auto_crop = bool(params.get("auto_crop", True))
    exposure_match = bool(params.get("exposure_match", True))

    def _run():
        groups_raw = params.get("groups")
        if groups_raw is None:
            paths = params.get("paths") or []
            if not isinstance(paths, list) or not paths:
                raise PanoramaError("缺少 paths 或 groups", "bad_params")
            det = detect_panorama_groups(
                paths,
                time_window=float(params.get("time_window", 30.0) or 30.0),
                min_overlap=float(params.get("min_overlap", 0.12) or 0.12))
            if not det["groups"]:
                raise PanoramaError(
                    "没有识别到全景组（需要 2 张以上时间相近、画面有重叠的照片）",
                    "low_overlap")
            groups = [g["paths"] for g in det["groups"]]
        else:
            if not isinstance(groups_raw, list):
                raise PanoramaError("groups 必须是数组", "bad_params")
            groups = []
            for g in groups_raw:
                ps = g.get("paths") if isinstance(g, dict) else g
                if isinstance(ps, list) and ps:
                    groups.append(g if isinstance(g, dict) else {"paths": ps})
            if not groups:
                raise PanoramaError("没有可合成的分组", "bad_params")
        return merge_panorama_batch(
            groups, dest_dir=dest_dir, projection=projection,
            auto_crop=auto_crop, exposure_match=exposure_match,
            task_id=task_id, progress_cb=_progress_adapter(task_id))

    return _wrap(_run)


def register_handlers():
    command_registry.register_all()
    send_log("panorama_merge module loaded (IPC via command_registry)", "info")
