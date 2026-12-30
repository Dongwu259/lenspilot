#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_15_color.py — 0.15.0 色彩管理与宽色域 ICC 输出

覆盖：内置 ICC v2 生成（4 空间）可被 ImageCms 解析；float 转换与 ImageCms
交叉验证；中性灰保持；8/16-bit 各格式嵌入目标 ICC；original 保留原 ICC；
预设 sanitize 接受 bit_depth/color_space。
"""
import io
import os
import struct
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp015_color_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image, ImageCms  # noqa: E402

import color_profiles as cp  # noqa: E402
import photo_editor as pe  # noqa: E402
import export_presets as ep  # noqa: E402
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


def psd_icc(path):
    b = open(path, "rb").read()
    p = 26
    p += 4 + struct.unpack(">I", b[p:p + 4])[0]
    res_len = struct.unpack(">I", b[p:p + 4])[0]
    res = b[p + 4:p + 4 + res_len]
    return res


def main():
    # 1) ICC 生成可解析
    for name in ("srgb", "display_p3", "adobe_rgb", "prophoto"):
        icc = cp.icc_for(name)
        try:
            prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            desc = ImageCms.getProfileDescription(prof).strip()
            ok = name.split("_")[0].lower() in desc.lower() or name == "srgb"
        except Exception as e:
            ok = False
            desc = str(e)
        check(ok and len(icc) > 300, f"ICC 生成 {name}", f"{len(icc)}B {desc}")

    # 2) 转换与 ImageCms 交叉验证
    rng = np.random.default_rng(4)
    vals = rng.integers(0, 256, (32, 32, 3), dtype=np.uint8)
    vals[0, 0] = [255, 0, 0]; vals[0, 1] = [0, 255, 0]; vals[0, 2] = [0, 0, 255]
    vals[0, 3] = [128, 128, 128]; vals[0, 4] = [250, 250, 250]
    img = Image.fromarray(vals, "RGB")
    srgb_p = ImageCms.ImageCmsProfile(io.BytesIO(cp.icc_for("srgb")))
    for name in ("display_p3", "adobe_rgb", "prophoto"):
        tgt_p = ImageCms.ImageCmsProfile(io.BytesIO(cp.icc_for(name)))
        cms = np.asarray(ImageCms.profileToProfile(img, srgb_p, tgt_p, outputMode="RGB"),
                         dtype=np.float32)
        conv, _ = cp.convert_float(vals.astype(np.float32) / 255.0, name)
        ours = np.clip(np.rint(conv * 255), 0, 255).astype(np.float32)
        d = np.abs(cms - ours)
        check(float(d.mean()) < 0.5 and float(d.max()) <= 2,
              f"转换与 ImageCms 一致 {name}",
              f"mean={d.mean():.2f} max={d.max():.0f}")
        gray = np.asarray(ours[0, 3])
        check(abs(float(gray[0] - gray[1])) <= 1 and abs(float(gray[1] - gray[2])) <= 1,
              f"中性灰保持 {name}", gray.tolist())

    # 3) 导出各格式嵌入目标 ICC
    tmp = tempfile.mkdtemp(prefix="lp015_color_case_")
    src_img = Image.fromarray(vals, "RGB")
    jpg = os.path.join(tmp, "p.jpg")
    src_img.save(jpg, "JPEG", quality=95)
    out = os.path.join(tmp, "out")

    # 8-bit JPEG display_p3
    r = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                       "format": "JPEG", "color_space": "display_p3"})
    check(r.get("exported") == 1, "8-bit JPEG Display P3 导出", str(r.get("errors")))
    im = Image.open(r["files"][0])
    desc = ImageCms.getProfileDescription(
        ImageCms.ImageCmsProfile(io.BytesIO(im.info.get("icc_profile") or b""))).strip()
    check("Display P3" in desc, "8-bit JPEG 嵌入 P3 ICC", desc)

    # 8-bit PNG adobe_rgb
    r = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                       "format": "PNG", "color_space": "adobe_rgb"})
    im = Image.open(r["files"][0])
    desc = ImageCms.getProfileDescription(
        ImageCms.ImageCmsProfile(io.BytesIO(im.info.get("icc_profile") or b""))).strip()
    check("Adobe RGB" in desc, "8-bit PNG 嵌入 AdobeRGB ICC", desc)

    # 16-bit TIFF prophoto
    r = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                       "format": "TIFF16", "color_space": "prophoto"})
    with tifffile.TiffFile(r["files"][0]) as tf:
        tag = tf.pages[0].tags.get("InterColorProfile")
        icc = tag.value if tag else b""
    desc = ImageCms.getProfileDescription(
        ImageCms.ImageCmsProfile(io.BytesIO(icc))).strip() if icc else ""
    check("ProPhoto" in desc, "16-bit TIFF 嵌入 ProPhoto ICC", desc)

    # 16-bit PSD display_p3
    r = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                       "format": "PSD", "bit_depth": 16,
                                       "color_space": "display_p3"})
    res = psd_icc(r["files"][0])
    check(b"8BIM" in res and struct.pack(">H", 1039) in res and b"Display P3" in res,
          "16-bit PSD 嵌入 P3 ICC")

    # HEIC / AVIF 嵌入 ICC（若可用）
    for fmt in ("HEIC", "AVIF"):
        rr = pe.handle_batch_export_edited({"paths": [jpg], "dest_dir": out,
                                            "format": fmt, "color_space": "srgb"})
        if rr.get("exported") == 1:
            im2 = Image.open(rr["files"][0])
            icc = im2.info.get("icc_profile") or b""
            check(len(icc) > 100, f"{fmt} 嵌入 sRGB ICC", f"{len(icc)}B")
        else:
            check(False, f"{fmt} 导出", str(rr.get("errors")))

    # 4) original 保留源 ICC（源用 P3 ICC 的 PNG）
    p3_png = os.path.join(tmp, "src_p3.png")
    ImageCms_profile = ImageCms.ImageCmsProfile(io.BytesIO(cp.icc_for("display_p3")))
    src_img.save(p3_png, "PNG", icc_profile=cp.icc_for("display_p3"))
    r = pe.handle_batch_export_edited({"paths": [p3_png], "dest_dir": out,
                                       "format": "JPEG", "color_space": "original"})
    im = Image.open(r["files"][0])
    check(im.info.get("icc_profile") == cp.icc_for("display_p3"),
          "original 保留源 ICC 字节")
    r = pe.handle_batch_export_edited({"paths": [p3_png], "dest_dir": out,
                                       "format": "TIFF16", "color_space": "original"})
    with tifffile.TiffFile(r["files"][0]) as tf:
        icc = tf.pages[0].tags.get("InterColorProfile").value
    check(icc == cp.icc_for("display_p3"), "16-bit original 保留源 ICC")

    # 5) 预设 sanitize
    s = ep._sanitize_settings({"format": "PSD", "bit_depth": 16,
                               "color_space": "display_p3"})
    check(s["bit_depth"] == 16 and s["color_space"] == "display_p3", "预设支持 16-bit/P3")
    s2 = ep._sanitize_settings({"format": "JPEG", "bit_depth": 16,
                                "color_space": "bogus"})
    check(s2["bit_depth"] == 8 and s2["color_space"] == "srgb", "预设非法值回落")
    s3 = ep._sanitize_settings({"format": "TIFF16"})
    check(s3["bit_depth"] == 16, "预设 TIFF16 强制 16")

    # 6) 数值范围
    arr = np.linspace(0, 1, 400, dtype=np.float32).reshape(20, 20, 1).repeat(3, 2)
    for name in ("display_p3", "adobe_rgb", "prophoto"):
        out_a, _ = cp.convert_float(arr, name)
        check(out_a.shape == arr.shape and float(out_a.min()) >= 0.0
              and float(out_a.max()) <= 1.0 and np.isfinite(out_a).all(),
              f"转换输出范围 {name}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
