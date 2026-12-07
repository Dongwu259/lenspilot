#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
smoke_test/test_raw_develop.py — RAW 原生解码（开发段）回归

覆盖 raw_develop.py 的纯数学、缓存键/版本失效、EXIF orientation 表，
以及 editor_render / photo_editor 的接入行为：
  1. 参数归一化 + 指纹：脏数据清洗、默认判定、参数一变指纹必变
  2. 开发域数学：基线曝光（中位 18% 灰）、EV、软肩部、WB 乘子归一
  3. orientation 表 vs PIL transpose 基准（7 个非平凡方向逐项对齐）
  4. develop_raw 缓存：miss→hit、参数变化失效、DEV_VERSION 失效
     （monkeypatch 掉 rawpy 依赖，无需真实 RAW 文件）
  5. editor_render.apply_edits：develop 激活时像素段 exposure/wb 跳过
  6. sidecar：develop 键非默认才落盘、读回一致
  7. photo_editor._edits_only_develop / 16-bit TIFF 导出门禁
  8. 真机冒烟（LP_RAW_SAMPLE=某 .ARW 时才跑）：开发出图 + 16-bit TIFF 往返

用法：python smoke_test/test_raw_develop.py
"""
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(HERE, '..', 'electron_app', 'python_backend')
sys.path.insert(0, BACKEND)

# service 模块桩（后端模块 import service 仅为 send_log/send_event）
_svc = types.ModuleType('service')
_svc.send_log = lambda *a, **k: None
_svc.send_event = lambda *a, **k: None
_svc.register_handler = lambda *a, **k: None
sys.modules['service'] = _svc

import numpy as np
from PIL import Image

import raw_develop as rd

PASSED, FAILED = [], []
ok = lambda m: PASSED.append(m) or print(f"  [OK] {m}")
bad = lambda m: FAILED.append(m) or print(f"  [FAIL] {m}")
section = lambda t: print(f"\n── {t}")


def section1_params():
    section("1. 参数归一化 + 指纹")
    d = rd.normalize_dev({'wb_mode': 'MANUAL', 'wb_temp': '5600', 'wb_tint': '30',
                          'bogus': 1, 'exposure': '2.5', 'highlight_mode': 'REBUILD'})
    if d == {'wb_mode': 'manual', 'wb_temp': 5600.0, 'wb_tint': 30,
             'highlight_mode': 'rebuild', 'exposure': 2.5}:
        ok("脏数据清洗：大小写/字符串数字/未知键")
    else:
        bad(f"normalize_dev 输出异常: {d}")
    d2 = rd.normalize_dev({'exposure': 99, 'wb_temp': 100, 'wb_tint': 999})
    if d2['exposure'] == 3.0 and d2['wb_temp'] == 0 and d2['wb_tint'] == 100:
        ok("越界钳制：EV ±3 / 色温白名单 / tint ±100")
    else:
        bad(f"钳制异常: {d2}")
    if rd.is_default_dev(None) and rd.is_default_dev({}) and \
            not rd.is_default_dev({'exposure': 0.1}):
        ok("is_default_dev：None/空=默认")
    else:
        bad("is_default_dev 判定错误")
    if rd.dev_hash({'exposure': 0}) != rd.dev_hash({'exposure': 0.4}) and \
            rd.dev_hash({'exposure': 0}) == rd.dev_hash({'wb_temp': 'x'}):
        ok("dev_hash：参数变化必变 / 归一化后等价不变")
    else:
        bad("dev_hash 行为异常")


def section2_math():
    section("2. 开发域数学")
    mid = np.full((64, 64, 3), 32768, dtype=np.uint16)
    out = rd.apply_dev_math(mid)
    mean = float(np.asarray(out).mean())
    # 线性 0.5 → 基线拉到 18% 场景灰 → sRGB 显示编码 ≈118（46% 显示亮度）
    if 100 < mean < 135:
        ok(f"基线曝光：中位拉到 18% 场景灰，显示编码 ≈118（实测 {mean:.0f}）")
    else:
        bad(f"基线曝光异常: {mean:.0f}")
    dark = np.full((64, 64, 3), 3000, dtype=np.uint16)   # 严重欠曝
    m1 = float(np.asarray(rd.apply_dev_math(dark)).mean())
    m2 = float(np.asarray(rd.apply_dev_math(dark, exposure=2.0)).mean())
    if m2 > m1 + 40:
        ok(f"EV 增益生效（+2EV: {m1:.0f} → {m2:.0f}）")
    else:
        bad(f"EV 增益无效: {m1:.0f} → {m2:.0f}")
    over = rd.develop_float(np.full((32, 32, 3), 65535, dtype=np.uint16), exposure=3.0)
    if over.max() <= 1.0 and over.min() >= 0.0:
        ok("软肩部：+3EV 白场不硬剪（输出在 0..1）")
    else:
        bad(f"软肩部失效: {over.max()}")
    g = rd._normalize_gains([2.0, 1.0, 4.0])
    if g is not None and abs(g[1] - 1.0) < 1e-6 and abs(g[0] - 2.0) < 1e-6:
        ok("WB 乘子按 G 归一")
    else:
        bad(f"WB 归一异常: {g}")
    if rd._normalize_gains([1.0, 0.0, 1.0]) is None:
        ok("G=0 乘子安全拒绝")
    else:
        bad("G=0 未拒绝")
    # 手动色温 → 相机空间乘子（mock 元数据；路径必须真实存在——_raw_wb_meta 先 stat）
    rd._wb_meta_cache.clear()
    fake_raw = os.path.join(tempfile.mkdtemp(prefix='lp-wbmock-'), 'fake.arw')
    open(fake_raw, 'wb').close()
    key = (os.path.abspath(fake_raw), os.path.getsize(fake_raw))
    rd._wb_meta_cache[key] = ([1.9, 1.0, 1.5], [1.8, 1.0, 1.4])
    g2500 = rd._manual_gains(fake_raw, 2500, 0)
    g9000 = rd._manual_gains(fake_raw, 9000, 0)
    if g2500 and g9000 and g2500[0] < g9000[0] and g2500[2] > g9000[2]:
        ok("手动色温：低温偏暖（R↓B↑）/ 高温偏冷方向正确")
    else:
        bad(f"手动色温方向异常: 2500K={g2500} 9000K={g9000}")


def section3_orientation():
    section("3. orientation 表 vs PIL 基准")
    rng = np.random.default_rng(7)
    a = rng.integers(0, 255, (23, 31, 3), dtype=np.uint8)
    base = Image.fromarray(a)
    pil_ops = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
               4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
               6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
               8: Image.Transpose.ROTATE_90}
    all_ok = True
    for ori, op in pil_ops.items():
        want = np.asarray(base.transpose(op))
        got = rd._orient_array(a, ori)
        if not np.array_equal(want, got):
            all_ok = False
            bad(f"orientation {ori} 与 PIL 不一致")
    if all_ok:
        ok("7 个非平凡方向逐项与 PIL transpose 一致")
    if rd._orient_array(a, 1) is a or np.array_equal(rd._orient_array(a, 1), a):
        ok("orientation=1 原样返回")
    else:
        bad("orientation=1 被误变换")


def section4_cache(monkey_tmp):
    section("4. develop_raw 缓存（mock rawpy 依赖）")
    fake_calls = []

    def fake_postprocess(path, dev, half_size, cancel_check=None):
        fake_calls.append((path, rd._hash_dev(dev), half_size))
        # fake_info: 传感器 624×416（W×H），ori=6 → 顺时针转正后 416×624。
        # LibRaw 输出为转正前的 (H=416, W=624)；half_size 时减半（pv 桶）。
        h, w = (208, 312) if half_size else (416, 624)
        base = np.full((h, w, 3), 20000, dtype=np.uint16)
        if dev.get('exposure', 0) > 1.0:
            base = base * 2
        return base, None

    def fake_info(path):
        # 契约同真实 _raw_info：尺寸已经 Orientation 转正（416×624），ori=6
        return (416, 624, 6)

    real_pp, real_info = rd._postprocess, rd._raw_info
    real_dir = rd._cache_dir
    try:
        rd._postprocess = fake_postprocess
        rd._raw_info = fake_info
        rd._cache_dir = lambda: monkey_tmp
        p = os.path.join(monkey_tmp, 'scene.arw')
        open(p, 'wb').close()          # develop_raw 会 os.stat——路径须真实存在
        img1, meta1 = rd.develop_raw(p, {'wb_mode': 'camera'}, max_side=1280)
        if img1 is not None and meta1['cache'] == 'miss' and meta1['width'] == 416 \
                and meta1['height'] == 624 and img1.size == (208, 312):
            ok("miss：meta 携带转正后全尺寸，pv 桶半尺寸转正正确")
        else:
            bad(f"miss 结果异常: meta={meta1} size={img1.size if img1 else None}")
        img2, meta2 = rd.develop_raw(p, {'wb_mode': 'camera'}, max_side=1280)
        if meta2['cache'] == 'hit' and len(fake_calls) == 1:
            ok("hit：同参数二次调用零解码")
        else:
            bad(f"hit 失效: {meta2} calls={len(fake_calls)}")
        img3, meta3 = rd.develop_raw(p, {'wb_mode': 'camera', 'exposure': 2.0},
                                     max_side=1280)
        if meta3['cache'] == 'miss' and len(fake_calls) == 2:
            ok("参数变化 → 缓存失效重解码")
        else:
            bad(f"参数变化未失效: {meta3}")
        img4, meta4 = rd.develop_raw(p, {'wb_mode': 'camera'}, max_side=400)
        if meta4['cache'] == 'hit':
            ok("pv 桶内不同 max_side 共享缓存（≤2560 同桶）")
        else:
            bad(f"pv 桶分裂: {meta4}")
        full1, mf1 = rd.develop_raw(p, {'wb_mode': 'camera'})
        full2, mf2 = rd.develop_raw(p, {'wb_mode': 'camera'})
        if mf1['cache'] == 'miss' and mf2['cache'] == 'hit':
            ok("full 桶独立缓存")
        else:
            bad(f"full 桶异常: {mf1}/{mf2}")
        if not [f for f in os.listdir(monkey_tmp) if f.endswith('.tmp')]:
            ok("无 .tmp 残留")
        else:
            bad("tmp 文件残留")
    finally:
        rd._postprocess, rd._raw_info, rd._cache_dir = real_pp, real_info, real_dir
        rd._wb_meta_cache.clear()


def section5_editor(monkey_tmp):
    section("5. editor_render.apply_edits：develop 接管")
    import editor_render as er
    img = Image.fromarray(np.full((120, 180, 3), 128, dtype=np.uint8), 'RGB')
    base = np.asarray(er.apply_edits(img.copy(), dict(er.DEFAULT_EDITS))).astype(np.int16)
    expo = np.asarray(er.apply_edits(img.copy(), {'exposure': 1.0})).astype(np.int16)
    dev = np.asarray(er.apply_edits(
        img.copy(), {'exposure': 1.0, 'develop': {'wb_mode': 'camera'}})).astype(np.int16)
    d_on = float(np.abs(expo - base).mean())
    d_off = float(np.abs(dev - base).mean())
    if d_on > 10 and d_off < 1e-6:
        ok(f"develop 激活 → 像素段 exposure 跳过（开 {d_on:.1f} / 关 {d_off:.2f}）")
    else:
        bad(f"dev_active 跳过失效: 开 {d_on} 关 {d_off}")
    # develop.exposure 是解码段参数（section 2 / 真机冒烟覆盖）；这里验证
    # 像素段三键（exposure/wb_temp/wb_tint）在 develop 激活时全部跳过
    wb_skip = np.asarray(er.apply_edits(
        img.copy(), {'wb_temp': 3000, 'wb_tint': 50,
                     'develop': {'wb_mode': 'manual', 'wb_temp': 3000}})).astype(np.int16)
    d_wb = float(np.abs(wb_skip - base).mean())
    if d_wb < 1e-6:
        ok(f"develop 激活 → 像素段 wb_temp/wb_tint 同样跳过（diff {d_wb:.2f}）")
    else:
        bad(f"wb 跳过失效: {d_wb}")
    # _load_edit_base：合成 JPEG 走老路径
    jp = os.path.join(monkey_tmp, 'plain.jpg')
    img.save(jp)
    j, jw, jh = er._load_edit_base(jp)
    if j.size == (180, 120) and (jw, jh) == (180, 120):
        ok("_load_edit_base：非 RAW 返回解码图与基准尺寸")
    else:
        bad(f"非 RAW 基准异常: {j.size} {(jw, jh)}")


def section6_sidecar(monkey_tmp):
    section("6. sidecar 往返")
    import editor_render as er
    jp = os.path.join(monkey_tmp, 'raw_photo.arw')     # 扩展名任意——save/load 不看扩展名
    Image.new('RGB', (60, 40)).save(jp + '.fake.jpg')
    er.save_edits(jp, {'develop': {'wb_mode': 'manual', 'wb_temp': 4800,
                                   'wb_tint': -20, 'highlight_mode': 'rebuild',
                                   'exposure': 0.7}})
    loaded = er.load_edits(jp)
    d = loaded.get('develop') or {}
    if d.get('wb_mode') == 'manual' and d.get('wb_temp') == 4800 \
            and d.get('highlight_mode') == 'rebuild' and abs(d.get('exposure', 0) - 0.7) < 1e-6:
        ok("develop 键非默认 → 落盘并读回一致")
    else:
        bad(f"sidecar develop 往返失败: {d}")
    er.save_edits(jp, dict(er.DEFAULT_EDITS, develop=None))
    if 'develop' not in (er.load_edits(jp) or {}) or \
            not (er.load_edits(jp) or {}).get('develop'):
        ok("develop=None → 不落盘（默认不存）")
    else:
        bad("develop=None 仍落盘")


def section7_gate():
    section("7. 16-bit TIFF 导出门禁")
    import photo_editor as pe
    pure = {'develop': {'wb_mode': 'camera', 'exposure': 0.5}}
    mixed = {'develop': {'exposure': 0.5}, 'exposure': 1.0, 'contrast': 1.0}
    if pe._edits_only_develop(pure) and not pe._edits_only_develop(mixed):
        ok("_edits_only_develop：仅 develop=真 / 带像素段编辑=假")
    else:
        bad("_edits_only_develop 判定错误")


def section8_live():
    sample = os.environ.get('LP_RAW_SAMPLE')
    if not sample or not os.path.isfile(sample):
        print("\n── 8. 真机冒烟：未设 LP_RAW_SAMPLE，跳过")
        return
    section(f"8. 真机冒烟：{os.path.basename(sample)}")
    if not rd.AVAILABLE:
        bad("rawpy 不可用")
        return
    dims = rd.raw_dimensions(sample)
    t0 = __import__('time').time()
    img, meta = rd.develop_raw(sample, {'wb_mode': 'camera'}, max_side=1280)
    dt = __import__('time').time() - t0
    if img and meta.get('width') == dims[0]:
        ok(f"预览开发 {img.size}（全尺寸 {dims[0]}×{dims[1]}）{dt:.2f}s")
    else:
        bad(f"真机开发失败: {meta}")
    i8, a16, err = rd.develop_raw_16bit(sample, {'wb_mode': 'camera'})
    if not err and a16.dtype == np.uint16 and a16.ndim == 3:
        ok(f"16-bit 开发 {a16.shape} {a16.dtype}")
    else:
        bad(f"16-bit 失败: {err}")


def main():
    tmp = tempfile.mkdtemp(prefix='lp-rawdev-')
    section1_params()
    section2_math()
    section3_orientation()
    section4_cache(tmp)
    section5_editor(tmp)
    section6_sidecar(tmp)
    section7_gate()
    section8_live()
    print(f"\n{'═' * 56}\n  通过: {len(PASSED)}  失败: {len(FAILED)}")
    for m in FAILED:
        print(f"    FAIL: {m}")
    print(f"  {FAILED and '存在失败 [FAIL]' or '全部通过 [OK]'}\n{'═' * 56}")
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
