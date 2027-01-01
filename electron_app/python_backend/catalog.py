"""catalog.py — DAM 目录命令层（0.10.0）

导入/增量重扫/重连/取消、目录浏览与搜索、个人星级/色标/旗标/关键词、
收藏夹与智能收藏。元数据落 <userData>/catalog.db，并按需合并写回 XMP
sidecar（保留 crs: 修图参数）。不删除、不移动任何照片文件。

进度事件：catalog_import_progress / catalog_import_done
取消：catalog_cancel_import（置位后当前导入尽快停下，且不把未扫到的照片标离线）
"""

import os
import threading
import time

import command_registry
from command_registry import command
from service import send_event, send_log

import catalog_db as db
import catalog_meta
import xmp_meta
from utils import IMAGE_EXTS, RAW_EXTS

_SKIP_DIRS = {".lenspilot", "_duplicates", "优秀照片", "_exported", "_watermarked"}
_LABELS = {"red", "yellow", "green", "blue", "purple"}
_import_lock = threading.Lock()
_cancel = threading.Event()


# ── 内部工具 ────────────────────────────────────────────────────────────────

def _list_images(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        for name in filenames:
            if name.startswith("."):
                continue
            if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
                out.append(os.path.join(dirpath, name))
    return out


def _rel_dir(root, path):
    rel = os.path.relpath(os.path.dirname(path), root)
    return "" if rel == "." else rel.replace(os.sep, "/")


def _id_list(params):
    ids = params.get("photo_ids")
    if not ids and params.get("photo_id") is not None:
        ids = [params.get("photo_id")]
    try:
        return [int(x) for x in (ids or [])]
    except (TypeError, ValueError):
        raise ValueError("photo_ids 非法")


def _xmp_seed(path, cache):
    key = os.path.normcase(os.path.splitext(path)[0])
    if key not in cache:
        cache[key] = xmp_meta.read_meta(path)
    meta = cache[key]
    if not meta or meta.get("error"):
        return {}
    out = {}
    rating = meta.get("rating")
    if rating is not None:
        if rating < 0:
            out["flag"] = -1
        else:
            out["rating"] = max(0, min(5, int(rating)))
    if meta.get("label"):
        out["label"] = meta["label"]
    if meta.get("keywords"):
        out["keywords"] = meta["keywords"]
    for k in ("title", "caption", "creator", "copyright", "location"):
        if meta.get(k):
            out[k] = meta[k]
    return out


def _progress(root_id, phase, done, total, added=0, updated=0, skipped=0,
              offline=0, path=None, canceled=False):
    send_event("catalog_import_progress", {
        "root_id": root_id, "phase": phase, "done": done, "total": total,
        "added": added, "updated": updated, "skipped": skipped,
        "offline": offline, "path": path, "canceled": bool(canceled),
    })


def _scan_root(root_id, root_path, seed_ratings=None):
    """增量扫描一个 root（同步全量，EXIF/XMP 全部读完才返回）。返回计数字典；取消时不做离线标记。"""
    _cancel.clear()
    files = _list_images(root_path)
    total = len(files)
    existing = db.photo_scan_state(root_id)
    seen = set()
    added = updated = skipped = 0
    failed = 0
    rows = []
    xmp_cache = {}
    canceled = False
    _progress(root_id, "scan", 0, total, path=root_path)

    for i, path in enumerate(files, 1):
        if _cancel.is_set():
            canceled = True
            break
        try:
            st = os.stat(path)
        except OSError:
            failed += 1
            continue
        key = os.path.normcase(path)
        seen.add(key)
        prev = existing.get(key)
        if prev and int(prev["size"]) == int(st.st_size) \
                and int(prev["mtime"]) == int(st.st_mtime) and prev["online"]:
            skipped += 1
            continue
        meta = catalog_meta.read_metadata(path)
        row = {
            "path": db.norm_path(path),
            "name": os.path.basename(path),
            "rel_dir": _rel_dir(root_path, path),
            "ext": os.path.splitext(path)[1].lower(),
            "size": int(st.st_size),
            "mtime": int(st.st_mtime),
            "is_raw": os.path.splitext(path)[1].lower() in RAW_EXTS,
            "width": meta.get("width"), "height": meta.get("height"),
            "camera": meta.get("camera"), "lens": meta.get("lens"),
            "iso": meta.get("iso"), "aperture": meta.get("aperture"),
            "shutter": meta.get("shutter"), "focal_length": meta.get("focal_length"),
            "date_taken": meta.get("date_taken"), "date_src": meta.get("date_src"),
            "_new": prev is None,
        }
        if prev is None:
            seed = _xmp_seed(path, xmp_cache)
            if seed:
                row.update(seed)
                row["_xmp_seeded"] = True
            added += 1
        else:
            updated += 1
        rows.append(row)
        if len(rows) >= 25:
            db.photo_upsert_batch(root_id, rows)
            rows = []
        if i % 25 == 0 or i == total:
            _progress(root_id, "scan", i, total, added, updated, skipped,
                      path=os.path.basename(path))

    if rows:
        db.photo_upsert_batch(root_id, rows)

    offline = 0
    if not canceled:
        missing = [v["id"] for k, v in existing.items() if k not in seen]
        if missing:
            db.photo_mark_offline(missing)
            offline = len(missing)

    db.root_update(root_id, last_scan_at=int(time.time()), online=True)
    _apply_seed_ratings(root_path, seed_ratings)
    result = {
        "total": total, "added": added, "updated": updated, "skipped": skipped,
        "offline": offline, "failed": failed, "canceled": canceled,
    }
    _progress(root_id, "done", total, total,
              added, updated, skipped, offline, canceled=canceled)
    send_event("catalog_import_done", {"root_id": root_id, **result})
    return result


def _fast_list_rows(root_path, files, existing):
    """快速列表阶段：只做 os.walk + stat，新文件写最小行（mtime=0 标记待补全）。

    返回 (new_rows, pending, seen, skipped, failed, added)。
    pending 里是 (path, is_new)：新文件 + 已存在但 size/mtime 变化的文件，
    交给后台线程补 EXIF/XMP。
    """
    seen = set()
    new_rows = []
    pending = []
    skipped = 0
    failed = 0
    added = 0
    for path in files:
        try:
            st = os.stat(path)
        except OSError:
            failed += 1
            continue
        key = os.path.normcase(path)
        seen.add(key)
        prev = existing.get(key)
        if prev and int(prev["size"]) == int(st.st_size) \
                and int(prev["mtime"]) == int(st.st_mtime) and prev["online"]:
            skipped += 1
            continue
        is_new = prev is None
        if is_new:
            added += 1
            ext = os.path.splitext(path)[1].lower()
            new_rows.append({
                "path": db.norm_path(path),
                "name": os.path.basename(path),
                "rel_dir": _rel_dir(root_path, path),
                "ext": ext,
                "size": int(st.st_size),
                # mtime=0：后台补全 / 取消后再次重扫时仍会被视为待补全
                "mtime": 0,
                "is_raw": ext in RAW_EXTS,
                "width": None, "height": None,
                "_new": True,
            })
        pending.append((path, is_new))
    return new_rows, pending, seen, skipped, failed, added


def _enrich_root(root_id, root_path, pending, existing, seen, seed_ratings,
                 total, added, skipped, failed):
    """后台补全阶段（0.12.0 快捷导入）：读 EXIF/XMP 并更新行，完成后收尾。

    调用方已持有 _import_lock，本函数负责释放。
    """
    updated = 0
    canceled = False
    rows = []
    xmp_cache = {}
    offline = 0
    try:
        total_pending = len(pending)
        _progress(root_id, "enrich", 0, total_pending, added=added, updated=0,
                  skipped=skipped, path=root_path)
        for i, (path, is_new) in enumerate(pending, 1):
            if _cancel.is_set():
                canceled = True
                break
            try:
                st = os.stat(path)
            except OSError:
                failed += 1
                continue
            meta = catalog_meta.read_metadata(path)
            ext = os.path.splitext(path)[1].lower()
            row = {
                "path": db.norm_path(path),
                "name": os.path.basename(path),
                "rel_dir": _rel_dir(root_path, path),
                "ext": ext,
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
                "is_raw": ext in RAW_EXTS,
                "width": meta.get("width"), "height": meta.get("height"),
                "camera": meta.get("camera"), "lens": meta.get("lens"),
                "iso": meta.get("iso"), "aperture": meta.get("aperture"),
                "shutter": meta.get("shutter"), "focal_length": meta.get("focal_length"),
                "date_taken": meta.get("date_taken"), "date_src": meta.get("date_src"),
                "_new": is_new,
            }
            if is_new:
                seed = _xmp_seed(path, xmp_cache)
                if seed:
                    row.update(seed)
                    row["_xmp_seeded"] = True
            else:
                updated += 1
            rows.append(row)
            if len(rows) >= 25:
                db.photo_upsert_batch(root_id, rows)
                rows = []
            if i % 25 == 0 or i == total_pending:
                _progress(root_id, "enrich", i, total_pending, added=added,
                          updated=updated, skipped=skipped,
                          path=os.path.basename(path))
        if rows:
            db.photo_upsert_batch(root_id, rows)

        if not canceled:
            missing = [v["id"] for k, v in existing.items() if k not in seen]
            if missing:
                db.photo_mark_offline(missing)
                offline = len(missing)

        db.root_update(root_id, last_scan_at=int(time.time()), online=True)
        _apply_seed_ratings(root_path, seed_ratings)
        result = {
            "total": total, "added": added, "updated": updated,
            "skipped": skipped, "offline": offline, "failed": failed,
            "canceled": canceled,
        }
        _progress(root_id, "done", total, total, added=added, updated=updated,
                  skipped=skipped, offline=offline, canceled=canceled)
        send_event("catalog_import_done", {"root_id": root_id, **result})
        send_log(f"[目录] 快捷导入 {root_path}: 新增 {added} / 更新 {updated} "
                 f"/ 跳过 {skipped} / 离线 {offline}", "success")
    except Exception as e:
        send_log(f"[目录] 后台补全失败 {root_path}: {e}", "error")
        try:
            send_event("catalog_import_done", {
                "root_id": root_id, "total": total, "added": added,
                "updated": updated, "skipped": skipped, "offline": 0,
                "failed": failed + 1, "canceled": False, "error": str(e),
            })
        except Exception:
            pass
    finally:
        try:
            _import_lock.release()
        except RuntimeError:
            pass


def _fast_scan(root_id, root_path, seed_ratings=None):
    """快捷导入：先快速列表并返回，EXIF/XMP 在后台线程补全。

    有 pending 时在后台启动 _enrich_root 并**转移** _import_lock 的所有权
    （调用方不要释放锁）；没有 pending 时同步收尾。
    """
    _cancel.clear()
    files = _list_images(root_path)
    total = len(files)
    existing = db.photo_scan_state(root_id)
    new_rows, pending, seen, skipped, failed, added = _fast_list_rows(
        root_path, files, existing)
    if new_rows:
        for i in range(0, len(new_rows), 100):
            db.photo_upsert_batch(root_id, new_rows[i:i + 100])
    _progress(root_id, "list", total, total, added=added, skipped=skipped,
              path=root_path)
    if not pending:
        offline = 0
        missing = [v["id"] for k, v in existing.items() if k not in seen]
        if missing:
            db.photo_mark_offline(missing)
            offline = len(missing)
        db.root_update(root_id, last_scan_at=int(time.time()), online=True)
        _apply_seed_ratings(root_path, seed_ratings)
        result = {
            "total": total, "added": added, "updated": 0, "skipped": skipped,
            "offline": offline, "failed": failed, "canceled": False,
            "enriching": False,
        }
        _progress(root_id, "done", total, total, added=added, updated=0,
                  skipped=skipped, offline=offline)
        # fast 同步分支不用事件收尾：调用方直接从命令返回值处理（避免与响应竞态）
        return result

    t = threading.Thread(
        target=_enrich_root,
        args=(root_id, root_path, pending, existing, seen, seed_ratings,
              total, added, skipped, failed),
        daemon=True, name=f"catalog-enrich-{root_id}")
    t.start()
    return {
        "total": total, "added": added, "updated": 0, "skipped": skipped,
        "offline": 0, "failed": failed, "canceled": False,
        "enriching": True, "pending": len(pending),
    }


def _apply_seed_ratings(root_path, seed_ratings):
    """把前端 Workbench 里已有的个人星级灌进新目录（只填空值）。"""
    if not isinstance(seed_ratings, dict) or not seed_ratings:
        return 0
    root_low = os.path.normcase(db.norm_path(root_path)) + os.sep
    n = 0
    for path, rating in list(seed_ratings.items())[:20000]:
        try:
            rating = int(rating)
        except (TypeError, ValueError):
            continue
        if rating < 1 or rating > 5:
            continue
        try:
            if not os.path.normcase(db.norm_path(path)).startswith(root_low):
                continue
        except Exception:
            continue
        item = db.photo_get_by_path(path)
        if item and not item["rating"] and not item["meta_updated_at"]:
            db.photo_seed_meta(item["id"], rating=rating)
            n += 1
    return n


def _ai_score_version():
    """目录展示用评分键：当前模型有分就用当前，否则回退到最近一次实际评分。"""
    try:
        import score_cache
        from model_loader import model_version
        cur = model_version()
        if cur and not cur.endswith("_0") and score_cache.has_scores(cur):
            return cur
        return score_cache.latest_model_version()
    except Exception:
        return ""


def _require_root(root_id):
    root = db.root_get(int(root_id))
    if not root:
        raise ValueError(f"目录不存在: {root_id}")
    return root


def _norm_label(label):
    label = (label or "").strip()
    if not label:
        return ""
    if label.lower() not in _LABELS:
        raise ValueError(f"色标非法: {label}")
    return label[:1].upper() + label[1:].lower()


def _write_xmp(item):
    return xmp_meta.write_meta(
        item["path"], rating=item.get("rating"), label=item.get("label") or "",
        keywords=item.get("keywords") or [], flag=item.get("flag") or 0,
        title=item.get("title") or "", caption=item.get("caption") or "",
        creator=item.get("creator") or "", copyright=item.get("copyright") or "",
        location=item.get("location") or "")


def _sync_siblings(item):
    """RAW+JPEG 同 stem 共用 sidecar：把元数据同步到兄弟行（不重复写 XMP）。"""
    try:
        siblings = db.photos_sharing_stem(item["path"])
    except Exception:
        return 0
    n = 0
    for s in siblings:
        if s["id"] == item["id"]:
            continue
        db.photo_update_meta(
            s["id"], rating=item.get("rating"), label=item.get("label") or "",
            flag=item.get("flag") or 0, keywords=item.get("keywords") or [],
            title=item.get("title") or "", caption=item.get("caption") or "",
            creator=item.get("creator") or "", copyright=item.get("copyright") or "",
            location=item.get("location") or "")
        n += 1
    return n


# ── 导入 / 重扫 / 重连 ──────────────────────────────────────────────────────

@command("catalog_add_root", "catalog",
         "[目录] 把一个文件夹加入照片目录并增量索引（递归，读 EXIF/XMP，不移动文件）。"
         "fast=true 时先快速建最小行返回，EXIF/XMP 后台补全（快捷导入）。",
         params_schema={"type": "object", "properties": {
             "path": {"type": "string"},
             "seed_ratings": {"type": "object",
                              "description": "可选 {path: 1..5}，前端 Workbench 已有星级"},
             "fast": {"type": "boolean",
                      "description": "快速导入：先返回列表，元数据后台补全（默认 false）"}},
             "required": ["path"]})
def handle_catalog_add_root(params):
    path = (params.get("path") or "").strip()
    if not path or not os.path.isdir(path):
        raise ValueError(f"文件夹不存在: {path}")
    path = db.norm_path(path)
    fast = bool(params.get("fast"))
    other = db.root_overlap(path)
    if other:
        low = os.path.normcase(path)
        olow = os.path.normcase(other["path"])
        if olow == low:
            return handle_catalog_rescan_root({"root_id": other["id"],
                                               "seed_ratings": params.get("seed_ratings"),
                                               "fast": fast})
        sep = "\\" if "\\" in path else "/"
        if fast and low.startswith(olow + sep):
            # 快捷导入选了已有 root 的子文件夹：不报错，定位到该子文件夹
            rel = path[len(other["path"]):].strip("\\/").replace("\\", "/")
            return {"ok": True, "root_id": other["id"], "created": False,
                    "path": other["path"], "nested": True, "folder": rel,
                    "total": 0, "added": 0, "updated": 0, "skipped": 0,
                    "offline": 0, "canceled": False, "enriching": False}
        raise ValueError(f"该文件夹与已有目录重叠: {other['path']}")
    if not _import_lock.acquire(blocking=False):
        raise ValueError("已有导入任务在运行，请稍候")
    launched = False
    try:
        root_id, created = db.root_add(path)
        if fast:
            result = _fast_scan(root_id, path, params.get("seed_ratings"))
            launched = bool(result.get("enriching"))
        else:
            result = _scan_root(root_id, path, params.get("seed_ratings"))
        if not result.get("enriching"):
            send_log(f"[目录] 导入 {path}: 新增 {result['added']} / 更新 {result['updated']} "
                     f"/ 跳过 {result['skipped']} / 离线 {result['offline']}", "success")
        return {"ok": True, "root_id": root_id, "created": created,
                "path": path, **result}
    finally:
        if not launched:
            _import_lock.release()


@command("catalog_rescan_root", "catalog",
         "[目录] 增量重扫一个目录 root（mtime+size 未变的文件跳过；消失的标离线）。"
         "fast=true 时先列表返回，元数据后台补全。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}, "seed_ratings": {"type": "object"},
             "fast": {"type": "boolean"}},
             "required": ["root_id"]})
def handle_catalog_rescan_root(params):
    root = _require_root(params.get("root_id"))
    if not os.path.isdir(root["path"]):
        db.root_update(root["id"], online=False)
        raise ValueError(f"目录路径不存在: {root['path']}")
    if not _import_lock.acquire(blocking=False):
        raise ValueError("已有导入任务在运行，请稍候")
    launched = False
    try:
        if params.get("fast"):
            result = _fast_scan(root["id"], root["path"], params.get("seed_ratings"))
            launched = bool(result.get("enriching"))
        else:
            result = _scan_root(root["id"], root["path"], params.get("seed_ratings"))
        return {"ok": True, "root_id": root["id"], "path": root["path"], **result}
    finally:
        if not launched:
            _import_lock.release()


@command("catalog_cancel_import", "catalog",
         "[目录] 取消正在运行的导入/重扫（已扫到的保留，不做离线标记）。",
         params_schema={"type": "object", "properties": {}})
def handle_catalog_cancel_import(params):
    _cancel.set()
    return {"ok": True, "canceled": True}


@command("catalog_relink_root", "catalog",
         "[目录] 文件夹移动/改名后重连：把 root 指到新路径并修正所有照片路径。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}, "new_path": {"type": "string"}},
             "required": ["root_id", "new_path"]})
def handle_catalog_relink_root(params):
    root = _require_root(params.get("root_id"))
    new_path = (params.get("new_path") or "").strip()
    if not new_path or not os.path.isdir(new_path):
        raise ValueError(f"新文件夹不存在: {new_path}")
    new_path = db.norm_path(new_path)
    other = db.root_overlap(new_path)
    if other and other["id"] != root["id"]:
        raise ValueError(f"新路径与已有目录重叠: {other['path']}")
    if not _import_lock.acquire(blocking=False):
        raise ValueError("已有导入任务在运行，请稍候")
    try:
        mapping = {}
        for row in db.photos_under_root(root["id"]):
            rel = row["rel_dir"].replace("/", os.sep)
            candidate = os.path.join(new_path, rel, row["name"]) if rel \
                else os.path.join(new_path, row["name"])
            if os.path.isfile(candidate):
                mapping[row["id"]] = candidate
        db.root_update(root["id"], path=new_path)
        db.photo_update_paths(mapping)
        result = _scan_root(root["id"], new_path)
        send_log(f"[目录] 重连 {root['path']} → {new_path}: 修正 {len(mapping)} 张", "success")
        return {"ok": True, "root_id": root["id"], "relinked": len(mapping),
                "old_path": root["path"], "new_path": new_path, **result}
    finally:
        _import_lock.release()


def _sidecars(path):
    """同一照片的 sidecar 候选：<stem>.xmp / <name>.<ext>.xmp / .edit.json / .vcopies.json。"""
    stem = os.path.splitext(path)[0]
    return [stem + ".xmp", path + ".xmp", path + ".edit.json",
            stem + ".edit.json", stem + ".vcopies.json"]


@command("catalog_rename_photo", "catalog",
         "[目录] 重命名照片文件（同目录，连同类 sidecar 一起改名），目录记录保持不断链。",
         params_schema={"type": "object", "properties": {
             "photo_id": {"type": "integer"}, "new_name": {"type": "string"}},
             "required": ["photo_id", "new_name"]}, destructive=True)
def handle_catalog_rename_photo(params):
    pid = params.get("photo_id")
    if pid is None:
        raise ValueError("photo_id required")
    item = db.photo_get(int(pid))
    if not item:
        raise ValueError(f"照片不在目录中: {pid}")
    old_path = item["path"]
    if not os.path.isfile(old_path):
        raise ValueError(f"文件不存在（可能已离线）: {old_path}")
    new_name = (params.get("new_name") or "").strip()
    if not new_name or new_name in (".", "..") \
            or os.path.basename(new_name) != new_name \
            or "\\" in new_name or "/" in new_name:
        raise ValueError("文件名非法")
    ext = os.path.splitext(new_name)[1].lower()
    if ext not in IMAGE_EXTS:
        raise ValueError(f"不支持的图片扩展名: {ext}")
    directory = os.path.dirname(old_path)
    new_path = db.norm_path(os.path.join(directory, new_name))
    if os.path.normcase(new_path) == os.path.normcase(old_path):
        return {"ok": True, "photo": item, "sidecars": [], "errors": []}
    if os.path.exists(new_path):
        raise ValueError(f"目标文件已存在: {new_name}")

    # RAW+JPEG 同 stem 是同一个堆叠：整组一起改名，避免拆散
    # （扩展名各自保留；用户改主图扩展名时按新名字走）
    new_stem = os.path.splitext(new_name)[0]
    if not new_stem:
        raise ValueError("文件名非法")
    plan = [(int(pid), old_path, new_name)]
    for s in db.photos_sharing_stem(old_path):
        if s["id"] == int(pid):
            continue
        sp = s["path"]
        s_ext = os.path.splitext(sp)[1]
        target = db.norm_path(os.path.join(os.path.dirname(sp), new_stem + s_ext))
        if os.path.normcase(target) == os.path.normcase(sp):
            continue
        if os.path.exists(target):
            raise ValueError(f"目标文件已存在: {os.path.basename(target)}")
        plan.append((s["id"], sp, os.path.basename(target)))
    targets = [os.path.normcase(db.norm_path(os.path.join(directory, n)))
               for _, _, n in plan]
    if len(set(targets)) != len(targets):
        raise ValueError("改名后堆叠成员会重名，请只改文件名前缀")

    moved, errors, updated, seen_sidecars = [], [], [], set()
    for sid, src, target_name in plan:
        if not os.path.isfile(src):
            errors.append({"path": src, "error": "文件不存在（可能已离线）"})
            continue
        dst = db.norm_path(os.path.join(directory, target_name))
        try:
            os.rename(src, dst)
        except Exception as e:
            errors.append({"path": src, "error": str(e)})
            continue
        try:
            import project_store
            project_store.rename_edits(src, dst)
        except Exception:
            pass
        try:
            import preview_cache
            preview_cache.rename_path(src, dst)
        except Exception:
            pass
        for s_src, s_dst in zip(_sidecars(src), _sidecars(dst)):
            if not os.path.isfile(s_src):
                continue
            key = os.path.normcase(s_dst)
            if key in seen_sidecars:
                continue          # RAW+JPEG 共用的 sidecar 只搬一次
            if os.path.exists(s_dst):
                errors.append({"sidecar": s_src, "error": "目标 sidecar 已存在，未覆盖"})
                continue
            try:
                os.replace(s_src, s_dst)
                moved.append(s_dst)
                seen_sidecars.add(key)
            except Exception as e:
                errors.append({"sidecar": s_src, "error": str(e)})
        st = os.stat(dst)
        dst_ext = os.path.splitext(target_name)[1].lower()
        updated.append(db.photo_update_path_meta(
            sid, dst, target_name, dst_ext, st.st_size, int(st.st_mtime),
            dst_ext in RAW_EXTS))
    try:
        from photo_scorer import invalidate_dir_cache
        invalidate_dir_cache(*[u["path"] for u in updated if u])
    except Exception:
        pass
    primary = next((u for u in updated if u and u["id"] == int(pid)), None)
    send_log(f"[目录] 重命名 {os.path.basename(old_path)} → {new_name}"
             + (f"（同组 {len(updated)} 个文件）" if len(updated) > 1 else ""), "info")
    return {"ok": True, "photo": primary, "renamed": updated,
            "sidecars": moved, "errors": errors}


def _remove_with_retry(path, attempts=5, delay=0.12):
    """删除磁盘文件；Windows 上 local-image 预览流可能还占着句柄，短暂重试。"""
    for i in range(attempts):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))
    return True


@command("catalog_delete_photos", "catalog",
         "[目录] 删除磁盘照片文件（连带 sidecar）并从目录移除；不可恢复。"
         "include_stack=true 时同 stem 的 RAW+JPEG 整组删除。",
         params_schema={"type": "object", "properties": {
             "photo_ids": {"type": "array", "items": {"type": "integer"}},
             "include_stack": {"type": "boolean",
                               "description": "连堆叠成员（同目录同 stem）一起删"}},
             "required": ["photo_ids"]}, destructive=True)
def handle_catalog_delete_photos(params):
    ids = _id_list(params)
    if not ids:
        raise ValueError("photo_ids required")
    if params.get("include_stack"):
        expanded = list(ids)
        for pid in ids:
            item = db.photo_get(pid)
            if not item:
                continue
            for s in db.photos_sharing_stem(item["path"]):
                if s["id"] not in expanded:
                    expanded.append(s["id"])
        ids = expanded
    deleted, errors, mutated = 0, [], []
    for pid in ids:
        item = db.photo_get(pid)
        if not item:
            errors.append({"id": pid, "error": "not found"})
            continue
        path = item["path"]
        try:
            if os.path.isfile(path):
                _remove_with_retry(path)
            for sc in _sidecars(path):
                if os.path.isfile(sc):
                    try:
                        _remove_with_retry(sc)
                    except Exception as e:
                        errors.append({"path": sc, "error": str(e)})
            try:
                import project_store
                project_store.delete_edits(path)
            except Exception:
                pass
            try:
                import preview_cache
                preview_cache.delete_path(path)
            except Exception:
                pass
            mutated.append(path)
            db.photo_delete([pid])
            deleted += 1
        except Exception as e:
            errors.append({"id": pid, "path": path, "error": str(e)})
    try:
        from photo_scorer import invalidate_dir_cache
        invalidate_dir_cache(*mutated)
    except Exception:
        pass
    send_log(f"[目录] 删除照片 {deleted} 张", "warn")
    return {"ok": True, "deleted": deleted, "errors": errors}


@command("catalog_remove_root", "catalog",
         "[目录] 从目录移除一个 root（只删目录索引与元数据，绝不删除照片文件）。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}}, "required": ["root_id"]},
         destructive=True)
def handle_catalog_remove_root(params):
    root = _require_root(params.get("root_id"))
    if not _import_lock.acquire(blocking=False):
        raise ValueError("导入任务运行中，请先取消或等待完成")
    try:
        db.root_remove(root["id"])
    finally:
        _import_lock.release()
    send_log(f"[目录] 已移除 {root['path']}（照片文件未动）", "warn")
    return {"ok": True, "root_id": root["id"], "path": root["path"]}


# ── 浏览 / 搜索 ─────────────────────────────────────────────────────────────

@command("catalog_roots", "catalog",
         "[目录] 列出全部 root 及照片数/在线数。",
         params_schema={"type": "object", "properties": {}})
def handle_catalog_roots(params):
    roots = db.root_list()
    for r in roots:
        online = os.path.isdir(r["path"])
        if bool(r.get("online")) != online:
            db.root_update(r["id"], online=online)
        r["online"] = online
    return {"ok": True, "roots": roots}


@command("catalog_folders", "catalog",
         "[目录] 一个 root 下的文件夹树计数（rel_dir + count）。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}}})
def handle_catalog_folders(params):
    return {"ok": True,
            "folders": db.folders(params.get("root_id"), online_only=True)}


@command("catalog_photos", "catalog",
         "[目录] 目录列表/搜索：root/文件夹/收藏夹/关键词/星级/色标/旗标/文本 + 分页排序。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}, "folder": {"type": "string"},
             "collection_id": {"type": "integer"},
             "smart_collection_id": {"type": "integer"},
             "keyword": {"type": "string"}, "rating_min": {"type": "integer"},
             "rating_eq": {"type": "integer"}, "label": {"type": "string"},
             "flag": {"type": "string"}, "query": {"type": "string"},
             "include_offline": {"type": "boolean"},
             "stacked": {"type": "boolean",
                         "description": "RAW+JPEG 同 stem 折叠成一组，RAW 为主图"},
             "sort": {"type": "string"}, "desc": {"type": "boolean"},
             "limit": {"type": "integer"}, "offset": {"type": "integer"}}})
def handle_catalog_photos(params):
    smart_id = params.get("smart_collection_id")
    smart = None
    if smart_id:
        smart = db.smart_get(int(smart_id))
        if not smart:
            raise ValueError(f"智能收藏不存在: {smart_id}")
    merged = dict(smart["query"]) if smart else {}
    for key in ("root_id", "folder", "collection_id", "keyword", "rating_min",
                "rating_eq", "label", "flag", "query", "include_offline",
                "ai_state", "ai_keep", "ai_min"):
        if params.get(key) not in (None, ""):
            merged[key] = params[key]
    sort = params.get("sort") or merged.get("sort") or "date"
    desc = params.get("desc")
    if desc is None:
        desc = merged.get("desc")
    if desc is None:
        desc = sort in ("date", "imported", "rating")
    flag = merged.get("flag")
    if isinstance(flag, str):
        flag = {"pick": 1, "keep": 1, "reject": -1, "none": 0, "": None}.get(
            flag.lower(), None)
    ai_min = merged.get("ai_min")
    if ai_min not in (None, ""):
        try:
            ai_min = float(ai_min)
        except (TypeError, ValueError):
            raise ValueError("ai_min 应为数字")
    else:
        ai_min = None
    ai_version = _ai_score_version()
    res = db.photo_query(
        root_id=merged.get("root_id"),
        rel_dir=merged.get("folder"),
        collection_id=merged.get("collection_id"),
        keyword=merged.get("keyword"),
        rating_min=merged.get("rating_min"),
        rating_eq=merged.get("rating_eq"),
        label=merged.get("label"),
        flag=flag,
        online_only=not bool(merged.get("include_offline")),
        text=merged.get("query"),
        sort=sort, desc=bool(desc),
        limit=params.get("limit") or 200,
        offset=params.get("offset") or 0,
        score_version=ai_version,
        ai_min=ai_min,
        ai_keep=merged.get("ai_keep"),
        ai_state=merged.get("ai_state"),
        stacked=bool(params.get("stacked")),
    )
    res["ok"] = True
    return res


@command("catalog_photo", "catalog",
         "[目录] 单张照片完整目录记录（含关键词、收藏夹与堆叠成员）。",
         params_schema={"type": "object", "properties": {
             "photo_id": {"type": "integer"}}, "required": ["photo_id"]})
def handle_catalog_photo(params):
    pid = params.get("photo_id")
    if pid is None:
        raise ValueError("photo_id required")
    item = db.photo_get(int(pid))
    if not item:
        raise ValueError(f"照片不在目录中: {pid}")
    # 堆叠成员（同目录同 stem）：RAW 在前，UI 用来切换/展开
    members = db.photos_sharing_stem(item["path"])
    if len(members) > 1:
        members.sort(key=lambda m: (0 if m.get("is_raw") else 1, m["path"].lower()))
        item["stack"] = [{
            "id": m["id"], "name": m["name"], "path": m["path"], "ext": m["ext"],
            "is_raw": bool(m.get("is_raw")), "size": m.get("size"),
            "online": bool(m.get("online")),
        } for m in members]
        item["stack_count"] = len(members)
    else:
        item["stack_count"] = 1
    return {"ok": True, "photo": item}


@command("catalog_keywords", "catalog",
         "[目录] 关键词列表与使用次数（可按 root 过滤）。",
         params_schema={"type": "object", "properties": {
             "root_id": {"type": "integer"}}})
def handle_catalog_keywords(params):
    return {"ok": True, "keywords": db.keyword_list(params.get("root_id"))}


@command("catalog_stats", "catalog",
         "[目录] 目录统计（照片/在线/root/关键词/收藏夹数量）。",
         params_schema={"type": "object", "properties": {}})
def handle_catalog_stats(params):
    return {"ok": True, "stats": db.stats()}


# ── 元数据 ─────────────────────────────────────────────────────────────────

@command("catalog_set_meta", "catalog",
         "[目录] 批量设置个人星级/色标/旗标/关键词/IPTC 元数据，并合并写回 XMP（保留 crs:）。"
         "也可用 paths 按路径定位（修图页星级同步回目录用）。",
         params_schema={"type": "object", "properties": {
             "photo_ids": {"type": "array", "items": {"type": "integer"}},
             "paths": {"type": "array", "items": {"type": "string"},
                       "description": "按照片路径定位（不在目录中的路径忽略）"},
             "rating": {"type": "integer"}, "label": {"type": "string"},
             "flag": {"type": "integer"},
             "keywords": {"type": "array", "items": {"type": "string"}},
             "keywords_add": {"type": "array", "items": {"type": "string"}},
             "keywords_remove": {"type": "array", "items": {"type": "string"}},
             "title": {"type": "string"}, "caption": {"type": "string"},
             "creator": {"type": "string"}, "copyright": {"type": "string"},
             "location": {"type": "string"}},
             "required": []})
def handle_catalog_set_meta(params):
    ids = _id_list(params)
    if not ids:
        for p in (params.get("paths") or []):
            if not isinstance(p, str) or not p:
                continue
            item = db.photo_get_by_path(p)
            if item:
                ids.append(item["id"])
        ids = list(dict.fromkeys(ids))
    if not ids:
        if params.get("paths"):
            return {"ok": True, "updated": 0, "xmp_written": 0, "siblings": 0,
                    "errors": [], "items": []}
        raise ValueError("photo_ids required")
    rating = params.get("rating")
    if rating is not None:
        rating = max(0, min(5, int(rating)))
    label = None if params.get("label") is None else _norm_label(params.get("label"))
    flag = params.get("flag")
    if flag is not None:
        flag = int(flag)
        if flag < 0:
            rating = 0          # 排除 = 无星（XMP 写 -1，目录里不留自相矛盾的 5 星+排除）
    keywords = params.get("keywords")
    if keywords is not None and not isinstance(keywords, list):
        raise ValueError("keywords 应为数组")
    add = params.get("keywords_add") or []
    rem = params.get("keywords_remove") or []
    meta_fields = {}
    for k in ("title", "caption", "creator", "copyright", "location"):
        if k in params and params.get(k) is not None:
            meta_fields[k] = str(params.get(k))

    updated, written, siblings = 0, 0, 0
    errors = []
    items = []
    for pid in ids:
        try:
            item = db.photo_update_meta(
                pid, rating=rating, label=label, flag=flag, keywords=keywords,
                keywords_add=add, keywords_remove=rem, **meta_fields)
            if not item:
                errors.append({"id": pid, "error": "not found"})
                continue
            updated += 1
            siblings += _sync_siblings(item)
            res = _write_xmp(item)
            if res.get("ok"):
                written += 1
            else:
                errors.append({"id": pid, "error": res.get("error")})
            items.append(item)
        except Exception as e:
            errors.append({"id": pid, "error": str(e)})
    return {"ok": True, "updated": updated, "xmp_written": written,
            "siblings": siblings, "errors": errors, "items": items}


@command("catalog_sync_xmp", "catalog",
         "[目录] 显式从 XMP sidecar 重读星级/色标/关键词覆盖目录（用于外部软件改动）。",
         params_schema={"type": "object", "properties": {
             "photo_ids": {"type": "array", "items": {"type": "integer"}}},
             "required": ["photo_ids"]})
def handle_catalog_sync_xmp(params):
    ids = _id_list(params)
    if not ids:
        raise ValueError("photo_ids required")
    updated, skipped = 0, 0
    errors = []
    for pid in ids:
        item = db.photo_get(pid)
        if not item:
            skipped += 1
            continue
        meta = xmp_meta.read_meta(item["path"])
        if not meta.get("exists") or meta.get("error"):
            skipped += 1
            if meta.get("error"):
                errors.append({"id": pid, "error": meta["error"]})
            continue
        rating = meta.get("rating")
        flag = item.get("flag") or 0
        if rating is not None and rating < 0:
            rating, flag = 0, -1
        elif rating is not None and flag == -1:
            flag = 0
        db.photo_update_meta(
            pid, rating=rating if rating is not None else item.get("rating"),
            label=meta.get("label") or "", flag=flag,
            keywords=meta.get("keywords") or [],
            title=meta.get("title") or "", caption=meta.get("caption") or "",
            creator=meta.get("creator") or "",
            copyright=meta.get("copyright") or "",
            location=meta.get("location") or "")
        updated += 1
    return {"ok": True, "updated": updated, "skipped": skipped, "errors": errors}


# ── 收藏夹 ─────────────────────────────────────────────────────────────────

@command("catalog_collections", "catalog",
         "[目录] 列出收藏夹及照片数。",
         params_schema={"type": "object", "properties": {}})
def handle_catalog_collections(params):
    return {"ok": True, "collections": db.collection_list()}


@command("catalog_create_collection", "catalog",
         "[目录] 新建收藏夹。",
         params_schema={"type": "object", "properties": {
             "name": {"type": "string"}}, "required": ["name"]})
def handle_catalog_create_collection(params):
    return {"ok": True, "collection": db.collection_create(params.get("name"))}


@command("catalog_rename_collection", "catalog",
         "[目录] 重命名收藏夹。",
         params_schema={"type": "object", "properties": {
             "collection_id": {"type": "integer"}, "name": {"type": "string"}},
             "required": ["collection_id", "name"]})
def handle_catalog_rename_collection(params):
    return {"ok": True, "collection": db.collection_rename(
        int(params.get("collection_id")), params.get("name"))}


@command("catalog_delete_collection", "catalog",
         "[目录] 删除收藏夹（照片与文件不受影响）。",
         params_schema={"type": "object", "properties": {
             "collection_id": {"type": "integer"}}, "required": ["collection_id"]},
         destructive=True)
def handle_catalog_delete_collection(params):
    db.collection_delete(int(params.get("collection_id")))
    return {"ok": True}


@command("catalog_collection_add", "catalog",
         "[目录] 把照片加入收藏夹。",
         params_schema={"type": "object", "properties": {
             "collection_id": {"type": "integer"},
             "photo_ids": {"type": "array", "items": {"type": "integer"}}},
             "required": ["collection_id", "photo_ids"]})
def handle_catalog_collection_add(params):
    cid = int(params.get("collection_id"))
    if not db.collection_get(cid):
        raise ValueError(f"收藏夹不存在: {cid}")
    added = db.collection_add(cid, _id_list(params))
    return {"ok": True, "added": added}


@command("catalog_collection_remove", "catalog",
         "[目录] 从收藏夹移除照片。",
         params_schema={"type": "object", "properties": {
             "collection_id": {"type": "integer"},
             "photo_ids": {"type": "array", "items": {"type": "integer"}}},
             "required": ["collection_id", "photo_ids"]})
def handle_catalog_collection_remove(params):
    cid = int(params.get("collection_id"))
    removed = db.collection_remove(cid, _id_list(params))
    return {"ok": True, "removed": removed}


# ── 智能收藏（保存的筛选） ──────────────────────────────────────────────────

@command("catalog_smart_collections", "catalog",
         "[目录] 列出智能收藏（保存的筛选条件）。",
         params_schema={"type": "object", "properties": {}})
def handle_catalog_smart_collections(params):
    return {"ok": True, "smart_collections": db.smart_list()}


@command("catalog_save_smart_collection", "catalog",
         "[目录] 保存当前筛选为智能收藏（同名覆盖）。",
         params_schema={"type": "object", "properties": {
             "name": {"type": "string"}, "query": {"type": "object"}},
             "required": ["name", "query"]})
def handle_catalog_save_smart_collection(params):
    query = params.get("query")
    if not isinstance(query, dict):
        raise ValueError("query 应为对象")
    row = db.smart_save(params.get("name"), query)
    return {"ok": True, "smart_collection": row}


@command("catalog_delete_smart_collection", "catalog",
         "[目录] 删除智能收藏。",
         params_schema={"type": "object", "properties": {
             "smart_collection_id": {"type": "integer"}},
             "required": ["smart_collection_id"]},
         destructive=True)
def handle_catalog_delete_smart_collection(params):
    db.smart_delete(int(params.get("smart_collection_id")))
    return {"ok": True}


def register_handlers():
    command_registry.register_all(category="catalog")
    send_log("catalog module loaded (DAM commands)", "info")
