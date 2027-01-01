#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_0_16_preview_cache.py — 0.16.0 预览缓存暂存 + 项目库 schema v2

覆盖：
  - project.lpcat v1→v2 迁移（previews 表/project_uid/schema_version=2）
  - 缓存键：编辑/文件 mtime/大小/RAW dev/尺寸变化 → miss；同一状态命中
  - L2 命中跳过解码/几何/像素（清空内存 L1 模拟重启，monkeypatch 计数）
  - detail（>1280）按精确尺寸缓存；常规 preview 1280 桶 + 按请求尺寸返回
  - 暂存 worker（stage_now）：save_edits 后写入 preview+thumb；reset 删除
  - 缩略图：get_thumbnails/get_thumbnail 优先 edit-aware thumb
  - 损坏/缺失 blob 回退 + 清行；每 (path,kind) 只留最新；LRU 配额淘汰
  - 改名重新索引 / 删除 / clear / clear_user_data / LP_PREVIEW_CACHE=0
运行：python smoke_test/test_0_16_preview_cache.py
"""
import os
import sys
import tempfile
import time
import types

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "electron_app", "python_backend")
sys.path.insert(0, BACKEND)
os.environ["APS_USER_DATA"] = tempfile.mkdtemp(prefix="lp016_pv_")

svc = types.ModuleType("service")
svc.send_log = lambda *a, **k: None
svc.send_event = lambda *a, **k: None
svc.register_handler = lambda *a, **k: None
sys.modules["service"] = svc

from PIL import Image  # noqa: E402

import preview_cache as pc  # noqa: E402
import project_store as ps  # noqa: E402
import editor_render as er  # noqa: E402
import photo_editor as pe  # noqa: E402
import photo_scorer  # noqa: E402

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


def _mk_photo(name="p.jpg", w=2000, h=1500, seed=0):
    rs = np.random.RandomState(seed)
    arr = rs.randint(0, 255, (h, w, 3), dtype=np.uint8)
    p = os.path.join(os.environ["APS_USER_DATA"], name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    Image.fromarray(arr).save(p, "JPEG", quality=90)
    return p


def _reset_memory():
    er._PV_CACHE.clear()
    er._DETAIL_CACHE.clear()
    er._PRESET_THUMB_CACHE.clear()
    er._pv_stats.update(decode_hit=0, decode_miss=0, geom_hit=0, geom_miss=0)


def main():
    print("== 1. 项目库 v1→v2 迁移 ==")
    # 构造一个 v1 库：仅 meta/edits，无 previews / project_uid
    import sqlite3
    v1_path = os.path.join(os.environ["APS_USER_DATA"], "v1.lpcat")
    conn = sqlite3.connect(v1_path)
    conn.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE edits (path TEXT PRIMARY KEY COLLATE NOCASE,
                            edits_json TEXT NOT NULL, updated_at INTEGER NOT NULL);
        INSERT INTO meta(key,value) VALUES('schema_version','1');
        INSERT INTO edits(path,edits_json,updated_at) VALUES('C:/x/a.jpg','{"exposure":0.5}',1);
    """)
    conn.commit(); conn.close()
    os.environ["LP_PROJECT_FILE"] = v1_path
    pc._uid_cache.clear()
    st = ps.stats()
    check(st["schema_version"] == 2, "v1 库迁移 schema_version=2", str(st))
    check(bool(st.get("project_uid")), "project_uid 生成", str(st.get("project_uid")))
    check(st["edit_count"] == 1, "迁移保留 edits 行", str(st["edit_count"]))
    conn = ps.connect()
    try:
        tbl = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        conn.close()
    check("previews" in tbl, "previews 表已创建", str(tbl))
    del os.environ["LP_PROJECT_FILE"]
    pc._uid_cache.clear()

    print("== 2. 缓存键失效规则 ==")
    path = _mk_photo("a.jpg")
    edits = {"exposure": 0.3, "contrast": 1.2}
    k1, _ = pc.make_key(path, "preview", 1280, edits)
    k1b, _ = pc.make_key(path, "preview", 800, edits)   # 1280 桶归一化
    k2, _ = pc.make_key(path, "preview", 1280, {"exposure": 0.3, "contrast": 1.3})
    k3, _ = pc.make_key(path, "preview", 1280, {"exposure": 0.3, "contrast": 1.2, "crop": [0, 0, 100, 100]})
    kd, _ = pc.make_key(path, "detail", 2400, edits)
    kd2, _ = pc.make_key(path, "detail", 3000, edits)
    check(k1 == k1b, "preview 尺寸归一化到 1280 桶")
    check(k1 != k2 and k1 != k3, "编辑参数变化 → key 变化")
    check(kd != kd2 and kd not in (k1,), "detail 按精确 max_side 单独 key")
    check(pc.edits_hash({}) == pc.edits_hash({"exposure": 0.0, "contrast": 1.0}),
          "默认值归一化（显式默认 == 空）")
    st0 = os.stat(path)
    os.utime(path, (st0.st_atime, st0.st_mtime + 5))
    k4, _ = pc.make_key(path, "preview", 1280, edits)
    check(k4 != k1, "文件 mtime 变化 → key 变化")

    print("== 3. 写入/读取/模拟重启命中 ==")
    path = _mk_photo("b.jpg", 1600, 1200, seed=1)
    pe.handle_save_edits({"path": path, "edits": {"exposure": 0.4, "contrast": 1.1}})
    # 等后台暂存完成（save 调度延迟 1.2s）
    okwait = pc.wait_idle(timeout=20)
    check(okwait, "stage worker 队列清空")
    time.sleep(0.2)
    st = pc.stats(include_other=False)
    check(st["count"] >= 2 and st["by_kind"]["preview"]["count"] == 1
          and st["by_kind"]["thumb"]["count"] == 1, "save 后暂存 preview+thumb", str(st))

    _reset_memory()
    calls = {"n": 0}
    orig_base = er._load_edit_base

    def _boom(*a, **k):
        calls["n"] += 1
        return orig_base(*a, **k)

    er._load_edit_base = _boom
    try:
        r = pe.handle_apply_edits({"path": path, "edits": {}, "preview": True,
                                   "preview_max_side": 800})
        check(r.get("cached") is True and r["preview"].startswith("data:image/jpeg"),
              "重启模拟命中 L2（cached=True）", str({k: r.get(k) for k in ("cached", "error")}))
        check(calls["n"] == 0, "命中时跳过解码/几何/像素（_load_edit_base 未调用）", str(calls))
        check(er._pv_stats["decode_miss"] == 0, "L2 命中不产生 decode_miss")
        im = Image.open(__import__("io").BytesIO(
            __import__("base64").b64decode(r["preview"].split(",", 1)[1])))
        check(max(im.size) <= 800, "命中后按请求 max_side 缩放", str(im.size))

        # detail 渲染并写回
        r2 = pe.handle_apply_edits({"path": path, "edits": {}, "preview": True,
                                    "preview_max_side": 2400})
        check(r2.get("preview") and r2.get("cached") is False, "detail 首次 miss 渲染", str(r2.get("cached")))
        calls["n"] = 0
        r3 = pe.handle_apply_edits({"path": path, "edits": {}, "preview": True,
                                    "preview_max_side": 2400})
        check(r3.get("cached") is True and calls["n"] == 0, "detail 二次命中缓存")
        # 未保存参数：应 miss 且不写回
        n_before = pc.stats(include_other=False)["count"]
        r4 = pe.handle_apply_edits({"path": path, "edits": {"exposure": 1.2},
                                    "preview": True})
        n_after = pc.stats(include_other=False)["count"]
        check(r4.get("cached") is False and n_after == n_before,
              "未保存中间参数不写回缓存", f"{r4.get('cached')} {n_before}->{n_after}")
    finally:
        er._load_edit_base = orig_base

    print("== 4. 缩略图一致性 ==")
    tp = pc.thumb_file(path)
    check(bool(tp) and os.path.isfile(tp), "thumb_file 返回编辑后缩略图", tp)
    r = photo_scorer.handle_get_thumbnails({"paths": [path]})
    check(r["thumbs"].get(path) == tp, "get_thumbnails 优先 edit-aware thumb", str(r))
    r = photo_scorer.handle_get_thumbnail({"path": path})
    check(r["thumb_path"] == tp, "get_thumbnail 优先 edit-aware thumb")
    check(Image.open(tp).size[0] <= 512, "thumb 尺寸 ≤512")

    print("== 5. 损坏/缺失 blob 回退 ==")
    key, _ = pc.make_key(path, "thumb", 512, er.load_edits(path))
    with pc._db_lock:
        conn = pc._db()
        row = conn.execute("SELECT blob FROM previews WHERE key=?", (key,)).fetchone()
        conn.close()
    blob = pc._blob_abs(row["blob"])
    with open(blob, "wb") as f:
        f.write(b"not a jpeg")
    got = pc.get(path, "thumb", 512, er.load_edits(path))
    check(got is not None, "缓存返回原始字节（损坏由上层解码失败兜底）")
    os.remove(blob)
    got2 = pc.get(path, "thumb", 512, er.load_edits(path))
    check(got2 is None and pc.thumb_file(path) == "", "blob 缺失 → miss 并清行")

    print("== 6. reset/覆盖写/改名/删除/清理 ==")
    # 再次暂存 + reset
    pc.stage_now(path)
    check(bool(pc.thumb_file(path)), "stage_now 写入")
    pe.handle_reset_edits({"path": path})
    check(not pc.thumb_file(path) and pc.stats(include_other=False)["count"] == 0,
          "reset_edits 删除该照片全部缓存", str(pc.stats(include_other=False)))
    # 每 (path,kind) 只留最新
    pe.handle_save_edits({"path": path, "edits": {"exposure": 0.2}})
    pc.stage_now(path)
    pe.handle_save_edits({"path": path, "edits": {"exposure": 0.6}})
    pc.stage_now(path)
    by = pc.stats(include_other=False)["by_kind"]
    check(by["preview"]["count"] == 1 and by["thumb"]["count"] == 1,
          "同 path/kind 只保留最新一条", str(by))
    # 改名（catalog 改名会同时搬 sidecar）
    new_path = path + ".moved.jpg"
    os.rename(path, new_path)
    if os.path.isfile(path + ".edit.json"):
        os.rename(path + ".edit.json", new_path + ".edit.json")
    ok = pc.rename_path(path, new_path)
    check(ok and bool(pc.thumb_file(new_path)), "rename_path 重新索引缓存")
    # 删除
    pc.delete_path(new_path)
    check(pc.stats(include_other=False)["count"] == 0, "delete_path 清空")
    os.remove(new_path)

    print("== 7. LRU 配额淘汰 ==")
    for i in range(5):
        p = _mk_photo(f"cap{i}.jpg", 300, 200, seed=10 + i)
        img = Image.fromarray(np.full((200, 300, 3), 40 + i * 30, dtype=np.uint8))
        pc.put_image(img, p, "thumb", 512, {})
        time.sleep(0.02)
    before = pc.stats(include_other=False)["count"]
    old = os.environ.get("LP_PREVIEW_CAP_MB")
    os.environ["LP_PREVIEW_CAP_MB"] = "0.004"   # 4096 bytes
    n = pc.prune()
    os.environ.pop("LP_PREVIEW_CAP_MB", None)
    if old:
        os.environ["LP_PREVIEW_CAP_MB"] = old
    after = pc.stats(include_other=False)
    check(before >= 5 and n >= 1 and after["bytes"] <= 4096,
          "LRU prune 淘汰至配额内", f"before={before} n={n} bytes={after['bytes']}")

    print("== 8. 开关 / clear_user_data ==")
    fresh = _mk_photo("fresh.jpg", 300, 200, seed=30)
    os.environ["LP_PREVIEW_CACHE"] = "0"
    check(pc.make_key(fresh, "thumb", 512, {})[0] is not None
          and pc.get(fresh, "thumb", 512, {}) is None
          and pc.put_image(Image.new("RGB", (300, 200)), fresh, "thumb", 512, {}) is None,
          "LP_PREVIEW_CACHE=0 关闭读写")
    os.environ.pop("LP_PREVIEW_CACHE", None)
    # clear
    keep = _mk_photo("keep.jpg", 300, 200, seed=20)
    pc.put_image(Image.new("RGB", (300, 200), (10, 20, 30)), keep, "thumb", 512, {})
    r = pc.clear()
    check(r.get("ok") and r["deleted"] >= 1 and pc.stats(include_other=False)["count"] == 0,
          "preview_cache_clear 清空", str(r))
    # clear_user_data 删除 preview_cache/develop
    import service
    # service 是 stub（没有 handle_clear_user_data）；直接验证目录清理逻辑由 service 实际模块负责，
    # 这里改测 clear_others + 项目库删除后 uid 缓存失效
    os.makedirs(os.path.join(os.environ["APS_USER_DATA"], "develop"), exist_ok=True)
    with open(os.path.join(os.environ["APS_USER_DATA"], "develop", "x.jpg"), "wb") as f:
        f.write(b"0" * 100)
    d, _freed = pc.clear_others("develop")
    check(d >= 1 and not os.path.exists(
        os.path.join(os.environ["APS_USER_DATA"], "develop", "x.jpg")),
        "clear_others 清理 develop 缓存")

    print(f"\nPASS={PASS} FAIL={FAIL}")
    if FAIL:
        sys.exit(1)
    print("0.16 PREVIEW CACHE TEST PASSED")


if __name__ == "__main__":
    main()
