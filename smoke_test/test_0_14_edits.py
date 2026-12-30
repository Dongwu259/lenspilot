#!/usr/bin/env python3
"""test_0_14_edits.py — 0.14.0 编辑深度 / LR XMP 写回 / 内容感知移除

覆盖：
  whites/blacks 方向与范围；四参数锐化（数量/半径/细节/蒙版/恒等）；
  拆分降噪（明亮度/颜色/回退）；局部蒙版 14 项；
  DEFAULT_EDITS 新键默认不改像素；
  lr_xmp_import 映射往返（新旧锐化/降噪路径、校准、透视、裁剪）；
  export_lr_xmp sidecar 新建/合并/保留元数据与注释/损坏拒绝/清理旧键；
  local_spots remove 模式与无 opencv 回退。
运行：python smoke_test/test_0_14_edits.py
"""
import copy
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ.setdefault("APS_USER_DATA", tempfile.mkdtemp(prefix="lenspilot_014_edits_"))

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import editor_render as er  # noqa: E402
import local_masks  # noqa: E402
import local_spots  # noqa: E402
import lr_xmp_import as lx  # noqa: E402
import xmp_meta  # noqa: E402
from photo_s.denoise import apply_noise_reduction  # noqa: E402
from photo_s.grade import apply_sharpen, apply_whites_blacks  # noqa: E402

PASS = 0


def ok(name, detail=""):
    global PASS
    PASS += 1
    print(f"  [OK] {name} {detail}")


def _arr(img):
    return np.asarray(img.convert("RGB"), dtype=np.float32)


def _tone_img():
    arr = np.zeros((100, 180, 3), np.uint8)
    arr[:] = 110
    arr[:45, :60] = 25          # dark patch
    arr[:45, 120:] = 205        # bright patch
    arr[60:, :] = (60, 120, 180)
    return Image.fromarray(arr, "RGB")


def test_whites_blacks():
    img = _tone_img()
    base = _arr(img)
    w = _arr(apply_whites_blacks(img, 0.7, 0.0))
    assert w[:45, 120:].mean() - base[:45, 120:].mean() > 4.0, "whites+ should brighten bright patch"
    assert abs(w[:45, :60].mean() - base[:45, :60].mean()) < 0.6, "whites+ should spare dark patch"
    wneg = _arr(apply_whites_blacks(img, -0.7, 0.0))
    assert wneg[:45, 120:].mean() < base[:45, 120:].mean() - 4.0, "whites- should darken bright patch"
    b = _arr(apply_whites_blacks(img, 0.0, 0.7))
    assert b[:45, :60].mean() - base[:45, :60].mean() > 4.0, "blacks+ should lift dark patch"
    assert abs(b[:45, 120:].mean() - base[:45, 120:].mean()) < 1.0, "blacks+ should spare bright patch"
    bneg = _arr(apply_whites_blacks(img, 0.0, -0.7))
    assert bneg[:45, :60].mean() < base[:45, :60].mean() - 3.0, "blacks- should crush dark patch"
    same = np.asarray(apply_whites_blacks(img, 0, 0))
    assert np.array_equal(same, np.asarray(img)), "default whites/blacks no-op"
    rgba = img.convert("RGBA")
    out = apply_whites_blacks(rgba, 0.3, 0.2)
    assert out.mode == "RGBA" and np.array_equal(np.asarray(out)[..., 3], np.full((100, 180), 255, np.uint8))
    im2 = img.copy()
    im2.info["k"] = "v"
    assert apply_whites_blacks(im2, 0.2, 0.2).info.get("k") == "v"
    ok("whites/blacks 方向/隔离/恒等/alpha/info")


def test_sharpen():
    cb = np.zeros((96, 96, 3), np.uint8)
    for y in range(96):
        for x in range(96):
            cb[y, x] = 245 if (x // 6 + y // 6) % 2 == 0 else 10
    img = Image.fromarray(cb, "RGB")
    out = apply_sharpen(img, 100, 1.0, 25, 0)
    o = _arr(out)
    assert o[6:90, 6:90].std() > cb[6:90, 6:90].std() + 0.3, "sharpen increases edge contrast"
    assert np.array_equal(np.asarray(apply_sharpen(img, 0)), cb), "amount=0 identity"
    assert np.array_equal(np.asarray(apply_sharpen(img, 50, 1.0, 25, 0)), np.asarray(img)) is False

    # 平坦噪声 + 强边缘：masking=100 应比 masking=0 更少放大平坦区高频
    rng = np.random.default_rng(0)
    flat = np.clip(120 + rng.normal(0, 4, (80, 80)), 0, 255)
    arr = np.repeat(flat[..., None], 3, axis=2).astype(np.uint8)
    arr[:, 40:] = 220
    im_f = Image.fromarray(arr, "RGB")
    out0 = _arr(apply_sharpen(im_f, 120, 1.2, 25, 0))
    out1 = _arr(apply_sharpen(im_f, 120, 1.2, 25, 100))
    d0 = float(np.abs(out0[:, :36] - arr[:, :36].astype(np.float32)).mean())
    d1 = float(np.abs(out1[:, :36] - arr[:, :36].astype(np.float32)).mean())
    assert d1 < d0, f"masking should suppress flat-area sharpening ({d1} < {d0})"

    rgba = img.convert("RGBA")
    out_rgba = apply_sharpen(rgba, 80, 1.0, 50, 30)
    assert out_rgba.mode == "RGBA"
    assert apply_sharpen(img, 80, 2.5, 100, 50).size == img.size
    ok("四参数锐化 数量/蒙版/半径/细节/RGBA")


def test_noise_reduction():
    rng = np.random.default_rng(3)
    base = np.zeros((96, 128, 3), np.float32)
    for y in range(96):
        base[y, :, 0] = 60 + y
        base[y, :, 1] = 90 + y * 0.5
        base[y, :, 2] = 120 + y * 0.3
    noisy = np.clip(base + rng.normal(0, 14, base.shape), 0, 255).astype(np.uint8)
    img = Image.fromarray(noisy, "RGB")
    assert np.array_equal(np.asarray(apply_noise_reduction(img, 0, 0, 50, 0)), noisy), "zero NR no-op"
    out = apply_noise_reduction(img, 55, 35, 50, 10)
    oa = _arr(out)
    # 亮度噪声（相对平滑基线的残差）应下降
    v0 = float(np.abs(noisy.astype(np.float32) - np.round(base)).mean())
    v1 = float(np.abs(oa - np.round(base)).mean())
    assert v1 < v0, f"NR should reduce residual ({v1} < {v0})"
    assert out.size == img.size
    lum_only = _arr(apply_noise_reduction(img, 40, 0, 100, 0))
    col_only = _arr(apply_noise_reduction(img, 0, 60, 50, 0))
    assert float(np.abs(lum_only - noisy).mean()) > 0.5
    assert float(np.abs(col_only - noisy).mean()) > 0.5
    rgba = img.convert("RGBA")
    assert apply_noise_reduction(rgba, 20, 10, 50, 0).mode == "RGBA"
    # L / info 兼容
    im2 = img.copy()
    im2.info["x"] = "y"
    assert apply_noise_reduction(im2, 10, 0, 50, 0).info.get("x") == "y"
    ok("拆分降噪 明亮度/颜色/细节/对比度/alpha/info")


def test_editor_render_integration():
    img = _tone_img()
    base = _arr(er.apply_edits(img, dict(er.DEFAULT_EDITS)))
    assert np.array_equal(base, _arr(img)), "DEFAULT_EDITS (incl. new keys) should be identical"
    out = _arr(er.apply_edits(img, {"whites": 0.5, "blacks": -0.3}))
    assert not np.array_equal(out, _arr(img))
    sh = _arr(er.apply_edits(img, {"sharpen": {"amount": 90, "radius": 1.0, "detail": 30, "masking": 10}}))
    assert not np.array_equal(sh, _arr(img))
    nr = _arr(er.apply_edits(img, {"noise_reduction": {"luminance": 30, "color": 10, "detail": 50, "contrast": 5}}))
    assert not np.array_equal(nr, _arr(img))
    # 新键覆盖旧键（旧 sharpness/denoise 同时存在时优先新对象）
    combined = _arr(er.apply_edits(img, {"sharpness": 0.5, "sharpen": {"amount": 90, "radius": 1.0, "detail": 30, "masking": 10}}))
    assert np.array_equal(combined, sh), "sharpen object takes precedence over legacy sharpness"
    # sidecar 存取新键
    tmp = tempfile.mkdtemp(prefix="lp014_side_")
    p = os.path.join(tmp, "t.jpg")
    img.save(p, "JPEG")
    e = dict(er.DEFAULT_EDITS)
    e.update({"whites": 0.25, "blacks": -0.15,
              "sharpen": {"amount": 70, "radius": 1.3, "detail": 40, "masking": 15},
              "noise_reduction": {"luminance": 25, "color": 10, "detail": 60, "contrast": 5}})
    er.save_edits(p, e)
    loaded = er.load_edits(p)
    assert loaded["whites"] == 0.25 and loaded["sharpen"]["amount"] == 70
    assert loaded["noise_reduction"]["contrast"] == 5
    # 旧 sidecar 无新键仍可读
    old = {"exposure": 0.2, "sharpness": 0.4, "denoise": 5}
    er.save_edits(p, old)
    ol = er.load_edits(p)
    assert ol["sharpness"] == 0.4 and ol["denoise"] == 5 and ol.get("sharpen") is None
    ok("apply_edits 新键/优先级/默认恒等/sidecar 存取/旧数据兼容")


def test_local_masks():
    for k in ("whites", "blacks", "tint"):
        assert k in local_masks.ADJ_DEFAULTS, f"ADJ_DEFAULTS missing {k}"
    assert len(local_masks.ADJ_DEFAULTS) == 14
    arr = np.zeros((100, 100, 3), np.uint8)
    arr[:] = 110
    arr[:, :50] = 25
    arr[:, 75:] = 205
    img = Image.fromarray(arr, "RGB")
    mask = {"id": 1, "type": "linear", "amount": 1.0,
            "params": {"x1": 0.0, "y1": 0.0, "x2": 0.4, "y2": 0.0},
            "adjustments": {"blacks": 0.8}}
    out = _arr(local_masks.apply_masks(img, [mask]))
    assert out[:, :30].mean() > arr[:, :30].mean() + 2.0, "local blacks lifts masked left side"
    assert np.abs(out[:, 70:] - arr[:, 70:]).max() <= 1, "unmasked right side untouched"
    for a in ({"whites": 0.7}, {"tint": 0.8}, {"blacks": -0.7}):
        m = {"id": 1, "type": "linear", "amount": 1.0,
             "params": {"x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 0.0}, "adjustments": a}
        o = _arr(local_masks.apply_masks(img, [m]))
        assert not np.array_equal(o, _arr(img)), f"local {a} should change image"
    ok("局部蒙版 14 项（whites/blacks/tint 生效且仅限蒙版）")


def test_lr_xmp_mapping():
    edits = {
        "exposure": 0.4, "highlights": -0.2, "shadows": 0.15,
        "whites": 0.3, "blacks": -0.2,
        "sharpness": 0.4, "denoise": 4,
        "hsl": {"blue": [0, 0.2, -0.05]},
        "color_grading": {"shadows": [220, 0.15, 0], "highlights": [35, 0.1, 0.02]},
        "curves": {"rgb": [[0, 10], [128, 138], [255, 250]]},
        "lut_file": "C:/x.cube",
    }
    attrs, curves, unsupported = lx.edits_to_crs(edits)
    assert "Whites2012" in attrs and "Blacks2012" in attrs
    assert "lut_file" in unsupported and "whites" not in unsupported
    back, unmatched = lx.import_crs(attrs | {"Name": "T"})
    assert not unmatched, unmatched
    assert abs(back["whites"] - 0.3) < 1e-3 and abs(back["blacks"] + 0.2) < 1e-3
    assert abs(back["sharpness"] - 0.4) < 1e-3, back.get("sharpness")
    assert back["denoise"] == 4, back.get("denoise")

    new_edits = {
        "whites": 0.2, "blacks": -0.1,
        "sharpen": {"amount": 80, "radius": 1.2, "detail": 30, "masking": 20},
        "noise_reduction": {"luminance": 30, "color": 20, "detail": 55, "contrast": 10},
        "calibration": {"shadows_tint": 2, "r_hue": 5, "b_sat": -3},
        "color_wheels": {"shadows": [200, 0.2, -0.05], "highlights": [35, 0.1, 0.02]},
        "perspective": {"vertical": 12, "horizontal": -4, "scale": 1.1, "auto_crop": True},
        "crop": [10, 20, 200, 150], "rotate_deg": 1.5,
        "masks": [{"id": 1}],
    }
    a2, c2, u2 = lx.edits_to_crs(new_edits, image_size=(400, 300))
    assert "SharpenRadius" in a2 and "ColorNoiseReduction" in a2
    assert "RedHue" in a2 and "PerspectiveVertical" in a2 and a2.get("HasCrop") == "True"
    assert "masks" in u2 and "sharpen" not in u2 and "noise_reduction" not in u2
    b2, um2 = lx.import_crs(a2)
    assert b2["sharpen"]["amount"] == 80 and b2["sharpen"]["masking"] == 20
    assert b2["noise_reduction"]["luminance"] == 30 and b2["noise_reduction"]["contrast"] == 10
    assert b2["calibration"]["r_hue"] == 5 and b2["perspective"]["vertical"] == 12
    assert b2["color_grading"]["shadows"][0] == 200
    ok("LR XMP 映射 新旧路径/校准/色轮/透视/裁剪/unsupported")


def test_export_lr_xmp():
    tmp = tempfile.mkdtemp(prefix="lp014_lr_")
    p = os.path.join(tmp, "photo.jpg")
    Image.new("RGB", (400, 300), (120, 100, 80)).save(p, "JPEG")
    side = os.path.join(tmp, "photo.xmp")
    # 预置元数据 + 注释 + 未映射 crs（镜头档案字段）
    with open(side, "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <!-- keep comment -->\n'
            '  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"'
            ' crs:Exposure2012="0.9" crs:LensProfileName="KeepMe">\n'
            '   <dc:title xmlns:dc="http://purl.org/dc/elements/1.1/"><rdf:Alt>'
            '<rdf:li xml:lang="x-default">旧标题</rdf:li></rdf:Alt></dc:title>\n'
            '  </rdf:Description>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n')

    edits = {
        "exposure": 0.35, "whites": 0.25, "blacks": -0.15,
        "sharpen": {"amount": 80, "radius": 1.2, "detail": 30, "masking": 20},
        "noise_reduction": {"luminance": 30, "color": 15, "detail": 50, "contrast": 5},
        "calibration": {"r_hue": 4, "b_sat": -2},
        "perspective": {"vertical": 8, "horizontal": 0, "scale": 1.0, "auto_crop": True},
        "crop": [10, 20, 200, 150],
        "masks": [{"id": 1, "type": "linear"}],
        "lut_file": "x.cube",
    }
    r = lx.handle_export_lr_xmp({"path": p, "edits": edits})
    assert r.get("ok") and os.path.isfile(side), r
    assert r.get("replaced_existing") is True
    assert "crop" not in r.get("unsupported", []), r.get("unsupported")
    assert "calibration" not in r.get("unsupported", []), r.get("unsupported")
    assert "masks" in r.get("unsupported", []) and "lut_file" in r.get("unsupported", [])
    txt = open(side, encoding="utf-8").read()
    assert "keep comment" in txt and "KeepMe" in txt and "旧标题" in txt, "metadata/comment/unmapped crs should survive"
    assert 'crs:Exposure2012="0.35"' in txt and 'Whites2012="25"' in txt
    m = xmp_meta.read_meta(p)
    assert m["title"] == "旧标题"
    # 读回映射
    crs = lx._read_crs_dict(side)
    back, _ = lx.import_crs(crs)
    assert abs(back["exposure"] - 0.35) < 1e-3 and abs(back["whites"] - 0.25) < 1e-3
    assert back["sharpen"]["amount"] == 80 and back["noise_reduction"]["luminance"] == 30
    assert back["calibration"]["r_hue"] == 4
    # 再次写只含 exposure → 之前管理的键应被清掉，不再残留 whites/sharpen
    r2 = lx.handle_export_lr_xmp({"path": p, "edits": {"exposure": 0.1}})
    assert r2.get("ok")
    crs2 = lx._read_crs_dict(side)
    assert crs2.get("Exposure2012") == "0.1"
    assert "Whites2012" not in crs2 and "Sharpness" not in crs2 and "HasCrop" not in crs2
    assert crs2.get("LensProfileName") == "KeepMe", "unmapped crs preserved on rewrite"
    m2 = xmp_meta.read_meta(p)
    assert m2["title"] == "旧标题"

    # 新建 sidecar（无既有文件）
    p2 = os.path.join(tmp, "fresh.jpg")
    Image.new("RGB", (200, 100), (90, 90, 90)).save(p2, "JPEG")
    r3 = lx.handle_export_lr_xmp({"path": p2, "edits": {"whites": 0.5}})
    assert r3.get("ok") and r3.get("created") is True and os.path.isfile(os.path.join(tmp, "fresh.xmp"))

    # 损坏 XMP 拒绝覆盖
    p3 = os.path.join(tmp, "bad.jpg")
    Image.new("RGB", (200, 100), (90, 90, 90)).save(p3, "JPEG")
    bad = os.path.join(tmp, "bad.xmp")
    with open(bad, "w", encoding="utf-8") as f:
        f.write("<x:xmpmeta><broken")
    r4 = lx.handle_export_lr_xmp({"path": p3, "edits": {"exposure": 0.2}})
    assert r4.get("ok") is False and r4.get("error"), r4
    assert open(bad, encoding="utf-8").read() == "<x:xmpmeta><broken", "broken XML must not be overwritten"
    ok("export_lr_xmp 新建/合并/保留/清理旧键/损坏拒绝")


def test_remove_spots():
    rng = np.random.default_rng(7)
    arr = rng.integers(70, 190, (120, 160, 3), dtype=np.uint8)
    arr[50:70, 70:90] = (250, 20, 20)
    img = Image.fromarray(arr, "RGB")

    def red_count(a):
        reg = a[50:70, 70:90].astype(np.int32)
        return int(((reg[..., 0] > 200) & (reg[..., 1] < 60) & (reg[..., 2] < 60)).sum())

    assert red_count(arr) == 400
    out = np.asarray(local_spots.apply_spots(
        img, spots=[{"id": 1, "mode": "remove", "x": 0.5, "y": 0.5, "r": 0.12}]))
    assert red_count(out) == 0, f"remove should erase red block, left {red_count(out)}"
    assert out[50:70, 70:90].std() > 5, "content-aware fill should synthesize texture (not flat color)"
    # heal/clone/redeye 仍工作（legacy 不被误分到 remove）
    heal_out = np.asarray(local_spots.apply_spots(
        img, spots=[{"id": 1, "mode": "heal", "x": 0.5, "y": 0.5, "r": 0.08}]))
    assert np.asarray(img).shape == heal_out.shape
    # 无 opencv 回退（环形中值）不崩且仍去掉红色
    saved = sys.modules.get("cv2")
    sys.modules["cv2"] = None
    try:
        fb = np.asarray(local_spots.apply_spots(
            img, spots=[{"id": 1, "mode": "remove", "x": 0.5, "y": 0.5, "r": 0.12}]))
        assert red_count(fb) == 0, "no-opencv fallback should still fill"
    finally:
        if saved is not None:
            sys.modules["cv2"] = saved
        else:
            sys.modules.pop("cv2", None)
    # 大 ROI 降采样路径（r 大）不崩
    big = Image.new("RGB", (1800, 300), (120, 120, 120))
    ob = local_spots.apply_spots(big, spots=[{"id": 1, "mode": "remove", "x": 0.5, "y": 0.5, "r": 0.3}])
    assert ob.size == big.size
    ok("内容感知 remove（FSR/回退/大 ROI/heal 兼容）")


def main():
    test_whites_blacks()
    test_sharpen()
    test_noise_reduction()
    test_editor_render_integration()
    test_local_masks()
    test_lr_xmp_mapping()
    test_export_lr_xmp()
    test_remove_spots()
    print(f"\n全部通过 ({PASS} 项)")


if __name__ == "__main__":
    main()
