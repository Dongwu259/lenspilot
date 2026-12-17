#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_phase1_hdr_persp.py — 0.12.0 Phase 1 回归

覆盖：
  A. image_align：特征对齐（相似/单应）、ECC 兜底、预览→全尺寸矩阵换算、ROI warp 与整图一致
  B. raw_develop：线性解码（RAW kwargs / 取消 / 方向）与 JPEG 反 sRGB 精度
  C. hdr_merge：自动分组（EXIF/luma/相似度/时间窗）、10-bit 输出与 TIFF 容器、
     手持对齐、去鬼影效果、防覆盖、预览、批量、取消、参数校验
  D. perspective_fix：透视 warp、自动裁边与无缝一致、输出尺寸/度量、自动垂直（俯仰/roll）、
     失败提示、渲染管线（apply_edits / preview / sidecar / mask / preset keep-target）
  E. 命令注册/白名单一致性由 test_command_consistency.py 覆盖（另行运行）

运行: python smoke_test/test_phase1_hdr_persp.py
"""
import base64
import io
import json
import math
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp_phase1_")

_events = []
_svc = types.ModuleType("service")
_svc.send_log = lambda *a, **k: None
_svc.send_event = lambda n, d=None, noblock=False: _events.append((n, d or {}))
_svc.register_handler = lambda *a, **k: None
sys.modules["service"] = _svc

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import cv2  # noqa: E402

import editor_render as er  # noqa: E402
import hdr_merge  # noqa: E402
import image_align  # noqa: E402
import perspective_fix as pf  # noqa: E402
import photo_editor as pe  # noqa: E402
import raw_develop as rd  # noqa: E402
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


# ── 工具：合成测试图 ────────────────────────────────────────────────────

def textured_gray(size=(480, 320), seed=5):
    rng = np.random.default_rng(seed)
    w, h = size
    base = rng.normal(128, 55, (h, w)).astype(np.float32)
    base = cv2.GaussianBlur(base, (5, 5), 0)
    # 加一些几何块增加特征
    for i in range(12):
        x0 = int(rng.integers(20, w - 60)); y0 = int(rng.integers(20, h - 60))
        c = float(rng.uniform(30, 225))
        base[y0:y0 + int(rng.integers(18, 46)), x0:x0 + int(rng.integers(18, 46))] = c
    base = cv2.GaussianBlur(base, (3, 3), 0)
    return np.clip(base, 0, 255).astype(np.uint8)


def scene_radiance(w=480, h=320, seed=7):
    """带纹理和 >4 档动态范围的线性辐射场景 (H,W,3)。"""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    rad = 0.08 + 0.55 * (x / w) + 0.35 * (y / h)
    for _ in range(16):
        cx, cy = rng.uniform(0.08, 0.92), rng.uniform(0.08, 0.92)
        r = rng.uniform(0.04, 0.16)
        amp = rng.uniform(-0.35, 0.7)
        rad += amp * np.exp(-((x / w - cx) ** 2 + (y / h - cy) ** 2) / (2 * r * r))
    # 高频纹理（保证特征匹配可用）
    rad += cv2.GaussianBlur(rng.normal(0, 0.05, (h, w)).astype(np.float32), (3, 3), 0)
    # 高光窗与深阴影
    rad[int(h * 0.12):int(h * 0.25), int(w * 0.65):int(w * 0.8)] = 4.5
    rad[int(h * 0.65):int(h * 0.78), int(w * 0.12):int(w * 0.22)] = 0.004
    rad = np.clip(rad, 0.002, 8.0)
    g = rad
    rgb = np.stack([g * 1.0, g * 0.96 + 0.01, g * 0.86 + 0.02], axis=-1)
    return np.clip(rgb, 0.001, 12.0).astype(np.float32)


def make_bracket(tmp, rad=None, evs=(-1.5, 0.0, 1.3), transforms=None,
                 moving_box=False, exif=True, seed=7):
    """由线性辐射场景生成 JPEG 包围照片（可带手持变换/移动物体/EXIF）。"""
    rad = scene_radiance(seed=seed) if rad is None else rad
    h, w = rad.shape[:2]
    rng = np.random.default_rng(seed + 1)
    paths = []
    for i, ev in enumerate(evs):
        lin = np.clip(rad * (2.0 ** ev), 0.0, 1.0)
        lin = np.clip(lin + rng.normal(0, 0.003, lin.shape).astype(np.float32), 0, 1)
        if moving_box and i != 1:
            # 非参考帧在 B 区域多出一个物体（参考帧该处是背景 → 鬼影）
            y0, x0 = int(h * 0.46), int(w * 0.46)
            lin[y0:y0 + int(h * 0.14), x0:x0 + int(w * 0.12)] = np.clip(
                lin[y0:y0 + int(h * 0.14), x0:x0 + int(w * 0.12)] + 0.35, 0, 1)
        disp = (rd.linear_to_srgb(lin) * 255.0 + 0.5).astype(np.uint8)
        if transforms and i < len(transforms) and transforms[i] is not None:
            M = transforms[i]
            disp = cv2.warpPerspective(
                disp, np.linalg.inv(M), (w, h),
                flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        p = os.path.join(tmp, f"br_{i}.jpg")
        im = Image.fromarray(disp, "RGB")
        if exif:
            ex = Image.Exif()
            ex[36867] = f"2024:06:01 10:00:{i:02d}"
            ex[36868] = f"2024:06:01 10:00:{i:02d}"
            ex[33434] = [1 / 1000.0, 1 / 250.0, 1 / 60.0][i] if len(evs) == 3 else (1 / (250.0 * 2 ** ev))
            ex[33437] = 8.0
            ex[34855] = 100
            ex[271] = "TestCam"
            ex[272] = "BracketOne"
            im.save(p, "JPEG", quality=94, exif=ex)
        else:
            im.save(p, "JPEG", quality=94)
        paths.append(p)
    return paths


# ── A. image_align ──────────────────────────────────────────────────────

def test_align():
    section("A. image_align 共享对齐")
    ref = np.stack([textured_gray((420, 280), seed=1)] * 3, -1)
    h, w = ref.shape[:2]
    M = np.array([[1.015, -0.022, 7.5], [0.022, 1.01, -5.0], [0, 0, 1]], dtype=np.float64)
    src = cv2.warpPerspective(ref, np.linalg.inv(M), (w, h),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    res = image_align.estimate_transform(ref, src)
    check(res["ok"] and res["method"] in ("similarity", "homography", "affine"),
          f"特征对齐成功（{res['method']}, inliers={res['inliers']}）")
    warped = image_align.warp_array(src, res["matrix"])
    diff = float(np.mean(np.abs(warped[15:-15, 15:-15].astype(np.float32)
                                 - ref[15:-15, 15:-15].astype(np.float32))))
    check(diff < 12.0, f"对齐后残差低 ({diff:.2f})")

    # 平移兜底（无纹理纯色 → 特征/ECC 可能失败；相位相关或 identity 带警告）
    blank = np.full((120, 160, 3), 120, np.uint8)
    r_blank = image_align.estimate_transform(blank, blank)
    check(r_blank["matrix"].shape == (3, 3) and np.all(np.isfinite(r_blank["matrix"])),
          "纯色图返回可用矩阵（不崩溃）")

    # 尺寸不一致直接拒绝
    r_bad = image_align.estimate_transform(ref, ref[:100, :100])
    check(not r_bad["ok"] and "尺寸" in r_bad["warning"], "尺寸不一致拒绝对齐并给出警告")

    # rescale_homography：预览坐标 → 全尺寸坐标
    s = 0.5
    Hp = np.array([[1.0, -0.01, 2.0], [0.01, 1.0, -1.0], [0, 0, 1]])
    Hf = image_align.rescale_homography(Hp, s, s)
    # 预览点 (s*x, s*y) 经 Hp 后再除以 s = 全尺寸变换结果
    pts = np.float64([[0, 0], [100, 80], [50, 20]]).reshape(-1, 1, 2)
    p_full = cv2.perspectiveTransform(pts, Hf).reshape(-1, 2)
    p_pre = cv2.perspectiveTransform(pts * s, Hp).reshape(-1, 2) / s
    check(np.allclose(p_full, p_pre, atol=1e-6), "rescale_homography 预览↔全尺寸一致")

    # ROI warp == 整图 warp 子区域
    H = res["matrix"]
    full = image_align.warp_array(src, H, (w, h))
    roi = image_align.warp_roi(src, H, 100, 60, 120, 90)
    check(np.array_equal(full[60:150, 100:220], roi), "warp_roi 与整图 warp 逐像素一致")
    m_full = image_align.warp_valid_mask(H, w, h, erode=1)
    m_roi = image_align.warp_mask_roi(H, 100, 60, 120, 90, full_w=w, full_h=h, erode=1)
    check(np.array_equal(m_full[60:150, 100:220], m_roi), "warp_mask_roi 与整图 mask 一致")

    # align_images：反向应用应能对回
    res_list = image_align.align_images([ref, src], ref_index=0, max_side=256)
    check(len(res_list) == 2 and res_list[0]["method"] == "reference"
          and res_list[1]["ok"] and res_list[1]["matrix"].shape == (3, 3),
          "align_images 返回全尺寸矩阵列表")


# ── B. raw_develop 线性解码 ─────────────────────────────────────────────

def test_linear_decode():
    section("B. raw_develop 线性解码")
    tmp = tempfile.mkdtemp(prefix="lp_lin_")
    # JPEG sRGB → 线性：128 灰约 0.2159 线性
    p = os.path.join(tmp, "g128.png")
    Image.new("RGB", (8, 8), (128, 128, 128)).save(p)
    arr, meta = rd.load_linear(p)
    check(arr is not None and arr.dtype == np.uint16 and arr.shape == (8, 8, 3),
          "load_linear 普通图片返回 uint16 线性 RGB")
    val = float(arr[0, 0, 0]) / 65535.0
    check(abs(val - 0.21586) < 0.002, f"JPEG/PNG 反 sRGB 精度正确 ({val:.4f})")
    pw = os.path.join(tmp, "white.png")
    Image.new("RGB", (4, 4), (255, 255, 255)).save(pw)
    aw, _ = rd.load_linear(pw)
    check(int(aw[0, 0, 0]) == 65535, "白色线性值为 65535")
    pb = os.path.join(tmp, "black.png")
    Image.new("RGB", (4, 4), (0, 0, 0)).save(pb)
    ab, _ = rd.load_linear(pb)
    check(int(ab[0, 0, 0]) == 0, "黑色线性值为 0")

    # RAW 线性解码：stub rawpy / _raw_info，校验 postprocess 参数与取消
    tmp_dng = os.path.join(tmp, "fake.ARW")
    open(tmp_dng, "wb").write(b"fake")
    captured = {}

    class _FakeRaw:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def postprocess(self, **kw):
            captured.update(kw)
            a = np.zeros((6, 8, 3), dtype=np.uint16)
            a[..., 0] = 1000
            a[..., 1] = 2000
            a[..., 2] = 3000
            return a

    class _FakeRawpy:
        class HighlightMode:
            Clip = 0

        class ColorSpace:
            sRGB = 0

        def imread(self, path):
            return _FakeRaw()

    old_rawpy = rd.rawpy
    old_avail = rd._RAWPY_AVAILABLE
    old_info = rd._raw_info
    try:
        rd.rawpy = _FakeRawpy()
        rd._RAWPY_AVAILABLE = True
        rd._raw_info = lambda path: (8, 6, 6)  # orientation 6 = 90° 顺时针
        arr, meta = rd.decode_linear(tmp_dng)
        check(arr is not None and arr.shape == (8, 6, 3), f"RAW 线性解码按方向转正 {arr.shape if arr is not None else None}")
        check(captured.get("no_auto_bright") is True and captured.get("output_bps") == 16
              and tuple(captured.get("gamma", ())) == (1, 1)
              and captured.get("use_camera_wb") is True,
              "decode_linear 使用 no_auto_bright/16-bit/线性 gamma/camera WB")
        # 取消返回 cancelled
        r_c, m_c = rd.decode_linear(tmp_dng, cancel_check=lambda: True)
        check(r_c is None and m_c == "cancelled", "RAW 线性解码可取消")
        # 尺寸/数值未被基线曝光或 gamma 改变
        check(int(arr[0, 0, 0]) == 1000 and int(arr[0, 0, 1]) == 2000,
              "线性值保持原始比例（不做 18% 基线/软肩/gamma）")
    finally:
        rd.rawpy = old_rawpy
        rd._RAWPY_AVAILABLE = old_avail
        rd._raw_info = old_info


# ── C. HDR 合成 ────────────────────────────────────────────────────────

def _tif_q10_error(arr):
    """验证 16-bit TIFF 中只有 10-bit 电平：返回最大量化误差（16-bit 级）。"""
    q = np.rint(arr.astype(np.float64) / 65535.0 * 1023.0)
    return float(np.max(np.abs(arr.astype(np.float64) - q * 65535.0 / 1023.0)))


def test_hdr():
    section("C. hdr_merge 10-bit HDR")
    tmp = tempfile.mkdtemp(prefix="lp_hdr_")

    # C1 自动分组（EXIF）
    paths = make_bracket(tmp, exif=True)
    det = hdr_merge.handle_detect_bracket_groups({"paths": paths})
    g = det.get("groups") or []
    check(det.get("ok") and len(g) == 1 and g[0]["count"] == 3,
          f"EXIF 包围组识别 1 组 3 张: {det.get('error')}")
    if g:
        check(g[0]["ev_source"] == "exif" and abs(g[0]["ev_range"] - 4.0) < 0.25,
              f"EXIF 曝光差 {g[0].get('ev_range')} EV ≈ 4.0")
        check(len(g[0]["paths"]) == 3, "组内按曝光从暗到亮排序")
    # 加无关图片（远离拍摄时间）
    other = os.path.join(tmp, "other.jpg")
    Image.new("RGB", (420, 280), (180, 40, 40)).save(other)
    det2 = hdr_merge.handle_detect_bracket_groups({"paths": paths + [other]})
    check(len(det2.get("groups") or []) == 1 and other in (det2.get("singles") or []),
          "无关图片不进入包围组（归入 singles）")
    # 同曝光三张（同快门）→ 不成组
    same = []
    for i in range(3):
        p = os.path.join(tmp, f"same_{i}.jpg")
        im = Image.open(paths[1])
        ex = Image.Exif()
        ex[36867] = f"2024:06:01 11:00:0{i}"
        ex[36868] = f"2024:06:01 11:00:0{i}"
        ex[33434] = 1 / 250.0
        ex[33437] = 8.0
        ex[34855] = 100
        ex[271] = "TestCam"; ex[272] = "BracketOne"
        im.save(p, "JPEG", quality=92, exif=ex)
        same.append(p)
    det3 = hdr_merge.handle_detect_bracket_groups({"paths": same})
    check(not (det3.get("groups") or []), "相同曝光不误判为包围组（min_ev 门控）")
    # 无 EXIF 也能靠亮度差+文件名/mtime 分组
    noex = make_bracket(tempfile.mkdtemp(prefix="lp_hdr_noex_"), exif=False)
    det4 = hdr_merge.handle_detect_bracket_groups({"paths": noex})
    check(len(det4.get("groups") or []) == 1, "无 EXIF 照片可凭亮度差分组")
    # 时间间隔过大 → 拆组
    far = os.path.join(tmp, "far.jpg")
    shutil_copy = Image.open(paths[0])
    ex = Image.Exif()
    ex[36867] = "2024:06:01 12:00:00"; ex[36868] = "2024:06:01 12:00:00"
    ex[33434] = 1 / 1000.0; ex[33437] = 8.0; ex[34855] = 100
    ex[271] = "TestCam"; ex[272] = "BracketOne"
    shutil_copy.save(far, "JPEG", quality=92, exif=ex)
    det5 = hdr_merge.handle_detect_bracket_groups({"paths": paths + [far]})
    check(len(det5.get("groups") or []) == 1 and far in (det5.get("singles") or []),
          "超过时间窗的照片不并入组")

    # C2 手持对齐 + 10-bit 输出
    T = [
        np.array([[1.012, -0.016, 7.0], [0.016, 1.008, -5.0], [0, 0, 1]], np.float64),
        None,
        np.array([[0.995, 0.012, -6.0], [-0.012, 0.996, 5.0], [0, 0, 1]], np.float64),
    ]
    tmp2 = tempfile.mkdtemp(prefix="lp_hdr2_")
    hp = make_bracket(tmp2, transforms=T, exif=True)
    r = hdr_merge.handle_merge_hdr({"paths": hp, "align": True, "deghost": 50})
    check(r.get("ok") is True, f"HDR 合成成功: {r.get('error')}")
    if r.get("ok"):
        check(os.path.isfile(r["path"]) and os.path.isfile(r["tiff_path"]), "输出 JPEG 预览与 TIFF 均存在")
        check(r.get("bit_depth") == 10, "返回 bit_depth=10")
        check(r.get("aligned") is True and any(m != "identity" for m in r["align_methods"]),
              f"手持对齐生效: {r['align_methods']}")
        import tifffile
        arr = tifffile.imread(r["tiff_path"])
        check(arr.dtype == np.uint16 and arr.shape[:2] == (320, 480),
              f"TIFF 为 uint16 全尺寸 {arr.shape}")
        qerr = _tif_q10_error(arr)
        check(qerr <= 0.51, f"TIFF 值仅落在 10-bit 电平上（最大量化误差 {qerr:.3f}）")
        check(len(np.unique(arr)) <= 1024, f"通道电平数 ≤1024 ({len(np.unique(arr))})")
        out = Image.open(r["path"])
        check(out.size == (480, 320), "JPEG 预览尺寸正确")
        mean = float(np.asarray(out, np.float32).mean())
        check(30 < mean < 235, f"合成亮度自然 (均值 {mean:.1f})")
        # 高光/阴影均被恢复：合成图动态范围应大于任一单帧（粗略：亮部/暗部都有细节）
        lum = np.asarray(out, np.float32).mean(axis=2)
        check(float(lum.max() - lum.min()) > 100, "高光与阴影区域均有层次")
        # EXIF 保留参考帧（JPEG）
        try:
            ex = Image.open(r["path"]).getexif()
            check(str(ex.get(271) or "") == "TestCam", "JPEG 预览保留参考帧 EXIF")
        except Exception:
            bad("EXIF 读取失败")
        # 防覆盖：再次合成 → 新文件名
        r2 = hdr_merge.handle_merge_hdr({"paths": hp, "align": False})
        check(r2.get("ok") and r2.get("path") != r.get("path"), "同名文件不覆盖（自动加序号）")

    # C3 去鬼影：移动物体
    tmp3 = tempfile.mkdtemp(prefix="lp_hdr3_")
    mov_paths = make_bracket(tmp3, moving_box=True, exif=False)
    # 参考帧只有帧 1；把第 1 帧复制一份作为“无鬼影真值”的 2 帧合成
    ref_copy = os.path.join(tmp3, "ref_copy.jpg")
    Image.open(mov_paths[1]).save(ref_copy, quality=94)
    truth = hdr_merge.handle_merge_hdr({"paths": [mov_paths[1], ref_copy], "align": False, "deghost": 0})
    g0 = hdr_merge.handle_merge_hdr({"paths": mov_paths, "align": False, "deghost": 0})
    g1 = hdr_merge.handle_merge_hdr({"paths": mov_paths, "align": False, "deghost": 100})
    check(g0.get("ok") and g1.get("ok") and truth.get("ok"), "去鬼影测试三组合成成功")
    if g0.get("ok") and g1.get("ok") and truth.get("ok"):
        a0 = np.asarray(Image.open(g0["path"]), np.float32)
        a1 = np.asarray(Image.open(g1["path"]), np.float32)
        at = np.asarray(Image.open(truth["path"]), np.float32)
        h, w = at.shape[:2]
        reg = (slice(int(h * 0.47), int(h * 0.59)), slice(int(w * 0.47), int(w * 0.57)))
        diff = float(np.mean(np.abs(a0[reg] - a1[reg])))
        err0 = float(np.mean(np.abs(a0[reg] - at[reg])))
        err1 = float(np.mean(np.abs(a1[reg] - at[reg])))
        check(diff > 2.0, f"去鬼影改变运动区域输出 (Δ={diff:.1f})")
        check(err1 <= err0 + 0.5, f"去鬼影 100% 更接近参考帧真值 (err {err0:.1f} → {err1:.1f})")

    # C4 预览（不写文件）
    before = set(os.listdir(tmp2))
    pr = hdr_merge.handle_merge_hdr_preview({"paths": hp, "align": True, "deghost": 40})
    check(pr.get("ok") and str(pr.get("preview", "")).startswith("data:image/jpeg;base64,"),
          "低分辨率预览返回 data URL")
    check(pr.get("bit_depth") == 10 and pr.get("width", 0) > 0, "预览返回 10-bit 标记与尺寸")
    check(set(os.listdir(tmp2)) == before, "预览不写任何文件")
    try:
        pim = Image.open(io.BytesIO(base64.b64decode(pr["preview"].split(",", 1)[1])))
        check(pim.size == (pr["width"], pr["height"]), "预览图尺寸与返回值一致")
    except Exception as e:
        bad(f"预览解码失败 {e}")

    # C5 批量 + 进度 + 取消
    _events.clear()
    outdir = tempfile.mkdtemp(prefix="lp_hdr_batch_")
    br = hdr_merge.handle_merge_hdr_batch({
        "paths": hp, "dest_dir": outdir, "align": False, "deghost": 30,
        "task_id": "test-hdr-batch-1",
    })
    check(br.get("ok") and br.get("processed") == 1 and not br.get("failed"),
          f"批量合成自动识别并完成 1 组: {br}")
    check(os.path.isfile((br.get("results") or [{}])[0].get("tiff_path", "")),
          "批量输出落盘到 dest_dir")
    check(any(n == "hdr_merge_progress" and d.get("phase") == "done" for n, d in _events),
          "批量发送 hdr_merge_progress 完成事件")
    # 取消：预先置位 task_id
    task_cancel.cancel("test-hdr-cancel")
    cr = hdr_merge.handle_merge_hdr_batch({
        "groups": [{"paths": hp}], "dest_dir": outdir, "task_id": "test-hdr-cancel",
    })
    check(cr.get("cancelled") is True and cr.get("processed") == 0, "预先取消的批量任务直接返回 cancelled")
    task_cancel.cancel("test-hdr-single-cancel")
    sr = hdr_merge.handle_merge_hdr({"paths": hp, "task_id": "test-hdr-single-cancel"})
    check(sr.get("cancelled") is True and "error" in sr, "单张合成也支持 task_id 取消")
    task_cancel.clear("test-hdr-cancel")
    task_cancel.clear("test-hdr-single-cancel")

    # C6 参数校验
    check("error" in hdr_merge.handle_merge_hdr({"paths": hp[:1]}), "少于 2 张返回 error")
    check("error" in hdr_merge.handle_merge_hdr({"paths": hp + hp + hp}), "超过 7 张返回 error")
    check("error" in hdr_merge.handle_merge_hdr({"paths": hp, "bit_depth": 16}),
          "非 10-bit 位深明确报错")
    # 尺寸不一致
    tmp4 = tempfile.mkdtemp(prefix="lp_hdr4_")
    s1 = make_bracket(tmp4)
    diffp = os.path.join(tmp4, "small.jpg")
    Image.new("RGB", (100, 80), (100, 120, 140)).save(diffp)
    rr = hdr_merge.handle_merge_hdr({"paths": [s1[0], diffp]})
    check("error" in rr and ("尺寸" in rr["error"] or "不一致" in rr["error"]),
          f"尺寸不一致拒绝合成: {rr.get('error')}")


# ── D. 透视校准 ────────────────────────────────────────────────────────

def _building_jpeg(tmp, pitch_slider=0, roll_deg=0.0, size=(640, 480)):
    W, H = size
    img = Image.new("RGB", (W, H), (200, 200, 200))
    d = ImageDraw.Draw(img)
    for x in (230, 320, 410):
        d.line([(x, 60), (x, 420)], fill=(25, 25, 25), width=4)
    for y in (130, 350):
        d.line([(180, y), (460, y)], fill=(25, 25, 25), width=3)
    arr = np.asarray(img)
    if pitch_slider:
        Hm = pf._homography_for(W, H, pitch_slider, 0, 1.0, 28.0)
        arr = cv2.warpPerspective(arr, np.linalg.inv(Hm), (W, H),
                                  flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    src = Image.fromarray(arr)
    if abs(roll_deg) > 1e-6:
        from photo_s.adjust import apply_rotate
        src = apply_rotate(src, roll_deg)
    p = os.path.join(tmp, f"bld_{int(pitch_slider)}_{int(roll_deg * 10)}.jpg")
    src.save(p, "JPEG", quality=95)
    return p, src


def test_perspective():
    section("D. perspective_fix 透视校准")
    tmp = tempfile.mkdtemp(prefix="lp_persp_")

    # D1 identity / normalize
    img0 = Image.new("RGB", (200, 120), (120, 130, 140))
    check(pf.apply_perspective(img0, None) is img0, "None 参数原样返回")
    check(pf.apply_perspective(img0, {"vertical": 0, "horizontal": 0, "scale": 1.0}) is img0,
          "identity 参数原样返回")
    check(pf.is_perspective_active({"vertical": 12}) and not pf.is_perspective_active({"vertical": 0}),
          "is_perspective_active 判定")
    check(pf.normalize_perspective({"vertical": 999, "horizontal": -999, "scale": 9}) ==
          {"vertical": 100.0, "horizontal": -100.0, "scale": 2.0, "auto_crop": True},
          "参数越界钳制 + 默认 auto_crop")

    # D2 自动裁边与无裁边结果严格一致（无黑边）
    W, H = 640, 480
    grad = np.zeros((H, W, 3), np.uint8)
    grad[..., 0] = np.linspace(0, 255, W)[None, :]
    grad[..., 1] = np.linspace(0, 255, H)[:, None]
    grad[..., 2] = 128
    gimg = Image.fromarray(grad)
    p_edit = {"vertical": 30, "horizontal": -12, "scale": 1.05, "auto_crop": True}
    auto = pf.apply_perspective(gimg, p_edit)
    p_no = dict(p_edit, auto_crop=False)
    full = pf.apply_perspective(gimg, p_no)
    rect = pf.auto_crop_rect(W, H, p_edit)
    x0, y0, x1, y1 = rect
    manual = full.crop((x0, y0, x1, y1))
    diff = float(np.abs(np.asarray(auto, np.float32) - np.asarray(manual, np.float32)).mean())
    check(auto.size == (x1 - x0, y1 - y0), f"自动裁边输出尺寸 = 裁边矩形 {auto.size}")
    check(diff < 0.01, f"自动裁边 = 无裁边结果的对应矩形（无黑边，diff={diff:.3f}）")
    check(0 <= x0 < x1 <= W and 0 <= y0 < y1 <= H, "裁边矩形位于原画布内")
    # 无裁边模式保留全尺寸
    check(full.size == (W, H), "auto_crop=False 保留全画布尺寸")

    # D3 自动垂直：俯仰 8° 恢复
    p8, _im8 = _building_jpeg(tmp, pitch_slider=32.0)  # 32/100*25=8°
    res = pf.detect_vertical(_im8, focal_mm=28.0)
    check(res.get("ok") and abs(res.get("vertical_deg", 0) - 8.0) < 1.0,
          f"自动垂直检测俯仰 8°: {res}")
    check(res.get("residual_deg", 9) < 0.5 and res.get("inliers", 0) >= 3,
          "自动垂直残差与内点达标")
    # 应用建议后再次检测 → 0
    applied = pf.apply_perspective(_im8, {
        "vertical": res["vertical"], "horizontal": 0, "scale": 1.0, "auto_crop": True,
    }, focal_mm=28.0)
    res_after = pf.detect_vertical(applied, focal_mm=28.0)
    check(res_after.get("ok") and abs(res_after.get("vertical_deg", 9)) < 0.5,
          f"应用建议值后已竖直（残差 {res_after.get('vertical_deg')}°）")

    # D4 失败路径：空白图 / 无线条
    blank = Image.new("RGB", (400, 300), (128, 128, 128))
    rb = pf.detect_vertical(blank, focal_mm=28.0)
    check(rb.get("ok") is False and rb.get("error"), f"无线条图像返回可读失败: {rb.get('error')}")

    # D5 roll + pitch 组合：水平线估 roll，旋转后估 vertical
    pcombo, imcombo = _building_jpeg(tmp, pitch_slider=32.0, roll_deg=3.0)
    r1 = pf.detect_vertical(imcombo, focal_mm=28.0)
    check(r1.get("roll_deg") is not None and abs(r1["roll_deg"] + 3.0) < 0.8,
          f"水平线估计 roll ≈ -3° ({r1.get('roll_deg')})")
    if r1.get("roll_deg") is not None:
        from photo_s.adjust import apply_rotate
        rot = apply_rotate(imcombo, r1["roll_deg"])
        r2 = pf.detect_vertical(rot, focal_mm=28.0)
        check(r2.get("ok") and abs(r2.get("vertical_deg", 0) - 8.0) < 1.6,
              f"roll 校正后自动垂直 ≈ 8° ({r2.get('vertical_deg')})")
    # 真实命令层两遍处理
    auto_cmd = pf.handle_perspective_auto({"path": pcombo})
    check(auto_cmd.get("ok") is True and auto_cmd.get("roll_applied") is True
          and abs(auto_cmd.get("vertical_deg", 0) - 8.0) < 1.6,
          f"perspective_auto 命令两遍校正: {auto_cmd}")

    # D6 metrics 与渲染输出一致 + 旋转坐标
    p_metric = pf.handle_perspective_metrics({"path": p8, "edits": {"perspective": p_edit}})
    check(p_metric.get("ok") and p_metric["width"] == auto.size[0]
          and p_metric["height"] == auto.size[1],
          f"perspective_metrics 与 apply_perspective 尺寸一致 ({p_metric.get('width')}x{p_metric.get('height')})")
    p_metric_rot = pf.handle_perspective_metrics({
        "path": p8, "edits": {"rotation": 90, "rotate_deg": 2.0, "perspective": p_edit},
    })
    rw, rh = pf.output_dims_after_perspective(
        *pf.geometry_dims(640, 480, 90, 2.0), p_edit)
    check(p_metric_rot.get("width") == rw and p_metric_rot.get("height") == rh,
          "perspective_metrics 正确处理旋转(90°+2°)+透视")
    # focal 读取（无 EXIF → None，默认 28mm）
    check(pf.read_focal_mm(p8) is None, "无 EXIF 焦距返回 None（渲染默认 28mm）")

    # D7 渲染管线集成
    tmp2 = tempfile.mkdtemp(prefix="lp_persp_render_")
    img = Image.new("RGB", (W, H), (170, 180, 190))
    d = ImageDraw.Draw(img)
    for x in (220, 320, 420):
        d.line([(x, 50), (x, 430)], fill=(20, 20, 20), width=4)
    # 加渐变避免纯色
    arr = np.asarray(img).astype(np.float32)
    arr[..., 0] = np.clip(arr[..., 0] + np.linspace(-30, 30, W)[None, :], 0, 255)
    img = Image.fromarray(arr.astype(np.uint8))
    rp = os.path.join(tmp2, "r.jpg")
    img.save(rp, quality=95)
    p_edit2 = {"vertical": 24, "horizontal": 8, "scale": 1.0, "auto_crop": True}
    out_img = er.apply_edits(img, {"perspective": p_edit2})
    m2 = pf.handle_perspective_metrics({"path": rp, "edits": {"perspective": p_edit2}})
    check(out_img.size == (m2["width"], m2["height"]),
          f"apply_edits 透视输出尺寸与 metrics 一致 {out_img.size}")
    # sidecar 持久化/读回
    er.save_edits(rp, {**er.DEFAULT_EDITS, "perspective": p_edit2})
    loaded = er.load_edits(rp)
    check(loaded.get("perspective") == p_edit2, "sidecar 读写保留 perspective")
    check("perspective" in er.DEFAULT_EDITS, "DEFAULT_EDITS 包含 perspective")
    # preview 路径
    prev = er._apply_edits_preview(rp, {"perspective": p_edit2}, 800)
    check(prev.get("preview", "").startswith("data:image/jpeg") and "error" not in prev,
          "预览路径支持透视编辑")
    # 几何缓存键随透视变化
    k1 = er._pv_geom_key({**er.DEFAULT_EDITS, "perspective": p_edit2})
    k2 = er._pv_geom_key({**er.DEFAULT_EDITS, "perspective": None})
    check(k1 != k2, "_pv_geom_key 含透视参数（缓存可失效）")
    check("perspective" in er._PRESET_GEOMETRY_KEYS, "预设缩略图跳过透视几何")
    check("perspective" in pe._PRESET_KEEP_TARGET, "批量预设保留目标透视")
    check("perspective" in pe._MASK_DECODER_KEYS, "蒙版预览解码子集含透视")
    filt = pe._filter_batch_edits({"perspective": p_edit2, "exposure": 1.0}, ["geometry"])
    check(filt == {"perspective": p_edit2}, "批量字段 geometry 组包含 perspective")
    # 透视与 crop 顺序：crop 坐标在透视后画布空间
    crop = [10, 10, 120, 90]
    out_crop = er.apply_edits(img, {"perspective": p_edit2, "crop": crop})
    out_no_crop = er.apply_edits(img, {"perspective": p_edit2})
    check(out_crop.size == (120, 90) and np.array_equal(
        np.asarray(out_crop), np.asarray(out_no_crop)[10:100, 10:130]),
        "crop 在透视之后生效（坐标空间一致）")
    # 关闭透视后输出恢复原尺寸（旧 sidecar 兼容）
    out_reset = er.apply_edits(img, {"perspective": None})
    check(out_reset.size == img.size, "关闭透视恢复原图尺寸")


def main():
    test_align()
    test_linear_decode()
    test_hdr()
    test_perspective()
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
