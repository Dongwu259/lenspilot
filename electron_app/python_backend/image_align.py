"""image_align.py — 多张照片自动对齐（0.12.0，HDR / RAW 堆栈共享）

手持包围曝光与 RAW 堆栈都需要先把各帧对齐到参考帧。本模块只做“几何对齐”：
  1. 灰度 + CLAHE 后用 AKAZE（失败回退 ORB）提特征，BF + ratio test 匹配；
  2. RANSAC 估计相似变换（位移+旋转+缩放）；内点足够且误差明显更优时升级单应；
  3. 特征不足/匹配失败回退相位相关（平移），仍失败则返回单位矩阵并带警告；
  4. 提供整图/ROI 透视 warp 与有效区 mask 工具，供全分辨率合成按块调用。

矩阵约定：3×3 单应 H 把源图坐标映射到参考图坐标（src → ref），
与 OpenCV warpPerspective 的前向变换一致。预览分辨率上估出的 H 可用
rescale_homography() 换算到全分辨率。
"""

import math

import numpy as np

try:
    import cv2
    _CV2 = True
except Exception:  # pragma: no cover - 缺 opencv 的降级路径
    cv2 = None
    _CV2 = False


def available():
    return _CV2


def _identity():
    return np.eye(3, dtype=np.float64)


def _as_gray_u8(img):
    """2D/3D（uint8/uint16/float 0..1 或 0..255）→ uint8 灰度。"""
    arr = np.asarray(img)
    if arr.ndim == 3:
        if arr.shape[2] >= 3:
            arr = cv2.cvtColor(arr[..., :3].astype(np.float32) if arr.dtype != np.uint8
                               else arr[..., :3], cv2.COLOR_RGB2GRAY)
        else:
            arr = arr[..., 0]
    arr = np.asarray(arr)
    if arr.dtype == np.uint16:
        arr = np.clip(arr.astype(np.float32) / 257.0, 0, 255).astype(np.uint8)
    elif arr.dtype != np.uint8:
        f = arr.astype(np.float32)
        if f.size and float(np.nanmax(f)) <= 1.5:
            f = f * 255.0
        arr = np.clip(f, 0, 255).astype(np.uint8)
    return arr


def _clahe(gray):
    try:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        return clahe.apply(gray)
    except Exception:
        return gray


def _detect_and_match(ref_gray, src_gray, detector="akaze"):
    """返回 (src_pts Nx2 float32, ref_pts Nx2 float32)。"""
    if detector == "akaze":
        det = cv2.AKAZE_create()
    else:
        det = cv2.ORB_create(nfeatures=4000, scaleFactor=1.2, nlevels=8,
                             fastThreshold=10)
    kp1, d1 = det.detectAndCompute(ref_gray, None)
    kp2, d2 = det.detectAndCompute(src_gray, None)
    if d1 is None or d2 is None or len(kp1) < 8 or len(kp2) < 8:
        return None, None
    try:
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        raw = matcher.knnMatch(d2, d1, k=2)  # src → ref
    except Exception:
        return None, None
    good = []
    for pair in raw:
        if len(pair) < 2:
            continue
        m, n = pair
        if m.distance < 0.78 * n.distance:
            good.append(m)
    if len(good) < 8:
        return None, None
    src_pts = np.float32([kp2[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    ref_pts = np.float32([kp1[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    return src_pts, ref_pts


def _mean_reproj(src_pts, ref_pts, mask, H):
    if H is None or mask is None:
        return float("inf")
    idx = mask.reshape(-1).astype(bool)
    if not idx.any():
        return float("inf")
    p = cv2.perspectiveTransform(src_pts.astype(np.float64).reshape(-1, 1, 2), np.asarray(H, dtype=np.float64)).reshape(-1, 2)
    d = np.linalg.norm(p[idx] - ref_pts.reshape(-1, 2)[idx], axis=1)
    return float(np.mean(d)) if d.size else float("inf")


def _similarity_from_affine(M):
    H = np.eye(3, dtype=np.float64)
    H[:2, :3] = M
    return H


def _corner_shift(H1, H2, w, h):
    pts = np.float64([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    a = cv2.perspectiveTransform(pts, np.asarray(H1, dtype=np.float64)).reshape(-1, 2)
    b = cv2.perspectiveTransform(pts, np.asarray(H2, dtype=np.float64)).reshape(-1, 2)
    return float(np.max(np.linalg.norm(a - b, axis=1)))


def _sane_homography(H, w, h, max_rot_deg=20.0, max_scale=1.35):
    """拒绝离谱变换（错配/重复纹理导致的镜像或大角度扭曲）。"""
    if H is None or not np.all(np.isfinite(H)):
        return False
    det = float(np.linalg.det(H[:2, :2]))
    if det <= 0:
        return False
    scale = math.sqrt(abs(det))
    if not (1.0 / max_scale <= scale <= max_scale):
        return False
    ang = math.degrees(math.atan2(H[1, 0], H[0, 0]))
    if abs(ang) > max_rot_deg:
        return False
    # 角点映射不能跑飞
    pts = np.float64([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    out = cv2.perspectiveTransform(pts, np.asarray(H, dtype=np.float64)).reshape(-1, 2)
    if not np.all(np.isfinite(out)):
        return False
    if np.max(np.abs(out - pts.reshape(-1, 2))) > max(w, h) * 0.45:
        return False
    return True


def _phase_correlation(ref_gray, src_gray):
    """平移兜底：返回把 src 对齐到 ref 的单应（src → ref）。"""
    try:
        h, w = ref_gray.shape[:2]
        a = ref_gray.astype(np.float32)
        b = src_gray.astype(np.float32)
        # Hanning 窗抑制边缘 FFT 泄漏
        win = cv2.createHanningWindow((w, h), cv2.CV_32F)
        (dx, dy), response = cv2.phaseCorrelate(a, b, win)
        if not np.all(np.isfinite([dx, dy])) or response < 0.05:
            return None, 0.0
        if abs(dx) > w * 0.25 or abs(dy) > h * 0.25:
            return None, float(response)
        # phaseCorrelate(a=ref,b=src) 返回使 b 与 a 对齐的平移 (dx,dy):
        # src(x,y) 对应 ref(x+dx, y+dy) → 前向变换 src→ref 为 +dx/+dy。
        H = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]],
                     dtype=np.float64)
        return H, float(response)
    except Exception:
        return None, 0.0



def _ecc_align(ref_gray, src_gray):
    """无特征兜底：ECC 仿射对齐（返回 src→ref 单应, 相关系数）。"""
    try:
        a = ref_gray.astype(np.float32) / 255.0
        b = src_gray.astype(np.float32) / 255.0
        # 归一化亮度，降低曝光差对 ECC 的影响
        a = (a - float(a.mean())) / (float(a.std()) + 1e-4)
        b = (b - float(b.mean())) / (float(b.std()) + 1e-4)
        warp = np.eye(2, 3, dtype=np.float32)
        try:
            cc, warp = cv2.findTransformECC(
                a, b, warp, cv2.MOTION_AFFINE,
                (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 120, 1e-4))
        except cv2.error:
            return None, 0.0
        if not np.all(np.isfinite(warp)) or float(cc) < 0.45:
            return None, float(cc) if cc == cc else 0.0
        M = np.eye(3, dtype=np.float64)
        M[:2, :3] = warp
        # ECC warp 把 template(ref) 坐标映射到 input(src) 坐标 → 取逆得 src→ref
        H = np.linalg.inv(M)
        if not _sane_homography(H, ref_gray.shape[1], ref_gray.shape[0]):
            return None, float(cc)
        return H, float(cc)
    except Exception:
        return None, 0.0

def estimate_transform(ref_img, src_img, model="auto"):
    """估计把 src 对齐到 ref 的 3×3 变换（坐标与传入图同分辨率）。

    ref_img/src_img 可为灰度或 RGB 数组（uint8/uint16/float）。
    返回 dict: {matrix, method, ok, inliers, matches, warning}
      method: identity | homography | similarity | translation
    """
    if not _CV2:
        return {"matrix": _identity(), "method": "identity", "ok": False,
                "inliers": 0, "matches": 0,
                "warning": "OpenCV 不可用，跳过对齐"}
    ref_g = _as_gray_u8(ref_img)
    src_g = _as_gray_u8(src_img)
    if ref_g.shape != src_g.shape:
        return {"matrix": _identity(), "method": "identity", "ok": False,
                "inliers": 0, "matches": 0, "warning": "图像尺寸不一致"}
    h, w = ref_g.shape[:2]

    # 大图先在内部降采样到 ≤1400，再换算回原坐标
    max_dim = max(w, h)
    work_scale = 1.0
    if max_dim > 1400:
        work_scale = 1400.0 / max_dim
        nw, nh = max(32, int(round(w * work_scale))), max(32, int(round(h * work_scale)))
        ref_w = cv2.resize(ref_g, (nw, nh), interpolation=cv2.INTER_AREA)
        src_w = cv2.resize(src_g, (nw, nh), interpolation=cv2.INTER_AREA)
    else:
        ref_w, src_w = ref_g, src_g

    ref_c = _clahe(ref_w)
    src_c = _clahe(src_w)
    best = None
    for det_name in ("akaze", "orb"):
        src_pts, ref_pts = _detect_and_match(ref_c, src_c, det_name)
        if src_pts is None:
            continue
        matches = int(src_pts.shape[0])
        # 相似变换（RANSAC 内点阈值按预览尺度：2.5px）
        M, inl = cv2.estimateAffinePartial2D(
            src_pts, ref_pts, method=cv2.RANSAC,
            ransacReprojThreshold=2.5, maxIters=4000,
            confidence=0.995, refineIters=10)
        if M is None:
            continue
        H_sim = _similarity_from_affine(M)
        ninl = int(inl.sum()) if inl is not None else 0
        if ninl < 8 or not _sane_homography(H_sim, src_w.shape[1], src_w.shape[0]):
            continue
        err_sim = _mean_reproj(src_pts, ref_pts, inl, H_sim)
        cand = {"matrix": H_sim, "method": "similarity", "ok": True,
                "inliers": ninl, "matches": matches, "warning": "",
                "error": err_sim, "detector": det_name}

        # 必要时升级单应：内点多、重投影误差改善明显、且角点偏移不夸张
        if model != "similarity" and matches >= 16:
            try:
                H_h, inh = cv2.findHomography(
                    src_pts, ref_pts, cv2.RANSAC, 3.0, maxIters=4000,
                    confidence=0.995)
                hinl = int(inh.sum()) if inh is not None else 0
                if (H_h is not None and hinl >= max(12, int(ninl * 0.9))
                        and _sane_homography(H_h, src_w.shape[1], src_w.shape[0])):
                    err_h = _mean_reproj(src_pts, ref_pts, inh, H_h)
                    diag = math.hypot(src_w.shape[1], src_w.shape[0])
                    shift = _corner_shift(H_h, H_sim, src_w.shape[1], src_w.shape[0])
                    if (err_h < err_sim * 0.7 and shift < diag * 0.10
                            and err_h < 2.0):
                        cand = {"matrix": H_h, "method": "homography", "ok": True,
                                "inliers": hinl, "matches": matches, "warning": "",
                                "error": err_h, "detector": det_name}
            except Exception:
                pass
        # 第一轮 AKAZE 已给可用解；只有内点太少才尝试 ORB
        if best is None or cand["inliers"] > best["inliers"]:
            best = cand
        if best["inliers"] >= 14 and best.get("error", 9) < 1.5:
            break

    if best is not None:
        H = best.pop("matrix")
        best.pop("error", None)
        best.pop("detector", None)
        if work_scale != 1.0:
            H = rescale_homography(H, work_scale, work_scale)
        best["matrix"] = H
        return best

    # 无特征兜底 1：ECC 仿射（可恢复旋转+位移+轻微透视）
    H_ecc, cc = _ecc_align(ref_c, src_c)
    if H_ecc is not None:
        if work_scale != 1.0:
            H_ecc = rescale_homography(H_ecc, work_scale, work_scale)
        return {"matrix": H_ecc, "method": "affine", "ok": True,
                "inliers": 0, "matches": 0,
                "warning": f"特征匹配不足，已使用 ECC 仿射对齐（置信度 {cc:.2f}）"}

    # 无特征兜底 2：相位相关平移
    H_t, resp = _phase_correlation(ref_w, src_w)
    if H_t is not None:
        if work_scale != 1.0:
            H_t = rescale_homography(H_t, work_scale, work_scale)
        return {"matrix": H_t, "method": "translation", "ok": True,
                "inliers": 0, "matches": 0,
                "warning": "特征匹配不足，已使用平移对齐（可能出现轻微旋转残差）"}
    return {"matrix": _identity(), "method": "identity", "ok": False,
            "inliers": 0, "matches": 0,
            "warning": "无法可靠对齐（保持原图位置）"}


def rescale_homography(H, src_scale, dst_scale):
    """工作分辨率坐标（p_work = scale * p_orig）的 H 换算回原分辨率。

    src_scale = 源图工作缩放；dst_scale = 参考图工作缩放。
    """
    H = np.asarray(H, dtype=np.float64)
    S_src = np.diag([float(src_scale), float(src_scale), 1.0])
    S_dst_inv = np.diag([1.0 / float(dst_scale), 1.0 / float(dst_scale), 1.0])
    out = S_dst_inv @ H @ S_src
    if abs(out[2, 2]) > 1e-12:
        out = out / out[2, 2]
    return out


def _resize_homography(H, scale):
    """预览/全尺寸之间换算：源与参考同倍率（p_preview = scale * p_full）。"""
    return rescale_homography(H, scale, scale)


def warp_array(arr, H, dsize=None, border_value=0,
               interpolation=None, border_mode=None):
    """用 3×3 变换 warp 整图（src→dst）。dsize=(w,h) 默认源尺寸。

    border_mode 默认 BORDER_CONSTANT（border_value 生效）；可传
    cv2.BORDER_REPLICATE 做中值堆叠等无需 valid mask 的填充。"""
    if not _CV2:
        return arr.copy()
    if H is None:
        return arr.copy()
    h, w = arr.shape[:2]
    if dsize is None:
        dsize = (w, h)
    if interpolation is None:
        interpolation = cv2.INTER_LINEAR
    if border_mode is None:
        border_mode = cv2.BORDER_CONSTANT
    if np.allclose(H, np.eye(3), atol=1e-10):
        out = arr.copy()
        if out.shape[:2] != (dsize[1], dsize[0]):
            out = cv2.resize(out, dsize, interpolation=interpolation)
        return out
    return cv2.warpPerspective(arr, np.asarray(H, dtype=np.float64), dsize,
                               flags=interpolation,
                               borderMode=border_mode,
                               borderValue=border_value)


def warp_roi(arr, H, x0, y0, w, h, border_value=0,
             interpolation=None, border_mode=None):
    """只输出目标图 [x0:x0+w, y0:y0+h] 区域（内存友好，按块合成用）。

    H 是整图坐标的 src→dst 变换；内部左乘输出平移矩阵后调用 warpPerspective。
    """
    if h <= 0 or w <= 0:
        return np.zeros((max(0, h), max(0, w), 3), dtype=arr.dtype)
    if not _CV2:
        return arr[y0:y0 + h, x0:x0 + w].copy()
    if interpolation is None:
        interpolation = cv2.INTER_LINEAR
    if border_mode is None:
        border_mode = cv2.BORDER_CONSTANT
    if H is None or np.allclose(H, np.eye(3), atol=1e-10):
        out = np.zeros((h, w) + arr.shape[2:], dtype=arr.dtype)
        ys, xs = max(0, y0), max(0, x0)
        ye, xe = min(arr.shape[0], y0 + h), min(arr.shape[1], x0 + w)
        if ye > ys and xe > xs:
            out[ys - y0:ye - y0, xs - x0:xe - x0] = arr[ys:ye, xs:xe]
            if border_value:
                pass
        return out
    T = np.array([[1.0, 0.0, -float(x0)],
                  [0.0, 1.0, -float(y0)],
                  [0.0, 0.0, 1.0]], dtype=np.float64)
    M = T @ np.asarray(H, dtype=np.float64)
    return cv2.warpPerspective(arr, M, (w, h), flags=interpolation,
                               borderMode=border_mode,
                               borderValue=border_value)


def warp_valid_mask(H, w, h, erode=1):
    """生成 dst 坐标系下的有效区（源图覆盖且未落在边界混合带）uint8 0/1。"""
    if not _CV2:
        return np.ones((h, w), dtype=np.uint8)
    if H is None or np.allclose(H, np.eye(3), atol=1e-10):
        return np.ones((h, w), dtype=np.uint8)
    ones = np.ones((h, w), dtype=np.uint8) * 255
    mask = cv2.warpPerspective(ones, np.asarray(H, dtype=np.float64), (w, h),
                               flags=cv2.INTER_NEAREST,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    mask = (mask > 127).astype(np.uint8)
    if erode and erode > 0:
        k = 2 * int(erode) + 1
        kernel = np.ones((k, k), dtype=np.uint8)
        mask = cv2.erode(mask, kernel, iterations=1)
    return mask


def warp_mask_roi(H, x0, y0, w, h, full_w, full_h=None, erode=1):
    """ROI 有效区 mask：先在源图尺寸的 ones 上 warp 出目标 ROI 覆盖区。"""
    if not _CV2:
        return np.ones((h, w), dtype=np.uint8)
    if H is None or np.allclose(H, np.eye(3), atol=1e-10):
        return np.ones((h, w), dtype=np.uint8)
    src_h = int(full_h) if full_h else int(full_w)
    ones = np.ones((src_h, int(full_w)), dtype=np.uint8) * 255
    T = np.array([[1.0, 0.0, -float(x0)],
                  [0.0, 1.0, -float(y0)],
                  [0.0, 0.0, 1.0]], dtype=np.float64)
    M = T @ np.asarray(H, dtype=np.float64)
    mask = cv2.warpPerspective(ones, M, (w, h), flags=cv2.INTER_NEAREST,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    mask = (mask > 127).astype(np.uint8)
    if erode and erode > 0:
        k = 2 * int(erode) + 1
        mask = cv2.erode(mask, np.ones((k, k), dtype=np.uint8), iterations=1)
    return mask


def align_images(images, ref_index=None, max_side=1024, model="auto"):
    """对一组同尺寸图（PIL.Image 或 RGB 数组）估计到参考帧的对齐变换。

    返回 list[dict]，matrix 为全分辨率坐标的 src→ref 3×3 矩阵。
    参考帧自身为单位矩阵。图像尺寸不一致时抛 ValueError。
    """
    if not images:
        return []
    sizes = []
    previews = []
    for img in images:
        if hasattr(img, "convert"):
            arr = np.asarray(img.convert("RGB"))
        else:
            arr = np.asarray(img)
            if arr.ndim == 3 and arr.shape[2] > 3:
                arr = arr[..., :3]
        sizes.append((arr.shape[1], arr.shape[0]))
        h, w = arr.shape[:2]
        if max(h, w) > max_side:
            s = max_side / float(max(h, w))
            nw, nh = max(16, int(round(w * s))), max(16, int(round(h * s)))
            prev = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_AREA) if _CV2 else arr
        else:
            prev = arr
        previews.append(prev)
    base = sizes[0]
    if any(s != base for s in sizes):
        raise ValueError("待对齐图像尺寸不一致")
    n = len(images)
    if ref_index is None:
        ref_index = n // 2
    ref_index = max(0, min(n - 1, int(ref_index)))
    full_w, full_h = base
    out = []
    for i in range(n):
        if i == ref_index:
            out.append({"matrix": _identity(), "method": "reference", "ok": True,
                        "inliers": 0, "matches": 0, "warning": ""})
            continue
        res = estimate_transform(previews[ref_index], previews[i], model=model)
        H = res["matrix"]
        pw = previews[i].shape[1]
        s = pw / float(full_w) if full_w else 1.0
        H_full = rescale_homography(H, s, s) if abs(s - 1.0) > 1e-9 else H
        res = dict(res, matrix=H_full)
        out.append(res)
    return out
