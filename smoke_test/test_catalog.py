#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""test_catalog.py — DAM 目录（0.10.0）全链路回归

覆盖：导入/EXIF/XMP 初始化、增量重扫/离线、重连、重叠 root 拒绝、
个人星级/色标/旗标/关键词、XMP 合并写回（crs: 保留 / 损坏不覆盖）、
搜索筛选分页、收藏夹、智能收藏、移除 root 不删文件。

直接 import python_backend 模块，不需要 Electron。APS_USER_DATA 指向临时目录。
"""

import os
import shutil
import sys
import tempfile

BASE = tempfile.mkdtemp(prefix="lp_catalog_test_")
os.environ["APS_USER_DATA"] = os.path.join(BASE, "userdata")
os.makedirs(os.environ["APS_USER_DATA"], exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "electron_app", "python_backend"))

from PIL import Image  # noqa: E402

import catalog  # noqa: E402
import catalog_db  # noqa: E402
import score_cache  # noqa: E402
import xmp_meta  # noqa: E402

CHECKS = {"pass": 0, "fail": 0}


def check(cond, msg):
    if cond:
        CHECKS["pass"] += 1
        print(f"  [OK] {msg}")
    else:
        CHECKS["fail"] += 1
        print(f"  [FAIL] {msg}")


def make_jpg(path, color, date="2020:01:02 03:04:05", make="TestMake"):
    img = Image.new("RGB", (96, 64), color)
    exif = Image.Exif()
    exif[36867] = date
    exif[271] = make
    exif[272] = "TestModel"
    exif[34855] = 200
    exif[33437] = 2.8
    exif[33434] = 0.004
    exif[37386] = 50.0
    img.save(path, "JPEG", exif=exif)


PHOTOS = os.path.join(BASE, "照片 目录")
os.makedirs(os.path.join(PHOTOS, "sub"), exist_ok=True)
make_jpg(os.path.join(PHOTOS, "a.jpg"), (30, 60, 90), "2020:01:02 03:04:05")
make_jpg(os.path.join(PHOTOS, "b.jpg"), (90, 60, 30), "2021:02:03 04:05:06")
make_jpg(os.path.join(PHOTOS, "sub", "c.jpg"), (10, 120, 40), "2022:03:04 05:06:07")
make_jpg(os.path.join(PHOTOS, "pair.jpg"), (50, 50, 50), "2023:04:05 06:07:08")
with open(os.path.join(PHOTOS, "pair.cr2"), "wb") as f:
    f.write(b"not a real raw, only for pairing")

# a.jpg 预置带 crs 的 sidecar → 导入时采纳 rating/label/keywords
with open(os.path.join(PHOTOS, "a.xmp"), "w", encoding="utf-8") as f:
    f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            'xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmp:Rating="4" xmp:Label="Blue" crs:Exposure2012="+0.50">\n'
            '   <dc:subject><rdf:Bag><rdf:li>旧标签</rdf:li></rdf:Bag></dc:subject>\n'
            '  </rdf:Description>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n')

# 损坏 sidecar → 写元数据时必须拒绝覆盖
make_jpg(os.path.join(PHOTOS, "bad.jpg"), (200, 20, 20))
BAD_XMP = os.path.join(PHOTOS, "bad.xmp")
with open(BAD_XMP, "w", encoding="utf-8") as f:
    f.write("<x:xmpmeta><rdf:RDF><broken>")

print("== 导入 / EXIF / XMP 初始化 ==")
r = catalog.handle_catalog_add_root({"path": PHOTOS})
check(r["added"] == 6 and r["total"] == 6, f"导入 6 个文件（{r['added']}）")
root_id = r["root_id"]

a = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "a.jpg"))
check(a and a["rating"] == 4 and a["label"] == "Blue"
      and a["keywords"] == ["旧标签"], "XMP 初始化星级/色标/关键词")
check(a["camera"] == "TestMake TestModel" and a["iso"] == 200
      and a["aperture"] == 2.8, "PIL EXIF：相机/ISO/光圈")
check(a["date_taken"] > 0 and a["date_src"] == "exif", "EXIF 拍摄时间")
check(a["is_raw"] is False, "JPEG 非 RAW")
pair_raw = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "pair.cr2"))
check(pair_raw and pair_raw["is_raw"] is True, "CR2 标记为 RAW")

print("== 重叠 root 拒绝 ==")
err = None
try:
    catalog.handle_catalog_add_root({"path": os.path.join(PHOTOS, "sub")})
except ValueError as e:
    err = str(e)
check(err and "重叠" in err, f"子目录作为新 root 被拒绝（{err}）")

print("== 元数据 / XMP 合并写回 ==")
r = catalog.handle_catalog_set_meta({
    "photo_ids": [a["id"]], "rating": 5, "label": "Green",
    "keywords_add": ["新标签"]})
check(r["updated"] == 1 and r["xmp_written"] == 1 and not r["errors"],
      "set_meta 更新并写回 XMP")
m = xmp_meta.read_meta(os.path.join(PHOTOS, "a.jpg"))
check(m["rating"] == 5 and m["label"] == "Green"
      and set(m["keywords"]) == {"旧标签", "新标签"}, "XMP 读回一致")
check(m["has_crs"] is True, "crs 命名空间仍在")
with open(os.path.join(PHOTOS, "a.xmp"), encoding="utf-8") as f:
    raw = f.read()
check("crs:Exposure2012" in raw and "+0.50" in raw, "crs 参数内容未被改写")

raw_before = open(BAD_XMP, "rb").read()
bad = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "bad.jpg"))
r = catalog.handle_catalog_set_meta({"photo_ids": [bad["id"]], "rating": 3})
check(r["errors"] and "解析失败" in r["errors"][0]["error"], "损坏 XMP 报错")
check(open(BAD_XMP, "rb").read() == raw_before, "损坏 XMP 未被覆盖")

# RAW+JPEG 同 stem 共用 sidecar：改 JPEG 的星级同步到 CR2 行
pair_jpg = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "pair.jpg"))
r = catalog.handle_catalog_set_meta({"photo_ids": [pair_jpg["id"]], "rating": 2})
pair_raw_after = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "pair.cr2"))
check(pair_raw_after["rating"] == 2, "同 stem 兄弟行同步（RAW+JPEG）")

# 排除旗标 = 无星，XMP 写 -1；随后恢复 5 星供后续搜索用例
catalog.handle_catalog_set_meta({"photo_ids": [a["id"]], "flag": -1})
a_rej = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "a.jpg"))
m_rej = xmp_meta.read_meta(os.path.join(PHOTOS, "a.jpg"))
check(a_rej["flag"] == -1 and a_rej["rating"] == 0 and m_rej["rating"] == -1,
      "排除旗标清星并把 XMP 写成 -1")
catalog.handle_catalog_set_meta({"photo_ids": [a["id"]], "rating": 5, "flag": 0})

print("== 选片 XMP 导出不覆盖目录元数据 ==")
try:
    import photo_scorer
    r = photo_scorer.handle_export_xmp({"items": [{
        "path": os.path.join(PHOTOS, "a.jpg"), "rating": 1, "label": "Red"}]})
    m2 = xmp_meta.read_meta(os.path.join(PHOTOS, "a.jpg"))
    check(r["written"] == 1 and m2["rating"] == 5 and m2["label"] == "Green",
          "目录显式星级/色标优先于选片星标")
    outside = os.path.join(BASE, "outside.jpg")
    make_jpg(outside, (77, 77, 77))
    photo_scorer.handle_export_xmp({"items": [{"path": outside, "rating": 3, "label": "Blue"}]})
    m3 = xmp_meta.read_meta(outside)
    check(m3["rating"] == 3 and m3["label"] == "Blue", "无目录记录时保持旧导出行为")
except Exception as e:
    check(False, f"photo_scorer XMP 导出集成失败: {e}")

print("== 搜索 / 筛选 / 分页 ==")
r = catalog.handle_catalog_photos({"query": "新标签"})
check(r["total"] == 1 and r["items"][0]["name"] == "a.jpg", "关键词文本搜索")
r = catalog.handle_catalog_photos({"query": "TestMake"})
check(r["total"] >= 4, "相机文本搜索")
r = catalog.handle_catalog_photos({"folder": "sub"})
check(r["total"] == 1 and r["items"][0]["name"] == "c.jpg", "文件夹前缀筛选")
r = catalog.handle_catalog_photos({"rating_min": 5})
check(r["total"] == 1, "星级筛选")
r = catalog.handle_catalog_photos({"label": "Blue"})
check(r["total"] == 0, "色标筛选（已改为 Green）")
r = catalog.handle_catalog_photos({"sort": "name", "desc": False, "limit": 2})
check(len(r["items"]) == 2 and r["items"][0]["name"] == "a.jpg", "名称升序 + 分页")
r2 = catalog.handle_catalog_photos({"sort": "name", "desc": False, "limit": 2, "offset": 2})
check(r2["items"][0]["name"] != r["items"][0]["name"], "offset 翻页")
folders = catalog.handle_catalog_folders({"root_id": root_id})["folders"]
check(any(f["rel_dir"] == "sub" and f["count"] == 1 for f in folders), "文件夹树计数")

print("== AI 选片结果回流 ==")
MV = "catalog_test_v1"
for name, score, keep in (("a.jpg", 8.5, 1), ("b.jpg", 6.0, -1)):
    p = os.path.join(PHOTOS, name)
    st = os.stat(p)
    score_cache.put(p, MV, int(st.st_mtime), st.st_size, score, 96, 64, 0, "")
    score_cache.set_manual(p, MV, keep)

r = catalog.handle_catalog_photos({"limit": 100})
by_name = {x["name"]: x for x in r["items"]}
check(by_name["a.jpg"]["ai_score"] == 8.5 and by_name["a.jpg"]["ai_keep"] == 1,
      "目录显示 AI 分数/AI 保留")
check(by_name["b.jpg"]["ai_score"] == 6.0 and by_name["b.jpg"]["ai_keep"] == -1,
      "目录显示 AI 排除")
check(by_name["pair.jpg"]["ai_score"] is None, "未评分照片无 AI 字段")

r = catalog.handle_catalog_photos({"ai_state": "scored"})
check(r["total"] == 2, "AI 已评分筛选")
r = catalog.handle_catalog_photos({"ai_state": "unscored"})
check(r["total"] == 4, "AI 未评分筛选")
r = catalog.handle_catalog_photos({"ai_keep": "pick"})
check(r["total"] == 1 and r["items"][0]["name"] == "a.jpg", "AI 保留筛选")
r = catalog.handle_catalog_photos({"ai_keep": "reject"})
check(r["total"] == 1 and r["items"][0]["name"] == "b.jpg", "AI 排除筛选")
r = catalog.handle_catalog_photos({"ai_min": 7})
check(r["total"] == 1 and r["items"][0]["name"] == "a.jpg", "AI 最低分筛选")
r = catalog.handle_catalog_photos({"sort": "ai", "desc": True})
check(r["items"][0]["name"] == "a.jpg" and r["items"][-1].get("ai_score") is None,
      "按 AI 分数排序")

print("== 收藏夹 / 智能收藏 ==")
col = catalog.handle_catalog_create_collection({"name": "精选"})["collection"]
r = catalog.handle_catalog_collection_add({"collection_id": col["id"],
                                           "photo_ids": [a["id"]]})
check(r["added"] == 1, "收藏夹加入")
r = catalog.handle_catalog_photos({"collection_id": col["id"]})
check(r["total"] == 1, "按收藏夹筛选")
sc = catalog.handle_catalog_save_smart_collection(
    {"name": "五星", "query": {"rating_min": 5}})["smart_collection"]
r = catalog.handle_catalog_photos({"smart_collection_id": sc["id"]})
check(r["total"] == 1, "智能收藏（保存筛选）")
r = catalog.handle_catalog_photos({"smart_collection_id": sc["id"], "rating_min": 6})
check(r["total"] == 0, "智能收藏上叠加筛选")

print("== 增量重扫 / 离线 / 用户元数据保留 ==")
r = catalog.handle_catalog_rescan_root({"root_id": root_id})
check(r["skipped"] >= 5 and r["added"] == 0, f"未变文件跳过（{r['skipped']}）")
make_jpg(os.path.join(PHOTOS, "d.jpg"), (5, 5, 200), "2024:05:06 07:08:09")
os.remove(os.path.join(PHOTOS, "sub", "c.jpg"))
make_jpg(os.path.join(PHOTOS, "b.jpg"), (1, 2, 3))   # mtime+size 变化 → updated
r = catalog.handle_catalog_rescan_root({"root_id": root_id})
check(r["added"] == 1 and r["updated"] == 1 and r["offline"] == 1,
      f"新增 1 / 更新 1 / 离线 1（{r}）")
a2 = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "a.jpg"))
check(a2["rating"] == 5 and a2["label"] == "Green" and "新标签" in a2["keywords"],
      "重扫不覆盖目录用户元数据")

# 外部软件改 XMP → 显式同步回目录
xmp_meta.write_meta(os.path.join(PHOTOS, "a.jpg"), rating=2, label="Red",
                    keywords=["外部词"])
r = catalog.handle_catalog_sync_xmp({"photo_ids": [a["id"]]})
aext = catalog_db.photo_get_by_path(os.path.join(PHOTOS, "a.jpg"))
check(r["updated"] == 1 and aext["rating"] == 2 and aext["label"] == "Red"
      and aext["keywords"] == ["外部词"], "显式从 XMP 同步回目录")
r = catalog.handle_catalog_photos({})
check(r["total"] == 6, "默认隐藏离线（6 在线）")
r = catalog.handle_catalog_photos({"include_offline": True})
check(r["total"] == 7, "显示离线后 7 行")
r = catalog.handle_catalog_photos({"flag": "pick"})
check(r["total"] == 0, "旗标筛选为空")

print("== 重连 / 移除 ==")
MOVED = os.path.join(BASE, "照片 新目录")
shutil.move(PHOTOS, MOVED)
r = catalog.handle_catalog_relink_root({"root_id": root_id, "new_path": MOVED})
check(r["relinked"] == 6, f"重连修正 6 张（{r['relinked']}）")
r = catalog.handle_catalog_photos({})
check(r["total"] == 6, "重连后在线照片数不变")
check(os.path.isfile(os.path.join(MOVED, "a.jpg")), "重连不动文件")

r = catalog.handle_catalog_remove_root({"root_id": root_id})
check(r["ok"] and os.path.isfile(os.path.join(MOVED, "a.jpg")),
      "移除 root 只删索引，文件仍在")
r = catalog.handle_catalog_photos({})
check(r["total"] == 0, "移除后目录为空")
check(catalog.handle_catalog_roots({})["roots"] == [], "root 列表为空")

print("== 文件重命名 / 删除（目录内） ==")
OPS = os.path.join(BASE, "ops")
os.makedirs(OPS, exist_ok=True)
ops_path = os.path.join(OPS, "ops.jpg")
make_jpg(ops_path, (12, 34, 56))
xmp_meta.write_meta(ops_path, rating=3, label="Blue", keywords=["操作测试"])
r = catalog.handle_catalog_add_root({"path": OPS})
ops_root = r["root_id"]
ops_item = catalog_db.photo_get_by_path(ops_path)
r = catalog.handle_catalog_rename_photo(
    {"photo_id": ops_item["id"], "new_name": "ops2.jpg"})
ops_new = os.path.join(OPS, "ops2.jpg")
check(r["ok"] and os.path.isfile(ops_new) and not os.path.exists(ops_path),
      "文件重命名")
check(os.path.isfile(os.path.join(OPS, "ops2.xmp")), "sidecar 随文件改名")
renamed = catalog_db.photo_get_by_path(ops_new)
check(renamed and renamed["id"] == ops_item["id"] and renamed["rating"] == 3
      and renamed["keywords"] == ["操作测试"], "目录记录不断链（星级/关键词保留）")
bad = None
try:
    catalog.handle_catalog_rename_photo(
        {"photo_id": ops_item["id"], "new_name": "ops2.txt"})
except ValueError as e:
    bad = str(e)
check(bad and "扩展名" in bad, "非图片扩展名被拒绝")

r = catalog.handle_catalog_delete_photos({"photo_ids": [ops_item["id"]]})
check(r["deleted"] == 1 and not os.path.exists(ops_new)
      and not os.path.exists(os.path.join(OPS, "ops2.xmp")), "删除文件 + sidecar")
check(catalog_db.photo_get_by_path(ops_new) is None, "目录记录已移除")
catalog.handle_catalog_remove_root({"root_id": ops_root})

print(f"\n  {CHECKS['pass']} passed, {CHECKS['fail']} failed")
shutil.rmtree(BASE, ignore_errors=True)
sys.exit(1 if CHECKS["fail"] else 0)
