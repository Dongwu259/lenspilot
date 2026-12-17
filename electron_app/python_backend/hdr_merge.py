"""hdr_merge.py — 包围曝光 HDR 合成（0.12.0，10-bit 输出）

流程：
  1. 线性解码：RAW 用 raw_develop.load_linear（原生 16-bit 线性，camera WB），
     普通图片反 sRGB 到线性；尺寸不一致拒绝。
  2. 自动对齐（align=True）：image_align 特征匹配 + RANSAC 相似/单应；
     失败回退平移/原图并给出 warnings。
  3. 曝光归一与融合：以中间曝光为参考，按预览重叠区亮度比估计各帧相对曝光，
     在 10-bit 输出前的线性域加权融合：良好曝光权重 + 裁切/暗部惩罚 +
     以参考帧为基准的去鬼影（局部亮度差按强度衰减权重）。
  4. 色调映射：场景中位亮度映射到 18% 线性灰，软肩部压缩高光，sRGB 编码后
     量化到 10-bit/通道；写入 16-bit TIFF 容器（值仅使用 1024 个电平）并另存
     JPEG 预览。文件名 <stem>_hdr.tif/.jpg，冲突自动加序号，绝不覆盖。

自动分组（detect_bracket_groups）：
  按拍摄时间窗（默认 3s，缺失用 mtime）、同相机、降采样场景相关性、至少两档
  不同曝光（EXIF EV / 亮度差）聚合 2–7 张；无 EXIF 时用亮度差兜底。

命令：detect_bracket_groups / merge_hdr / merge_hdr_batch
"""

import io
import math
import os
import re
import time

import numpy as np
from PIL import Image

import command_registry
from command_registry import command
from service import send_event, send_log
import image_align
import raw_develop
import task_cancel

_HDR_MIN, _HDR_MAX = 2, 7
_TILE_H = 512
_TIFF16_MAX = 65535.0
_BIT10_MAX = 1023.0


# ── 通用小工具 ──────────────────────────────────────────────────────────

def _unique_hdr_base(dest_dir, stem):
    """找到不冲突的 <stem>_hdr 基名（.tif 与 .jpg 都未占用）。"""
    n = 0
    while True:
        base = f"{stem}_hdr" if n == 0 else f"{stem}_hdr_{n}"
        if not (os.path.exists(os.path.join(dest_dir, base + ".tif"))
                or os.path.exists(os.path.join(dest_dir, base + ".jpg"))):
            return base
        n += 1


def _luma(lin):
    return (lin[..., 0] * np.float32(0.2126) + lin[..., 1] * np.float32(0.7152)
            + lin[..., 2] * np.float32(0.0722)).astype(np.float32)


def _normalize_deghost(val):
    """deghost 支持 bool / 0..1 / 0..100；默认 0.5（50%）。"""
    if val is None:
        return 0.5
    if isinstance(val, bool):
        return 0.6 if val else 0.0
    try:
        v = float(val)
    except (TypeError, ValueError):
        return 0.5
    if v > 1.0:
        v = v / 100.0
    return max(0.0, min(1.0, v))


def _downscale_linear(arr16, max_side=1024):
    """uint16 线性数组 → float32 线性小图 [0..1]（供对齐/曝光估计/预览）。"""
    h, w = arr16.shape[:2]
    s = min(1.0, float(max_side) / float(max(w, h))) if max(w, h) else 1.0
    if s >= 1.0:
        return arr16.astype(np.float32) / 65535.0
    nw, nh = max(16, int(round(w * s))), max(16, int(round(h * s)))
    try:
        import cv2
        small = cv2.resize(arr16, (nw, nh), interpolation=cv2.INTER_AREA)
    except Exception:
        small = np.asarray(Image.fromarray(arr16).resize((nw, nh), Image.BILINEAR))
    return small.astype(np.float32) / 65535.0


def _preview_for_alignment(prev_lin):
    """对齐用显示预览：按中位亮度归一后 sRGB 编码（跨曝光都能提特征）。"""
    lum = _luma(prev_lin)
    med = float(np.median(lum)) if lum.size else 0.0
    gain = 0.18 / med if med > 1e-5 else 1.0
    gain = max(0.05, min(20.0, gain))
    return raw_develop.linear_to_srgb(np.clip(prev_lin * np.float32(gain), 0, 1))


# ── EXIF / 分组元数据 ───────────────────────────────────────────────────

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


def _ev_from_filename(path):
    """文件名里的曝光档位标记（_m2/_+1ev/-2EV 等），估计不到返回 None。"""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*ev(?:\b|[_\-\s]|$)", stem, re.I)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m = re.search(r"(?:^|[_\-\s])([mp])(\d+(?:\.\d+)?)(?:$|[_\-\s])", stem, re.I)
    if m:
        v = float(m.group(2))
        return -v if m.group(1).lower() == "m" else v
    return None


def _read_shot_meta(path):
    """读取拍摄时间 / 快门 / 光圈 / ISO / EV / 相机；失败字段为 None。"""
    ext = os.path.splitext(path)[1].lower()
    out = {"path": path, "time": None, "time_src": None, "shutter": None,
           "aperture": None, "iso": None, "focal": None, "camera": None,
           "ev": None, "filename_ev": _ev_from_filename(path)}
    try:
        if ext in raw_develop.RAW_EXTS:
            try:
                import rawpy
                with rawpy.imread(path) as raw:
                    meta = getattr(raw, "metadata", None)
                    other = getattr(raw, "other", None)

                    def pick(m_name, o_name):
                        v = getattr(meta, m_name, None) if meta is not None else None
                        if v is None and other is not None:
                            v = getattr(other, o_name, None)
                        return v

                    shutter = pick("shutter", "shutter_speed")
                    aperture = pick("aperture", "aperture")
                    iso = pick("iso_speed", "iso_speed")
                    focal = pick("focal_len", "focal_length")
                    ts = pick("timestamp", "timestamp")
                    try:
                        if ts is not None:
                            out["time"] = ts.timestamp() if hasattr(ts, "timestamp") \
                                else float(ts)
                            out["time_src"] = "exif"
                    except Exception:
                        pass
                    out["shutter"] = _num(shutter)
                    out["aperture"] = _num(aperture)
                    out["iso"] = _num(iso)
                    out["focal"] = _num(focal)
                    make = getattr(meta, "make", None) if meta is not None else None
                    model = getattr(meta, "model", None) if meta is not None else None
                    if make or model:
                        out["camera"] = f"{make or ''} {model or ''}".strip()
                    if not out["camera"] or not out["time"]:
                        try:
                            thumb = raw.extract_thumb()
                            if thumb.format == rawpy.ThumbFormat.JPEG:
                                img = Image.open(io.BytesIO(thumb.data))
                                ex = _exif_tags(img)
                                out["camera"] = out["camera"] or _camera(
                                    ex.get(271), ex.get(272))
                                if not out["time"]:
                                    out["time"] = _parse_date(
                                        ex.get(36867) or ex.get(36868))
                                    if out["time"]:
                                        out["time_src"] = "exif"
                                out["shutter"] = out["shutter"] or _num(ex.get(33434))
                                out["aperture"] = out["aperture"] or _num(ex.get(33437))
                                out["iso"] = out["iso"] or _num(ex.get(34855))
                                out["focal"] = out["focal"] or _num(ex.get(37386))
                        except Exception:
                            pass
            except Exception:
                pass
            if not out["camera"] or not out["time"]:
                try:
                    from catalog_meta import read_metadata
                    md = read_metadata(path)
                    out["camera"] = out["camera"] or md.get("camera")
                    if md.get("date_src") == "exif" and md.get("date_taken") and not out["time"]:
                        out["time"] = float(md["date_taken"])
                        out["time_src"] = "exif"
                except Exception:
                    pass
        else:
            try:
                with Image.open(path) as img:
                    ex = _exif_tags(img)
                    out["shutter"] = _num(ex.get(33434))
                    out["aperture"] = _num(ex.get(33437))
                    out["iso"] = _num(ex.get(34855))
                    out["focal"] = _num(ex.get(37386))
                    out["camera"] = _camera(ex.get(271), ex.get(272))
                    t = _parse_date(ex.get(36867) or ex.get(36868))
                    if t:
                        out["time"] = t
                        out["time_src"] = "exif"
                    out["exif_bytes"] = img.info.get("exif") or b""
            except Exception:
                pass
    except Exception:
        pass
    if out["time"] is None:
        try:
            out["time"] = float(os.path.getmtime(path))
            out["time_src"] = "mtime"
        except Exception:
            out["time"] = None
    sh, ap, iso = out.get("shutter"), out.get("aperture"), out.get("iso")
    if sh and sh > 0 and iso and iso > 0:
        ev = math.log2(sh * iso)
        if ap and ap > 0:
            ev -= 2.0 * math.log2(ap)
        out["ev"] = ev
    return out


def _num(v):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _camera(make, model):
    make = str(make).strip() if make else ""
    model = str(model).strip() if model else ""
    if make and model:
        return model if model.lower().startswith(make.lower()) else f"{make} {model}"
    return model or make or None


def _exif_tags(img):
    tags = {}
    try:
        exif = img.getexif()
        if exif:
            tags.update(dict(exif))
            try:
                tags.update(dict(exif.get_ifd(0x8769)))
            except Exception:
                pass
    except Exception:
        tags = {}
    if not tags:
        try:
            tags = dict(img._getexif() or {})
        except Exception:
            tags = {}
    return tags


def _small_scene(path, size=24):
    """返回 (灰度中位亮度 0..1, 场景 NCC 签名向量, 读取是否成功)。

    非 RAW 用 Pillow 缩略图；RAW 优先内嵌 JPEG 预览，失败则半尺寸解码。
    """
    arr = None
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in raw_develop.RAW_EXTS:
            try:
                import rawpy
                with rawpy.imread(path) as raw:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        img = Image.open(io.BytesIO(thumb.data)).convert("RGB")
                        arr = np.asarray(img)
            except Exception:
                arr = None
            if arr is None:
                lin, _meta = raw_develop.load_linear(path)
                if lin is None:
                    return None, None, False
                prev = _downscale_linear(lin, max_side=96)
                arr = (raw_develop.linear_to_srgb(prev) * 255).astype(np.uint8)
        else:
            with Image.open(path) as img:
                from PIL import ImageOps
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((96, 96), Image.BILINEAR)
                arr = np.asarray(img)
    except Exception:
        return None, None, False
    if arr is None or arr.size == 0:
        return None, None, False
    try:
        import cv2
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY) if arr.ndim == 3 \
            else arr.astype(np.uint8)
        small = cv2.resize(gray, (size, size), interpolation=cv2.INTER_AREA)
    except Exception:
        im = Image.fromarray(arr).convert("L").resize((size, size), Image.BILINEAR)
        small = np.asarray(im)
    small_f = small.astype(np.float32) / 255.0
    luma_med = float(np.median(small_f))
    v = small_f.reshape(-1)
    v = v - v.mean()
    std = float(np.sqrt(np.mean(v * v)))
    if std < 1e-4:
        return luma_med, None, True
    return luma_med, (v / std).astype(np.float32), True


def _ncc(a, b):
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    return float(np.mean(a * b))


def detect_groups(paths, time_window=3.0, min_ev=0.7, similarity=0.55):
    """把候选路径按包围曝光规则分组。返回 dict {groups, singles, items}。"""
    valid = [p for p in (paths or []) if isinstance(p, str) and os.path.isfile(p)]
    items = []
    for p in valid:
        meta = _read_shot_meta(p)
        luma, sig, ok = _small_scene(p)
        meta.update({"luma": luma, "sig": sig, "readable": ok})
        meta["t"] = meta.get("time")
        items.append(meta)
    items.sort(key=lambda it: (it["t"] if it["t"] is not None else 0.0,
                               os.path.basename(it["path"]).lower()))
    try:
        time_window = max(0.2, float(time_window))
    except (TypeError, ValueError):
        time_window = 3.0
    try:
        min_ev = max(0.1, float(min_ev))
    except (TypeError, ValueError):
        min_ev = 0.7
    try:
        similarity = max(0.1, min(0.99, float(similarity)))
    except (TypeError, ValueError):
        similarity = 0.55

    raw_groups = []
    singles = []
    cur = []
    for it in items:
        if not it.get("readable") or it.get("sig") is None:
            if cur:
                raw_groups.append(cur)
                cur = []
            singles.append(it["path"])
            continue
        if not cur:
            cur = [it]
            continue
        head = cur[0]
        prev = cur[-1]
        dt_prev = abs((it["t"] or 0) - (prev["t"] or 0))
        dt_span = abs((it["t"] or 0) - (head["t"] or 0))
        ok_time = dt_prev <= time_window and dt_span <= time_window * 1.6
        ok_cam = (not it.get("camera") or not head.get("camera")
                  or it["camera"].lower() == head["camera"].lower())
        ok_sim = _ncc(it["sig"], head["sig"]) >= similarity
        if ok_time and ok_cam and ok_sim and len(cur) < _HDR_MAX:
            cur.append(it)
        else:
            raw_groups.append(cur)
            cur = [it]
    if cur:
        raw_groups.append(cur)

    groups = []
    for g in raw_groups:
        if len(g) < 2:
            singles.extend(it["path"] for it in g)
            continue
        evs = [it.get("ev") for it in g]
        if all(v is not None for v in evs):
            ev_range = max(evs) - min(evs)
            ev_src = "exif"
        else:
            f_evs = [it.get("filename_ev") for it in g]
            if all(v is not None for v in f_evs):
                ev_range = max(f_evs) - min(f_evs)
                ev_src = "filename"
            else:
                lum = [it.get("luma") for it in g if it.get("luma") is not None]
                if len(lum) >= 2:
                    est = [math.log2(max(0.02, v)) for v in lum]
                    ev_range = max(est) - min(est)
                    ev_src = "luma"
                else:
                    ev_range = 0.0
                    ev_src = "none"
        if ev_range < min_ev:
            singles.extend(it["path"] for it in g)
            continue
        # 按曝光从暗到亮给出融合顺序（缺 EV 时用亮度）
        if ev_src == "exif":
            ordered = sorted(g, key=lambda it: it["ev"])
        elif ev_src == "filename":
            ordered = sorted(g, key=lambda it: it["filename_ev"])
        else:
            ordered = sorted(g, key=lambda it: (it.get("luma") if it.get("luma")
                                                is not None else 0.0))
        times = [it["t"] for it in g if it.get("t") is not None]
        groups.append({
            "paths": [it["path"] for it in ordered],
            "count": len(g),
            "evs": [round(float(it["ev"]), 2) if it.get("ev") is not None else None
                    for it in ordered],
            "ev_range": round(float(ev_range), 2),
            "ev_source": ev_src,
            "time_span": round(max(times) - min(times), 2) if len(times) >= 2 else 0.0,
            "camera": next((it.get("camera") for it in g if it.get("camera")), None),
            "similarity": round(min(_ncc(it["sig"], g[0]["sig"]) for it in g[1:]), 3),
        })
    return {"groups": groups, "singles": singles, "items": [
        {"path": it["path"], "time": it.get("time"), "time_src": it.get("time_src"),
         "ev": round(it["ev"], 2) if it.get("ev") is not None else None,
         "camera": it.get("camera"), "luma": round(it["luma"], 4)
         if it.get("luma") is not None else None} for it in items]}


# ── 融合核心 ────────────────────────────────────────────────────────────

def _estimate_alignments(prev_lins, ref_idx, align=True):
    """预览线性图 → (H_prevs, H_fulls, methods, warnings)。"""
    n = len(prev_lins)
    h, w = prev_lins[ref_idx].shape[:2]
    H_prevs = [np.eye(3, dtype=np.float64) for _ in range(n)]
    methods = ["reference" if i == ref_idx else "identity" for i in range(n)]
    warnings = []
    if not align:
        return H_prevs, H_prevs, methods, warnings
    ref_prev = prev_lins[ref_idx]
    ref_disp = _preview_for_alignment(ref_prev)
    for i in range(n):
        if i == ref_idx:
            continue
        src_disp = _preview_for_alignment(prev_lins[i])
        res = image_align.estimate_transform(ref_disp, src_disp, model="auto")
        H_prevs[i] = res["matrix"]
        methods[i] = res.get("method", "identity")
        if res.get("warning"):
            warnings.append(res["warning"])
        elif not res.get("ok"):
            warnings.append(f"第 {i + 1} 张未能可靠对齐（保持原位置）")
    return H_prevs, None, methods, warnings


def _scale_preview_homography(H_prev, full_w, full_h, prev_w, prev_h):
    """预览坐标 H → 全分辨率坐标 H（源和参考同比例缩放）。"""
    sx = prev_w / float(full_w) if full_w else 1.0
    sy = prev_h / float(full_h) if full_h else 1.0
    if abs(sx - sy) > 1e-6:
        # 极端非等比（画幅被意外改变）时按各轴缩放
        S_src = np.diag([sx, sy, 1.0])
        S_dst_inv = np.diag([1.0 / sx, 1.0 / sy, 1.0])
        out = S_dst_inv @ np.asarray(H_prev, dtype=np.float64) @ S_src
        if abs(out[2, 2]) > 1e-12:
            out = out / out[2, 2]
        return out
    return image_align.rescale_homography(H_prev, sx, sx)


def _estimate_scales(prev_lins, H_prevs, ref_idx):
    """按对齐后预览的重叠区亮度中位比估计每帧相对参考的线性曝光倍率。"""
    n = len(prev_lins)
    h, w = prev_lins[ref_idx].shape[:2]
    ref_lin = prev_lins[ref_idx]
    ref_lum = _luma(ref_lin)
    scales = [1.0] * n
    for i in range(n):
        if i == ref_idx:
            continue
        try:
            aligned = image_align.warp_array(prev_lins[i], H_prevs[i],
                                             dsize=(w, h), border_value=0)
            valid = image_align.warp_valid_mask(H_prevs[i], w, h, erode=2)
        except Exception:
            aligned = prev_lins[i]
            valid = np.ones((h, w), dtype=np.uint8)
        lum = _luma(aligned)
        mask = (valid > 0) & (ref_lum > 0.015) & (ref_lum < 0.85) \
            & (lum > 0.015) & (lum < 0.85)
        if int(mask.sum()) >= 40:
            ratio = float(np.median(lum[mask]) / max(np.median(ref_lum[mask]), 1e-6))
        else:
            m2 = (valid > 0) & (lum > 1e-4) & (ref_lum > 1e-4)
            if int(m2.sum()) >= 8:
                ratio = float(np.median(lum[m2]) / max(np.median(ref_lum[m2]), 1e-6))
            else:
                ratio = 1.0
        scales[i] = max(1.0 / 16.0, min(16.0, ratio))
    # 参考帧固定为 1（相对曝光）
    scales[ref_idx] = 1.0
    return scales


def _fuse_tile(frame_tiles, scales, ref_idx, ghost_strength):
    """线性域加权融合一块区域。frame_tiles: [(lin float32, valid uint8), ...]"""
    ref_lin, ref_valid = frame_tiles[ref_idx]
    ref_scale = max(float(scales[ref_idx]), 1e-6)
    ref_lum = _luma(ref_lin)
    ref_rad = ref_lum / ref_scale
    ref_clip = ref_lum >= 0.985
    ref_ok = (ref_valid > 0) & (ref_lum > 0.004)
    acc = np.zeros(ref_lin.shape, dtype=np.float32)
    wacc = np.zeros(ref_lum.shape, dtype=np.float32)
    for idx, (lin, valid) in enumerate(frame_tiles):
        vmask = valid > 0
        if not vmask.any():
            continue
        lum = _luma(lin)
        # 良好曝光权重：显示域 0.5 附近最高（线性域单调，先做 gamma 近似）
        v = np.power(np.clip(lum, 0, 1), np.float32(1.0 / 2.2))
        w = np.exp(-((v - np.float32(0.5)) ** 2) / (2.0 * 0.24 ** 2)).astype(np.float32)
        w *= vmask
        clipped = lum >= 0.985
        w[clipped] *= 0.02
        w[lum < 0.0008] *= 0.15
        scale = max(float(scales[idx]), 1e-6)
        if ghost_strength > 0 and idx != ref_idx:
            rad = lum / scale
            usable = ref_ok & vmask & (~ref_clip) & (~clipped) & (lum > 0.004)
            if usable.any():
                d = np.abs(np.log2((rad + 1e-4) / (ref_rad + 1e-4)))
                lo = 0.35 - 0.15 * ghost_strength
                hi = max(lo + 0.15, 1.4 - 0.6 * ghost_strength)
                t = np.clip((d - lo) / (hi - lo), 0.0, 1.0)
                t = t * t * (3.0 - 2.0 * t)
                gw = np.ones_like(lum)
                gw[usable] = 1.0 - ghost_strength * t[usable]
                w *= gw
        acc += (lin / scale) * w[..., None]
        wacc += w
    out = np.empty_like(acc)
    nz = wacc > 1e-6
    out[nz] = acc[nz] / wacc[nz, None]
    if not nz.all():
        fallback = ref_lin / ref_scale
        out[~nz] = fallback[~nz]
    return out, wacc


def _tone_map_tile(rad, anchor):
    """radiance * anchor → 软肩部 → sRGB 编码 0..1 → 10-bit 量化后的浮点 0..1。"""
    x = np.maximum(rad * np.float32(anchor), 0.0).astype(np.float32)
    knee = np.float32(0.75)
    over = x > knee
    if over.any():
        x[over] = knee + (1.0 - knee) * np.tanh((x[over] - knee) / (1.0 - knee))
    x = np.clip(x, 0.0, 1.0)
    enc = raw_develop.linear_to_srgb(x)
    q10 = np.rint(np.clip(enc, 0.0, 1.0) * _BIT10_MAX).astype(np.float32) / _BIT10_MAX
    return q10


def _pick_reference(prev_lins):
    """选中间曝光：中位亮度最接近全体中位的帧（并列取时间/索引中间）。"""
    meds = [float(np.median(_luma(p))) for p in prev_lins]
    target = float(np.median(meds))
    order = sorted(range(len(meds)), key=lambda i: abs(meds[i] - target))
    return order[0]


def _merge_detailed(paths, dest_dir, align=True, deghost=0.5,
                    cancel_check=None, progress_cb=None, ref_exif=None):
    """核心同步实现；返回 dict（路径/参数/警告）。失败抛 RuntimeError/ValueError。"""
    def _prog(phase, done, total, message=""):
        if progress_cb:
            try:
                progress_cb(phase, done, total, message)
            except Exception:
                pass

    if not paths or len(paths) < _HDR_MIN:
        raise ValueError(f"HDR 至少需要 {_HDR_MIN} 张照片")
    if len(paths) > _HDR_MAX:
        raise ValueError(f"HDR 最多支持 {_HDR_MAX} 张照片（当前 {len(paths)} 张）")
    for p in paths:
        if not os.path.isfile(p):
            raise ValueError(f"文件不存在: {p}")

    # 1) 线性解码
    _prog("decode", 0, len(paths), "decoding")
    arrays, metas = [], []
    for i, p in enumerate(paths):
        if cancel_check and cancel_check():
            raise RuntimeError("cancelled")
        arr, meta = raw_develop.load_linear(p, cancel_check=cancel_check)
        if arr is None:
            raise ValueError(f"无法读取 {os.path.basename(p)}: {meta}")
        arrays.append(arr)
        metas.append(meta)
        _prog("decode", i + 1, len(paths), os.path.basename(p))
    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")
    shape0 = arrays[0].shape
    if any(a.shape != shape0 for a in arrays[1:]):
        dims = ", ".join(f"{a.shape[1]}x{a.shape[0]}" for a in arrays)
        raise ValueError(f"照片尺寸不一致，无法合成 HDR（{dims}）")
    full_h, full_w = shape0[:2]

    # 2) 预览（对齐/曝光估计/参考帧选择）
    prev_lins = [_downscale_linear(a, max_side=1024) for a in arrays]
    ref_idx = _pick_reference(prev_lins)
    H_prevs, _unused, methods, warnings = _estimate_alignments(
        prev_lins, ref_idx, align=align)
    # 重新计算全分辨率矩阵（预览尺寸与全尺寸的比例）
    ph, pw = prev_lins[ref_idx].shape[:2]
    H_fulls = []
    for i in range(len(paths)):
        if i == ref_idx:
            H_fulls.append(np.eye(3, dtype=np.float64))
        else:
            H_fulls.append(_scale_preview_homography(
                H_prevs[i], full_w, full_h, pw, ph))
    scales = _estimate_scales(prev_lins, H_prevs, ref_idx)
    if align and any(m == "identity" for i, m in enumerate(methods)
                     if i != ref_idx):
        if not any("未" in w or "无法" in w for w in warnings):
            warnings.append("部分帧未能匹配特征，已保持原图位置（可能出现重影）")
    if align and not image_align.available():
        warnings.append("OpenCV 不可用，已跳过头动对齐")

    # 3) 预览融合求曝光锚点（让结果自然曝光，而不是过暗/过亮）
    _prog("merge", 0, 1, "computing anchor")
    preview_tiles = []
    for i in range(len(paths)):
        if i == ref_idx:
            pl = prev_lins[i]
            pv = np.ones(pl.shape[:2], dtype=np.uint8)
        else:
            pl = image_align.warp_array(prev_lins[i], H_prevs[i], dsize=(pw, ph),
                                        border_value=0)
            pv = image_align.warp_valid_mask(H_prevs[i], pw, ph, erode=2)
        preview_tiles.append((np.ascontiguousarray(pl, dtype=np.float32), pv))
    rad_prev, wprev = _fuse_tile(preview_tiles, scales, ref_idx, deghost)
    lum_prev = _luma(rad_prev)
    m = (wprev > 0.05) & (lum_prev > 1e-5)
    if int(m.sum()) < 16:
        m = lum_prev > 1e-5
    med_rad = float(np.median(lum_prev[m])) if m.any() else 0.18
    anchor = 0.18 / max(med_rad, 1e-5)
    anchor = max(0.05, min(20.0, anchor))
    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")

    # 4) 全分辨率分块融合 + 10-bit 量化
    out16 = np.empty((full_h, full_w, 3), dtype=np.uint16)
    out8 = np.empty((full_h, full_w, 3), dtype=np.uint8)
    n_tiles = (full_h + _TILE_H - 1) // _TILE_H
    for ti, y0 in enumerate(range(0, full_h, _TILE_H)):
        if cancel_check and cancel_check():
            raise RuntimeError("cancelled")
        y1 = min(full_h, y0 + _TILE_H)
        th = y1 - y0
        frame_tiles = []
        for i in range(len(paths)):
            if i == ref_idx:
                lin = arrays[i][y0:y1].astype(np.float32) / 65535.0
                valid = np.ones((th, full_w), dtype=np.uint8)
            else:
                warped = image_align.warp_roi(
                    arrays[i], H_fulls[i], 0, y0, full_w, th,
                    border_value=0, interpolation=None)
                lin = warped.astype(np.float32) / 65535.0
                if np.allclose(H_fulls[i], np.eye(3), atol=1e-10):
                    valid = np.ones((th, full_w), dtype=np.uint8)
                else:
                    valid = image_align.warp_mask_roi(
                        H_fulls[i], 0, y0, full_w, th,
                        full_w=full_w, full_h=full_h, erode=2)
            frame_tiles.append((np.ascontiguousarray(lin, dtype=np.float32), valid))
        rad_tile, _wa = _fuse_tile(frame_tiles, scales, ref_idx, deghost)
        q = _tone_map_tile(rad_tile, anchor)
        out16[y0:y1] = np.rint(q * _TIFF16_MAX).astype(np.uint16)
        out8[y0:y1] = np.rint(q * 255.0).astype(np.uint8)
        _prog("merge", ti + 1, n_tiles, f"tile {ti + 1}/{n_tiles}")

    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")
    # 5) 落盘（绝不覆盖）
    dest_dir = dest_dir or os.path.dirname(paths[0])
    os.makedirs(dest_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(paths[0]))[0]
    base = _unique_hdr_base(dest_dir, stem)
    tif_path = os.path.join(dest_dir, base + ".tif")
    jpg_path = os.path.join(dest_dir, base + ".jpg")
    _prog("write", 0, 1, "writing")
    try:
        import tifffile
        tifffile.imwrite(tif_path, out16, photometric="rgb")
    except Exception as e:
        raise RuntimeError(f"写入 16-bit TIFF 失败: {e}")
    if ref_exif is None:
        exif_bytes = metas[ref_idx].get("exif") or b""
        if not exif_bytes:
            try:
                with Image.open(paths[ref_idx]) as im:
                    exif_bytes = im.info.get("exif") or b""
            except Exception:
                exif_bytes = b""
    else:
        exif_bytes = ref_exif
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
    _prog("write", 1, 1, "done")
    send_log(f"HDR merged: {len(paths)} -> {tif_path} (10-bit, align={align}, "
             f"deghost={deghost:.2f})", "info")
    return {
        "ok": True,
        "path": jpg_path,
        "preview_path": jpg_path,
        "tiff_path": tif_path,
        "bit_depth": 10,
        "width": full_w,
        "height": full_h,
        "count": len(paths),
        "aligned": bool(align and any(m != "identity" for i, m in enumerate(methods)
                                      if i != ref_idx)),
        "align_methods": methods,
        "deghost": round(float(deghost), 2),
        "scales": [round(float(s), 4) for s in scales],
        "reference": paths[ref_idx],
        "reference_index": ref_idx,
        "anchor": round(float(anchor), 4),
        "warnings": warnings,
        "engine": "linear-10bit",
    }


# ── 命令层 ──────────────────────────────────────────────────────────────

def _emit_hdr_progress(task_id, payload):
    try:
        data = dict(payload or {})
        if task_id:
            data["task_id"] = task_id
        send_event("hdr_merge_progress", data, noblock=True)
    except Exception:
        pass


@command("detect_bracket_groups", "editor",
         "[合成] 自动识别包围曝光组：按拍摄时间窗、同相机、画面相似度与曝光差"
         "（EXIF EV 或亮度）把 2–7 张不同曝光照片分组。只读。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "time_window": {"type": "number", "description": "时间窗秒数，默认 3"},
             "min_ev": {"type": "number", "description": "最小曝光差 EV，默认 0.7"},
             "similarity": {"type": "number", "description": "场景相似度阈值 0-1，默认 0.55"}},
          "required": ["paths"], "additionalProperties": False})
def handle_detect_bracket_groups(params):
    paths = params.get("paths") or []
    if not isinstance(paths, list) or not paths:
        return {"error": "缺少 paths"}
    try:
        res = detect_groups(
            paths,
            time_window=params.get("time_window", 3.0),
            min_ev=params.get("min_ev", 0.7),
            similarity=params.get("similarity", 0.55))
        return {"ok": True, **res}
    except Exception as e:
        return {"error": f"包围曝光识别失败: {e}"}


@command("merge_hdr", "editor",
         "[合成] 曝光包围 HDR 合成（10-bit）：自动对齐、去鬼影、线性域融合；"
         "输出 <stem>_hdr.tif（16-bit 容器/10-bit 精度）+ <stem>_hdr.jpg 预览，绝不覆盖。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                        "description": "2-7 张同场景不同曝光的照片（支持 RAW）"},
             "dest_dir": {"type": "string", "description": "输出目录，默认首图所在目录"},
             "align": {"type": "boolean", "description": "自动对齐（手持建议开，默认 true）"},
             "deghost": {"description": "去鬼影强度：false/true 或 0-100（默认 50）"},
             "bit_depth": {"type": "integer", "description": "输出位深，仅支持 10"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": ["paths"], "additionalProperties": False},
         agent_tool=True)
def handle_merge_hdr(params):
    paths = params.get("paths") or []
    if not isinstance(paths, list) or len(paths) < _HDR_MIN:
        return {"error": f"HDR 至少需要 {_HDR_MIN} 张有效照片"}
    for p in paths:
        if not isinstance(p, str) or not os.path.isfile(p):
            return {"error": f"文件不存在: {p}"}
    if len(paths) > _HDR_MAX:
        return {"error": f"HDR 最多支持 {_HDR_MAX} 张照片"}
    bd = params.get("bit_depth")
    if bd is not None and int(bd or 0) != 10:
        return {"error": "当前仅支持 10-bit HDR 输出"}
    dest_dir = str(params.get("dest_dir") or "").strip() or os.path.dirname(paths[0])
    align = bool(params.get("align", True))
    deghost = _normalize_deghost(params.get("deghost"))
    task_id = str(params.get("task_id") or "")
    try:
        def _cb(phase, done, total, message=""):
            _emit_hdr_progress(task_id, {
                "phase": phase, "done": done, "total": total, "message": message})
        res = _merge_detailed(
            paths, dest_dir, align=align, deghost=deghost,
            cancel_check=(lambda: task_cancel.is_cancelled(task_id)) if task_id else None,
            progress_cb=_cb)
        return res
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "cancelled", "cancelled": True}
        return {"error": f"HDR 合成失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        send_log(f"merge_hdr failed: {e}", "error")
        return {"error": f"HDR 合成失败: {e}"}


@command("merge_hdr_batch", "editor",
         "[合成] 批量 HDR：对多组包围曝光逐组合成（可自动识别分组），带进度/取消。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"},
                        "description": "全部候选照片（auto_group=true 时自动识别分组）"},
             "groups": {"type": "array", "items": {"type": "object"},
                        "description": "[{paths:[...]}] 手动/已识别分组；给了 groups 则忽略 paths"},
             "dest_dir": {"type": "string", "description": "输出目录，默认各首图目录"},
             "align": {"type": "boolean", "description": "自动对齐，默认 true"},
             "deghost": {"description": "去鬼影强度，默认 50"},
             "time_window": {"type": "number", "description": "自动分组时间窗秒数"},
             "min_ev": {"type": "number", "description": "自动分组最小曝光差 EV"},
             "task_id": {"type": "string", "description": "可取消任务 id"}},
          "required": [], "additionalProperties": False},
         destructive=True)
def handle_merge_hdr_batch(params):
    groups_raw = params.get("groups")
    task_id = str(params.get("task_id") or "")
    align = bool(params.get("align", True))
    deghost = _normalize_deghost(params.get("deghost"))
    dest_dir = str(params.get("dest_dir") or "").strip()

    def _cancelled():
        return bool(task_id and task_cancel.is_cancelled(task_id))

    _emit_hdr_progress(task_id, {"phase": "group", "done": 0, "total": 1})
    if groups_raw is None:
        paths = params.get("paths") or []
        if not isinstance(paths, list) or not paths:
            return {"error": "缺少 paths 或 groups"}
        det = detect_groups(paths,
                            time_window=params.get("time_window", 3.0),
                            min_ev=params.get("min_ev", 0.7))
        if not det["groups"]:
            return {"error": "没有识别到包围曝光组（需要至少 2 张同场景、不同曝光、时间相近的照片）"}
        groups = [g["paths"] for g in det["groups"]]
    else:
        groups = []
        if not isinstance(groups_raw, list):
            return {"error": "groups 必须是数组"}
        for g in groups_raw:
            ps = g.get("paths") if isinstance(g, dict) else g
            if isinstance(ps, list) and ps:
                groups.append(ps)
        if not groups:
            return {"error": "没有可合成的分组"}
    total = len(groups)
    results, failed = [], []
    cancelled = False
    for gi, gpaths in enumerate(groups):
        if _cancelled():
            cancelled = True
            break
        _emit_hdr_progress(task_id, {"phase": "group", "done": gi, "total": total,
                                     "group": gi + 1})
        dd = dest_dir or os.path.dirname(gpaths[0])
        try:
            def _tile_cb(phase, done, n, msg, _gi=gi):
                if phase in ("merge",):
                    _emit_hdr_progress(task_id, {
                        "phase": "merge", "group": _gi + 1, "groups": total,
                        "done": done, "total": n, "message": msg})
            res = _merge_detailed(
                gpaths, dd, align=align, deghost=deghost,
                cancel_check=_cancelled if task_id else None,
                progress_cb=_tile_cb)
            res["group_index"] = gi + 1
            results.append(res)
        except RuntimeError as e:
            if str(e) == "cancelled":
                cancelled = True
                break
            failed.append({"paths": gpaths, "error": str(e)})
            send_log(f"HDR batch group {gi + 1} failed: {e}", "warn")
        except Exception as e:
            failed.append({"paths": gpaths, "error": str(e)})
            send_log(f"HDR batch group {gi + 1} failed: {e}", "warn")
        _emit_hdr_progress(task_id, {"phase": "group", "done": gi + 1,
                                     "total": total, "group": gi + 1})
    if task_id:
        task_cancel.clear(task_id)
    _emit_hdr_progress(task_id, {"phase": "done", "done": len(results),
                                 "total": total, "cancelled": cancelled,
                                 "failed": len(failed)})
    send_log(f"HDR 批量{cancelled and '（已取消）' or ''}: "
             f"{len(results)} 组成功 / {len(failed)} 组失败",
             "info" if not failed and not cancelled else "warn")
    return {"ok": True, "cancelled": cancelled, "processed": len(results),
            "failed": len(failed), "results": results,
            "failed_groups": failed[:20], "total_groups": total}




def _load_preview_lins(paths, max_side=1024, cancel_check=None):
    """仅解码小图（RAW 用 half_size）供快速 HDR 预览；不写任何文件。"""
    prev_lins = []
    for p in paths:
        if cancel_check and cancel_check():
            raise RuntimeError("cancelled")
        ext = os.path.splitext(p)[1].lower()
        if raw_develop.AVAILABLE and ext in raw_develop.RAW_EXTS:
            arr, meta = raw_develop.decode_linear(p, cancel_check=cancel_check,
                                                 half_size=True)
            if arr is None:
                raise ValueError(f"无法读取 {os.path.basename(p)}: {meta}")
            lin = _downscale_linear(arr, max_side=max_side)
        else:
            img, _exif = raw_develop._pil_load_rgb(p)
            w, h = img.size
            s = min(1.0, float(max_side) / float(max(w, h))) if max(w, h) else 1.0
            if s < 1.0:
                img = img.resize((max(16, int(round(w * s))),
                                  max(16, int(round(h * s)))), Image.LANCZOS)
            arr8 = np.asarray(img, dtype=np.uint8)
            lin = raw_develop.srgb_to_linear(arr8.astype(np.float32) / 255.0)
        prev_lins.append(np.ascontiguousarray(lin, dtype=np.float32))
    if not prev_lins:
        raise ValueError("没有可预览的照片")
    shape0 = prev_lins[0].shape
    if any(p.shape != shape0 for p in prev_lins[1:]):
        raise ValueError("照片尺寸不一致，无法合成 HDR")
    return prev_lins


def _preview_fuse(prev_lins, ref_idx, align=True, deghost=0.5, cancel_check=None):
    """小图对齐+融合+锚点；返回 (rad, wacc, anchor, methods, warnings, scales)。"""
    h, w = prev_lins[ref_idx].shape[:2]
    H_prevs, _unused, methods, warnings = _estimate_alignments(
        prev_lins, ref_idx, align=align)
    scales = _estimate_scales(prev_lins, H_prevs, ref_idx)
    tiles = []
    for i in range(len(prev_lins)):
        if i == ref_idx:
            pl = prev_lins[i]
            pv = np.ones((h, w), dtype=np.uint8)
        else:
            pl = image_align.warp_array(prev_lins[i], H_prevs[i], (w, h),
                                        border_value=0)
            pv = image_align.warp_valid_mask(H_prevs[i], w, h, erode=2)
        tiles.append((np.ascontiguousarray(pl, dtype=np.float32), pv))
    rad, wacc = _fuse_tile(tiles, scales, ref_idx, deghost)
    lum = _luma(rad)
    m = (wacc > 0.05) & (lum > 1e-5)
    if int(m.sum()) < 16:
        m = lum > 1e-5
    med = float(np.median(lum[m])) if m.any() else 0.18
    anchor = max(0.05, min(20.0, 0.18 / max(med, 1e-5)))
    return rad, wacc, anchor, methods, warnings, scales


def preview_merge(paths, align=True, deghost=0.5, task_id=""):
    """快速低分辨率 HDR 预览 → data URL（不写文件）。"""
    if not isinstance(paths, list) or len(paths) < _HDR_MIN:
        raise ValueError(f"HDR 至少需要 {_HDR_MIN} 张照片")
    if len(paths) > _HDR_MAX:
        raise ValueError(f"HDR 最多支持 {_HDR_MAX} 张照片")
    for p in paths:
        if not isinstance(p, str) or not os.path.isfile(p):
            raise ValueError(f"文件不存在: {p}")
    cancel = (lambda: task_cancel.is_cancelled(task_id)) if task_id else None
    try:
        prev_lins = _load_preview_lins(paths, max_side=900, cancel_check=cancel)
        ref_idx = _pick_reference(prev_lins)
        rad, wacc, anchor, methods, warnings, scales = _preview_fuse(
            prev_lins, ref_idx, align=align, deghost=deghost, cancel_check=cancel)
        if cancel and cancel():
            raise RuntimeError("cancelled")
        q = _tone_map_tile(rad, anchor)
        arr8 = np.rint(np.clip(q, 0, 1) * 255.0).astype(np.uint8)
        img = Image.fromarray(arr8, "RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=86)
        import base64
        data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    finally:
        if task_id:
            task_cancel.clear(task_id)
    return {
        "ok": True,
        "preview": data,
        "width": img.size[0],
        "height": img.size[1],
        "count": len(paths),
        "bit_depth": 10,
        "align_methods": methods,
        "aligned": bool(align and any(m != "identity" for i, m in enumerate(methods)
                                      if i != ref_idx)),
        "deghost": round(float(deghost), 2),
        "scales": [round(float(s), 4) for s in scales],
        "reference_index": ref_idx,
        "warnings": warnings,
        "engine": "linear-10bit-preview",
    }


@command("merge_hdr_preview", "editor",
         "[合成] HDR 快速低分辨率预览（不写文件）：返回对齐/去鬼影后的 JPEG data URL。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "align": {"type": "boolean"},
             "deghost": {"description": "去鬼影强度：false/true 或 0-100"},
             "task_id": {"type": "string"}},
          "required": ["paths"], "additionalProperties": False})
def handle_merge_hdr_preview(params):
    paths = params.get("paths") or []
    try:
        return preview_merge(paths,
                             align=bool(params.get("align", True)),
                             deghost=_normalize_deghost(params.get("deghost")),
                             task_id=str(params.get("task_id") or ""))
    except RuntimeError as e:
        if str(e) == "cancelled":
            return {"error": "cancelled", "cancelled": True}
        return {"error": f"HDR 预览失败: {e}"}
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        send_log(f"merge_hdr_preview failed: {e}", "error")
        return {"error": f"HDR 预览失败: {e}"}


def register_handlers():
    command_registry.register_all()
    send_log("hdr_merge module loaded (IPC via command_registry)", "info")
