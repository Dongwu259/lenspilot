#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_sky_mask.py — 天空蒙版 v2（阴天/蓝灰建筑/地平线）回归

合成图覆盖：
  - 晴天蓝天空 + 大地：天空高、地面低
  - 阴天中性亮天空 + 蓝灰色建筑：建筑不能被当成天空
  - 室内中性灰天花板（val≈0.72）：整张接近 0
  - 黄昏蓝灰天空 + 深色山脊：天空高、山脊低

真实照片（可选）：LP_SKY_TEST_DIR=<demo_pick 目录> 时抽查阴天/黄昏/室内三张。
"""

import os
import sys
import tempfile

os.environ.setdefault("APS_USER_DATA", tempfile.mkdtemp(prefix="lenspilot_sky_"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from local_masks import _mask_sky  # noqa: E402

CHECKS = {"pass": 0, "fail": 0}
H, W = 240, 320


def check(cond, msg):
    if cond:
        CHECKS["pass"] += 1
        print(f"  [OK] {msg}")
    else:
        CHECKS["fail"] += 1
        print(f"  [FAIL] {msg}")


def mask_of(arr):
    rgb01 = np.asarray(arr, np.float32) / 255.0
    return _mask_sky(H, W, {}, rgb01)


def region(m, x0, y0, x1, y1):
    return float(m[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)].mean())


def img_with(top_rgb, bottom_rgb, horizon=0.55):
    arr = np.zeros((H, W, 3), np.uint8)
    arr[: int(H * horizon)] = top_rgb
    arr[int(H * horizon):] = bottom_rgb
    return arr


def main():
    print("== 晴天蓝天空 ==")
    m = mask_of(img_with((110, 160, 220), (120, 100, 70)))
    check(region(m, 0.2, 0.05, 0.8, 0.35) > 0.8, "天空 > 0.8")
    check(region(m, 0.2, 0.7, 0.8, 0.95) < 0.05, "地面 < 0.05")

    print("== 阴天 + 蓝灰建筑 ==")
    arr = np.zeros((H, W, 3), np.uint8)
    arr[:] = (235, 235, 235)          # 阴天天空
    arr[int(H * 0.45):] = (150, 145, 135)   # 地面
    arr[int(H * 0.30):int(H * 0.80), : int(W * 0.32)] = (75, 90, 110)  # 蓝灰建筑
    m = mask_of(arr)
    check(region(m, 0.55, 0.05, 0.95, 0.25) > 0.7, "阴天天空被识别")
    check(region(m, 0.03, 0.45, 0.25, 0.75) < 0.15, "蓝灰建筑未被当成天空")

    print("== 室内中性天花板 ==")
    m = mask_of(np.full((H, W, 3), 185, np.uint8))
    check(float(m.mean()) < 0.02, f"整张接近 0（mean={float(m.mean()):.3f}）")

    print("== 黄昏蓝灰天空 + 山脊 ==")
    arr = np.zeros((H, W, 3), np.uint8)
    arr[:] = (90, 110, 140)
    arr[int(H * 0.62):] = (55, 48, 35)
    m = mask_of(arr)
    check(region(m, 0.2, 0.05, 0.8, 0.5) > 0.7, "黄昏天空 > 0.7")
    check(region(m, 0.2, 0.75, 0.8, 0.95) < 0.1, "山脊 < 0.1")

    print("== 真实照片 ==")
    d = os.environ.get("LP_SKY_TEST_DIR", "").strip()
    if d and os.path.isdir(d):
        cases = [
            ("DSC07680.jpg", (0.55, 0.05), (0.10, 0.32)),
            ("_DSC7495-已增强-降噪.jpg", (0.70, 0.10), (0.37, 0.30)),
        ]
        for name, sky_pt, obj_pt in cases:
            p = os.path.join(d, name)
            if not os.path.isfile(p):
                print(f"  (skip missing {name})")
                continue
            im = Image.open(p).convert("RGB")
            im.thumbnail((480, 480))
            a = np.asarray(im, np.float32) / 255.0
            m = _mask_sky(a.shape[0], a.shape[1], {}, a)
            h, w = a.shape[:2]
            sky_v = m[int(sky_pt[1] * h), int(sky_pt[0] * w)]
            obj_v = m[int(obj_pt[1] * h), int(obj_pt[0] * w)]
            check(sky_v > 0.6, f"{name} 天空点 > 0.6（{sky_v:.2f}）")
            check(obj_v < 0.15, f"{name} 非天空点 < 0.15（{obj_v:.2f}）")
        p = os.path.join(d, "DSC08335.jpg")
        if os.path.isfile(p):
            im = Image.open(p).convert("RGB")
            im.thumbnail((480, 480))
            a = np.asarray(im, np.float32) / 255.0
            m = _mask_sky(a.shape[0], a.shape[1], {}, a)
            check(float(m.mean()) < 0.05, f"室内人像不误判（mean={float(m.mean()):.3f}）")
    else:
        print("  (skip: 设置 LP_SKY_TEST_DIR 可跑真实照片)")

    print(f"\n  {CHECKS['pass']} passed, {CHECKS['fail']} failed")
    sys.exit(1 if CHECKS["fail"] else 0)


if __name__ == "__main__":
    main()
