#!/usr/bin/env python3
"""test_0_14_meta.py — 0.14.0 元数据 / 层级关键词 / catalog schema v2

覆盖：
  xmp_meta IPTC 字段（title/caption/creator/copyright/location）与
  lr:hierarchicalSubject 合并读写、保留注释与 crs、清空语义；
  catalog.db v1 → v2 迁移（仅加列、保留旧行）；
  目录导入采纳 XMP IPTC + 层级关键词；
  catalog_set_meta 设置/清空 5 字段 + 关键词 `父/子` 归一化 + XMP 写回；
  catalog_sync_xmp 从外部 XMP 回填；
  search query 命中新字段；层级父级过滤含后代。
运行：python smoke_test/test_0_14_meta.py
"""
import os
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)

BASE = tempfile.mkdtemp(prefix="lenspilot_014_meta_")
os.environ["APS_USER_DATA"] = os.path.join(BASE, "userdata")
os.makedirs(os.environ["APS_USER_DATA"], exist_ok=True)

# 在导入 catalog_db 之前构造 v1 旧库，验证自动迁移
_OLD_DB = os.path.join(os.environ["APS_USER_DATA"], "catalog.db")
_old = sqlite3.connect(_OLD_DB)
_old.executescript("""
CREATE TABLE roots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    added_at INTEGER NOT NULL,
    last_scan_at INTEGER,
    online INTEGER DEFAULT 1
);
CREATE TABLE photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_id INTEGER NOT NULL REFERENCES roots(id) ON DELETE CASCADE,
    path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    rel_dir TEXT NOT NULL DEFAULT '',
    ext TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    is_raw INTEGER DEFAULT 0,
    camera TEXT,
    lens TEXT,
    iso INTEGER,
    aperture REAL,
    shutter TEXT,
    focal_length REAL,
    date_taken INTEGER,
    date_src TEXT,
    rating INTEGER DEFAULT 0,
    label TEXT DEFAULT '',
    flag INTEGER DEFAULT 0,
    meta_updated_at INTEGER,
    imported_at INTEGER NOT NULL,
    online INTEGER DEFAULT 1
);
CREATE TABLE keywords (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
CREATE TABLE photo_keywords (photo_id INTEGER NOT NULL, keyword_id INTEGER NOT NULL, PRIMARY KEY (photo_id, keyword_id));
CREATE TABLE collections (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, created_at INTEGER NOT NULL);
CREATE TABLE collection_photos (collection_id INTEGER NOT NULL, photo_id INTEGER NOT NULL, added_at INTEGER NOT NULL, PRIMARY KEY (collection_id, photo_id));
CREATE TABLE smart_collections (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, query_json TEXT NOT NULL, created_at INTEGER NOT NULL);
PRAGMA user_version=1;
INSERT INTO roots(id,path,name,added_at) VALUES (1,'C:/old','old',1);
INSERT INTO photos(id,root_id,path,name,ext,size,mtime,rating,imported_at) VALUES (1,1,'C:/old/a.jpg','a.jpg','.jpg',10,10,3,1);
""")
_old.commit()
_old.close()

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import catalog  # noqa: E402
import catalog_db as db  # noqa: E402
import xmp_meta  # noqa: E402

PASS = 0


def ok(name, detail=""):
    global PASS
    PASS += 1
    print(f"  [OK] {name} {detail}")


def make_jpg(path, color=(120, 90, 60)):
    img = Image.new("RGB", (96, 64), color)
    exif = Image.Exif()
    exif[36867] = "2024:05:06 07:08:09"
    exif[271] = "TestMake"
    exif[272] = "TestModel"
    img.save(path, "JPEG", exif=exif)


def test_migration():
    conn = db._connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()}
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        row = conn.execute("SELECT id, path, rating FROM photos WHERE id=1").fetchone()
    finally:
        db._release(conn)
    assert ver == 2, f"user_version should be 2, got {ver}"
    for c in ("title", "caption", "creator", "copyright", "location"):
        assert c in cols, f"missing migrated column {c}"
    assert row and row["id"] == 1 and row["rating"] == 3, "old row must survive migration"
    ok("catalog.db v1 → v2 迁移（加列/保留旧行/版本 2）")


def test_xmp_meta_roundtrip():
    tmp = tempfile.mkdtemp(prefix="lp014_xmp_")
    p = os.path.join(tmp, "img.jpg")
    Image.new("RGB", (32, 32), (50, 60, 70)).save(p, "JPEG")
    side = os.path.join(tmp, "img.xmp")
    with open(side, "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <!-- keep this comment -->\n'
            '  <rdf:Description rdf:about="" xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"'
            ' crs:Exposure2012="0.5"/>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n')
    r = xmp_meta.write_meta(
        p, rating=4, label="Green",
        keywords=["风景", "地点|江苏|苏州", "地点|浙江|杭州", "人物"],
        title="标题一", caption="说明文字", creator="作者甲; 作者乙",
        copyright="© 2026 甲", location="苏州")
    assert r.get("ok"), r
    m = xmp_meta.read_meta(p)
    assert m["title"] == "标题一" and m["caption"] == "说明文字"
    assert m["creator"] == "作者甲; 作者乙"
    assert m["copyright"] == "© 2026 甲" and m["location"] == "苏州"
    assert m["hierarchical_keywords"] == ["地点|江苏|苏州", "地点|浙江|杭州"]
    assert "风景" in m["keywords"] and "人物" in m["keywords"]
    assert "地点|江苏|苏州" in m["keywords"]
    txt = open(side, encoding="utf-8").read()
    assert "keep this comment" in txt and "Exposure2012" in txt, "comment/crs preserved"
    assert "lr:" in txt and "hierarchicalSubject" in txt
    assert "<dc:subject" in txt or "dc:subject" in txt

    # 清空字段 + 清空层级关键词
    xmp_meta.write_meta(p, title="", caption="", creator="", copyright="",
                        location="", keywords=["新词"])
    m2 = xmp_meta.read_meta(p)
    assert m2["title"] == "" and m2["caption"] == "" and m2["creator"] == ""
    assert m2["copyright"] == "" and m2["location"] == ""
    assert m2["hierarchical_keywords"] == [] and m2["keywords"] == ["新词"]
    ok("xmp_meta IPTC/层级 写入读回/清空/保留注释与 crs")


def test_catalog_import_and_meta():
    photos = os.path.join(BASE, "照片")
    os.makedirs(photos, exist_ok=True)
    a = os.path.join(photos, "alpha.jpg")
    b = os.path.join(photos, "beta.jpg")
    make_jpg(a, (10, 20, 30))
    make_jpg(b, (200, 100, 50))
    # alpha 预置 XMP：IPTC + 层级关键词 + crs
    with open(os.path.join(photos, "alpha.xmp"), "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about=""\n'
            '   xmlns:xmp="http://ns.adobe.com/xap/1.0/"'
            '   xmlns:dc="http://purl.org/dc/elements/1.1/"'
            '   xmlns:lr="http://ns.adobe.com/lightroom/1.0/"'
            '   xmlns:Iptc4xmpCore="http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/"'
            '   xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"\n'
            '   xmp:Rating="5" Iptc4xmpCore:Location="苏州" crs:Exposure2012="0.3">\n'
            '   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">导入标题</rdf:li></rdf:Alt></dc:title>\n'
            '   <dc:description><rdf:Alt><rdf:li xml:lang="x-default">导入说明</rdf:li></rdf:Alt></dc:description>\n'
            '   <dc:creator><rdf:Seq><rdf:li>摄影师A</rdf:li></rdf:Seq></dc:creator>\n'
            '   <dc:rights><rdf:Alt><rdf:li xml:lang="x-default">版权所有</rdf:li></rdf:Alt></dc:rights>\n'
            '   <dc:subject><rdf:Bag><rdf:li>苏州</rdf:li><rdf:li>测试</rdf:li></rdf:Bag></dc:subject>\n'
            '   <lr:hierarchicalSubject><rdf:Bag><rdf:li>地点|江苏|苏州</rdf:li></rdf:Bag></lr:hierarchicalSubject>\n'
            '  </rdf:Description>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n')
    r = catalog.handle_catalog_add_root({"path": photos})
    root_id = r["root_id"]
    assert r["added"] == 2, r
    items = db.photo_query(root_id=root_id)["items"]
    by_name = {it["name"]: it for it in items}
    alpha = by_name["alpha.jpg"]
    assert alpha["title"] == "导入标题" and alpha["caption"] == "导入说明", alpha
    assert alpha["creator"] == "摄影师A" and alpha["copyright"] == "版权所有"
    assert alpha["location"] == "苏州"
    assert "地点|江苏|苏州" in alpha["keywords"] and "测试" in alpha["keywords"]
    assert "苏州" not in alpha["keywords"], "leaf deduped from dc:subject"
    assert alpha["rating"] == 5

    # 搜索新字段
    hit_title = db.photo_query(root_id=root_id, text="导入标题")["items"]
    assert [x["name"] for x in hit_title] == ["alpha.jpg"]
    hit_cap = db.photo_query(root_id=root_id, text="导入说明")["items"]
    assert [x["name"] for x in hit_cap] == ["alpha.jpg"]
    hit_loc = db.photo_query(root_id=root_id, text="苏州")["items"]
    assert any(x["name"] == "alpha.jpg" for x in hit_loc)

    # 层级父级过滤
    assert [x["name"] for x in db.photo_query(root_id=root_id, keyword="地点")["items"]] == ["alpha.jpg"]
    assert [x["name"] for x in db.photo_query(root_id=root_id, keyword="地点|江苏")["items"]] == ["alpha.jpg"]
    assert db.photo_query(root_id=root_id, keyword="地点|浙江")["items"] == []
    assert db.photo_query(root_id=root_id, keyword="地")["items"] == []

    # catalog_set_meta：改 5 字段 + `父/子` 归一化 + keywords_add
    res = catalog.handle_catalog_set_meta({
        "photo_ids": [alpha["id"]], "title": "新标题", "caption": "新说明",
        "creator": "作者乙", "copyright": "新版权", "location": "南京",
        "keywords_add": ["地点/江苏/南京", "建筑"], "keywords_remove": ["测试"],
    })
    assert res["ok"] and res["updated"] == 1 and not res["errors"], res
    it2 = db.photo_get(alpha["id"])
    assert it2["title"] == "新标题" and it2["location"] == "南京"
    assert "地点|江苏|南京" in it2["keywords"] and "建筑" in it2["keywords"]
    assert "测试" not in it2["keywords"]
    m = xmp_meta.read_meta(a)
    assert m["title"] == "新标题" and m["caption"] == "新说明"
    assert m["creator"] == "作者乙" and m["copyright"] == "新版权"
    assert m["location"] == "南京"
    assert "地点|江苏|南京" in m["hierarchical_keywords"]
    txt = open(os.path.join(photos, "alpha.xmp"), encoding="utf-8").read()
    assert "crs:Exposure2012" in txt, "crs preserved on catalog write"

    # 批量设置仅更新所选
    res2 = catalog.handle_catalog_set_meta({"photo_ids": [alpha["id"], by_name["beta.jpg"]["id"]],
                                            "location": "批量地点"})
    assert res2["updated"] == 2
    assert db.photo_get(by_name["beta.jpg"]["id"])["location"] == "批量地点"

    # 清空单个字段（空串）
    catalog.handle_catalog_set_meta({"photo_ids": [alpha["id"]], "location": ""})
    assert db.photo_get(alpha["id"])["location"] == ""

    # sync_xmp 从外部手写 XMP 回填
    with open(os.path.join(photos, "beta.xmp"), "w", encoding="utf-8") as f:
        f.write(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
            ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
            '  <rdf:Description rdf:about=""\n'
            '   xmlns:dc="http://purl.org/dc/elements/1.1/"'
            '   xmlns:lr="http://ns.adobe.com/lightroom/1.0/"'
            '   xmlns:Iptc4xmpCore="http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/">\n'
            '   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">外部标题</rdf:li></rdf:Alt></dc:title>\n'
            '   <dc:creator><rdf:Seq><rdf:li>外部作者</rdf:li></rdf:Seq></dc:creator>\n'
            '   <lr:hierarchicalSubject><rdf:Bag><rdf:li>项目|婚礼</rdf:li></rdf:Bag></lr:hierarchicalSubject>\n'
            '  </rdf:Description>\n'
            ' </rdf:RDF>\n'
            '</x:xmpmeta>\n')
    sr = catalog.handle_catalog_sync_xmp({"photo_ids": [by_name["beta.jpg"]["id"]]})
    assert sr["ok"] and sr["updated"] == 1, sr
    beta2 = db.photo_get(by_name["beta.jpg"]["id"])
    assert beta2["title"] == "外部标题" and beta2["creator"] == "外部作者"
    assert "项目|婚礼" in beta2["keywords"]
    ok("目录导入 XMP IPTC/层级、搜索、父级过滤、批量 set_meta、sync_xmp")


def main():
    test_migration()
    test_xmp_meta_roundtrip()
    test_catalog_import_and_meta()
    print(f"\n全部通过 ({PASS} 项)")


if __name__ == "__main__":
    main()
