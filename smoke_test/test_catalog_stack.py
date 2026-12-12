#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_catalog_stack.py — DAM RAW+JPEG 堆叠（0.11 开发段）回归

覆盖：
  - 同目录同 stem 的 RAW+JPEG 折叠为一组，RAW 为主图；
  - stacked=True 时 total=组数、每组带 stack_count；
  - 筛选（星级）命中组内任意一张时整组仍显示；
  - catalog_photo 返回堆叠成员；
  - 重命名主图时整组一起改名（扩展名各自保留）；
  - 删除主图时 include_stack 连组内兄弟一起删。

直接 import python_backend 模块，不需要 Electron。APS_USER_DATA 指向临时目录。
"""

import os
import sys
import tempfile

BASE = tempfile.mkdtemp(prefix="lp_stack_test_")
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


def make_jpg(path, color=(40, 80, 120)):
    Image.new("RGB", (64, 48), color).save(path, "JPEG")


PHOTOS = os.path.join(BASE, "堆叠 目录")
os.makedirs(os.path.join(PHOTOS, "sub"), exist_ok=True)

# 1) RAW+JPEG 同 stem
make_jpg(os.path.join(PHOTOS, "s1.jpg"))
with open(os.path.join(PHOTOS, "s1.arw"), "wb") as f:
    f.write(b"fake raw for stack test")
# 2) 单张
make_jpg(os.path.join(PHOTOS, "s2.jpg"), (120, 80, 40))
# 3) 同 stem 两张 JPEG（大小写不同扩展名）
make_jpg(os.path.join(PHOTOS, "s3.jpg"), (40, 120, 80))
make_jpg(os.path.join(PHOTOS, "s3.JPEG"), (40, 120, 80))
# 4) 子目录单张
make_jpg(os.path.join(PHOTOS, "sub", "s4.jpg"), (90, 90, 90))

print("== 导入 ==")
res = catalog.handle_catalog_add_root({"path": PHOTOS})
check(res.get("ok") and res.get("added") == 6, f"导入 6 个文件（{res.get('added')}）")

print("== 堆叠查询 ==")
flat = catalog_db.photo_query(root_id=1, limit=100, offset=0)
check(flat["total"] == 6, f"不堆叠 total=6（{flat['total']}）")

st = catalog_db.photo_query(root_id=1, limit=100, offset=0, stacked=True)
check(st["total"] == 4, f"堆叠后 total=4 组（{st['total']}）")
by_name = {it["name"].lower(): it for it in st["items"]}
check("s1.arw" in by_name, "s1 组主图为 RAW")
check(by_name["s1.arw"].get("stack_count") == 2, "s1 组 stack_count=2")
check(by_name["s2.jpg"].get("stack_count") == 1, "s2 单张 stack_count=1")
s3 = [it for it in st["items"] if it["name"].lower().startswith("s3.")]
check(len(s3) == 1 and s3[0].get("stack_count") == 2,
      f"s3 两张 JPEG 同 stem 也折叠（{s3[0]['name'] if s3 else '缺失'}）")
check(len(st["items"]) == 4, "每组只返回一行")

print("== 筛选命中组内任意一张 ==")
s1_primary = by_name["s1.arw"]
catalog.handle_catalog_set_meta({"photo_ids": [s1_primary["id"]], "rating": 5})
hit = catalog_db.photo_query(root_id=1, limit=100, offset=0, stacked=True, rating_min=5)
check(hit["total"] == 1 and hit["items"][0]["name"].lower() == "s1.arw",
      "按 5 星筛选命中整组（RAW 主图）")

print("== catalog_photo 堆叠成员 ==")
mem = catalog.handle_catalog_photo({"photo_id": s1_primary["id"]})
stack = (mem.get("photo") or {}).get("stack") or []
names = sorted(x["name"].lower() for x in stack)
check(names == ["s1.arw", "s1.jpg"], f"成员列表 {names}")

print("== 重命名整组 ==")
ren = catalog.handle_catalog_rename_photo(
    {"photo_id": s1_primary["id"], "new_name": "s1b.arw"})
check(ren.get("ok"), "重命名返回 ok")
check(not os.path.exists(os.path.join(PHOTOS, "s1.jpg")), "s1.jpg 已随组改名")
check(os.path.exists(os.path.join(PHOTOS, "s1b.arw")), "s1b.arw 存在")
check(os.path.exists(os.path.join(PHOTOS, "s1b.jpg")), "s1b.jpg 存在")
st2 = catalog_db.photo_query(root_id=1, limit=100, offset=0, stacked=True)
names2 = sorted(it["name"].lower() for it in st2["items"])
check("s1b.arw" in names2 and "s1b.jpg" not in names2, f"改名后仍为一组 {names2}")
check(st2["total"] == 4, f"改名后组数仍为 4（{st2['total']}）")
row = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "s1b.jpg"))
check(row and row.get("rating") == 5, "兄弟行星级保留（5）")

print("== 删除整组 ==")
cur = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "s1b.arw"))
delres = catalog.handle_catalog_delete_photos(
    {"photo_ids": [cur["id"]], "include_stack": True})
check(delres.get("ok") and delres.get("deleted") == 2, f"删除 2 个文件（{delres}）")
check(not os.path.exists(os.path.join(PHOTOS, "s1b.arw"))
      and not os.path.exists(os.path.join(PHOTOS, "s1b.jpg")), "磁盘文件已删除")
st3 = catalog_db.photo_query(root_id=1, limit=100, offset=0, stacked=True)
check(st3["total"] == 3, f"删除后 3 组（{st3['total']}）")

print(f"\n  {CHECKS['pass']} passed, {CHECKS['fail']} failed")
sys.exit(1 if CHECKS["fail"] else 0)
