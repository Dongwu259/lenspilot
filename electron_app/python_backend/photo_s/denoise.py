"""
PhotoS - Denoising (OpenCV non-local means, optional dependency)

Classic NLM denoise for high-ISO / low-light photos. Requires the optional
`enhance` extra: `pip install 'photo-s-tools[enhance]'` (opencv-python-headless).
"""

import numpy as np
from PIL import Image


def _cv2():
    try:
        import cv2
        return cv2
    except ImportError:
        raise RuntimeError(
            "denoise requires the optional dependency: "
            "pip install 'photo-s-tools[enhance]' (opencv-python-headless)")


def apply_denoise(img: Image.Image, strength: float = 10.0) -> Image.Image:
    """Non-local means denoise (colored). ``strength`` ~3-20 (typical 10).

    Alpha is preserved; EXIF/ICC in ``img.info`` is copied onto the result.
    Raises RuntimeError if OpenCV is not installed.
    """
    cv2 = _cv2()
    alpha = None
    if img.mode in ("RGBA", "LA", "P"):
        # Any alpha-carrying mode: keep the alpha band, denoise the RGB view,
        # then re-attach (LA previously lost its alpha band entirely).
        rgba = img.convert("RGBA")
        alpha = rgba.split()[-1]
        rgb = rgba.convert("RGB")
    elif img.mode == "L":
        rgb = img
    else:
        rgb = img.convert("RGB")

    arr = np.array(rgb)
    h = float(strength)
    if img.mode == "L":
        out = cv2.fastNlMeansDenoising(arr, None, h, 7, 21)
    else:
        out = cv2.fastNlMeansDenoisingColored(arr, None, h, h, 7, 21)

    result = Image.fromarray(out)
    result.info = dict(img.info)
    if alpha is not None:
        result = result.convert("RGB")
        result.putalpha(alpha)
    return result


def apply_noise_reduction(img: Image.Image, luminance: float = 0.0,
                          color: float = 0.0, detail: float = 50.0,
                          contrast: float = 0.0) -> Image.Image:
    """Split luminance / color noise reduction (Lightroom-direction).

    ``luminance`` 0..100: non-local-means on the Y channel.
    ``color`` 0..100: non-local-means on Cr/Cb only (chroma blotches).
    ``detail`` 0..100: how much of the original luma residual is blended
    back (0 = smoothest, 100 = keeps ~60% detail — never fully undoes NR).
    ``contrast`` 0..100: light local contrast added to luma after NR.
    Requires OpenCV; alpha and ``img.info`` are preserved.
    """
    try:
        lum = max(0.0, min(100.0, float(luminance or 0.0)))
        col = max(0.0, min(100.0, float(color or 0.0)))
        det = max(0.0, min(100.0, float(50.0 if detail is None else detail)))
        con = max(0.0, min(100.0, float(contrast or 0.0)))
    except (TypeError, ValueError):
        return img
    if lum < 1e-3 and col < 1e-3:
        return img
    cv2 = _cv2()
    alpha = None
    src_mode = img.mode
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        alpha = rgba.split()[-1]
        rgb = rgba.convert("RGB")
    elif img.mode == "L":
        rgb = img
    else:
        rgb = img.convert("RGB")

    arr = np.array(rgb)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    ycrcb = cv2.cvtColor(arr, cv2.COLOR_RGB2YCrCb)
    y_u8 = ycrcb[..., 0]
    cr = ycrcb[..., 1]
    cb = ycrcb[..., 2]

    y_f = y_u8.astype(np.float32)
    if lum > 1e-3:
        h = float(lum) * 0.6
        y_den = cv2.fastNlMeansDenoising(y_u8, None, h, 7, 21).astype(np.float32)
        y_new = y_den + (det / 100.0) * 0.6 * (y_f - y_den)
    else:
        y_new = y_f
    if col > 1e-3:
        hc = float(col) * 0.4
        cr = cv2.fastNlMeansDenoising(cr, None, hc, 7, 21)
        cb = cv2.fastNlMeansDenoising(cb, None, hc, 7, 21)
    if con > 1e-3:
        blur = cv2.GaussianBlur(y_new, (0, 0), 10.0)
        y_new = y_new + (con / 100.0) * 0.3 * (y_new - blur)

    ycrcb[..., 0] = np.clip(np.rint(y_new), 0, 255).astype(np.uint8)
    ycrcb[..., 1] = np.asarray(cr, dtype=np.uint8)
    ycrcb[..., 2] = np.asarray(cb, dtype=np.uint8)
    out = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2RGB)
    result = Image.fromarray(out)
    if src_mode == "L":
        result = result.convert("L")
    result.info = dict(img.info)
    if alpha is not None:
        result = result.convert("RGB")
        result.putalpha(alpha)
    return result
