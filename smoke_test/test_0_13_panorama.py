#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_13_panorama.py — 0.13.0 全景拼接回归

覆盖：
  1. 参数校验（<2 / >30 / 不存在 / 非法投影）
  2. perspective 合成：3 张重叠 → 16-bit TIFF + JPEG + 配方 JSON；尺寸/对齐正确；
     防覆盖（第二次自动 _1）；输入文件不变；进度事件
  3. 预览：data URL、投影/焦距来源/重叠率/预计尺寸；不写文件；auto_crop=false
  4. 投影：cylindrical / spherical / auto（旋转视角合成，焦距由单应估计）
  5. 曝光匹配：帧间亮度差 → 增益非 1 且在 [0.5, 2]
  6. detect_panorama_groups：EXIF 时间/相机/焦距 + 重叠度分组与排序，无关照片不误连
  7. 批量：成功组 + 非法组互不影响
  8. 取消：预置 task_id → code=cancelled 且不产出文件
  9. 无重叠 / 不可配准 → 可读错误含“重叠”；旧 photo_merge 包装兼容

运行: python smoke_test/test_0_13_panorama.py
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp_pano_test_")

_events = []
_svc = types.ModuleType("service")
_svc.send_log = lambda *a, **k: None
_svc.send_event = lambda n, d=None, noblock=False: _events.append((n, d or {}))
_svc.register_handler = lambda *a, **k: None
sys.modules["service"] = _svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cv2  # noqa: E402

import panorama_merge as pm  # noqa: E402
import task_cancel  # noqa: E402
import tifffile  # noqa: E402
from photo_merge import handle_merge_panorama as legacy_pano  # noqa: E402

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


def _texture(h, w, seed=11):
    rng = np.random.default_rng(seed)
    noise = rng.uniform(0, 1, (max(2, h // 4), max(2, w // 4), 3)).astype(np.float32)
    base = cv2.resize(noise, (w, h), interpolation=cv2.INTER_CUBIC)
    detail = rng.uniform(-0.12, 0.12, (h, w, 3)).astype(np.float32)
    scene = np.clip(base * 0.8 + 0.2 + detail, 0, 1)
    return (scene * 255).astype(np.uint8)


def _exif(make="Canon", model="Canon EOS R5", date="2026:12:18 10:00:00", focal35=35):
    ex = Image.Exif()
    ex[271] = make
    ex[272] = model
    ex[36867] = date
    ex[36868] = date
    if focal35 is not None:
        ex[41989] = focal35
    return ex


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def _write_crops(tmp, scene8, offsets, width, prefix="pano", fmt="PNG", exif=None,
                 gains=None, quality=96):
    paths = []
    for i, x0 in enumerate(offsets):
        crop = scene8[:, x0:x0 + width]
        if gains is not None:
            crop = np.clip(crop.astype(np.float32) * float(gains[i]), 0, 255).astype(np.uint8)
        p = os.path.join(tmp, f"{prefix}_{i}.{ 'jpg' if fmt == 'JPEG' else 'png' }")
        img = Image.fromarray(crop, "RGB")
        if fmt == "JPEG":
            kw = {"quality": quality}
            if exif is not None:
                kw["exif"] = exif
            img.save(p, "JPEG", **kw)
        else:
            kw = {}
            if exif is not None:
                kw["exif"] = exif
            img.save(p, "PNG", **kw)
        paths.append(p)
    return paths


def test_validation(tmp):
    section("1. 参数校验")
    scene = _texture(240, 700, 3)
    paths = _write_crops(tmp, scene, (0, 200), 420, prefix="val")
    r = pm.handle_merge_panorama({"paths": paths[:1]})
    check(r.get("error") and r.get("code") == "need_two", "少于 2 张 → need_two",
          str(r))
    r = pm.handle_merge_panorama({"paths": [paths[0]] * 31})
    check(r.get("error") and r.get("code") == "too_many", "超过 30 张 → too_many",
          str(r))
    r = pm.handle_merge_panorama({"paths": ["/no/such/a.jpg", "/no/such/b.jpg"]})
    check(r.get("error") and r.get("code") == "decode_failed", "不存在路径 → decode_failed",
          str(r))
    r = pm.handle_merge_panorama({"paths": paths, "projection": "fisheye"})
    check(r.get("error") and r.get("code") == "bad_params", "非法投影 → bad_params", str(r))
    r = pm.handle_merge_panorama_preview({"paths": paths[:1]})
    check(r.get("error") and r.get("code") == "need_two", "预览参数校验", str(r))


def test_merge_perspective(tmp, paths, scene8, exif_paths):
    section("2. perspective 合成 / 输出 / 对齐 / 防覆盖 / 进度")
    before = [_sha(p) for p in paths]
    _events.clear()
    r = pm.handle_merge_panorama({"paths": paths, "projection": "perspective",
                                  "task_id": "t-main"})
    check(r.get("ok") is True, f"合成成功 ({r.get('error')})", str(r))
    if not r.get("ok"):
        return None
    for k in ("path", "tiff_path", "recipe_path"):
        check(os.path.isfile(r.get(k, "")), f"输出存在 {k}")
    out16 = tifffile.imread(r["tiff_path"])
    check(out16.dtype == np.uint16, "TIFF 为 uint16")
    check((out16.shape[0], out16.shape[1]) == (r["height"], r["width"]),
          "返回尺寸与 TIFF 一致")
    check(900 < r["width"] < 1040 and 400 < r["height"] <= 440,
          f"全景尺寸合理 {r['width']}×{r['height']}（场景并集约 1020×440）")
    check(int(out16.max()) > 1024, "TIFF 使用 16-bit 精度（>1024 电平）")
    jpg = Image.open(r["path"])
    check(jpg.size[0] <= 2048 and jpg.size[1] <= 2048 and jpg.size[0] >= jpg.size[1] // 2,
          f"JPEG 预览有效 {jpg.size}")
    recipe = json.load(open(r["recipe_path"], encoding="utf-8"))
    check(recipe["projection"] == "perspective" and recipe["count"] == len(paths)
          and recipe["focal_src"] == "exif" and abs(recipe["focal_mm"] - 35.0) < 0.1,
          "配方含投影/张数/EXIF 焦距", str(recipe)[:160])
    check(recipe["crop"]["width"] == r["width"] and recipe["crop"]["height"] == r["height"],
          "配方 crop 与输出一致")
    check(abs(recipe["overlap_min"] - 0.52) < 0.08, f"重叠率合理 {recipe['overlap_min']}")
    check(any(e[0] == "panorama_progress" and e[1].get("phase") == "blend" for e in _events),
          "发出 panorama_progress 事件")
    check([_sha(p) for p in paths] == before, "输入文件未被修改")
    # 对齐质量：输出与原始场景对应区域逐像素比较（容差含半像素/插值）
    out8 = (out16.astype(np.float32) / 257.0)
    cr = r["crop"]
    best = 1e9
    for oy in range(cr["y"] - 4, cr["y"] + 2):
        for ox in range(cr["x"] - 4, cr["x"] + 2):
            if oy < 0 or ox < 0 or oy + cr["height"] > scene8.shape[0] \
                    or ox + cr["width"] > scene8.shape[1]:
                continue
            ref = scene8[oy:oy + cr["height"], ox:ox + cr["width"]].astype(np.float32)
            d = float(np.mean(np.abs(out8 - ref)))
            best = min(best, d)
    check(best < 6.0, f"输出与原始场景对齐（最小 MAE={best:.2f}）")
    # 防覆盖
    r2 = pm.handle_merge_panorama({"paths": paths, "projection": "perspective"})
    check(r2.get("ok") and r2["tiff_path"] != r["tiff_path"], "第二次合成自动编号不覆盖")
    check(os.path.isfile(r["tiff_path"]) and os.path.isfile(r["path"]), "首次输出仍保留")
    # 旧包装兼容
    r3 = legacy_pano({"paths": paths, "projection": "perspective"})
    check(r3.get("ok") and r3.get("path") and r3.get("width", 0) > r3.get("height", 0),
          "photo_merge.handle_merge_panorama 旧入口兼容")
    return r


def test_preview(tmp, paths, merge_res):
    section("3. 预览 / 焦距与估计尺寸 / auto_crop=false")
    r = pm.handle_merge_panorama_preview({"paths": paths, "projection": "perspective"})
    check(r.get("ok") is True, f"预览成功 ({r.get('error')})", str(r))
    if not r.get("ok"):
        return
    check(str(r.get("preview", "")).startswith("data:image/jpeg;base64,"),
          "预览为 JPEG data URL")
    check(r["projection_used"] == "perspective" and r["focal_src"] == "exif"
          and abs(r["focal_mm"] - 35.0) < 0.1, "预览返回投影与焦距来源")
    check(r["overlap_min"] > 0.2, f"预览重叠率 {r['overlap_min']}")
    est = r.get("est") or {}
    if merge_res:
        dw = abs(est.get("width", 0) - merge_res["width"]) / max(1, merge_res["width"])
        dh = abs(est.get("height", 0) - merge_res["height"]) / max(1, merge_res["height"])
        check(dw < 0.05 and dh < 0.05, f"预计尺寸接近实际 {est} vs {merge_res['width']}×{merge_res['height']}")
    r_full = pm.handle_merge_panorama_preview({"paths": paths, "projection": "perspective",
                                              "auto_crop": False})
    check(r_full.get("ok") and r_full["width"] > r["width"] and r_full["height"] > r["height"],
          "auto_crop=false 预览保留完整画布")


def _rot_y(deg):
    a = np.deg2rad(deg)
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], np.float64)


def test_projections(tmp):
    section("4. cylindrical / spherical / auto（旋转视角，焦距估计）")
    rng = np.random.default_rng(33)
    SW, SH = 2600, 1200
    noise = rng.uniform(0, 1, (SH // 8, SW // 8, 3)).astype(np.float32)
    scene = np.clip(cv2.resize(noise, (SW, SH), interpolation=cv2.INTER_CUBIC) * 0.8 + 0.2, 0, 1)
    f_ref = 900.0
    w, h = 640, 420
    cx, cy = w / 2.0, h / 2.0

    def make_view(yaw_deg):
        R = _rot_y(yaw_deg)
        ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
        d_i = np.stack([(xs - cx) / f_ref, (ys - cy) / f_ref, np.ones_like(xs)], -1)
        d_ref = d_i @ R.T
        lon = np.arctan2(d_ref[..., 0], d_ref[..., 2])
        lat = np.arctan2(d_ref[..., 1], np.hypot(d_ref[..., 0], d_ref[..., 2]))
        u = (lon / np.pi + 0.5) * (SW - 1)
        v = (lat / (np.pi / 2) + 0.5) * (SH - 1)
        out = cv2.remap(scene, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR)
        return (out * 255).astype(np.uint8)

    paths = []
    for i, yaw in enumerate((-22, 0, 22)):
        p = os.path.join(tmp, f"rot_{i}.png")
        Image.fromarray(make_view(yaw), "RGB").save(p)
        paths.append(p)
    expected_f35 = f_ref / np.hypot(w, h) * 43.2666153
    prev = pm.handle_merge_panorama_preview({"paths": paths, "projection": "auto"})
    check(prev.get("ok") is True, f"auto 预览成功 ({prev.get('error')})", str(prev))
    if prev.get("ok"):
        check(prev["projection_used"] in ("cylindrical", "spherical", "perspective"),
              f"auto 选用合法投影 {prev['projection_used']}")
        check(prev["focal_src"] == "estimated"
              and abs(prev["focal_mm"] - expected_f35) < 6.0,
              f"焦距由单应估计 ≈{prev['focal_mm']}mm（期望 {expected_f35:.1f}）")
        check(prev["width"] > w, f"宽幅全景（{prev['width']} > {w}）")
    for proj in ("cylindrical", "spherical"):
        r = pm.handle_merge_panorama({"paths": paths, "projection": proj})
        check(r.get("ok") is True, f"{proj} 合成成功 ({r.get('error')})", str(r))
        if r.get("ok"):
            check(r["projection_used"] == proj and r["width"] > r["height"],
                  f"{proj} 输出 {r['width']}×{r['height']}")
            out16 = tifffile.imread(r["tiff_path"])
            check(out16.dtype == np.uint16 and out16.shape[1] == r["width"],
                  f"{proj} TIFF 有效")


def test_exposure(tmp):
    section("5. 曝光匹配")
    scene = _texture(360, 1100, 15)
    paths = _write_crops(tmp, scene, (0, 280, 560), 500, prefix="exp",
                         fmt="JPEG", exif=_exif(), gains=(0.72, 1.0, 1.28))
    r = pm.handle_merge_panorama({"paths": paths, "projection": "perspective",
                                  "exposure_match": True})
    check(r.get("ok") is True, f"曝光差合成成功 ({r.get('error')})", str(r))
    if r.get("ok"):
        rec = json.load(open(r["recipe_path"], encoding="utf-8"))
        gains = rec.get("gains") or []
        check(len(gains) == 3 and min(gains) >= 0.49 and max(gains) <= 2.01,
              f"增益在范围内 {gains}")
        check(max(gains) - min(gains) > 0.15, f"检测到并补偿曝光差 {gains}")
    r0 = pm.handle_merge_panorama({"paths": paths, "projection": "perspective",
                                   "exposure_match": False})
    check(r0.get("ok") is True, f"关闭曝光匹配仍可合成 ({r0.get('error')})")
    if r0.get("ok"):
        rec0 = json.load(open(r0["recipe_path"], encoding="utf-8"))
        check(all(abs(g - 1.0) < 1e-6 for g in rec0.get("gains", [])),
              "exposure_match=false 时增益全为 1")


def test_detect_groups(tmp):
    section("6. detect_panorama_groups")
    scene = _texture(340, 1200, 21)
    paths = []
    for i, (x0, sec) in enumerate(((0, 0), (240, 1), (480, 2))):
        p = os.path.join(tmp, f"grp_{i}.jpg")
        Image.fromarray(scene[:, x0:x0 + 520], "RGB").save(
            p, "JPEG", quality=96,
            exif=_exif(date=f"2026:12:18 10:00:0{sec}", focal35=35))
        os.utime(p, (1700000000 + sec, 1700000000 + sec))
        paths.append(p)
    other = os.path.join(tmp, "grp_other.jpg")
    thr = np.random.default_rng(99).integers(0, 255, (340, 520, 3), dtype=np.uint8)
    Image.fromarray(thr, "RGB").save(other, "JPEG", quality=96,
                                     exif=_exif(date="2026:12:18 10:02:00", focal35=35))
    os.utime(other, (1700000120, 1700000120))
    all_paths = list(reversed(paths)) + [other]  # 乱序输入应按时间排序
    r = pm.handle_detect_panorama_groups({"paths": all_paths})
    check(r.get("ok") is True, f"识别成功 ({r.get('error')})", str(r))
    if r.get("ok"):
        names = [os.path.basename(x["path"]) for x in r["photos"]]
        check(names[:3] == ["grp_0.jpg", "grp_1.jpg", "grp_2.jpg"], f"photos 按时间排序 {names}")
        grps = r["groups"]
        check(len(grps) == 1 and grps[0]["count"] == 3, f"识别 1 组 3 张 {[(g['count'], g['paths']) for g in grps]}")
        if grps:
            g = grps[0]
            check([os.path.basename(p) for p in g["paths"]]
                  == ["grp_0.jpg", "grp_1.jpg", "grp_2.jpg"], "组内顺序正确")
            check(g["overlap_min"] >= 0.12 and g.get("focal_mm") == 35.0
                  and g.get("camera") == "Canon Canon EOS R5", f"组元数据 {g}")
    r2 = pm.handle_detect_panorama_groups({"paths": [other]})
    check(r2.get("ok") and not r2["groups"] and r2.get("warnings"), "单张/无关照片不成组并给提示")


def test_batch_cancel_fail(tmp):
    section("7-9. 批量 / 取消 / 无重叠错误")
    scene = _texture(320, 1000, 31)
    paths = _write_crops(tmp, scene, (0, 240, 480), 480, prefix="bat")
    r = pm.handle_merge_panorama_batch({
        "groups": [{"paths": paths, "projection": "perspective"},
                   {"paths": paths[:1]}]})
    check(r.get("ok") is True and r.get("processed") == 1 and r.get("failed") == 1,
          f"批量：1 成功 1 失败 ({r.get('processed')}/{r.get('failed')})", str(r)[:200])
    if r.get("failed_groups"):
        check(r["failed_groups"][0].get("code") == "need_two", "失败组带 code")
    if r.get("results"):
        check(r["results"][0].get("group_index") == 1, "结果带 group_index")

    task_cancel.cancel("tc-pano")
    outdir = tempfile.mkdtemp(prefix="lp_pano_cancel_", dir=tmp)
    rc = pm.handle_merge_panorama({"paths": paths, "projection": "perspective",
                                   "dest_dir": outdir, "task_id": "tc-pano"})
    check(rc.get("error") and rc.get("code") == "cancelled" and rc.get("cancelled") is True,
          f"预取消任务 → cancelled ({rc.get('code')})")
    check(not os.listdir(outdir), "取消后未写出正式文件")

    # 互不重叠的随机噪声 → 可读错误含“重叠”
    rng = np.random.default_rng(77)
    junk = []
    for i in range(3):
        p = os.path.join(tmp, f"junk_{i}.png")
        Image.fromarray(rng.integers(0, 255, (300, 400, 3), dtype=np.uint8), "RGB").save(p)
        junk.append(p)
    rj = pm.handle_merge_panorama({"paths": junk, "projection": "perspective"})
    check(bool(rj.get("error")) and "重叠" in rj["error"]
          and rj.get("code") in ("disconnected", "low_overlap", "stitch_failed"),
          f"无重叠照片 → 可读错误 ({rj.get('code')}: {str(rj.get('error'))[:50]})")


def main():
    tmp = tempfile.mkdtemp(prefix="lp_pano_main_")
    test_validation(tmp)
    scene = _texture(440, 1200, 11)
    exif = _exif(focal35=35)
    paths = _write_crops(tmp, scene, (0, 250, 500), 520, prefix="main",
                         fmt="PNG", exif=exif)
    res = test_merge_perspective(tmp, paths, scene, paths)
    test_preview(tmp, paths, res)
    test_projections(tmp)
    test_exposure(tmp)
    test_detect_groups(tmp)
    test_batch_cancel_fail(tmp)
    print(f"\n0.13.0 PANORAMA: PASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
