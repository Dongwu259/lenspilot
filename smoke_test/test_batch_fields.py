#!/usr/bin/env python3
"""test_batch_fields.py — 批量应用字段分组防护（0.12.0）

验证：
  1. fields 缺省（安全默认）= 只复制 tone，裁剪/污点/mask/auto_tone 不泄漏；
  2. fields=["geometry"] 才会复制 crop/rotate_deg 等几何；
  3. fields=["lens"] 复制 optics；目标照片原有几何/局部参数保持；
  4. 只有被勾选分组里的键进入 sidecar；
  5. 无法识别的分组 / 无字段可应用时返回可读 error。

运行: python smoke_test/test_batch_fields.py
"""
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))

_events = []
svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda n, d: _events.append((n, d))
svc.register_handler = lambda n, h: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402
import photo_editor as pe  # noqa: E402

PASS = 0


def ok(name):
    global PASS
    PASS += 1
    print(f"  [OK] {name}")


def _mk_jpeg(path, size=(320, 200)):
    img = Image.new("RGB", size, (120, 140, 160))
    for x in range(0, size[0], 16):
        img.paste((x % 255, 90, 200), (x, 0, min(size[0], x + 8), size[1]))
    img.save(path, "JPEG", quality=90)


def _sidecar(path, data):
    with open(path + ".edit.json", "w", encoding="utf-8") as f:
        json.dump(data, f)


def _read(path):
    with open(path + ".edit.json", "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    tmp = tempfile.mkdtemp(prefix="batch_fields_")
    p1 = os.path.join(tmp, "src.jpg")
    p2 = os.path.join(tmp, "dst.jpg")
    _mk_jpeg(p1)
    _mk_jpeg(p2, size=(400, 250))
    # 目标原有几何/局部参数（应保持不变）
    _sidecar(p2, {"crop": [10, 10, 300, 180], "rotate_deg": 1.5,
                  "spots": [{"id": "s1", "mode": "heal", "x": 0.2, "y": 0.2, "r": 0.01}],
                  "masks": [{"id": "m1", "type": "radial"}],
                  "auto_tone": {"engine": "distill", "options": {"exposure": 1}}})
    src_edits = {
        "exposure": 0.5, "contrast": 1.1, "saturation": 1.2,
        "crop": [5, 6, 100, 80], "rotate_deg": 3.0, "flip_h": True,
        "spots": [{"id": "s9", "mode": "clone", "x": 0.5, "y": 0.5, "r": 0.02}],
        "redeye": [{"id": "r1", "x": 0.1, "y": 0.1, "r": 0.02}],
        "masks": [{"id": "m9", "type": "linear"}],
        "auto_tone": {"engine": "distill", "options": {"exposure": 9}},
        "optics": {"distortion": 12},
        "calibration": {"r_hue": 10},
        "wb_reference": "/tmp/ref.jpg",
    }

    # 1. 缺省：只复制 tone；目标几何/局部/AI 快照保持原样
    r = pe.handle_batch_apply_edits({"paths": [p2], "edits": src_edits})
    assert r.get("ok") and r["processed"] == 1, r
    assert r.get("fields") == ["tone"], r
    d = _read(p2)
    assert d["exposure"] == 0.5 and d["contrast"] == 1.1, d
    assert d["crop"] == [10, 10, 300, 180], d
    assert d["rotate_deg"] == 1.5, d
    assert d["spots"][0]["x"] == 0.2 and d["masks"][0]["id"] == "m1", d
    assert d["auto_tone"]["options"]["exposure"] == 1, d
    assert "wb_reference" not in d, d
    ok("缺省 fields=tone：只写入调色，目标几何/局部/auto_tone 未被覆盖")

    # 2. 显式 geometry：crop/rotate/flip 被复制
    r = pe.handle_batch_apply_edits({
        "paths": [p2], "edits": src_edits, "fields": ["geometry"]})
    assert r.get("ok") and r["processed"] == 1, r
    d = _read(p2)
    assert d["crop"] == [5, 6, 100, 80] and d["rotate_deg"] == 3.0 and d["flip_h"] is True, d
    assert "exposure" not in d or d["exposure"] == 0.5, d  # 未重新写 tone（保持上一轮值）
    assert d["spots"][0]["x"] == 0.2, d  # spots 仍未泄漏
    ok("fields=['geometry']：复制 crop/rotate/flip，不复制 spots/masks")

    # 3. lens 分组：optics / calibration 被复制
    pe.handle_batch_apply_edits({
        "paths": [p2], "edits": src_edits, "fields": ["lens"]})
    d = _read(p2)
    assert d["optics"]["distortion"] == 12 and d["calibration"]["r_hue"] == 10, d
    ok("fields=['lens']：optics/calibration 正确复制")

    # 4. masks / spots 分组显式复制
    pe.handle_batch_apply_edits({
        "paths": [p2], "edits": src_edits, "fields": ["masks", "spots"]})
    d = _read(p2)
    assert d["masks"][0]["id"] == "m9" and d["spots"][0]["x"] == 0.5 and d["redeye"][0]["id"] == "r1", d
    ok("fields=['masks','spots']：显式勾选才复制局部数据")

    # 5. 无可用字段 / 未知分组 → 可读 error
    r = pe.handle_batch_apply_edits({
        "paths": [p2], "edits": src_edits, "fields": ["does-not-exist"]})
    assert "error" in r, r
    r = pe.handle_batch_apply_edits({
        "paths": [p2], "edits": {"auto_tone": {"engine": "distill"}}, "fields": ["tone"]})
    assert "error" in r, r
    ok("无可用字段/未知分组 → 可读错误，不写 sidecar")

    # 6. 空 edits 旧行为（仅刷新缩略图）仍工作
    r = pe.handle_batch_apply_edits({"paths": [p2], "edits": {}})
    assert r.get("ok") and r["processed"] == 1, r
    ok("空 edits 批量刷新仍正常")

    print(f"\n全部通过 ({PASS} 项)")


if __name__ == "__main__":
    main()
