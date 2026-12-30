#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_15_lens.py — 0.15.0 镜头档案库 / 通用光学模型 / Defringe

覆盖：JSON/LCP/Lensfun 解析与导入列表删除；DNG 内嵌档案匹配；EXIF 匹配
（精确/模糊/无匹配）；通用光学模型（畸变/TCA/暗角/identity）；8-bit 与 float
管线一致性；batch lens 分组；Defringe 效果与 XMP 往返。
"""
import json
import os
import struct
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp015_lens_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import lens_profiles as lp  # noqa: E402
import optics_profile as op  # noqa: E402
import editor_render as er  # noqa: E402
import render_float as rf  # noqa: E402
import photo_s.grade as grade  # noqa: E402
import photo_s.float_ops as fo  # noqa: E402
import lr_xmp_import as lx  # noqa: E402
import photo_editor as pe  # noqa: E402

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


_PROF = {
    "name": "FE 24-70mm Test", "make": "Sony", "model": "ILCE-7M4",
    "lens": "FE 24-70mm F2.8 GM II", "focal_min": 24, "focal_max": 70,
    "aperture_min": 2.8, "aperture_max": 22,
    "distortion": {"k1": 0.05, "k2": -0.01, "k3": 0.0},
    "tca": {"r": [0.002, 0.0], "b": [-0.002, 0.0]},
    "vignette": {"k1": 0.25, "k2": 0.05, "k3": 0.0},
}


def make_exif_jpg(path, make="Sony", model="ILCE-7M4",
                  lens="FE 24-70mm F2.8 GM II", focal=35.0, fnum=8.0):
    ex = Image.Exif()
    ex[271] = make; ex[272] = model; ex[42036] = lens
    ex[37386] = focal; ex[33437] = fnum
    Image.new("RGB", (80, 60), (100, 120, 140)).save(path, "JPEG", exif=ex)
    return path


def main():
    tmp = tempfile.mkdtemp(prefix="lp015_lens_case_")

    # 1) JSON 导入/列表/删除
    jp = os.path.join(tmp, "prof.json")
    json.dump(_PROF, open(jp, "w"))
    r = lp.import_profile(jp)
    check(r.get("ok") and r.get("imported") == 1 and r["profiles"][0]["name"],
          "JSON 镜头档案导入", str(r.get("profiles")))
    pid = r["profiles"][0]["id"]
    check(lp.import_profile(jp).get("skipped") == 1, "重复导入跳过")
    lst = lp.list_profiles()
    check(len(lst) == 1 and lst[0]["source"] == "json", "list_lens_profiles",
          str([(x["name"], x["source"]) for x in lst]))
    exif_jpg = make_exif_jpg(os.path.join(tmp, "exif.jpg"))

    # 2) 匹配：精确 / 模糊 / 无匹配
    m = lp.match_profile(exif_jpg)
    check(m.get("found") and m["profile"]["id"] == pid and m.get("score", 0) >= 100,
          "EXIF 精确匹配", f"score={m.get('score')}")
    jpg2 = make_exif_jpg(os.path.join(tmp, "exif2.jpg"), lens="FE 24-70mm F2.8",
                         focal=50.0)
    m2 = lp.match_profile(jpg2)
    check(m2.get("found") and m2["profile"]["id"] == pid, "镜头名包含匹配",
          f"score={m2.get('score')}")
    jpg3 = make_exif_jpg(os.path.join(tmp, "exif3.jpg"), make="Nikon",
                         model="Z8", lens="Z 70-200mm f/2.8", focal=135.0)
    m3 = lp.match_profile(jpg3)
    check(m3.get("ok") and not m3.get("found"), "无匹配返回 found=False + reason",
          str(m3.get("reason")))

    # 3) LCP / Lensfun 解析
    lcp = '''<?xml version="1.0"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description xmlns:stCamera="http://ns.adobe.com/photoshop/1.0/camera-profile" stCamera:Make="Canon" stCamera:Model="Canon EOS R5" stCamera:LensPrettyName="RF 24-70mm F2.8L" stCamera:ProfileName="Adobe RF 24-70"><stCamera:PerspectiveModel stCamera:FocalLengthX="0.5" stCamera:RadialDistortParam1="0.012" stCamera:RadialDistortParam2="-0.002" stCamera:RadialDistortParam3="0.0001"><stCamera:VignetteModel stCamera:VignetteModelParam1="-0.05" stCamera:VignetteModelParam2="0.02" stCamera:VignetteModelParam3="-0.01"/></stCamera:PerspectiveModel></rdf:Description></rdf:RDF></x:xmpmeta>'''
    lp1 = os.path.join(tmp, "p.lcp"); open(lp1, "w").write(lcp)
    rlcp = lp.import_profile(lp1)
    check(rlcp.get("ok") and rlcp.get("imported") == 1, "LCP 解析导入", str(rlcp.get("profiles")))
    lf = '''<?xml version="1.0"?><lensdatabase><lens><maker>Nikon</maker><model>NIKKOR Z 35mm f/1.8 S</model><calibration><distortion model="ptlens" focal="35" a="0.015" b="-0.002" c="0"/><tca model="poly3" focal="35" vr="0.001" vb="-0.001" cr="0.0001" cb="-0.0001"/><vignetting model="pa" focal="35" aperture="1.8" k1="-0.2" k2="0.05" k3="0"/></calibration></lens></lensdatabase>'''
    lp2 = os.path.join(tmp, "l.xml"); open(lp2, "w").write(lf)
    rlf = lp.import_profile(lp2)
    check(rlf.get("ok") and rlf.get("imported") == 1, "Lensfun XML 解析导入",
          str(rlf.get("profiles")))
    badp = os.path.join(tmp, "bad.json"); open(badp, "w").write("{bad")
    check(lp.import_profile(badp).get("error"), "损坏 JSON 报错")
    badp2 = os.path.join(tmp, "empty.lcp"); open(badp2, "w").write("<x/>")
    check(lp.import_profile(badp2).get("error"), "无效 LCP 报错")

    # 4) DNG 内嵌档案匹配
    xml = (b'<OpcodeList2><OpNode ID="0" TYPE="WarpRectilinear">'
           b'<OpParams>0.02 0.001 0</OpParams></OpNode>'
           b'<OpNode ID="1" TYPE="FixVignetteRadial">'
           b'<OpParams>0.3 0 0</OpParams></OpNode></OpcodeList2>')
    hdr = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
    ifd = struct.pack("<H", 1) + struct.pack("<HHII", 51009, 1, len(xml), 8 + 2 + 12 + 4) + struct.pack("<I", 0)
    dng = os.path.join(tmp, "x.dng"); open(dng, "wb").write(hdr + ifd + xml)
    md = lp.match_profile(dng)
    check(md.get("found") and md.get("embedded") and md["profile"]["source"] == "dng"
          and abs(md["profile"]["distortion"]["k1"] - 0.02) < 1e-6,
          "DNG 内嵌档案自动匹配", str(md["profile"].get("distortion")))

    # 5) 光学模型数学
    lib = lp._load_library()
    prof = [p for p in lib if p["id"] == pid][0]
    h, w = 120, 160
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.stack([0.2 + 0.6 * xx / w, 0.3 + 0.5 * yy / h,
                     0.4 + 0.2 * np.sin(xx / 20)], -1).astype(np.float32)
    ident = dict(prof)
    ident["distortion"] = {"k1": 0, "k2": 0, "k3": 0}
    ident["tca"] = {"r": [0, 0], "b": [0, 0]}
    ident["vignette"] = {"k1": 0, "k2": 0, "k3": 0}
    same = op.apply_optics_profile_float(base, ident)
    check(np.allclose(same, base, atol=1e-6), "identity 光学档案不变")

    dist_only = dict(ident); dist_only["distortion"] = {"k1": 0.15, "k2": 0.0, "k3": 0.0}
    out_d = op.apply_optics_profile_float(base, dist_only)
    # 中心区域应几乎不变，边缘明显变化
    c = np.abs(out_d[h // 2 - 5:h // 2 + 5, w // 2 - 5:w // 2 + 5] - base[h // 2 - 5:h // 2 + 5, w // 2 - 5:w // 2 + 5]).mean()
    e = np.abs(out_d[:, :20] - base[:, :20]).mean()
    check(e > c + 0.01 and out_d.shape == base.shape, "畸变校正（边缘变化>中心）",
          f"edge={e:.3f} center={c:.3f}")

    tca_only = dict(ident); tca_only["tca"] = {"r": [0.05, 0.0], "b": [-0.05, 0.0]}
    out_t = op.apply_optics_profile_float(base, tca_only)
    check(np.abs(out_t[..., 0] - out_t[..., 1]).mean() > 0.01
          and np.abs(out_t[..., 2] - out_t[..., 1]).mean() > 0.01,
          "TCA 红/蓝通道独立径向偏移")

    vig_only = dict(ident); vig_only["vignette"] = {"k1": 0.5, "k2": 0.0, "k3": 0.0}
    out_v = op.apply_optics_profile_float(base, vig_only)
    corner_ratio = float(out_v[2, 2].mean() / max(1e-6, base[2, 2].mean()))
    center_ratio = float(out_v[h // 2, w // 2].mean() / max(1e-6, base[h // 2, w // 2].mean()))
    check(corner_ratio > center_ratio * 1.1, "暗角补偿（角部增亮>中心）",
          f"corner={corner_ratio:.2f} center={center_ratio:.2f}")

    # 6) 8-bit 与 float 管线一致 + apply_edits 集成
    pil = Image.fromarray((base * 255).astype(np.uint8), "RGB")
    prof_edits = {"optics_profile": prof}
    lp8 = er.apply_edits(pil, prof_edits)
    lpf = rf.apply_pixel_float(base, prof_edits)
    d = np.abs(np.asarray(lp8, np.float32) - np.clip(np.rint(lpf * 255), 0, 255))
    check(float(d.mean()) <= 1.5 and float(np.percentile(d, 99)) <= 4,
          "optics_profile 8-bit/float parity", f"mean={d.mean():.2f} max={d.max():.0f}")
    changed = np.abs(np.asarray(lp8, np.float32) - np.asarray(pil, np.float32)).mean()
    check(changed > 1.0, "apply_edits 应用 optics_profile", f"diff={changed:.2f}")
    # 旧 optics 不变
    o8 = er.apply_edits(pil, {"optics": {"distortion": 20, "vig": 15}})
    check(float(np.abs(np.asarray(o8, np.float32) - np.asarray(pil, np.float32)).mean()) > 0.5,
          "旧 optics 滑杆仍生效")

    # 7) batch lens group 包含新键
    check("optics_profile" in pe._BATCH_FIELD_GROUPS["lens"]
          and "defringe" in pe._BATCH_FIELD_GROUPS["lens"],
          "batch lens 分组包含 optics_profile/defringe")

    # 8) Defringe 效果 + XMP
    test = np.zeros((20, 40, 3), dtype=np.float32)
    test[:, :10] = [0.7, 0.1, 0.7]     # purple fringe
    test[:, 10:20] = [0.1, 0.7, 0.1]   # green fringe
    test[:, 20:30] = [0.5, 0.5, 0.5]   # neutral
    test[:, 30:] = [0.7, 0.3, 0.1]     # orange (should stay)
    out_df = fo.defringe(test, purple=100, green=100)
    def sat(a):
        mx = a.max(-1); mn = a.min(-1)
        return (mx - mn) / np.maximum(mx, 1e-6)
    check(float(sat(out_df[:, :10]).mean()) < float(sat(test[:, :10]).mean()) - 0.3
          and float(sat(out_df[:, 10:20]).mean()) < float(sat(test[:, 10:20]).mean()) - 0.3,
          "Defringe 降低紫/绿边饱和")
    check(float(np.abs(out_df[:, 20:30] - test[:, 20:30]).max()) < 1e-4,
          "Defringe 中性区域不变")
    check(float(np.abs(out_df[:, 30:] - test[:, 30:]).max()) < 0.05,
          "Defringe 不影响橙色区域")
    # XMP 往返
    attrs, curves, uns = lx.edits_to_crs({"defringe": {"purple": 60, "green": 40},
                                          "optics_profile": prof})
    check(attrs.get("DefringePurpleAmount") == "60" and attrs.get("DefringeGreenAmount") == "40",
          "XMP 导出 Defringe", str({k: attrs.get(k) for k in ("DefringePurpleAmount", "DefringeGreenAmount")}))
    check("optics_profile" in uns, "XMP 记录 optics_profile unsupported")
    imp, un = lx.import_crs({"DefringePurpleAmount": "60", "DefringeGreenAmount": "40"})
    check(imp.get("defringe") == {"purple": 60, "green": 40}, "XMP 导入 Defringe", str(imp))

    # 9) delete
    check(lp.delete_profile(pid).get("deleted"), "delete_lens_profile")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
