"""project_package.py — 0.16.0 `.lpcat` 项目打包导出 / 导入（含预览缓存）

把中央项目库与暂存的编辑预览打成单个 ZIP（换机 / 交付 / 归档 / 标注交付）：
  manifest.json    schema=lenspilot.project.package.v1 / created_at / project_uid /
                   schema_version / edits_count / previews_count / lpcat_sha256
  project.lpcat    SQLite 项目库一致性快照（sqlite backup API，含 edits/previews）
  previews/<2hex>/<key>.jpg   仅被 previews 表引用的现存预览缓存实体

导入：
  mode="merge"（默认）  把包内 edits（较新 updated_at 覆盖）与预览缓存合并进当前项目库；
                        预览 blobs 写入当前 project_uid 缓存目录。
  mode="replace"        备份当前 project.lpcat 后整体替换为包内项目库（保留原 project_uid
                        命名空间的预览缓存目录，导入 blobs 写入包内 uid 命名空间）。

安全：只接受上述白名单路径（拒绝绝对路径 / `..` / 符号链接 / 非白名单条目），
限制解压总大小；损坏/不兼容包返回错误不落盘。绝不覆盖已有 dest 除非 overwrite=true。
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

PACKAGE_SCHEMA = "lenspilot.project.package.v1"
_BLOB_RE = re.compile(r"^[0-9a-f]{2}/[0-9a-f]{40}\.jpg$")
_MAX_TOTAL_BYTES = 8 * 1024 * 1024 * 1024


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_export_path():
    ts = time.strftime("%Y%m%d-%H%M%S")
    return os.path.join(get_user_data_dir(), f"LensPilot-project-{ts}.lpcat.zip")


def _valid_member(name):
    if not isinstance(name, str) or not name or "\\" in name:
        return False
    if name.startswith("/") or name.startswith("..") or "/../" in name or name == "..":
        return False
    if name in ("manifest.json", "project.lpcat"):
        return True
    if name.startswith("previews/"):
        return bool(_BLOB_RE.match(name[len("previews/"):]))
    return False


def export_package(dest_path=None, overwrite=False):
    """打包当前项目库 + 预览缓存 → ZIP。返回结果 dict。"""
    import project_store
    db_path = project_store.project_path()
    if not os.path.isfile(db_path):
        return {"error": "项目库不存在（先保存编辑生成 project.lpcat 后再导出）"}
    dest = os.path.abspath(str(dest_path or "").strip() or _default_export_path())
    if not dest.lower().endswith(".zip"):
        dest += ".zip"
    if os.path.exists(dest) and not overwrite:
        return {"error": f"目标文件已存在（设置 overwrite=true 覆盖）: {dest}"}
    tmp_dir = tempfile.mkdtemp(prefix="lp_pkg_")
    tmp_zip = dest + f".{os.getpid()}.tmp"
    try:
        # 1) 一致性快照（sqlite backup API）
        snap = os.path.join(tmp_dir, "project.lpcat")
        src = sqlite3.connect(db_path, timeout=10)
        src.row_factory = sqlite3.Row
        try:
            dst = sqlite3.connect(snap)
            try:
                src.backup(dst)
            finally:
                dst.close()
            rows = []
            try:
                rows = [dict(r) for r in src.execute(
                    "SELECT key, path, kind, max_side, edits_hash, dev_hash, src_mtime, "
                    "src_size, width, height, bytes, blob, render_ver, created_at, "
                    "last_used_at, hits FROM previews").fetchall()]
            except sqlite3.Error:
                rows = []
            meta = {}
            try:
                meta = {r[0]: r[1] for r in src.execute(
                    "SELECT key, value FROM meta").fetchall()}
            except sqlite3.Error:
                meta = {}
            edits_count = 0
            try:
                edits_count = int(src.execute(
                    "SELECT COUNT(*) FROM edits").fetchone()[0])
            except sqlite3.Error:
                edits_count = 0
        finally:
            src.close()
        # 2) 预览 blob 定位（当前 project_uid 缓存目录）
        import preview_cache
        cache_base = preview_cache.cache_dir()
        blobs = []
        skipped = 0
        for r in rows:
            rel = r.get("blob") or ""
            if not _BLOB_RE.match(rel):
                skipped += 1
                continue
            fp = os.path.join(cache_base, rel)
            if os.path.isfile(fp):
                blobs.append((rel, fp, int(r.get("bytes") or os.path.getsize(fp))))
            else:
                skipped += 1
        previews_bytes = sum(b[2] for b in blobs)
        manifest = {
            "schema": PACKAGE_SCHEMA,
            "created_at": int(time.time()),
            "project_uid": meta.get("project_uid") or project_store.project_uid(),
            "schema_version": int(meta.get("schema_version") or project_store.SCHEMA_VERSION),
            "edits_count": edits_count,
            "previews_count": len(blobs),
            "previews_bytes": previews_bytes,
            "lpcat_sha256": _sha256_file(snap),
        }
        # 3) ZIP（manifest/lpcat 压缩，JPEG 存储）
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with zipfile.ZipFile(tmp_zip, "w", allowZip64=True) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2),
                        compress_type=zipfile.ZIP_DEFLATED)
            zf.write(snap, "project.lpcat", compress_type=zipfile.ZIP_DEFLATED)
            for rel, fp, _sz in blobs:
                zf.write(fp, "previews/" + rel, compress_type=zipfile.ZIP_STORED)
        os.replace(tmp_zip, dest)
        return {
            "ok": True, "path": dest, "bytes": os.path.getsize(dest),
            "edits_count": edits_count, "previews_count": len(blobs),
            "previews_bytes": previews_bytes, "skipped_missing_blobs": skipped,
            "project_uid": manifest["project_uid"],
            "schema_version": manifest["schema_version"],
        }
    except Exception as e:
        try:
            if os.path.exists(tmp_zip):
                os.remove(tmp_zip)
        except OSError:
            pass
        send_log(f"project_export_package failed: {e}", "warn")
        return {"error": f"项目打包失败: {e}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _validate_import_zip(zf):
    """校验包结构；返回 (manifest, lpcat_member, preview_members) 或抛 ValueError。"""
    names = zf.namelist()
    if len(names) > 50000:
        raise ValueError("包内条目过多")
    total = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        if not _valid_member(info.filename):
            raise ValueError(f"包内含非法路径: {info.filename[:80]}")
        if info.file_size > _MAX_TOTAL_BYTES:
            raise ValueError("包内单文件过大")
        total += int(info.file_size)
    if total > _MAX_TOTAL_BYTES:
        raise ValueError("包解压后总大小超过上限")
    if "manifest.json" not in names or "project.lpcat" not in names:
        raise ValueError("不是有效的 LensPilot 项目包（缺少 manifest.json/project.lpcat）")
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except Exception as e:
        raise ValueError(f"manifest.json 解析失败: {e}")
    if manifest.get("schema") != PACKAGE_SCHEMA:
        raise ValueError(f"不支持的项目包版本: {manifest.get('schema')}")
    try:
        ver = int(manifest.get("schema_version") or 0)
    except (TypeError, ValueError):
        ver = 0
    if ver > 2:
        raise ValueError(f"项目库版本过新（schema_version={ver}，当前支持 2）")
    previews = []
    for name in names:
        if name.startswith("previews/") and not name.endswith("/"):
            rel = name[len("previews/"):]
            if not _BLOB_RE.match(rel):
                raise ValueError(f"非法预览条目: {name[:100]}")
            previews.append((name, rel))
    return manifest, "project.lpcat", previews


def import_package(zip_path, mode="merge", overwrite=False):
    """导入项目包。mode: merge（默认）| replace。返回结果 dict。"""
    import project_store
    import preview_cache
    src_zip = os.path.abspath(str(zip_path or "").strip())
    if not src_zip or not os.path.isfile(src_zip):
        return {"error": f"项目包不存在: {zip_path}"}
    mode = str(mode or "merge").strip().lower()
    if mode not in ("merge", "replace"):
        return {"error": "mode 仅支持 merge / replace"}
    tmp_dir = tempfile.mkdtemp(prefix="lp_pkg_in_")
    try:
        with zipfile.ZipFile(src_zip, "r") as zf:
            manifest, _lp_member, previews = _validate_import_zip(zf)
            # 仅解压白名单条目
            lp_tmp = os.path.join(tmp_dir, "project.lpcat")
            with zf.open("project.lpcat") as fsrc, open(lp_tmp, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
            exp_sha = manifest.get("lpcat_sha256")
            if exp_sha and _sha256_file(lp_tmp) != exp_sha:
                raise ValueError("project.lpcat 校验和不匹配（包损坏）")
            blob_dir = os.path.join(tmp_dir, "previews")
            for name, rel in previews:
                dstp = os.path.join(blob_dir, rel)
                os.makedirs(os.path.dirname(dstp), exist_ok=True)
                with zf.open(name) as fsrc, open(dstp, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
        # 校验导入库结构
        iconn = sqlite3.connect(lp_tmp)
        iconn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in iconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "edits" not in tables or "meta" not in tables:
                raise ValueError("project.lpcat 缺少 meta/edits 表")
            imeta = {}
            try:
                imeta = {r[0]: r[1] for r in iconn.execute(
                    "SELECT key, value FROM meta").fetchall()}
            except sqlite3.Error:
                pass
            imported_uid = imeta.get("project_uid") or manifest.get("project_uid") or ""
            imp_edits = []
            try:
                imp_edits = [dict(r) for r in iconn.execute(
                    "SELECT path, edits_json, updated_at FROM edits").fetchall()]
            except sqlite3.Error:
                imp_edits = []
            imp_previews = []
            if "previews" in tables:
                imp_previews = [dict(r) for r in iconn.execute(
                    "SELECT key, path, kind, max_side, edits_hash, dev_hash, src_mtime, "
                    "src_size, width, height, bytes, blob, render_ver, created_at, "
                    "last_used_at, hits FROM previews").fetchall()]
        finally:
            iconn.close()
        if mode == "replace":
            res = _import_replace(lp_tmp, manifest, imported_uid, previews, blob_dir,
                                  imp_edits, imp_previews, overwrite)
        else:
            res = _import_merge(lp_tmp, imp_edits, imp_previews, previews, blob_dir,
                                imported_uid)
        res["mode"] = mode
        res["manifest_edits"] = manifest.get("edits_count")
        res["manifest_previews"] = manifest.get("previews_count")
        return res
    except ValueError as e:
        return {"error": str(e)}
    except zipfile.BadZipFile:
        return {"error": "不是有效的 ZIP 项目包"}
    except Exception as e:
        send_log(f"project_import_package failed: {e}", "warn")
        return {"error": f"项目导入失败: {e}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _import_merge(lp_tmp, imp_edits, imp_previews, previews, blob_dir, imported_uid):
    import project_store
    import preview_cache
    cache_base = preview_cache.cache_dir()  # 当前 project_uid 命名空间
    added = updated = skipped = 0
    prev_imported = prev_skipped = 0
    with project_store._lock:
        conn = project_store.connect()
        try:
            now = int(time.time())
            for r in imp_edits:
                path = r.get("path")
                if not path:
                    continue
                row = conn.execute(
                    "SELECT updated_at FROM edits WHERE path=? COLLATE NOCASE",
                    (path,)).fetchone()
                iu = int(r.get("updated_at") or 0)
                if row is not None:
                    if int(row["updated_at"] or 0) >= iu:
                        skipped += 1
                        continue
                    conn.execute(
                        "UPDATE edits SET edits_json=?, updated_at=? WHERE path=? COLLATE NOCASE",
                        (r["edits_json"], iu, path))
                    updated += 1
                else:
                    conn.execute(
                        "INSERT INTO edits(path,edits_json,updated_at) VALUES(?,?,?)",
                        (path, r["edits_json"], iu))
                    added += 1
            for r in imp_previews:
                rel = r.get("blob") or ""
                key = r.get("key") or ""
                if not _BLOB_RE.match(rel):
                    prev_skipped += 1
                    continue
                src_blob = os.path.join(blob_dir, rel)
                if not os.path.isfile(src_blob):
                    prev_skipped += 1
                    continue
                dst_blob = os.path.join(cache_base, rel)
                os.makedirs(os.path.dirname(dst_blob), exist_ok=True)
                if not os.path.isfile(dst_blob):
                    tmp = dst_blob + ".tmp"
                    shutil.copyfile(src_blob, tmp)
                    os.replace(tmp, dst_blob)
                conn.execute(
                    "INSERT INTO previews(key,path,kind,max_side,edits_hash,dev_hash,"
                    "src_mtime,src_size,width,height,bytes,blob,render_ver,created_at,"
                    "last_used_at,hits) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET last_used_at=excluded.last_used_at, "
                    "hits=MAX(hits, excluded.hits)",
                    (key, r["path"], r["kind"], r["max_side"], r["edits_hash"],
                     r.get("dev_hash") or "", r["src_mtime"], r["src_size"],
                     r.get("width"), r.get("height"), int(r.get("bytes") or 0),
                     rel, int(r.get("render_ver") or 1),
                     int(r.get("created_at") or now), int(r.get("last_used_at") or now),
                     int(r.get("hits") or 0)))
                prev_imported += 1
            if imp_edits or imp_previews:
                project_store._set_meta(conn, "updated_at", now)
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "edits_added": added, "edits_updated": updated,
            "edits_skipped": skipped, "previews_imported": prev_imported,
            "previews_skipped": prev_skipped,
            "project_uid": project_store.project_uid()}


def _import_replace(lp_tmp, manifest, imported_uid, previews, blob_dir,
                    imp_edits, imp_previews, overwrite):
    import project_store
    import preview_cache
    cur_path = project_store.project_path()
    if manifest.get("schema_version") and int(manifest["schema_version"]) < 2:
        # 旧包 v1 → 让导入库在后续连接时迁移；previews 表缺失时建表
        pass
    backup_path = ""
    if os.path.isfile(cur_path):
        backup_path = f"{cur_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copyfile(cur_path, backup_path)
    # 预览写入包内 uid 命名空间（与导入库的 project_uid 对齐）
    cache_base = preview_cache.cache_base()
    uid = (imported_uid or "default")[:32]
    target_dir = os.path.join(cache_base, uid)
    copied = 0
    for _name, rel in previews:
        src_blob = os.path.join(blob_dir, rel)
        if not os.path.isfile(src_blob):
            continue
        dst_blob = os.path.join(target_dir, rel)
        os.makedirs(os.path.dirname(dst_blob), exist_ok=True)
        tmp = dst_blob + ".tmp"
        shutil.copyfile(src_blob, tmp)
        os.replace(tmp, dst_blob)
        copied += 1
    tmp_db = cur_path + ".import.tmp"
    os.makedirs(os.path.dirname(cur_path) or ".", exist_ok=True)
    shutil.copyfile(lp_tmp, tmp_db)
    os.replace(tmp_db, cur_path)
    project_store._ready.discard(cur_path)
    project_store._uid_cache.pop(cur_path, None)
    preview_cache._uid_cache.clear()
    # 打开一次确保迁移（v1→v2）与 uid 一致
    try:
        conn = project_store.connect()
        conn.close()
    except Exception:
        pass
    return {"ok": True, "edits_added": len(imp_edits), "edits_updated": 0,
            "edits_skipped": 0, "previews_imported": copied,
            "previews_skipped": max(0, len(previews) - copied),
            "project_uid": project_store.project_uid(),
            "backup_path": backup_path}


@command("project_export_package", "project",
         "[项目库] 把 project.lpcat 与预览缓存打包为单个 ZIP（换机/交付/归档）。",
         params_schema={"type": "object", "properties": {
             "dest_path": {"type": "string", "description": "目标 .zip 路径（默认 userData 下带时间戳）"},
             "overwrite": {"type": "boolean", "description": "允许覆盖已存在目标文件"}},
          "additionalProperties": False})
def handle_project_export_package(params):
    params = params or {}
    return export_package(dest_path=params.get("dest_path"),
                          overwrite=bool(params.get("overwrite")))


@command("project_import_package", "project",
         "[项目库] 导入项目包 ZIP（mode=merge 合并 / replace 替换项目库，含预览缓存）。",
         params_schema={"type": "object", "properties": {
             "zip_path": {"type": "string"},
             "mode": {"type": "string", "description": "merge（默认）| replace"}},
          "required": ["zip_path"], "additionalProperties": False})
def handle_project_import_package(params):
    params = params or {}
    return import_package(zip_path=params.get("zip_path"),
                          mode=params.get("mode", "merge"))


def register_handlers():
    command_registry.register_all()
    send_log("project_package module loaded (IPC via command_registry)", "info")
