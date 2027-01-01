"""preview_cache.py — 0.16.0 预览缓存暂存（编辑结果持久化）

架构：索引在 `<userData>/project.lpcat` 的 `previews` 表（schema v2），JPEG
实体在 `<userData>/preview_cache/<project_uid>/<2hex>/<key>.jpg`。缓存是
disposable 的：任何损坏/缺失都当 miss 处理并清理，绝不影响预览/导出主流程。

缓存键（内容寻址，任何影响像素的输入变化都会 miss）：
  sha1(f"{RENDER_VERSION}|{kind}|{max_side}|{normcase(abs_path)}|"
       f"{mtime_ns}:{size}|{dev_hash}|{edits_hash}")
  - edits_hash 基于用 DEFAULT_EDITS 归一化后的完整编辑参数（dropping defaults）
  - 普通预览按 1280 桶存一份（管线本来就在 1280 基图上做像素段，最后才缩到
    请求尺寸）；detail（>1280）按精确 max_side 单独存
  - RENDER_VERSION 在算子语义变化时 +1，整体失效

读写：
  - editor_render._apply_edits_preview 先查内存 L1，再查这里 L2（命中跳过
    解码/几何/像素管线，响应带 cached=True）。
  - 暂存：save_edits 后异步调度（延迟合并），单后台 worker 渲染 1280 preview
    + 512 thumb；batch 操作拿现成 PIL 图直接 put_image；reset 删除该路径。
  - 配额：默认 2GB（LP_PREVIEW_CAP_MB 可调），写入后按 last_used_at LRU 淘汰。
  - 开关：LP_PREVIEW_CACHE=0 关闭；LP_PREVIEW_CACHE_DIR 覆盖缓存根目录。

命令（设置页使用；后端能力）：
  preview_cache_stats  缓存统计（preview/detail/thumb + develop/raw embedded/thumbs）
  preview_cache_clear  清理（scope: preview|develop|raw_embedded|thumbs|all）
  preview_cache_stage  预热暂存（paths 列表；wait=true 同步执行，测试/批量用）
"""

import base64
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

RENDER_VERSION = 1
CACHE_ROOT_NAME = "preview_cache"
DEFAULT_CAP_BYTES = 2 * 1024 * 1024 * 1024
KINDS = ("thumb", "preview", "detail")
_PREVIEW_BUCKET = 1280
_THUMB_SIDE = 512
_DETAIL_MIN = 1281
_MAX_SIDE_LIMIT = 6000
_QUALITY = {"thumb": 82, "preview": 86, "detail": 86}
_MAX_BLOB_BYTES = 64 * 1024 * 1024
_TOUCH_INTERVAL = 300

_db_lock = threading.Lock()
_uid_cache = {}


# ── 基础路径 / 开关 ─────────────────────────────────────────────────────────

def enabled():
    v = os.environ.get("LP_PREVIEW_CACHE", "1").strip().lower()
    return v not in ("0", "false", "off", "no")


def _cap_bytes():
    raw = os.environ.get("LP_PREVIEW_CAP_MB", "").strip()
    if raw:
        try:
            return max(1024, int(float(raw) * 1024 * 1024))
        except (TypeError, ValueError):
            pass
    return DEFAULT_CAP_BYTES


def cache_base():
    override = os.environ.get("LP_PREVIEW_CACHE_DIR", "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.abspath(os.path.join(get_user_data_dir(), CACHE_ROOT_NAME))


def _project_uid():
    try:
        import project_store
        p = project_store.project_path()
        if p in _uid_cache:
            return _uid_cache[p]
        uid = project_store.project_uid()
        _uid_cache[p] = uid
        return uid
    except Exception:
        return "default"


def cache_dir():
    return os.path.join(cache_base(), _project_uid()[:32])


def _blob_abs(rel):
    return os.path.join(cache_dir(), rel)


def _unlink_blob(rel):
    try:
        p = _blob_abs(rel)
        if os.path.isfile(p):
            os.remove(p)
            # 清理空 shard 目录（best-effort）
            d = os.path.dirname(p)
            try:
                if os.path.isdir(d) and not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
            return True
    except OSError:
        pass
    return False


# ── 缓存键 ──────────────────────────────────────────────────────────────────

def normalize_side(kind, max_side):
    """把请求尺寸归一化到缓存桶（preview 固定 1280；detail 精确值）。"""
    try:
        side = int(max_side or 0)
    except (TypeError, ValueError):
        side = 0
    if kind == "preview":
        return _PREVIEW_BUCKET
    if kind == "thumb":
        return _THUMB_SIDE
    return max(_DETAIL_MIN, min(_MAX_SIDE_LIMIT, side))


def _canonical_edits_json(edits):
    from editor_render import DEFAULT_EDITS
    if not isinstance(edits, dict):
        edits = {}
    out = {}
    for k, dv in DEFAULT_EDITS.items():
        v = edits.get(k, dv)
        try:
            if v == dv:
                continue
        except Exception:
            pass
        out[k] = v
    for k, v in edits.items():
        if k in DEFAULT_EDITS:
            continue
        if v in (None, "", False, 0, 0.0, [], {}):
            continue
        out[k] = v
    return json.dumps(out, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def edits_hash(edits):
    return hashlib.sha1(_canonical_edits_json(edits).encode("utf-8")).hexdigest()


def _stat_sig(path):
    try:
        st = os.stat(path)
        return (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                int(st.st_size))
    except OSError:
        return None


def _dev_hash(path, edits):
    try:
        import raw_develop
        if raw_develop.AVAILABLE and raw_develop.is_raw(path):
            return raw_develop.dev_hash((edits or {}).get("develop"))
    except Exception:
        pass
    return ""


def _key_from_parts(path, kind, side, mtime_ns, size, dev_hash, eh):
    p = os.path.normcase(os.path.abspath(os.fspath(path)))
    raw = f"{RENDER_VERSION}|{kind}|{side}|{p}|{mtime_ns}:{size}|{dev_hash}|{eh}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def make_key(path, kind, max_side, edits):
    """→ (key, info) 或 (None, None)。kind 非法/文件不存在返回 None。"""
    if kind not in KINDS or not path:
        return None, None
    side = normalize_side(kind, max_side)
    sig = _stat_sig(path)
    if not sig:
        return None, None
    eh = edits_hash(edits)
    dh = _dev_hash(path, edits)
    key = _key_from_parts(path, kind, side, sig[0], sig[1], dh, eh)
    return key, {"path": os.path.abspath(os.fspath(path)), "kind": kind,
                 "max_side": side, "edits_hash": eh, "dev_hash": dh,
                 "src_mtime": sig[0], "src_size": sig[1]}


# ── 行读写 ──────────────────────────────────────────────────────────────────

def _row_dict(row):
    return {k: row[k] for k in row.keys()}


def _db():
    import project_store
    return project_store.connect()


def get(path, kind, max_side, edits):
    """查缓存 → (jpeg_bytes, row_dict) 或 None（损坏/缺失自动清理该行）。"""
    if not enabled() or not path:
        return None
    try:
        key, info = make_key(path, kind, max_side, edits)
        if not key:
            return None
        with _db_lock:
            conn = _db()
            try:
                row = conn.execute("SELECT * FROM previews WHERE key=?", (key,)).fetchone()
                if not row:
                    return None
                rowd = _row_dict(row)
                blob_abs = _blob_abs(rowd["blob"])
                try:
                    with open(blob_abs, "rb") as f:
                        data = f.read()
                except OSError:
                    conn.execute("DELETE FROM previews WHERE key=?", (key,))
                    conn.commit()
                    return None
                if not data:
                    conn.execute("DELETE FROM previews WHERE key=?", (key,))
                    conn.commit()
                    try:
                        os.remove(blob_abs)
                    except OSError:
                        pass
                    return None
                now = int(time.time())
                if now - int(rowd.get("last_used_at") or 0) > _TOUCH_INTERVAL:
                    conn.execute(
                        "UPDATE previews SET last_used_at=?, hits=hits+1 WHERE key=?",
                        (now, key))
                    conn.commit()
                    rowd["last_used_at"] = now
                return data, rowd
            finally:
                conn.close()
    except Exception as e:
        try:
            send_log(f"preview_cache.get failed: {e}", "warn")
        except Exception:
            pass
        return None


def _prune_conn(conn, cap):
    """超配额时按 last_used_at 淘汰最旧行；返回待删除 blob 相对路径列表。"""
    try:
        total = int(conn.execute(
            "SELECT COALESCE(SUM(bytes),0) AS s FROM previews").fetchone()["s"] or 0)
        if total <= cap:
            return []
        rows = conn.execute(
            "SELECT key, blob, bytes FROM previews ORDER BY last_used_at ASC, "
            "created_at ASC").fetchall()
        drop = []
        for r in rows:
            if total <= cap:
                break
            conn.execute("DELETE FROM previews WHERE key=?", (r["key"],))
            total -= int(r["bytes"] or 0)
            drop.append(r["blob"])
        return drop
    except Exception:
        return []


def put(path, kind, max_side, edits, jpeg_bytes, width=None, height=None):
    """写入/更新一条预览缓存。返回 key 或 None（失败静默）。"""
    if not enabled() or not path or not jpeg_bytes:
        return None
    if kind not in KINDS or len(jpeg_bytes) > _MAX_BLOB_BYTES:
        return None
    try:
        key, info = make_key(path, kind, max_side, edits)
        if not key:
            return None
        rel = f"{key[:2]}/{key}.jpg"
        blob_abs = _blob_abs(rel)
        os.makedirs(os.path.dirname(blob_abs), exist_ok=True)
        tmp = f"{blob_abs}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "wb") as f:
            f.write(jpeg_bytes)
        os.replace(tmp, blob_abs)
        now = int(time.time())
        old_blobs = []
        with _db_lock:
            conn = _db()
            try:
                rows = conn.execute(
                    "SELECT key, blob FROM previews WHERE path=? COLLATE NOCASE "
                    "AND kind=? AND key<>?", (info["path"], kind, key)).fetchall()
                conn.execute(
                    "INSERT INTO previews(key,path,kind,max_side,edits_hash,dev_hash,"
                    "src_mtime,src_size,width,height,bytes,blob,render_ver,created_at,"
                    "last_used_at,hits) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0) "
                    "ON CONFLICT(key) DO UPDATE SET bytes=excluded.bytes, "
                    "blob=excluded.blob, width=excluded.width, height=excluded.height, "
                    "last_used_at=excluded.last_used_at",
                    (key, info["path"], kind, info["max_side"], info["edits_hash"],
                     info["dev_hash"], info["src_mtime"], info["src_size"],
                     width, height, len(jpeg_bytes), rel, RENDER_VERSION, now, now))
                for r in rows:
                    conn.execute("DELETE FROM previews WHERE key=?", (r["key"],))
                    old_blobs.append(r["blob"])
                old_blobs.extend(_prune_conn(conn, _cap_bytes()))
                conn.commit()
            finally:
                conn.close()
        for b in old_blobs:
            if b and b != rel:
                _unlink_blob(b)
        return key
    except Exception as e:
        try:
            send_log(f"preview_cache.put failed: {e}", "warn")
        except Exception:
            pass
        return None


def _encode_jpeg(img, quality=86):
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def put_image(img, path, kind, max_side, edits):
    """把现成的 PIL 图按 kind 尺寸编码并暂存（批量操作用）。返回 key/None。"""
    try:
        kind = kind if kind in KINDS else "preview"
        side = normalize_side(kind, max_side)
        out = img.convert("RGB") if img.mode != "RGB" else img
        if max(out.size) > side:
            out = out.copy()
            out.thumbnail((side, side))
        data = _encode_jpeg(out, _QUALITY.get(kind, 86))
        return put(path, kind, side, edits, data, out.size[0], out.size[1])
    except Exception as e:
        try:
            send_log(f"preview_cache.put_image failed: {e}", "warn")
        except Exception:
            pass
        return None


def _delete_rows(where_sql, args):
    blobs = []
    with _db_lock:
        conn = _db()
        try:
            rows = conn.execute(
                f"SELECT key, blob, bytes FROM previews WHERE {where_sql}", args).fetchall()
            if not rows:
                return 0, 0
            freed = sum(int(r["bytes"] or 0) for r in rows)
            conn.executemany("DELETE FROM previews WHERE key=?",
                             [(r["key"],) for r in rows])
            conn.commit()
            blobs = [r["blob"] for r in rows]
        finally:
            conn.close()
    for b in blobs:
        _unlink_blob(b)
    return len(blobs), freed


def thumb_file(path):
    """当前已保存编辑状态的编辑后缩略图文件路径；无编辑/未暂存返回 ""。"""
    if not enabled() or not path:
        return ""
    try:
        import editor_render
        edits = editor_render.load_edits(path)
        if not edits:
            return ""
        key, _info = make_key(path, "thumb", _THUMB_SIDE, edits)
        if not key:
            return ""
        with _db_lock:
            conn = _db()
            try:
                row = conn.execute("SELECT blob FROM previews WHERE key=?",
                                   (key,)).fetchone()
            finally:
                conn.close()
        if not row:
            return ""
        fp = _blob_abs(row["blob"])
        return fp if os.path.isfile(fp) else ""
    except Exception:
        return ""


def delete_path(path, kind=None):
    """删除某照片的预览缓存（reset/删除/踢出目录时）。返回删除条数。"""
    if not path:
        return 0
    p = os.path.abspath(os.fspath(path))
    try:
        if kind:
            n, _ = _delete_rows("path=? COLLATE NOCASE AND kind=?", (p, kind))
        else:
            n, _ = _delete_rows("path=? COLLATE NOCASE", (p,))
        return n
    except Exception:
        return 0


def rename_path(old_path, new_path):
    """照片改名：重新计算 key 并把行/blob 迁移到新路径（失败则删旧行）。"""
    if not old_path or not new_path:
        return False
    old_abs = os.path.abspath(os.fspath(old_path))
    new_abs = os.path.abspath(os.fspath(new_path))
    if os.path.normcase(old_abs) == os.path.normcase(new_abs):
        return True
    try:
        with _db_lock:
            conn = _db()
            try:
                rows = conn.execute(
                    "SELECT * FROM previews WHERE path=? COLLATE NOCASE",
                    (old_abs,)).fetchall()
                if not rows:
                    return True
                for r in rows:
                    new_key = _key_from_parts(
                        new_abs, r["kind"], r["max_side"], r["src_mtime"],
                        r["src_size"], r["dev_hash"], r["edits_hash"])
                    new_rel = f"{new_key[:2]}/{new_key}.jpg"
                    old_rel = r["blob"]
                    try:
                        src, dst = _blob_abs(old_rel), _blob_abs(new_rel)
                        if os.path.isfile(src):
                            os.makedirs(os.path.dirname(dst), exist_ok=True)
                            os.replace(src, dst)
                    except OSError:
                        pass
                    conn.execute("DELETE FROM previews WHERE key=?", (new_key,))
                    conn.execute(
                        "UPDATE previews SET key=?, path=?, blob=? WHERE key=?",
                        (new_key, new_abs, new_rel, r["key"]))
                conn.commit()
            finally:
                conn.close()
        return True
    except Exception as e:
        try:
            send_log(f"preview_cache.rename_path failed: {e}", "warn")
        except Exception:
            pass
        try:
            delete_path(old_path)
        except Exception:
            pass
        return False


def clear(kind=None, path=None, prefix=None):
    """清理预览缓存（可按 kind/path/prefix 过滤）。返回删除统计。"""
    where, args = [], []
    if kind:
        where.append("kind=?"); args.append(kind)
    if path:
        where.append("path=? COLLATE NOCASE")
        args.append(os.path.abspath(os.fspath(path)))
    if prefix:
        pre = os.path.normcase(os.path.abspath(prefix))
        where.append("LOWER(path) LIKE ?")
        args.append(pre.lower() + "%")
    sql = " AND ".join(where) if where else "1=1"
    try:
        n, freed = _delete_rows(sql, tuple(args))
        return {"ok": True, "deleted": n, "freed_bytes": freed}
    except Exception as e:
        return {"ok": False, "error": str(e), "deleted": 0, "freed_bytes": 0}


def prune(cap_bytes=None):
    """按 LRU 淘汰超配额条目。返回删除条数。"""
    cap = int(cap_bytes) if cap_bytes else _cap_bytes()
    drop = []
    with _db_lock:
        conn = _db()
        try:
            drop = _prune_conn(conn, cap)
            conn.commit()
        finally:
            conn.close()
    for b in drop:
        _unlink_blob(b)
    return len(drop)


def sweep():
    """清理孤儿 blob（无行）与缺 blob 的行。返回 {rows, files}。"""
    removed_rows = 0
    removed_files = 0
    try:
        d = cache_dir()
        if not os.path.isdir(d):
            return {"rows": 0, "files": 0}
        known = set()
        with _db_lock:
            conn = _db()
            try:
                rows = conn.execute("SELECT key, blob FROM previews").fetchall()
                for r in rows:
                    known.add(os.path.normcase(os.path.abspath(_blob_abs(r["blob"]))))
                    if not os.path.isfile(_blob_abs(r["blob"])):
                        conn.execute("DELETE FROM previews WHERE key=?", (r["key"],))
                        removed_rows += 1
                conn.commit()
            finally:
                conn.close()
        now = time.time()
        for root, _dirs, files in os.walk(d):
            for fn in files:
                fp = os.path.join(root, fn)
                if os.path.normcase(os.path.abspath(fp)) in known:
                    continue
                if fn.endswith(".tmp"):
                    try:
                        if now - os.path.getmtime(fp) < 300:
                            continue
                    except OSError:
                        continue
                try:
                    if now - os.path.getmtime(fp) >= 300:
                        os.remove(fp)
                        removed_files += 1
                except OSError:
                    pass
    except Exception:
        pass
    return {"rows": removed_rows, "files": removed_files}


# ── 统计 ────────────────────────────────────────────────────────────────────

def _dir_stats(d, exts=(".jpg", ".jpeg", ".png")):
    out = {"dir": d, "count": 0, "bytes": 0}
    try:
        if not os.path.isdir(d):
            return out
        for fn in os.listdir(d):
            if not fn.lower().endswith(exts):
                continue
            fp = os.path.join(d, fn)
            try:
                if os.path.isfile(fp):
                    out["count"] += 1
                    out["bytes"] += os.path.getsize(fp)
            except OSError:
                pass
    except Exception:
        pass
    return out


def stats(include_other=True):
    out = {
        "enabled": enabled(), "cache_dir": cache_dir(),
        "cap_bytes": _cap_bytes(), "render_version": RENDER_VERSION,
        "project_uid": _project_uid(),
        "count": 0, "bytes": 0,
        "by_kind": {k: {"count": 0, "bytes": 0} for k in KINDS},
    }
    try:
        with _db_lock:
            conn = _db()
            try:
                rows = conn.execute(
                    "SELECT kind, COUNT(*) AS n, COALESCE(SUM(bytes),0) AS s "
                    "FROM previews GROUP BY kind").fetchall()
                for r in rows:
                    k = r["kind"]
                    if k in out["by_kind"]:
                        out["by_kind"][k] = {"count": int(r["n"]), "bytes": int(r["s"])}
                    out["count"] += int(r["n"])
                    out["bytes"] += int(r["s"])
            finally:
                conn.close()
    except Exception as e:
        out["error"] = str(e)
    if include_other:
        try:
            import raw_develop
            dev = raw_develop.cache_stats()
        except Exception:
            dev = {"dir": "", "count": 0, "bytes": 0}
        out["other"] = {
            "develop": dev,
            "raw_embedded": _dir_stats(os.path.join(tempfile.gettempdir(), "lenspilot_cache")),
            "thumbs": _dir_stats(os.path.join(get_user_data_dir(), "thumbs")),
        }
        out["total_bytes"] = out["bytes"] + sum(
            int(v.get("bytes") or 0) for v in out["other"].values())
    return out


def clear_others(scope):
    """清理非 preview 缓存：develop / raw_embedded / thumbs。返回删除统计。"""
    deleted = 0
    freed = 0
    if scope in ("develop", "all"):
        try:
            import raw_develop
            r = raw_develop.clear_cache()
            deleted += int(r.get("deleted") or 0)
            freed += int(r.get("freed_bytes") or 0)
        except Exception:
            pass
    if scope in ("raw_embedded", "all"):
        d = os.path.join(tempfile.gettempdir(), "lenspilot_cache")
        try:
            if os.path.isdir(d):
                for fn in os.listdir(d):
                    fp = os.path.join(d, fn)
                    try:
                        sz = os.path.getsize(fp) if os.path.isfile(fp) else 0
                        os.remove(fp)
                        deleted += 1
                        freed += sz
                    except OSError:
                        pass
        except Exception:
            pass
    if scope in ("thumbs", "all"):
        d = os.path.join(get_user_data_dir(), "thumbs")
        try:
            if os.path.isdir(d):
                for fn in os.listdir(d):
                    fp = os.path.join(d, fn)
                    try:
                        sz = os.path.getsize(fp) if os.path.isfile(fp) else 0
                        os.remove(fp)
                        deleted += 1
                        freed += sz
                    except OSError:
                        pass
        except Exception:
            pass
    return deleted, freed


# ── 暂存调度：单后台 worker + 按 path 合并最新任务 ──────────────────────────

_stage_lock = threading.Lock()
_stage_cv = threading.Condition(_stage_lock)
_stage_pending = {}       # normcase(path) -> job {path, kinds, max_side, due}
_stage_thread = None
_stage_seq = 0


def _ensure_worker():
    global _stage_thread
    if _stage_thread is not None and _stage_thread.is_alive():
        return
    _stage_thread = threading.Thread(target=_stage_loop, name="preview-stage",
                                     daemon=True)
    _stage_thread.start()


def _stage_loop():
    while True:
        with _stage_cv:
            while not _stage_pending:
                _stage_cv.wait(timeout=30)
            now = time.time()
            due_job = None
            wait = 30.0
            for key, job in list(_stage_pending.items()):
                if job["due"] <= now:
                    due_job = _stage_pending.pop(key)
                    break
                wait = min(wait, max(0.01, job["due"] - now))
            if due_job is None:
                _stage_cv.wait(timeout=wait)
                continue
        try:
            _run_stage_job(due_job)
        except Exception as e:
            try:
                send_log(f"preview stage failed: {e}", "warn")
            except Exception:
                pass


def _run_stage_job(job):
    path = job.get("path")
    if not path or not enabled():
        return False
    try:
        import editor_render
        result = editor_render.stage_render(path, kinds=job.get("kinds") or ("preview", "thumb"))
        if not result:
            return False
        n = 0
        for item in result:
            if item.get("jpeg"):
                k = put(path, item["kind"], item["max_side"], item["edits"],
                        item["jpeg"], item.get("width"), item.get("height"))
                if k:
                    n += 1
        return n > 0
    except Exception as e:
        try:
            send_log(f"preview stage render failed ({os.path.basename(path)}): {e}", "warn")
        except Exception:
            pass
        return False


def stage(paths, kinds=("preview", "thumb"), delay=1.0, max_side=1280):
    """异步暂存（save 后调用；同路径新任务覆盖旧任务）。返回入队数量。"""
    if not enabled():
        return 0
    if isinstance(paths, str):
        paths = [paths]
    queued = 0
    try:
        _ensure_worker()
        now = time.time()
        with _stage_cv:
            for p in paths or []:
                if not isinstance(p, str) or not p or not os.path.isfile(p):
                    continue
                key = os.path.normcase(os.path.abspath(p))
                _stage_pending[key] = {
                    "path": os.path.abspath(p),
                    "kinds": tuple(kinds or ("preview", "thumb")),
                    "max_side": max_side,
                    "due": now + max(0.0, float(delay or 0.0)),
                }
                queued += 1
            _stage_cv.notify_all()
    except Exception:
        pass
    return queued


def stage_now(path, kinds=("preview", "thumb"), max_side=1280):
    """同步暂存（测试/批量工具）：立即渲染并写入缓存。"""
    if not enabled() or not path or not os.path.isfile(path):
        return False
    return _run_stage_job({"path": os.path.abspath(path), "kinds": tuple(kinds),
                           "max_side": max_side})


def wait_idle(timeout=30.0):
    """等待暂存队列清空（测试用）。返回是否清空。"""
    end = time.time() + timeout
    while time.time() < end:
        with _stage_cv:
            if not _stage_pending:
                return True
        time.sleep(0.05)
    return False


# ── IPC 命令 ────────────────────────────────────────────────────────────────

@command("preview_cache_stats", "project",
         "[项目库] 预览缓存统计（preview/thumb/detail + develop/raw embedded/thumbs）。",
         params_schema={"type": "object", "properties": {
             "include_other": {"type": "boolean"}},
          "additionalProperties": False})
def handle_preview_cache_stats(params):
    inc = True
    if isinstance(params, dict) and params.get("include_other") is not None:
        inc = bool(params.get("include_other"))
    return {"ok": True, **stats(include_other=inc)}


@command("preview_cache_clear", "project",
         "[项目库] 清理预览缓存（scope: preview|develop|raw_embedded|thumbs|all）。",
         params_schema={"type": "object", "properties": {
             "scope": {"type": "string"},
             "kind": {"type": "string"},
             "path": {"type": "string"},
             "prefix": {"type": "string"}},
          "additionalProperties": False})
def handle_preview_cache_clear(params):
    params = params or {}
    scope = str(params.get("scope") or "preview").strip().lower()
    res = {"ok": True, "deleted": 0, "freed_bytes": 0}
    if scope in ("preview", "all"):
        r = clear(kind=params.get("kind"), path=params.get("path"),
                  prefix=params.get("prefix"))
        res["ok"] = res["ok"] and bool(r.get("ok", True))
        res["deleted"] += int(r.get("deleted") or 0)
        res["freed_bytes"] += int(r.get("freed_bytes") or 0)
        if r.get("error"):
            res["error"] = r["error"]
    if scope in ("develop", "raw_embedded", "thumbs", "all"):
        d, f = clear_others(scope)
        res["deleted"] += d
        res["freed_bytes"] += f
    if scope not in ("preview", "all", "develop", "raw_embedded", "thumbs"):
        return {"ok": False, "error": f"invalid scope: {scope}"}
    return res


@command("preview_cache_stage", "project",
         "[项目库] 预热暂存预览缓存（paths 列表；wait=true 同步渲染）。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "kinds": {"type": "array", "items": {"type": "string"}},
             "wait": {"type": "boolean"},
             "delay": {"type": "number"}},
          "additionalProperties": False})
def handle_preview_cache_stage(params):
    params = params or {}
    paths = [p for p in (params.get("paths") or []) if isinstance(p, str) and p]
    kinds = tuple(k for k in (params.get("kinds") or ["preview", "thumb"])
                  if k in KINDS) or ("preview", "thumb")
    if not paths:
        return {"ok": True, "queued": 0, "staged": 0}
    if params.get("wait"):
        n = sum(1 for p in paths if stage_now(p, kinds=kinds))
        return {"ok": True, "queued": len(paths), "staged": n}
    q = stage(paths, kinds=kinds, delay=float(params.get("delay", 0.0) or 0.0))
    return {"ok": True, "queued": q, "staged": 0}


def register_handlers():
    command_registry.register_all()
    send_log("preview_cache module loaded (IPC via command_registry)", "info")
