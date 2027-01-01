"""raw_develop.py — 编辑器的 RAW 原生解码（demosaic 开发阶段）

编辑器此前对 RAW 只读内嵌 JPEG 预览（model_loader._load_image_rgb），
没有 demosaic、没有 RAW 域白平衡/曝光/高光恢复。本模块插入解码段：

    rawpy postprocess（16-bit 线性）→ float32 开发域（WB 乘子 / EV / 高光软肩部）
    → sRGB gamma 编码 → 8-bit PIL → 交给现有像素段（曲线/HSL/分级 等显示域算子不动）

边界（刻意保持）：
  - 评分链（photo_scorer / model_loader._load_image_rgb）不经过这里——评分分布
    与 auto-tone 预测锚点都建立在"内嵌预览基线"上，换解码基线会漂移。
  - 输出是显示域 sRGB：像素段的显示域算子可以继续原样工作。
  - rawpy 缺失或单张解码失败 → 返回 None，调用方回退内嵌预览路径（不硬失败）。

缓存：磁盘 user_data/develop/，key 含 DEV_VERSION + 参数 hash —— 开发参数
或算法一变，旧缓存自然失效（先例：model_loader._PYTORCH_KEY_REVISION）。
"""

import hashlib
import json
import os
import threading

try:
    import rawpy
    _RAWPY_AVAILABLE = True
except Exception:
    rawpy = None
    _RAWPY_AVAILABLE = False

AVAILABLE = _RAWPY_AVAILABLE   # 调用方（editor_render）检查用

import numpy as np
from PIL import Image

from utils import RAW_EXTS, get_user_data_dir

DEV_VERSION = 2          # 0.15.0: DCP 相机配置 + float 显示解码
_PREVIEW_BUCKET_MAX = 2560   # 交互预览桶：半尺寸 demosaic 后最长边
_CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024    # 开发缓存总量上限（写入时修剪）

# 首期极简面板的参数面。wb_temp/wb_tint 只在 wb_mode="manual" 下参与计算。
DEFAULT_DEVELOP = {
    "wb_mode": "camera",        # camera | auto | daylight | manual
    "wb_temp": 0,               # 手动色温（K）；0 = 未设定
    "wb_tint": 0,               # 绿(+) / 品(-) 微调，-100..100
    "highlight_mode": "clip",   # clip | blend | rebuild
    "exposure": 0.0,            # 开发域 EV，-3..+3（线性域乘 2^EV）
}

# rawpy.HighlightMode: Clip=0, Ignore=1, Blend=2, ReconstructDefault=5
_HIGHLIGHT_ENUM = {"clip": "Clip", "blend": "Blend", "rebuild": "ReconstructDefault"}

# 手动白平衡：把色温滑杆换算进相机空间的标定锚。
# κ = daylight WB 的 R/B 比 / 黑体模型 5200K 的 R/B 比（先例：
# photo_s_plugin_auto_tone/core/pipeline._ashot_kelvin 用同一锚定反演 AsShot 色温）。
_WB_ANCHOR_K = 5200.0
_WB_NEUTRAL_K = 6500.0

_wb_meta_cache = {}          # (path, size) -> (camera_mult, daylight_mult)
_wb_meta_lock = threading.Lock()


def is_raw(path):
    return os.path.splitext(str(path))[1].lower() in RAW_EXTS


def normalize_dev(dev):
    """合并默认值 + 白名单过滤 + 类型清洗。sidecar 里可能来脏数据。"""
    d = dict(DEFAULT_DEVELOP)
    if isinstance(dev, dict):
        mode = str(dev.get("wb_mode") or "").lower()
        if mode in ("camera", "auto", "daylight", "manual"):
            d["wb_mode"] = mode
        try:
            t = float(dev.get("wb_temp") or 0)
            if 1500 <= t <= 20000:
                d["wb_temp"] = t
        except (TypeError, ValueError):
            pass
        try:
            d["wb_tint"] = max(-100, min(100, int(dev.get("wb_tint") or 0)))
        except (TypeError, ValueError):
            pass
        hm = str(dev.get("highlight_mode") or "").lower()
        if hm in _HIGHLIGHT_ENUM:
            d["highlight_mode"] = hm
        try:
            d["exposure"] = max(-3.0, min(3.0, float(dev.get("exposure") or 0.0)))
        except (TypeError, ValueError):
            pass
        cp = str(dev.get("camera_profile") or "").strip()
        if cp and cp != "builtin:neutral" and len(cp) <= 64 and all(
                ch.isalnum() or ch in ":_-" for ch in cp):
            d["camera_profile"] = cp
    return d


def is_default_dev(dev):
    d = normalize_dev(dev)
    return d == DEFAULT_DEVELOP


def _hash_dev(dev):
    """缓存 key 用的参数指纹：归一化后 canonical JSON + 算法版本。"""
    d = normalize_dev(dev)
    payload = json.dumps(d, sort_keys=True, ensure_ascii=True)
    return hashlib.md5(f"{DEV_VERSION}|{payload}".encode("utf-8")).hexdigest()[:12]


dev_hash = _hash_dev          # 公共别名（预览缓存失效判断用）


def _log(msg, level="info"):
    try:
        from service import send_log
        send_log(msg, level)
    except Exception:
        pass


# ── 相机 WB 元数据 ────────────────────────────────────────────────────────

def _raw_wb_meta(path):
    """(camera_mult, daylight_mult)：LibRaw 读出的相机/日光白平衡乘子
    [r, g, b, (g2)]。读一次按 (path, size) 缓存。不可得 → (None, None)。"""
    st = os.stat(path)
    key = (os.path.abspath(path), st.st_size)
    with _wb_meta_lock:
        if key in _wb_meta_cache:
            return _wb_meta_cache[key]
    camera = daylight = None
    try:
        with rawpy.imread(path) as raw:
            m = list(raw.camera_whitebalance or ())
            d = list(raw.daylight_whitebalance or ())
        if len(m) >= 3 and min(m[0], m[1], m[2]) > 0:
            camera = m[:3]
        if len(d) >= 3 and min(d[0], d[1], d[2]) > 0:
            daylight = d[:3]
    except Exception:
        pass
    with _wb_meta_lock:
        _wb_meta_cache[key] = (camera, daylight)
    return camera, daylight


def _manual_gains(path, kelvin, tint):
    """手动色温 → 相机空间三通道乘子（相对 daylight 基准）。

    语义与 LR 一致：滑杆值 = 场景光色温假设。中性化 2500K 灯要提蓝，
    所以乘子比 = 锚点光色比 ÷ 目标光色比（黑体色比的倒数方向）。
    相机响应差异在相对 daylight 的比值中抵消（daylight 乘子即相机响应的
    锚点）；tint 沿用 adjust.apply_white_balance 的绿/品约定
    （正值 = 偏绿 → G 乘子下降）。元数据缺失时回退 daylight。"""
    from photo_s.adjust import _kelvin_rgb

    _camera, daylight = _raw_wb_meta(path)
    if not daylight:
        return None
    k = float(kelvin) if kelvin else _WB_NEUTRAL_K
    k = max(1500.0, min(20000.0, k))
    c_anchor = _kelvin_rgb(_WB_ANCHOR_K)
    c_k = _kelvin_rgb(k)
    if c_anchor[0] <= 0 or c_anchor[2] <= 0 or c_k[0] <= 0 or c_k[2] <= 0:
        return daylight
    # 中性化目标色温的乘子比：光色 R/B 越大（越红），乘子 R/B 越小。
    # 相对 daylight 的比值里相机响应因子 κ 约掉（daylight 乘子已编码锚点），
    # f(锚点 K)=1 —— 5200K 档精确还原 daylight 基准。
    f = (c_anchor[0] / c_anchor[2]) / (c_k[0] / c_k[2])
    gains = [daylight[0] * f, daylight[1], daylight[2] / f]
    t = (float(tint) / 100.0) * 0.35
    gains[1] *= (1.0 - t)
    return gains


def _wb_gains(path, dev):
    """按 wb_mode 返回三通道乘子；None = 交给 LibRaw 的相机/自动 WB。"""
    mode = dev["wb_mode"]
    if mode == "camera" or mode == "auto":
        return None            # use_camera_wb / use_auto_wb 由 postprocess 完成
    if mode == "manual" and dev["wb_temp"]:
        g = _manual_gains(path, dev["wb_temp"], dev["wb_tint"])
        return g               # 元数据缺失时 None → 回退相机 WB
    if mode == "daylight":
        _camera, daylight = _raw_wb_meta(path)
        return daylight
    return None


# ── 像素数学（可独立测试） ────────────────────────────────────────────────

def _gamma_encode(x):
    """线性 0..1 float32 → sRGB 显示编码（piecewise）。"""
    out = np.where(
        x <= 0.0031308,
        x * 12.92,
        1.055 * np.power(x, 1.0 / 2.4, dtype=np.float32) - 0.055,
    ).astype(np.float32)
    return np.clip(out, 0.0, 1.0)


def _normalize_gains(g):
    """WB 乘子按 G 通道归一（dcraw 惯例 g=1）——保曝光语义不被 WB 抬亮。"""
    g = np.asarray(g, dtype=np.float32)
    if g[1] <= 0:
        return None
    return g / g[1]


# 基线曝光：线性亮度中位数拉到 18% 灰（经典 raw developer 基线）。没有它，
# 无提亮的线性解码在 gamma 编码后普遍偏暗（LibRaw auto_bright 的半尺寸/全尺寸
# 直方图不完全一致，会令预览与导出亮度漂移，所以自己做确定性的）。
_DEV_MEDIAN_GRAY = 0.18
_DEV_BASELINE_MIN, _DEV_BASELINE_MAX = 0.25, 16.0


def _tone_develop(x, exposure=0.0):
    """线性 float 显示值 → 基线曝光 / EV / 软肩部（0..1）。"""
    x = np.asarray(x, dtype=np.float32)
    lum = (x[..., 0] * np.float32(0.2126) + x[..., 1] * np.float32(0.7152)
           + x[..., 2] * np.float32(0.0722))
    med = float(np.median(lum[::16, ::16]))
    if med > 1e-5:
        g = _DEV_MEDIAN_GRAY / med
        x = x * np.float32(min(max(g, _DEV_BASELINE_MIN), _DEV_BASELINE_MAX))
    if exposure:
        x = x * np.float32(2.0 ** exposure)
    knee = np.float32(0.75)
    over = x > knee
    if over.any():
        x[over] = knee + (1.0 - knee) * np.tanh((x[over] - knee) / (1.0 - knee))
    return np.clip(x, 0.0, 1.0)


def develop_float(arr16, gains=None, exposure=0.0):
    """uint16 线性 → float32 显示线性（WB / 基线曝光 / EV / 软肩部后，0..1）。"""
    x = arr16.astype(np.float32) / 65535.0
    if gains is not None:
        g = _normalize_gains(gains)
        if g is not None:
            x = x * g
    return _tone_develop(x, exposure)


def apply_dev_math(arr16, gains=None, exposure=0.0):
    """uint16 线性数组 → 开发域数学 → sRGB gamma 编码 → uint8 数组。"""
    x = develop_float(arr16, gains=gains, exposure=exposure)
    return (_gamma_encode(x) * 255.0 + 0.5).astype(np.uint8)


# ── 解码 ─────────────────────────────────────────────────────────────────

# ── DCP 相机配置路径（0.15.0） ─────────────────────────────────────────────

def _profile_id(dev):
    pid = str((dev or {}).get("camera_profile") or "").strip()
    return pid if pid and pid != "builtin:neutral" else ""


def _postprocess_raw_camera(path, dev, half_size, cancel_check=None):
    """rawpy 输出相机线性 RGB（output_color=raw，不转 sRGB）。"""
    try:
        hm = rawpy.HighlightMode[_HIGHLIGHT_ENUM[dev["highlight_mode"]]]
    except (KeyError, AttributeError):
        hm = rawpy.HighlightMode.Clip
    kwargs = dict(
        half_size=half_size,
        no_auto_bright=True,
        output_bps=16,
        gamma=(1, 1),
        output_color=rawpy.ColorSpace.raw,
        highlight_mode=hm,
    )
    gains = _wb_gains(path, dev)
    if gains is not None:
        kwargs["use_camera_wb"] = False
        kwargs["use_auto_wb"] = False
    elif dev["wb_mode"] == "auto":
        kwargs["use_camera_wb"] = False
        kwargs["use_auto_wb"] = True
    else:
        kwargs["use_camera_wb"] = True
    with rawpy.imread(path) as raw:
        rgb = raw.postprocess(**kwargs)
    if cancel_check is not None and cancel_check():
        raise RuntimeError("cancelled")
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise RuntimeError(f"unexpected raw camera shape {arr.shape}")
    return arr, gains


def _develop_with_dcp(path, dev, half_size=False, cancel_check=None):
    """DCP 路径 → (float32 sRGB 编码显示数组, meta) 或 (None, err)。

    顺序：相机线性 RGB → WB 乘子 → DCP 矩阵（→线性 sRGB）→ 基线曝光/EV/
    软肩部 → ProfileToneCurve（可选）→ sRGB gamma 编码。"""
    try:
        import camera_profiles as cp
        profile = cp.resolve_profile(_profile_id(dev))
        if profile is None:
            return None, "profile not found"
        arr, gains = _postprocess_raw_camera(path, dev, half_size, cancel_check)
        x = arr.astype(np.float32) / 65535.0
        if gains is not None:
            g = _normalize_gains(gains)
            if g is not None:
                x = x * g[None, None, :].astype(np.float32)
        lin = cp.matrix_to_linear_srgb(x, profile)
        lin = np.clip(lin, 0.0, None)
        x = _tone_develop(lin, dev["exposure"])
        if profile.get("tone_curve"):
            x = cp.apply_tone_curve(x, profile)
        disp = _gamma_encode(np.clip(x, 0.0, 1.0))
        ori = _raw_orientation(path)
        disp = _orient_array(disp, ori).astype(np.float32)
        h, w = disp.shape[:2]
        meta = {"width": w, "height": h, "raw": True, "profile": True,
                "orientation": int(ori or 1), "cache": "miss"}
        return np.ascontiguousarray(disp), meta
    except RuntimeError as e:
        if str(e) == "cancelled":
            return None, "cancelled"
        return None, str(e)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _postprocess(path, dev, half_size, cancel_check=None):
    """LibRaw postprocess → uint16 线性数组。白平衡按 wb_mode 分派。"""
    try:
        hm = rawpy.HighlightMode[_HIGHLIGHT_ENUM[dev["highlight_mode"]]]
    except (KeyError, AttributeError):
        hm = rawpy.HighlightMode.Clip
    kwargs = dict(
        half_size=half_size,
        no_auto_bright=True,           # 亮度完全交给开发域 EV，不吃 LibRaw 自动提亮
        output_bps=16,
        gamma=(1, 1),                  # 要线性数据；显示编码自己做（apply_dev_math）
        output_color=rawpy.ColorSpace.sRGB,
        highlight_mode=hm,
    )
    gains = _wb_gains(path, dev)
    if gains is not None:
        # 手动/日光乘子传不进 LibRaw → 两旗全关拿到无 WB 的原始线性数据，
        # 乘子由 apply_dev_math 直接应用（乘子本身含 daylight 基准，G=1 归一）。
        kwargs["use_camera_wb"] = False
        kwargs["use_auto_wb"] = False
    elif dev["wb_mode"] == "auto":
        kwargs["use_camera_wb"] = False
        kwargs["use_auto_wb"] = True
    else:
        kwargs["use_camera_wb"] = True

    with rawpy.imread(path) as raw:
        rgb = raw.postprocess(**kwargs)
    if cancel_check is not None and cancel_check():
        raise RuntimeError("cancelled")
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise RuntimeError(f"unexpected postprocess shape {arr.shape}")
    return arr, gains


def _cache_dir():
    d = os.path.join(get_user_data_dir(), "develop")
    os.makedirs(d, exist_ok=True)
    return d


def _prune_cache():
    """总量超限时按 mtime 淘汰最旧的开发缓存（全尺寸 JPEG 很大，必须有配额）。"""
    try:
        d = _cache_dir()
        entries = []
        total = 0
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                entries.append((os.path.getmtime(p), os.path.getsize(p), p))
                total += entries[-1][1]
            except OSError:
                continue
        if total <= _CACHE_MAX_BYTES:
            return
        entries.sort()
        for _mt, size, p in entries:
            if total <= _CACHE_MAX_BYTES:
                break
            try:
                os.remove(p)
                total -= size
            except OSError:
                pass
    except Exception:
        pass


def develop_raw(path, dev=None, max_side=None, cancel_check=None):
    """RAW → demosaic 开发 → 8-bit sRGB PIL Image（带磁盘缓存）。

    max_side: 给定则输出不超过该长边（交互预览走半尺寸 demosaic 提速）。
    Returns (image, meta) 或 (None, error_msg)。meta 携带 width/height =
    开发后全尺寸（坐标基准——调用方据它换算 crop 缩放，与返回图实际尺寸无关）。"""
    if not _RAWPY_AVAILABLE:
        return None, "rawpy not available"
    if not is_raw(path):
        return None, "not a raw file"
    dev = normalize_dev(dev)
    try:
        st = os.stat(path)
    except OSError as e:
        return None, str(e)
    info = _raw_info(path)
    if not info:
        return None, "raw decode probe failed"
    fw, fh = info[0], info[1]
    meta = {"cache": "miss", "width": fw, "height": fh}

    bucket = "pv" if (max_side and max_side <= _PREVIEW_BUCKET_MAX) else "full"
    try:
        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    except Exception:
        mtime_ns = 0
    cache_path = os.path.join(
        _cache_dir(),
        f"{hashlib.md5(os.path.abspath(path).encode('utf-8')).hexdigest()[:16]}"
        f"_{st.st_size}_{mtime_ns}_{DEV_VERSION}_{_hash_dev(dev)}_{bucket}.jpg")
    if os.path.isfile(cache_path):
        try:
            img = Image.open(cache_path)
            img.load()
            return img.convert("RGB"), dict(meta, cache="hit")
        except Exception:
            try:
                os.remove(cache_path)
            except OSError:
                pass

    if cancel_check is not None and cancel_check():
        return None, "cancelled"
    try:
        half = bucket == "pv"
        if _profile_id(dev):
            disp_f, perr = _develop_with_dcp(path, dev, half_size=half,
                                             cancel_check=cancel_check)
            if disp_f is None:
                _log(f"develop_raw: DCP profile failed ({perr}), fallback neutral", "warn")
                arr, gains = _postprocess(path, dev, half_size=half, cancel_check=cancel_check)
                arr8 = apply_dev_math(arr, gains=gains, exposure=dev["exposure"])
                arr8 = _orient_array(arr8, info[2])
            else:
                arr8 = np.clip(np.rint(disp_f * 255.0), 0, 255).astype(np.uint8)
        else:
            arr, gains = _postprocess(path, dev, half_size=half, cancel_check=cancel_check)
            arr8 = apply_dev_math(arr, gains=gains, exposure=dev["exposure"])
            arr8 = _orient_array(arr8, info[2])
    except RuntimeError as e:
        if str(e) == "cancelled":
            return None, "cancelled"
        return None, str(e)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"

    img = Image.fromarray(arr8, "RGB")

    if max_side:
        scale = min(1.0, float(max_side) / max(img.size))
        if scale < 1.0:
            img = img.resize((max(1, int(img.size[0] * scale)),
                              max(1, int(img.size[1] * scale))), Image.LANCZOS)
    try:
        tmp = cache_path + ".tmp"
        img.save(tmp, "JPEG", quality=92)
        os.replace(tmp, cache_path)
        _prune_cache()
    except Exception:
        pass
    return img, meta


# ── 0.12.0：线性合成输入（HDR 包围 / RAW 堆栈共享）──────────────────────

def srgb_to_linear(x):
    """sRGB 显示编码 0..1 → 线性光 0..1（float32，逐元素）。"""
    c = np.asarray(x, dtype=np.float32)
    lo = c / np.float32(12.92)
    hi = np.power((np.maximum(c, 0.0) + np.float32(0.055)) / np.float32(1.055),
                  np.float32(2.4))
    return np.where(c <= np.float32(0.04045), lo, hi).astype(np.float32)


def linear_to_srgb(x):
    """线性光 0..1 → sRGB 显示编码 0..1（raw_develop._gamma_encode 公共版）。"""
    c = np.clip(np.asarray(x, dtype=np.float32), 0.0, None)
    return _gamma_encode(c)


def decode_linear(path, cancel_check=None, half_size=False):
    """RAW → 16-bit 线性 RGB（camera WB、no_auto_bright、按 EXIF 方向转正）。

    与 develop_raw 的区别：不做基线曝光(18% 灰)/EV/软肩部/伽马编码，
    保留各帧真实线性曝光关系，供 HDR 包围合成与 RAW 堆栈消费。
    返回 (uint16 HxWx3 数组, meta)；失败 → (None, 错误字符串)。
    """
    if not _RAWPY_AVAILABLE:
        return None, "rawpy not available"
    if not is_raw(path):
        return None, "not a raw file"
    try:
        info = _raw_info(path)
        if not info:
            return None, "raw decode probe failed"
        fw, fh, ori = info
        with rawpy.imread(path) as raw:
            kwargs = dict(
                half_size=bool(half_size),
                no_auto_bright=True,
                output_bps=16,
                gamma=(1, 1),
                output_color=rawpy.ColorSpace.sRGB,
                use_camera_wb=True,
                use_auto_wb=False,
            )
            try:
                kwargs["highlight_mode"] = rawpy.HighlightMode.Clip
            except Exception:
                pass
            arr = np.asarray(raw.postprocess(**kwargs))
        if cancel_check is not None and cancel_check():
            raise RuntimeError("cancelled")
        if arr.ndim != 3 or arr.shape[2] < 3:
            return None, f"unexpected linear shape {arr.shape}"
        arr = arr[..., :3]
        if arr.dtype != np.uint16:
            arr = np.clip(arr, 0, 65535).astype(np.uint16)
        arr = _orient_array(arr, ori)
        h, w = arr.shape[:2]
        meta = {"width": w, "height": h, "raw": True,
                "orientation": int(ori or 1), "full_width": fw, "full_height": fh}
        return np.ascontiguousarray(arr), meta
    except RuntimeError as e:
        if str(e) == "cancelled":
            return None, "cancelled"
        return None, str(e)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _pil_load_rgb(path):
    """读取非 RAW 图为 (PIL RGB 已转正, exif_bytes)。16-bit TIFF 走 tifffile 回退。"""
    from PIL import ImageOps
    try:
        img = Image.open(path)
        img.load()
        exif = b""
        try:
            exif = img.info.get("exif") or b""
        except Exception:
            pass
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        return img, exif
    except Exception:
        # Pillow 不能可靠读 RGB 16-bit TIFF；用 tifffile 读成 8-bit 供合成输入
        import tifffile
        arr = tifffile.imread(path)
        if arr.ndim == 3 and arr.shape[2] >= 3:
            a = arr[..., :3]
            if a.dtype == np.uint16:
                a = (a.astype(np.float32) / 257.0).clip(0, 255).astype(np.uint8)
            else:
                a = np.clip(a, 0, 255).astype(np.uint8)
            return Image.fromarray(a, "RGB"), b""
        raise


def load_linear(path, cancel_check=None):
    """任意支持图片 → 16-bit 线性 RGB（RAW 原生线性；JPEG/PNG/TIFF 反 sRGB）。

    返回 (uint16 HxWx3 数组, meta)。meta: width/height/raw/exif。
    失败 → (None, 错误字符串)。
    """
    ext = os.path.splitext(str(path))[1].lower()
    if _RAWPY_AVAILABLE and ext in RAW_EXTS:
        arr, meta = decode_linear(path, cancel_check=cancel_check)
        if arr is not None:
            return arr, meta
        if meta == "cancelled":
            return None, meta
        # RAW 解码失败不静默用内嵌预览冒充线性数据——合成必须真实 RAW 数据
        return None, f"RAW 线性解码失败: {meta}"
    if cancel_check is not None and cancel_check():
        return None, "cancelled"
    # 0.16.0：16-bit TIFF 输入（HDR 全景中间片等）保留 16-bit 精度反 sRGB
    if ext in (".tif", ".tiff"):
        try:
            import tifffile
            arr = tifffile.imread(path)
            if arr.ndim == 2:
                arr = np.repeat(arr[..., None], 3, axis=2)
            if arr.ndim == 3 and arr.shape[2] >= 3:
                a = arr[..., :3]
                if a.dtype == np.uint16:
                    disp = a.astype(np.float32) / 65535.0
                elif np.issubdtype(a.dtype, np.floating):
                    disp = np.clip(a.astype(np.float32), 0.0, 1.0)
                else:
                    disp = a.astype(np.float32) / 255.0
                lin = srgb_to_linear(disp)
                arr16 = np.clip(np.rint(lin * 65535.0), 0, 65535).astype(np.uint16)
                h, w = arr16.shape[:2]
                return np.ascontiguousarray(arr16), {
                    "width": w, "height": h, "raw": False, "exif": b""}
        except Exception:
            pass  # 读不了再走 PIL 回退
    try:
        img, exif = _pil_load_rgb(path)
        arr8 = np.asarray(img, dtype=np.uint8)
        lin = srgb_to_linear(arr8.astype(np.float32) / 255.0)
        arr16 = np.clip(np.rint(lin * 65535.0), 0, 65535).astype(np.uint16)
        h, w = arr8.shape[:2]
        meta = {"width": w, "height": h, "raw": False, "exif": exif}
        return np.ascontiguousarray(arr16), meta
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def develop_raw_float(path, dev=None, cancel_check=None):
    """RAW → 开发（float32 sRGB 编码显示值 0..1）。0.15.0 16-bit 管线入口。"""
    if not _RAWPY_AVAILABLE:
        return None, "rawpy not available"
    if not is_raw(path):
        return None, "not a raw file"
    dev = normalize_dev(dev)
    try:
        if _profile_id(dev):
            disp_f, perr = _develop_with_dcp(path, dev, half_size=False,
                                             cancel_check=cancel_check)
            if disp_f is not None:
                h, w = disp_f.shape[:2]
                return disp_f, {"width": w, "height": h, "raw": True,
                                "orientation": 1, "profile": True}
            _log(f"develop_raw_float: DCP profile failed ({perr}), fallback neutral", "warn")
        arr, gains = _postprocess(path, dev, half_size=False,
                                  cancel_check=cancel_check)
        x = develop_float(arr, gains=gains, exposure=dev["exposure"])
        disp = _gamma_encode(x)
        ori = _raw_orientation(path)
        arr_f = _orient_array(disp, ori).astype(np.float32)
        h, w = arr_f.shape[:2]
        return np.ascontiguousarray(arr_f), {
            "width": w, "height": h, "raw": True,
            "orientation": int(ori or 1),
        }
    except RuntimeError as e:
        if str(e) == "cancelled":
            return None, "cancelled"
        return None, str(e)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def develop_raw_16bit(path, dev=None, cancel_check=None):
    """RAW → 开发（无 max_side）→ (8bit PIL 显示视图, uint16 数组)。"""
    if not _RAWPY_AVAILABLE:
        return None, None, "rawpy not available"
    dev = normalize_dev(dev)
    try:
        if _profile_id(dev):
            disp_f, perr = _develop_with_dcp(path, dev, half_size=False,
                                             cancel_check=cancel_check)
            if disp_f is not None:
                arr16 = np.clip(np.rint(disp_f * 65535.0), 0, 65535).astype(np.uint16)
                img8 = Image.fromarray(
                    np.clip(np.rint(disp_f * 255.0), 0, 255).astype(np.uint8), "RGB")
                return img8, arr16, None
            _log(f"develop_raw_16bit: DCP profile failed ({perr}), fallback neutral", "warn")
        arr, gains = _postprocess(path, dev, half_size=False, cancel_check=cancel_check)
    except Exception as e:
        return None, None, f"{type(e).__name__}: {e}"
    x = develop_float(arr, gains=gains, exposure=dev["exposure"])
    disp = _gamma_encode(x)
    ori = _raw_orientation(path)
    arr16 = _orient_array((disp * 65535.0 + 0.5).astype(np.uint16), ori)
    img8 = Image.fromarray(_orient_array((disp * 255.0 + 0.5).astype(np.uint8), ori), "RGB")
    return img8, arr16, None


# ── EXIF orientation / 尺寸（一次 rawpy open 读全） ──────────────────────
# LibRaw 不透出 Orientation；从内嵌预览读 tag，numpy 转正（test_raw_develop
# 用 PIL transpose 做基准逐项校验这张表）。

_ORI_NUMPY = {
    2: lambda a: a[:, ::-1, :],                                  # 镜像水平
    3: lambda a: a[::-1, ::-1, :],                               # 旋转 180
    4: lambda a: a[::-1, :, :],                                  # 镜像垂直
    5: lambda a: a.transpose(1, 0, 2),                           # 主对角转置
    6: lambda a: np.rot90(a, 3, axes=(0, 1)),                    # 90° 顺时针
    7: lambda a: np.fliplr(np.rot90(a, 1, axes=(0, 1))),         # 副对角转置
    8: lambda a: np.rot90(a, 1, axes=(0, 1)),                    # 90° 逆时针
}

_ORI_SWAP = (5, 6, 7, 8)     # 这些方向会交换宽高


def _orient_array(a, ori):
    fn = _ORI_NUMPY.get(int(ori) if ori else 1)
    return fn(a) if fn is not None else a


def _raw_info(path):
    """一次 rawpy open → (全尺寸宽, 高〔已按 Orientation 转正〕, ori)。
    打不开 → None。"""
    try:
        with rawpy.imread(path) as raw:
            w, h = int(raw.sizes.width), int(raw.sizes.height)
            ori = 1
            try:
                thumb = raw.extract_thumb()
                if thumb and thumb.format == rawpy.ThumbFormat.JPEG:
                    import io
                    exif = Image.open(io.BytesIO(thumb.data)).getexif()
                    ori = int(exif.get(0x0112) or 1)
            except Exception:
                pass
        if ori in _ORI_SWAP:
            w, h = h, w
        return (w, h, ori)
    except Exception:
        return None


def _raw_orientation(path):
    info = _raw_info(path)
    return info[2] if info else 1


def raw_dimensions(path):
    """开发（含 EXIF 转正）后的像素尺寸 (w, h)。不 demosaic，毫秒级。
    失败 → None（调用方回退内嵌预览尺寸）。"""
    info = _raw_info(path)
    return (info[0], info[1]) if info else None


def as_shot_kelvin(path):
    """照片 AsShot 物理色温（K）——camera_whitebalance R/B 乘子比反演，
    daylight 预设（5200K）锚定 κ（同一做法先例：
    photo_s_plugin_auto_tone pipeline._ashot_kelvin）。非 RAW/元数据缺失 → None。
    用途：编辑器手动色温滑杆的初值（LR 的 Temp 滑杆就从 AsShot 起步）。"""
    try:
        camera, daylight = _raw_wb_meta(path)
        if not camera or not daylight:
            return None
        from photo_s.adjust import _kelvin_rgb
        c5200 = _kelvin_rgb(_WB_ANCHOR_K)
        if min(c5200[0], c5200[2]) <= 0 or camera[0] == camera[2]:
            return None
        kappa = (daylight[0] / daylight[2]) / (c5200[0] / c5200[2])
        target_br = (camera[2] / camera[0]) * kappa   # 等效 sRGB b/r（黑体单调，二分）
        lo, hi = 1500.0, 20000.0
        for _ in range(50):
            mid = (lo + hi) / 2.0
            c = _kelvin_rgb(mid)
            if c[2] / c[0] < target_br:
                lo = mid
            else:
                hi = mid
        return round((lo + hi) / 2.0)
    except Exception:
        return None


def clear_dev_cache(path=None):
    """清开发缓存。path 给定时只清该文件；否则全清。返回删除数。"""
    d = _cache_dir()
    n = 0
    prefix = ""
    if path:
        try:
            prefix = hashlib.md5(os.path.abspath(path).encode("utf-8")).hexdigest()[:16] + "_"
        except OSError:
            return 0
    for name in os.listdir(d):
        if name.startswith(prefix):
            try:
                os.remove(os.path.join(d, name))
                n += 1
            except OSError:
                pass
    return n


def cache_stats():
    """开发缓存统计（0.16.0：设置页缓存管理汇总用）。"""
    out = {"dir": "", "count": 0, "bytes": 0, "cap_bytes": _CACHE_MAX_BYTES}
    try:
        d = _cache_dir()
        out["dir"] = d
        for fn in os.listdir(d):
            fp = os.path.join(d, fn)
            try:
                if os.path.isfile(fp):
                    out["count"] += 1
                    out["bytes"] += os.path.getsize(fp)
            except OSError:
                pass
    except Exception:
        pass
    return out


def clear_cache(path=None):
    """清开发缓存（同 clear_dev_cache，额外返回释放字节数）。"""
    info = cache_stats()
    before = info["bytes"]
    n = clear_dev_cache(path)
    after = cache_stats()["bytes"]
    return {"deleted": n, "freed_bytes": max(0, before - after), "dir": info["dir"]}
