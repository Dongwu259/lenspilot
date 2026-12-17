#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_catalog_quick_import.py — 快捷导入两阶段（0.12.0）

验证：
  - catalog_add_root(fast=True) 快速返回，先写入最小行（可立即查询/显示）；
  - 后台线程补全 EXIF/相机/时间，完成后 catalog_import_done 事件发出；
  - fast rescan 新增文件后台补全；
  - 选中已有 root 的子文件夹时返回 nested + folder，不报重叠错误。

运行: python smoke_test/test_catalog_quick_import.py
"""

import os
import sys
import tempfile
import time

BASE = tempfile.mkdtemp(prefix="lp_catalog_quick_")
os.environ["APS_USER_DATA"] = os.path.join(BASE, "userdata")
os.makedirs(os.environ["APS_USER_DATA"], exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "electron_app", "python_backend"))

from PIL import Image  # noqa: E402

import catalog  # noqa: E402
import catalog_db  # noqa: E402

CHECKS = {"pass": 0, "fail": 0}


def check(cond, msg):
    if cond:
        CHECKS["pass"] += 1
        print(f"  [OK] {msg}")
    else:
        CHECKS["fail"] += 1
        print(f"  [FAIL] {msg}")


def make_jpg(path, color, date="2022:05:06 07:08:09", make="QuickCam"):
    img = Image.new("RGB", (80, 60), color)
    exif = Image.Exif()
    exif[36867] = date
    exif[271] = make
    exif[272] = "QuickModel"
    exif[34855] = 400
    exif[33437] = 4.0
    exif[33434] = 0.01
    img.save(path, "JPEG", exif=exif)


def wait_enriched(root_id, expected, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = catalog_db.photo_scan_state(root_id)
        if len(st) >= expected and all(int(v["mtime"]) > 0 for v in st.values()):
            return True
        time.sleep(0.05)
    return False


def main():
    folder = os.path.join(BASE, "shoot")
    sub = os.path.join(folder, "day2")
    os.makedirs(sub, exist_ok=True)
    for i in range(3):
        make_jpg(os.path.join(folder, f"a{i}.jpg"), (i * 40, 50, 90))
    make_jpg(os.path.join(sub, "s0.jpg"), (10, 90, 50))

    # 1. fast add root: 立即返回，带 pending/enriching
    t0 = time.time()
    r = catalog.handle_catalog_add_root({"path": folder, "fast": True})
    dt = time.time() - t0
    root_id = r.get("root_id")
    check(r.get("ok") and root_id and r.get("enriching") is True, f"fast add returns immediately: {r}")
    check(r.get("added") == 4 and r.get("pending") == 4, "counts added/pending = 4")
    check(dt < 3.0, f"fast add elapsed {dt:.2f}s < 3s")

    # 立即可见（即使后台还没补完，最小行已入库）
    st = catalog_db.photo_scan_state(root_id)
    check(len(st) == 4, "minimal rows visible immediately")
    check(wait_enriched(root_id, 4), "background enrich completed (mtime filled)")
    item = catalog_db.photo_get_by_path(os.path.join(folder, "a0.jpg"))
    check(item and item.get("camera") == "QuickCam QuickModel", f"EXIF camera enriched: {item and item.get('camera')}")
    check(item and item.get("width") == 80, "EXIF width enriched")
    check(item and item.get("date_taken"), "EXIF date enriched")

    # 2. fast rescan with a new file → pending 1
    make_jpg(os.path.join(folder, "new.jpg"), (200, 100, 30))
    r2 = catalog.handle_catalog_rescan_root({"root_id": root_id, "fast": True})
    check(r2.get("ok") and r2.get("added") == 1 and r2.get("enriching") is True, f"fast rescan new file: {r2}")
    check(wait_enriched(root_id, 5), "rescan enrich completed")
    item2 = catalog_db.photo_get_by_path(os.path.join(folder, "new.jpg"))
    check(item2 and item2.get("camera") == "QuickCam QuickModel", "new file EXIF enriched")

    # 3. nested subfolder → 定位而不是报重叠
    r3 = catalog.handle_catalog_add_root({"path": sub, "fast": True})
    check(r3.get("ok") and r3.get("nested") is True and r3.get("root_id") == root_id,
          f"nested folder locates existing root: {r3}")
    check(r3.get("folder") == "day2", f"nested folder rel = day2: {r3.get('folder')}")

    # 4. catalog_set_meta 支持 paths 按路径定位（修图页星级同步回目录）
    a0 = os.path.join(folder, "a0.jpg")
    r4 = catalog.handle_catalog_set_meta({"paths": [a0], "rating": 4})
    check(r4.get("updated") == 1 and r4["items"][0]["rating"] == 4, f"set_meta by path rating=4: {r4.get('updated')}")
    r5 = catalog.handle_catalog_set_meta({"paths": [os.path.join(folder, "not-in-db.jpg")], "rating": 3})
    check(r5.get("ok") and r5.get("updated") == 0, "set_meta unknown path is ignored")

    print(f"\n{CHECKS['pass']} passed, {CHECKS['fail']} failed")
    if CHECKS["fail"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
