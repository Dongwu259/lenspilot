"""render_float.py — 0.15.0 float32 渲染管线（16-bit 导出）

画布：float32 HxWx3，sRGB 编码显示域 [0,1]；与 editor_render._apply_pixel
保持同一阶段顺序与公式语义（见 photo_s/float_ops.py），不经过 8-bit 量化。
8-bit 预览/导出仍走 editor_render 旧路径；两路径由 parity 测试约束。

入口：
  decode_float(path, edits) -> (arr, src_w, src_h, meta)
  apply_geometry_float(arr, edits, focal_mm=None)
  apply_pixel_float(arr, edits)
  render_float(path, edits) -> (arr, meta)
  render_export_float(path, edits, max_edge=0, output_sharpen=None,
                      watermark=None, color_space="srgb") -> (arr, info)
"""

import os

import numpy as np
from PIL import Image, ImageOps

import raw_develop
from photo_s import float_ops as fo


class OperationCancelled(Exception):
    pass


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise OperationCancelled()


# ── 解码 ─────────────────────────────────────────────────────────────────────

def _load_nonraw_float(path):
    """非 RAW → (float32 RGB 0..1, meta info)。16-bit TIFF/PNG 保留 16-bit 输入精度。"""
    ext = os.path.splitext(str(path))[1].lower()
    info = {}
    arr = None
    if ext in (".tif", ".tiff"):
        try:
            import tifffile
            t = tifffile.imread(path)
            if t.ndim == 3 and t.shape[2] >= 3:
                a = t[..., :3]
                if a.dtype == np.uint16:
                    arr = a.astype(np.float32) / 65535.0
                elif a.dtype == np.uint8:
                    arr = a.astype(np.float32) / 255.0
                elif np.issubdtype(a.dtype, np.floating):
                    arr = np.clip(a.astype(np.float32), 0.0, 1.0)
        except Exception:
            arr = None
    if arr is None:
        with Image.open(path) as im:
            im.load()
            try:
                info = dict(im.info)
            except Exception:
                info = {}
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            if im.mode == "L":
                a = np.asarray(im, dtype=np.float32) / 255.0
                arr = np.repeat(a[..., None], 3, axis=2)
            else:
                arr = np.asarray(im, dtype=np.float32) / 255.0
    else:
        # 16-bit TIFF 也读取 EXIF（若 PIL 能打开）供 ICC/EXIF 保留
        try:
            with Image.open(path) as im:
                info = dict(im.info)
        except Exception:
            pass
    try:
        from perspective_fix import read_focal_mm
        f = read_focal_mm(path)
        if f:
            info["lp_focal_mm"] = f
    except Exception:
        pass
    return np.ascontiguousarray(arr, dtype=np.float32), info


def decode_float(path, edits=None):
    """路径 → (float32 RGB 0..1, src_w, src_h, meta)。

    RAW 走 raw_develop.develop_raw_float（DCP/开发参数在 Phase 3 接入）；
    失败回退返回 (None, 0, 0, meta)。"""
    edits = edits or {}
    if raw_develop.AVAILABLE and raw_develop.is_raw(path):
        arr, meta = raw_develop.develop_raw_float(path, edits.get("develop"))
        if arr is not None:
            h, w = arr.shape[:2]
            meta = dict(meta or {})
            # focal 供透视
            try:
                from perspective_fix import read_focal_mm
                f = read_focal_mm(path)
                if f:
                    meta["lp_focal_mm"] = f
            except Exception:
                pass
            return arr, w, h, meta
        # RAW 解码失败：回退内嵌预览（8-bit 精度）与旧行为一致
        try:
            from model_loader import _load_image_rgb
            img = _load_image_rgb(path)
            if img is not None:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                a = np.asarray(img, dtype=np.float32) / 255.0
                return np.ascontiguousarray(a), img.size[0], img.size[1], {"fallback": True}
        except Exception:
            pass
        return None, 0, 0, {"error": str(meta)}
    try:
        arr, info = _load_nonraw_float(path)
    except Exception as e:
        return None, 0, 0, {"error": f"{type(e).__name__}: {e}"}
    h, w = arr.shape[:2]
    return arr, w, h, info


# ── 几何 ────────────────────────────────────────────────────────────────────

def _rotate_pil_float(arr, pil_angle_deg):
    """用 PIL F 模式逐通道旋转，几何/尺寸与 PIL RGB.rotate 完全一致，保留 float。"""
    outs = []
    for c in range(3):
        im = Image.fromarray(np.ascontiguousarray(arr[..., c], dtype=np.float32),
                             mode="F")
        rot = im.rotate(float(pil_angle_deg), expand=True,
                        resample=Image.BICUBIC, fillcolor=0.0)
        outs.append(np.asarray(rot, dtype=np.float32))
    return np.stack(outs, axis=-1)


def _apply_perspective_float(arr, persp, focal_mm=None):
    try:
        import cv2
        from perspective_fix import (normalize_perspective, is_perspective_active,
                                     _homography_for_persp, auto_crop_rect)
    except Exception:
        return arr
    p = normalize_perspective(persp)
    if not p or not is_perspective_active(p):
        return arr
    h, w = arr.shape[:2]
    if w < 2 or h < 2:
        return arr
    try:
        H = _homography_for_persp(p, w, h, focal_mm)
        rect = auto_crop_rect(w, h, p, focal_mm=focal_mm)
        if p["auto_crop"] and rect is not None:
            x0, y0, x1, y1 = rect
            cw, ch = x1 - x0, y1 - y0
            if cw < 2 or ch < 2:
                return arr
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
        return out.astype(np.float32, copy=False)
    except Exception:
        return arr


def apply_geometry_float(arr, edits, focal_mm=None):
    """旋转/翻转 → rotate_deg → perspective → crop（与旧几何段同序）。"""
    e = edits or {}
    img = arr
    rot = e.get("rotation", 0)
    if rot == 90:
        img = np.rot90(img, 3, axes=(0, 1))
    elif rot == 180:
        img = np.rot90(img, 2, axes=(0, 1))
    elif rot == 270:
        img = np.rot90(img, 1, axes=(0, 1))
    if e.get("flip_h"):
        img = img[:, ::-1, :]
    if e.get("flip_v"):
        img = img[::-1, :, :]
    img = np.ascontiguousarray(img)

    rdeg = e.get("rotate_deg", 0) or 0
    if abs(float(rdeg)) > 0.01:
        try:
            # apply_rotate(degrees) 调 img.rotate(-degrees)（正 = 顺时针）
            img = _rotate_pil_float(img, -float(rdeg))
        except Exception:
            pass

    persp = e.get("perspective")
    if isinstance(persp, dict):
        img = _apply_perspective_float(img, persp, focal_mm=focal_mm)

    crop = e.get("crop")
    if crop and len(crop) == 4:
        try:
            x, y, w, h = int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3])
            if w > 0 and h > 0:
                img = img[max(0, y):y + h, max(0, x):x + w, :]
        except (ValueError, TypeError):
            pass
    return np.ascontiguousarray(img)


# ── 像素段 ──────────────────────────────────────────────────────────────────

def apply_pixel_float(arr, edits, cancel_check=None):
    e = edits or {}
    img = np.asarray(arr, dtype=np.float32)
    dev_active = isinstance(e.get("develop"), dict)
    _check_cancel(cancel_check)

    op = e.get("optics_profile")
    if isinstance(op, dict):
        img = fo.optics_profile(img, op)
    optics = e.get("optics")
    if isinstance(optics, dict):
        img = fo.optics_legacy(img, optics)
    dfr = e.get("defringe")
    if isinstance(dfr, dict) and (float(dfr.get("purple") or 0) > 0.01
                                  or float(dfr.get("green") or 0) > 0.01):
        img = fo.defringe(img, float(dfr.get("purple") or 0),
                          float(dfr.get("green") or 0))

    auto_tone = e.get("auto_tone")
    if isinstance(auto_tone, dict) and auto_tone.get("options"):
        try:
            img = fo.apply_auto_tone(img, auto_tone)
        except Exception:
            pass

    ev = float(e.get("exposure", 0.0) or 0.0)
    if not dev_active and abs(ev) > 1e-3:
        img = fo.exposure(img, ev)
    ct = float(e.get("contrast", 1.0) if e.get("contrast") is not None else 1.0)
    if abs(ct - 1.0) > 1e-3:
        img = fo.contrast(img, ct)
    sat = float(e.get("saturation", 1.0) if e.get("saturation") is not None else 1.0)
    if abs(sat - 1.0) > 1e-3:
        img = fo.saturation(img, sat)
    warmth = float(e.get("warmth", 0.0) or 0.0)
    if not dev_active and abs(warmth) > 1e-3:
        img = fo.warmth(img, warmth)
    sh = float(e.get("shadows", 0.0) or 0.0)
    hl = float(e.get("highlights", 0.0) or 0.0)
    if abs(sh) > 1e-3 or abs(hl) > 1e-3:
        img = fo.shadows_highlights(img, sh, hl)
    wb = float(e.get("whites", 0.0) or 0.0)
    bb = float(e.get("blacks", 0.0) or 0.0)
    if abs(wb) > 1e-3 or abs(bb) > 1e-3:
        img = fo.whites_blacks(img, wb, bb)

    shd = e.get("sharpen")
    if isinstance(shd, dict) and float(shd.get("amount") or 0.0) > 1e-3:
        img = fo.sharpen(
            img, amount=float(shd.get("amount") or 0.0),
            radius=float(shd.get("radius") if shd.get("radius") is not None else 1.0),
            detail=float(shd.get("detail") if shd.get("detail") is not None else 25.0),
            masking=float(shd.get("masking") or 0.0))
    else:
        sharp = float(e.get("sharpness", 0.0) or 0.0)
        if sharp > 1e-3:
            img = fo.legacy_sharpness(img, sharp)
    _check_cancel(cancel_check)

    try:
        lc = str(e.get("log_curve", "") or "").strip()
        if lc:
            img = fo.log_curve(img, lc)
    except Exception:
        pass
    try:
        lf = str(e.get("lut_file", "") or "").strip()
        if lf and os.path.exists(lf):
            img = fo.lut(img, lf)
    except Exception:
        pass
    try:
        wb_ref = str(e.get("wb_reference", "") or "").strip()
        wb_temp = e.get("wb_temp", 0) or 0
        wb_tint = e.get("wb_tint", 0) or 0
        if wb_ref or (not dev_active and (wb_temp or wb_tint)):
            img = fo.white_balance(img, reference=wb_ref or None,
                                   temp=float(wb_temp) if (not dev_active and wb_temp) else None,
                                   tint=float(wb_tint) if not dev_active else 0.0)
    except Exception:
        pass
    try:
        if e.get("grayscale") or e.get("sepia"):
            img = fo.tone_adjustments(img, grayscale=bool(e.get("grayscale")),
                                      sepia=bool(e.get("sepia")))
    except Exception:
        pass
    try:
        cal = e.get("calibration")
        if cal and isinstance(cal, dict):
            img = fo.calibration(img, cal)
    except Exception:
        pass
    _check_cancel(cancel_check)

    try:
        lv = e.get("levels")
        if lv and len(lv) >= 2:
            img = fo.levels(img, lv[0], lv[1], lv[2] if len(lv) > 2 else 1.0)
    except Exception:
        pass
    try:
        cv = e.get("curves")
        if cv and isinstance(cv, dict):
            img = fo.curves(img, cv)
    except Exception:
        pass
    try:
        cl = float(e.get("clarity", 0.0) or 0.0)
        if abs(cl) > 1e-3:
            img = fo.clarity(img, cl)
    except Exception:
        pass
    try:
        tx = float(e.get("texture", 0.0) or 0.0)
        if abs(tx) > 1e-3:
            img = fo.texture(img, tx)
    except Exception:
        pass
    try:
        dh = float(e.get("dehaze", 0.0) or 0.0)
        if abs(dh) > 1e-3:
            img = fo.dehaze(img, dh)
    except Exception:
        pass
    try:
        vb = float(e.get("vibrance", 0.0) or 0.0)
        if abs(vb) > 1e-3:
            img = fo.vibrance(img, vb)
    except Exception:
        pass
    try:
        hsl = e.get("hsl")
        if hsl and isinstance(hsl, dict):
            img = fo.hsl(img, hsl)
    except Exception:
        pass
    try:
        cg = e.get("color_grading")
        if cg and isinstance(cg, dict):
            img = fo.color_grading(img, cg.get("shadows"), cg.get("midtones"),
                                   cg.get("highlights"))
    except Exception:
        pass
    try:
        cw = e.get("color_wheels")
        if cw and isinstance(cw, dict):
            img = fo.color_wheels(img, cw)
    except Exception:
        pass
    try:
        pcv = e.get("point_color")
        if pcv:
            from photo_s.grade import parse_point_color_targets
            targets = parse_point_color_targets(pcv)
            if targets:
                img = fo.point_color(img, targets)
    except Exception:
        pass
    _check_cancel(cancel_check)

    try:
        nr = e.get("noise_reduction")
        nr_active = (isinstance(nr, dict) and (
            float(nr.get("luminance") or 0.0) > 1e-3
            or float(nr.get("color") or 0.0) > 1e-3))
        if nr_active:
            img = fo.noise_reduction(img, nr)
        else:
            dn = float(e.get("denoise", 0) or 0)
            if dn > 0:
                img = fo.denoise_legacy(img, dn)
    except Exception:
        pass
    try:
        if e.get("auto_levels"):
            img = fo.auto_levels(img)
    except Exception:
        pass
    try:
        spots = e.get("spots")
        redeye = e.get("redeye")
        if (spots and isinstance(spots, list)) or (redeye and isinstance(redeye, list)):
            img = fo.spots(img, spots, redeye)
    except Exception:
        pass
    _check_cancel(cancel_check)
    try:
        masks = e.get("masks")
        if masks and isinstance(masks, list):
            img = fo.masks(img, masks)
    except Exception:
        pass
    _check_cancel(cancel_check)

    try:
        vg = e.get("vignette")
        if vg and len(vg) >= 1 and abs(float(vg[0])) > 1e-3:
            img = fo.vignette(img, float(vg[0]),
                              float(vg[1]) if len(vg) > 1 else 0.5,
                              float(vg[2]) if len(vg) > 2 else 0.5)
    except Exception:
        pass
    try:
        gr = e.get("grain")
        if gr and len(gr) >= 1 and abs(float(gr[0])) > 1e-3:
            img = fo.grain(img, float(gr[0]),
                           float(gr[1]) if len(gr) > 1 else 1.0)
    except Exception:
        pass
    _check_cancel(cancel_check)
    try:
        ae = float(e.get("auto_exposure", 0) or 0)
        if ae:
            img = fo.auto_exposure(img, ae)
    except Exception:
        pass
    try:
        if e.get("auto_straighten"):
            # 用旧检测器在 8-bit 亮度视图上检测角度，再对 float 画布做相同旋转
            from photo_s.straighten import detect_horizon_angle
            base8 = np.clip(np.rint(img * 255.0), 0, 255).astype(np.uint8)
            angle = detect_horizon_angle(Image.fromarray(base8, "RGB"))
            if angle is not None and abs(angle) >= 0.05:
                img = _rotate_pil_float(img, float(angle))
    except Exception:
        pass
    _check_cancel(cancel_check)
    return np.clip(img, 0.0, 1.0).astype(np.float32, copy=False)


def render_float(path, edits, cancel_check=None):
    edits = edits or {}
    arr, sw, sh, meta = decode_float(path, edits)
    if arr is None:
        raise ValueError(str((meta or {}).get("error") or "Failed to load image"))
    _check_cancel(cancel_check)
    focal = (meta or {}).get("lp_focal_mm")
    geom = apply_geometry_float(arr, edits, focal_mm=focal)
    _check_cancel(cancel_check)
    out = apply_pixel_float(geom, edits, cancel_check=cancel_check)
    return out, meta


def quantize16(arr):
    return np.clip(np.rint(np.asarray(arr, dtype=np.float32) * 65535.0),
                   0, 65535).astype(np.uint16)


def _resize_float(arr, max_edge):
    try:
        max_edge = int(max_edge or 0)
    except (TypeError, ValueError):
        max_edge = 0
    h, w = arr.shape[:2]
    if not max_edge or max(w, h) <= max_edge:
        return arr
    scale = max_edge / float(max(w, h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    try:
        import cv2
        return cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
    except Exception:
        outs = []
        for c in range(3):
            im = Image.fromarray(np.ascontiguousarray(arr[..., c], np.float32), "F")
            im = im.resize((nw, nh), Image.LANCZOS)
            outs.append(np.asarray(im, np.float32))
        return np.stack(outs, -1)


def _apply_watermark_float(arr, wm):
    if not wm:
        return arr
    try:
        base8 = np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
        out = Image.fromarray(base8, "RGB")
        wm_type = str(wm.get("type") or ("image" if wm.get("path") else "text")).lower()
        position = str(wm.get("position") or "BOTTOM_RIGHT")
        opacity = max(1, min(100, int(wm.get("opacity") or 60)))
        margin = max(8, round(min(out.size) * 0.02))
        if wm_type == "image" and wm.get("path"):
            from photo_s.watermark import apply_image_watermark
            logo = str(wm["path"])
            if not os.path.isfile(logo):
                return arr
            scale = max(3, min(60, int(wm.get("scale") or 15)))
            out = apply_image_watermark(out, logo, position=position,
                                        scale=scale, opacity=opacity, margin=margin)
        elif wm.get("text"):
            from photo_s.watermark import apply_text_watermark
            font_size = max(18, round(min(out.size) * 0.028))
            out = apply_text_watermark(out, str(wm["text"]), position=position,
                                       font_size=font_size, opacity=opacity,
                                       margin=round(font_size * 0.8))
        else:
            return arr
        out8 = np.asarray(out.convert("RGB"), dtype=np.uint8)
        delta = (out8.astype(np.float32) - base8.astype(np.float32)) / 255.0
        return np.clip(arr + delta, 0.0, 1.0).astype(np.float32, copy=False)
    except Exception:
        return arr


def render_export_float(path, edits, max_edge=0, output_sharpen=None,
                        watermark=None, color_space="srgb",
                        cancel_check=None):
    """16-bit 导出路径：render_float → float resize → 输出锐化 → 色彩管理 →
    水印 → (float 数组, info)。色彩空间转换在 color_profiles（Phase 2）扩展。"""
    arr, info = render_float(path, edits, cancel_check=cancel_check)
    arr = _resize_float(arr, max_edge)
    if output_sharpen:
        try:
            amt = float(output_sharpen.get("amount") or 0.0)
            media = str(output_sharpen.get("media") or "screen").lower()
            factor = {"screen": 1.0, "matte": 1.25, "glossy": 0.8}.get(media, 1.0)
            if amt > 1e-3:
                arr = fo.export_sharpen(arr, amount=min(2.5, amt * factor))
        except Exception:
            pass
    # 色彩空间转换（Phase 2 接入 color_profiles；当前仅 sRGB/original 透传）
    try:
        if color_space and color_space not in ("srgb", "original"):
            from color_profiles import convert_float
            arr, _icc = convert_float(arr, color_space)
    except Exception:
        pass
    if watermark:
        arr = _apply_watermark_float(arr, watermark)
    return np.clip(arr, 0.0, 1.0).astype(np.float32, copy=False), (info or {})
