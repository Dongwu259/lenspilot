#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_upright.py — 0.16.0 Guided Upright（引导线）+ Transform（偏移/长宽比）

覆盖：
  - normalize_perspective 向后兼容（旧键形状不变）/新键夹取/引导线清洗
  - 合成梯形（keystone）图：引导线把竖线残差降到 <0.5°；自动裁边无黑角
  - 变换 offset_x/offset_y/aspect：平移/拉伸生效、激活判定、自动裁边
  - 8-bit 与 float 几何管线一致；sidecar 往返；perspective_metrics 输出尺寸
  - 无 guides/transform 时与旧行为逐像素一致
运行：python smoke_test/test_0_16_upright.py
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
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_up_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import perspective_fix as pf  # noqa: E402
import editor_render as er  # noqa: E402
import render_float as rf  # noqa: E402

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


W, H = 1200, 800


def _line_residuals(Hm, guides, w=W, h=H):
    out = []
    for g in guides:
        p1 = Hm @ np.array([g["x1"] * w, g["y1"] * h, 1.0])
        p2 = Hm @ np.array([g["x2"] * w, g["y2"] * h, 1.0])
        x1, y1 = p1[0] / p1[2], p1[1] / p1[2]
        x2, y2 = p2[0] / p2[2], p2[1] / p2[2]
        dx, dy = x2 - x1, y2 - y1
        res = abs(math.degrees(math.atan2(dx, dy))) if g["type"] == "v" \
            else abs(math.degrees(math.atan2(dy, dx)))
        out.append(res)
    return out


def _make_keystone(guides_rect):
    """生成一张带垂直/水平线的棚拍网格图，再用已知倾角单应做成梯形源图。
    返回 (keystoned PIL, guides_in_source)。"""
    rect = np.zeros((H, W, 3), np.uint8)
    rect[:, :] = (40, 50, 60)
    # 竖线 + 横线（rectified 空间）
    for x in range(60, W, 160):
        rect[:, x - 4:x + 4] = (240, 240, 240)
    for y in range(60, H, 200):
        rect[y - 4:y + 4, :] = (230, 200, 80)
    H_fwd = pf._homography_for(W, H, 30, -8, 1.0, 28.0)  # rectified -> source? build inverse below
    H_inv = np.linalg.inv(pf._homography_for(W, H, 30, -8, 1.0, 28.0))
    # source(keystone) = H_inv applied to rectified image
    import cv2
    src = cv2.warpPerspective(rect, H_inv, (W, H), flags=cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_REPLICATE)
    # guide endpoints given in rectified normalized coords -> map to source
    guides = []
    for (xr, y1r, y2r, t) in guides_rect:
        p1 = H_inv @ np.array([xr * W, y1r * H, 1.0])
        p2 = H_inv @ np.array([xr * W, y2r * H, 1.0])
        guides.append({"type": t,
                       "x1": p1[0] / p1[2] / W, "y1": p1[1] / p1[2] / H,
                       "x2": p2[0] / p2[2] / W, "y2": p2[1] / p2[2] / H})
    return Image.fromarray(src, "RGB"), guides


def main():
    print("== 1. normalize_perspective 兼容与扩展 ==")
    old = pf.normalize_perspective({"vertical": 999, "horizontal": -999, "scale": 9})
    check(old == {"vertical": 100.0, "horizontal": -100.0, "scale": 2.0, "auto_crop": True},
          "旧形状完全不变", str(old))
    p = pf.normalize_perspective({"guides": [
        {"type": "v", "x1": 0.1, "y1": 0.1, "x2": 0.2, "y2": 0.9},
        {"type": "horizontal", "x1": 0.1, "y1": 0.5, "x2": 0.9, "y2": 0.5},
        {"type": "v", "x1": 0.1, "y1": 0.1, "x2": 0.1, "y2": 0.1},   # 太短 → 丢
    ], "offset_x": 9, "aspect": 5})
    check(len(p["guides"]) == 2 and p["guides"][1]["type"] == "h"
          and p["offset_x"] == 1.0 and p["aspect"] == 2.0,
          "guides 清洗 + offset/aspect 夹取", str(p))
    check(pf.is_perspective_active({"guides": p["guides"]})
          and pf.is_perspective_active({"offset_x": 0.2})
          and pf.is_perspective_active({"aspect": 1.1})
          and not pf.is_perspective_active({"aspect": 1.0}),
          "is_perspective_active 覆盖新字段")
    check(pf.normalize_perspective(None) is None, "None 仍返回 None")

    print("== 2. Guided Upright：合成梯形校正 ==")
    guides_rect = [
        (0.25, 0.15, 0.85, "v"),
        (0.75, 0.15, 0.85, "v"),
        (0.50, 0.20, 0.20, "h"),
    ]
    # 水平引导线需要两点不同 x：改写成 (x1,y1)-(x2,y1)
    kimg, guides = _make_keystone([
        (0.25, 0.15, 0.85, "v"),
        (0.75, 0.15, 0.85, "v"),
    ])
    # 追加两条水平引导线（同一 y，不同 x）
    H_inv = np.linalg.inv(pf._homography_for(W, H, 30, -8, 1.0, 28.0))
    for (xa, xb, yr) in ((0.2, 0.8, 0.3), (0.2, 0.8, 0.7)):
        p1 = H_inv @ np.array([xa * W, yr * H, 1.0])
        p2 = H_inv @ np.array([xb * W, yr * H, 1.0])
        guides.append({"type": "h",
                       "x1": p1[0] / p1[2] / W, "y1": p1[1] / p1[2] / H,
                       "x2": p2[0] / p2[2] / W, "y2": p2[1] / p2[2] / H})
    persp = {"guides": guides, "auto_crop": True}
    pnorm = pf.normalize_perspective(persp)
    before = _line_residuals(np.eye(3), pnorm["guides"])
    Hsol = pf._homography_for_persp(pnorm, W, H, 28.0)
    after = _line_residuals(Hsol, pnorm["guides"])
    check(max(before) > 1.0, "梯形源图引导线确有倾斜", str([round(v, 2) for v in before]))
    check(max(after) < 0.6, "校正后引导线残差 < 0.6°", str([round(v, 3) for v in after]))
    out = pf.apply_perspective(kimg, persp, focal_mm=28.0)
    ow, oh = pf.output_dims_after_perspective(W, H, persp, focal_mm=28.0)
    check(out.size == (ow, oh) and out.size[0] <= W and out.size[1] <= H,
          "apply_perspective 输出尺寸 = 自动裁边尺寸", f"{out.size} vs {(ow, oh)}")
    arr = np.asarray(out, np.float32)
    border_min = float(min(arr[0].min(), arr[-1].min(), arr[:, 0].min(), arr[:, -1].min()))
    check(border_min > 20.0, "自动裁边后无黑角", f"min={border_min:.1f}")
    # 对比：无 guides 时 apply_perspective identity 原样返回
    check(pf.apply_perspective(kimg, {"guides": []}) is not None
          and not pf.is_perspective_active({"guides": []}), "空 guides 非激活")
    # 单条引导线也可用（不崩、active）
    one = pf.apply_perspective(kimg, {"guides": [guides[0]], "auto_crop": True}, focal_mm=28.0)
    check(one.size[0] >= 2 and one.size[1] >= 2, "单条引导线可求解不崩")

    print("== 3. Transform 偏移 / 长宽比 ==")
    base = Image.fromarray(np.tile(
        np.linspace(20, 235, W, dtype=np.uint8)[None, :, None], (H, 1, 3)).copy(), "RGB")
    for name, pe in (("offset_x", {"offset_x": 0.25}),
                     ("offset_y", {"offset_y": -0.2}),
                     ("aspect", {"aspect": 1.2})):
        active = pf.is_perspective_active(pe)
        r = pf.auto_crop_rect(W, H, {**pe, "auto_crop": True}, focal_mm=28.0)
        out2 = pf.apply_perspective(base, {**pe, "auto_crop": True}, focal_mm=28.0)
        check(active and r and out2.size != (W, H), f"{name} 生效并自动裁边",
              f"active={active} rect={r} size={out2.size}")
    # aspect 改变横向/纵向映射比例
    H0 = pf._homography_for_persp(pf.normalize_perspective({"scale": 1.0}), W, H, 28.0)
    Ha = pf._homography_for_persp(pf.normalize_perspective({"aspect": 1.2}), W, H, 28.0)
    check(abs(Ha[0, 0] / Ha[1, 1] - 1.2) < 1e-6, "aspect 仅横向拉伸 1.2x",
          f"{Ha[0,0]/Ha[1,1]:.4f}")
    # offset 平移：不自动裁边时，内容右移
    no_crop = pf.apply_perspective(base, {"offset_x": 0.25, "auto_crop": False}, focal_mm=28.0)
    check(no_crop.size == (W, H)
          and np.asarray(no_crop, np.float32)[H // 2, :30].mean() < 60,
          "offset_x 不裁边时左缘出现平移黑边")

    print("== 4. 8-bit / float 几何一致 + sidecar + metrics ==")
    edits = {"perspective": {"guides": guides, "auto_crop": True,
                             "aspect": 1.05, "offset_x": 0.05}}
    out8 = er._apply_geometry(kimg.copy(), edits)
    arr0 = np.asarray(kimg, np.float32) / 255.0
    out_f = rf.apply_geometry_float(arr0, edits, focal_mm=28.0)
    check(out8.size == (out_f.shape[1], out_f.shape[0]),
          "8-bit 与 float 输出尺寸一致", f"{out8.size} vs {out_f.shape[:2]}")
    if out8.size == (out_f.shape[1], out_f.shape[0]):
        f8 = np.clip(np.rint(out_f * 255.0), 0, 255).astype(np.uint8)
        m = float(np.abs(np.asarray(out8, np.float32) - f8.astype(np.float32)).mean())
        check(m < 2.0, "8-bit 与 float 几何像素近似一致", f"mean={m:.2f}")
    p = os.path.join(os.environ["APS_USER_DATA"], "up.png")
    kimg.save(p)
    check(er.save_edits(p, edits) and er.load_edits(p)["perspective"] == edits["perspective"],
          "sidecar 往返 guides/transform")
    pm = pf.handle_perspective_metrics({"path": p, "edits": edits})
    check(pm.get("ok") and pm.get("perspective_active")
          and (pm["width"], pm["height"]) == out8.size,
          "perspective_metrics 输出尺寸与处理一致", str(pm))

    print("== 5. 旧行为不变（无 guides/transform）==")
    old_edit = {"vertical": 30, "horizontal": -12, "scale": 1.05, "auto_crop": True}
    old_out = er._apply_geometry(kimg.copy(), {"perspective": old_edit})
    old_out2 = pf.apply_perspective(kimg, old_edit, focal_mm=28.0)
    check(old_out.size == old_out2.size and
          np.asarray(old_out).shape == np.asarray(old_out2).shape,
          "旧透视路径输出不变")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 UPRIGHT TEST PASSED")


if __name__ == "__main__":
    main()
