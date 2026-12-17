#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_phase3_color_wheels.py — 0.12.0 Phase 3 四色轮引擎 / 渲染集成回归

覆盖：
  1. identity 严格返回原图；normalize 清洗/钳制
  2. OKLab 方向性：中性灰加色后 a/b 投影与 hue 向量一致（0/90/180/270）
  3. 分区局部性：shadows 影响暗部 > 亮部；highlights 相反；midtones 中间最多；offset 全局
  4. 亮度单调性：offset lum ± 对灰阶单调；分区 lum 方向正确
  5. 叠加/范围/clip：多轮叠加输出合法 uint8；RGBA alpha、img.info 保留
  6. 渲染管线：apply_edits 应用 color_wheels；旧 color_grading 保持旧路径；
     sidecar 保存读回；DEFAULT_EDITS/batch tone 分组；旧预设不携带 look 保留
  7. 性能：1024×1024 四轮全开 < 0.5s（实测约 0.2s）

运行: python smoke_test/test_phase3_color_wheels.py
"""
import json
import os
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp_cw_test_")

_svc = types.ModuleType("service")
_svc.send_log = lambda *a, **k: None
_svc.send_event = lambda *a, **k: None
_svc.register_handler = lambda *a, **k: None
sys.modules["service"] = _svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import editor_render as er  # noqa: E402
import photo_editor as pe  # noqa: E402
import photo_s.color_wheels as cw  # noqa: E402
import photo_s.grade as grade  # noqa: E402
from photo_s.color_wheels import apply_color_wheels, normalize_color_wheels  # noqa: E402

PASS = 0
FAIL = 0


def ok(name):
    global PASS
    PASS += 1
    print(f"  [OK] {name}")


def bad(name, detail=""):
    global FAIL
    FAIL += 1
    print(f"  [FAIL] {name} {detail}")


def check(cond, name, detail=""):
    ok(name) if cond else bad(name, detail)


def section(t):
    print(f"\n── {t}")


def gray_strip(level, size=(64, 64)):
    return Image.new("RGB", size, (level, level, level))


def mean_delta(src_img, wheels, region=None):
    out = apply_color_wheels(src_img, wheels)
    a = np.asarray(src_img, np.float32)
    b = np.asarray(out, np.float32)
    d = np.abs(b - a)
    if region:
        d = d[region]
    return float(d.mean())


def test_engine():
    section("1-5. color_wheels 引擎")
    img = Image.new("RGB", (80, 60), (120, 130, 140))
    # identity
    check(apply_color_wheels(img, None) is img, "None 返回原对象")
    check(apply_color_wheels(img, {}) is img, "空 dict 返回原对象")
    check(apply_color_wheels(img, {"shadows": [0, 0, 0], "offset": [120, 0, 0]}) is img,
          "全零参数返回原对象")
    check(apply_color_wheels(img, {"bogus": [30, 0.5]}) is img, "未知区域忽略")
    # normalize
    n = normalize_color_wheels({
        "shadows": [390, 2.5, -3], "midtones": [0, 0, 0], "offset": [-30, 0.2],
        "highlights": {"hue": 100, "sat": 0.3, "lum": 0.1}, "bad": [1, 2],
    })
    check(n.get("shadows") == [30.0, 1.0, -1.0] and "midtones" not in n
          and "bad" not in n and n.get("offset") == [330.0, 0.2, 0.0]
          and n.get("highlights") == [100.0, 0.3, 0.1],
          f"normalize 钳制/回绕/过滤: {n}")

    # 方向性：中性灰（中灰 128）用 offset 加色（全图权重 1）
    base = Image.new("RGB", (32, 32), (128, 128, 128))
    lin0 = cw._srgb_to_linear(np.asarray(base, np.float32) / 255.0)
    L0, a0, b0 = cw._linear_to_oklab(lin0)
    for hue in (0, 90, 180, 270):
        out = apply_color_wheels(base, {"offset": [hue, 0.8, 0]})
        lin1 = cw._srgb_to_linear(np.asarray(out, np.float32) / 255.0)
        L1, a1, b1 = cw._linear_to_oklab(lin1)
        da, db = float((a1 - a0).mean()), float((b1 - b0).mean())
        ang = np.deg2rad(hue)
        proj = da * np.cos(ang) + db * np.sin(ang)
        perp = -da * np.sin(ang) + db * np.cos(ang)
        check(proj > 0.01 and abs(perp) < abs(proj) * 0.25,
              f"hue {hue}° 方向性正确 (proj={proj:.3f}, perp={perp:.3f})")
    # 负 saturation 反向
    outp = apply_color_wheels(base, {"offset": [0, 0.6, 0]})
    outn = apply_color_wheels(base, {"offset": [0, -0.6, 0]})
    ap = float(np.asarray(outp, np.float32)[..., 0].mean() - 128)
    an = float(np.asarray(outn, np.float32)[..., 0].mean() - 128)
    check(ap > 3 and an < -3, f"正/负饱和度方向相反 (R delta {ap:.1f}/{an:.1f})")

    # 分区局部性：均匀色块 L=40/128/220
    dark, mid, bright = gray_strip(40), gray_strip(128), gray_strip(220)
    d_sh = [mean_delta(x, {"shadows": [30, 0.7, 0]}) for x in (dark, mid, bright)]
    d_hi = [mean_delta(x, {"highlights": [30, 0.7, 0]}) for x in (dark, mid, bright)]
    d_mid = [mean_delta(x, {"midtones": [30, 0.7, 0]}) for x in (dark, mid, bright)]
    check(d_sh[0] > d_sh[2] * 2.0 and d_sh[0] > d_sh[1],
          f"shadows 主要作用于暗部: {[round(v, 2) for v in d_sh]}")
    check(d_hi[2] > d_hi[0] * 2.0 and d_hi[2] > d_hi[1],
          f"highlights 主要作用于亮部: {[round(v, 2) for v in d_hi]}")
    check(d_mid[1] > d_mid[0] * 1.5 and d_mid[1] > d_mid[2] * 1.5,
          f"midtones 主要作用于中间调: {[round(v, 2) for v in d_mid]}")
    # offset 全局：三档都受影响
    d_off = [mean_delta(x, {"offset": [30, 0.4, 0]}) for x in (dark, mid, bright)]
    check(min(d_off) > 1.0, f"offset 全局生效: {[round(v, 2) for v in d_off]}")

    # 亮度单调性：全灰阶（0..255 竖条）
    ramp = np.tile(np.linspace(0, 255, 256, dtype=np.uint8)[None, :], (24, 1))
    ramp_img = Image.fromarray(np.stack([ramp] * 3, -1), "RGB")
    for lum in (0.5, -0.5):
        out = np.asarray(apply_color_wheels(ramp_img, {"offset": [0, 0, lum]}), np.float32)
        lum_row = out.mean(axis=(0, 2))
        check(np.all(np.diff(lum_row) >= -1e-4), f"offset lum={lum} 灰阶亮度单调")
        if lum > 0:
            check(lum_row[-1] > lum_row[0] and lum_row[128] > 128,
                  "offset lum>0 提升中间调/亮部")
        else:
            check(lum_row[128] < 128, "offset lum<0 降低中间调")
    # shadows lum 抬暗部
    d_dark_lum = mean_delta(dark, {"shadows": [0, 0, 0.5]})
    d_bright_lum = mean_delta(bright, {"shadows": [0, 0, 0.5]})
    check(d_dark_lum > d_bright_lum * 1.5,
          f"shadows lum 主要抬暗部 ({d_dark_lum:.1f} vs {d_bright_lum:.1f})")

    # 叠加与范围
    photo = Image.fromarray(np.random.default_rng(2).integers(0, 256, (120, 160, 3), dtype=np.uint8), "RGB")
    allw = {
        "shadows": [200, 0.5, 0.2], "midtones": [40, 0.4, -0.1],
        "highlights": [120, 0.5, 0.1], "offset": [300, 0.3, 0.05],
    }
    out = apply_color_wheels(photo, allw)
    arr = np.asarray(out)
    check(out.size == photo.size and arr.dtype == np.uint8 and arr.shape == (120, 160, 3),
          "四轮叠加输出合法")
    # 单独 vs 叠加不同
    one = apply_color_wheels(photo, {"shadows": [200, 0.5, 0.2]})
    check(not np.array_equal(np.asarray(out), np.asarray(one)), "多轮叠加产生复合效果")
    # RGBA alpha + info 保留
    rgba = photo.convert("RGBA")
    rgba.putalpha(Image.new("L", photo.size, 137))
    rgba.info["test_meta"] = "keep-me"
    out_rgba = apply_color_wheels(rgba, {"offset": [90, 0.4, 0.1]})
    check(out_rgba.mode == "RGBA"
          and np.all(np.asarray(out_rgba.getchannel("A")) == 137)
          and out_rgba.info.get("test_meta") == "keep-me",
          "RGBA alpha 与 info 保留")
    # 极端参数不崩、不越界
    extreme = apply_color_wheels(photo, {"offset": [45, 1.0, 1.0], "shadows": [180, -1.0, -1.0]})
    check(extreme.size == photo.size, "极端参数安全裁剪不崩溃")
    # 输入不被原地修改
    orig = np.asarray(photo).copy()
    apply_color_wheels(photo, allw)
    check(np.array_equal(np.asarray(photo), orig), "不修改输入图像")


def test_pipeline():
    section("6. 渲染管线 / 兼容 / 批处理")
    img = Image.new("RGB", (64, 48), (110, 140, 170))
    wheels = {"midtones": [40, 0.4, 0.05], "shadows": [20, 0.4, 0.1],
              "highlights": [210, 0.3, -0.1]}
    direct = apply_color_wheels(img, wheels)
    via_edit = er.apply_edits(img, {"color_wheels": wheels})
    check(np.array_equal(np.asarray(direct), np.asarray(via_edit)),
          "apply_edits 的 color_wheels 渲染与引擎直接调用一致")
    check("color_wheels" in er.DEFAULT_EDITS and er.DEFAULT_EDITS["color_wheels"] is None,
          "DEFAULT_EDITS 包含 color_wheels=None")
    # 旧 color_grading 旧路径不受影响
    cg = {"midtones": [220, 0.3, -0.05]}
    legacy_direct = grade.apply_color_grading(img, midtones=cg["midtones"])
    legacy_edit = er.apply_edits(img, {"color_grading": cg})
    check(np.array_equal(np.asarray(legacy_direct), np.asarray(legacy_edit)),
          "旧 color_grading 仍走原 grade 路径（兼容）")
    # 同时存在的场景（防御）：两个都应用
    both = er.apply_edits(img, {"color_grading": cg, "color_wheels": wheels})
    check(not np.array_equal(np.asarray(both), np.asarray(legacy_edit))
          and not np.array_equal(np.asarray(both), np.asarray(via_edit)),
          "旧+新同时存在时两者都可生效")
    # sidecar 读写
    tmp = tempfile.mkdtemp(prefix="lp_cw_render_")
    fp = os.path.join(tmp, "cw.jpg")
    img.save(fp, "JPEG", quality=95)
    er.save_edits(fp, {**er.DEFAULT_EDITS, "color_wheels": wheels})
    loaded = er.load_edits(fp)
    check(loaded.get("color_wheels") == wheels and loaded.get("color_grading") is None,
          "sidecar 保存/读回 color_wheels（清旧键）")
    # 预览缓存与几何无关（pixel 阶段可缓存命中）
    r1 = er._apply_edits_preview(fp, {"color_wheels": wheels}, 400)
    r2 = er._apply_edits_preview(fp, {"color_wheels": {"offset": [30, 0.5, 0.1]}}, 400)
    check(r1.get("preview", "").startswith("data:image/jpeg")
          and r2.get("preview", "").startswith("data:image/jpeg")
          and r1["preview"] != r2["preview"], "预览路径支持 color_wheels 且不同参数结果不同")
    # 批量字段分组 & 预设保留目标
    check("color_wheels" in pe._BATCH_FIELD_GROUPS["tone"], "批量 tone 字段组包含 color_wheels")
    check(pe._filter_batch_edits({"color_wheels": wheels, "crop": [1, 2, 3, 4]}, ["tone"])
          == {"color_wheels": wheels}, "批量 tone 过滤保留 color_wheels 不含 crop")
    check("color_wheels" not in pe._PRESET_KEEP_TARGET,
          "color_wheels 属于 look 键（预设可传播，不在 keep-target）")
    # 旧预设（仅 color_grading）经 _merge_preset_edits 仍保留旧键
    target = {**er.DEFAULT_EDITS, "exposure": 0.5, "color_wheels": wheels}
    merged = pe._merge_preset_edits(target, {"color_grading": cg})
    check(merged.get("color_grading") == cg and merged.get("color_wheels") is None
          and merged.get("crop") == target.get("crop"),
          "旧预设 color_grading 通过 _merge_preset_edits 正常传播并沿用旧路径")
    # 无 color_wheels 的旧编辑图片输出不变
    plain = er.apply_edits(img, {**er.DEFAULT_EDITS})
    check(np.array_equal(np.asarray(plain), np.asarray(img)), "默认编辑输出与原图一致")


def test_performance():
    section("7. 性能")
    rng = np.random.default_rng(1)
    big = Image.fromarray(rng.integers(0, 256, (1024, 1024, 3), dtype=np.uint8), "RGB")
    wheels = {"shadows": [20, 0.5, 0.1], "midtones": [80, 0.3, -0.05],
              "highlights": [200, 0.4, -0.1], "offset": [120, 0.2, 0.05]}
    t0 = time.time()
    apply_color_wheels(big, wheels)
    dt = time.time() - t0
    check(dt < 0.5, f"1024×1024 四轮全开耗时 {dt:.3f}s (<0.5s，目标 ~0.2s)")
    # 只有 offset 时更快
    t0 = time.time()
    apply_color_wheels(big, {"offset": [120, 0.2, 0.05]})
    dt2 = time.time() - t0
    print(f"    (仅 offset: {dt2:.3f}s)")


def main():
    test_engine()
    test_pipeline()
    test_performance()
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
