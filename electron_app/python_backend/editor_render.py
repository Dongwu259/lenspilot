"""editor_render.py — 编辑器渲染引擎（P3-9 自 photo_editor.py 拆出）

编辑参数默认值 + 非破坏性渲染管线（几何段/像素段）+ sidecar 读写 +
P1-2 预览分级缓存（解码层/几何层 LRU）。纯引擎：不含任何 IPC 命令
（命令层见 photo_editor.py，经 command_registry 登记并 re-export 本模块）。
"""

import os
import json
import io
import base64
import threading
from PIL import Image, ImageEnhance, ImageFilter
import numpy as np

from model_loader import _load_image_rgb
import raw_develop          # RAW 原生解码（demosaic 开发段；缺失时自动回退内嵌预览）
import preview_cache        # 0.16.0 预览缓存暂存（L2 磁盘缓存）
from service import send_log

_PV_BUCKET = 1280           # 常规预览统一渲染/暂存桶（像素段本来就在 1280 基图上做）


def _load_edit_base(path, edits=None, max_side=None):
    """编辑链路的解码入口。→ (PIL.Image, src_w, src_h)

    RAW 文件走 raw_develop 的 demosaic 开发段（开发域 WB/曝光/高光恢复，参数取
    edits["develop"]），src_w/src_h = 开发后全尺寸（crop 坐标基准）；其余文件维持
    model_loader（内嵌预览/直解）——评分与 auto-tone 预测基线不受影响。
    开发失败自动回退内嵌预览路径。"""
    if raw_develop.AVAILABLE and raw_develop.is_raw(path):
        img, meta = raw_develop.develop_raw(path, (edits or {}).get("develop"),
                                            max_side=max_side)
        if img is not None:
            _attach_focal(img, path)
            if isinstance(meta, dict) and meta.get("width"):
                return img, int(meta["width"]), int(meta["height"])
            return img, img.size[0], img.size[1]
    img = _load_image_rgb(path)
    if img is None:
        return None, 0, 0
    _attach_focal(img, path)
    return img, img.size[0], img.size[1]


def _attach_focal(img, path):
    """把 EXIF 焦距挂到 image.info（透视校准的 K 内参用；缺失回退 28mm）。"""
    try:
        from perspective_fix import read_focal_mm
        f = read_focal_mm(path)
        if f and hasattr(img, "info"):
            if not isinstance(getattr(img, "info", None), dict):
                img.info = {}
            img.info["lp_focal_mm"] = f
    except Exception:
        pass


# ── Sidecar path helpers ──

def _edit_path(img_path):
    """Sidecar JSON file for edit parameters."""
    return img_path + ".edit.json"


def _thumb_path(img_path, suffix="_edited"):
    """Generate an edited thumbnail path distinct from original."""
    import hashlib
    dirname = os.path.dirname(img_path)
    key = hashlib.md5(img_path.encode("utf-8")).hexdigest()[:12]
    return os.path.join(dirname, f".thumb_{key}{suffix}.jpg")


# ── Edit params default ──

DEFAULT_EDITS = {
    "exposure": 0.0,     # -3.0 .. +3.0
    "contrast": 1.0,     # 0.0 .. 2.0
    "saturation": 1.0,   # 0.0 .. 2.0
    "warmth": 0.0,       # -1.0 (cool) .. +1.0 (warm)
    "shadows": 0.0,      # -1.0 .. +1.0
    "highlights": 0.0,   # -1.0 .. +1.0
    "whites": 0.0,       # -1.0 .. +1.0（白场：正=提亮高光端，负=压暗）
    "blacks": 0.0,       # -1.0 .. +1.0（黑场：正=抬黑，负=压实）
    "sharpness": 0.0,    # 0.0 .. 2.0（旧快速锐度；保留兼容旧 sidecar/预设）
    # 0.14.0 完整锐化（LR 向，photo_s.grade.apply_sharpen）；None = 未启用
    # {"amount": 0..150, "radius": 0.1..3.0, "detail": 0..100, "masking": 0..100}
    "sharpen": None,
    # 0.14.0 拆分降噪（photo_s.denoise.apply_noise_reduction）；None = 未启用
    # {"luminance": 0..100, "color": 0..100, "detail": 0..100, "contrast": 0..100}
    "noise_reduction": None,
    "rotation": 0,       # 0 / 90 / 180 / 270
    "flip_h": False,
    "flip_v": False,
    "crop": None,        # [x, y, w, h] or None
    "rotate_deg": 0.0,   # 任意角旋转(水平校正) -45..+45 度,正 = 顺时针;0 = 关(expand 画布+黑边,配合裁剪)
    "perspective": None, # 透视校准（0.12.0，perspective_fix.py）:
    # {"vertical": -100..100, "horizontal": -100..100, "scale": 0.5..2.0,
    #  "auto_crop": true}；None = 关（老 sidecar 行为不变）
    # ── PhotoS 增强（惰性委托，缺失/失败静默跳过，不影响原有编辑） ──
    "wb_temp": 0,        # 白平衡色温 Kelvin；0 = 关
    "wb_reference": "",  # 灰卡参考图路径；空 = 关（与 wb_temp 同时给时参考图优先）
    "lut_file": "",      # .cube LUT 路径；空 = 关
    "log_curve": "",     # LOG 还原曲线: SLOG3/CLOG3/LOGC3/DLOG/VLOG/HLG；空 = 关
    "denoise": 0,        # 降噪强度 0-20；0 = 关（≥15 时优先 SCUNet 强降噪）
    "auto_levels": False,      # 自动色阶（2% 剪裁直方图拉伸）
    "auto_exposure": 0,        # 自动曝光目标亮度 0-1；0 = 关（0.45 ≈ 中性灰）
    "grayscale": False,        # 黑白转换
    "sepia": False,            # 复古 sepia 色调
    "srgb": False,             # 打 sRGB ICC 色彩管理标记
    "auto_straighten": False,  # 自动扶正地平线（opencv，置信度门控）
    # ── PhotoS v1.6 调色（grade.py，LR 向；惰性委托，缺失/失败静默跳过） ──
    "wb_tint": 0,        # 白平衡 G/M 轴 -100(绿)..+100(品红)；0 = 关
    "levels": None,      # 手动色阶 [black, white, gamma]；None = 关
    "curves": None,      # 点曲线 {"rgb": [[x,y],...], "r"/"g"/"b": [...]}，0-255；None = 关
    "clarity": 0.0,      # 清晰度（大半径局部对比）-1..1；0 = 关
    "texture": 0.0,      # 纹理（小半径细节）-1..1；0 = 关
    "dehaze": 0.0,       # 去雾 -1..1（负 = 加雾）；0 = 关
    "vibrance": 0.0,     # 自然饱和度 -1..1；0 = 关
    "hsl": None,         # HSL 分色 {"red": [dh,ds,dl], ... 8 色域}；None = 关
    "color_grading": None,  # 三向分级 {"shadows"/"midtones"/"highlights": [hue,sat,lum?]}；None = 关（旧路径保留）
    "color_wheels": None,   # 四色轮（0.12.0，photo_s/color_wheels.py）:
    # {"shadows"/"midtones"/"highlights"/"offset": [hue, sat, lum]}；None = 关
    "point_color": None,    # 0.16.0 点颜色（取样色定向调整）: 字符串协议或
    # [{"rgb":[r,g,b],"hue":-180..180,"sat":-1..1,"lum":-1..1,"range":0.02..1}]；None = 关
    "vignette": None,    # 暗角 [amount, midpoint, feather]；None = 关
    "grain": None,       # 胶片颗粒 [amount, size]；None = 关
    "masks": None,       # 局部调整蒙版（P1-3，见 local_masks.py）；None = 关
    # [{id, type: linear|radial|brush|luminance|color|sky, invert, amount,
    #   params: {...0-1 相对坐标}, adjustments: {非默认局部调整项},
    #   components: [{type, params, mode: add|sub|inter}]（多组件组合，P4）}]
    "spots": None,       # 污点修复/仿制（P4，见 local_spots.py）；None = 关
    # [{id, mode: heal|clone, x, y, r[, sx, sy]}] 坐标 0-1，r 相对短边
    "redeye": None,      # 红眼修正（P4）；[{id, x, y, r}]
    "optics": None,      # 镜头校正（P4，见 optics_fix.py）；None = 关
    # {"distortion": -100..100, "ca_r": -100..100, "ca_b": -100..100,
    #  "vig": -100..100, "vig_mid": 0..100, "ca": 旧协议兼容}
    "optics_profile": None,  # 0.15.0 镜头档案快照（见 optics_profile.py）；None = 关
    "defringe": None,    # 0.15.0 去边 {"purple":0..100,"green":0..100}；None = 关
    "calibration": None,  # 相机校准（P6，见 calibration.py）；None = 关
    # {"shadows_tint","r_hue","r_sat","g_hue","g_sat","b_hue","b_sat": -100..100}
    # ── PhotoS v2.5 AI 自动修图（auto-tone 预测参数快照；None = 关） ──
    # 结构: {"engine": "auto"|"suggest", "options": {9 字段}, "confidence": 0-1,
    #        "strength": 0-1}——存预测快照而非开关,导出/重放零重推理；
    # 应用经 photo_s.autotone.apply_auto_tone_params(纯 adjust/grade,CPU 也可)。
    "auto_tone": None,
    # RAW 开发段参数（仅 RAW 生效；raw_develop.normalize_dev 定义的键面）：
    # {wb_mode: camera|auto|daylight|manual, wb_temp: K, wb_tint: -100..100,
    #  highlight_mode: clip|blend|rebuild, exposure: ±3.0EV}；None = 未启用
    # （非 RAW 文件 / 老 sidecar 行为不变——像素段曝光/色温照常应用）。
    "develop": None,
}


# ── Core editing functions ──

class OperationCancelled(Exception):
    """Raised by the render pipeline when a batch task is cancelled mid-file."""
    pass


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise OperationCancelled()


def apply_edits(pil_img, edits, cancel_check=None):
    """Apply a dict of edits to a PIL Image. Returns modified PIL Image.

    cancel_check is an optional zero-arg callable; it is polled between
    pipeline stages so a batch cancel can interrupt a single large file
    (decode / geometry / each pixel stage) instead of waiting for the next file.
    """
    _check_cancel(cancel_check)
    geom = _apply_geometry(pil_img, edits, cancel_check)
    _check_cancel(cancel_check)
    return _apply_pixel(geom, edits, cancel_check)


def _apply_geometry(pil_img, edits, cancel_check=None):
    """几何段（P1-2 分级渲染第 1 级）：旋转/翻转/任意角/裁剪。返回新图。"""
    _check_cancel(cancel_check)
    img = pil_img.copy()

    # ── Rotation / flip ──
    rot = edits.get("rotation", 0)
    if rot == 90:
        img = img.transpose(Image.ROTATE_270)
    elif rot == 180:
        img = img.transpose(Image.ROTATE_180)
    elif rot == 270:
        img = img.transpose(Image.ROTATE_90)
    if edits.get("flip_h"):
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if edits.get("flip_v"):
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    _check_cancel(cancel_check)

    # ── 任意角旋转(水平校正,expand 画布黑边;先于裁剪,裁剪坐标即旋转后画布空间) ──
    rdeg = edits.get("rotate_deg", 0) or 0
    if abs(rdeg) > 0.01:
        try:
            from photo_s.adjust import apply_rotate
            img = apply_rotate(img, float(rdeg))
        except Exception:
            pass
    _check_cancel(cancel_check)

    # ── 透视校准（0.12.0）：rotate_deg 之后、crop 之前；自动裁边会改变输出尺寸 ──
    persp = edits.get("perspective")
    if isinstance(persp, dict):
        try:
            from perspective_fix import apply_perspective, is_perspective_active
            if is_perspective_active(persp):
                focal = None
                try:
                    focal = pil_img.info.get("lp_focal_mm")
                except Exception:
                    focal = None
                img = apply_perspective(img, persp, focal_mm=focal)
        except Exception:
            pass
    _check_cancel(cancel_check)

    # ── Crop ──
    crop = edits.get("crop")
    if crop and len(crop) == 4:
        try:
            x, y, w, h = int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3])
            if w > 0 and h > 0:
                img = img.crop((x, y, x + w, y + h))
        except (ValueError, TypeError):
            pass
    _check_cancel(cancel_check)

    return img


def _apply_pixel(pil_img, edits, cancel_check=None):
    """像素段（P1-2 分级渲染第 2 级）：光学 → auto_tone → 基础调整 → PhotoS 链。

    几何之后的所有步骤；所有操作均返回新图、不原地修改入参。
    cancel_check 在每个大阶段之间轮询，支持单文件中的低层取消。
    """
    _check_cancel(cancel_check)
    img = pil_img

    # RAW 开发段（decode 阶段）接管了曝光/色温/色调——线性域做完后像素段
    # 不再重复应用，防同一参数双份。老 sidecar（无 develop 键）行为不变。
    dev_active = isinstance(edits.get("develop"), dict)

    # ── 镜头校正（P4-3）：光学缺陷先修，再谈影调 ──
    try:
        op = edits.get("optics_profile")
        if isinstance(op, dict):
            from optics_profile import apply_optics_profile_pil
            img = apply_optics_profile_pil(img, op)
    except Exception:
        pass
    try:
        optics = edits.get("optics")
        if optics and isinstance(optics, dict):
            from optics_fix import apply_optics
            img = apply_optics(img, optics)
    except Exception:
        pass
    try:
        df = edits.get("defringe")
        if isinstance(df, dict) and (float(df.get("purple") or 0) > 0.01
                                     or float(df.get("green") or 0) > 0.01):
            from photo_s.grade import apply_defringe
            img = apply_defringe(img, purple=float(df.get("purple") or 0),
                                 green=float(df.get("green") or 0))
    except Exception:
        pass

    # ── AI 自动修图（auto-tone 预测参数快照；在手动调整之前,手动项可叠加其上） ──
    auto_tone = edits.get("auto_tone")
    if isinstance(auto_tone, dict) and auto_tone.get("options"):
        try:
            from photo_s.autotone import apply_auto_tone_params
            img = apply_auto_tone_params(img, auto_tone)
        except Exception:
            pass  # 与其余 PhotoS 委托同策略:应用失败不崩预览/导出

    # ── Exposure (gamma-inspired curve via power) ──
    ev = edits.get("exposure", 0.0)
    if not dev_active and abs(ev) > 0.001:
        # exposure: +1.0 = 2x brighter (gamma 0.5), -1.0 = 2x darker (gamma 2.0)
        factor = 1.0 + ev * 0.8
        enhancer = ImageEnhance.Brightness(img)
        img = enhancer.enhance(max(0.01, factor))

    # ── Contrast ──
    contrast = edits.get("contrast", 1.0)
    if abs(contrast - 1.0) > 0.001:
        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(max(0.0, contrast))

    # ── Saturation ──
    sat = edits.get("saturation", 1.0)
    if abs(sat - 1.0) > 0.001:
        enhancer = ImageEnhance.Color(img)
        img = enhancer.enhance(max(0.0, sat))

    # ── Warmth (color temperature via numpy channel adjustment) ──
    warmth = edits.get("warmth", 0.0)
    if not dev_active and abs(warmth) > 0.001:
        arr = np.array(img, dtype=np.float32)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        if warmth > 0:
            r = np.clip(r * (1.0 + warmth * 0.3), 0, 255)
            b = np.clip(b * (1.0 - warmth * 0.3), 0, 255)
        else:
            b = np.clip(b * (1.0 + abs(warmth) * 0.3), 0, 255)
            r = np.clip(r * (1.0 - abs(warmth) * 0.3), 0, 255)
        arr[:, :, 0], arr[:, :, 2] = r, b
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))

    # ── Shadows / highlights (numpy tone mapping) ──
    shadows = edits.get("shadows", 0.0)
    highlights = edits.get("highlights", 0.0)
    if abs(shadows) > 0.001 or abs(highlights) > 0.001:
        arr = np.array(img, dtype=np.float32) / 255.0
        # Mask: dark pixels (shadows) and bright pixels (highlights)
        lum = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        shadow_mask = np.clip(1.0 - lum * 2.0, 0, 1)
        highlight_mask = np.clip(lum * 2.0 - 1.0, 0, 1)
        if abs(shadows) > 0.001:
            arr = np.clip(arr + shadows * 0.5 * shadow_mask[:, :, None], 0, 1)
        if abs(highlights) > 0.001:
            arr = np.clip(arr - highlights * 0.5 * highlight_mask[:, :, None], 0, 1)
        img = Image.fromarray((arr * 255).astype(np.uint8))

    # ── Whites / Blacks（0.14.0）──
    try:
        whites = float(edits.get("whites", 0.0) or 0.0)
        blacks = float(edits.get("blacks", 0.0) or 0.0)
        if abs(whites) > 0.001 or abs(blacks) > 0.001:
            from photo_s.grade import apply_whites_blacks
            img = apply_whites_blacks(img, whites, blacks)
    except Exception:
        pass

    # ── Sharpening ──
    try:
        sh = edits.get("sharpen")
        if isinstance(sh, dict) and float(sh.get("amount") or 0.0) > 0.001:
            from photo_s.grade import apply_sharpen
            img = apply_sharpen(
                img, amount=float(sh.get("amount") or 0.0),
                radius=float(sh.get("radius") if sh.get("radius") is not None else 1.0),
                detail=float(sh.get("detail") if sh.get("detail") is not None else 25.0),
                masking=float(sh.get("masking") or 0.0))
        else:
            sharp = float(edits.get("sharpness", 0.0) or 0.0)
            if sharp > 0.001:
                # Legacy quick sharpness (unchanged for old sidecars/presets)
                radius = max(0.5, sharp * 2.0)
                amount = int(sharp * 150)
                img = img.filter(ImageFilter.UnsharpMask(radius=radius, percent=amount, threshold=2))
    except Exception:
        pass
    _check_cancel(cancel_check)

    # ── PhotoS 增强（懒加载委托；引擎缺失/异常静默返回原图，绝不崩预览/导出） ──
    # 顺序参照 photo_s 管线: LOG还原 → LUT → 白平衡 → 降噪 → 自动色阶 → 自动扶正
    try:
        log_curve = str(edits.get("log_curve", "") or "").strip()
        if log_curve:
            from photo_s.logcurve import apply_log_recovery
            img = apply_log_recovery(img, log_curve)
    except Exception:
        pass

    try:
        lut_file = str(edits.get("lut_file", "") or "").strip()
        if lut_file and os.path.exists(lut_file):
            from photo_s.lut import apply_lut
            img = apply_lut(img, lut_file)
    except Exception:
        pass

    try:
        wb_ref = str(edits.get("wb_reference", "") or "").strip()
        wb_temp = edits.get("wb_temp", 0) or 0
        wb_tint = edits.get("wb_tint", 0) or 0
        # 灰卡参考 WB 不随 develop 走（前端不路由它），显示域照常生效；
        # 手动色温/色调在 RAW 下已由开发域接管，跳过防双份。
        if wb_ref or (not dev_active and (wb_temp or wb_tint)):
            from photo_s.adjust import apply_white_balance
            img = apply_white_balance(
                img,
                reference=wb_ref or None,
                temp=float(wb_temp) if (not dev_active and wb_temp) else None,
                tint=float(wb_tint) if not dev_active else 0)
    except Exception:
        pass

    try:
        # 黑白 / 复古 sepia（tone 转换，先于降噪，让降噪作用于最终色调）
        if edits.get("grayscale") or edits.get("sepia"):
            from photo_s.adjust import apply_tone_adjustments
            img = apply_tone_adjustments(
                img, grayscale=bool(edits.get("grayscale")),
                sepia=bool(edits.get("sepia")))
    except Exception:
        pass

    # ── 相机校准（P6-3）：原色先定，再做影调 ──
    try:
        calibration = edits.get("calibration")
        if calibration and isinstance(calibration, dict):
            from calibration import apply_calibration
            img = apply_calibration(img, calibration)
    except Exception:
        pass
    _check_cancel(cancel_check)

    # ── PhotoS v1.6 调色（grade.py）：色阶→曲线→清晰度/纹理→去雾→自然饱和→HSL→三向分级 ──
    # 顺序对齐上游引擎：WB/曝光之后、降噪之前；vignette/grain 放在降噪/auto_levels 之后
    try:
        levels = edits.get("levels")
        if levels and len(levels) >= 2:
            from photo_s.grade import apply_levels
            img = apply_levels(
                img, black=float(levels[0]), white=float(levels[1]),
                gamma=float(levels[2]) if len(levels) > 2 else 1.0)
    except Exception:
        pass

    try:
        curves = edits.get("curves")
        if curves and isinstance(curves, dict):
            from photo_s.grade import apply_curves
            img = apply_curves(img, curves)
    except Exception:
        pass

    try:
        clarity = edits.get("clarity", 0.0) or 0.0
        if abs(clarity) > 0.001:
            from photo_s.grade import apply_clarity
            img = apply_clarity(img, float(clarity))
    except Exception:
        pass

    try:
        texture = edits.get("texture", 0.0) or 0.0
        if abs(texture) > 0.001:
            from photo_s.grade import apply_texture
            img = apply_texture(img, float(texture))
    except Exception:
        pass

    try:
        dehaze = edits.get("dehaze", 0.0) or 0.0
        if abs(dehaze) > 0.001:
            from photo_s.grade import apply_dehaze
            img = apply_dehaze(img, float(dehaze))
    except Exception:
        pass

    try:
        vibrance = edits.get("vibrance", 0.0) or 0.0
        if abs(vibrance) > 0.001:
            from photo_s.grade import apply_vibrance
            img = apply_vibrance(img, float(vibrance))
    except Exception:
        pass

    try:
        hsl = edits.get("hsl")
        if hsl and isinstance(hsl, dict):
            from photo_s.grade import apply_hsl
            img = apply_hsl(img, hsl)
    except Exception:
        pass

    try:
        cg = edits.get("color_grading")
        if cg and isinstance(cg, dict):
            from photo_s.grade import apply_color_grading
            img = apply_color_grading(
                img, shadows=cg.get("shadows"),
                midtones=cg.get("midtones"),
                highlights=cg.get("highlights"))
    except Exception:
        pass

    # 四色轮（0.12.0）：在旧三向分级之后应用；旧数据无此键行为不变
    try:
        cw = edits.get("color_wheels")
        if cw and isinstance(cw, dict):
            from photo_s.color_wheels import apply_color_wheels
            img = apply_color_wheels(img, cw)
    except Exception:
        pass

    # 点颜色（0.16.0）：取样色定向调整（在色轮之后，LR 2024 同类语义）
    try:
        pcv = edits.get("point_color")
        if pcv:
            from photo_s.grade import apply_point_color, parse_point_color_targets
            targets = parse_point_color_targets(pcv)
            if targets:
                img = apply_point_color(img, targets)
    except Exception:
        pass
    _check_cancel(cancel_check)

    try:
        nr = edits.get("noise_reduction")
        nr_active = (isinstance(nr, dict) and (
            float(nr.get("luminance") or 0.0) > 0.001
            or float(nr.get("color") or 0.0) > 0.001))
        if nr_active:
            from photo_s.denoise import apply_noise_reduction
            try:
                img = apply_noise_reduction(
                    img,
                    luminance=float(nr.get("luminance") or 0.0),
                    color=float(nr.get("color") or 0.0),
                    detail=float(nr.get("detail") if nr.get("detail") is not None else 50.0),
                    contrast=float(nr.get("contrast") or 0.0))
            except Exception:
                # fallback to legacy NLM strength mapping
                from photo_s.denoise import apply_denoise
                strength = max(float(nr.get("luminance") or 0.0),
                               float(nr.get("color") or 0.0)) / 5.0
                img = apply_denoise(img, strength=strength)
        else:
            denoise = edits.get("denoise", 0) or 0
            if denoise > 0:
                # 强降噪(≥15)优先 SCUNet(onnxruntime)，失败/离线回退 NLM
                if denoise >= 15:
                    try:
                        from scunet_denoise import apply_scunet
                        img = apply_scunet(img, strength=float(denoise))
                    except Exception:
                        from photo_s.denoise import apply_denoise
                        img = apply_denoise(img, strength=float(denoise))
                else:
                    from photo_s.denoise import apply_denoise
                    img = apply_denoise(img, strength=float(denoise))
    except Exception:
        pass

    try:
        if edits.get("auto_levels"):
            from photo_s.adjust import apply_auto_levels
            img = apply_auto_levels(img)
    except Exception:
        pass

    # ── 污点修复/仿制/红眼（P4-2）：先清瑕疵再调色 ──
    try:
        spots = edits.get("spots")
        redeye = edits.get("redeye")
        if (spots and isinstance(spots, list)) or (redeye and isinstance(redeye, list)):
            from local_spots import apply_spots
            img = apply_spots(img, spots, redeye)
    except Exception:
        pass
    _check_cancel(cancel_check)

    # ── 局部调整蒙版（P1-3）：全局链之后、风格化(暗角/颗粒)之前 ──
    try:
        masks = edits.get("masks")
        if masks and isinstance(masks, list):
            from local_masks import apply_masks
            img = apply_masks(img, masks)
    except Exception:
        pass
    _check_cancel(cancel_check)

    # ── 收尾风格化（vignette/grain，对齐上游：降噪/auto_levels 之后、几何之前） ──
    try:
        vignette = edits.get("vignette")
        if vignette and len(vignette) >= 1 and abs(float(vignette[0])) > 0.001:
            from photo_s.grade import apply_vignette
            img = apply_vignette(
                img, amount=float(vignette[0]),
                midpoint=float(vignette[1]) if len(vignette) > 1 else 0.5,
                feather=float(vignette[2]) if len(vignette) > 2 else 0.5)
    except Exception:
        pass

    try:
        grain = edits.get("grain")
        if grain and len(grain) >= 1 and abs(float(grain[0])) > 0.001:
            from photo_s.grade import apply_grain
            img = apply_grain(
                img, amount=float(grain[0]),
                size=float(grain[1]) if len(grain) > 1 else 1.0)
    except Exception:
        pass
    _check_cancel(cancel_check)

    try:
        # 自动曝光: 目标亮度归一化（0 = 关）
        auto_exp = edits.get("auto_exposure", 0) or 0
        if auto_exp:
            from photo_s.adjust import apply_exposure
            img = apply_exposure(img, auto_exposure=float(auto_exp))
    except Exception:
        pass

    try:
        # sRGB 色彩管理标记（交付前统一色域）
        if edits.get("srgb"):
            from photo_s.adjust import apply_color_management
            img = apply_color_management(img, srgb=True)
    except Exception:
        pass

    try:
        if edits.get("auto_straighten"):
            from photo_s.straighten import apply_auto_straighten
            _out, _straightened = apply_auto_straighten(img)  # 返回 (image, bool)
            if _straightened:
                img = _out
    except Exception:
        pass
    _check_cancel(cancel_check)

    return img

def load_edits(img_path):
    """Load persisted edit parameters from sidecar JSON (fallback: project.lpcat)."""
    saved = None
    try:
        ep = _edit_path(img_path)
        if os.path.exists(ep):
            with open(ep, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                saved = data
    except Exception:
        saved = None
    if saved is None:
        try:
            import project_store
            saved = project_store.get_raw_edits(img_path)
        except Exception:
            saved = None
    if isinstance(saved, dict):
        merged = dict(DEFAULT_EDITS)
        merged.update(saved)
        return merged
    return dict(DEFAULT_EDITS)


def save_edits(img_path, edits):
    """Persist edit parameters to sidecar JSON + mirror into project.lpcat."""
    try:
        ep = _edit_path(img_path)
        # Only save non-default values to keep file small
        to_save = {k: v for k, v in edits.items()
                   if k in DEFAULT_EDITS and v != DEFAULT_EDITS.get(k)}
        if to_save:
            tmp = ep + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(to_save, f, ensure_ascii=False, indent=2)
            os.replace(tmp, ep)
        elif os.path.exists(ep):
            os.remove(ep)  # all defaults → delete sidecar
        # 中央项目库镜像（best-effort；失败不影响 sidecar 保存）
        try:
            import project_store
            if to_save:
                project_store.put_edits(img_path, to_save)
            else:
                project_store.delete_edits(img_path)
        except Exception as pe:
            send_log(f"project_store mirror failed: {pe}", "warn")
        return True
    except Exception as e:
        send_log(f"save_edits failed: {e}", "warn")
        return False


def has_edits(img_path):
    """Check if a photo has non-default edits (sidecar or project.lpcat)."""
    if os.path.exists(_edit_path(img_path)):
        return True
    try:
        import project_store
        return project_store.has_edits(img_path)
    except Exception:
        return False

# ── P1-2 预览分级缓存：解码层 + 几何层 ──
# 滑杆迟滞的大头是 RAW 内嵌预览解码与几何重排；按参数组缓存这两级后，
# 色调滑杆拖动只重算 _apply_pixel。LRU 上限 4 张；文件指纹(mtime+size)
# 变化即整条失效，绝不返回过期像素。

_PV_CACHE = {}            # path -> {mtime, size, scale, base, geom_key, geom_img}
_PV_CACHE_MAX = 4
# Detail renders are expensive (decode at up to 6k + full pixel pipeline), so
# cache the finished JPEG by path/mtime/max_side/edits. Interactive 800px
# previews keep their own decode/geometry caches above.
_DETAIL_CACHE = {}        # (path, mtime, size, max_side, edits_json) -> (data_url, edits)
_DETAIL_CACHE_MAX = 6
_pv_lock = threading.Lock()
_pv_stats = {"decode_hit": 0, "decode_miss": 0, "geom_hit": 0, "geom_miss": 0}


def _pv_file_fingerprint(path):
    try:
        st = os.stat(path)
        return int(st.st_mtime), st.st_size
    except OSError:
        return None, None


def _pv_geom_key(full_edits):
    crop = full_edits.get("crop")
    try:
        persp = json.dumps(full_edits.get("perspective"), sort_keys=True, default=str)
    except Exception:
        persp = str(full_edits.get("perspective"))
    return (full_edits.get("rotation", 0), bool(full_edits.get("flip_h")),
            bool(full_edits.get("flip_v")),
            tuple(int(c) for c in crop) if crop else None,
            round(float(full_edits.get("rotate_deg", 0) or 0), 2),
            persp)

def _apply_edits_preview(path, edits, max_side=800):
    """预览路径（P1-2 分级缓存）：解码层 → 几何层 → 像素段。

    色调滑杆连动时解码/几何两级命中缓存，只重算像素段；
    crop 坐标按预览比例缩放，保证预览与全尺寸结果一致。

    max_side > 1280 时走“细节预览”路径：跳过内存缓存、按请求分辨率重新解码，
    供编辑器 1:1 / 高倍放大检查细节（0.16.0 起命中 L2 磁盘缓存时可跳过）。
    常规 800/1280 预览：L2 磁盘缓存按 1280 桶存一份，命中后按请求尺寸缩放；
    L1 内存解码/几何缓存保持原语义（交互滑杆只重算像素段）。
    """
    try:
        max_side = max(200, min(12000, int(max_side or 800)))
    except (TypeError, ValueError):
        max_side = 800
    detail = max_side > 1280
    kind = "detail" if detail else "preview"
    bucket_side = max_side if detail else _PV_BUCKET

    saved_edits = load_edits(path)
    full_edits = dict(saved_edits)
    full_edits.update(edits)
    cache_edits = dict(full_edits)   # 未缩放 crop 的原始坐标（缓存键/写入用）

    # ── L2 磁盘预览缓存（重构自 0.16.0：重启后/重新打开直接命中）──
    # 仅当请求状态 == 已保存状态时查磁盘缓存（滑杆连动期间免掉每次 SQLite 查询）
    same_state = False
    try:
        same_state = (preview_cache.edits_hash(cache_edits) ==
                      preview_cache.edits_hash(saved_edits))
    except Exception:
        same_state = False
    try:
        if preview_cache.enabled() and same_state:
            got = preview_cache.get(path, kind, bucket_side, cache_edits)
            if got is not None:
                url = _jpeg_bytes_to_data_url(
                    got[0], None if detail else max_side, detail)
                if url:
                    return {"preview": url, "edits": dict(cache_edits),
                            "cached": True}
    except Exception:
        pass

    mtime, size = _pv_file_fingerprint(path)
    # RAW 开发参数指纹：拖 WB/高光/曝光滑杆改变解码基线，必须使解码层失效
    dev_key = (raw_develop.dev_hash(full_edits.get("develop"))
               if (raw_develop.AVAILABLE and raw_develop.is_raw(path)) else "")
    detail_key = None
    if detail:
        detail_key = (path, mtime, size, max_side,
                      json.dumps(full_edits, sort_keys=True, default=str))
        with _pv_lock:
            cached = _DETAIL_CACHE.pop(detail_key, None)
            if cached is not None:
                _DETAIL_CACHE[detail_key] = cached  # LRU touch
                return {"preview": cached[0], "edits": dict(cached[1])}

    if detail:
        # Detail path: decode at requested resolution. Caches are sized for the
        # interactive 1280px preview and must not be reused here.
        img, sw, sh = _load_edit_base(path, full_edits, max_side=max_side)
        if img is None:
            return {"error": "Failed to load image"}
        scale = min(1.0, max_side / max(sw, sh)) if max(sw, sh) else 1.0
        base = img
        if scale < 1.0 and img.size != (max(1, round(sw * scale)),
                                        max(1, round(sh * scale))):
            base = img.resize((max(1, round(sw * scale)), max(1, round(sh * scale))),
                              Image.LANCZOS)
        geom = None
    else:
        with _pv_lock:
            e = _PV_CACHE.get(path) if mtime is not None else None
            if e and e["mtime"] == mtime and e["size"] == size \
                    and e.get("dev_key", "") == dev_key:
                _PV_CACHE[path] = _PV_CACHE.pop(path)  # LRU touch
                scale, base = e["scale"], e["base"]
                _pv_stats["decode_hit"] += 1
            else:
                scale = base = None

        if scale is None:
            img, sw, sh = _load_edit_base(path, full_edits, max_side=1280)
            if img is None:
                return {"error": "Failed to load image"}
            _max_preview = 1280
            scale = min(1.0, _max_preview / max(sw, sh)) if max(sw, sh) else 1.0
            base = img
            if scale < 1.0 and img.size != (max(1, round(sw * scale)),
                                            max(1, round(sh * scale))):
                base = img.resize((max(1, round(sw * scale)), max(1, round(sh * scale))),
                                  Image.LANCZOS)
            with _pv_lock:
                _PV_CACHE[path] = {"mtime": mtime, "size": size, "scale": scale,
                                   "base": base, "geom_key": None, "geom_img": None,
                                   "dev_key": dev_key}
                while len(_PV_CACHE) > _PV_CACHE_MAX:
                    _PV_CACHE.pop(next(iter(_PV_CACHE)))
                _pv_stats["decode_miss"] += 1

    # crop 坐标按预览比例缩放（本地副本；sidecar 仍存全尺寸坐标）
    if scale < 1.0:
        crop = full_edits.get("crop")
        if crop and len(crop) == 4:
            full_edits["crop"] = [int(c * scale) for c in crop]

    # 几何层：几何参数组未变 → 复用上次结果（细节路径不复用 1280 缓存）
    gkey = _pv_geom_key(full_edits)
    if not detail:
        with _pv_lock:
            e = _PV_CACHE.get(path)
            geom = e["geom_img"] if (e and e["geom_key"] == gkey
                                     and e["geom_img"] is not None) else None
        if geom is not None:
            _pv_stats["geom_hit"] += 1
    if geom is None:
        geom = _apply_geometry(base, full_edits)
        if not detail:
            with _pv_lock:
                e = _PV_CACHE.get(path)
                if e:
                    e["geom_key"] = gkey
                    e["geom_img"] = geom
                _pv_stats["geom_miss"] += 1

    # 像素段：copy 隔离缓存对象（像素操作均返回新图，copy 是防御性兜底）
    result = _apply_pixel(geom.copy(), full_edits)
    # 仅当请求的完整参数 == 已保存状态时才写回磁盘缓存（避免滑杆中间态写盘）
    allow_write = bool(preview_cache.enabled() and same_state)
    cache_jpeg = None
    cache_size = result.size
    if allow_write and not detail:
        try:
            cb = io.BytesIO()
            result.save(cb, format="JPEG", quality=86)
            cache_jpeg = cb.getvalue()
        except Exception:
            cache_jpeg = None
    result.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    result.save(buf, format="JPEG", quality=(86 if detail else 75))
    preview = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    if detail and allow_write and cache_jpeg is None:
        cache_jpeg = buf.getvalue()
        cache_size = result.size
    if allow_write and cache_jpeg:
        try:
            preview_cache.put(path, kind, bucket_side, cache_edits, cache_jpeg,
                              cache_size[0], cache_size[1])
        except Exception:
            pass
    if detail and detail_key is not None:
        with _pv_lock:
            _DETAIL_CACHE[detail_key] = (preview, dict(full_edits))
            while len(_DETAIL_CACHE) > _DETAIL_CACHE_MAX:
                _DETAIL_CACHE.pop(next(iter(_DETAIL_CACHE)))
    return {"preview": preview, "edits": full_edits, "cached": False}


def _jpeg_bytes_to_data_url(data, target_side, detail=False):
    """缓存 JPEG → data URL；normal 桶（1280）可按请求 max_side 缩小后再编码。"""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGB")
        if target_side:
            try:
                target_side = int(target_side)
            except (TypeError, ValueError):
                target_side = 0
        if target_side and max(img.size) > target_side:
            img.thumbnail((target_side, target_side), Image.LANCZOS)
            b = io.BytesIO()
            img.save(b, format="JPEG", quality=(86 if detail else 75))
            data = b.getvalue()
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
    except Exception:
        return None


def stage_render(path, kinds=("preview", "thumb")):
    """0.16.0 预览暂存渲染：按已保存 edits 渲染 1280 基线，一次解码产出
    preview(1280 q86) + thumb(512 q82) 的 JPEG 字节（preview_cache worker 调用）。
    返回 [{kind, max_side, edits, jpeg, width, height}] 或 None。"""
    if not path or not os.path.isfile(path):
        return None
    sig0 = _pv_file_fingerprint(path)
    try:
        saved_edits = load_edits(path)
    except Exception:
        saved_edits = {}
    full_edits = dict(saved_edits)
    try:
        img, sw, sh = _load_edit_base(path, full_edits, max_side=_PV_BUCKET)
        if img is None:
            return None
        scale = min(1.0, _PV_BUCKET / max(sw, sh)) if max(sw, sh) else 1.0
        base = img
        if scale < 1.0 and img.size != (max(1, round(sw * scale)),
                                        max(1, round(sh * scale))):
            base = img.resize((max(1, round(sw * scale)),
                               max(1, round(sh * scale))), Image.LANCZOS)
        geom_edits = dict(full_edits)
        crop = geom_edits.get("crop")
        if scale < 1.0 and crop and len(crop) == 4:
            geom_edits["crop"] = [int(c * scale) for c in crop]
        geom = _apply_geometry(base, geom_edits)
        result = _apply_pixel(geom.copy(), geom_edits)
    except Exception as e:
        try:
            send_log(f"stage_render failed ({os.path.basename(path)}): {e}", "warn")
        except Exception:
            pass
        return None
    if _pv_file_fingerprint(path) != sig0:
        return None   # 渲染期间源文件变化 → 不写入过期像素
    out = []
    try:
        if "preview" in (kinds or ()):
            b = io.BytesIO()
            result.save(b, format="JPEG", quality=86)
            out.append({"kind": "preview", "max_side": _PV_BUCKET,
                        "edits": saved_edits, "jpeg": b.getvalue(),
                        "width": result.size[0], "height": result.size[1]})
        if "thumb" in (kinds or ()):
            th = result.copy()
            th.thumbnail((512, 512), Image.LANCZOS)
            b = io.BytesIO()
            th.save(b, format="JPEG", quality=82)
            out.append({"kind": "thumb", "max_side": 512,
                        "edits": saved_edits, "jpeg": b.getvalue(),
                        "width": th.size[0], "height": th.size[1]})
    except Exception as e:
        try:
            send_log(f"stage_render encode failed: {e}", "warn")
        except Exception:
            pass
        return None
    return out


# ── Preset card wall: one decode + geometry pass, then a tiny pixel pass per preset ──
# Cards are ~180px; the work image is downscaled to 2x before the pixel stage
# (masks/curves use 0-1 relative coordinates) so a 19-preset wall stays fast.
_PRESET_THUMB_CACHE = {}
_PRESET_THUMB_CACHE_MAX = 4
_PRESET_GEOMETRY_KEYS = ("rotation", "flip_h", "flip_v", "crop", "rotate_deg",
                         "perspective")


def render_preset_thumbnails(path, base_edits, presets, max_side=180):
    """Render one small preview per preset from a single decode.

    base_edits is the photo's current edit state; preset edits are expected to
    be already amount-scaled by the caller. Geometry is baked once into a shared
    work image, so preset thumbnails never re-crop or rotate the target photo.
    """
    try:
        max_side = max(96, min(320, int(max_side or 180)))
    except (TypeError, ValueError):
        max_side = 180
    presets = [p for p in (presets or [])
               if isinstance(p, dict) and p.get("id")]
    if not presets:
        return {"thumbs": []}

    full = load_edits(path)
    full.update(base_edits or {})
    mtime, size = _pv_file_fingerprint(path)
    dev_key = (raw_develop.dev_hash(full.get("develop"))
               if (raw_develop.AVAILABLE and raw_develop.is_raw(path)) else "")
    key = (path, mtime, size, max_side,
           json.dumps(base_edits or {}, sort_keys=True, default=str),
           json.dumps([(p.get("id"), p.get("edits") or {},
                        p.get("reference_stats"), p.get("strength"))
                       for p in presets], sort_keys=True, default=str))
    with _pv_lock:
        cached = _PRESET_THUMB_CACHE.pop(key, None)
        if cached is not None:
            _PRESET_THUMB_CACHE[key] = cached  # LRU touch
            return {"thumbs": cached}

    # Decode layer: reuse the 1280px interactive base when possible.
    scale = None
    with _pv_lock:
        e = _PV_CACHE.get(path) if mtime is not None else None
        if e and e["mtime"] == mtime and e["size"] == size \
                and e.get("dev_key", "") == dev_key:
            _PV_CACHE[path] = _PV_CACHE.pop(path)
            scale, base_img = e["scale"], e["base"]
    if scale is None:
        img, sw, sh = _load_edit_base(path, full, max_side=1280)
        if img is None:
            return {"error": "Failed to load image"}
        scale = min(1.0, 1280 / max(sw, sh)) if max(sw, sh) else 1.0
        base_img = img
        if scale < 1.0 and img.size != (max(1, round(sw * scale)),
                                        max(1, round(sh * scale))):
            base_img = img.resize((max(1, round(sw * scale)), max(1, round(sh * scale))),
                                  Image.LANCZOS)
        with _pv_lock:
            _PV_CACHE[path] = {"mtime": mtime, "size": size, "scale": scale,
                               "base": base_img, "geom_key": None, "geom_img": None,
                               "dev_key": dev_key}
            while len(_PV_CACHE) > _PV_CACHE_MAX:
                _PV_CACHE.pop(next(iter(_PV_CACHE)))

    if scale < 1.0:
        crop = full.get("crop")
        if crop and len(crop) == 4:
            full["crop"] = [int(c * scale) for c in crop]

    # Geometry is shared by every card; presets never move geometry.
    geom = _apply_geometry(base_img, full)
    work = geom.copy()
    work.thumbnail((max_side * 2, max_side * 2), Image.LANCZOS)

    thumbs = []
    for p in presets:
        merged = dict(full)
        preset_edits = p.get("edits")
        if not isinstance(preset_edits, dict):
            preset_edits = {}
        # Reference presets carry a target stats card instead of fixed values;
        # fit them to this photo on the same geometry-only work image the
        # single-photo reference match uses.
        ref_stats = p.get("reference_stats")
        if isinstance(ref_stats, dict) and ref_stats:
            try:
                from reference_match import suggest_edits
                try:
                    strength = float(p.get("strength") or 1.0)
                except (TypeError, ValueError):
                    strength = 1.0
                preset_edits, _ = suggest_edits(work, ref_stats, strength)
            except Exception as e:
                send_log(f"preset reference thumb failed ({p.get('id')}): {e}", "warn")
                preset_edits = {}
        for k, v in preset_edits.items():
            if k in _PRESET_GEOMETRY_KEYS:
                continue  # geometry already baked into `work`
            merged[k] = v
        try:
            out = _apply_pixel(work.copy(), merged)
            out.thumbnail((max_side, max_side), Image.LANCZOS)
            buf = io.BytesIO()
            out.save(buf, format="JPEG", quality=74)
            thumbs.append({"id": p.get("id"),
                           "preview": "data:image/jpeg;base64," +
                                      base64.b64encode(buf.getvalue()).decode("ascii")})
        except Exception as e:
            send_log(f"preset thumbnail failed ({p.get('id')}): {e}", "warn")
            thumbs.append({"id": p.get("id"), "preview": ""})
    with _pv_lock:
        _PRESET_THUMB_CACHE[key] = thumbs
        while len(_PRESET_THUMB_CACHE) > _PRESET_THUMB_CACHE_MAX:
            _PRESET_THUMB_CACHE.pop(next(iter(_PRESET_THUMB_CACHE)))
    return {"thumbs": thumbs}


def render_edit_thumbnail(pil_img, edits, max_side=1024, cancel_check=None):
    """缩略图级渲染（批量保存刷新缩略图专用，免全尺寸像素管线）：
    解码后先限长边再跑 apply_edits，crop 坐标等比缩放（与 _apply_edits_preview
    同口径）；masks/spots 等局部坐标均为 0-1 相对坐标，天然尺度无关。
    返回 (缩略图级 PIL Image, 实际缩放比)。"""
    w, h = pil_img.size
    scale = min(1.0, max_side / max(w, h)) if max(w, h) else 1.0
    if scale < 1.0:
        img = pil_img.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                             Image.LANCZOS)
        edits = dict(edits)
        crop = edits.get("crop")
        if crop and len(crop) == 4:
            edits["crop"] = [max(0, int(c * scale)) for c in crop]
    else:
        img = pil_img
    return apply_edits(img, edits, cancel_check=cancel_check), scale
