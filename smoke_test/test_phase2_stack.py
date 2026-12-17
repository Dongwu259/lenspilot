#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_phase2_stack.py — 0.12.0 Phase 2 RAW/照片堆栈回归

覆盖：
  1. average 降噪（多帧平均残差 < 单帧）
  2. median 去除移动物体（与 average 对比）
  3. maximum 星轨保留（各帧亮点均保留）、minimum 去除亮部瞬态
  4. 手持错位对齐（aligned 清晰度 > 未对齐；maximum 默认不对齐）
  5. 16-bit TIFF 输出（uint16 / >1024 电平）、JPEG 预览、首帧 EXIF、命名/防覆盖、配方 JSON
  6. 曝光差 warnings + normalize_exposure、尺寸/相机不一致拒绝、参数校验
  7. 预览（不写文件）、进度事件、取消
  8. 中值水平分块与内存栈结果逐像素一致；RAW 线性解码由 Phase 1 测试覆盖，这里验证 load_linear 入口

运行: python smoke_test/test_phase2_stack.py
"""
import base64
import io
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp_stack_test_")

_events = []
_svc = types.ModuleType("service")
_svc.send_log = lambda *a, **k: None
_svc.send_event = lambda n, d=None, noblock=False: _events.append((n, d or {}))
_svc.register_handler = lambda *a, **k: None
sys.modules["service"] = _svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cv2  # noqa: E402

import raw_develop as rd  # noqa: E402
import stack_merge  # noqa: E402
import task_cancel  # noqa: E402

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


def _save_frame(path, lin, fmt="PNG", exif=None, quality=96):
    """线性 RGB (H,W,3) float32 → sRGB 显示编码保存。"""
    disp = (rd.linear_to_srgb(np.clip(lin, 0.0, 1.0)) * 255.0 + 0.5).astype(np.uint8)
    im = Image.fromarray(disp, "RGB")
    if fmt == "JPEG":
        kw = {"quality": quality}
        if exif is not None:
            kw["exif"] = exif
        im.save(path, "JPEG", **kw)
    else:
        im.save(path, "PNG")
    return path


def _scene_lin(w=320, h=240, seed=11):
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    g = 0.1 + 0.45 * (x / w) + 0.3 * (y / h)
    for _ in range(10):
        cx, cy = rng.uniform(0.1, 0.9), rng.uniform(0.1, 0.9)
        r = rng.uniform(0.05, 0.16)
        g += rng.uniform(0.05, 0.35) * np.exp(-((x / w - cx) ** 2 + (y / h - cy) ** 2) / (2 * r * r))
    g = np.clip(g, 0.02, 0.9)
    return np.stack([g, g * 0.97 + 0.01, g * 0.88 + 0.02], -1).astype(np.float32)


def _exif_cam(make, model, date="2024:07:01 10:00:00"):
    ex = Image.Exif()
    ex[36867] = date
    ex[36868] = date
    ex[271] = make
    ex[272] = model
    return ex


def test_modes():
    section("1-3. 堆栈模式：average / median / maximum / minimum")
    tmp = tempfile.mkdtemp(prefix="lp_stack_m_")
    lin = np.full((120, 160, 3), 0.25, np.float32)
    y, x = np.mgrid[0:120, 0:160].astype(np.float32)
    lin[..., 0] += 0.12 * x / 160
    lin[..., 1] += 0.10 * y / 120
    rng = np.random.default_rng(5)
    sig = 0.045
    paths = []
    for i in range(7):
        fr = np.clip(lin + rng.normal(0, sig, lin.shape).astype(np.float32), 0, 1)
        paths.append(_save_frame(os.path.join(tmp, f"n{i}.png"), fr))
    r = stack_merge.handle_stack_photos({"paths": paths, "mode": "average", "align": False})
    check(r.get("ok") is True and r.get("mode") == "average" and r.get("bit_depth") == 16,
          f"average 合成成功 ({r.get('error')})")
    if r.get("ok"):
        import tifffile
        out = tifffile.imread(r["tiff_path"]).astype(np.float32) / 65535.0
        # 用同一 anchor 将无噪声参考/单帧转成显示域做残差比较
        ref_disp = stack_merge._tone_map(lin, r["anchor"])
        single = stack_merge._tone_map(
            rd.srgb_to_linear(np.asarray(Image.open(paths[0]), np.float32) / 255.0), r["anchor"])
        err_ref = float(np.mean(np.abs(ref_disp - out)))
        err_single = float(np.mean(np.abs(single - out)))
        # 以第二张单帧与第一张的平均差作为单帧噪声水平参照
        f1 = stack_merge._tone_map(
            rd.srgb_to_linear(np.asarray(Image.open(paths[1]), np.float32) / 255.0), r["anchor"])
        noise_ref = float(np.mean(np.abs(single - f1)))
        check(noise_ref > 0.015 and err_ref < noise_ref * 0.55,
              f"average 降噪生效（平均 vs 无噪参考误差 {err_ref:.4f} < 单帧噪声 {noise_ref:.4f} ×0.55）")
        check(int((tifffile.imread(r["tiff_path"]).dtype == np.uint16)) == 1,
              "average 输出 uint16 TIFF")
        # 预览 / 配方 / EXIF 无
        jpg = Image.open(r["path"])
        check(jpg.size == (160, 120), "JPEG 预览尺寸正确")
        check(os.path.isfile(r.get("recipe_path", "")) and json.load(
            open(r["recipe_path"], encoding="utf-8"))["mode"] == "average",
            "输出 .stack.json 配方")
        r2 = stack_merge.handle_stack_photos({"paths": paths, "mode": "average", "align": False})
        check(r2.get("ok") and r2["path"] != r["path"] and "_stack_1." in r2["path"],
              "同名不覆盖（自动编号 _stack_1）")

    # 移动物体：一帧出现明亮方块 → median 去除，average 仍被抬亮
    tmp2 = tempfile.mkdtemp(prefix="lp_stack_med_")
    base = _scene_lin(160, 120, seed=3) * 0.3
    y0, x0 = 40, 55
    mov_paths = []
    for i in range(5):
        fr = base.copy()
        if i == 2:
            fr[y0:y0 + 26, x0:x0 + 34] = 0.95
        mov_paths.append(_save_frame(os.path.join(tmp2, f"m{i}.png"), fr))
    ravg = stack_merge.handle_stack_photos({"paths": mov_paths, "mode": "average", "align": False})
    rmed = stack_merge.handle_stack_photos({"paths": mov_paths, "mode": "median", "align": False})
    check(ravg.get("ok") and rmed.get("ok"), "移动物场景 average/median 均成功")
    if ravg.get("ok") and rmed.get("ok"):
        a_avg = np.asarray(Image.open(ravg["path"]), np.float32)
        a_med = np.asarray(Image.open(rmed["path"]), np.float32)
        box_avg = float(a_avg[y0 + 6:y0 + 20, x0 + 8:x0 + 26].mean())
        box_med = float(a_med[y0 + 6:y0 + 20, x0 + 8:x0 + 26].mean())
        outside = np.ones(a_avg.shape[:2], bool)
        outside[y0 - 3:y0 + 29, x0 - 3:x0 + 37] = False
        bg_med = float(a_med[outside].mean())
        check(box_avg > box_med + 8.0, f"median 去除移动亮块（avg={box_avg:.1f} vs med={box_med:.1f}）")
        check(abs(box_med - bg_med) < 35.0, f"median 方块区接近周围亮度（{box_med:.1f} vs {bg_med:.1f}）")

    # 星轨：每帧一个不同位置的亮点 → maximum 全部保留
    tmp3 = tempfile.mkdtemp(prefix="lp_stack_star_")
    star_paths = []
    dots = [(30, 30), (35, 110), (75, 60), (90, 130)]
    for i, (dy, dx) in enumerate(dots):
        fr = np.full((140, 180, 3), 0.03, np.float32)
        fr[dy:dy + 6, dx:dx + 6] = 0.95
        star_paths.append(_save_frame(os.path.join(tmp3, f"s{i}.png"), fr))
    rmax = stack_merge.handle_stack_photos({"paths": star_paths, "mode": "maximum"})
    check(rmax.get("ok") and rmax.get("mode") == "maximum", f"maximum 星轨合成成功 ({rmax.get('error')})")
    if rmax.get("ok"):
        check(not rmax.get("aligned"), "maximum 默认不对齐")
        check(all(m in ("identity", "reference") for m in rmax["align_methods"]),
              "maximum 默认对齐方式为 identity/reference")
        a = np.asarray(Image.open(rmax["path"]), np.float32).mean(axis=2)
        vals = [float(a[dy + 2:dy + 4, dx + 2:dx + 4].mean()) for dy, dx in dots]
        check(all(v > 120.0 for v in vals), f"maximum 保留全部亮点轨迹 ({[round(v, 1) for v in vals]})")
    # minimum：仅一帧有亮斑 → 输出去除亮斑
    min_paths = []
    for i in range(4):
        fr = np.full((140, 180, 3), 0.22, np.float32)
        if i == 1:
            fr[60:74, 80:100] = 0.95
        min_paths.append(_save_frame(os.path.join(tmp3, f"mn{i}.png"), fr))
    rmin = stack_merge.handle_stack_photos({"paths": min_paths, "mode": "minimum"})
    check(rmin.get("ok") and rmin.get("mode") == "minimum", "minimum 合成成功")
    if rmin.get("ok"):
        a = np.asarray(Image.open(rmin["path"]), np.float32).mean(axis=2)
        spot = float(a[62:72, 82:96].mean())
        bg = float(a[100:120, 20:60].mean())
        check(spot < bg + 20.0, f"minimum 去除亮部瞬态（spot={spot:.1f} bg={bg:.1f}）")


def test_align_and_exposure():
    section("4/6. 对齐 / 曝光归一 / 校验")
    tmp = tempfile.mkdtemp(prefix="lp_stack_align_")
    # 带纹理场景 + 手持错位
    rng = np.random.default_rng(9)
    W, H = 360, 260
    gray = rng.normal(128, 50, (H, W)).astype(np.float32)
    for _ in range(12):
        x0 = int(rng.integers(15, W - 50)); y0 = int(rng.integers(15, H - 50))
        gray[y0:y0 + int(rng.integers(18, 40)), x0:x0 + int(rng.integers(18, 40))] = float(rng.uniform(30, 225))
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    gray = np.clip(gray, 10, 240)
    rad = np.stack([gray / 255.0 * 0.5 + 0.05] * 3, -1).astype(np.float32)
    # 直接以显示灰度为源生成线性（近似）
    rad = rd.srgb_to_linear(np.stack([gray] * 3, -1) / 255.0)
    transforms = [
        np.array([[1.012, -0.015, 6.0], [0.015, 1.008, -4.0], [0, 0, 1]], np.float64),
        None,
        np.array([[0.994, 0.012, -5.0], [-0.012, 0.996, 5.0], [0, 0, 1]], np.float64),
    ]
    apaths = []
    for i, ev in enumerate([0.0, 0.0, 0.0]):
        fr = np.clip(rad * (2.0 ** ev), 0, 1)
        disp = (rd.linear_to_srgb(fr) * 255 + 0.5).astype(np.uint8)
        if transforms[i] is not None:
            disp = cv2.warpPerspective(
                disp, np.linalg.inv(transforms[i]), (W, H),
                flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        p = os.path.join(tmp, f"a{i}.jpg")
        Image.fromarray(disp, "RGB").save(p, "JPEG", quality=96)
        apaths.append(p)
    al = stack_merge.handle_stack_photos({"paths": apaths, "mode": "average", "align": True})
    un = stack_merge.handle_stack_photos({"paths": apaths, "mode": "average", "align": False})
    check(al.get("ok") and un.get("ok"), "对齐/未对齐平均均成功")
    if al.get("ok") and un.get("ok"):
        check(al.get("aligned") is True and any(m not in ("identity", "reference") for m in al["align_methods"]),
              f"自动对齐生效: {al['align_methods']}")
        def sharpness(path):
            g = np.asarray(Image.open(path).convert("L"), np.float32)
            c = g[20:-20, 20:-20]
            lap = cv2.Laplacian(c, cv2.CV_32F)
            return float(lap.var())
        s_al = sharpness(al["path"]); s_un = sharpness(un["path"])
        check(s_al > s_un * 1.15, f"对齐后清晰度高于未对齐（{s_al:.1f} vs {s_un:.1f}）")
        check(all(m in ("identity", "reference") for m in un["align_methods"]),
              "align=false 返回 identity")

    # 曝光差 warning + normalize_exposure
    tmp2 = tempfile.mkdtemp(prefix="lp_stack_exp_")
    base = _scene_lin(160, 120, seed=17)
    epaths = []
    for i, gain in enumerate((0.5, 1.0, 2.0)):
        epaths.append(_save_frame(os.path.join(tmp2, f"e{i}.png"), np.clip(base * gain, 0, 1)))
    e0 = stack_merge.handle_stack_photos({"paths": epaths, "mode": "average", "align": False})
    e1 = stack_merge.handle_stack_photos({"paths": epaths, "mode": "average", "align": False,
                                          "normalize_exposure": True})
    check(e0.get("ok") and e1.get("ok"), "曝光不一致场景两种模式均成功")
    if e0.get("ok") and e1.get("ok"):
        check(any("曝光" in w and "EV" in w for w in e0.get("warnings", [])),
              f"未归一时给出曝光差警告: {e0.get('warnings')}")
        check(any("已按参考帧亮度归一" in w for w in e1.get("warnings", [])),
              "归一模式警告说明已归一")
        check(e0.get("normalize_exposure") is False and e1.get("normalize_exposure") is True,
              "normalize_exposure 标志正确回传")
        check(abs(e1["scales"][0] - 0.5) < 0.12 and abs(e1["scales"][2] - 2.0) < 0.25,
              f"估计曝光倍率接近真实值: {e1['scales']}")
        # 归一后各帧被拉到参考帧曝光；输出仍然有效且与未归一同尺寸
        check(Image.open(e1["path"]).size == Image.open(e0["path"]).size,
              "曝光归一输出尺寸一致")
    # 相同曝光不应报警
    same = [epaths[1], epaths[1]]
    # 复制一份避免同路径？同路径允许但去重? 测试用不同文件
    sp2 = os.path.join(tmp2, "e1_copy.png")
    Image.open(epaths[1]).save(sp2)
    same = stack_merge.handle_stack_photos({"paths": [epaths[1], sp2], "mode": "average", "align": False})
    check(same.get("ok") and not any("曝光差" in w for w in same.get("warnings", [])),
          "相同曝光不产生曝光差警告")

    # 尺寸不一致 / 相机不一致 / 参数校验
    small = os.path.join(tmp2, "small.png")
    Image.new("RGB", (80, 60), (120, 120, 120)).save(small)
    rs = stack_merge.handle_stack_photos({"paths": [epaths[0], small]})
    check("error" in rs and ("尺寸" in rs["error"]), f"尺寸不一致拒绝: {rs.get('error')}")
    ex_a = _exif_cam("CamA", "ModelA")
    ex_b = _exif_cam("CamB", "ModelB")
    pa = os.path.join(tmp2, "camA.jpg"); _save_frame(pa, base, fmt="JPEG", exif=ex_a)
    pb = os.path.join(tmp2, "camB.jpg"); _save_frame(pb, base, fmt="JPEG", exif=ex_b)
    rc = stack_merge.handle_stack_photos({"paths": [pa, pb]})
    check("error" in rc and ("相机" in rc["error"]), f"相机不一致拒绝: {rc.get('error')}")
    check("error" in stack_merge.handle_stack_photos({"paths": [pa]}), "少于 2 张报错")
    check("error" in stack_merge.handle_stack_photos({"paths": [pa] * 65}), "超过 64 张报错")
    check("error" in stack_merge.handle_stack_photos({"paths": [pa, pb], "mode": "weird"}),
          "未知模式报错")


def test_output_and_preview_cancel_strip():
    section("5/7/8. 输出 / 预览 / 进度 / 取消 / 中值分块")
    tmp = tempfile.mkdtemp(prefix="lp_stack_out_")
    lin = _scene_lin(200, 140, seed=21)
    ex = _exif_cam("StackCam", "StackModel", date="2024:07:02 12:34:56")
    paths = []
    rng = np.random.default_rng(22)
    for i in range(4):
        fr = np.clip(lin + rng.normal(0, 0.008, lin.shape).astype(np.float32), 0, 1)
        paths.append(_save_frame(os.path.join(tmp, f"o{i}.jpg"), fr, fmt="JPEG", exif=ex))
    _events.clear()
    task_cancel.cancel("stack-batch-1")
    # 先测带 task_id 的取消（预置取消位 → 立即返回 cancelled 且清理）
    c1 = stack_merge.handle_stack_photos({"paths": paths, "task_id": "stack-batch-1"})
    check(c1.get("cancelled") is True and not task_cancel.is_cancelled("stack-batch-1"),
          "stack_photos 支持 task_id 取消并清理取消位")
    task_cancel.cancel("stack-prev-1")
    cp = stack_merge.handle_stack_preview({"paths": paths, "task_id": "stack-prev-1"})
    check(cp.get("cancelled") is True and not task_cancel.is_cancelled("stack-prev-1"),
          "stack_preview 支持 task_id 取消并清理取消位")

    # 正常合成 + 进度事件 + 首帧 EXIF + 16-bit 电平数
    _events.clear()
    r = stack_merge.handle_stack_photos({
        "paths": paths, "mode": "average", "align": True, "task_id": "stack-ok-1",
    })
    check(r.get("ok") is True, f"JPEG 帧堆叠成功: {r.get('error')}")
    if r.get("ok"):
        import tifffile
        arr = tifffile.imread(r["tiff_path"])
        check(arr.dtype == np.uint16 and arr.shape[:2] == (140, 200), "16-bit TIFF uint16 全尺寸")
        check(len(np.unique(arr)) > 1024, f"输出保留超过 10-bit 的 16-bit 电平数（{len(np.unique(arr))}）")
        check(r.get("bit_depth") == 16 and r.get("mode") == "average", "返回 bit_depth=16/mode")
        exif = Image.open(r["path"]).getexif()
        check(str(exif.get(271) or "") == "StackCam" and str(exif.get(272) or "") == "StackModel",
              "JPEG 预览保留首帧 EXIF")
        evs = [d for n, d in _events if n == "stack_progress"]
        phases = {e.get("phase") for e in evs}
        check({"decode", "merge", "write"} <= phases and any(e.get("task_id") == "stack-ok-1" for e in evs),
              f"stack_progress 事件含 decode/merge/write: {sorted(phases)}")
        # 配方内容
        rec = json.load(open(r["recipe_path"], encoding="utf-8"))
        check(rec["count"] == 4 and rec["mode"] == "average" and len(rec["sources"]) == 4,
              "配方 JSON 记录模式/帧数/来源")

    # 预览：不写文件
    before = set(os.listdir(tmp))
    pr = stack_merge.handle_stack_preview({
        "paths": paths, "mode": "median", "align": True, "normalize_exposure": False,
    })
    check(pr.get("ok") is True and str(pr.get("preview", "")).startswith("data:image/jpeg;base64,"),
          f"堆栈预览返回 data URL: {pr.get('error')}")
    check(pr.get("mode") == "median" and pr.get("bit_depth") == 16 and pr.get("width", 0) > 0,
          "预览返回模式/位深/尺寸")
    check(set(os.listdir(tmp)) == before, "预览不写任何文件")
    try:
        pim = Image.open(io.BytesIO(base64.b64decode(pr["preview"].split(",", 1)[1])))
        check(pim.size == (pr["width"], pr["height"]), "预览图尺寸与返回值一致")
    except Exception as e:
        bad(f"预览解码失败 {e}")

    # 中值分块 vs 内存栈：逐像素一致
    tmp_s = tempfile.mkdtemp(prefix="lp_stack_strip_")
    small_lin = _scene_lin(96, 64, seed=31)
    rng = np.random.default_rng(32)
    sp = []
    for i in range(5):
        fr = np.clip(small_lin + rng.normal(0, 0.02, small_lin.shape).astype(np.float32), 0, 1)
        if i == 2:
            fr[20:34, 30:46] = 0.9
        sp.append(_save_frame(os.path.join(tmp_s, f"q{i}.png"), fr))
    old_budget = stack_merge._MEMORY_BUDGET
    try:
        stack_merge._MEMORY_BUDGET = 64 * 1024  # 小于 5 帧总字节数 → 强制水平分块
        rs = stack_merge.handle_stack_photos({"paths": sp, "mode": "median", "align": False})
    finally:
        stack_merge._MEMORY_BUDGET = old_budget
    rm = stack_merge.handle_stack_photos({"paths": sp, "mode": "median", "align": False})
    check(rs.get("ok") and rs.get("median_strip_mode") is True, "强制触发中值水平分块模式")
    check(rm.get("ok") and rm.get("median_strip_mode") is False, "正常内存栈模式")
    if rs.get("ok") and rm.get("ok"):
        import tifffile
        a1 = tifffile.imread(rs["tiff_path"])
        a2 = tifffile.imread(rm["tiff_path"])
        check(a1.shape == a2.shape and np.array_equal(a1, a2),
              "中值水平分块与内存栈结果逐像素一致")


def main():
    test_modes()
    test_align_and_exposure()
    test_output_and_preview_cancel_strip()
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
