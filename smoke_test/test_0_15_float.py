#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_15_float.py — 0.15.0 float32 16-bit 渲染管线 + 16-bit 导出

覆盖：
  - 浮点管线与 8-bit 管线逐算子 / 组合 parity（阈值在用例内固定）
  - 16-bit 精度证据（TIFF16 dtype=uint16、>256 级、ICC 嵌入；PSD16 header/planar）
  - 任意照片/任意编辑（曲线/HSL/色轮/蒙版/污点/去边/透视/裁剪/输出锐化/重命名）
  - 16-bit 不支持格式/非法色彩空间报错；8-bit PSD 兼容
运行：python smoke_test/test_0_15_float.py
"""
import os
import struct
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp015_float_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import editor_render as er  # noqa: E402
import render_float as rf  # noqa: E402
import photo_editor as pe  # noqa: E402
import color_profiles as cp  # noqa: E402
import tifffile  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]", name, detail)
    else:
        FAIL += 1
        print("  [FAIL]", name, detail)


def make_photo(path, w=200, h=140):
    rng = np.random.default_rng(11)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32) / max(h, w)
    base = np.stack([
        0.45 + 0.30 * np.sin(xx * 8) + 0.10 * xx,
        0.42 + 0.25 * yy,
        0.55 - 0.20 * xx + 0.10 * np.sin(yy * 6),
    ], -1)
    img = np.clip((base + 0.008 * rng.standard_normal((h, w, 3))) * 255, 0, 255)
    im = Image.fromarray(img.astype(np.uint8), "RGB")
    ex = Image.Exif()
    ex[271] = "TestMake"; ex[272] = "TestModel"
    ex[36867] = "2026:12:21 10:20:30"; ex[36868] = "2026:12:21 10:20:30"
    ex[33437] = 2.8; ex[33434] = 1 / 250; ex[37386] = 50.0; ex[34855] = 200
    im.save(path, "JPEG", quality=95, exif=ex)
    return path


def parity(tmp, name, edits, mean_lim, p99_lim):
    p = os.path.join(tmp, "p.jpg")
    pil = Image.open(p).convert("RGB")
    pil.info["lp_focal_mm"] = 50.0
    arr = rf.decode_float(p, {})[0]
    lp = er.apply_edits(pil, edits)
    fp = rf.apply_geometry_float(arr, edits, focal_mm=50.0)
    fp = rf.apply_pixel_float(fp, edits)
    l = np.asarray(lp.convert("RGB"), np.float32)
    f = np.clip(np.rint(fp * 255), 0, 255)
    if l.shape != f.shape:
        check(False, name + " parity", f"shape {l.shape} vs {f.shape}")
        return
    d = np.abs(l - f)
    m, p99 = float(d.mean()), float(np.percentile(d, 99))
    check(m <= mean_lim and p99 <= p99_lim, name + " parity",
          f"mean={m:.2f} p99={p99:.1f} max={d.max():.0f}")


def main():
    tmp = tempfile.mkdtemp(prefix="lp015_float_case_")
    jpg = make_photo(os.path.join(tmp, "p.jpg"))

    # 1) 逐算子/组合 parity
    parity(tmp, "tone", {"exposure": 0.6, "contrast": 1.2, "saturation": 1.15,
                         "warmth": 0.3, "shadows": 0.3, "highlights": -0.2,
                         "whites": 0.2, "blacks": -0.2}, 3.0, 6.0)
    parity(tmp, "detail",
           {"sharpen": {"amount": 70, "radius": 1.2, "detail": 35, "masking": 20},
            "clarity": 0.4, "texture": 0.3, "dehaze": 0.2, "vibrance": 0.4}, 2.0, 6.0)
    parity(tmp, "grade",
           {"levels": [10, 245, 1.1],
            "curves": {"rgb": [(0, 0), (64, 75), (192, 200), (255, 255)]},
            "hsl": {"red": (8, 0.2, -0.1), "blue": (-10, 0.1, 0.15)},
            "color_grading": {"shadows": (30, 0.4, 0.1), "highlights": (210, 0.3, -0.1)},
            "color_wheels": {"shadows": [30, 0.3, 0.05], "highlights": [210, 0.2, -0.05]}},
           1.2, 4.0)
    parity(tmp, "wb/calibration", {"wb_temp": 6500, "wb_tint": 20,
                                   "calibration": {"shadows_tint": 15, "r_hue": 10, "b_sat": -10}},
           0.8, 2.0)
    parity(tmp, "vignette/grain", {"vignette": [0.5, 0.4, 0.6], "grain": [0.3, 2.0]}, 1.0, 3.0)
    parity(tmp, "grayscale", {"grayscale": True}, 0.1, 0.1)
    parity(tmp, "sepia", {"sepia": True}, 0.1, 1.0)
    parity(tmp, "optics legacy", {"optics": {"distortion": 25, "ca_r": 10,
                                             "ca_b": -8, "vig": 20, "vig_mid": 30}}, 0.8, 2.0)
    parity(tmp, "defringe", {"defringe": {"purple": 70, "green": 60}}, 0.5, 2.0)
    parity(tmp, "masks",
           {"masks": [{"id": 1, "type": "radial", "invert": False, "amount": 1.0,
                       "params": {"cx": 0.5, "cy": 0.5, "rx": 0.35, "ry": 0.3,
                                  "angle": 0, "feather": 0.4},
                       "adjustments": {"exposure": 0.3, "contrast": 1.1,
                                       "saturation": 1.15, "vibrance": 0.2}}]}, 1.0, 4.0)
    parity(tmp, "spots",
           {"spots": [{"mode": "heal", "x": 0.5, "y": 0.5, "r": 0.04}],
            "redeye": [{"x": 0.3, "y": 0.3, "r": 0.03}]}, 0.1, 0.1)
    parity(tmp, "rotation/flip", {"rotation": 90, "flip_h": True}, 0.1, 0.1)
    parity(tmp, "rotate_deg/crop", {"rotate_deg": 7.5, "crop": [18, 12, 150, 110]}, 1.0, 3.0)
    parity(tmp, "perspective",
           {"perspective": {"vertical": 20, "horizontal": -10, "scale": 1.05, "auto_crop": True},
            "exposure": 0.3}, 1.0, 3.0)
    parity(tmp, "combined",
           {"exposure": 0.4, "contrast": 1.1, "whites": 0.1, "blacks": -0.1,
            "sharpen": {"amount": 50, "radius": 1.0, "detail": 30, "masking": 10},
            "curves": {"rgb": [(0, 0), (128, 138), (255, 255)]},
            "color_wheels": {"shadows": [30, 0.2, 0.0]},
            "vignette": [0.3, 0.5, 0.5]}, 2.0, 6.0)

    # 2) 16-bit export: JPEG + edits -> TIFF16 / PSD16
    er.save_edits(jpg, {
        "exposure": 0.4, "contrast": 1.1,
        "curves": {"rgb": [(0, 0), (128, 140), (255, 255)]},
        "color_wheels": {"shadows": [30, 0.2, 0.0]},
        "defringe": {"purple": 30, "green": 20},
    })
    out = os.path.join(tmp, "out")
    r = pe.handle_batch_export_edited({
        "paths": [jpg], "dest_dir": out, "format": "TIFF16",
        "rename_template": "{date}_{original}_{seq:3}", "start_seq": 2,
        "max_long_edge": 160, "output_sharpen": {"amount": 0.5, "media": "screen"},
    })
    check(r.get("ok") and r.get("exported") == 1 and not r.get("errors") and not r.get("notes"),
          "TIFF16 任意编辑导出成功且无回退 notes", str(r.get("files")))
    tif = r["files"][0]
    check(os.path.basename(tif).startswith("2026-12-21_p_002") and tif.endswith(".tif"),
          "16-bit 模板命名 + 起始序号", os.path.basename(tif))
    arr16 = tifffile.imread(tif)
    check(arr16.dtype == np.uint16 and arr16.shape == (112, 160, 3),
          "TIFF16 dtype/shape", f"{arr16.dtype} {arr16.shape}")
    check(len(np.unique(arr16)) > 256, "16-bit 精度 >256 级", f"unique={len(np.unique(arr16))}")
    with tifffile.TiffFile(tif) as tf:
        tag = tf.pages[0].tags.get("InterColorProfile")
        check(tag is not None and len(tag.value) > 100, "TIFF16 嵌入 ICC",
              f"len={len(tag.value) if tag else 0}")

    # PSD16
    rp = pe.handle_batch_export_edited({
        "paths": [jpg], "dest_dir": out, "format": "PSD", "bit_depth": 16,
        "color_space": "display_p3",
    })
    check(rp.get("ok") and rp.get("exported") == 1, "PSD16 导出成功", str(rp.get("errors")))
    pf = rp["files"][0]
    b = open(pf, "rb").read()
    depth = struct.unpack(">H", b[22:24])[0]
    ch, ph, pw = struct.unpack(">HII", b[12:22])
    # 解析 Image Resources 找 ICC 1039
    p = 26
    p += 4 + struct.unpack(">I", b[p:p + 4])[0]  # color mode data
    res_len = struct.unpack(">I", b[p:p + 4])[0]
    res = b[p + 4:p + 4 + res_len]
    has_icc = b"8BIM" in res and struct.pack(">H", 1039) in res
    layers = struct.unpack(">I", b[p + 4 + res_len:p + 8 + res_len])[0]
    img_off = p + 8 + res_len + layers + 2
    raw_len = len(b) - img_off
    check(b[:4] == b"8BPS" and depth == 16 and ch == 3 and (ph, pw) == (140, 200),
          "PSD16 header", f"depth={depth} {ph}x{pw}")
    check(has_icc, "PSD16 嵌入 ICC")
    check(raw_len == 140 * 200 * 3 * 2, "PSD16 planar 字节数", f"{raw_len}")

    # 8-bit PSD 兼容
    r8 = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                        "format": "PSD"})
    b8 = open(r8["files"][0], "rb").read()
    check(r8.get("exported") == 1 and struct.unpack(">H", b8[22:24])[0] == 8,
          "8-bit PSD 兼容")

    # 3) 非法参数
    bad = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                         "format": "JPEG", "bit_depth": 16})
    check("error" in bad, "JPEG + bit_depth=16 拒绝", str(bad))
    bad2 = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                          "format": "TIFF16", "color_space": "bogus"})
    check("error" in bad2, "非法色彩空间拒绝", str(bad2))

    # 4) 16-bit 输入 → 16-bit 输出精度（16-bit TIFF 渐变有大量唯一值）
    g16 = np.tile(np.linspace(0, 65535, 4096, dtype=np.uint16)[None, :, None],
                  (40, 1, 3))
    gp = os.path.join(tmp, "grad16.tif")
    tifffile.imwrite(gp, g16, photometric="rgb")
    er.save_edits(gp, {"exposure": 0.35, "curves": {"rgb": [(0, 0), (255, 230)]}})
    rg = pe.handle_batch_export_edited({"paths": [gp], "dest_dir": out,
                                        "format": "TIFF16"})
    ag = tifffile.imread(rg["files"][0])
    check(ag.dtype == np.uint16 and len(np.unique(ag)) > 1000,
          "16-bit 输入→输出精度保留", f"unique={len(np.unique(ag))}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
