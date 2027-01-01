#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_hdr_pano.py — 0.16.0 HDR 全景（包围曝光全景）

覆盖：
  - resolve_tiles：显式 tiles / paths+bracket_size / 非法输入报错
  - 16-bit TIFF 输入线性解码（raw_develop.load_linear 保精度）
  - 合成 2 机位 × 3 曝光：逐机位 10-bit HDR → 16-bit 全景输出
  - 输出为 uint16 RGB TIFF + JPEG + 配方（hdr_tiles/sources 标注）
  - 不覆盖已有输出；取消返回 cancelled；临时中间片清理
运行：python smoke_test/test_0_16_hdr_pano.py
"""
import os
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_hdrpano_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402
import tifffile  # noqa: E402

import raw_develop  # noqa: E402
import hdr_panorama as hp  # noqa: E402
import task_cancel  # noqa: E402

PASS = 0
FAIL = 0
TMP = tempfile.mkdtemp(prefix="lp016_hp_img_")


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def _scene(w=1400, h=640, seed=7):
    """有丰富纹理/边缘的合成场景（便于特征匹配）。"""
    rs = np.random.RandomState(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = 90 + 60 * np.sin(xx / 37.0) * np.cos(yy / 29.0)
    img = np.stack([base, base * 0.85 + 10, base * 0.7 + 25], axis=-1)
    # 随机方块/圆点/条纹增强角点
    for _ in range(90):
        x0 = rs.randint(0, w - 40); y0 = rs.randint(0, h - 40)
        bw = rs.randint(12, 48); bh = rs.randint(12, 48)
        col = rs.randint(20, 235, size=3)
        img[y0:y0 + bh, x0:x0 + bw] = col
    for _ in range(40):
        cx = rs.randint(20, w - 20); cy = rs.randint(20, h - 20)
        r = rs.randint(8, 22)
        yy2, xx2 = np.mgrid[max(0, cy - r):min(h, cy + r), max(0, cx - r):min(w, cx + r)]
        m = (xx2 - cx) ** 2 + (yy2 - cy) ** 2 <= r * r
        img[yy2[m], xx2[m]] = rs.randint(30, 220, size=3)
    img = 20 + (np.clip(img, 0, 255) / 255.0) * 200
    return np.clip(img, 0, 255).astype(np.uint8)


def _save_exposure(crop, scale, path, gamma=1.0):
    a = np.clip(crop.astype(np.float32) * scale, 0, 255)
    if gamma != 1.0:
        a = np.clip(((a / 255.0) ** gamma) * 255.0, 0, 255)
    Image.fromarray(a.astype(np.uint8), "RGB").save(path, "PNG")
    return path


def main():
    scene = _scene()
    h, w = scene.shape[:2]
    # 两个机位：宽 900，重叠 400
    t1 = scene[:, 0:900]
    t2 = scene[:, 500:1400]
    exps = [(0.22, 1.0), (0.6, 1.0), (1.0, 0.55)]
    tiles = [[], []]
    for ti, crop in enumerate((t1, t2)):
        for ei, (sc, gm) in enumerate(exps):
            p = os.path.join(TMP, f"tile{ti}_e{ei}.png")
            _save_exposure(crop, sc, p, gm)
            tiles[ti].append(p)

    print("== 1. resolve_tiles 校验 ==")
    g = hp.resolve_tiles(tiles=tiles)
    check(len(g) == 2 and all(len(x) == 3 for x in g), "显式 tiles 归一化")
    flat = tiles[0] + tiles[1]
    g2 = hp.resolve_tiles(paths=flat, bracket_size=3)
    check(g2 == [[os.path.abspath(p) for p in tiles[0]],
                 [os.path.abspath(p) for p in tiles[1]]], "paths+bracket_size 顺序分组")
    for bad, name in ((dict(paths=flat, bracket_size=4), "不可整除"),
                      (dict(tiles=[tiles[0]]), "仅 1 机位"),
                      (dict(tiles=[[tiles[0][0]], tiles[1]]), "机位少于 2 张"),
                      (dict(paths=[]), "空 paths")):
        try:
            hp.resolve_tiles(**bad)
            ok = False
        except ValueError:
            ok = True
        check(ok, f"非法输入拒绝：{name}")
    det = hp.detect_hdr_panorama_groups(flat, time_window=2.0)
    check(det.get("ok") and "tiles" in det and "singles" in det,
          "detect_hdr_panorama_groups 可调用", str({k: det.get(k) for k in ("ok", "count")}))

    print("== 2. 16-bit TIFF 线性解码保精度 ==")
    arr = np.zeros((8, 10, 3), dtype=np.uint16)
    arr[..., 0] = np.linspace(0, 65535, 10, dtype=np.uint16)[None, :]
    arr[..., 1] = 32768
    arr[..., 2] = 65535
    tp = os.path.join(TMP, "t16.tif")
    tifffile.imwrite(tp, arr, photometric="rgb")
    lin16, meta = raw_develop.load_linear(tp)
    check(lin16 is not None and lin16.dtype == np.uint16 and lin16.shape == (8, 10, 3),
          "load_linear 读取 16-bit TIFF", str(meta if lin16 is None else lin16.shape))
    if lin16 is not None:
        # sRGB 编码值 → 线性：中间调 0.5 编码应明显低于 0.5 线性
        mid_disp = 32768 / 65535.0
        lin_mid = float(lin16[0, 0, 1]) / 65535.0
        check(lin_mid < mid_disp * 0.6, "16-bit TIFF 正确反 sRGB 到线性",
              f"disp={mid_disp:.3f} lin={lin_mid:.3f}")

    print("== 3. HDR 全景合成（2 机位 × 3 曝光）==")
    out_dir = os.path.join(TMP, "out")
    os.makedirs(out_dir, exist_ok=True)
    events = []
    r = hp.merge_hdr_panorama(tiles=tiles, dest_dir=out_dir, align=True,
                              deghost=0, projection="auto", auto_crop=True,
                              exposure_match=True, progress_cb=lambda *a: events.append(a))
    check(r.get("ok") and r.get("mode") == "hdr_panorama" and r.get("bit_depth") == 16,
          "合成成功返回 16-bit HDR 全景", str({k: r.get(k) for k in ("ok", "error", "width")}))
    if r.get("ok"):
        tif = r.get("tiff_path"); jpg = r.get("path"); rec = r.get("recipe_path")
        check(all(os.path.isfile(x) for x in (tif, jpg, rec)), "TIFF/JPEG/配方 均写出",
              f"{tif} {jpg} {rec}")
        out16 = tifffile.imread(tif)
        check(out16.dtype == np.uint16 and out16.ndim == 3 and out16.shape[2] == 3,
              "输出 TIFF 为 uint16 RGB", f"{out16.dtype} {out16.shape}")
        check(r["width"] > 900 and r["height"] > 300, "输出尺寸为全景画幅",
              f"{r['width']}x{r['height']}")
        mean_v = float(out16.astype(np.float32).mean() / 257.0)
        std_v = float(out16.astype(np.float32).std() / 257.0)
        check(10.0 < mean_v < 245.0 and std_v > 8.0, "输出非全黑/全白且含内容",
              f"mean={mean_v:.1f} std={std_v:.1f}")
        check(r.get("tiles_count") == 2 and len(r.get("hdr_tiles") or []) == 2,
              "结果记录 2 个 HDR 机位", str(r.get("tiles_count")))
        import json
        with open(rec, encoding="utf-8") as f:
            recipe = json.load(f)
        check(recipe.get("mode") == "hdr_panorama" and len(recipe.get("hdr_tiles") or []) == 2
              and len(recipe.get("sources") or []) == 6,
              "配方含 hdr_tiles 与 6 张原始来源", str(recipe.get("sources")))
        check(len(events) > 0, "产生进度事件", str(len(events)))
        # 不覆盖：再跑一次应 _1 后缀
        r2 = hp.merge_hdr_panorama(paths=flat, bracket_size=3, dest_dir=out_dir,
                                   deghost=0, progress_cb=None)
        check(r2.get("ok") and r2.get("tiff_path") != tif,
              "再次合成不覆盖已有输出", str(r2.get("tiff_path")))
    # 取消
    task_cancel.cancel("cancel-test")
    r3 = hp.handle_merge_hdr_panorama({
        "tiles": tiles, "dest_dir": out_dir, "deghost": 0, "task_id": "cancel-test"})
    task_cancel.clear("cancel-test")
    check(r3.get("cancelled") is True or "cancel" in str(r3.get("error", "")).lower(),
          "取消返回 cancelled", str(r3))
    # 临时目录清理
    left = [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("lp_hdrpano_")]
    check(len(left) == 0, "临时中间片目录已清理", str(left))

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 HDR PANORAMA TEST PASSED")


if __name__ == "__main__":
    main()
