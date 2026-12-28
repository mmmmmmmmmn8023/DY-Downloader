# -*- coding: utf-8 -*-
"""SQLite 存储：配置、历史记录、待恢复队列。"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.abspath(os.environ.get("DY_DATA_DIR") or os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "dydl.db")
_LOCK = threading.RLock()

DEFAULT_CONFIG = {
    "download_dir": "",
    "max_concurrent": 2,
    "download_threads": 2,
    "folder_template": "{author_dir}/{type}/{date}-{title}",
    "file_template": "{title}-{author}-{id}",
    "proxy": "",
    "speed_limit": 0,
    "max_duration": 0,
    "live_record_enabled": False,
    "live_qn": 10000,
    "live_segment_minutes": 30,
    "live_reconnect_delay": 30,
    "live_max_retry": 10,
}


def _connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _LOCK:
        conn = _connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_config (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    aweme_id TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    author TEXT NOT NULL DEFAULT '',
                    author_uid TEXT NOT NULL DEFAULT '',
                    sec_uid TEXT NOT NULL DEFAULT '',
                    co_creators TEXT NOT NULL DEFAULT '[]',
                    is_cooperation INTEGER NOT NULL DEFAULT 0,
                    publish_time INTEGER NOT NULL DEFAULT 0,
                    cover TEXT NOT NULL DEFAULT '',
                    files TEXT NOT NULL DEFAULT '[]',
                    source_url TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);
                CREATE TABLE IF NOT EXISTS download_queue (
                    task_id TEXT PRIMARY KEY,
                    source_url TEXT NOT NULL DEFAULT '',
                    item TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sync_files (
                    path      TEXT PRIMARY KEY,
                    size      INTEGER NOT NULL DEFAULT 0,
                    mtime     REAL NOT NULL DEFAULT 0,
                    status    TEXT NOT NULL DEFAULT 'pending',
                    remote    TEXT NOT NULL DEFAULT '',
                    error     TEXT NOT NULL DEFAULT '',
                    attempts  INTEGER NOT NULL DEFAULT 0,
                    ts        REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_sync_status ON sync_files(status);
                CREATE TABLE IF NOT EXISTS sync_config (
                    key        TEXT PRIMARY KEY,
                    value      TEXT NOT NULL,
                    updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS authors (
                    uid              TEXT PRIMARY KEY,
                    sec_uid          TEXT NOT NULL DEFAULT '',
                    unique_id        TEXT NOT NULL DEFAULT '',
                    current_nickname TEXT NOT NULL DEFAULT '',
                    first_nickname   TEXT NOT NULL DEFAULT '',
                    author_dir       TEXT NOT NULL DEFAULT '',
                    created_at       REAL NOT NULL DEFAULT 0,
                    updated_at       REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS auto_scan_state (
                    sec_uid      TEXT PRIMARY KEY,
                    cutoff_date  TEXT NOT NULL DEFAULT '',
                    last_full_ts REAL NOT NULL DEFAULT 0
                );
                """
            )
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(downloads)").fetchall()}
            if "co_creators" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN co_creators TEXT NOT NULL DEFAULT '[]'")
            if "is_cooperation" not in cols:
                conn.execute("ALTER TABLE downloads ADD COLUMN is_cooperation INTEGER NOT NULL DEFAULT 0")
            conn.commit()
        finally:
            conn.close()


def _raw_config():
    conn = _connect()
    try:
        rows = conn.execute("SELECT key, value FROM app_config").fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"])
        except Exception:
            out[r["key"]] = r["value"]
    return out


def get_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_raw_config())
    return cfg


def get_raw_config():
    return _raw_config()


def set_config_values(values):
    with _LOCK:
        conn = _connect()
        try:
            for k, v in (values or {}).items():
                conn.execute(
                    "INSERT INTO app_config(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(k), json.dumps(v, ensure_ascii=False)),
                )
            conn.commit()
        finally:
            conn.close()


_AUTHOR_BACKUP_FIELDS = (
    "uid", "sec_uid", "unique_id", "current_nickname",
    "first_nickname", "author_dir", "created_at", "updated_at",
)


def authors_all():
    """导出作者 UID 锁定映射，供备份与云备份使用。"""
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT uid,sec_uid,unique_id,current_nickname,first_nickname,"
                "author_dir,created_at,updated_at FROM authors ORDER BY uid"
            ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []
        finally:
            conn.close()


def authors_import(items):
    """恢复作者 UID 锁定映射；旧备份无 authors 时不影响其他数据。"""
    if not isinstance(items, list):
        return {"imported": 0, "updated": 0, "skipped": 0}
    now = time.time()
    imported = updated = skipped = 0
    with _LOCK:
        conn = _connect()
        try:
            existing = {str(r[0]) for r in conn.execute("SELECT uid FROM authors").fetchall()}
            for raw in items:
                if not isinstance(raw, dict):
                    skipped += 1
                    continue
                uid = str(raw.get("uid") or "").strip()
                if not re.fullmatch(r"\d{5,30}", uid):
                    skipped += 1
                    continue
                def _s(key, limit=500):
                    v = raw.get(key)
                    return str(v if v is not None else "").strip()[:limit]
                sec_uid = _s("sec_uid", 300)
                unique_id = _s("unique_id", 120)
                current = _s("current_nickname", 200)
                first = _s("first_nickname", 200) or current or "未命名"
                dir_name = _s("author_dir", 200)
                if not dir_name:
                    from . import author_dir
                    dir_name = author_dir.make_author_dir(uid, first) or ("%s-%s" % (first, uid))
                def _safe_ts(value, default):
                    try:
                        v = float(value)
                    except (TypeError, ValueError):
                        return default
                    if not math.isfinite(v) or v <= 0 or v > 4102444800:  # 2100-01-01
                        return default
                    return v
                created = _safe_ts(raw.get("created_at"), now)
                updated_at = _safe_ts(raw.get("updated_at"), created)
                conn.execute(
                    "INSERT INTO authors(uid,sec_uid,unique_id,current_nickname,first_nickname,"
                    "author_dir,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(uid) DO UPDATE SET sec_uid=excluded.sec_uid,"
                    "unique_id=excluded.unique_id,current_nickname=excluded.current_nickname,"
                    "first_nickname=excluded.first_nickname,author_dir=excluded.author_dir,"
                    "created_at=excluded.created_at,updated_at=excluded.updated_at",
                    (uid, sec_uid, unique_id, current, first, dir_name, created, updated_at),
                )
                if uid in existing:
                    updated += 1
                else:
                    imported += 1
                    existing.add(uid)
            conn.commit()
        finally:
            conn.close()
    return {"imported": imported, "updated": updated, "skipped": skipped}


def auto_scan_get(sec_uid):
    sec_uid = str(sec_uid or "").strip()
    if not sec_uid:
        return {}
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT cutoff_date,last_full_ts FROM auto_scan_state WHERE sec_uid=?",
                (sec_uid,),
            ).fetchone()
            if row is None:
                return {}
            return {"cutoff_date": str(row[0] or ""), "last_full_ts": float(row[1] or 0)}
        except sqlite3.Error:
            return {}
        finally:
            conn.close()


def auto_scan_delete(sec_uid):
    sec_uid = str(sec_uid or "").strip()
    if not sec_uid:
        return False
    with _LOCK:
        conn = _connect()
        try:
            conn.execute("DELETE FROM auto_scan_state WHERE sec_uid=?", (sec_uid,))
            conn.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            conn.close()


def auto_scan_set(sec_uid, cutoff_date, last_full_ts=None):
    sec_uid = str(sec_uid or "").strip()
    if not sec_uid:
        return False
    now = float(last_full_ts if last_full_ts is not None else time.time())
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO auto_scan_state(sec_uid,cutoff_date,last_full_ts) VALUES(?,?,?) "
                "ON CONFLICT(sec_uid) DO UPDATE SET cutoff_date=excluded.cutoff_date, "
                "last_full_ts=excluded.last_full_ts",
                (sec_uid, str(cutoff_date or ""), now),
            )
            conn.commit()
            return True
        except sqlite3.Error:
            return False
        finally:
            conn.close()


def history_add(item, files):
    with _LOCK:
        conn = _connect()
        try:
            author_uid = str(item.get("author_uid") or "").strip()
            sec_uid = str(item.get("sec_uid") or "").strip()
            if author_uid and not sec_uid:
                try:
                    row = conn.execute("SELECT sec_uid FROM authors WHERE uid=?", (author_uid,)).fetchone()
                    if row:
                        sec_uid = str(row[0] or "").strip()
                except Exception:
                    pass
            if author_uid and sec_uid:
                try:
                    conn.execute(
                        "UPDATE authors SET sec_uid=? WHERE uid=? AND COALESCE(sec_uid,'')=''",
                        (sec_uid, author_uid),
                    )
                except Exception:
                    pass
            co_creators = item.get("co_creators")
            if not isinstance(co_creators, list):
                co_creators = []
            is_cooperation = 1 if (item.get("is_cooperation") or co_creators) else 0
            conn.execute(
                "INSERT OR REPLACE INTO downloads("
                "aweme_id,kind,title,author,author_uid,sec_uid,co_creators,is_cooperation,publish_time,cover,files,source_url,created_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(item.get("aweme_id") or ""),
                    str(item.get("kind") or ""),
                    str(item.get("title") or ""),
                    str(item.get("author") or ""),
                    author_uid,
                    sec_uid,
                    json.dumps(co_creators, ensure_ascii=False),
                    is_cooperation,
                    int(item.get("publish_time") or 0),
                    str(item.get("cover") or ""),
                    json.dumps(list(files or []), ensure_ascii=False),
                    str(item.get("source_url") or ""),
                    time.time(),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def _row_to_history(r):
    if r is None:
        return None
    d = dict(r)
    try:
        d["files"] = json.loads(d.get("files") or "[]")
    except Exception:
        d["files"] = []
    try:
        d["co_creators"] = json.loads(d.get("co_creators") or "[]")
    except Exception:
        d["co_creators"] = []
    return d


def history_get(aweme_id):
    with _LOCK:
        conn = _connect()
        try:
            r = conn.execute("SELECT * FROM downloads WHERE aweme_id=?", (str(aweme_id),)).fetchone()
        finally:
            conn.close()
    return _row_to_history(r)


def _like_escape(term):
    """转义 SQL LIKE 通配符（配合 ESCAPE '\\' 使用）。"""
    return (str(term or "")
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_"))


def history_list(page=1, page_size=20, q=None, author=None, sec_uid=None):
    try:
        page = max(1, int(page or 1))
        page_size = max(1, min(100, int(page_size or 20)))
    except Exception:
        page, page_size = 1, 20
    q = str(q or "").strip()
    author = str(author or "").strip()
    sec_uid = str(sec_uid or "").strip()
    conds = []
    args = []
    if q:
        like = "%" + _like_escape(q.lower()) + "%"
        conds.append(
            "(LOWER(title) LIKE ? ESCAPE '\\'"
            " OR LOWER(author) LIKE ? ESCAPE '\\'"
            " OR LOWER(author_uid) LIKE ? ESCAPE '\\'"
            " OR LOWER(aweme_id) LIKE ? ESCAPE '\\')"
        )
        args += [like, like, like, like]
    if sec_uid:
        if author:
            conds.append("(sec_uid = ? OR (author = ? AND COALESCE(sec_uid, '') = ''))")
            args.extend([sec_uid, author])
        else:
            conds.append("sec_uid = ?")
            args.append(sec_uid)
    elif author:
        conds.append("author = ?")
        args.append(author)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    with _LOCK:
        conn = _connect()
        try:
            total = conn.execute("SELECT COUNT(*) FROM downloads" + where, args).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM downloads" + where +
                " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (*args, page_size, (page - 1) * page_size),
            ).fetchall()
        finally:
            conn.close()
    items = [_row_to_history(r) for r in rows]
    return {"items": items, "total": int(total), "page": page, "page_size": page_size,
            "pages": (int(total) + page_size - 1) // page_size}


def history_keys():
    """返回全部历史记录的 aweme_id（按下载时间倒序）。"""
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT aweme_id FROM downloads ORDER BY created_at DESC, id DESC"
            ).fetchall()
        finally:
            conn.close()
    return [str(r["aweme_id"]) for r in rows]


def author_uid_lookup(sec_uid="", author=""):
    """从历史记录里查作者 UID（先按 sec_uid，再按作者昵称精确匹配）。"""
    sec = str(sec_uid or "").strip()
    name = str(author or "").strip()
    with _LOCK:
        conn = _connect()
        try:
            if sec:
                r = conn.execute(
                    "SELECT author_uid FROM downloads WHERE sec_uid=? AND COALESCE(author_uid,'')<>'' "
                    "ORDER BY id DESC LIMIT 1", (sec,)).fetchone()
                if r and str(r[0] or "").strip():
                    return str(r[0]).strip()
            if name:
                r = conn.execute(
                    "SELECT author_uid FROM downloads WHERE author=? AND COALESCE(author_uid,'')<>'' "
                    "ORDER BY id DESC LIMIT 1", (name,)).fetchone()
                if r and str(r[0] or "").strip():
                    return str(r[0]).strip()
            return ""
        finally:
            conn.close()


def history_all():
    """返回全部历史记录（字段与 history_list 的 items 一致，按 created_at 倒序）。"""
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC, id DESC"
            ).fetchall()
        finally:
            conn.close()
    return [_row_to_history(r) for r in rows]


def history_clear(author=None, sec_uid=None):
    """清空 downloads 表（可按作者/sec_uid 过滤；只删数据库记录，不删文件）。"""
    author = str(author or "").strip()
    sec_uid = str(sec_uid or "").strip()
    with _LOCK:
        conn = _connect()
        try:
            before = conn.total_changes
            if sec_uid:
                if author:
                    conn.execute(
                        "DELETE FROM downloads WHERE sec_uid = ? "
                        "OR (author = ? AND COALESCE(sec_uid, '') = '')",
                        (sec_uid, author),
                    )
                else:
                    conn.execute("DELETE FROM downloads WHERE sec_uid = ?", (sec_uid,))
            elif author:
                conn.execute("DELETE FROM downloads WHERE author=?", (author,))
            else:
                conn.execute("DELETE FROM downloads")
            conn.commit()
            return int(conn.total_changes - before)
        finally:
            conn.close()


def history_import(items):
    """按 aweme_id 合并写入历史（已存在则更新，不存在则新增）。

    items 应为已校验/规范化的记录字典（含 aweme_id、各字段、files list、created_at）。
    返回 {"imported": 新增条数, "updated": 更新条数}。
    """
    items = list(items or [])
    if not items:
        return {"imported": 0, "updated": 0}
    imported = 0
    updated = 0
    with _LOCK:
        conn = _connect()
        try:
            author_sec = {}
            try:
                author_sec = {str(r[0]): str(r[1] or "").strip()
                              for r in conn.execute("SELECT uid,sec_uid FROM authors").fetchall()}
            except Exception:
                author_sec = {}
            existing = {str(r[0]) for r in conn.execute("SELECT aweme_id FROM downloads").fetchall()}
            for it in items:
                aid = str(it.get("aweme_id") or "")
                if not aid:
                    continue
                author_uid = str(it.get("author_uid") or "").strip()
                sec_uid = str(it.get("sec_uid") or "").strip()
                if author_uid and not sec_uid:
                    sec_uid = author_sec.get(author_uid, "")
                co_creators = it.get("co_creators")
                if not isinstance(co_creators, list):
                    co_creators = []
                is_cooperation = 1 if (it.get("is_cooperation") or co_creators) else 0
                files = it.get("files")
                if not isinstance(files, list):
                    files = []
                try:
                    publish_time = int(it.get("publish_time") or 0)
                except Exception:
                    publish_time = 0
                try:
                    created_at = float(it.get("created_at") or time.time())
                except Exception:
                    created_at = time.time()
                fields = (
                    str(it.get("kind") or ""),
                    str(it.get("title") or ""),
                    str(it.get("author") or ""),
                    author_uid,
                    sec_uid,
                    json.dumps(co_creators, ensure_ascii=False),
                    is_cooperation,
                    publish_time,
                    str(it.get("cover") or ""),
                    json.dumps(files, ensure_ascii=False),
                    str(it.get("source_url") or ""),
                    created_at,
                )
                if aid in existing:
                    conn.execute(
                        "UPDATE downloads SET kind=?,title=?,author=?,author_uid=?,sec_uid=?,co_creators=?,is_cooperation=?,"
                        "publish_time=?,cover=?,files=?,source_url=?,created_at=? WHERE aweme_id=?",
                        (*fields, aid),
                    )
                    updated += 1
                else:
                    conn.execute(
                        "INSERT INTO downloads(aweme_id,kind,title,author,author_uid,sec_uid,co_creators,is_cooperation,"
                        "publish_time,cover,files,source_url,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (aid, *fields),
                    )
                    existing.add(aid)
                    imported += 1
            conn.commit()
        finally:
            conn.close()
    return {"imported": imported, "updated": updated}


def history_remove(aweme_id):
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM downloads WHERE aweme_id=?", (str(aweme_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def queue_add(task_id, source_url, item=None):
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO download_queue(task_id,source_url,item,created_at) VALUES(?,?,?,?)",
                (str(task_id), str(source_url or ""),
                 json.dumps(item, ensure_ascii=False) if item else "", time.time()),
            )
            conn.commit()
        finally:
            conn.close()


def queue_remove(task_id):
    with _LOCK:
        conn = _connect()
        try:
            conn.execute("DELETE FROM download_queue WHERE task_id=?", (str(task_id),))
            conn.commit()
        finally:
            conn.close()


def queue_load():
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM download_queue ORDER BY created_at ASC").fetchall()
        finally:
            conn.close()
    out = []
    for r in rows:
        item = None
        if r["item"]:
            try:
                item = json.loads(r["item"])
            except Exception:
                item = None
        out.append({"task_id": r["task_id"], "source_url": r["source_url"],
                    "item": item, "created_at": r["created_at"]})
    return out


# ----------------------- 云端同步（dy/sync/cloud.py 使用） -----------------------
# 本段为百度网盘自动同步新增，只追加同步相关表与函数，不改动上面既有函数的行为。
# 风格与现有函数一致：_LOCK 串行化 + 每次 _connect() 新建连接（PRAGMA busy_timeout）。

def _chunks(seq, size):
    """把序列按 size 切成多块（IN 查询参数上限保护）。"""
    seq = list(seq or [])
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _sync_row_to_dict(row):
    return {"path": row["path"], "size": row["size"], "mtime": row["mtime"],
            "status": row["status"], "remote": row["remote"], "error": row["error"],
            "attempts": row["attempts"], "ts": row["ts"]}


def sync_get_many(paths):
    """批量取同步状态：一条 IN 查询取代每文件一次 connect。

    按 400 个一块分查，只取本轮真正扫到的路径，一次建 dict 返回。
    """
    paths = [str(p or "") for p in (paths or []) if p]
    if not paths:
        return {}
    wanted = list(dict.fromkeys(paths))
    out = {}
    with _LOCK:
        conn = _connect()
        try:
            for chunk in _chunks(wanted, 400):
                ph = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT path,size,mtime,status,remote,error,attempts,ts FROM sync_files WHERE path IN ({ph})",
                    chunk,
                ).fetchall()
                for row in rows:
                    out[row["path"]] = _sync_row_to_dict(row)
        finally:
            conn.close()
    return out


def sync_upsert(path, size, mtime, status, remote="", error="", attempts=0):
    """写入/更新一条同步记录。"""
    path = str(path or "")
    if not path:
        return
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                """INSERT INTO sync_files(path,size,mtime,status,remote,error,attempts,ts)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(path) DO UPDATE SET
                     size=excluded.size, mtime=excluded.mtime, status=excluded.status,
                     remote=excluded.remote, error=excluded.error,
                     attempts=excluded.attempts, ts=excluded.ts""",
                (path, int(size or 0), float(mtime or 0), str(status or "pending"),
                 str(remote or ""), str(error or "")[:500], int(attempts or 0), time.time()),
            )
            conn.commit()
        finally:
            conn.close()


def sync_done_before(cutoff):
    """取「上传完成时间早于 cutoff」的 done 记录，供按保留小时清理本地文件。

    ts 是最后一次 sync_upsert 的时间；对 done 行来说就是上传成功的那一刻。
    """
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT path,size,mtime,ts FROM sync_files WHERE status='done' AND ts<=? ORDER BY ts",
                (float(cutoff),),
            ).fetchall()
        finally:
            conn.close()
    return [{"path": r["path"], "size": r["size"], "mtime": r["mtime"], "ts": r["ts"]}
            for r in rows]


def sync_reset_failed():
    """把所有 failed 记录的 attempts 清零（下一次扫描立即重试）。返回受影响行数。"""
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute(
                "UPDATE sync_files SET status='pending', attempts=0, error='', ts=? WHERE status='failed'",
                (time.time(),),
            )
            conn.commit()
            return cur.rowcount or 0
        finally:
            conn.close()


def sync_all_paths(limit=0):
    """返回 sync_files 里所有记录的 path（按 ts 倒序，新的在前）。

    limit>0 时只取前 N 条；用于扫描后清理「本地文件已消失」的孤儿记录。
    """
    with _LOCK:
        conn = _connect()
        try:
            if limit and limit > 0:
                rows = conn.execute(
                    "SELECT path FROM sync_files ORDER BY ts DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT path FROM sync_files ORDER BY ts DESC"
                ).fetchall()
        finally:
            conn.close()
    return [r["path"] for r in rows]


def sync_delete_paths(paths):
    """删除指定 path 的同步记录（本地文件已消失的孤儿记录）。返回删除条数。"""
    paths = [str(p or "") for p in (paths or []) if p]
    if not paths:
        return 0
    removed = 0
    with _LOCK:
        conn = _connect()
        try:
            for chunk in _chunks(paths, 400):
                ph = ",".join("?" * len(chunk))
                cur = conn.execute(f"DELETE FROM sync_files WHERE path IN ({ph})", chunk)
                removed += cur.rowcount or 0
            conn.commit()
        finally:
            conn.close()
    return removed


def sync_counts():
    """按状态汇总同步条数。"""
    counts = {"done": 0, "failed": 0, "pending": 0, "skipped": 0, "total": 0}
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM sync_files GROUP BY status"
            ).fetchall()
        finally:
            conn.close()
    for r in rows:
        counts[str(r["status"])] = int(r["n"])
        counts["total"] += int(r["n"])
    return counts


def sync_recent(limit=20):
    """最近的同步记录（含文件名与状态），给前端展示。"""
    try:
        limit = max(1, min(200, int(limit)))
    except Exception:
        limit = 20
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                """SELECT path,size,status,remote,error,attempts,ts
                   FROM sync_files ORDER BY ts DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    return [{"path": r["path"], "name": os.path.basename(r["path"] or ""),
             "size": r["size"], "status": r["status"], "remote": r["remote"],
             "error": r["error"], "attempts": r["attempts"], "ts": r["ts"]}
            for r in rows]


def _read_sync_config_db():
    """读网盘同步配置。表不存在或为空时返回 None（区别于「空配置」的 {}）。"""
    with _LOCK:
        conn = _connect()
        try:
            if conn.execute("SELECT 1 FROM sync_config LIMIT 1").fetchone() is None:
                return None
            out = {}
            for r in conn.execute("SELECT key, value FROM sync_config").fetchall():
                try:
                    out[str(r["key"])] = json.loads(r["value"])
                except (ValueError, TypeError):
                    # 单个值坏了不该让整份配置读失败：跳过该键，其余照常返回。
                    continue
            return out
        except sqlite3.Error:
            return None
        finally:
            conn.close()


def _write_sync_config_db(cfg):
    """整份覆盖写（先 DELETE 再逐键 INSERT，单事务）。返回是否成功。"""
    now = time.time()
    with _LOCK:
        conn = _connect()
        try:
            conn.execute("DELETE FROM sync_config")
            conn.executemany(
                "INSERT INTO sync_config(key, value, updated_at) VALUES(?,?,?)",
                [(str(k), json.dumps(v, ensure_ascii=False), now)
                 for k, v in (cfg or {}).items()],
            )
            conn.commit()
            return True
        except sqlite3.Error as e:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            print(f"[警告] 同步配置写入数据库失败（sync_config）：{e}")
            return False
        finally:
            conn.close()


def load_sync_config():
    """读网盘同步配置。库内为空时返回 None，由调用方回落内置默认值。"""
    return _read_sync_config_db()


def save_sync_config(cfg):
    """整份覆盖写网盘同步配置。返回是否成功。"""
    return _write_sync_config_db(cfg or {})
