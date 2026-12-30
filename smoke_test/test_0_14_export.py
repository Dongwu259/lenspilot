#!/usr/bin/env python3
"""test_0_14_export.py — 0.14.0 导出链路（预设/重命名/输出锐化/PSD/HEIC/AVIF）

覆盖：
  export_presets 内置 3 个/用户保存/更新/删除/内置不可删/非法格式拒绝；
  batch_export_edited：
    - 默认命名与旧行为不变（<stem>_edit.ext / 冲突 _edit_1）
    - 模板命名 {date}/{camera}/{seq:N}/非法字符净化/保留名/冲突 _1
    - 输出锐化前后像素差异
    - PSD（扁平 8-bit，可被 Pillow 打开）/HEIC/AVIF（pillow_heif）
    - TIFF16 任意编辑走 16-bit float 管线（0.15.0 起不再回退；旧断言已更新）
运行：python smoke_test/test_0_14_export.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lenspilot_014_export_user_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import export_presets as ep  # noqa: E402
import photo_editor as pe  # noqa: E402

PASS = 0


def ok(name, detail=""):
    global PASS
    PASS += 1
    print(f"  [OK] {name} {detail}")


def make_photo(path, size=(480, 320), exif=True):
    rng = np.random.default_rng(5)
    arr = np.zeros((size[1], size[0], 3), np.uint8)
    for y in range(size[1]):
        arr[y, :, 0] = int(y * 255 / size[1])
        arr[y, :, 1] = (np.arange(size[0]) * 255 // size[0]) // 2 + 60
        arr[y, :, 2] = 90 + (y % 40)
    arr[80:160, 120:260] = np.clip(arr[80:160, 120:260].astype(np.int32) + rng.integers(-25, 25, (80, 140, 3)), 0, 255)
    img = Image.fromarray(arr, "RGB")
    kw = {}
    if exif:
        ex = Image.Exif()
        ex[36867] = "2024:05:06 07:08:09"
        ex[271] = "TestMake"
        ex[272] = "TestModel"
        ex[33437] = 2.8
        ex[33434] = 1 / 250
        ex[37386] = 50.0
        kw["exif"] = ex
    img.save(path, "JPEG" if path.lower().endswith((".jpg", ".jpeg")) else "PNG", **kw)


def test_presets():
    lst = ep.handle_list_export_presets({})
    assert lst["ok"] and len(lst["presets"]) == 3, lst
    assert all(p["builtin"] for p in lst["presets"])
    assert {p["id"] for p in lst["presets"]} == {
        "builtin-web-jpeg", "builtin-client-jpeg", "builtin-print-tiff"}
    r = ep.handle_save_export_preset({
        "name": "我的预设", "settings": {
            "format": "PSD", "quality": 80, "max_long_edge": 1500,
            "color_space": "original", "watermark": {"type": "text", "text": "© X", "opacity": 70},
            "rename_template": "{date}_{seq:4}", "start_seq": 5,
            "output_sharpen": {"amount": 0.65, "media": "matte"},
        }})
    assert r.get("ok"), r
    pid = r["preset"]["id"]
    assert pid.startswith("u") and r["preset"]["builtin"] is False
    assert r["preset"]["settings"]["output_sharpen"] == {"amount": 0.65, "media": "matte"}
    lst2 = ep.handle_list_export_presets({})
    assert len(lst2["presets"]) == 4
    # 更新（同 id）
    r2 = ep.handle_save_export_preset({"id": pid, "name": "改名", "settings": {"format": "JPEG", "quality": 70}})
    assert r2.get("ok") and r2["preset"]["id"] == pid and r2["preset"]["name"] == "改名"
    assert len(ep.handle_list_export_presets({})["presets"]) == 4
    # 非法格式
    bad = ep.handle_save_export_preset({"name": "bad", "settings": {"format": "BMP"}})
    assert bad.get("error"), bad
    # 空名称
    assert ep.handle_save_export_preset({"name": "  ", "settings": {"format": "JPEG"}}).get("error")
    # 内置不可删/不可改
    assert ep.handle_delete_export_preset({"id": "builtin-web-jpeg"}).get("error")
    assert ep.handle_save_export_preset({"id": "builtin-web-jpeg", "name": "x", "settings": {}}).get("error")
    # 删除用户预设
    d = ep.handle_delete_export_preset({"id": pid})
    assert d.get("ok") and d.get("deleted") is True
    assert len(ep.handle_list_export_presets({})["presets"]) == 3
    # 损坏的 presets 文件 → 回退内置
    with open(os.path.join(os.environ["APS_USER_DATA"], "export_presets.json"), "w", encoding="utf-8") as f:
        f.write("{not json")
    assert len(ep.handle_list_export_presets({})["presets"]) == 3
    ok("导出预设 内置/保存/更新/删除/拒绝/损坏回退")


def _export(paths, dest, **kw):
    params = {"paths": paths, "dest_dir": dest, "format": "JPEG", "quality": 90,
              "max_long_edge": 0, "color_space": "srgb", "watermark": None}
    params.update(kw)
    return pe.handle_batch_export_edited(params)


def test_formats_and_rename():
    tmp = tempfile.mkdtemp(prefix="lp014_exp_")
    jpg = os.path.join(tmp, "photo.jpg")
    png = os.path.join(tmp, "photo.png")
    make_photo(jpg)
    make_photo(png)

    # 默认命名保持旧行为
    d0 = os.path.join(tmp, "default")
    r = _export([jpg], d0)
    assert r["exported"] == 1 and r["failed"] == 0 and r["errors"] == [], r
    assert os.path.basename(r["files"][0]) == "photo_edit.jpg", r["files"]
    r_again = _export([jpg], d0)
    assert os.path.basename(r_again["files"][0]) == "photo_edit_1.jpg", r_again["files"]
    assert r.get("notes") == []

    # 模板命名 token + 起始序号 + 冲突编号
    d1 = os.path.join(tmp, "rename")
    r1 = _export([jpg], d1, format="JPEG", rename_template="{date}_{camera}_{seq:4}", start_seq=7)
    assert r1["exported"] == 1, r1
    name1 = os.path.basename(r1["files"][0])
    assert name1.startswith("2024-05-06_") and name1.endswith("_0007.jpg"), name1
    assert "TestModel" in name1, name1
    r2 = _export([jpg], d1, format="JPEG", rename_template="{date}_{camera}_{seq:4}", start_seq=7)
    assert os.path.basename(r2["files"][0]) == name1[:-4] + "_1.jpg", r2["files"]
    # 非法字符净化 / 保留名
    d2 = os.path.join(tmp, "sanitize")
    r3 = _export([jpg], d2, format="PNG", rename_template='a<b>:c?|d*/e\\f')
    n3 = os.path.basename(r3["files"][0])
    assert not any(ch in n3 for ch in '<>:"/\\|?*') and n3.endswith(".png"), n3
    r4 = _export([jpg], d2, format="PNG", rename_template="CON")
    assert os.path.basename(r4["files"][0]) == "_CON.png", r4["files"]
    # 未知 token 原样保留
    r5 = _export([jpg], d2, format="PNG", rename_template="x_{unknown}_{original}")
    assert os.path.basename(r5["files"][0]) == "x_{unknown}_photo.png", r5["files"]

    # PSD / HEIC / AVIF 导出并可被 Pillow 重新打开
    for fmt, ext in (("PSD", ".psd"), ("HEIC", ".heic"), ("AVIF", ".avif")):
        d = os.path.join(tmp, "fmt_" + fmt)
        rf = _export([jpg], d, format=fmt, quality=85,
                     rename_template="{original}_{seq:3}", start_seq=2)
        assert rf["exported"] == 1 and not rf["errors"], (fmt, rf)
        fp = rf["files"][0]
        assert fp.endswith(ext) and os.path.getsize(fp) > 500, (fmt, fp)
        im = Image.open(fp)
        im.load()
        assert im.size == (480, 320), (fmt, im.size, im.format)
        if fmt == "PSD":
            assert im.format == "PSD"
            header = open(fp, "rb").read(26)
            assert header[:4] == b"8BPS" and header[22:24] == b"\x00\x08", header[:24]
        elif fmt == "HEIC":
            assert im.format in ("HEIF", "HEIC")
        else:
            assert im.format == "AVIF"

    # 输出锐化：PNG 无损对比（关 vs 开）有差异
    dpng = os.path.join(tmp, "sharp")
    ra = _export([png], os.path.join(dpng, "off"), format="PNG")
    rb = _export([png], os.path.join(dpng, "on"), format="PNG",
                 output_sharpen={"amount": 1.0, "media": "screen"})
    a = np.asarray(Image.open(ra["files"][0]).convert("RGB"), dtype=np.float32)
    b = np.asarray(Image.open(rb["files"][0]).convert("RGB"), dtype=np.float32)
    diff = float(np.abs(a - b).mean())
    assert diff > 0.3, f"output sharpen should change pixels (diff={diff})"
    rc = _export([png], os.path.join(dpng, "matte"), format="PNG",
                 output_sharpen={"amount": 1.0, "media": "matte"})
    c = np.asarray(Image.open(rc["files"][0]).convert("RGB"), dtype=np.float32)
    assert float(np.abs(a - c).mean()) > float(np.abs(a - b).mean()), "matte (1.25x) stronger than screen"

    # TIFF16 任意照片/任意编辑（0.15.0 float 管线；不再回退 8-bit）
    import tifffile
    dt = os.path.join(tmp, "t16")
    rt = _export([jpg], dt, format="TIFF16")
    assert rt["exported"] == 1 and not rt["notes"], rt
    arr16 = tifffile.imread(rt["files"][0])
    assert arr16.dtype == np.uint16 and arr16.shape == (320, 480, 3), (arr16.dtype, arr16.shape)

    # 长边缩放 + 输出锐化后尺寸正确
    dr = os.path.join(tmp, "resize")
    rr = _export([jpg], dr, format="JPEG", max_long_edge=200, output_sharpen={"amount": 0.5, "media": "screen"})
    assert Image.open(rr["files"][0]).size == (200, 133), Image.open(rr["files"][0]).size

    # 不存在的文件 → failed=1 不阻断其他
    rfail = _export([os.path.join(tmp, "missing.jpg"), jpg], os.path.join(tmp, "mixed"))
    assert rfail["exported"] == 1 and rfail["failed"] == 1, rfail
    ok("导出 模板/净化/冲突/PSD/HEIC/AVIF/输出锐化/TIFF16/缩放/错误隔离")


def main():
    test_presets()
    test_formats_and_rename()
    print(f"\n全部通过 ({PASS} 项)")


if __name__ == "__main__":
    main()
