"""project_store.py — 中央项目库文件（0.15.0，`.lpcat` SQLite）

类似 Lightroom `.lrcat` 的单文件项目库：把每张照片的编辑数据集中存于
<userData>/project.lpcat（可用环境变量 LP_PROJECT_FILE 指定其它项目文件）。

与 `.edit.json` sidecar 的关系（兼容既有全部流程）：
  - 保存：`editor_render.save_edits` 写 sidecar 的同时镜像一份到项目库；
    全部默认值时两边一起清除。
  - 读取：`editor_render.load_edits` 优先 sidecar（可随照片移动/备份），
    缺失或损坏时回退项目库；`has_edits` 同理。
  - 目录改名/删除：`catalog.py` 同步迁移/删除项目库对应行。
  - 0.16.0：schema v2 新增 `previews` 表（预览缓存索引，JPEG 实体在
    <userData>/preview_cache/<project_uid>/ 下，见 preview_cache.py）。

命令（后端内部能力，不在 WebUI 暴露）：
  project_status  查询项目库路径/行数/更新时间
  project_sync    扫描 sidecar 重建/补齐项目库（迁移已有 .edit.json）
"""

import json
import os
import sqlite3
import threading
import time
import uuid

import command_registry
from command_registry import command
from service import send_log
from utils import get_user_data_dir

SCHEMA_VERSION = 2
PROJECT_FILENAME = "project.lpcat"
_lock = threading.Lock()
_ready = set()      # 已初始化过的 db path
_uid_cache = {}     # db path -> project_uid


def project_path():
    override = os.environ.get("LP_PROJECT_FILE", "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.abspath(os.path.join(get_user_data_dir(), PROJECT_FILENAME))


def _norm(p):
    return os.path.abspath(os.fspath(p))


def _connect(path=None):
    p = path or project_path()
    existed = os.path.isfile(p)
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(p, timeout=10, check_same_thread=False)
    if not existed:
        _ready.discard(p)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=10000")
    except Exception:
        pass
    _ensure(conn, p)
    return conn


def _ensure(conn, p):
    if p in _ready:
        return
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS edits (
                path TEXT PRIMARY KEY COLLATE NOCASE,
                edits_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_edits_updated ON edits(updated_at);
            CREATE TABLE IF NOT EXISTS previews (
                key TEXT PRIMARY KEY,
                path TEXT NOT NULL COLLATE NOCASE,
                kind TEXT NOT NULL,
                max_side INTEGER NOT NULL,
                edits_hash TEXT NOT NULL,
                dev_hash TEXT NOT NULL DEFAULT '',
                src_mtime INTEGER NOT NULL,
                src_size INTEGER NOT NULL,
                width INTEGER,
                height INTEGER,
                bytes INTEGER NOT NULL,
                blob TEXT NOT NULL,
                render_ver INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                last_used_at INTEGER NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_previews_path ON previews(path);
            CREATE INDEX IF NOT EXISTS idx_previews_lru ON previews(last_used_at);
        """)
        now = str(int(time.time()))
        for k, v in (("created_at", now), ("updated_at", now),
                     ("app_schema", "lenspilot.project.v1")):
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (k, v))
        if not _get_meta(conn, "project_uid"):
            _set_meta(conn, "project_uid", uuid.uuid4().hex)
        try:
            old_ver = int(_get_meta(conn, "schema_version", "1") or 1)
        except (TypeError, ValueError):
            old_ver = 1
        if old_ver < SCHEMA_VERSION:
            _set_meta(conn, "schema_version", SCHEMA_VERSION)
        conn.commit()
        _ready.add(p)
        _uid_cache[p] = _get_meta(conn, "project_uid", "") or ""
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def _set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def _get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def connect():
    """打开（并在需要时迁移）当前项目库连接；调用方负责 close()。"""
    return _connect()


def project_uid():
    """项目库唯一 ID（缓存目录命名空间）；库不可用时回退 'default'。"""
    p = project_path()
    if p in _uid_cache:
        return _uid_cache[p] or "default"
    if not os.path.isfile(p):
        return "default"
    try:
        conn = _connect(p)
        try:
            uid = _get_meta(conn, "project_uid", "") or ""
        finally:
            conn.close()
        if uid:
            _uid_cache[p] = uid
            return uid
    except Exception:
        pass
    return "default"


# ── 编辑数据 CRUD ────────────────────────────────────────────────────────────

def _dumps(edits):
    return json.dumps(edits, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def put_edits(path, edits):
    """写入/更新一条照片编辑快照（空 dict = 删除）。返回 bool。"""
    if not path:
        return False
    p = _norm(path)
    if not isinstance(edits, dict) or not edits:
        return delete_edits(p)
    try:
        raw = _dumps(edits)
    except Exception:
        return False
    try:
        with _lock:
            conn = _connect()
            try:
                now = int(time.time())
                conn.execute(
                    "INSERT INTO edits(path,edits_json,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(path) DO UPDATE SET edits_json=excluded.edits_json, "
                    "updated_at=excluded.updated_at",
                    (p, raw, now))
                _set_meta(conn, "updated_at", now)
                conn.commit()
                return True
            finally:
                conn.close()
    except Exception as e:
        send_log(f"project_store.put_edits failed: {e}", "warn")
        return False


def delete_edits(path):
    if not path:
        return False
    p = _norm(path)
    try:
        if not os.path.isfile(project_path()):
            return True
        with _lock:
            conn = _connect()
            try:
                conn.execute("DELETE FROM edits WHERE path=? COLLATE NOCASE", (p,))
                _set_meta(conn, "updated_at", int(time.time()))
                conn.commit()
                return True
            finally:
                conn.close()
    except Exception as e:
        send_log(f"project_store.delete_edits failed: {e}", "warn")
        return False


def rename_edits(old_path, new_path):
    """照片改名/移动时迁移项目库行（catalog_rename_photo 调用）。"""
    if not old_path or not new_path:
        return False
    old_p, new_p = _norm(old_path), _norm(new_path)
    if os.path.normcase(old_p) == os.path.normcase(new_p):
        return True
    try:
        if not os.path.isfile(project_path()):
            return True
        with _lock:
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT edits_json FROM edits WHERE path=? COLLATE NOCASE",
                    (old_p,)).fetchone()
                if not row:
                    return True
                conn.execute("DELETE FROM edits WHERE path=? COLLATE NOCASE", (new_p,))
                conn.execute("UPDATE edits SET path=?, updated_at=? WHERE path=? COLLATE NOCASE",
                             (new_p, int(time.time()), old_p))
                _set_meta(conn, "updated_at", int(time.time()))
                conn.commit()
                return True
            finally:
                conn.close()
    except Exception as e:
        send_log(f"project_store.rename_edits failed: {e}", "warn")
        return False


def get_raw_edits(path):
    """读取项目库中保存的非默认编辑 dict；不存在/损坏返回 None。"""
    if not path:
        return None
    p = _norm(path)
    dbp = project_path()
    if not os.path.isfile(dbp):
        return None
    try:
        conn = _connect(dbp)
        try:
            row = conn.execute(
                "SELECT edits_json FROM edits WHERE path=? COLLATE NOCASE",
                (p,)).fetchone()
            if not row:
                return None
            data = json.loads(row["edits_json"])
            return data if isinstance(data, dict) else None
        finally:
            conn.close()
    except Exception:
        return None


get_edits = get_raw_edits


def has_edits(path):
    if not path:
        return False
    p = _norm(path)
    dbp = project_path()
    if not os.path.isfile(dbp):
        return False
    try:
        conn = _connect(dbp)
        try:
            row = conn.execute(
                "SELECT 1 FROM edits WHERE path=? COLLATE NOCASE", (p,)).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:
        return False


def list_paths(prefix=None):
    dbp = project_path()
    if not os.path.isfile(dbp):
        return []
    try:
        conn = _connect(dbp)
        try:
            rows = conn.execute(
                "SELECT path FROM edits ORDER BY path COLLATE NOCASE").fetchall()
            out = [r["path"] for r in rows]
        finally:
            conn.close()
        if prefix:
            pre = os.path.normcase(os.path.abspath(prefix))
            out = [p for p in out if os.path.normcase(p).startswith(pre)]
        return out
    except Exception:
        return []


def stats():
    dbp = project_path()
    out = {
        "path": dbp, "filename": os.path.basename(dbp), "exists": os.path.isfile(dbp),
        "schema_version": SCHEMA_VERSION, "edit_count": 0,
        "created_at": None, "updated_at": None, "size_bytes": 0,
        "project_uid": project_uid() if os.path.isfile(dbp) else None,
    }
    if not out["exists"]:
        return out
    try:
        out["size_bytes"] = os.path.getsize(dbp)
        conn = _connect(dbp)
        try:
            out["schema_version"] = int(_get_meta(conn, "schema_version", SCHEMA_VERSION))
            out["created_at"] = _get_meta(conn, "created_at")
            out["updated_at"] = _get_meta(conn, "updated_at")
            row = conn.execute("SELECT COUNT(*) AS n FROM edits").fetchone()
            out["edit_count"] = int(row["n"]) if row else 0
        finally:
            conn.close()
    except Exception as e:
        out["error"] = str(e)
    return out


# ── 从 sidecar 同步（迁移已有 .edit.json） ───────────────────────────────────

def sync_from_sidecars(paths=None, source_dir=None):
    """扫描 sidecar（或显式 paths）写入项目库；返回统计。"""
    scanned = updated = skipped = 0
    errors = []
    targets = []
    if paths:
        for p in paths:
            if isinstance(p, str) and p.strip():
                targets.append(_norm(p))
    elif source_dir:
        sd = os.path.abspath(str(source_dir))
        for root, dirs, files in os.walk(sd):
            dirs[:] = [d for d in dirs if d.lower() not in (".lenspilot",)]
            for f in files:
                if f.lower().endswith(".edit.json"):
                    targets.append(os.path.join(root, f[:-len(".edit.json")]))
    else:
        try:
            import catalog_db as db
            for r in db.root_list():
                rp = r.get("path") if isinstance(r, dict) else None
                if rp and os.path.isdir(rp):
                    for root, dirs, files in os.walk(rp):
                        dirs[:] = [d for d in dirs if d.lower() not in (".lenspilot",)]
                        for f in files:
                            if f.lower().endswith(".edit.json"):
                                targets.append(os.path.join(root, f[:-len(".edit.json")]))
        except Exception as e:
            errors.append(str(e))
    seen = set()
    for p in targets:
        key = os.path.normcase(p)
        if key in seen:
            continue
        seen.add(key)
        sc = p + ".edit.json"
        if not os.path.isfile(sc):
            skipped += 1
            continue
        scanned += 1
        try:
            with open(sc, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                skipped += 1
                continue
            if not data:
                delete_edits(p)
                skipped += 1
                continue
            if put_edits(p, data):
                updated += 1
            else:
                skipped += 1
        except Exception as e:
            errors.append(f"{os.path.basename(sc)}: {e}")
    return {"ok": True, "scanned": scanned, "updated": updated,
            "skipped": skipped, "errors": errors[:20]}


# ── IPC 命令（后端内部能力；不在 WebUI 暴露） ─────────────────────────────────

@command("project_status", "project",
         "[项目库] 查询中央项目库文件（.lpcat）路径 / 编辑行数 / 更新时间。只读。",
         params_schema={"type": "object", "properties": {}})
def handle_project_status(params):
    return {"ok": True, **stats()}


@command("project_sync", "project",
         "[项目库] 扫描 .edit.json sidecar 重建/补齐中央项目库（迁移已有编辑记录）。",
         params_schema={"type": "object", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}},
             "source_dir": {"type": "string"}},
          "additionalProperties": False})
def handle_project_sync(params):
    return sync_from_sidecars(paths=(params or {}).get("paths"),
                              source_dir=(params or {}).get("source_dir"))


def register_handlers():
    command_registry.register_all()
    send_log("project_store module loaded (IPC via command_registry)", "info")
