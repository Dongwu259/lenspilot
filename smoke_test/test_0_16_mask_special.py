#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_mask_special.py — 0.16.0 蒙版内曲线 / 色轮

覆盖：
  - _extract_mask_adj 过滤/归一化/Amount 缩放（curves 向对角收缩、色轮 sat/lum 乘量）
  - 8-bit local_masks.apply_masks：曲线/色轮作用在蒙版内、蒙版外不变
  - float_ops.masks 8/16-bit 与 8-bit 语义一致（parity 容差）
  - amount=0 无效；amount 越大越强；恒等曲线/中性色轮自动剔除
  - 仅曲线/仅色轮均生效；sidecar 序列化往返
运行：python smoke_test/test_0_16_mask_special.py
"""
import math
import os
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_masksp_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import local_masks as lm  # noqa: E402
from photo_s import float_ops as fo  # noqa: E402
import editor_render as er  # noqa: E402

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


def _img(w=240, h=160):
    # 彩色渐变 + 亮暗块，覆盖曲线/色轮的各亮度区
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    r = np.clip(x * 0.9 + 0.05, 0, 1)
    g = np.clip(y * 0.85 + 0.05, 0, 1)
    b = np.clip((1 - x) * 0.6 + 0.15, 0, 1)
    arr = np.stack([r + 0 * y, g + 0 * x, b + 0 * y], axis=-1)
    arr[h // 2:h // 2 + 20, w // 2:w // 2 + 30] *= 0.25
    arr[h // 4:h // 4 + 18, w // 4:w // 4 + 22] = [0.95, 0.92, 0.88]
    return Image.fromarray(np.clip(arr * 255, 0, 255).astype(np.uint8), "RGB")


MASK_BASE = {"id": 1, "type": "linear", "invert": False, "amount": 1.0,
             "params": {"x1": 0.0, "y1": 0.3, "x2": 0.0, "y2": 0.4}}


def _mask(adj, amount=1.0):
    m = dict(MASK_BASE)
    m["adjustments"] = adj
    m["amount"] = amount
    return m


def _diff(a, b):
    aa = np.asarray(a.convert("RGB"), np.float32)
    bb = np.asarray(b.convert("RGB"), np.float32)
    return float(np.abs(aa - bb).mean()), float(np.abs(aa - bb).max())


def main():
    base = _img()
    b8 = np.asarray(base, np.float32)

    print("== 1. _extract_mask_adj 过滤与 Amount 缩放 ==")
    cv = {"rgb": [[0, 0], [128, 190], [255, 255]]}
    cw = {"shadows": [200, 0.4, 0.1], "highlights": [40, 0.3, -0.2], "midtones": [90, 0, 0]}
    adj = lm._extract_mask_adj(_mask({"curves": cv, "color_wheels": cw,
                                      "exposure": 0.2, "bogus": 1}))
    check("curves" in adj and "color_wheels" in adj and adj["exposure"] == 0.2
          and "bogus" not in adj, "提取 curves/color_wheels + 标量，过滤未知键", str(adj))
    adj_h = lm._extract_mask_adj(_mask({"curves": cv, "color_wheels": cw}), 0.5)
    # 曲线 128→190 在 amount .5 下应缩到 128 + 62*0.5 = 159
    mid = [p for p in adj_h["curves"]["rgb"] if p[0] == 128][0]
    check(abs(mid[1] - 159.0) < 0.01, "Amount 0.5 曲线向对角线收缩", str(adj_h["curves"]))
    check(abs(adj_h["color_wheels"]["shadows"][1] - 0.2) < 1e-6
          and abs(adj_h["color_wheels"]["shadows"][2] - 0.05) < 1e-6
          and adj_h["color_wheels"]["shadows"][0] == 200,
          "Amount 0.5 色轮 sat/lum ×0.5、hue 保留", str(adj_h["color_wheels"]))
    check("midtones" not in adj_h["color_wheels"], "中性色轮区被丢弃")
    ident = lm._extract_mask_adj(_mask({"curves": {"rgb": [[0, 0], [255, 255]]},
                                        "color_wheels": {"shadows": [0, 0, 0]}}))
    check(ident == {}, "恒等曲线/中性色轮 = 无调整", str(ident))
    adj0 = lm._extract_mask_adj(_mask({"curves": cv}), 0.0)
    check("curves" not in adj0, "Amount 0 丢弃曲线", str(adj0))

    print("== 2. 8-bit apply_masks：曲线/色轮 + 蒙版隔离 ==")
    out_cv = lm.apply_masks(base, [_mask({"curves": cv})])
    mean_cv, max_cv = _diff(base, out_cv)
    check(mean_cv > 0.5 and max_cv > 10, "曲线蒙版改变像素", f"mean={mean_cv:.2f} max={max_cv:.1f}")
    oa = np.asarray(out_cv, np.float32)
    # 顶部 mask≈0 应基本不变；底部 mask≈1 应变化
    top = float(np.abs(oa[:8] - b8[:8]).mean())
    bot = float(np.abs(oa[-8:] - b8[-8:]).mean())
    check(top < 0.01 and bot > 1.0, "线性蒙版隔离：顶部不变/底部变化", f"top={top:.3f} bot={bot:.2f}")

    out_cw = lm.apply_masks(base, [_mask({"color_wheels": cw})])
    mean_cw, max_cw = _diff(base, out_cw)
    check(mean_cw > 0.3 and max_cw > 8, "色轮蒙版改变像素", f"mean={mean_cw:.2f} max={max_cw:.1f}")
    # 色轮结果应带色偏（R/B 通道差变化）
    ob = np.asarray(out_cw, np.float32)
    rb0 = float((b8[..., 0] - b8[..., 2]).mean())
    rb1 = float((ob[..., 0] - ob[..., 2]).mean())
    check(abs(rb1 - rb0) > 0.2, "色轮产生色偏", f"rb {rb0:.2f}->{rb1:.2f}")

    print("== 3. Amount 强度语义 ==")
    out_a1 = lm.apply_masks(base, [_mask({"curves": cv, "color_wheels": cw}, 1.0)])
    out_a05 = lm.apply_masks(base, [_mask({"curves": cv, "color_wheels": cw}, 0.5)])
    out_a0 = lm.apply_masks(base, [_mask({"curves": cv, "color_wheels": cw}, 0.0)])
    d1 = _diff(base, out_a1)[0]
    d05 = _diff(base, out_a05)[0]
    d0 = _diff(base, out_a0)[0]
    check(d0 < 1e-6, "Amount=0 输出=原图", str(d0))
    check(d05 > 0.1 and d05 < d1, "Amount 0.5 弱于 1.0", f"d1={d1:.2f} d05={d05:.2f}")

    print("== 4. float_ops 与 8-bit parity ==")
    arr0 = np.asarray(base, np.float32) / 255.0
    f1 = fo.masks(arr0.copy(), [_mask({"curves": cv, "color_wheels": cw}, 1.0)])
    f1_img = Image.fromarray(np.clip(np.rint(f1 * 255.0), 0, 255).astype(np.uint8))
    m, mx = _diff(out_a1, f1_img)
    check(m < 3.0 and mx < 40, "8-bit vs float 蒙版曲线/色轮 parity", f"mean={m:.2f} max={mx:.1f}")
    # float 路径仅曲线 / 仅色轮
    fc = fo.masks(arr0.copy(), [_mask({"curves": cv})])
    check(float(np.abs(fc - arr0).mean()) > 0.002, "float 仅曲线生效")
    fw = fo.masks(arr0.copy(), [_mask({"color_wheels": cw})])
    check(float(np.abs(fw - arr0).mean()) > 0.001, "float 仅色轮生效")

    print("== 5. apply_edits / sidecar 往返 ==")
    edits = {"masks": [_mask({"curves": cv, "color_wheels": cw, "exposure": 0.3}, 1.0)]}
    out8 = er.apply_edits(base, edits)
    check(_diff(base, out8)[0] > 0.4, "editor_render.apply_edits 走蒙版曲线/色轮")
    p = os.path.join(os.environ["APS_USER_DATA"], "m.jpg")
    base.save(p, quality=95)
    check(er.save_edits(p, edits) and er.load_edits(p)["masks"][0]["adjustments"]["curves"]
          == cv, "sidecar 序列化往返 curves/color_wheels")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 MASK SPECIAL TEST PASSED")


if __name__ == "__main__":
    main()
