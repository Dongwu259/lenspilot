"""stack_merge.py — RAW / 照片堆栈（0.12.0 Phase 2）

模式：
  average  平均（长曝光模拟 / 降噪）
  median   中值（去除移动物体 / 降噪）
  maximum  最大值（星轨 / 光绘），默认不对齐
  minimum  最小值（可选；去除亮部瞬态 / 合成暗场）

输入：RAW 原生 16-bit 线性（raw_develop.decode_linear，camera WB，no_auto_bright），
      普通图片反 sRGB 到线性；2–64 张。尺寸/相机不一致拒绝；帧间曝光差 >0.3EV
      给出 warnings，normalize_exposure=true 时按参考帧亮度中位比归一。
对齐：align=None 时 maximum 默认 False，其余默认 True；复用 image_align
      （AKAZE/ORB+RANSAC → ECC → 相位相关）；参考帧取中间帧。
输出：<stem>_stack.tif（16-bit sRGB 显示编码，保留完整 16-bit 精度）+
      <stem>_stack.jpg 预览（保留首帧 EXIF）+ <base>.stack.json 配方（可选）；
      冲突自动编号，绝不覆盖已有文件。

内存：平均/最大/最小流式分块累加（不保留源帧）；中值按预算（默认 1.8GB）
      内存栈或水平分块（每块重新读帧，保证内存有界）；20 张 24MP RAW <4GB。

命令：stack_photos / stack_preview（进度事件 stack_progress；task_id 取消）。
"""

import base64
import io
import json
import math
import os
import time

import numpy as np
from PIL import Image

import command_registry
from command_registry import command
from service import send_event, send_log
import image_align
import raw_develop
import task_cancel
import hdr_merge as _hdr

_STACK_MIN, _STACK_MAX = 2, 64
_MODES = ("average", "median", "maximum", "minimum")
_ALIASES = {
    "avg": "average", "mean": "average", "average": "average",
    "med": "median", "median": "median",
    "max": "maximum", "maximum": "maximum", "lighten": "maximum",
    "min": "minimum", "minimum": "minimum", "darken": "minimum",
}
_BAND_ROWS = 512          # 流式模式带宽
_MEDIAN_TILE_ROWS = 128   # 中值计算子块行数
_PREVIEW_MAX = 1024
_MEMORY_BUDGET = max(256, int(os.environ.get("LP_STACK_MEMORY_MB", "1800"))) * 1024 * 1024


def normalize_mode(mode):
    m = str(mode or "average").strip().lower()
    if m not in _ALIASES:
        raise ValueError(f"不支持的堆栈模式: {mode}（可选 average/median/maximum/minimum）")
    return _ALIASES[m]


def _default_align(mode, align):
    if align is not None:
        return bool(align)
    return mode != "maximum"


def _prog(progress_cb, phase, done, total, message=""):
    if progress_cb:
        try:
            progress_cb(phase, done, total, message)
        except Exception:
            pass


def _unique_base(dest_dir, stem, suffix="_stack"):
    n = 0
    while True:
        base = f"{stem}{suffix}" if n == 0 else f"{stem}{suffix}_{n}"
        if not (os.path.exists(os.path.join(dest_dir, base + ".tif"))
                or os.path.exists(os.path.join(dest_dir, base + ".jpg"))
                or os.path.exists(os.path.join(dest_dir, base + ".stack.json"))):
            return base
        n += 1


def _load_preview_linear(path, max_side=_PREVIEW_MAX, cancel_check=None):
    """→ (float32 线性预览, (full_w, full_h))；非 RAW 优先缩图。"""
    ext = os.path.splitext(path)[1].lower()
    if raw_develop.AVAILABLE and ext in raw_develop.RAW_EXTS:
        dims = raw_develop.raw_dimensions(path)
        if not dims:
            raise ValueError(f"无法读取 RAW 尺寸: {os.path.basename(path)}")
        arr16, meta = raw_develop.decode_linear(path, cancel_check=cancel_check,
                                                half_size=True)
        if arr16 is None:
            raise ValueError(f"无法解码 {os.path.basename(path)}: {meta}")
        lin = _hdr._downscale_linear(arr16, max_side=max_side)
        return lin, (int(dims[0]), int(dims[1]))
    img, _exif = raw_develop._pil_load_rgb(path)
    fw, fh = img.size
    s = min(1.0, float(max_side) / float(max(fw, fh))) if max(fw, fh) else 1.0
    if s < 1.0:
        img = img.resize((max(16, int(round(fw * s))), max(16, int(round(fh * s)))),
                         Image.LANCZOS)
    arr8 = np.asarray(img, dtype=np.uint8)
    return (raw_develop.srgb_to_linear(arr8.astype(np.float32) / 255.0),
            (int(fw), int(fh)))


def _estimate_transform_previews(prev_lins, ref_idx, align):
    """在预览线性图上估计对齐变换（预览坐标）。→ (H_prevs, methods, warnings)。"""
    n = len(prev_lins)
    H_prevs = [np.eye(3, dtype=np.float64) for _ in range(n)]
    methods = ["reference" if i == ref_idx else "identity" for i in range(n)]
    warnings = []
    if not align or not image_align.available():
        if align and not image_align.available():
            warnings.append("OpenCV 不可用，已跳过对齐")
        return H_prevs, methods, warnings
    ref_disp = _hdr._preview_for_alignment(prev_lins[ref_idx])
    for i in range(n):
        if i == ref_idx:
            continue
        src_disp = _hdr._preview_for_alignment(prev_lins[i])
        res = image_align.estimate_transform(ref_disp, src_disp, model="auto")
        H_prevs[i] = res["matrix"]
        methods[i] = res.get("method", "identity")
        if res.get("warning"):
            w = res["warning"]
            if w not in warnings:
                warnings.append(w)
        elif not res.get("ok"):
            w = "部分帧未能可靠对齐（保持原位置）"
            if w not in warnings:
                warnings.append(w)
    return H_prevs, methods, warnings


def _compute_scales_and_ev(prev_lins, H_prevs, ref_idx, metas):
    """返回 (scales 相对参考帧亮度倍率, ev_range, ev_source, warnings)。"""
    n = len(prev_lins)
    h, w = prev_lins[ref_idx].shape[:2]
    ref_lin = prev_lins[ref_idx]
    ref_lum = _hdr._luma(ref_lin)
    scales = [1.0] * n
    luma_evs = [0.0] * n
    for i in range(n):
        if i == ref_idx:
            continue
        try:
            aligned = image_align.warp_array(prev_lins[i], H_prevs[i], (w, h),
                                             border_value=0)
            valid = image_align.warp_valid_mask(H_prevs[i], w, h, erode=2)
        except Exception:
            aligned = prev_lins[i]
            valid = np.ones((h, w), dtype=np.uint8)
        lum = _hdr._luma(aligned)
        m = (valid > 0) & (ref_lum > 0.015) & (ref_lum < 0.85) \
            & (lum > 0.015) & (lum < 0.85)
        if int(m.sum()) >= 40:
            ratio = float(np.median(lum[m]) / max(np.median(ref_lum[m]), 1e-6))
        else:
            m2 = (valid > 0) & (lum > 1e-4) & (ref_lum > 1e-4)
            if int(m2.sum()) >= 8:
                ratio = float(np.median(lum[m2]) / max(np.median(ref_lum[m2]), 1e-6))
            else:
                ratio = 1.0
        scales[i] = max(1.0 / 16.0, min(16.0, ratio))
        luma_evs[i] = math.log2(max(scales[i], 1e-6))
    scales[ref_idx] = 1.0
    luma_evs[ref_idx] = 0.0

    exif_evs = [m.get("ev") for m in metas]
    if all(v is not None for v in exif_evs):
        rel = [float(v) - float(exif_evs[ref_idx]) for v in exif_evs]
        ev_range = max(rel) - min(rel)
        ev_source = "exif"
    else:
        ev_range = max(luma_evs) - min(luma_evs)
        ev_source = "luma"
    return scales, ev_range, ev_source, luma_evs


def _fuse_preview(prev_lins, H_prevs, ref_idx, mode, scales, normalize_exposure,
                  cancel_check=None):
    """预览分辨率的小图融合，返回线性 float32 合并结果（用于锚点/预览）。"""
    n = len(prev_lins)
    h, w = prev_lins[ref_idx].shape[:2]
    use_scale = bool(normalize_exposure)
    lights = []
    valids = []
    for i in range(n):
        if i == ref_idx:
            pl = prev_lins[i]
            pv = np.ones((h, w), dtype=np.uint8)
        elif mode == "median":
            pl = image_align.warp_array(prev_lins[i], H_prevs[i], (w, h),
                                        border_mode=image_align.cv2.BORDER_REPLICATE
                                        if image_align.available() else None)
            pv = np.ones((h, w), dtype=np.uint8)
        else:
            pl = image_align.warp_array(prev_lins[i], H_prevs[i], (w, h),
                                        border_value=0)
            pv = image_align.warp_valid_mask(H_prevs[i], w, h, erode=2)
        if use_scale and scales[i] != 1.0:
            pl = pl / np.float32(scales[i])
        lights.append(np.ascontiguousarray(pl, dtype=np.float32))
        valids.append(pv)
    if mode == "median":
        stack = np.stack(lights, axis=0)
        return np.median(stack, axis=0).astype(np.float32), np.ones((h, w), np.float32)
    if mode == "average":
        acc = np.zeros((h, w, 3), np.float32)
        cnt = np.zeros((h, w), np.float32)
        for pl, pv in zip(lights, valids):
            fm = pv.astype(np.float32)
            acc += pl * fm[..., None]
            cnt += fm
        out = np.zeros_like(acc)
        nz = cnt > 0
        out[nz] = acc[nz] / cnt[nz, None]
        return out, cnt
    acc = None
    seen = np.zeros((h, w), dtype=bool)
    for pl, pv in zip(lights, valids):
        v = pv > 0
        if acc is None:
            acc = np.zeros_like(pl) if mode == "maximum" else np.full_like(pl, np.inf)
        if mode == "maximum":
            np.maximum(acc, pl, out=acc, where=v[..., None])
        else:
            np.minimum(acc, pl, out=acc, where=v[..., None])
        seen |= v
    if acc is None:
        return np.zeros((h, w, 3), np.float32), np.zeros((h, w), np.float32)
    acc[~seen] = 0.0
    return acc, seen.astype(np.float32)


def _tone_map(rad, anchor):
    """线性合并结果 → 软肩 → sRGB 编码 float32 0..1（16-bit/8-bit 共用）。"""
    x = np.maximum(rad.astype(np.float32) * np.float32(anchor), 0.0)
    knee = np.float32(0.75)
    over = x > knee
    if over.any():
        x[over] = knee + (1.0 - knee) * np.tanh((x[over] - knee) / (1.0 - knee))
    np.clip(x, 0.0, 1.0, out=x)
    return raw_develop.linear_to_srgb(x)


def _prepare_stack(paths, mode, align, normalize_exposure, cancel_check=None,
                   progress_cb=None, preview_max=_PREVIEW_MAX):
    """公共准备：校验、预览线性图、对齐/曝光估计、锚点。"""
    if not isinstance(paths, list) or len(paths) < _STACK_MIN:
        raise ValueError(f"堆栈至少需要 {_STACK_MIN} 张照片")
    if len(paths) > _STACK_MAX:
        raise ValueError(f"堆栈最多支持 {_STACK_MAX} 张照片（当前 {len(paths)} 张）")
    for p in paths:
        if not isinstance(p, str) or not os.path.isfile(p):
            raise ValueError(f"文件不存在: {p}")
    mode = normalize_mode(mode)
    align = _default_align(mode, align)

    _prog(progress_cb, "decode", 0, len(paths) * 2, "preview")
    metas, prev_lins, dims_list = [], [], []
    for i, p in enumerate(paths):
        if cancel_check and cancel_check():
            raise RuntimeError("cancelled")
        try:
            meta = _hdr._read_shot_meta(p)
        except Exception:
            meta = {"path": p, "camera": None, "ev": None}
        metas.append(meta)
        try:
            lin, dims = _load_preview_linear(p, max_side=preview_max,
                                             cancel_check=cancel_check)
        except RuntimeError:
            raise
        except Exception as e:
            raise ValueError(f"无法读取 {os.path.basename(p)}: {e}")
        prev_lins.append(np.ascontiguousarray(lin, dtype=np.float32))
        dims_list.append(dims)
        _prog(progress_cb, "decode", i + 1, len(paths) * 2,
              os.path.basename(p))
    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")
    # 尺寸一致
    base_dims = dims_list[0]
    if any(d != base_dims for d in dims_list[1:]):
        ds = ", ".join(f"{w}x{h}" for w, h in dims_list)
        raise ValueError(f"照片尺寸不一致，无法堆栈（{ds}）")
    # 相机一致（双方都有相机信息时比较）
    cams = []
    for m in metas:
        c = (m.get("camera") or "").strip().lower()
        if c:
            cams.append(c)
    if len(set(cams)) > 1:
        raise ValueError(f"检测到不同相机的照片，无法堆栈（{', '.join(sorted(set(cams)))}）")
    # 预览尺寸必须一致（同尺寸全图缩略后一致；防御取最小并裁切）
    ph = min(p.shape[0] for p in prev_lins)
    pw = min(p.shape[1] for p in prev_lins)
    prev_lins = [p[:ph, :pw] for p in prev_lins]

    n = len(paths)
    ref_idx = n // 2
    H_prevs, methods, warnings = _estimate_transform_previews(prev_lins, ref_idx, align)
    scales, ev_range, ev_source, luma_evs = _compute_scales_and_ev(
        prev_lins, H_prevs, ref_idx, metas)
    if ev_range > 0.3:
        msg = f"帧间曝光差约 {ev_range:.2f} EV（{ev_source}）"
        if normalize_exposure:
            msg += "，已按参考帧亮度归一"
        else:
            msg += "；建议开启曝光归一（否则平均/中值可能出现亮度偏移/重影）"
        warnings.append(msg)
    # 未归一 → 融合倍率全部为 1（仅用其做预览锚点/信息）
    fusion_scales = scales if normalize_exposure else [1.0] * n
    merged_prev, _cnt = _fuse_preview(prev_lins, H_prevs, ref_idx, mode,
                                      fusion_scales, normalize_exposure,
                                      cancel_check=cancel_check)
    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")
    lum = _hdr._luma(merged_prev)
    m = lum > 1e-5
    med = float(np.median(lum[m])) if m.any() else 0.18
    anchor = max(0.05, min(20.0, 0.18 / max(med, 1e-5)))
    full_w, full_h = base_dims
    full_h = int(full_h); full_w = int(full_w)
    H_fulls = []
    for i in range(n):
        if i == ref_idx or not align:
            H_fulls.append(np.eye(3, dtype=np.float64))
        else:
            H_fulls.append(_hdr._scale_preview_homography(
                H_prevs[i], full_w, full_h, pw, ph))
    return {
        "mode": mode, "align": bool(align), "normalize_exposure": bool(normalize_exposure),
        "paths": paths, "n": n, "ref_idx": ref_idx,
        "full_w": full_w, "full_h": full_h, "pw": pw, "ph": ph,
        "H_prevs": H_prevs, "H_fulls": H_fulls, "methods": methods,
        "warnings": warnings, "scales": fusion_scales, "source_scales": scales,
        "ev_range": ev_range, "ev_source": ev_source, "luma_evs": luma_evs,
        "metas": metas, "anchor": anchor, "merged_prev": merged_prev,
    }


def preview_stack(paths, mode="average", align=None, normalize_exposure=False,
                  task_id="", progress_cb=None):
    """低分辨率堆栈预览 → JPEG data URL（不写文件）。"""
    cancel = (lambda: task_cancel.is_cancelled(task_id)) if task_id else None
    try:
        info = _prepare_stack(paths, mode, align, normalize_exposure,
                              cancel_check=cancel, progress_cb=progress_cb,
                              preview_max=900)
        enc = _tone_map(info["merged_prev"], info["anchor"])
        arr8 = np.rint(np.clip(enc, 0, 1) * 255.0).astype(np.uint8)
        img = Image.fromarray(arr8, "RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=86)
        data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "ok": True, "preview": data, "width": img.size[0], "height": img.size[1],
            "count": info["n"], "mode": info["mode"], "bit_depth": 16,
            "aligned": info["align"] and any(m != "identity" for i, m in enumerate(info["methods"])
                                             if i != info["ref_idx"]),
            "align_methods": info["methods"], "scales": [round(float(s), 4) for s in info["source_scales"]],
            "normalize_exposure": info["normalize_exposure"],
            "warnings": info["warnings"], "anchor": round(float(info["anchor"]), 4),
            "engine": "linear-stack-preview",
        }
    finally:
        if task_id:
            task_cancel.clear(task_id)


def _write_outputs(dest_dir, paths, info, out16, out8):
    os.makedirs(dest_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(paths[0]))[0]
    base = _unique_base(dest_dir, stem, "_stack")
    tif_path = os.path.join(dest_dir, base + ".tif")
    jpg_path = os.path.join(dest_dir, base + ".jpg")
    recipe_path = os.path.join(dest_dir, base + ".stack.json")
    try:
        import tifffile
        tifffile.imwrite(tif_path, out16, photometric="rgb")
    except Exception as e:
        raise RuntimeError(f"写入 16-bit TIFF 失败: {e}")
    exif_bytes = b""
    try:
        with Image.open(paths[0]) as im:
            exif_bytes = im.info.get("exif") or b""
    except Exception:
        pass
    try:
        img = Image.fromarray(out8, "RGB")
        kw = {"quality": 95, "optimize": True}
        if exif_bytes:
            kw["exif"] = exif_bytes
        img.save(jpg_path, "JPEG", **kw)
    except Exception as e:
        try:
            os.remove(tif_path)
        except OSError:
            pass
        raise RuntimeError(f"写入 JPEG 预览失败: {e}")
    # 配方（可选但便于复现；失败不致命）
    try:
        recipe = {
            "version": 1, "mode": info["mode"], "align": info["align"],
            "normalize_exposure": info["normalize_exposure"],
            "count": info["n"], "width": info["full_w"], "height": info["full_h"],
            "reference_index": info["ref_idx"],
            "align_methods": info["methods"],
            "scales": [round(float(s), 6) for s in info["source_scales"]],
            "anchor": round(float(info["anchor"]), 6),
            "warnings": info["warnings"],
            "sources": [os.path.basename(p) for p in paths],
            "created_at": int(time.time()),
        }
        with open(recipe_path, "w", encoding="utf-8") as f:
            json.dump(recipe, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return tif_path, jpg_path, recipe_path


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")


def stack_photos(paths, dest_dir=None, mode="average", align=None,
                 normalize_exposure=False, task_id="", progress_cb=None):
    """同步执行堆栈合成，返回结果 dict；失败抛 ValueError/RuntimeError。"""
    cancel = (lambda: task_cancel.is_cancelled(task_id)) if task_id else None
    try:
        info = _prepare_stack(paths, mode, align, normalize_exposure,
                              cancel_check=cancel, progress_cb=progress_cb)
        mode = info["mode"]
        n = info["n"]
        H_fulls = info["H_fulls"]
        scales = info["scales"]
        ref_idx = info["ref_idx"]
        w, h = info["full_w"], info["full_h"]
        anchor = info["anchor"]
        out16 = np.empty((h, w, 3), dtype=np.uint16)
        out8 = np.empty((h, w, 3), dtype=np.uint8)

        def _emit_tile(y0, y1, rad):
            enc = _tone_map(rad, anchor)
            out16[y0:y1] = np.rint(enc * 65535.0).astype(np.uint16)
            out8[y0:y1] = np.rint(enc * 255.0).astype(np.uint8)

        _check_cancel(cancel)
        if mode in ("average", "maximum", "minimum"):
            if mode == "average":
                acc = np.zeros((h, w, 3), dtype=np.float32)
                cnt = np.zeros((h, w), dtype=np.uint16)
            else:
                acc = np.zeros((h, w, 3), dtype=np.float32) if mode == "maximum" \
                    else np.full((h, w, 3), np.inf, dtype=np.float32)
                seen = np.zeros((h, w), dtype=bool)
            for i, p in enumerate(paths):
                _check_cancel(cancel)
                arr16, meta = raw_develop.load_linear(p, cancel_check=cancel)
                if arr16 is None:
                    if meta == "cancelled":
                        raise RuntimeError("cancelled")
                    raise ValueError(f"无法读取 {os.path.basename(p)}: {meta}")
                if arr16.shape[1] != w or arr16.shape[0] != h:
                    raise ValueError(f"照片尺寸不一致: {os.path.basename(p)}")
                H = H_fulls[i]
                identity = bool(np.allclose(H, np.eye(3), atol=1e-10))
                scale = float(scales[i]) if scales[i] else 1.0
                for y0 in range(0, h, _BAND_ROWS):
                    _check_cancel(cancel)
                    y1 = min(h, y0 + _BAND_ROWS)
                    th = y1 - y0
                    if identity:
                        band16 = arr16[y0:y1]
                        valid = None
                    else:
                        band16 = image_align.warp_roi(
                            arr16, H, 0, y0, w, th, border_value=0)
                        valid = image_align.warp_mask_roi(
                            H, 0, y0, w, th, full_w=w, full_h=h, erode=1) > 0
                    band = band16.astype(np.float32) / 65535.0
                    if scale != 1.0:
                        band /= np.float32(scale)
                    if mode == "average":
                        if valid is None:
                            acc[y0:y1] += band
                            cnt[y0:y1] += 1
                        else:
                            acc[y0:y1] += band * valid[..., None]
                            cnt[y0:y1] += valid.astype(np.uint16)
                    else:
                        sl = acc[y0:y1]
                        sl_seen = seen[y0:y1]
                        if valid is None:
                            if mode == "maximum":
                                np.maximum(sl, band, out=sl)
                            else:
                                np.minimum(sl, band, out=sl)
                            sl_seen[:] = True
                        else:
                            if mode == "maximum":
                                np.maximum(sl, band, out=sl, where=valid[..., None])
                            else:
                                np.minimum(sl, band, out=sl, where=valid[..., None])
                            sl_seen |= valid
                del arr16
                _prog(progress_cb, "merge", i + 1, n, os.path.basename(p))
            _check_cancel(cancel)
            if mode == "average":
                c = cnt.astype(np.float32)
                acc /= np.maximum(c, 1.0)[..., None]
                acc[cnt == 0] = 0.0
                rad = acc
            else:
                rad = acc
                if mode == "minimum":
                    rad[~seen] = 0.0
                else:
                    rad[~seen] = 0.0
                del seen
            # 分块 tone map + 输出
            for y0 in range(0, h, _BAND_ROWS):
                _check_cancel(cancel)
                y1 = min(h, y0 + _BAND_ROWS)
                _emit_tile(y0, y1, rad[y0:y1])
                _prog(progress_cb, "merge", y0 // _BAND_ROWS + 1,
                      (h + _BAND_ROWS - 1) // _BAND_ROWS, "tone-map")
            del rad
        else:
            # ── median ──
            frame_bytes = w * h * 3 * 2
            total_bytes = n * frame_bytes
            strip_mode = total_bytes > _MEMORY_BUDGET
            if not strip_mode:
                frames = []
                for i, p in enumerate(paths):
                    _check_cancel(cancel)
                    arr16, meta = raw_develop.load_linear(p, cancel_check=cancel)
                    if arr16 is None:
                        if meta == "cancelled":
                            raise RuntimeError("cancelled")
                        raise ValueError(f"无法读取 {os.path.basename(p)}: {meta}")
                    H = H_fulls[i]
                    if np.allclose(H, np.eye(3), atol=1e-10):
                        frames.append(np.ascontiguousarray(arr16))
                    else:
                        frames.append(image_align.warp_array(
                            arr16, H, (w, h),
                            border_mode=image_align.cv2.BORDER_REPLICATE))
                        del arr16
                    _prog(progress_cb, "merge", i + 1, n, os.path.basename(p))
                k = n // 2
                neg = np.float32(1.0 / 65535.0)
                for y0 in range(0, h, _MEDIAN_TILE_ROWS):
                    _check_cancel(cancel)
                    y1 = min(h, y0 + _MEDIAN_TILE_ROWS)
                    stack = np.stack([f[y0:y1] for f in frames], axis=0)
                    if info["normalize_exposure"] and any(s != 1.0 for s in scales):
                        fs = stack.astype(np.float32) * neg
                        inv = (1.0 / np.maximum(np.asarray(scales, np.float32), 1e-6))
                        fs *= inv[:, None, None, None, None]
                        rad = np.median(fs, axis=0).astype(np.float32)
                        del fs
                    else:
                        if n % 2 == 1:
                            part = np.partition(stack, k, axis=0)
                            rad = part[k].astype(np.float32) * neg
                        else:
                            part = np.partition(stack, [k - 1, k], axis=0)
                            rad = (part[k - 1].astype(np.float32)
                                   + part[k].astype(np.float32)) * np.float32(0.5) * neg
                        del part
                    del stack
                    _emit_tile(y0, y1, rad)
                    del rad
                    _prog(progress_cb, "merge", y0 // _MEDIAN_TILE_ROWS + 1,
                          (h + _MEDIAN_TILE_ROWS - 1) // _MEDIAN_TILE_ROWS, "median")
                del frames
            else:
                per_row = n * w * 3 * 2
                strip_h = max(1, min(h, _MEMORY_BUDGET // max(per_row, 1)))
                k = n // 2
                neg = np.float32(1.0 / 65535.0)
                strip_no = 0
                n_strips = (h + strip_h - 1) // strip_h
                for sy0 in range(0, h, strip_h):
                    _check_cancel(cancel)
                    sy1 = min(h, sy0 + strip_h)
                    sth = sy1 - sy0
                    strip_frames = []
                    for i, p in enumerate(paths):
                        _check_cancel(cancel)
                        arr16, meta = raw_develop.load_linear(p, cancel_check=cancel)
                        if arr16 is None:
                            if meta == "cancelled":
                                raise RuntimeError("cancelled")
                            raise ValueError(f"无法读取 {os.path.basename(p)}: {meta}")
                        H = H_fulls[i]
                        if np.allclose(H, np.eye(3), atol=1e-10):
                            strip_frames.append(np.ascontiguousarray(arr16[sy0:sy1]))
                        else:
                            strip_frames.append(image_align.warp_roi(
                                arr16, H, 0, sy0, w, sth, border_value=0,
                                border_mode=image_align.cv2.BORDER_REPLICATE))
                        del arr16
                        _prog(progress_cb, "merge",
                              strip_no * n + i + 1, n_strips * n,
                              f"strip {strip_no + 1}/{n_strips}")
                    for ty0 in range(0, sth, _MEDIAN_TILE_ROWS):
                        _check_cancel(cancel)
                        ty1 = min(sth, ty0 + _MEDIAN_TILE_ROWS)
                        stack = np.stack([f[ty0:ty1] for f in strip_frames], axis=0)
                        if info["normalize_exposure"] and any(s != 1.0 for s in scales):
                            fs = stack.astype(np.float32) * neg
                            inv = (1.0 / np.maximum(np.asarray(scales, np.float32), 1e-6))
                            fs *= inv[:, None, None, None, None]
                            rad = np.median(fs, axis=0).astype(np.float32)
                            del fs
                        else:
                            if n % 2 == 1:
                                part = np.partition(stack, k, axis=0)
                                rad = part[k].astype(np.float32) * neg
                            else:
                                part = np.partition(stack, [k - 1, k], axis=0)
                                rad = (part[k - 1].astype(np.float32)
                                       + part[k].astype(np.float32)) * np.float32(0.5) * neg
                            del part
                        del stack
                        _emit_tile(sy0 + ty0, sy0 + ty1, rad)
                        del rad
                    del strip_frames
                    strip_no += 1
                    _prog(progress_cb, "merge", strip_no, n_strips, "median")
        _check_cancel(cancel)
        dest_dir = dest_dir or os.path.dirname(paths[0])
        _prog(progress_cb, "write", 0, 1, "writing")
        tif_path, jpg_path, recipe_path = _write_outputs(
            dest_dir, paths, info, out16, out8)
        _prog(progress_cb, "write", 1, 1, "done")
        send_log(f"Stack merged: {n} x {mode} -> {tif_path} "
                 f"(align={info['align']}, normalize={info['normalize_exposure']})",
                 "info")
        return {
            "ok": True,
            "path": jpg_path,
            "preview_path": jpg_path,
            "tiff_path": tif_path,
            "recipe_path": recipe_path,
            "bit_depth": 16,
            "mode": mode,
            "width": w,
            "height": h,
            "count": n,
            "aligned": info["align"] and any(
                m != "identity" for i, m in enumerate(info["methods"]) if i != ref_idx),
            "align_methods": info["methods"],
            "normalize_exposure": info["normalize_exposure"],
            "scales": [round(float(s), 4) for s in info["source_scales"]],
            "reference_index": ref_idx,
            "anchor": round(float(anchor), 4),
            "warnings": info["warnings"],
            "median_strip_mode": bool(mode == "median" and strip_mode),
            "engine": "linear-stack-16bit",
        }
    finally:
        if task_id:
            task_cancel.clear(task_id)


# ── 命令层 ──────────────────────────────────────────────────────────────

def _emit_stack_progress(task_id, payload):
    try:
        data = dict(payload or {})
        if task_id:
            data["task_id"] = task_id
        send_event("stack_progress", data, noblock=True)
    except Exception:
        pass


def _progress_adapter(task_id):
    if not task_id:
        return None

    def _cb(phase, done, total, message=""):
        _emit_stack_progress(task_id, {
            "phase": phase, "done": done, "total": total, "message": message,
        })
    return _cb


@command("stack_photos", "editor",
         "[合成] 照片堆栈：平均（长曝光/降噪）/中值（去移动物）/最大值（星轨）/最小值；"
         "RAW 16-bit 线性输入，可自动对齐与曝光归一；输出 <stem>_stack.tif（16-bit）+ JPEG 预览。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                        "description": "2-64 张同尺寸照片（支持 RAW）"},
             "dest_dir": {"type": "string", "description": "输出目录，默认首图所在目录"},
             "mode": {"type": "string",
                      "description": "average/median/maximum/minimum（默认 average）"},
             "align": {"type": "boolean",
                       "description": "自动对齐；省略时 maximum 默认 false，其余默认 true"},
             "normalize_exposure": {"type": "boolean",
                                    "description": "按参考帧亮度归一帧间曝光（默认 false）"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False},
         destructive=True, agent_tool=True)
def handle_stack_photos(params):
    paths = params.get("paths") or []
    if not isinstance(paths, list) or len(paths) < _STACK_MIN:
        return {"error": f"堆栈至少需要 {_STACK_MIN} 张有效照片"}
    if len(paths) > _STACK_MAX:
        return {"error": f"堆栈最多支持 {_STACK_MAX} 张照片"}
    for p in paths:
        if not isinstance(p, str) or not os.path.isfile(p):
            return {"error": f"文件不存在: {p}"}
    dest_dir = str(params.get("dest_dir") or "").strip() or os.path.dirname(paths[0])
    task_id = str(params.get("task_id") or "")
    try:
        return stack_photos(
            paths, dest_dir=dest_dir,
            mode=params.get("mode", "average"),
            align=params.get("align"),
            normalize_exposure=bool(params.get("normalize_exposure", False)),
            task_id=task_id,
            progress_cb=_progress_adapter(task_id),
        )
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "cancelled", "cancelled": True}
        return {"error": f"堆栈合成失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        send_log(f"stack_photos failed: {e}", "error")
        return {"error": f"堆栈合成失败: {e}"}


@command("stack_preview", "editor",
         "[合成] 照片堆栈低分辨率预览（不写文件）：返回合成后的 JPEG data URL 与参数摘要。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "mode": {"type": "string"},
             "align": {"type": "boolean"},
             "normalize_exposure": {"type": "boolean"},
             "task_id": {"type": "string"}},
          "required": ["paths"], "additionalProperties": False})
def handle_stack_preview(params):
    paths = params.get("paths") or []
    try:
        return preview_stack(
            paths, mode=params.get("mode", "average"),
            align=params.get("align"),
            normalize_exposure=bool(params.get("normalize_exposure", False)),
            task_id=str(params.get("task_id") or ""),
            progress_cb=_progress_adapter(str(params.get("task_id") or "")),
        )
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "cancelled", "cancelled": True}
        return {"error": f"堆栈预览失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        send_log(f"stack_preview failed: {e}", "error")
        return {"error": f"堆栈预览失败: {e}"}


def register_handlers():
    command_registry.register_all()
    send_log("stack_merge module loaded (IPC via command_registry)", "info")
