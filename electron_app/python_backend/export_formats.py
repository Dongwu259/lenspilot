"""export_formats.py — 扩展导出格式（PSD 8/16-bit / HEIC / AVIF / 16-bit TIFF）

- PSD：自研最小扁平 RGB writer（header + 可选 ICC 资源 1039 + raw planar
  图像数据），支持 8-bit 与 16-bit（大端 planar），不引入 psd-tools 依赖。
- TIFF16：tifffile 写 uint16 RGB，可嵌入 ICC（tag 34675）。
- HEIC / AVIF：pillow_heif（打包已 --collect-all=pillow_heif）。
"""

import os
import struct

import numpy as np
from PIL import Image


def save_psd(img, path: str, icc_profile=None, bit_depth: int = 8) -> str:
    """写扁平 PSD（8-bit 或 16-bit RGB，无图层）。

    ``img``: 8-bit → PIL Image 或 uint8 HxWx3 ndarray；16-bit → uint16 HxWx3
    ndarray（Pillow 不支持 RGB 16-bit）。alpha 被忽略（文档展平）。"""
    depth = 16 if int(bit_depth or 8) == 16 else 8
    if depth == 16:
        if isinstance(img, Image.Image):
            raise ValueError("16-bit PSD 需要 uint16 ndarray 输入")
        arr = np.asarray(img)
        if arr.ndim != 3 or arr.shape[2] < 3:
            raise ValueError("16-bit PSD 需要 HxWx3 uint16 数组")
        if arr.dtype != np.uint16:
            arr = np.clip(np.rint(arr.astype(np.float64)), 0, 65535).astype(np.uint16)
        arr = arr[..., :3]
    else:
        if isinstance(img, Image.Image):
            if img.mode != "RGB":
                img = img.convert("RGB")
            arr = np.asarray(img, dtype=np.uint8)
        else:
            arr = np.asarray(img)
            if arr.dtype != np.uint8:
                arr = np.clip(np.rint(arr.astype(np.float64)), 0, 255).astype(np.uint8)
            if arr.ndim != 3 or arr.shape[2] < 3:
                raise ValueError("PSD 需要 HxWx3 数组")
            arr = arr[..., :3]
    h, w = arr.shape[:2]
    chunks = []
    chunks.append(b"8BPS" + struct.pack(">H", 1) + b"\x00" * 6)
    chunks.append(struct.pack(">HIIHH", 3, int(h), int(w), depth, 3))
    chunks.append(struct.pack(">I", 0))  # Color Mode Data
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
    if depth == 16:
        for c in range(3):
            plan = np.ascontiguousarray(arr[..., c].astype(">u2"))
            chunks.append(plan.tobytes())
    else:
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


def save_tiff16(arr16, path: str, icc_profile=None) -> str:
    """写 16-bit RGB TIFF（tifffile）；可选嵌入 ICC（tag 34675）。"""
    import tifffile
    arr = np.asarray(arr16)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("TIFF16 需要 HxWx3 数组")
    arr = np.ascontiguousarray(arr[..., :3])
    if arr.dtype != np.uint16:
        arr = np.clip(np.rint(arr.astype(np.float64)), 0, 65535).astype(np.uint16)
    kw = {"photometric": "rgb"}
    if icc_profile:
        icc = bytes(icc_profile)
        kw["extratags"] = [(34675, "B", len(icc), icc, False)]
    tifffile.imwrite(path, arr, **kw)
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


def save_export_image(out, path: str, fmt: str, quality: int = 90,
                      pil_fmt=None, save_kw=None, icc_profile=None,
                      bit_depth: int = 8) -> str:
    """统一分派：PSD/HEIC/AVIF 走扩展 writer，其余沿用 PIL save_kw。"""
    fmt = str(fmt or "JPEG").upper()
    if fmt == "PSD":
        return save_psd(out, path, icc_profile=icc_profile, bit_depth=bit_depth)
    if fmt in ("HEIC", "AVIF"):
        return save_heif_avif(out, path, fmt=pil_fmt or ("HEIF" if fmt == "HEIC" else "AVIF"),
                              quality=quality, icc_profile=icc_profile)
    out.save(path, pil_fmt, **(save_kw or {}))
    return path
