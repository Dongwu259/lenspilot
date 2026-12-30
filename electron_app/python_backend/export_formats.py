"""export_formats.py — 0.14.0 扩展导出格式（PSD 扁平 / HEIC / AVIF）

- PSD：自研最小扁平 8-bit RGB writer（header + 可选 ICC 资源 1039 +
  raw planar 图像数据），不引入 psd-tools 依赖。
- HEIC / AVIF：pillow_heif（打包已 --collect-all=pillow_heif）。
"""

import os
import struct

import numpy as np
from PIL import Image


def save_psd(img: Image.Image, path: str, icc_profile=None) -> str:
    """写扁平 8-bit RGB PSD。alpha 被忽略（文档展平）。"""
    if img.mode != "RGB":
        img = img.convert("RGB")
    w, h = img.size
    arr = np.asarray(img, dtype=np.uint8)
    chunks = []
    # Header: 8BPS, version 1, 6 reserved bytes, channels=3, H, W, depth=8, RGB(3)
    chunks.append(b"8BPS" + struct.pack(">H", 1) + b"\x00" * 6)
    chunks.append(struct.pack(">HIIHH", 3, int(h), int(w), 8, 3))
    chunks.append(struct.pack(">I", 0))  # Color Mode Data
    # Image Resources: optional ICC profile (id 1039)
    res = b""
    if icc_profile:
        icc = bytes(icc_profile)
        name = b""
        pascal = bytes([len(name)]) + name
        if len(pascal) % 2:
            pascal += b"\x00"
        block = (b"8BIM" + struct.pack(">H", 1039) + pascal
                 + struct.pack(">I", len(icc)) + icc)
        if len(icc) % 2:
            block += b"\x00"
        res = block
    chunks.append(struct.pack(">I", len(res)) + res)
    chunks.append(struct.pack(">I", 0))  # Layer and Mask Info
    chunks.append(struct.pack(">H", 0))  # Image Data: raw, planar RGB
    for c in range(3):
        chunks.append(np.ascontiguousarray(arr[..., c]).tobytes())

    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(b"".join(chunks))
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise
    return path


def save_heif_avif(img: Image.Image, path: str, fmt: str = "HEIF",
                   quality: int = 90, icc_profile=None) -> str:
    """写 HEIC（fmt=HEIF）或 AVIF。需要 pillow_heif。"""
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception as e:
        raise RuntimeError(f"HEIC/AVIF 导出需要 pillow-heif: {e}")
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    q = max(1, min(100, int(quality or 90)))
    kw = {"quality": q}
    if icc_profile:
        try:
            kw["icc_profile"] = icc_profile
        except Exception:
            pass
    tmp = path + ".tmp"
    try:
        try:
            img.save(tmp, format=fmt, **kw)
        except Exception:
            # 某些 pillow-heif 版本不接受 icc_profile kwarg —— 去掉后重试
            kw.pop("icc_profile", None)
            img.save(tmp, format=fmt, **kw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise
    return path


def save_export_image(out: Image.Image, path: str, fmt: str, quality: int = 90,
                      pil_fmt=None, save_kw=None, icc_profile=None) -> str:
    """统一分派：PSD/HEIC/AVIF 走扩展 writer，其余沿用 PIL save_kw。"""
    fmt = str(fmt or "JPEG").upper()
    if fmt == "PSD":
        return save_psd(out, path, icc_profile=icc_profile)
    if fmt in ("HEIC", "AVIF"):
        return save_heif_avif(out, path, fmt=pil_fmt or ("HEIF" if fmt == "HEIC" else "AVIF"),
                              quality=quality, icc_profile=icc_profile)
    out.save(path, pil_fmt, **(save_kw or {}))
    return path
