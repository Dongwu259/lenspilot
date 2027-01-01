#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_project_package.py — 0.16.0 .lpcat 项目打包导出/导入（含预览缓存）

覆盖：
  - export_package：ZIP 结构（manifest/project.lpcat/previews）+ 校验和 + 不覆盖
  - import_package merge：edits + 预览缓存合并进新 userData；thumb_file 可用
  - merge 幂等 / 旧 edits 不覆盖新 edits
  - import_package replace：整体替换 + 旧库备份 + 缓存目录对齐包内 uid
  - 缺 blob 导出跳过；非法路径（zip-slip）/坏 schema/坏 zip 拒绝
运行：python smoke_test/test_0_16_project_package.py
"""
import json
import os
import shutil
import sys
import tempfile
import types
import zipfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_pkg_")
UD1 = os.environ["APS_USER_DATA"]

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import project_store as ps  # noqa: E402
import preview_cache as pc  # noqa: E402
import editor_render as er  # noqa: E402
import project_package as pp  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def _switch_ud(ud):
    os.environ["APS_USER_DATA"] = ud
    ps._ready.clear()
    ps._uid_cache.clear()
    pc._uid_cache.clear()


def _mk_photo(ud, name="a.jpg", seed=0):
    rs = np.random.RandomState(seed)
    arr = rs.randint(0, 255, (240, 320, 3), dtype=np.uint8)
    p = os.path.join(ud, name)
    Image.fromarray(arr).save(p, "JPEG", quality=90)
    return p


def main():
    print("== 1. 导出打包 ==")
    photo = _mk_photo(UD1, "a.jpg", 1)
    edits = {"exposure": 0.4, "point_color": [{"rgb": [62, 155, 143], "hue": 120, "sat": 0.3, "lum": 0.0, "range": 0.1}]}
    check(er.save_edits(photo, edits), "save_edits 写入 sidecar+项目库")
    img = Image.fromarray(np.random.RandomState(2).randint(0, 255, (240, 320, 3), dtype=np.uint8))
    k1 = pc.put_image(img, photo, "thumb", 512, edits)
    k2 = pc.put_image(img, photo, "preview", 1280, edits)
    st0 = pc.stats(include_other=False)
    check(bool(k1 and k2) and st0["count"] == 2, "暂存 2 条预览缓存", str(st0))

    out_zip = os.path.join(UD1, "export", "proj.zip")
    r = pp.export_package(dest_path=out_zip)
    check(r.get("ok") and os.path.isfile(out_zip), "export_package 成功", str(r))
    check(r.get("edits_count") == 1 and r.get("previews_count") == 2,
          "manifest 计数正确", str(r))
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        check("project.lpcat" in names and "manifest.json" in names
              and any(n.startswith("previews/") for n in names),
              "ZIP 结构 = manifest + project.lpcat + previews", str(sorted(names)))
        check(man.get("schema") == pp.PACKAGE_SCHEMA and man.get("schema_version") == 2
              and len(man.get("lpcat_sha256", "")) == 64, "manifest 字段完整", str(man))
        lp = zf.read("project.lpcat")
        check(lp.startswith(b"SQLite format 3"), "project.lpcat 为 SQLite 快照")
    # 默认路径 + 不覆盖
    r_def = pp.export_package()
    check(r_def.get("ok") and r_def["path"].endswith(".lpcat.zip"), "默认导出路径", str(r_def.get("path")))
    r_dup = pp.export_package(dest_path=out_zip)
    check("error" in r_dup and "已存在" in r_dup["error"], "默认不覆盖已有 zip", str(r_dup))
    r_ow = pp.export_package(dest_path=out_zip, overwrite=True)
    check(r_ow.get("ok"), "overwrite=true 允许覆盖")
    # 缺 blob 跳过
    blob_abs = pc._blob_abs(pc.get(photo, "preview", 1280, edits)[1]["blob"])
    backup_blob = blob_abs + ".bak"
    os.replace(blob_abs, backup_blob)
    r_miss = pp.export_package(dest_path=os.path.join(UD1, "export", "miss.zip"))
    check(r_miss.get("ok") and r_miss.get("skipped_missing_blobs") == 1
          and r_miss.get("previews_count") == 1, "缺 blob 导出跳过并计数", str(r_miss))
    os.replace(backup_blob, blob_abs)

    print("== 2. merge 导入到新 userData ==")
    UD2 = os.path.join(tempfile.mkdtemp(prefix="lp016_pkg2_"), "ud")
    os.makedirs(UD2, exist_ok=True)
    _switch_ud(UD2)
    r2 = pp.import_package(out_zip, mode="merge")
    check(r2.get("ok") and r2.get("edits_added") == 1, "merge 导入 edits", str(r2))
    check(ps.get_raw_edits(photo) == edits, "导入后可按原路径读回 edits")
    st2 = pc.stats(include_other=False)
    check(st2["count"] >= 2 and r2.get("previews_imported") == 2,
          "merge 导入预览缓存", str(st2))
    check(bool(pc.thumb_file(photo)), "导入的缩略图 cache 命中 thumb_file")
    # 导入后以新 sidecar 缺失状态读取（load_edits 回退项目库）
    er.load_edits.__globals__  # noop
    got = er.load_edits(photo)
    check(abs(float(got.get("exposure", 0)) - 0.4) < 1e-9 and got.get("point_color"),
          "load_edits 回退项目库读到导入数据", str({k: got.get(k) for k in ("exposure", "point_color")}))
    r2b = pp.import_package(out_zip, mode="merge")
    check(r2b.get("ok") and r2b.get("edits_added") == 0 and r2b.get("edits_skipped") == 1,
          "merge 第二次幂等跳过旧 edits", str(r2b))
    # 修改当前 edits 更新（updated_at 更新）→ 导入不应覆盖
    # 注意：只改当前 UD2 项目库，不触碰 UD1 源 sidecar（否则后面 replace 校验会读到新 edits）
    newer = {"exposure": 1.1}
    ps.put_edits(photo, newer)
    r2c = pp.import_package(out_zip, mode="merge")
    check(r2c.get("ok") and r2c.get("edits_skipped") >= 1 and ps.get_raw_edits(photo) == newer,
          "本地较新 edits 不被包内旧 edits 覆盖", str(r2c))

    print("== 3. replace 导入 ==")
    UD3 = os.path.join(tempfile.mkdtemp(prefix="lp016_pkg3_"), "ud")
    os.makedirs(UD3, exist_ok=True)
    _switch_ud(UD3)
    p3 = _mk_photo(UD3, "local.jpg", 3)
    er.save_edits(p3, {"exposure": -0.5})
    check(len(ps.list_paths()) == 1, "UD3 初始 1 条本地 edit")
    r3 = pp.import_package(out_zip, mode="replace")
    check(r3.get("ok") and r3.get("backup_path") and os.path.isfile(r3["backup_path"]),
          "replace 导入并备份旧库", str({k: r3.get(k) for k in ("ok", "backup_path")}))
    paths3 = ps.list_paths()
    check(paths3 == [photo] and ps.get_raw_edits(photo) == edits and p3 not in paths3,
          "replace 后项目库=包内内容", str(paths3))
    check(pc.stats(include_other=False)["count"] >= 2 and bool(pc.thumb_file(photo)),
          "replace 导入预览到包内 uid 命名空间", str(pc.stats(include_other=False)))

    print("== 4. 非法包拒绝 ==")
    bad = os.path.join(UD3, "bad.zip")
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"schema": pp.PACKAGE_SCHEMA, "schema_version": 2}))
        zf.writestr("project.lpcat", b"not a db")
    check("error" in pp.import_package(bad), "坏 project.lpcat 拒绝", str(pp.import_package(bad)))
    slip = os.path.join(UD3, "slip.zip")
    with zipfile.ZipFile(slip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"schema": pp.PACKAGE_SCHEMA, "schema_version": 2}))
        zf.writestr("project.lpcat", b"x")
        zf.writestr("../evil.txt", b"boom")
    rs = pp.import_package(slip)
    check("error" in rs and "非法" in rs["error"] and not os.path.exists(os.path.join(UD3, "..", "evil.txt")),
          "zip-slip 路径拒绝且不写盘", str(rs))
    old = os.path.join(UD3, "old.zip")
    with zipfile.ZipFile(old, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"schema": "other.v0", "schema_version": 2}))
        zf.writestr("project.lpcat", b"x")
    check("error" in pp.import_package(old), "未知 schema 拒绝")
    check("error" in pp.import_package(os.path.join(UD3, "nope.zip")), "不存在文件报错")
    notzip = os.path.join(UD3, "notzip.zip")
    with open(notzip, "w") as f:
        f.write("hello")
    check("error" in pp.import_package(notzip), "非 ZIP 文件拒绝")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 PROJECT PACKAGE TEST PASSED")


if __name__ == "__main__":
    main()
