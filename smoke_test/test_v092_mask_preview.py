# -*- coding: utf-8 -*-
"""0.9.2 冒烟：mask_preview 与可见预览同坐标（裁剪/旋转/镜头 + 混合组件）。

旧实现只解码原图、不跑几何/镜头，crop/旋转后红色范围叠加会错位；
这里直接调命令处理器验证输出尺寸与裁剪/旋转一致。

运行（仓库根）: python smoke_test/test_v092_mask_preview.py
"""
import base64
import io
import os
import sys
import tempfile

import numpy as np
from PIL import Image

os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lenspilot_v092_mps_")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "electron_app", "python_backend"))

import photo_editor  # noqa: E402


def _decode(url):
    head, b64 = url.split(",", 1)
    assert head.startswith("data:image/"), head[:40]
    return Image.open(io.BytesIO(base64.b64decode(b64)))


LINEAR = {"id": 1, "type": "linear", "invert": False, "amount": 1.0,
          "params": {"x1": 0.0, "y1": 0.5, "x2": 1.0, "y2": 0.5},
          "components": [{"type": "linear", "mode": "add",
                          "params": {"x1": 0.0, "y1": 0.5,
                                     "x2": 1.0, "y2": 0.5}}],
          "adjustments": {"exposure": 0.5}}


def main():
    d = tempfile.mkdtemp(prefix="lp_v092_mps_img_")
    path = os.path.join(d, "probe.jpg")
    ramp = np.tile(np.linspace(20, 235, 400, dtype=np.uint8), (300, 1))
    Image.fromarray(ramp[..., None].repeat(3, 2)).save(path, quality=95)

    # 1) 无编辑：输出 = 原图尺寸
    r = photo_editor.handle_mask_preview(
        {"path": path, "mask": LINEAR, "max_side": 400})
    assert r.get("preview"), r
    assert _decode(r["preview"]).size == (400, 300)

    # 2) 裁剪：叠加图与裁剪后画面同尺寸（关键回归）
    r = photo_editor.handle_mask_preview(
        {"path": path, "mask": LINEAR, "max_side": 400,
         "edits": {"crop": [100, 50, 200, 150], "rotation": 0}})
    assert r.get("preview"), r
    assert _decode(r["preview"]).size == (200, 150)

    # 3) 旋转 90°：输出尺寸交换
    r = photo_editor.handle_mask_preview(
        {"path": path, "mask": LINEAR, "max_side": 400,
         "edits": {"rotation": 90}})
    assert r.get("preview"), r
    assert _decode(r["preview"]).size == (300, 400)

    # 4) 镜头校正参数参与基图（能算且尺寸不变）
    r = photo_editor.handle_mask_preview(
        {"path": path, "mask": LINEAR, "max_side": 400,
         "edits": {"optics": {"distortion": 100, "ca_r": 30,
                              "ca_b": -30, "vig": 20, "vig_mid": 40}}})
    assert r.get("preview"), r
    assert _decode(r["preview"]).size == (400, 300)

    # 5) 混合组件（主体/天空 + 加减笔刷同构数据）：合成范围可出图
    mixed = {"id": 2, "amount": 1.0, "invert": False, "adjustments": {"exposure": 1.0},
             "components": [
                 {"type": "brush", "mode": "add",
                  "params": {"stamps": [{"x": 0.5, "y": 0.5, "r": 0.3}],
                             "hardness": 0.8}},
                 {"type": "brush", "mode": "sub",
                  "params": {"stamps": [{"x": 0.5, "y": 0.5, "r": 0.1}],
                             "hardness": 0.8}}]}
    r = photo_editor.handle_mask_preview(
        {"path": path, "mask": mixed, "max_side": 400})
    assert r.get("preview"), r
    assert _decode(r["preview"]).size == (400, 300)

    print("[ok] mask_preview: 原图/裁剪/旋转/镜头/混合组件 全部通过")
    print("V092 MASK PREVIEW SMOKE PASSED")


if __name__ == "__main__":
    main()
