# -*- coding: utf-8 -*-
"""自动监控：定时检查已添加的抖音用户主页，发现新作品后下载并通知。"""
from __future__ import annotations

import collections
import inspect
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

from ..core import db
from ..douyin import webclient

AUTO_CONFIG_KEY = "auto_config"
AUTO_USERS_KEY = "auto_users"
DEFAULT_AUTO_CONFIG = {
    "auto_enabled": False,
    "auto_interval": 30,
    "auto_cutoff_date": "",
    "auto_cooldown_minutes": 30,
    "auto_batch_limit": 5,
    "wecom_webhook": "",
    "auto_pause_reason": "",
    "auto_paused_at": 0.0,
}
_BOOL_FIELDS = ("auto_enabled",)
_URL_FIELDS = ("wecom_webhook",)
_MAX_URL_LEN = 500
_MAX_LOG = 1000
_SEC_UID_RE = re.compile(r"^[A-Za-z0-9_-]{8,200}$")
AUTO_FULL_SCAN_INTERVAL = 24 * 3600
AUTO_ROUTINE_MAX_BATCHES = 2

_SEEN_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS monitor_seen ("
    "sec_uid TEXT NOT NULL, aweme_id TEXT NOT NULL, ts REAL NOT NULL DEFAULT 0, "
    "PRIMARY KEY (sec_uid, aweme_id))"
)
_BLOCKED_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS monitor_blocked ("
    "sec_uid TEXT NOT NULL, aweme_id TEXT NOT NULL, "
    "reason TEXT NOT NULL DEFAULT '', ts REAL NOT NULL DEFAULT 0, "
    "PRIMARY KEY (sec_uid, aweme_id))"
)
_PERMANENT_ERROR_WORDS = (
    "作品不存在或已被删除",
    "该作品分享页暂不支持",
    "该作品没有可下载的视频或图片",
    "详情接口未返回可下载媒体",
)


# ---------------------------------------------------------------------------
# monitor_seen 表（与 db.DB_PATH 同库，表不存在时自动创建）
# ---------------------------------------------------------------------------
@contextmanager
def _seen_conn():
    conn = db._connect()
    try:
        conn.execute(_SEEN_TABLE_SQL)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _seen_existing(sec_uid, aweme_ids):
    ids = [str(a) for a in (aweme_ids or []) if str(a or "").strip()]
    out = set()
    if not ids:
        return out
    with _seen_conn() as conn:
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                "SELECT aweme_id FROM monitor_seen WHERE sec_uid=? AND aweme_id IN (%s)" % marks,
                [str(sec_uid)] + chunk,
            ).fetchall()
            out.update(str(r[0]) for r in rows)
    return out


def _seen_mark(sec_uid, aweme_id, ts):
    with _seen_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO monitor_seen(sec_uid, aweme_id, ts) VALUES(?,?,?)",
            (str(sec_uid), str(aweme_id), float(ts)),
        )


def _seen_unmark(sec_uid, aweme_id):
    try:
        with _seen_conn() as conn:
            conn.execute("DELETE FROM monitor_seen WHERE sec_uid=? AND aweme_id=?",
                         (str(sec_uid), str(aweme_id)))
    except Exception:
        pass


def _seen_clear(sec_uid):
    with _seen_conn() as conn:
        conn.execute("DELETE FROM monitor_seen WHERE sec_uid=?", (str(sec_uid),))


@contextmanager
def _blocked_conn():
    conn = db._connect()
    try:
        conn.execute(_BLOCKED_TABLE_SQL)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _blocked_add(sec_uid, aweme_id, reason, ts=None):
    with _blocked_conn() as conn:
        conn.execute(
            "INSERT INTO monitor_blocked(sec_uid,aweme_id,reason,ts) VALUES(?,?,?,?) "
            "ON CONFLICT(sec_uid,aweme_id) DO UPDATE SET reason=excluded.reason, ts=excluded.ts",
            (str(sec_uid), str(aweme_id), str(reason or "")[:300],
             float(ts if ts is not None else time.time())),
        )


def _blocked_keys(sec_uid):
    try:
        with _blocked_conn() as conn:
            rows = conn.execute(
                "SELECT aweme_id FROM monitor_blocked WHERE sec_uid=?",
                (str(sec_uid),),
            ).fetchall()
        return {str(r[0]) for r in rows}
    except Exception:
        return set()


def _blocked_count(sec_uid):
    try:
        with _blocked_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM monitor_blocked WHERE sec_uid=?",
                (str(sec_uid),),
            ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _blocked_clear(sec_uid):
    try:
        with _blocked_conn() as conn:
            conn.execute("DELETE FROM monitor_blocked WHERE sec_uid=?", (str(sec_uid),))
    except Exception:
        pass


def _blocked_remove(sec_uid, aweme_id):
    try:
        with _blocked_conn() as conn:
            conn.execute(
                "DELETE FROM monitor_blocked WHERE sec_uid=? AND aweme_id=?",
                (str(sec_uid), str(aweme_id)),
            )
    except Exception:
        pass


def _blocked_clear_all():
    try:
        with _blocked_conn() as conn:
            conn.execute("DELETE FROM monitor_blocked")
    except Exception:
        pass


def _blocked_all_keys():
    """返回全部永久失败记录 [(sec_uid, aweme_id)]，用于清理时同步解除 seen。"""
    out = []
    try:
        with _blocked_conn() as conn:
            for row in conn.execute("SELECT sec_uid, aweme_id FROM monitor_blocked"):
                out.append((str(row[0] or ""), str(row[1] or "")))
    except Exception:
        pass
    return out


def _blocked_unseen(rows):
    for sec, aid in rows:
        if sec and aid:
            try:
                _seen_unmark(sec, aid)
            except Exception:
                pass


def _is_permanent_error(message):
    text = str(message or "")
    return any(word in text for word in _PERMANENT_ERROR_WORDS)


# ---------------------------------------------------------------------------
# 配置 / 通知工具
# ---------------------------------------------------------------------------
def _short_err(exc, limit=200):
    text = str(exc if exc is not None else "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        text = type(exc).__name__ if exc is not None else "未知错误"
    return text[:limit]


def _as_float(value, default=0.0):
    try:
        if isinstance(value, bool):
            return float(int(value))
        return float(value)
    except Exception:
        return default


def _sanitize_config(raw):
    cfg = dict(DEFAULT_AUTO_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    for key in _BOOL_FIELDS:
        if isinstance(raw.get(key), bool):
            cfg[key] = raw[key]
    interval = raw.get("auto_interval")
    if isinstance(interval, int) and not isinstance(interval, bool) and 5 <= interval <= 1440:
        cfg["auto_interval"] = interval
    cd = raw.get("auto_cutoff_date")
    if isinstance(cd, str):
        cd = cd.strip()
        if not cd:
            cfg["auto_cutoff_date"] = ""
        else:
            try:
                if re.match(r"^\d{4}-\d{2}-\d{2}$", cd):
                    time.strptime(cd, "%Y-%m-%d")
                    cfg["auto_cutoff_date"] = cd
            except Exception:
                pass
    cooldown = raw.get("auto_cooldown_minutes")
    if isinstance(cooldown, int) and not isinstance(cooldown, bool) and 0 <= cooldown <= 10080:
        cfg["auto_cooldown_minutes"] = cooldown
    batch_limit = raw.get("auto_batch_limit")
    if isinstance(batch_limit, int) and not isinstance(batch_limit, bool) and 1 <= batch_limit <= 50:
        cfg["auto_batch_limit"] = batch_limit
    for key in _URL_FIELDS:
        value = raw.get(key)
        if isinstance(value, str) and len(value) <= _MAX_URL_LEN:
            cfg[key] = value.strip()
    pause_reason = raw.get("auto_pause_reason")
    if isinstance(pause_reason, str):
        cfg["auto_pause_reason"] = pause_reason.strip()[:80]
    paused_at = raw.get("auto_paused_at")
    if (isinstance(paused_at, (int, float)) and not isinstance(paused_at, bool)
            and paused_at >= 0):
        cfg["auto_paused_at"] = float(paused_at)
    return cfg


def _validate_url_field(name, value):
    """校验通知地址：空字符串或合法 http/https URL（有 host，≤500 字符）。"""
    if value is None:
        return False, "%s 必须为字符串" % name
    if not isinstance(value, str):
        return False, "%s 必须为字符串" % name
    if len(value) > _MAX_URL_LEN:
        return False, "%s 长度不能超过 %d 字符" % (name, _MAX_URL_LEN)
    text = value.strip()
    if not text:
        return True, ""
    if re.search(r"\s", text):
        return False, "%s 不能包含空白字符" % name
    try:
        p = urllib.parse.urlsplit(text)
        host = p.hostname or ""
    except Exception:
        return False, "%s 不是有效的 URL" % name
    if p.scheme not in ("http", "https") or not p.netloc or not host:
        return False, "%s 必须是以 http:// 或 https:// 开头且包含主机的有效地址" % name
    try:
        port = p.port
    except Exception:
        return False, "%s 端口不合法" % name
    if port is not None and not (1 <= port <= 65535):
        return False, "%s 端口不合法" % name
    return True, text


def _normalize_user_entry(raw):
    if not isinstance(raw, dict):
        return None
    sec = str(raw.get("sec_uid") or "").strip()
    if not sec:
        return None
    return {
        "sec_uid": sec,
        "nickname": str(raw.get("nickname") or ""),
        "avatar": str(raw.get("avatar") or ""),
        "enabled": bool(raw.get("enabled", True)),
        "live_record": bool(raw.get("live_record", False)),
        "added_at": _as_float(raw.get("added_at"), 0.0),
        "initialized": bool(raw.get("initialized", False)),
        "last_check_at": _as_float(raw.get("last_check_at"), 0.0),
        "last_new_at": _as_float(raw.get("last_new_at"), 0.0),
        "last_error": str(raw.get("last_error") or "")[:500],
        "fail_count": max(0, int(_as_float(raw.get("fail_count"), 0))),
        "last_fail_at": max(0.0, _as_float(raw.get("last_fail_at"), 0.0)),
        "cooldown_until": max(0.0, _as_float(raw.get("cooldown_until"), 0.0)),
    }


def _http_post_json(url, payload, timeout=8):
    """同步 POST JSON；返回 (ok, short_error)。"""
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "Douyin-Downloader/auto",
            },
        )
        body = b""
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            try:
                body = resp.read(4096)
            except Exception:
                pass
        if not (200 <= int(status) < 300):
            return False, "HTTP %s" % status
        if body:
            try:
                parsed = json.loads(body.decode("utf-8", "replace"))
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("errcode") not in (None, 0, "0"):
                return False, "errcode %s: %s" % (
                    parsed.get("errcode"), str(parsed.get("errmsg") or "")[:120])
        return True, ""
    except urllib.error.HTTPError as e:
        return False, "HTTP %s" % getattr(e, "code", "error")
    except Exception as e:
        return False, type(e).__name__


def _build_new_message(entries, limit=200):
    entries = list(entries or [])
    total = len(entries)
    parts = []
    for entry in entries[:5]:
        nick = str(entry.get("nickname") or "").strip()
        title = str(entry.get("title") or "作品").strip()
        parts.append(("%s - %s" % (nick, title)) if nick else title)
    summary = "；".join(parts)
    if total > 5:
        summary += " 等"
    msg = "监控发现 %d 个新作品：%s" % (total, summary)
    try:
        limit = int(limit)
    except Exception:
        limit = 0
    if limit > 0 and len(msg) > limit:
        msg = msg[:max(1, limit - 1)].rstrip() + "…"
    return msg


# ---------------------------------------------------------------------------
# AutoMonitor
# ---------------------------------------------------------------------------
def _auto_cutoff_ts(cfg):
    cd = str((cfg or {}).get("auto_cutoff_date") or "").strip()
    if not cd:
        return None
    try:
        return time.mktime(time.strptime(cd, "%Y-%m-%d"))
    except Exception:
        return None


def _apply_config_patch(current, patch):
    """纯内存合并并校验配置 patch；返回 (new_cfg, error_str_or_None)。"""
    new = dict(current)
    for key in _BOOL_FIELDS:
        if key in patch:
            value = patch[key]
            if not isinstance(value, bool):
                return None, "%s 必须为布尔值" % key
            new[key] = value
    if "auto_interval" in patch:
        value = patch["auto_interval"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, "检查间隔必须为 5~1440 的整数（分钟）"
        if isinstance(value, float):
            if not value.is_integer():
                return None, "检查间隔必须为 5~1440 的整数（分钟）"
            value = int(value)
        if value < 5 or value > 1440:
            return None, "检查间隔必须为 5~1440 的整数（分钟）"
        new["auto_interval"] = int(value)
    if "auto_cutoff_date" in patch:
        raw_cd = patch["auto_cutoff_date"]
        if raw_cd is None:
            raw_cd = ""
        if not isinstance(raw_cd, str):
            return None, "起始日期格式应为 YYYY-MM-DD"
        cd = raw_cd.strip()
        if cd:
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", cd):
                return None, "起始日期格式应为 YYYY-MM-DD"
            try:
                time.strptime(cd, "%Y-%m-%d")
            except Exception:
                return None, "起始日期格式应为 YYYY-MM-DD"
        new["auto_cutoff_date"] = cd
    if "auto_cooldown_minutes" in patch:
        raw_cd = patch["auto_cooldown_minutes"]
        if isinstance(raw_cd, bool) or not isinstance(raw_cd, (int, float)):
            return None, "风控冷却必须为 0~10080 的整数（分钟）"
        if isinstance(raw_cd, float):
            if not raw_cd.is_integer():
                return None, "风控冷却必须为 0~10080 的整数（分钟）"
            raw_cd = int(raw_cd)
        if raw_cd < 0 or raw_cd > 10080:
            return None, "风控冷却必须为 0~10080 的整数（分钟）"
        new["auto_cooldown_minutes"] = int(raw_cd)
    if "auto_batch_limit" in patch:
        raw_bl = patch["auto_batch_limit"]
        if isinstance(raw_bl, bool) or not isinstance(raw_bl, (int, float)):
            return None, "每轮提交上限必须为 1~50 的整数"
        if isinstance(raw_bl, float):
            if not raw_bl.is_integer():
                return None, "每轮提交上限必须为 1~50 的整数"
            raw_bl = int(raw_bl)
        if raw_bl < 1 or raw_bl > 50:
            return None, "每轮提交上限必须为 1~50 的整数"
        new["auto_batch_limit"] = int(raw_bl)
    for key in _URL_FIELDS:
        if key in patch:
            ok, result = _validate_url_field(key, patch[key])
            if not ok:
                return None, result
            new[key] = result
    return new, None


class AutoMonitor:
    """自动监控调度器。线程安全：配置/用户列表通过 SQLite app_config 持久化。"""

    def __init__(self, log_fn=None, submit_fn=None, posts_fn=None, now_fn=None,
                 submit_entry_fn=None):
        self.log_fn = log_fn
        self.submit_fn = submit_fn
        self.submit_entry_fn = submit_entry_fn
        self.posts_fn = posts_fn if posts_fn is not None else webclient.fetch_user_posts
        self.now_fn = now_fn if now_fn is not None else time.time
        self._lock = threading.RLock()
        self._check_lock = threading.Lock()
        self._log_entries = collections.deque(maxlen=_MAX_LOG)
        self._thread = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._running = False
        self._last_check_at = 0.0
        self._next_check_at = 0.0
        self._fail_counts = {}
        self._fail_times = {}
        self._user_rotation = 0
        self.live_poll_fn = None

    # -- 基础工具 -----------------------------------------------------------
    def _now(self):
        try:
            return float(self.now_fn())
        except Exception:
            return time.time()

    def _log(self, level, text):
        entry = {
            "ts": int(self._now()),
            "level": str(level or "info"),
            "text": str(text if text is not None else "")[:500],
        }
        with self._lock:
            self._log_entries.append(entry)
        if self.log_fn is not None:
            try:
                self.log_fn(entry["level"], entry["text"])
            except Exception:
                pass

    def get_config(self):
        try:
            raw = db.get_raw_config().get(AUTO_CONFIG_KEY)
        except Exception:
            raw = None
        return _sanitize_config(raw)

    def _save_config(self, cfg):
        db.set_config_values({AUTO_CONFIG_KEY: dict(cfg)})

    def _load_users_unlocked(self):
        try:
            raw = db.get_raw_config().get(AUTO_USERS_KEY)
        except Exception:
            raw = None
        users = []
        seen = set()
        if isinstance(raw, list):
            for item in raw:
                entry = _normalize_user_entry(item)
                if entry is None or entry["sec_uid"] in seen:
                    continue
                seen.add(entry["sec_uid"])
                users.append(entry)
        return users

    def _save_users_unlocked(self, users):
        db.set_config_values({AUTO_USERS_KEY: [dict(u) for u in users]})

    def _users_copy(self, users):
        return [dict(u) for u in users]

    def _recompute_next_under_lock(self, cfg=None):
        if cfg is None:
            cfg = self.get_config()
        if cfg.get("auto_enabled") and not cfg.get("auto_pause_reason"):
            if self._last_check_at:
                self._next_check_at = self._last_check_at + cfg["auto_interval"] * 60.0
            else:
                self._next_check_at = self._now()
        else:
            self._next_check_at = 0.0

    def _wake(self):
        self._wake_event.set()

    # -- 调度线程 -----------------------------------------------------------
    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._running = True
                self._stop_event.clear()
                self._wake_event.set()
                return True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop, name="dy-auto-scheduler", daemon=True)
            self._running = True
            self._thread.start()
        self._wake_event.set()
        return True

    def stop(self):
        self._stop_event.set()
        self._wake_event.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=5.0)
        with self._lock:
            self._running = False
            if th is not None and not th.is_alive():
                self._thread = None

    def _loop(self):
        while not self._stop_event.is_set():
            try:
                cfg = self.get_config()
                if cfg.get("auto_enabled") and not cfg.get("auto_pause_reason"):
                    now = self._now()
                    interval = cfg["auto_interval"] * 60.0
                    with self._lock:
                        last = self._last_check_at
                        self._next_check_at = (last + interval) if last else now
                    if last <= 0 or now - last >= interval:
                        if self._check_lock.acquire(blocking=False):
                            try:
                                self._run_round()
                            finally:
                                self._check_lock.release()
                else:
                    with self._lock:
                        self._next_check_at = 0.0
            except Exception as e:
                self._log("error", "自动监控调度异常：%s" % _short_err(e))
            if self._stop_event.is_set():
                break
            self._wake_event.wait(15.0)
            self._wake_event.clear()

    # -- 对外方法 -----------------------------------------------------------
    def status(self):
        with self._lock:
            users = self._load_users_unlocked()
            log = list(self._log_entries)
            running = bool(
                self._running and self._thread is not None and self._thread.is_alive())
            last = self._last_check_at
            nxt = self._next_check_at
        cfg = self.get_config()
        paused = bool(cfg.get("auto_pause_reason"))
        if not cfg.get("auto_enabled") or paused:
            nxt = 0.0
        cooldown_min = max(0, int(cfg.get("auto_cooldown_minutes") or 0))
        now = self._now()
        for u in users:
            fails = max(0, int(u.get("fail_count") or 0))
            last_fail = max(0.0, float(u.get("last_fail_at") or 0.0))
            until = (last_fail + cooldown_min * 60.0
                     if fails >= 3 and last_fail > 0 and cooldown_min > 0 else 0.0)
            u["fail_count"] = fails
            u["last_fail_at"] = last_fail
            u["cooldown_until"] = until
            u["cooldown_remaining_minutes"] = (
                int((until - now + 59) // 60) if until > now else 0)
            u["blocked_count"] = _blocked_count(u.get("sec_uid"))
        return {
            "config": cfg,
            "users": users,
            "last_check_at": last,
            "next_check_at": nxt,
            "running": running,
            "checking": bool(self._check_lock.locked()),
            "paused": paused,
            "pause_reason": str(cfg.get("auto_pause_reason") or ""),
            "auto_paused_at": float(cfg.get("auto_paused_at") or 0.0),
            "log": log,
        }

    def update_config(self, patch):
        """更新自动监控配置；成功返回 (True, config)，非法返回 (False, 中文原因)。"""
        if not isinstance(patch, dict):
            return False, "配置参数格式不正确"
        with self._lock:
            new, err = _apply_config_patch(self.get_config(), patch)
            if err:
                return False, err
            try:
                self._save_config(new)
            except Exception as e:
                return False, "保存配置失败：%s" % _short_err(e)
            self._recompute_next_under_lock(new)
        self._log("info", "自动监控配置已更新")
        if new.get("auto_enabled"):
            self._wake()
        return True, new

    def save_form_state(self, patch, users_list):
        """原子保存自动监控表单草稿：配置 + 完整用户列表一次事务写库并热更新调度。

        运行态字段（initialized / cooldown_until / fail_count 等）以数据库当前记录为准，
        草稿只覆盖用户可编辑的 enabled / live_record / nickname / avatar，避免保存草稿时重置监控状态。
        """
        if not isinstance(patch, dict):
            return False, "配置参数格式不正确"
        if not isinstance(users_list, list):
            return False, "监控用户列表格式不正确"
        removed_secs = []
        with self._lock:
            new_cfg, err = _apply_config_patch(self.get_config(), patch)
            if err:
                return False, err
            stored = self._load_users_unlocked()
            by_sec = {u["sec_uid"]: u for u in stored}
            merged = []
            seen = set()
            for item in users_list:
                if not isinstance(item, dict):
                    continue
                sec = str(item.get("sec_uid") or "").strip()
                if not _SEC_UID_RE.match(sec) or sec in seen:
                    continue
                seen.add(sec)
                base = by_sec.get(sec)
                if base is not None:
                    u = dict(base)
                    if item.get("nickname") is not None:
                        u["nickname"] = str(item.get("nickname") or "")[:80]
                    if item.get("avatar") is not None:
                        u["avatar"] = str(item.get("avatar") or "")[:500]
                else:
                    u = _normalize_user_entry({
                        "sec_uid": sec,
                        "nickname": (str(item.get("nickname") or "").strip()[:80] or ("用户_" + sec[-6:])),
                        "avatar": str(item.get("avatar") or "")[:500],
                        "enabled": True,
                        "live_record": False,
                        "added_at": self._now(),
                        "initialized": False,
                    })
                    if u is None:
                        continue
                if "enabled" in item:
                    u["enabled"] = bool(item.get("enabled"))
                if "live_record" in item:
                    u["live_record"] = bool(item.get("live_record"))
                merged.append(u)
            for u in stored:
                if u["sec_uid"] not in seen:
                    removed_secs.append(u["sec_uid"])
            try:
                db.set_config_values({
                    AUTO_CONFIG_KEY: dict(new_cfg),
                    AUTO_USERS_KEY: [dict(x) for x in merged],
                })
            except Exception as e:
                return False, "保存自动监控设置失败：%s" % _short_err(e)
            self._recompute_next_under_lock(new_cfg)
        # 提交成功后再做与单删一致的外围清理（仅针对本次移除的用户）
        for sec in removed_secs:
            try:
                _seen_clear(sec)
            except Exception as e:
                self._log("error", "清理监控已见记录失败：%s" % _short_err(e))
            try:
                _blocked_clear(sec)
            except Exception:
                pass
            try:
                db.auto_scan_delete(sec)
            except Exception:
                pass
        self._log("info", "自动监控设置已保存（监控用户 %d 个）" % len(merged))
        self._wake()
        return True, {"config": new_cfg, "users": [dict(x) for x in merged]}

    def add_user(self, sec_uid, nickname="", avatar=""):
        sec = str(sec_uid if sec_uid is not None else "").strip()
        if not _SEC_UID_RE.match(sec):
            raise ValueError("无效的用户 sec_uid")
        nickname = str(nickname or "").strip()[:80]
        avatar = str(avatar or "").strip()[:500]
        with self._lock:
            users = self._load_users_unlocked()
            existing = None
            for u in users:
                if u["sec_uid"] == sec:
                    existing = u
                    break
            if existing is not None:
                changed = False
                if nickname and existing.get("nickname") != nickname:
                    existing["nickname"] = nickname
                    changed = True
                if avatar and existing.get("avatar") != avatar:
                    existing["avatar"] = avatar
                    changed = True
                if changed:
                    try:
                        self._save_users_unlocked(users)
                    except Exception as e:
                        raise RuntimeError("保存监控用户失败：%s" % _short_err(e))
                return self._users_copy(users)
            users.append({
                "sec_uid": sec,
                "nickname": nickname or ("用户_" + sec[-6:]),
                "avatar": avatar,
                "enabled": True,
                "live_record": False,
                "added_at": self._now(),
                "initialized": False,
                "last_check_at": 0.0,
                "last_new_at": 0.0,
                "last_error": "",
            })
            try:
                self._save_users_unlocked(users)
            except Exception as e:
                raise RuntimeError("保存监控用户失败：%s" % _short_err(e))
            out = self._users_copy(users)
        self._log("info", "添加监控用户：%s" % (nickname or sec[-8:]))
        return out

    def remove_user(self, sec_uid):
        sec = str(sec_uid if sec_uid is not None else "").strip()
        removed = None
        with self._lock:
            users = self._load_users_unlocked()
            remaining = []
            for u in users:
                if u["sec_uid"] == sec:
                    removed = u
                else:
                    remaining.append(u)
            if removed is not None:
                try:
                    self._save_users_unlocked(remaining)
                except Exception as e:
                    raise RuntimeError("保存监控用户失败：%s" % _short_err(e))
                try:
                    _seen_clear(sec)
                except Exception as e:
                    self._log("error", "清理监控已见记录失败：%s" % _short_err(e))
                try:
                    _blocked_clear(sec)
                except Exception:
                    pass
                try:
                    db.auto_scan_delete(sec)
                except Exception:
                    pass
            out = self._users_copy(remaining)
        if removed is not None:
            self._log("info", "移除监控用户：%s" % (removed.get("nickname") or sec[-8:]))
        return out

    def toggle_user(self, sec_uid, enabled=None):
        sec = str(sec_uid if sec_uid is not None else "").strip()
        changed = None
        with self._lock:
            users = self._load_users_unlocked()
            for u in users:
                if u["sec_uid"] == sec:
                    value = (not bool(u.get("enabled"))) if enabled is None else bool(enabled)
                    u["enabled"] = value
                    changed = (u.get("nickname") or sec[-8:], value)
                    try:
                        self._save_users_unlocked(users)
                    except Exception as e:
                        raise RuntimeError("保存监控用户失败：%s" % _short_err(e))
                    break
            out = self._users_copy(users)
        if changed is not None:
            self._log("info", "%s监控用户：%s" % ("启用" if changed[1] else "停用", changed[0]))
        return out

    def toggle_live_record(self, sec_uid, enabled=None):
        """切换监控作者的自动录播标记（只影响 live_record，不改 enabled）。"""
        sec = str(sec_uid if sec_uid is not None else "").strip()
        changed = None
        with self._lock:
            users = self._load_users_unlocked()
            for u in users:
                if u["sec_uid"] == sec:
                    value = (not bool(u.get("live_record"))) if enabled is None else bool(enabled)
                    u["live_record"] = value
                    changed = (u.get("nickname") or sec[-8:], value)
                    try:
                        self._save_users_unlocked(users)
                    except Exception as e:
                        raise RuntimeError("保存监控用户失败：%s" % _short_err(e))
                    break
            out = self._users_copy(users)
        if changed is not None:
            self._log("info", "%s自动录播：%s" % ("开启" if changed[1] else "关闭", changed[0]))
        return out

    def export_state(self):
        """导出自动监控配置和用户列表，供备份使用。"""
        with self._lock:
            return {"auto_config": self.get_config(),
                    "auto_users": self._load_users_unlocked()}

    def import_state(self, auto_config=None, auto_users=None):
        """恢复自动监控配置和用户列表（备份恢复）。"""
        with self._lock:
            cfg = None
            if isinstance(auto_config, dict):
                cfg = _sanitize_config(auto_config)
                self._save_config(cfg)
            users = None
            if isinstance(auto_users, list):
                users = []
                seen = set()
                for item in auto_users:
                    entry = _normalize_user_entry(item)
                    if entry is None or entry["sec_uid"] in seen:
                        continue
                    seen.add(entry["sec_uid"])
                    users.append(entry)
                self._save_users_unlocked(users)
            cur = cfg if cfg is not None else self.get_config()
            self._recompute_next_under_lock(cur)
            self._wake()
            return {"config": 1 if cfg is not None else 0,
                    "users": len(users) if users is not None else 0}

    def reload_after_db_restore(self):
        """备份回滚后丢弃内存镜像并重新安排定时检查（不写数据库）。"""
        with self._lock:
            self._fail_counts.clear()
            self._fail_times.clear()
            self._user_rotation = 0
            self._recompute_next_under_lock()
        self._wake()

    def check_now(self):
        """启动后台线程执行一轮检查；已有检查在运行时返回 False。"""
        if not self._check_lock.acquire(blocking=False):
            return False

        def _runner():
            try:
                self._run_round(force_full=True)
            except Exception as e:
                self._log("error", "手动检查异常：%s" % _short_err(e))
            finally:
                self._check_lock.release()

        try:
            threading.Thread(target=_runner, name="dy-auto-check", daemon=True).start()
        except Exception as e:
            self._check_lock.release()
            self._log("error", "启动手动检查失败：%s" % _short_err(e))
            return False
        self._log("info", "已开始手动检查监控用户")
        return True

    # -- 内部检查逻辑 -------------------------------------------------------
    def _cookie_value(self):
        try:
            value = db.get_raw_config().get("douyin_cookie")
        except Exception:
            value = ""
        return value if isinstance(value, str) else ""

    def _call_posts(self, sec_uid, cursor=0, count=18):
        fn = self.posts_fn
        accepts_cookie = False
        try:
            params = inspect.signature(fn).parameters
            accepts_cookie = ("cookie" in params) or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            accepts_cookie = False
        if accepts_cookie:
            try:
                return fn(sec_uid, cursor=cursor, count=count, cookie=self._cookie_value())
            except TypeError:
                # 兼容签名带 **kwargs 但实际不接受 cookie 的实现
                pass
        try:
            return fn(sec_uid, cursor=cursor, count=count)
        except TypeError:
            return fn(sec_uid)

    def _extract_items(self, result):
        if not isinstance(result, dict):
            return []
        raw_items = result.get("items")
        if not isinstance(raw_items, list):
            return []
        out = []
        seen = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("aweme_id") or "").strip()
            if not aid or aid in seen:
                continue
            seen.add(aid)
            copy = dict(item)
            copy["aweme_id"] = aid
            out.append(copy)
        return out

    def _update_user_fields(self, sec_uid, updates):
        with self._lock:
            users = self._load_users_unlocked()
            found = False
            for u in users:
                if u["sec_uid"] == sec_uid:
                    u.update(updates)
                    found = True
                    break
            if not found:
                return False
            try:
                self._save_users_unlocked(users)
            except Exception as e:
                self._log("error", "保存监控用户状态失败：%s" % _short_err(e))
                return False
            return True

    def clear_log(self):
        with self._lock:
            self._log_entries.clear()

    def clear_fail_states(self):
        with self._lock:
            self._fail_counts.clear()
            self._fail_times.clear()
            users = self._load_users_unlocked()
            changed = False
            for u in users:
                if (u.get("fail_count") or u.get("last_fail_at")
                        or u.get("cooldown_until")):
                    u["fail_count"] = 0
                    u["last_fail_at"] = 0.0
                    u["cooldown_until"] = 0.0
                    changed = True
            if changed:
                try:
                    self._save_users_unlocked(users)
                except Exception:
                    pass
        try:
            _blocked_unseen(_blocked_all_keys())
            _blocked_clear_all()
        except Exception:
            pass

    def _clear_user_fail_counters_locked(self):
        """清除各监控用户的失败冷却计数（不清理永久失败作品记录）。"""
        self._fail_counts.clear()
        self._fail_times.clear()
        users = self._load_users_unlocked()
        changed = False
        for u in users:
            if (u.get("fail_count") or u.get("last_fail_at")
                    or u.get("cooldown_until")):
                u["fail_count"] = 0
                u["last_fail_at"] = 0.0
                u["cooldown_until"] = 0.0
                changed = True
        if changed:
            try:
                self._save_users_unlocked(users)
            except Exception as e:
                self._log("error", "保存监控用户状态失败：%s" % _short_err(e))

    def _pause_auto(self, reason="login_expired"):
        """Cookie 失效时持久化暂停标记，并停止下一轮自动检查。"""
        with self._lock:
            cfg = self.get_config()
            if cfg.get("auto_pause_reason"):
                self._next_check_at = 0.0
                return False
            new = dict(cfg)
            new["auto_pause_reason"] = str(reason or "login_expired")[:80]
            new["auto_paused_at"] = self._now()
            try:
                self._save_config(new)
            except Exception as e:
                self._log("error", "保存自动监控暂停状态失败：%s" % _short_err(e))
                return False
            self._next_check_at = 0.0
        self._log("warn", "自动监控已暂停：抖音 Cookie 已失效，请重新设置后自动恢复")
        return True

    def pause_for_login(self, reason="login_expired"):
        """供 Cookie 校验接口立即标记暂停；已暂停时幂等。"""
        return self._pause_auto(reason)

    def resume_paused(self):
        """Cookie 恢复有效后清除暂停标记，并重新安排定时检查。"""
        with self._lock:
            cfg = self.get_config()
            if not cfg.get("auto_pause_reason"):
                return False
            new = dict(cfg)
            new["auto_pause_reason"] = ""
            new["auto_paused_at"] = 0.0
            try:
                self._save_config(new)
            except Exception as e:
                self._log("error", "保存自动监控恢复状态失败：%s" % _short_err(e))
                return False
            self._clear_user_fail_counters_locked()
            self._recompute_next_under_lock(new)
        self._log("info", "自动监控已恢复（抖音 Cookie 已恢复）")
        if new.get("auto_enabled"):
            self._wake()
        return True

    def clear_blocked(self, sec_uid):
        """清除某个监控用户的永久失败记录（允许后续自动重试或手动下载）。"""
        sec = str(sec_uid or "").strip()
        _blocked_unseen([(sec, aid) for aid in _blocked_keys(sec)])
        _blocked_clear(sec)
        self._log("info", "已清除永久失败记录：%s" % (sec[-8:] if sec else ""))
        with self._lock:
            return self._users_copy(self._load_users_unlocked())

    def _get_user_fail(self, sec_uid):
        sec = str(sec_uid or "").strip()
        if not sec:
            return 0, 0.0
        with self._lock:
            for u in self._load_users_unlocked():
                if u["sec_uid"] == sec:
                    return (max(0, int(u.get("fail_count") or 0)),
                            max(0.0, float(u.get("last_fail_at") or 0.0)))
        return 0, 0.0

    def _should_cooldown(self, sec_uid, cooldown_min, now):
        if cooldown_min <= 0:
            return False
        fails, last = self._get_user_fail(sec_uid)
        if fails >= 3 and last > 0 and (now - last) < cooldown_min * 60:
            with self._lock:
                self._fail_counts[sec_uid] = fails
                self._fail_times[sec_uid] = last
            return True
        if fails >= 3:
            self._clear_fail(sec_uid)
        return False

    def _record_fail(self, sec_uid, now, risk=False, cooldown_min=None):
        sec = str(sec_uid or "").strip()
        if not sec:
            return 0
        if cooldown_min is None:
            try:
                cooldown_min = max(
                    0, int(self.get_config().get("auto_cooldown_minutes") or 0))
            except Exception:
                cooldown_min = 0
        fails, _last = self._get_user_fail(sec)
        fails += 1
        if risk:
            fails = max(fails, 3)
        with self._lock:
            self._fail_counts[sec] = fails
            self._fail_times[sec] = now
        until = (now + cooldown_min * 60.0) if fails >= 3 and cooldown_min > 0 else 0.0
        try:
            self._update_user_fields(sec, {
                "fail_count": fails,
                "last_fail_at": now,
                "cooldown_until": until,
            })
        except Exception:
            pass
        return fails

    def _clear_fail(self, sec_uid):
        sec = str(sec_uid or "").strip()
        if not sec:
            return
        fails, last = self._get_user_fail(sec)
        with self._lock:
            self._fail_counts.pop(sec, None)
            self._fail_times.pop(sec, None)
        if fails or last:
            try:
                self._update_user_fields(sec, {
                    "fail_count": 0,
                    "last_fail_at": 0.0,
                    "cooldown_until": 0.0,
                })
            except Exception:
                pass

    def on_task_done(self, sec_uid, aweme_id, ok, status="", message=""):
        """自动下载任务完成回调：失败时移出已见名单并进入风控冷却。"""
        if ok:
            sec = str(sec_uid or "").strip()
            aid = str(aweme_id or "").strip()
            if sec and aid:
                _blocked_remove(sec, aid)
            return
        sec = str(sec_uid or "").strip()
        aid = str(aweme_id or "").strip()
        if not sec or not aid:
            return
        now = self._now()
        msg = _short_err(message or status or "下载失败", 160)
        if str(status or "") == "cancelled":
            # 用户主动取消：保持已见、不计入失败/风控冷却，避免自动监控立刻重新提交。
            try:
                _seen_mark(sec, aid, self._now())
            except Exception:
                pass
            self._log("info", "自动下载已取消：作品 %s，保持已见不自动重下" % aid)
            return
        if _is_permanent_error(msg):
            try:
                _blocked_add(sec, aid, msg, ts=now)
            except Exception:
                pass
            try:
                self._update_user_fields(sec, {
                    "last_error": "自动下载永久失败：%s" % msg,
                })
            except Exception:
                pass
            self._log("warn", "自动下载永久失败：作品 %s（%s），已标记跳过自动重试"
                      % (aid, msg))
            return
        try:
            _seen_unmark(sec, aid)
        except Exception:
            pass
        risk_words = ("风控", "分享页未找到", "限流", "频繁", "HTTP 429", "HTTP 403", "解析失败")
        fails = self._record_fail(sec, now, risk=any(w in msg for w in risk_words))
        try:
            self._update_user_fields(sec, {"last_error": "自动下载失败：%s" % msg})
        except Exception:
            pass
        self._log("warn", "自动下载失败：作品 %s（%s），已移出已见名单；连续失败 %d 次，将进入风控冷却"
                  % (aid, msg, fails))

    def _auto_need_full_scan(self, sec_uid, cfg, force_full=False, now=None):
        cutoff_date = str(cfg.get("auto_cutoff_date") or "").strip()
        if force_full:
            return True, cutoff_date
        try:
            st = db.auto_scan_get(sec_uid) or {}
        except Exception:
            st = {}
        last_full = float(st.get("last_full_ts") or 0)
        prev_cutoff = str(st.get("cutoff_date") or "")
        # 无起始日期也要做一次全量扫描并落 last_full_ts；否则每轮都从第一页开始，
        # 后续页的旧作品永远不会被扫到。
        if prev_cutoff != cutoff_date or not last_full:
            return True, cutoff_date
        cur = float(now if now is not None else time.time())
        return (cur - last_full) >= AUTO_FULL_SCAN_INTERVAL, cutoff_date

    def _run_round(self, force_full=False):
        cfg = self.get_config()
        cooldown_min = max(0, int(cfg.get("auto_cooldown_minutes") or 0))
        try:
            submit_limit = max(1, min(50, int(cfg.get("auto_batch_limit") or 5)))
        except Exception:
            submit_limit = 5
        cutoff_ts = _auto_cutoff_ts(cfg)
        with self._lock:
            users_snapshot = self._load_users_unlocked()
            n_users = len(users_snapshot)
            if n_users:
                start_idx = self._user_rotation % n_users
                self._user_rotation = (start_idx + 1) % n_users
                ordered_users = (users_snapshot[start_idx:]
                                 + users_snapshot[:start_idx])
            else:
                ordered_users = []
        new_entries = []
        submitted_this_round = 0
        needs_cookie = any(
            bool(u.get("enabled")) or bool(u.get("live_record"))
            for u in users_snapshot if isinstance(u, dict)
        )
        if needs_cookie:
            try:
                chk = webclient.check_cookie()
            except Exception as e:
                chk = {"valid": False, "reason": "error",
                       "message": "Cookie 校验失败：%s" % _short_err(e)}
            if not isinstance(chk, dict):
                chk = {"valid": False, "reason": "error", "message": "Cookie 校验返回异常"}
            if not chk.get("valid"):
                reason = str(chk.get("reason") or "error")
                if reason in ("empty", "expired"):
                    self._pause_auto("login_expired" if reason == "expired" else "no_login")
                    return
                skipped_at = self._now()
                with self._lock:
                    self._last_check_at = skipped_at
                    cur = self.get_config()
                    self._next_check_at = (
                        skipped_at + cur["auto_interval"] * 60.0
                        if cur.get("auto_enabled") and not cur.get("auto_pause_reason")
                        else 0.0)
                self._log("warn", "自动监控本轮跳过：登录态校验受限（%s）"
                          % str(chk.get("message") or reason)[:120])
                return
            if cfg.get("auto_pause_reason"):
                self.resume_paused()
                cfg = self.get_config()

        for u in ordered_users:
            if not u.get("enabled"):
                continue
            sec_uid = u["sec_uid"]
            nickname = u.get("nickname") or ("用户_" + sec_uid[-6:])
            blocked = _blocked_keys(sec_uid)
            now = self._now()
            full_scan, cutoff_date = self._auto_need_full_scan(
                sec_uid, cfg, force_full=force_full, now=now)
            scan_limit = 50 if full_scan else AUTO_ROUTINE_MAX_BATCHES
            if self._should_cooldown(sec_uid, cooldown_min, now):
                fails = self._fail_counts.get(sec_uid, 0)
                self._log("warn", "监控用户 %s 近期连续失败 %d 次，冷却中（%d 分钟），本次跳过"
                          % (nickname, fails, cooldown_min))
                continue
            try:
                user_new = []
                errors = []
                old_count = 0
                downloaded_count = 0
                hit_limit = False
                scan_complete = False
                cursor = 0
                page = 0
                all_older = False
                while page < scan_limit:
                    try:
                        result = self._call_posts(sec_uid, cursor=cursor, count=18)
                    except Exception as e:
                        err = "获取作品列表失败：%s" % _short_err(e)
                        self._record_fail(sec_uid, now)
                        self._update_user_fields(sec_uid, {"last_check_at": now, "last_error": err})
                        self._log("error", "监控检查失败：%s（%s）" % (nickname, err))
                        raise RuntimeError("__handled__")
                    items = self._extract_items(result)
                    page += 1
                    if not items:
                        break
                    try:
                        times = [int(it.get("publish_time") or 0) for it in items
                                 if int(it.get("publish_time") or 0) > 0]
                    except Exception:
                        times = []
                    if cutoff_ts is not None and times and max(times) < cutoff_ts:
                        all_older = True
                    seen = _seen_existing(sec_uid, [it["aweme_id"] for it in items])
                    passed = 0
                    batch_new = 0
                    for it in items:
                        aid = it["aweme_id"]
                        try:
                            pub_ts = int(it.get("publish_time") or 0)
                        except Exception:
                            pub_ts = 0
                        if cutoff_ts is not None:
                            if not pub_ts or pub_ts < cutoff_ts:
                                old_count += 1
                                continue
                        if aid in blocked:
                            try:
                                if db.history_get(aid):
                                    _blocked_remove(sec_uid, aid)
                                    _seen_mark(sec_uid, aid, now)
                                    downloaded_count += 1
                            except Exception:
                                pass
                            continue
                        passed += 1
                        if aid in seen:
                            downloaded_count += 1
                            continue
                        # 历史库已下载过的作品：记为已见并跳过下载/通知
                        try:
                            history = db.history_get(aid)
                        except Exception:
                            history = None
                        if history:
                            _seen_mark(sec_uid, aid, now)
                            downloaded_count += 1
                            continue
                        if submitted_this_round >= submit_limit:
                            hit_limit = True
                            self._log("info", "监控用户 %s 本轮达到提交上限 %d，剩余作品下一轮继续"
                                      % (nickname, submit_limit))
                            break
                        title = str(it.get("title") or "无标题")[:200]
                        author = str(it.get("author") or nickname)
                        source_url = str(it.get("source_url") or "")
                        if not source_url:
                            kind_path = "note" if it.get("kind") == "image" else "video"
                            source_url = "https://www.douyin.com/%s/%s" % (kind_path, aid)
                        # 自动监控用作者作品接口已返回完整归一化数据（含 video_urls/images/desc），
                        # 传给下载器可直接下载，避免再次抓分享页触发风控；仅缺媒体字段时由下载器回退解析。
                        entry = dict(it)
                        entry.update({
                            "sec_uid": str(it.get("sec_uid") or sec_uid),
                            "monitor_sec_uid": sec_uid,
                            "aweme_id": aid,
                            "author": author,
                            "nickname": author,
                            "title": title,
                            "source_url": source_url,
                            "kind": str(it.get("kind") or ""),
                            "cover": str(it.get("cover") or ""),
                        })
                        if self.submit_entry_fn is None and self.submit_fn is None:
                            msg = "未配置自动下载提交器"
                            errors.append(msg)
                            self._log("error", "监控自动下载失败：%s - %s（%s）"
                                      % (author, title[:60], msg))
                            continue
                        # 先暂记已见，避免同一作品在同一轮/并发回调中被重复提交；
                        # 下载失败由 on_task_done 精确移出，下载成功则保留。
                        _seen_mark(sec_uid, aid, now)
                        try:
                            if self.submit_entry_fn is not None:
                                submitted = self.submit_entry_fn(source_url, entry)
                            else:
                                submitted = self.submit_fn(source_url)
                        except Exception as e:
                            try:
                                _seen_unmark(sec_uid, aid)
                            except Exception:
                                pass
                            msg = "提交下载失败：%s" % _short_err(e)
                            errors.append(msg)
                            self._log("error", "监控自动下载失败：%s - %s（%s）"
                                      % (author, title[:60], msg))
                            continue
                        if isinstance(submitted, dict) and submitted.get("skipped"):
                            continue
                        user_new.append(entry)
                        new_entries.append(entry)
                        batch_new += 1
                        submitted_this_round += 1
                    if hit_limit:
                        break
                    if all_older:
                        scan_complete = True
                        if full_scan:
                            self._log("info", "监控用户 %s 第 %d 批均早于起始日期，停止继续扫描"
                                      % (nickname, page))
                        break
                    if not full_scan:
                        if batch_new == 0:
                            if errors:
                                self._log("warn", "监控用户 %s 快速检查第 %d 批提交失败 %d 条，"
                                          "停止继续扫描（下次检查重试）"
                                          % (nickname, page, len(errors)))
                            break
                        try:
                            has_more = bool(result.get("has_more"))
                            next_cursor = result.get("cursor") or 0
                        except Exception:
                            has_more, next_cursor = False, 0
                        if not has_more or not next_cursor or next_cursor == cursor:
                            scan_complete = True
                            break
                        cursor = next_cursor
                        time.sleep(0.2)
                        continue
                    try:
                        has_more = bool(result.get("has_more"))
                        next_cursor = result.get("cursor") or 0
                    except Exception:
                        has_more, next_cursor = False, 0
                    if not has_more or not next_cursor or next_cursor == cursor:
                        scan_complete = True
                        if page > 1:
                            self._log("info", "监控用户 %s 已翻到底，本次新增 %d 条" %
                                      (nickname, len(user_new)))
                        break
                    cursor = next_cursor
                    time.sleep(0.3)

                # 只有扫到边界/起始日期，且未因提交上限中断，才记录本轮完整补扫完成。
                # 没有 cutoff 时也必须记录，否则每轮都会重新全量扫；scan_limit 截断时也不记，
                # 让下一轮继续从顶部补，已见作品会快速跳过。
                if full_scan and scan_complete and not hit_limit:
                    try:
                        db.auto_scan_set(sec_uid, cutoff_date, time.time())
                    except Exception:
                        pass
                updates = {
                    "initialized": True,
                    "last_check_at": now,
                    "last_error": (errors[0] if errors else ""),
                    "fail_count": 0,
                    "last_fail_at": 0.0,
                    "cooldown_until": 0.0,
                }
                with self._lock:
                    self._fail_counts.pop(sec_uid, None)
                    self._fail_times.pop(sec_uid, None)
                if user_new:
                    updates["last_new_at"] = now
                self._update_user_fields(sec_uid, updates)
                if user_new:
                    self._log("info", "监控用户 %s 发现 %d 个新作品%s"
                              % (nickname, len(user_new),
                                 ("（本轮达到提交上限 %d）" % submit_limit) if hit_limit else ""))
                elif old_count:
                    self._log("info", "监控用户 %s 无新内容%s（%d 条早于起始日期）"
                              % (nickname, "" if full_scan else "（快速检查）", old_count))
                else:
                    self._log("info", "监控用户 %s 无新内容%s"
                              % (nickname, "" if full_scan else "（快速检查）"))
            except RuntimeError as e:
                if str(e) == "__handled__":
                    continue
                err = "检查处理异常：%s" % _short_err(e)
                self._record_fail(sec_uid, now)
                self._update_user_fields(sec_uid, {"last_check_at": now, "last_error": err})
                self._log("error", "监控检查异常：%s（%s）" % (nickname, err))
            except Exception as e:
                err = "检查处理异常：%s" % _short_err(e)
                self._record_fail(sec_uid, now)
                self._update_user_fields(sec_uid, {"last_check_at": now, "last_error": err})
                self._log("error", "监控检查异常：%s（%s）" % (nickname, err))

        finished = self._now()
        live_enabled = False
        try:
            live_enabled = bool(db.get_config().get("live_record_enabled"))
        except Exception:
            live_enabled = False
        if live_enabled and callable(self.live_poll_fn):
            try:
                started_live = self.live_poll_fn(users_snapshot, None)
                if started_live:
                    self._log("info", "直播检测：检测到 %d 个监控作者开播，已自动开始录制"
                              % int(started_live))
            except Exception as e:
                self._log("error", "直播自动检测失败：%s" % _short_err(e))
        cur_cfg = self.get_config()
        with self._lock:
            self._last_check_at = finished
            if cur_cfg.get("auto_enabled"):
                self._next_check_at = finished + cur_cfg["auto_interval"] * 60.0
            else:
                self._next_check_at = 0.0
        if new_entries:
            self._log("info", _build_new_message(new_entries, 500))
            self._notify(_build_new_message(new_entries, 200))

    def _notify(self, msg):
        """发送新作品通知（企业微信）；同步、timeout 8s，失败只记日志。"""
        text = str(msg if msg is not None else "")[:200]
        if not text:
            return
        cfg = self.get_config()
        wecom = cfg.get("wecom_webhook") or ""
        if wecom:
            ok, err = _http_post_json(
                wecom, {"msgtype": "text", "text": {"content": text}}, timeout=8)
            if not ok:
                self._log("error", "企业微信通知发送失败：%s" % err)
