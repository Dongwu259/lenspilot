"""catalog_db.py — DAM 目录库（0.10.0）

catalog.db 存目录 root、照片索引、用户元数据（个人星级 / 色标 / 旗标 / 关键词）、
收藏夹与智能收藏。与 scores.db 分离：清评分缓存不影响目录元数据；目录也不依赖
是否评分，导入即索引。

身份 = 规范化绝对路径（Windows 大小写不敏感，path 列 COLLATE NOCASE）；
rel_dir 存相对 root 的目录，统一 '/' 分隔，用于文件夹树与 root 重连。
增量判定 size+mtime；扫描没见到的行标 online=0，不删行（离线照片仍保留元数据）。

线程安全：每次调用从池里取短连接（WAL），与 score_cache.py 同口径。
"""

import json
import os
import sqlite3
import threading
import time
from queue import Queue, Empty

from service import send_log
from utils import get_user_data_dir

SCHEMA_VERSION = 2

_db_path = os.path.join(get_user_data_dir(), "catalog.db")
_scores_db_path = os.path.join(get_user_data_dir(), "scores.db")
try:
    os.makedirs(get_user_data_dir(), exist_ok=True)
except Exception:
    pass

_pool = Queue(maxsize=4)
_pool_lock = threading.Lock()
_pool_count = 0
_pool_max = 4


def _connect():
    """Get a connection from the pool, or create one if under limit."""
    try:
        return _pool.get(block=False)
    except Empty:
        pass
    global _pool_count
    with _pool_lock:
        if _pool_count < _pool_max:
            _pool_count += 1
            conn = sqlite3.connect(_db_path, timeout=10, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
    return _pool.get(block=True, timeout=30)


def _release(conn):
    try:
        _pool.put(conn, block=False)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def close_pool():
    """关闭池内连接（clear_user_data 删库前调用；Windows 下打开的文件无法删除）。"""
    global _pool_count
    while True:
        try:
            conn = _pool.get(block=False)
        except Empty:
            break
        try:
            conn.close()
        except Exception:
            pass
    with _pool_lock:
        _pool_count = 0


def _init():
    try:
        os.makedirs(get_user_data_dir(), exist_ok=True)
    except Exception:
        pass
    conn = _connect()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS roots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                added_at INTEGER NOT NULL,
                last_scan_at INTEGER,
                online INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS photos (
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
                title TEXT DEFAULT '',
                caption TEXT DEFAULT '',
                creator TEXT DEFAULT '',
                copyright TEXT DEFAULT '',
                location TEXT DEFAULT '',
                meta_updated_at INTEGER,
                imported_at INTEGER NOT NULL,
                online INTEGER DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS idx_photos_root_dir ON photos(root_id, rel_dir);
            CREATE INDEX IF NOT EXISTS idx_photos_date ON photos(date_taken);
            CREATE INDEX IF NOT EXISTS idx_photos_rating ON photos(rating);
            CREATE INDEX IF NOT EXISTS idx_photos_online ON photos(online);
            CREATE TABLE IF NOT EXISTS keywords (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE
            );
            CREATE TABLE IF NOT EXISTS photo_keywords (
                photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
                keyword_id INTEGER NOT NULL REFERENCES keywords(id) ON DELETE CASCADE,
                PRIMARY KEY (photo_id, keyword_id)
            );
            CREATE INDEX IF NOT EXISTS idx_pk_keyword ON photo_keywords(keyword_id);
            CREATE TABLE IF NOT EXISTS collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS collection_photos (
                collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (collection_id, photo_id)
            );
            CREATE TABLE IF NOT EXISTS smart_collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                query_json TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
        """)
        # v2（0.14.0）：IPTC 元数据列；老库仅 ADD COLUMN，不重建表、不丢数据
        have_cols = {r[1] for r in conn.execute("PRAGMA table_info(photos)").fetchall()}
        for col in ("title", "caption", "creator", "copyright", "location"):
            if col not in have_cols:
                conn.execute(
                    f"ALTER TABLE photos ADD COLUMN {col} TEXT DEFAULT ''")
        cur = conn.execute("PRAGMA user_version")
        if (cur.fetchone()[0] or 0) < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    except Exception as e:
        send_log(f"catalog_db init failed: {e}", "error")
    finally:
        _release(conn)


_init()


# ── 通用小工具 ──────────────────────────────────────────────────────────────

def norm_path(path):
    """规范化绝对路径（不做大小写转换；path 列本身 NOCASE）。"""
    return os.path.normpath(os.path.abspath(path))


def _now():
    return int(time.time())


def _like_escape(s):
    return (s or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _stack_key_sql(alias="p"):
    """堆叠键：同 root / 同目录 / 同 stem（忽略大小写）。

    ext 列含前导点，stem = name 去掉末尾 ext。RAW+JPEG 同 stem 折叠成一组，
    主图取 is_raw 优先（见 photo_query 的 ROW_NUMBER）。
    """
    return (f"{alias}.root_id || '|' || lower({alias}.rel_dir) || '|' || "
            f"lower(substr({alias}.name, 1, length({alias}.name) - length({alias}.ext)))")


def _row_to_photo(row):
    if not row:
        return None
    d = dict(row)
    d["is_raw"] = bool(d.get("is_raw"))
    d["online"] = bool(d.get("online"))
    return d


# ── roots ───────────────────────────────────────────────────────────────────

def root_list():
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT r.*, COUNT(p.id) AS photo_count,
                   SUM(CASE WHEN p.online = 1 THEN 1 ELSE 0 END) AS online_count
            FROM roots r LEFT JOIN photos p ON p.root_id = r.id
            GROUP BY r.id ORDER BY r.added_at
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def root_get(root_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM roots WHERE id=?", (root_id,)).fetchone()
        return dict(row) if row else None
    finally:
        _release(conn)


def root_add(path, name=None):
    """插入 root；path 已存在返回现有 id。"""
    path = norm_path(path)
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM roots WHERE path=? COLLATE NOCASE", (path,)).fetchone()
        if row:
            return row["id"], False
        cur = conn.execute(
            "INSERT INTO roots (path, name, added_at) VALUES (?, ?, ?)",
            (path, name or os.path.basename(path.rstrip("\\/")) or path, _now()))
        conn.commit()
        return cur.lastrowid, True
    finally:
        _release(conn)


def root_update(root_id, path=None, online=None, last_scan_at=None):
    conn = _connect()
    try:
        sets, vals = [], []
        if path is not None:
            sets.append("path=?")
            vals.append(norm_path(path))
        if online is not None:
            sets.append("online=?")
            vals.append(1 if online else 0)
        if last_scan_at is not None:
            sets.append("last_scan_at=?")
            vals.append(int(last_scan_at))
        if sets:
            vals.append(root_id)
            conn.execute(f"UPDATE roots SET {', '.join(sets)} WHERE id=?", vals)
            conn.commit()
    finally:
        _release(conn)


def root_remove(root_id):
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM roots WHERE id=?", (root_id,))
            conn.execute("DELETE FROM keywords WHERE id NOT IN "
                         "(SELECT DISTINCT keyword_id FROM photo_keywords)")
    finally:
        _release(conn)


def root_overlap(path):
    """返回与新 path 互相嵌套的现有 root（含相同路径），用于拒绝重复导入。"""
    path = norm_path(path)
    low = path.lower()
    for r in root_list():
        rp = norm_path(r["path"])
        rl = rp.lower()
        if low == rl:
            return r
        sep = "\\" if "\\" in path else "/"
        if low.startswith(rl + sep) or rl.startswith(low + sep):
            return r
    return None


# ── photos：导入/增量 ───────────────────────────────────────────────────────

def photo_scan_state(root_id):
    """root 下现有行：{normcase(path): {id,size,mtime,online}}，供增量对比。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, path, size, mtime, online FROM photos WHERE root_id=?",
            (root_id,)).fetchall()
        return {os.path.normcase(r["path"]): dict(r) for r in rows}
    finally:
        _release(conn)


def normalize_keyword(name, max_depth=6):
    """规范化关键词：`|` 为层级分隔符，兼容 `/` 输入，去空段并限制深度。"""
    s = str(name or "").strip()
    if not s:
        return ""
    parts = [p.strip() for p in s.replace("|", "/").split("/") if p.strip()]
    return "|".join(parts[:max_depth])


def photo_upsert_batch(root_id, rows):
    """批量插入/更新扫描结果。rows: dicts（path/name/rel_dir/ext/size/mtime/
    width/height/is_raw/camera/.../date_taken/date_src；新行可带 keywords 列表）。

    已存在行只更新扫描字段，不碰用户元数据（rating/label/flag/keywords/时间戳）。
    """
    if not rows:
        return
    now = _now()
    conn = _connect()
    try:
        with conn:
            for r in rows:
                conn.execute("""
                    INSERT INTO photos (
                        root_id, path, name, rel_dir, ext, size, mtime,
                        width, height, is_raw, camera, lens, iso, aperture,
                        shutter, focal_length, date_taken, date_src,
                        rating, label, flag,
                        title, caption, creator, copyright, location,
                        meta_updated_at, imported_at, online)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
                    ON CONFLICT(path) DO UPDATE SET
                        root_id=excluded.root_id, name=excluded.name,
                        rel_dir=excluded.rel_dir, ext=excluded.ext,
                        size=excluded.size, mtime=excluded.mtime,
                        width=excluded.width, height=excluded.height,
                        is_raw=excluded.is_raw, camera=excluded.camera,
                        lens=excluded.lens, iso=excluded.iso,
                        aperture=excluded.aperture, shutter=excluded.shutter,
                        focal_length=excluded.focal_length,
                        date_taken=excluded.date_taken, date_src=excluded.date_src,
                        online=1
                """, (
                    root_id, r["path"], r["name"], r.get("rel_dir", ""), r["ext"],
                    int(r.get("size") or 0), int(r.get("mtime") or 0),
                    r.get("width"), r.get("height"), 1 if r.get("is_raw") else 0,
                    r.get("camera"), r.get("lens"), r.get("iso"),
                    r.get("aperture"), r.get("shutter"), r.get("focal_length"),
                    r.get("date_taken"), r.get("date_src"),
                    max(0, min(5, int(r.get("rating") or 0))), r.get("label") or "",
                    1 if int(r.get("flag") or 0) > 0 else
                    (-1 if int(r.get("flag") or 0) < 0 else 0),
                    str(r.get("title") or "")[:512], str(r.get("caption") or "")[:4096],
                    str(r.get("creator") or "")[:256], str(r.get("copyright") or "")[:512],
                    str(r.get("location") or "")[:256],
                    now if r.get("_xmp_seeded") else None,
                    now))
                kws = r.get("keywords") or []
                if kws and r.get("_new"):
                    pid_row = conn.execute(
                        "SELECT id FROM photos WHERE path=? COLLATE NOCASE",
                        (r["path"],)).fetchone()
                    if pid_row:
                        _set_keywords_conn(conn, pid_row["id"], kws, clean=False)
            conn.execute("DELETE FROM keywords WHERE id NOT IN "
                         "(SELECT DISTINCT keyword_id FROM photo_keywords)")
    except Exception as e:
        send_log(f"catalog photo_upsert_batch failed: {e}", "error")
        raise
    finally:
        _release(conn)


def photo_delete(photo_ids):
    if not photo_ids:
        return 0
    conn = _connect()
    try:
        with conn:
            n = 0
            for pid in photo_ids:
                cur = conn.execute("DELETE FROM photos WHERE id=?", (int(pid),))
                n += cur.rowcount
            conn.execute("DELETE FROM keywords WHERE id NOT IN "
                         "(SELECT DISTINCT keyword_id FROM photo_keywords)")
        return n
    finally:
        _release(conn)


def photo_update_path_meta(photo_id, path, name, ext, size, mtime, is_raw):
    """文件重命名后更新路径/文件名/大小（保留 root_id/rel_dir 与用户元数据）。"""
    conn = _connect()
    try:
        with conn:
            conn.execute("""
                UPDATE photos SET path=?, name=?, ext=?, size=?, mtime=?, is_raw=?
                WHERE id=?
            """, (norm_path(path), name, ext, int(size), int(mtime),
                  1 if is_raw else 0, int(photo_id)))
    finally:
        _release(conn)
    return photo_get(photo_id)


def photo_mark_offline(photo_ids):
    if not photo_ids:
        return
    conn = _connect()
    try:
        with conn:
            for pid in photo_ids:
                conn.execute("UPDATE photos SET online=0 WHERE id=?", (pid,))
    finally:
        _release(conn)


def photo_update_paths(mapping):
    """root 重连：{photo_id: new_path}，同时标记 online。"""
    conn = _connect()
    try:
        with conn:
            for pid, path in mapping.items():
                conn.execute(
                    "UPDATE photos SET path=?, online=1 WHERE id=?",
                    (norm_path(path), pid))
    finally:
        _release(conn)


# ── photos：查询 ─────────────────────────────────────────────────────────────

def _attach_keywords(conn, items):
    if not items:
        return
    ids = [p["id"] for p in items]
    qs = ",".join("?" * len(ids))
    rows = conn.execute(f"""
        SELECT pk.photo_id, k.name FROM photo_keywords pk
        JOIN keywords k ON k.id = pk.keyword_id
        WHERE pk.photo_id IN ({qs}) ORDER BY k.name COLLATE NOCASE
    """, ids).fetchall()
    by_id = {p["id"]: [] for p in items}
    for r in rows:
        by_id[r["photo_id"]].append(r["name"])
    for p in items:
        p["keywords"] = by_id.get(p["id"], [])


def photo_query(root_id=None, rel_dir=None, collection_id=None, keyword=None,
                rating_min=None, rating_eq=None, label=None, flag=None,
                online_only=True, text=None, sort="date", desc=True,
                limit=200, offset=0, smart_query=None,
                score_version=None, ai_min=None, ai_keep=None, ai_state=None,
                stacked=False):
    """目录列表/搜索。smart_query 是保存的筛选 dict（会与显式参数合并）。

    stacked=True：同目录同 stem 的 RAW+JPEG 折叠成一组（RAW 为主图），
    total 是组数，每行带 stack_count；筛选先按行生效再分组，组内任一张命中
    整组仍显示。
    """
    if smart_query:
        root_id = smart_query.get("root_id", root_id)
        rel_dir = smart_query.get("folder", rel_dir)
        collection_id = smart_query.get("collection_id", collection_id)
        keyword = smart_query.get("keyword", keyword)
        rating_min = smart_query.get("rating_min", rating_min)
        rating_eq = smart_query.get("rating_eq", rating_eq)
        label = smart_query.get("label", label)
        flag = smart_query.get("flag", flag)
        text = smart_query.get("query", text)
        online_only = smart_query.get("online_only", online_only)

    where, args = [], []
    if root_id:
        where.append("p.root_id=?")
        args.append(int(root_id))
    if collection_id:
        collection_id = int(collection_id)
    if rel_dir:
        prefix = rel_dir.strip("/").replace("\\", "/")
        esc = _like_escape(prefix)
        where.append("(p.rel_dir = ? OR p.rel_dir LIKE ? ESCAPE '\\')")
        args += [prefix, esc + "/%"]
    if collection_id:
        where.append("EXISTS (SELECT 1 FROM collection_photos cp "
                     "WHERE cp.photo_id=p.id AND cp.collection_id=?)")
        args.append(int(collection_id))
    if keyword:
        # 层级关键词：父级命中自身及所有后代（父|子|…）
        kw = str(keyword).strip()
        where.append("EXISTS (SELECT 1 FROM photo_keywords pk "
                     "JOIN keywords k ON k.id=pk.keyword_id "
                     "WHERE pk.photo_id=p.id AND (k.name=? COLLATE NOCASE "
                     "OR k.name LIKE ? ESCAPE '\\' COLLATE NOCASE))")
        args.append(kw)
        args.append(_like_escape(kw) + "|%")
    if rating_min is not None:
        where.append("p.rating>=?")
        args.append(int(rating_min))
    if rating_eq is not None:
        where.append("p.rating=?")
        args.append(int(rating_eq))
    if label:
        where.append("p.label=? COLLATE NOCASE")
        args.append(label)
    if flag is not None and flag != "":
        where.append("p.flag=?")
        args.append(int(flag))
    if online_only:
        where.append("p.online=1")
    if text:
        like = "%" + _like_escape(text) + "%"
        where.append("(p.name LIKE ? ESCAPE '\\' OR p.camera LIKE ? ESCAPE '\\' "
                     "OR p.lens LIKE ? ESCAPE '\\' OR p.title LIKE ? ESCAPE '\\' "
                     "OR p.caption LIKE ? ESCAPE '\\' OR p.creator LIKE ? ESCAPE '\\' "
                     "OR p.copyright LIKE ? ESCAPE '\\' OR p.location LIKE ? ESCAPE '\\' "
                     "OR EXISTS ("
                     "SELECT 1 FROM photo_keywords pk JOIN keywords k "
                     "ON k.id=pk.keyword_id WHERE pk.photo_id=p.id "
                     "AND k.name LIKE ? ESCAPE '\\'))")
        args += [like, like, like, like, like, like, like, like, like]

    limit = max(1, min(int(limit or 200), 1000))
    offset = max(0, int(offset or 0))

    conn = _connect()
    joined = False
    try:
        if score_version and os.path.isfile(_scores_db_path):
            # 连接池复用：已 attach 就直接用；不要每查询 detach（DETACH 会因
            # 未关闭的游标失败，随后 attach 报 already in use → AI 字段时有时无）。
            try:
                attached = any(r[1] == "scores"
                               for r in conn.execute("PRAGMA database_list").fetchall())
            except Exception:
                attached = False
            if attached:
                joined = True
            else:
                try:
                    conn.execute("ATTACH DATABASE ? AS scores", (_scores_db_path,))
                    joined = True
                except Exception as e:
                    joined = False
                    send_log(f"catalog: attach scores.db failed: {e}", "warn")

        join_sql = (" LEFT JOIN scores.scores sc ON sc.path=p.path COLLATE NOCASE "
                    "AND sc.model_version=?" if joined else "")
        join_args = [score_version] if joined else []

        # AI 结果筛选（没有评分库时：未评分=全部，其余=无匹配）
        if ai_state == "scored":
            where.append("sc.score IS NOT NULL" if joined else "1=0")
        elif ai_state == "unscored":
            if joined:
                where.append("sc.score IS NULL")
        if ai_keep in ("pick", "keep", 1):
            where.append("sc.manual_keep=1" if joined else "1=0")
        elif ai_keep in ("reject", -1):
            where.append("sc.manual_keep=-1" if joined else "1=0")
        elif ai_keep in ("none", "unflagged", 0):
            where.append("(sc.manual_keep=0 OR sc.manual_keep IS NULL)"
                         if joined else "1=0")
        if ai_min is not None:
            where.append("sc.score>=?" if joined else "1=0")
            if joined:
                args.append(float(ai_min))

        order_map = {
            "date": "p.date_taken", "name": "p.name COLLATE NOCASE",
            "imported": "p.imported_at", "rating": "p.rating",
            "camera": "p.camera COLLATE NOCASE",
            "ai": "sc.score" if joined else "p.date_taken",
        }
        order = order_map.get(sort or "date", "p.date_taken")
        direction = "DESC" if desc else "ASC"
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        cols = ("p.*, sc.score AS ai_score, sc.manual_keep AS ai_keep"
                if joined else "p.*, NULL AS ai_score, NULL AS ai_keep")

        counts = {}
        if stacked:
            key = _stack_key_sql("p")
            total = conn.execute(
                f"SELECT COUNT(*) FROM (SELECT 1 FROM photos p{join_sql}{wsql} "
                f"GROUP BY {key})",
                join_args + args).fetchone()[0]
            inner = (f"SELECT {cols}, {key} AS stack_key, "
                     f"ROW_NUMBER() OVER (PARTITION BY {key} "
                     f"ORDER BY p.is_raw DESC, p.id) AS rn "
                     f"FROM photos p{join_sql}{wsql}")
            # 外层用裸列名：子查询的输出列已去掉 p. 前缀
            outer_order = {
                "date": "date_taken", "name": "name COLLATE NOCASE",
                "imported": "imported_at", "rating": "rating",
                "camera": "camera COLLATE NOCASE",
                "ai": "ai_score" if joined else "date_taken",
            }.get(sort or "date", "date_taken")
            rows = conn.execute(
                f"SELECT * FROM ({inner}) WHERE rn=1 "
                f"ORDER BY {outer_order} {direction}, id LIMIT ? OFFSET ?",
                join_args + args + [limit, offset]).fetchall()
            keys = [r["stack_key"] for r in rows]
            if keys:
                ph = ",".join("?" * len(keys))
                crows = conn.execute(
                    f"SELECT stack_key, COUNT(*) AS n FROM ("
                    f"SELECT {key} AS stack_key FROM photos p{join_sql}{wsql}) "
                    f"WHERE stack_key IN ({ph}) GROUP BY stack_key",
                    join_args + args + keys).fetchall()
                counts = {r["stack_key"]: r["n"] for r in crows}
        else:
            total = conn.execute(
                f"SELECT COUNT(*) FROM photos p{join_sql}{wsql}",
                join_args + args).fetchone()[0]
            rows = conn.execute(
                f"SELECT {cols} FROM photos p{join_sql}{wsql} "
                f"ORDER BY {order} {direction}, p.id LIMIT ? OFFSET ?",
                join_args + args + [limit, offset]).fetchall()
        items = [_row_to_photo(r) for r in rows]
        if stacked:
            for it in items:
                it["stack_count"] = counts.get(it.get("stack_key"), 1)
                it.pop("rn", None)
        _attach_keywords(conn, items)
        return {"items": items, "total": total, "limit": limit, "offset": offset}
    finally:
        _release(conn)


def photo_get(photo_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if not row:
            return None
        item = _row_to_photo(row)
        _attach_keywords(conn, [item])
        item["collections"] = [dict(r) for r in conn.execute("""
            SELECT c.id, c.name FROM collections c
            JOIN collection_photos cp ON cp.collection_id=c.id
            WHERE cp.photo_id=? ORDER BY c.name COLLATE NOCASE
        """, (photo_id,)).fetchall()]
        return item
    finally:
        _release(conn)


def photo_get_many(photo_ids):
    if not photo_ids:
        return []
    qs = ",".join("?" * len(photo_ids))
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT * FROM photos WHERE id IN ({qs})",
                            [int(i) for i in photo_ids]).fetchall()
        items = [_row_to_photo(r) for r in rows]
        _attach_keywords(conn, items)
        return items
    finally:
        _release(conn)


def photo_get_by_path(path):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photos WHERE path=? COLLATE NOCASE",
                           (norm_path(path),)).fetchone()
        if not row:
            return None
        item = _row_to_photo(row)
        _attach_keywords(conn, [item])
        return item
    finally:
        _release(conn)


def photo_paths_by_ids(photo_ids):
    if not photo_ids:
        return []
    qs = ",".join("?" * len(photo_ids))
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT id, path, name FROM photos WHERE id IN ({qs})",
                            [int(i) for i in photo_ids]).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def photos_sharing_stem(path):
    """RAW+JPEG 同 stem 共用 sidecar / 同一堆叠：返回同目录同 basename 的所有行。"""
    path = norm_path(path)
    stem = os.path.splitext(path)[0]
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, path, name, ext, is_raw, size, online FROM photos "
            "WHERE path LIKE ? ESCAPE '\\' COLLATE NOCASE",
            (_like_escape(stem) + ".%",)).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def photos_under_root(root_id):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, path, rel_dir, name FROM photos WHERE root_id=?",
            (int(root_id),)).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def folders(root_id=None, online_only=True):
    conn = _connect()
    try:
        where, args = [], []
        if root_id:
            where.append("root_id=?")
            args.append(int(root_id))
        if online_only:
            where.append("online=1")
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            f"SELECT root_id, rel_dir, COUNT(*) AS count FROM photos{wsql} "
            f"GROUP BY root_id, rel_dir", args).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def keyword_list(root_id=None, online_only=True):
    conn = _connect()
    try:
        where, args = [], []
        if root_id:
            where.append("p.root_id=?")
            args.append(int(root_id))
        if online_only:
            where.append("p.online=1")
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(f"""
            SELECT k.name, COUNT(*) AS count FROM keywords k
            JOIN photo_keywords pk ON pk.keyword_id=k.id
            JOIN photos p ON p.id=pk.photo_id{wsql}
            GROUP BY k.id ORDER BY count DESC, k.name COLLATE NOCASE
        """, args).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def stats():
    conn = _connect()
    try:
        def one(sql):
            return conn.execute(sql).fetchone()[0] or 0
        return {
            "photos": one("SELECT COUNT(*) FROM photos"),
            "online": one("SELECT COUNT(*) FROM photos WHERE online=1"),
            "roots": one("SELECT COUNT(*) FROM roots"),
            "keywords": one("SELECT COUNT(*) FROM keywords"),
            "collections": one("SELECT COUNT(*) FROM collections"),
            "smart_collections": one("SELECT COUNT(*) FROM smart_collections"),
        }
    finally:
        _release(conn)


# ── 用户元数据 ──────────────────────────────────────────────────────────────

def _set_keywords_conn(conn, photo_id, names, clean=True):
    """替换照片关键词（层级用 | 分隔；自动规范化/去空/去重）。"""
    cleaned, seen = [], set()
    for n in names or []:
        n = normalize_keyword(n)
        if not n:
            continue
        key = n.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(n)
    conn.execute("DELETE FROM photo_keywords WHERE photo_id=?", (photo_id,))
    for name in cleaned:
        conn.execute("INSERT OR IGNORE INTO keywords (name) VALUES (?)", (name,))
        row = conn.execute("SELECT id FROM keywords WHERE name=? COLLATE NOCASE",
                           (name,)).fetchone()
        if row:
            conn.execute(
                "INSERT OR IGNORE INTO photo_keywords (photo_id, keyword_id) VALUES (?,?)",
                (photo_id, row["id"]))
    if clean:
        conn.execute("DELETE FROM keywords WHERE id NOT IN "
                     "(SELECT DISTINCT keyword_id FROM photo_keywords)")
    return cleaned


def photo_set_keywords(photo_id, names):
    conn = _connect()
    try:
        with conn:
            return _set_keywords_conn(conn, photo_id, names)
    finally:
        _release(conn)


def photo_update_meta(photo_id, rating=None, label=None, flag=None,
                      keywords=None, keywords_add=None, keywords_remove=None,
                      title=None, caption=None, creator=None,
                      copyright=None, location=None):
    """更新单张照片的用户元数据；keywords 为整组替换，add/remove 为增量。

    title/caption/creator/copyright/location: None=不改，字符串=写入（trim/截断）。
    """
    conn = _connect()
    try:
        with conn:
            sets, vals = ["meta_updated_at=?"], [_now()]
            if rating is not None:
                sets.append("rating=?")
                vals.append(max(0, min(5, int(rating))))
            if label is not None:
                sets.append("label=?")
                vals.append(str(label or ""))
            if flag is not None:
                sets.append("flag=?")
                vals.append(1 if int(flag) > 0 else (-1 if int(flag) < 0 else 0))
            meta_caps = (("title", 512, title), ("caption", 4096, caption),
                         ("creator", 256, creator), ("copyright", 512, copyright),
                         ("location", 256, location))
            for col, cap, val in meta_caps:
                if val is not None:
                    sets.append(f"{col}=?")
                    vals.append(str(val).strip()[:cap])
            if sets:
                vals.append(photo_id)
                conn.execute(f"UPDATE photos SET {', '.join(sets)} WHERE id=?", vals)
            if keywords is not None:
                _set_keywords_conn(conn, photo_id, keywords)
            elif keywords_add or keywords_remove:
                row = conn.execute(
                    "SELECT k.name FROM photo_keywords pk JOIN keywords k "
                    "ON k.id=pk.keyword_id WHERE pk.photo_id=?", (photo_id,)).fetchall()
                cur = [r["name"] for r in row]
                rem = {normalize_keyword(x).lower() for x in (keywords_remove or [])
                       if normalize_keyword(x)}
                cur = [x for x in cur if x.lower() not in rem]
                have = {x.lower() for x in cur}
                for x in keywords_add or []:
                    x = normalize_keyword(x)
                    if x and x.lower() not in have:
                        cur.append(x)
                        have.add(x.lower())
                _set_keywords_conn(conn, photo_id, cur)
    finally:
        _release(conn)
    return photo_get(photo_id)


def photo_seed_meta(photo_id, rating=None, label=None, keywords=None,
                    title=None, caption=None, creator=None,
                    copyright=None, location=None):
    """首次入库从 XMP 采纳元数据：只填空值，不覆盖用户已改内容。"""
    conn = _connect()
    try:
        with conn:
            row = conn.execute(
                "SELECT rating, label, title, caption, creator, copyright, location, "
                "meta_updated_at FROM photos WHERE id=?", (photo_id,)).fetchone()
            if not row or row["meta_updated_at"]:
                return
            if rating is not None and not row["rating"]:
                conn.execute("UPDATE photos SET rating=? WHERE id=?",
                             (max(0, min(5, int(rating))), photo_id))
            if label and not row["label"]:
                conn.execute("UPDATE photos SET label=? WHERE id=?", (label, photo_id))
            for col, cap, val in (("title", 512, title), ("caption", 4096, caption),
                                  ("creator", 256, creator), ("copyright", 512, copyright),
                                  ("location", 256, location)):
                if val and not row[col]:
                    conn.execute(f"UPDATE photos SET {col}=? WHERE id=?",
                                 (str(val).strip()[:cap], photo_id))
            if keywords:
                have = conn.execute(
                    "SELECT COUNT(*) FROM photo_keywords WHERE photo_id=?",
                    (photo_id,)).fetchone()[0]
                if not have:
                    _set_keywords_conn(conn, photo_id, keywords)
    finally:
        _release(conn)


# ── 收藏夹 ──────────────────────────────────────────────────────────────────

def collection_list():
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT c.*, COUNT(cp.photo_id) AS count FROM collections c
            LEFT JOIN collection_photos cp ON cp.collection_id=c.id
            GROUP BY c.id ORDER BY c.name COLLATE NOCASE
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        _release(conn)


def collection_get(collection_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM collections WHERE id=?",
                           (collection_id,)).fetchone()
        return dict(row) if row else None
    finally:
        _release(conn)


def collection_create(name):
    name = (name or "").strip()
    if not name:
        raise ValueError("收藏夹名称不能为空")
    conn = _connect()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO collections (name, created_at) VALUES (?, ?)",
                (name, _now()))
        return {"id": cur.lastrowid, "name": name}
    except sqlite3.IntegrityError:
        raise ValueError(f"收藏夹已存在: {name}")
    finally:
        _release(conn)


def collection_rename(collection_id, name):
    name = (name or "").strip()
    if not name:
        raise ValueError("收藏夹名称不能为空")
    conn = _connect()
    try:
        with conn:
            conn.execute("UPDATE collections SET name=? WHERE id=?",
                         (name, collection_id))
        return {"id": collection_id, "name": name}
    except sqlite3.IntegrityError:
        raise ValueError(f"收藏夹已存在: {name}")
    finally:
        _release(conn)


def collection_delete(collection_id):
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM collections WHERE id=?", (collection_id,))
    finally:
        _release(conn)


def collection_add(collection_id, photo_ids):
    if not photo_ids:
        return 0
    conn = _connect()
    added = 0
    try:
        with conn:
            for pid in photo_ids:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO collection_photos "
                    "(collection_id, photo_id, added_at) VALUES (?,?,?)",
                    (collection_id, int(pid), _now()))
                added += cur.rowcount
        return added
    finally:
        _release(conn)


def collection_remove(collection_id, photo_ids):
    if not photo_ids:
        return 0
    qs = ",".join("?" * len(photo_ids))
    conn = _connect()
    try:
        with conn:
            cur = conn.execute(
                f"DELETE FROM collection_photos WHERE collection_id=? "
                f"AND photo_id IN ({qs})", [int(collection_id)] + [int(i) for i in photo_ids])
        return cur.rowcount
    finally:
        _release(conn)


# ── 智能收藏（保存的筛选） ──────────────────────────────────────────────────

def smart_list():
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM smart_collections ORDER BY name COLLATE NOCASE").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["query"] = json.loads(d.pop("query_json") or "{}")
            except Exception:
                d["query"] = {}
                d.pop("query_json", None)
            out.append(d)
        return out
    finally:
        _release(conn)


def smart_get(smart_id):
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM smart_collections WHERE id=?",
                           (smart_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["query"] = json.loads(d.pop("query_json") or "{}")
        except Exception:
            d["query"] = {}
        return d
    finally:
        _release(conn)


def smart_save(name, query):
    name = (name or "").strip()
    if not name:
        raise ValueError("智能收藏名称不能为空")
    payload = json.dumps(query or {}, ensure_ascii=False, sort_keys=True)
    conn = _connect()
    try:
        with conn:
            conn.execute("""
                INSERT INTO smart_collections (name, query_json, created_at)
                VALUES (?,?,?)
                ON CONFLICT(name) DO UPDATE SET query_json=excluded.query_json
            """, (name, payload, _now()))
            row = conn.execute("SELECT * FROM smart_collections WHERE name=? COLLATE NOCASE",
                               (name,)).fetchone()
        return dict(row) if row else {"name": name}
    finally:
        _release(conn)


def smart_delete(smart_id):
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM smart_collections WHERE id=?", (smart_id,))
    finally:
        _release(conn)


def clear_all():
    """仅测试/重置用：清空目录库（不动磁盘照片）。"""
    conn = _connect()
    try:
        with conn:
            for table in ("collection_photos", "collections", "photo_keywords",
                          "keywords", "smart_collections", "photos", "roots"):
                conn.execute(f"DELETE FROM {table}")
    finally:
        _release(conn)
