#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
smoke_test/test_heatmap_onnx.py — ONNX 版热力图回归（Score-CAM 特征图输出查找）

历史缺陷：分发的单任务 ONNX 导出把 512×7×7 特征图命名为 relu_16，
而 _onnx_has_layer4() 只按 'layer4' 名字查找 → CPU 版热力图永远不可用。
修复后按 名字('layer4'/'relu_16') → 形状(4-D 且 512 通道) 两级查找。
本测试钉死这条链路；模型文件不在仓库时整体 SKIP。

用法：python smoke_test/test_heatmap_onnx.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'electron_app', 'python_backend'))

PASSED, FAILED, SKIPPED = [], [], []
ok = lambda m: PASSED.append(m) or print(f"  [OK] {m}")
bad = lambda m: FAILED.append(m) or print(f"  [FAIL] {m}")
skip = lambda m: SKIPPED.append(m) or print(f"  [SKIP] {m}")
section = lambda t: print(f"\n-- {t}")

MODEL_DIR = os.path.join(os.path.dirname(__file__), '..', 'electron_app', 'model')
ONNX = os.path.join(MODEL_DIR, 'best_model.onnx')


def main():
    import numpy as np

    section("1. 输出查找（名字 → 形状两级回退）")
    import model_loader as ml

    # 无模型时：辅助函数必须安全返回“无”
    if ml._model is None:
        assert ml._onnx_cam_output_index() == -1
        assert ml._onnx_has_layer4() is False
        ok("未加载模型时 _onnx_cam_output_index()=-1 / _onnx_has_layer4()=False")
    else:
        skip("已有已加载模型，跳过空态断言")

    if not os.path.isfile(ONNX):
        skip("仓库无 best_model.onnx（模型首次运行时下载）——输出查找实测跳过")
        print(f"\n通过: {len(PASSED)}  失败: {len(FAILED)}  跳过: {len(SKIPPED)}")
        return 0 if not FAILED else 1

    ml.load_model(model_dir=os.path.abspath(MODEL_DIR), backend="onnx")
    outs = ml._model.get_outputs()
    names = [o.name for o in outs]
    print(f"  (模型输出: {names})")
    idx = ml._onnx_cam_output_index()
    assert 0 <= idx < len(outs), f"cam output index {idx}"
    name = outs[idx].name
    if name in ('layer4', 'relu_16'):
        ok(f"按名字命中特征图输出：{name}")
    else:
        shape = list(outs[idx].shape)
        assert len(shape) == 4 and shape[1] == 512, shape
        ok(f"按形状回退命中：{name} {shape}")
    assert ml._onnx_has_layer4() is True
    ok("_onnx_has_layer4() 为 True（不再只认 layer4 名字）")

    section("2. 真实生成：Score-CAM 在 CPU 上出图")
    import tempfile
    from PIL import Image
    tmp = tempfile.mkdtemp(prefix='lp-heat-')
    img_path = os.path.join(tmp, 'probe.jpg')
    # 竖直渐变 + 色块：让 7x7 激活图有结构可看
    arr = np.zeros((224, 224, 3), dtype=np.uint8)
    arr[:, :, 0] = np.linspace(30, 220, 224)[:, None]
    arr[:, 40:120, 2] = 200
    Image.fromarray(arr).save(img_path, 'JPEG')
    out = ml.make_heatmap(img_path)
    assert out and os.path.isfile(out), f"make_heatmap 返回 {out!r}"
    assert os.path.getsize(out) > 1000, "热力图文件过小"
    ok(f"make_heatmap 落盘成功（{os.path.getsize(out)} 字节）")
    # 二次调用走缓存
    assert ml.make_heatmap(img_path) == out
    ok("同图二次调用命中缓存路径")
    try:
        os.remove(out)
        os.remove(img_path)
        os.rmdir(tmp)
    except OSError:
        pass

    print(f"\n通过: {len(PASSED)}  失败: {len(FAILED)}  跳过: {len(SKIPPED)}")
    for m in FAILED:
        print(f"  FAIL: {m}")
    return 0 if not FAILED else 1


if __name__ == '__main__':
    sys.exit(main())
