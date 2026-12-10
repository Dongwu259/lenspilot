"""catalog_meta.py — 目录导入用的轻量元数据读取（0.10.0）

不解码出图：RAW 用 rawpy 读头部（camera/lens/iso/shutter/aperture/focal/拍摄时间），
非 RAW 用 Pillow EXIF；失败一律静默降级（文件名参数仍可入库），拍摄时间缺失用 mtime。
输出字段与 catalog_db.photos 对齐。
"""

import os
import time

from utils import RAW_EXTS


def _clean(v):
    if v is None:
        return None
    if isinstance(v, bytes):
        try:
            v = v.decode("utf-8", errors="replace")
        except Exception:
            return None
    if isinstance(v, str):
        v = v.strip().strip("\x00")
        return v or None
    return v


def _to_float(v):
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _to_int(v):
    f = _to_float(v)
    return int(round(f)) if f is not None else None


def _fmt_shutter(seconds):
    f = _to_float(seconds)
    if not f or f <= 0:
        return None
    if f >= 1:
        return f"{f:.0f}s" if abs(f - round(f)) < 0.05 else f"{f:.1f}s"
    return f"1/{1.0 / f:.0f}s"


def _parse_exif_date(v):
    v = _clean(v)
    if not v:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y:%m:%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return int(time.mktime(time.strptime(v[:19], fmt)))
        except Exception:
            continue
    return None


def _camera(make, model):
    make, model = _clean(make), _clean(model)
    if make and model:
        return model if model.lower().startswith(make.lower()) else f"{make} {model}"
    return model or make


def _read_raw(path):
    """RAW 头部元数据。兼容 rawpy 新旧 API：
    旧版 raw.metadata（make/model/lens/iso_speed/shutter/aperture/focal_len），
    0.27 起 raw.other（iso_speed/shutter_speed/aperture/focal_length/timestamp）
    + raw.lens.model；make/model 缺失时读内嵌 JPEG 缩略图的 EXIF。
    """
    import rawpy
    from io import BytesIO
    from PIL import Image

    with rawpy.imread(path) as raw:
        meta = getattr(raw, "metadata", None)
        other = getattr(raw, "other", None)

        def pick(meta_name, other_name):
            v = getattr(meta, meta_name, None) if meta is not None else None
            if v is None and other is not None:
                v = getattr(other, other_name, None)
            return v

        w = h = None
        try:
            w, h = int(raw.sizes.width), int(raw.sizes.height)
            if int(getattr(raw.sizes, "flip", 0) or 0) in (5, 6):
                w, h = h, w
        except Exception:
            pass

        ts = None
        dt = pick("timestamp", "timestamp")
        try:
            ts = int(dt.timestamp()) if dt else None
        except Exception:
            ts = None

        make = getattr(meta, "make", None) if meta is not None else None
        model = getattr(meta, "model", None) if meta is not None else None
        lens = getattr(meta, "lens", None) if meta is not None else None
        if not lens:
            li = getattr(raw, "lens", None)
            lens = getattr(li, "model", None) if li is not None else None

        # make/model 不在 raw.other 里：从内嵌 JPEG 缩略图 EXIF 补（失败静默）
        if not make or not model:
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    img = Image.open(BytesIO(thumb.data))
                    ex = img.getexif()
                    sub = {}
                    try:
                        sub = ex.get_ifd(0x8769)
                    except Exception:
                        pass
                    make = make or ex.get(271)
                    model = model or ex.get(272)
                    lens = lens or sub.get(42036) or ex.get(42036)
                    if not ts:
                        ts = _parse_exif_date(sub.get(36867) or ex.get(36867))
            except Exception:
                pass

        return {
            "width": w, "height": h,
            "camera": _camera(make, model),
            "lens": _clean(lens),
            "iso": _to_int(pick("iso_speed", "iso_speed")),
            "aperture": _to_float(pick("aperture", "aperture")),
            "shutter": _fmt_shutter(pick("shutter", "shutter_speed")),
            "focal_length": _to_float(pick("focal_len", "focal_length")),
            "date_taken": ts, "date_src": "exif" if ts else None,
        }


def _read_pillow(path):
    from PIL import Image
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:
        pass
    with Image.open(path) as img:
        w, h = img.size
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
        ts = _parse_exif_date(tags.get(36867) or tags.get(36868))
        return {
            "width": int(w), "height": int(h),
            "camera": _camera(tags.get(271), tags.get(272)),
            "lens": _clean(tags.get(42036)),
            "iso": _to_int(tags.get(34855)),
            "aperture": _to_float(tags.get(33437)),
            "shutter": _fmt_shutter(tags.get(33434)),
            "focal_length": _to_float(tags.get(37386)),
            "date_taken": ts, "date_src": "exif" if ts else None,
        }


def read_metadata(path):
    """返回 {width,height,camera,lens,iso,aperture,shutter,focal_length,
    date_taken,date_src}；任何异常都降级为 mtime。"""
    ext = os.path.splitext(path)[1].lower()
    out = {
        "width": None, "height": None, "camera": None, "lens": None,
        "iso": None, "aperture": None, "shutter": None, "focal_length": None,
        "date_taken": None, "date_src": None,
    }
    try:
        if ext in RAW_EXTS:
            out.update(_read_raw(path))
        else:
            out.update(_read_pillow(path))
    except Exception:
        pass
    if not out.get("date_taken"):
        try:
            out["date_taken"] = int(os.path.getmtime(path))
            out["date_src"] = "mtime"
        except Exception:
            out["date_taken"] = None
    return out
