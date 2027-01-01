#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_point_color.py — 0.16.0 点颜色（Point Color）管线

覆盖：
  - parse_point_color_targets：字符串协议 / 对象数组 / 容错 / range 夹取
  - 8-bit apply_edits：取样色定向调整只改目标色域，邻近色/灰不受影响
  - 16-bit float 管线 apply_pixel_float 与 8-bit parity
  - 多用目标叠加；零偏移跳过；sidecar 往返；批量字段 tone 组包含 point_color
  - LR XMP 导出把 point_color 列入 unsupported（不静默丢失）
运行：python smoke_test/test_0_16_point_color.py
"""
import os
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_pc_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

from photo_s.grade import parse_point_color_targets, apply_point_color  # noqa: E402
import editor_render as er  # noqa: E402
import render_float as rf  # noqa: E402
import photo_editor as pe  # noqa: E402
import lr_xmp_import as lr  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def _patches(w=300, h=120):
    """三块纯色：teal(62,155,143) / red(200,60,60) / gray(128,128,128) + 渐变背景。"""
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :] = [30, 30, 30]
    arr[10:110, 10:90] = [62, 155, 143]
    arr[10:110, 110:190] = [200, 60, 60]
    arr[10:110, 210:290] = [128, 128, 128]
    return Image.fromarray(arr, "RGB")


def _region_diff(a, b, box):
    aa = np.asarray(a, np.float32)[box[1]:box[3], box[0]:box[2]]
    bb = np.asarray(b, np.float32)[box[1]:box[3], box[0]:box[2]]
    return float(np.abs(aa - bb).mean())


TEAL = (25, 20, 85, 100)    # x1,y1,x2,y2
RED = (125, 20, 185, 100)
GRAY = (225, 20, 285, 100)


def main():
    base = _patches()

    print("== 1. parse_point_color_targets ==")
    t_str = parse_point_color_targets("62,155,143:120,0.5,-0.2,0.15")
    check(len(t_str) == 1 and t_str[0][0] == 62 and t_str[0][3] == 120
          and abs(t_str[0][6] - 0.15) < 1e-6, "字符串协议解析", str(t_str))
    t_obj = parse_point_color_targets([
        {"rgb": [62, 155, 143], "hue": 120, "sat": 0.5, "lum": -0.2, "range": 0.15},
        {"rgb": [200, 60, 60], "hue": -30, "sat": -0.3, "lum": 0.1},
    ])
    check(len(t_obj) == 2 and t_obj[1][0] == 200 and abs(t_obj[1][6] - 0.1) < 1e-6,
          "对象数组解析（默认 range 0.1）", str(t_obj))
    t_flat = parse_point_color_targets([{"r": 10, "g": 20, "b": 30, "sat": 0.2}])
    check(len(t_flat) == 1 and t_flat[0][:3] == (10, 20, 30), "平铺 r/g/b 键")
    t_bad = parse_point_color_targets([{"rgb": [1, 2]}, "bad", None, {"rgb": [1, 2, 3], "range": 99}])
    check(len(t_bad) == 1 and t_bad[0][6] == 1.0, "非法项跳过 + range 夹到 1.0", str(t_bad))
    check(parse_point_color_targets(None) == [] and parse_point_color_targets("") == [],
          "空值返回空表")

    print("== 2. 8-bit 点颜色定向调整 ==")
    edits = {"point_color": [{"rgb": [62, 155, 143], "hue": 120, "sat": 0.5,
                              "lum": -0.15, "range": 0.12}]}
    out = er.apply_edits(base, edits)
    d_teal = _region_diff(base, out, TEAL)
    d_red = _region_diff(base, out, RED)
    d_gray = _region_diff(base, out, GRAY)
    check(d_teal > 6.0, "目标色（teal）显著变化", f"{d_teal:.2f}")
    check(d_red < 2.0 and d_gray < 2.0, "邻近红/灰基本不受影响", f"red={d_red:.2f} gray={d_gray:.2f}")
    # 色相确实改变：teal 区域 R/G 关系变化
    oa = np.asarray(out, np.float32)
    check(oa[60, 50, 0] > 62 + 5, "teal→色相偏移产生 R 提升", str(oa[60, 50]))
    # 字符串协议同样生效
    out_s = er.apply_edits(base, {"point_color": "62,155,143:120,0.5,-0.15,0.12"})
    check(_region_diff(base, out_s, TEAL) > 6.0, "字符串协议经 apply_edits 生效")
    # 零偏移跳过
    out_zero = er.apply_edits(base, {"point_color": [{"rgb": [62, 155, 143]}]})
    check(_region_diff(base, out_zero, TEAL) < 1e-6, "零偏移 = 恒等")

    print("== 3. 多目标 / 16-bit float parity ==")
    edits2 = {"point_color": [
        {"rgb": [62, 155, 143], "hue": 120, "sat": 0.4, "lum": -0.1, "range": 0.12},
        {"rgb": [200, 60, 60], "hue": -40, "sat": -0.4, "lum": 0.08, "range": 0.15},
    ]}
    out8 = er.apply_edits(base, edits2)
    d_r8 = _region_diff(base, out8, RED)
    check(d_r8 > 4.0, "多目标：红色目标也生效", f"{d_r8:.2f}")
    arr0 = np.asarray(base, np.float32) / 255.0
    f_out = rf.apply_pixel_float(arr0, edits2)
    f8 = np.clip(np.rint(f_out * 255.0), 0, 255).astype(np.uint8)
    diff = np.abs(np.asarray(out8, np.float32) - f8.astype(np.float32))
    check(float(diff.mean()) < 2.5 and float(np.percentile(diff, 99)) < 12.0,
          "float 管线与 8-bit parity", f"mean={diff.mean():.2f} p99={np.percentile(diff, 99):.1f}")
    # render_float.render_float 端到端
    p = os.path.join(os.environ["APS_USER_DATA"], "pc.png")
    base.save(p)
    rf_out, _meta = rf.render_float(p, edits2)
    check(rf_out.shape[:2] == (base.height, base.width)
          and float(np.abs(rf_out - f_out).mean()) < 1e-4,
          "render_float 端到端含 point_color")

    print("== 4. sidecar / 批量字段 / XMP unsupported ==")
    check(er.save_edits(p, edits2) and er.load_edits(p)["point_color"] == edits2["point_color"],
          "sidecar 序列化往返")
    f = pe._filter_batch_edits({"point_color": edits2["point_color"], "crop": [1, 2, 3, 4]}, ["tone"])
    check("point_color" in f and "crop" not in f, "批量 tone 组包含 point_color", str(f))
    attrs, curves, unsupported = lr.edits_to_crs(edits2)
    check("point_color" in unsupported, "LR XMP 导出标记 point_color unsupported", str(unsupported))

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 POINT COLOR TEST PASSED")


if __name__ == "__main__":
    main()
