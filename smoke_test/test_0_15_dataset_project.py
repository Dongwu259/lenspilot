#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_15_dataset_project.py — 中央项目库文件 (.lpcat) + 标记数据集导出

覆盖：
  - save_edits 同时写 sidecar 与项目库；load_edits sidecar 缺失/损坏回退项目库
  - reset_edits / 全部默认值删除项目库行；has_edits；project_status/project_sync
  - 目录改名迁移项目库行（catalog_rename_photo 集成）
  - export_annotation_dataset：manifest.jsonl/dataset.json/sidecar 复制/原图复制/
    来源 sidecar|project/筛选无编辑/overwrite/显式 paths/include_unannotated/默认项目库
"""
import json
import os
import shutil
import sys
import tempfile
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp015_project_")
os.environ.pop("LP_PROJECT_FILE", None)

svc = types.ModuleType("service")
_svc_handlers = {}
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda n, h: _svc_handlers.__setitem__(n, h)
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import editor_render as er  # noqa: E402
import photo_editor as pe  # noqa: E402
import project_store as ps  # noqa: E402
import annotation_dataset as ad  # noqa: E402
import catalog  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK]", name, detail)
    else:
        FAIL += 1
        print("  [FAIL]", name, detail)


def make_jpg(path, color=(120, 100, 80), exif=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", (80, 60), color)
    if exif:
        ex = Image.Exif()
        ex[271] = "TestMake"; ex[272] = "TestModel"
        ex[36867] = "2026:12:31 10:20:30"; ex[36868] = "2026:12:31 10:20:30"
        im.save(path, "JPEG", quality=92, exif=ex)
    else:
        im.save(path, "JPEG", quality=92)
    return path


def main():
    tmp = tempfile.mkdtemp(prefix="lp015_dataset_case_")
    photos = os.path.join(tmp, "photos")
    a = make_jpg(os.path.join(photos, "a.jpg"), (120, 100, 80))
    b = make_jpg(os.path.join(photos, "sub", "b.jpg"), (60, 140, 90))
    c = make_jpg(os.path.join(photos, "sub", "c.jpg"), (90, 90, 160))

    # 1) 项目库基础 + save/load fallback
    st = ps.stats()
    check(st["path"].endswith("project.lpcat") and not st["exists"],
          "项目库路径与初始状态", st["path"])
    edits_a = {"exposure": 0.5, "curves": {"rgb": [[0, 0], [128, 140], [255, 255]]}}
    check(er.save_edits(a, edits_a), "save_edits 成功")
    check(os.path.isfile(a + ".edit.json") and ps.has_edits(a)
          and ps.get_raw_edits(a) == edits_a, "sidecar + 项目库双写")
    st = ps.stats()
    check(st["exists"] and st["edit_count"] == 1 and st["schema_version"] == 2,
          "project_status 统计", str({k: st[k] for k in ("edit_count", "schema_version", "size_bytes")}))
    # 删除 sidecar → load_edits 回退项目库
    os.remove(a + ".edit.json")
    loaded = er.load_edits(a)
    check(loaded["exposure"] == 0.5 and loaded["curves"] == edits_a["curves"]
          and loaded["contrast"] == 1.0, "sidecar 缺失时 load_edits 回退项目库")
    check(er.has_edits(a), "has_edits 回退项目库")
    # 损坏 sidecar → 回退项目库
    open(a + ".edit.json", "w").write("{broken")
    loaded2 = er.load_edits(a)
    check(loaded2["exposure"] == 0.5, "损坏 sidecar 回退项目库")
    os.remove(a + ".edit.json")

    # 2) 全部默认 / reset 清理项目库
    er.save_edits(a, dict(er.DEFAULT_EDITS))
    check(not ps.has_edits(a) and not os.path.exists(a + ".edit.json"),
          "全部默认值清除 sidecar 与项目库行")
    er.save_edits(a, edits_a)
    r = pe.handle_reset_edits({"path": a})
    check(r.get("ok") and not ps.has_edits(a), "reset_edits 清除项目库行")

    # 3) project_sync 从 sidecar 重建
    er.save_edits(a, edits_a)
    ps.delete_edits(a)          # 只保留 sidecar
    check(not ps.has_edits(a), "清理项目库行用于 sync 测试")
    r = ps.handle_project_sync({"source_dir": photos})
    check(r.get("ok") and r.get("updated", 0) >= 1 and ps.get_raw_edits(a) == edits_a,
          "project_sync 从 sidecar 重建", str(r))
    rs = ps.handle_project_status({})
    check(rs.get("ok") and rs.get("edit_count", 0) >= 1, "project_status 命令")

    # 4) 中央项目库独有编辑（无 sidecar）
    edits_c = {"whites": 0.3, "defringe": {"purple": 40, "green": 0}}
    ps.put_edits(c, edits_c)
    check(os.path.isfile(c) and not os.path.exists(c + ".edit.json")
          and ps.get_raw_edits(c) == edits_c, "项目库独有编辑（c）")

    # 5) 目录改名迁移项目库行（catalog_rename_photo）
    rroot = catalog.handle_catalog_add_root({"path": photos})
    check(rroot.get("added", 0) == 3, "目录导入 3 张", str(rroot)[:100])
    item_a = None
    try:
        import catalog_db as db
        item_a = db.photo_get_by_path(a)
    except Exception:
        pass
    if item_a:
        ren = catalog.handle_catalog_rename_photo({"photo_id": item_a["id"], "new_name": "a_ren.jpg"})
        new_a = os.path.join(photos, "a_ren.jpg")
        check(ren.get("ok") and os.path.isfile(new_a) and ps.has_edits(new_a)
              and not ps.has_edits(a), "目录改名迁移项目库行", str(ren.get("errors")))
        # 后续用 new_a 作为 a
        a = new_a
    else:
        print("  [SKIP] 目录改名迁移（无法读取目录条目）")

    # 6) 标注数据集导出（source_dir，含 sidecar 复制 + 原图复制）
    dest = os.path.join(tmp, "dataset")
    r = ad.handle_export_annotation_dataset({
        "source_dir": photos, "dest_dir": dest,
        "include_images": True, "include_sidecars": True,
        "include_metadata": True,
    })
    check(r.get("ok") and not r.get("errors") and r.get("exported") == 2
          and r.get("with_edits") == 2, "导出标记数据集（a + c，跳过 b）", str(r))
    man = os.path.join(dest, "manifest.jsonl")
    lines = [json.loads(x) for x in open(man, encoding="utf-8") if x.strip()]
    names = sorted(x["name"] for x in lines)
    check(names == ["a_ren.jpg" if os.path.basename(a) == "a_ren.jpg" else "a.jpg", "c.jpg"]
          or set(names) == {os.path.basename(a), "c.jpg"}, "manifest 含已标注照片", str(names))
    by_name = {x["name"]: x for x in lines}
    ra = by_name.get(os.path.basename(a))
    rc = by_name.get("c.jpg")
    check(bool(ra and rc), "manifest 两条记录")
    if ra and rc:
        check(ra["schema"] == ad.DATASET_SCHEMA and ra["source"] == "sidecar"
              and ra["edits_raw"] == edits_a and ra["edits"]["exposure"] == 0.5
              and ra["edits"]["contrast"] == 1.0, "a 记录（sidecar + 完整 edits）")
        check(rc["source"] == "project" and rc["edits_raw"] == edits_c
              and rc["edits"]["whites"] == 0.3, "c 记录（项目库来源）")
        check(ra.get("copied", {}).get("image") and rc.get("copied", {}).get("sidecar")
              and os.path.isfile(os.path.join(dest, "sidecars", "sub", "c.jpg.edit.json")),
              "复制原图与 sidecar", str(ra.get("copied")))
        check(ra.get("metadata", {}).get("camera") == "TestMake TestModel",
              "metadata 包含 EXIF 相机", str(ra.get("metadata")))
        check(ra.get("edits_hash") and len(ra["edits_hash"]) == 40, "edits_hash")
    ds = json.load(open(os.path.join(dest, "dataset.json"), encoding="utf-8"))
    check(ds["schema"] == ad.DATASET_SCHEMA and ds["exported"] == 2
          and ds["with_edits"] == 2, "dataset.json 元信息", str({k: ds.get(k) for k in ("exported", "with_edits")}))

    # 7) overwrite 保护
    r2 = ad.handle_export_annotation_dataset({"source_dir": photos, "dest_dir": dest})
    check("error" in r2, "已有 manifest 默认拒绝覆盖", str(r2))
    r3 = ad.handle_export_annotation_dataset({"source_dir": photos, "dest_dir": dest,
                                              "overwrite": True, "include_metadata": False})
    check(r3.get("ok") and r3.get("exported") == 2, "overwrite=true 覆盖导出")

    # 8) 显式 paths + include_unannotated
    dest2 = os.path.join(tmp, "dataset2")
    r4 = ad.handle_export_annotation_dataset({
        "paths": [a, b, c], "dest_dir": dest2, "include_unannotated": True,
        "include_metadata": False, "include_images": False, "include_sidecars": False,
    })
    lines2 = [json.loads(x) for x in open(os.path.join(dest2, "manifest.jsonl"), encoding="utf-8") if x.strip()]
    rb = next((x for x in lines2 if x["name"] == "b.jpg"), None)
    check(r4.get("ok") and r4.get("exported") == 3 and rb is not None
          and rb["has_edits"] is False and rb["source"] == "none"
          and rb["edits"]["exposure"] == 0.0, "显式 paths + include_unannotated", str(r4))

    # 9) 默认（无 paths/source_dir）从项目库导出
    dest3 = os.path.join(tmp, "dataset3")
    r5 = ad.handle_export_annotation_dataset({"dest_dir": dest3, "include_metadata": False,
                                              "include_images": False, "include_sidecars": False})
    lines3 = [json.loads(x) for x in open(os.path.join(dest3, "manifest.jsonl"), encoding="utf-8") if x.strip()]
    check(r5.get("ok") and len(lines3) >= 2 and all(x["has_edits"] for x in lines3),
          "默认来源项目库导出", str([x["name"] for x in lines3]))

    # 10) 错误路径
    check("error" in ad.handle_export_annotation_dataset({}), "缺 dest_dir 报错")
    check("error" in ad.handle_export_annotation_dataset({"source_dir": photos, "dest_dir": a}),
          "dest_dir 为文件报错")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
