# -*- coding: utf-8 -*-
"""Douyin-Downloader HTTP 服务入口（独立项目，不依赖 BLBLD）。"""
from __future__ import annotations

import ipaddress
import hashlib
import io
import json
import logging
import math
import os
import re
import signal
import sqlite3
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler


def _load_dotenv():
    """加载程序目录 .env（不覆盖已有环境变量）；支持 export KEY=VALUE 与注释。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


_load_dotenv()

from dy import __version__
from dy.core import account as dy_account, auth, db, item_cache
from dy.douyin import links as dy_links, user as dy_user, webclient as dy_webclient
from dy.douyin.client import resolve_text, UA as DY_UA
from dy.douyin.parser import _media_allowed
from dy.download.downloader import (
    DownloadManager, get_download_base, validate_download_dir,
    LocalStageRelay, LOCAL_STAGE_ROOT,
)
from dy.auto.monitor import AutoMonitor
from dy.live.manager import LiveManager, normalize_live_config, DEFAULT_LIVE_CONFIG
from dy.sync.cloud import CloudSync
from dy.sync import cloud as dy_sync
from curl_cffi import requests as cffi_requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
LOG_DIR = os.path.abspath(os.environ.get("DY_LOG_DIR") or os.path.join(BASE_DIR, "logs"))
DATA_DIR = db.DATA_DIR
LOG_FILE = os.path.join(LOG_DIR, "server.log")

AUTH_ENABLED = False
MANAGER = None
LOCAL_RELAY = LocalStageRelay(LOCAL_STAGE_ROOT)
AUTO = None
LIVE = None
SYNC = None
_logger = logging.getLogger("dydl")

_ROUTES_GET = {}
_ROUTES_POST = {}
_LOGIN_FAILS = {}
_LOGIN_LOCK = threading.Lock()
_MAX_BODY = 4 * 1024 * 1024
_THUMB_SEM = threading.BoundedSemaphore(1)
_AVATAR_CACHE_MAX_BYTES = 30 * 1024 * 1024
_AVATAR_CACHE_TTL = 7 * 86400
_AVATAR_CACHE_LOCK = threading.Lock()
_AVATAR_CACHE_BYTES = None
_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}

_BACKUP_APP = "Douyin-Downloader"
_BACKUP_VERSION = 1
_BACKUP_CONFIG_KEYS = (
    "download_dir", "max_concurrent", "download_threads", "folder_template", "file_template",
    "proxy", "speed_limit", "max_duration", "download_target",
    "login_user", "login_password", "douyin_cookie",
    "live_record_enabled", "live_qn", "live_segment_minutes",
    "live_reconnect_delay", "live_max_retry",
)
_SYNC_INTERNAL_KEYS = frozenset({
    "meta_backup_last_ts", "meta_backup_last_try_ts", "meta_backup_last_error",
    "meta_backup_last_file", "meta_backup_last_hash", "meta_backup_last_size",
})
_BACKUP_HISTORY_MAX = 5000
_AWEME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_CREATED_AT_MIN = 946684800  # 2000-01-01 00:00:00 UTC，合理范围下限
_CREATED_AT_FUTURE_SKEW = 86400


def _setup_logging():
    global _logger
    os.makedirs(LOG_DIR, exist_ok=True)
    _logger.setLevel(logging.DEBUG)
    _logger.handlers.clear()
    _logger.propagate = False
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    con = logging.StreamHandler(sys.stderr)
    con.setFormatter(fmt)
    con.setLevel(logging.INFO)
    _logger.addHandler(con)
    try:
        fh = RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.setLevel(logging.DEBUG)
        _logger.addHandler(fh)
    except OSError as e:
        _logger.warning("日志文件不可写：%s", e)


def log_fn(level, msg):
    lv = str(level or "info").lower()
    text = str(msg)[:1000]
    if lv == "error":
        _logger.error(text)
    elif lv in ("warn", "warning"):
        _logger.warning(text)
    else:
        _logger.info(text)


def _resolve_port(cfg):
    env = (os.environ.get("DY_PORT") or "").strip()
    if env.isdigit():
        return int(env), "env:DY_PORT"
    try:
        p = int(cfg.get("port") or 8010)
    except Exception:
        p = 8010
    return p, "default"


def _auth_mode():
    return (os.environ.get("DY_AUTH") or "auto").strip().lower()


def _is_loopback(host):
    h = str(host or "").strip().lower().strip("[]")
    if h in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except Exception:
        return False


def _public_config(cfg=None):
    cfg = cfg if cfg is not None else db.get_config()
    out = {
        "download_dir": cfg.get("download_dir") or "",
        "effective_download_dir": get_download_base(cfg),
        "max_concurrent": int(cfg.get("max_concurrent") or 2),
        "download_threads": max(1, min(8, int(cfg.get("download_threads") or 2))),
        "folder_template": cfg.get("folder_template") or "",
        "file_template": cfg.get("file_template") or "",
        "proxy": cfg.get("proxy") or "",
        "speed_limit": int(cfg.get("speed_limit") or 0),
        "max_duration": int(cfg.get("max_duration") or 0),
        "download_target": cfg.get("download_target") if cfg.get("download_target") in ("server", "local") else "server",
        "auth_enabled": AUTH_ENABLED,
        "version": __version__,
    }
    return out


def _client_ip_from_handler(h):
    peer = h.client_address[0] if getattr(h, "client_address", None) else "?"
    if not _is_loopback(peer):
        return peer
    real = (h.headers.get("X-Real-IP") or "").strip()
    if real:
        return real
    xff = (h.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return peer


def _login_allowed(ip):
    now = time.time()
    with _LOGIN_LOCK:
        rec = _LOGIN_FAILS.get(ip)
        if rec and now < rec[1]:
            return False, int(rec[1] - now) + 1
        if rec and now >= rec[1]:
            _LOGIN_FAILS.pop(ip, None)
    return True, 0


def _login_note(ip, ok):
    now = time.time()
    with _LOGIN_LOCK:
        if ok:
            _LOGIN_FAILS.pop(ip, None)
            return
        rec = _LOGIN_FAILS.get(ip) or [0, 0.0]
        rec[0] += 1
        if rec[0] >= 5:
            rec[1] = now + min(60 * (2 ** min(rec[0] - 5, 5)), 960)
        _LOGIN_FAILS[ip] = rec
        if len(_LOGIN_FAILS) > 2000:
            cutoff = now - 3600
            for k in [k for k, v in _LOGIN_FAILS.items() if v[1] < cutoff][:500]:
                _LOGIN_FAILS.pop(k, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "DouyinDownloader/" + __version__
    sys_version = ""

    # ---------------- 基础响应 ----------------
    def log_message(self, fmt, *args):
        return

    def _send_bytes(self, body, code=200, content_type="text/plain; charset=utf-8", headers=None):
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, code=code, content_type="application/json; charset=utf-8",
                         headers={"Cache-Control": "no-store"})

    def _error(self, msg, code=400, field=None, extra=None):
        out = {"ok": False, "error": str(msg)}
        if field:
            out["field"] = field
        if extra:
            out.update(extra)
        self._json(out, code)

    def _read_body(self):
        raw_len = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_len)
        except Exception:
            raise ValueError("Content-Length 不合法")
        if length <= 0:
            return ""
        if length > _MAX_BODY:
            raise ValueError("请求体过大（上限 %dMB）" % max(1, _MAX_BODY // (1024 * 1024)))
        return self.rfile.read(length).decode("utf-8", "replace")

    def _token(self):
        tok = self.headers.get("X-Access-Token") or ""
        if not tok:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            vals = q.get("token") or []
            if vals:
                tok = vals[0]
        if not tok:
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "dydl_token" and v:
                    tok = v
                    break
        return tok

    def _authed(self):
        if not AUTH_ENABLED:
            return True
        return auth.verify_token(self._token())

    def _origin_ok(self):
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            return False
        raw = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if not raw:
            return True
        try:
            src = urllib.parse.urlparse(raw).netloc.lower()
        except Exception:
            return False
        mine = (self.headers.get("Host") or "").lower()
        if not mine:
            return True
        if src == mine:
            return True
        fwd = (self.headers.get("X-Forwarded-Host") or "").lower()
        if fwd and src == fwd:
            return True
        return False

    def _guard(self, path):
        if not path.startswith("/api/"):
            return True
        # /api/local_dl 使用独立短期票据鉴权（不使用主 token / Cookie）
        if path in ("/api/health", "/api/me", "/api/login", "/api/local_dl"):
            return True
        if AUTH_ENABLED and not self._authed():
            self._error("unauthorized", 401, extra={"need_login": True})
            return False
        # 整站要求先配置抖音 Cookie；仅保留登录、账号/设置与 Cookie 相关接口
        cookie_exempt = {
            "/api/logout", "/api/change_password",
            "/api/cookie", "/api/cookie/check",
            "/api/backup/import",
        }
        if path in cookie_exempt:
            return True
        try:
            ck = str(db.get_raw_config().get("douyin_cookie") or "").strip()
        except Exception:
            ck = ""
        if not ck:
            self._json({"ok": False, "error": "请先设置抖音 Cookie", "need_cookie": True}, 403)
            return False
        return True

    # ---------------- HTTP 方法 ----------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        try:
            if not self._guard(path):
                return
            if path in ("/", "/index.html"):
                self._serve_static("index.html")
            elif path.startswith("/static/"):
                self._serve_static(path[len("/static/"):])
            elif path in _ROUTES_GET:
                _ROUTES_GET[path](self, params)
            else:
                self._error("Not found", 404)
        except Exception as e:
            self._log_internal("GET", path, e)
            self._error("服务器内部错误", 500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if not self._guard(path):
                return
            if not self._origin_ok():
                self._error("拒绝跨站请求", 403)
                return
            body = self._read_body()
            try:
                data = json.loads(body) if body else {}
            except json.JSONDecodeError:
                self._error("请求体不是合法 JSON", 400)
                return
            if not isinstance(data, dict):
                self._error("请求体必须是 JSON 对象", 400)
                return
            fn = _ROUTES_POST.get(path)
            if not fn:
                self._error("Not found", 404)
                return
            fn(self, data)
        except ValueError as e:
            self._error(str(e), 400)
        except Exception as e:
            self._log_internal("POST", path, e)
            self._error("服务器内部错误", 500)

    def _log_internal(self, method, path, exc):
        try:
            _logger.error("%s %s 内部错误：%s", method, path, exc, exc_info=True)
        except Exception:
            pass

    def _serve_static(self, filename):
        name = os.path.basename(filename)
        filepath = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(filepath):
            self._error("Not found", 404)
            return
        ext = os.path.splitext(name)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
            ".ico": "image/x-icon", ".webp": "image/webp",
        }.get(ext, "application/octet-stream")
        try:
            st = os.stat(filepath)
            etag = '"%x-%x"' % (int(st.st_mtime), st.st_size)
            # 带 ?v= 的静态资源由 index.html 版本号寻址，改动必 bump ?v=，
            # 可用 immutable 长缓存省去每次刷新 14 个 JS/CSS 的 304 协商；
            # index.html（不带 ?v= 也强制）保持 no-cache，确保版本号即时更新。
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            has_v = name != "index.html" and bool((q.get("v") or [""])[0].strip())
            cache_control = "public, max-age=31536000, immutable" if has_v else "no-cache"
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", cache_control)
                self.end_headers()
                return
            with open(filepath, "rb") as f:
                body = f.read()
            self._send_bytes(body, 200, ctype,
                             {"ETag": etag, "Cache-Control": cache_control})
        except OSError:
            self._error("Not found", 404)


# ==================== 可测试的纯逻辑辅助 ====================

def _coerce_bool(value):
    """把导入/请求里的布尔值宽松转成 bool（字符串 false/0/no/off 视为 False）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return bool(value)


def _backup_config(cfg=None):
    """白名单配置（包含登录凭据/抖音 Cookie，用于完整迁移）。"""
    cfg = cfg if cfg is not None else db.get_config()
    try:
        max_concurrent = int(cfg.get("max_concurrent") or 2)
    except Exception:
        max_concurrent = 2
    out = {
        "download_dir": str(cfg.get("download_dir") or ""),
        "max_concurrent": max_concurrent,
        "download_threads": max(1, min(8, int(cfg.get("download_threads") or 2))),
        "folder_template": str(cfg.get("folder_template") or ""),
        "file_template": str(cfg.get("file_template") or ""),
        "proxy": str(cfg.get("proxy") or ""),
        "speed_limit": max(0, int(cfg.get("speed_limit") or 0)),
        "max_duration": max(0, int(cfg.get("max_duration") or 0)),
        "login_user": str(cfg.get("login_user") or "admin"),
        "douyin_cookie": str(cfg.get("douyin_cookie") or ""),
        "live_record_enabled": bool(cfg.get("live_record_enabled", False)),
        "live_qn": int(cfg.get("live_qn") or 10000),
        "live_segment_minutes": int(cfg.get("live_segment_minutes") or 0),
        "live_reconnect_delay": int(cfg.get("live_reconnect_delay") or 30),
        "live_max_retry": 10 if cfg.get("live_max_retry") is None else int(cfg.get("live_max_retry")),
    }
    login_password = str(cfg.get("login_password") or "")
    if login_password:
        out["login_password"] = login_password
    return out

def _backup_sync_config():
    try:
        cfg = SYNC.config() if SYNC is not None else dy_sync.normalize_config(
            db.load_sync_config() or {})
    except Exception:
        try:
            cfg = dy_sync.normalize_config(db.load_sync_config() or {})
        except Exception:
            cfg = dict(dy_sync.DEFAULT_CONFIG)
    return {k: v for k, v in (cfg or {}).items()
            if k in dy_sync.DEFAULT_CONFIG and k not in _SYNC_INTERNAL_KEYS}


def _backup_credentials():
    out = {}
    names = (("baidu_app", ".baidu_app.json"), ("baidu_token", ".blblbdy_token.json"))
    for key, fn in names:
        p = None
        try:
            p = SYNC.credential_path(fn) if SYNC is not None else os.path.join(db.DATA_DIR, fn)
        except Exception:
            p = os.path.join(db.DATA_DIR, fn)
        try:
            if p and os.path.isfile(p):
                with open(p, "r", encoding="utf-8") as f:
                    blob = json.load(f)
                if isinstance(blob, dict):
                    out[key] = blob
        except Exception:
            pass
    return out


def build_backup(include_history=True, include_credentials=False):
    """构建备份对象。include_history=False 时不导出 history 字段。"""
    auto_state = AUTO.export_state() if AUTO is not None else {
        "auto_config": db.get_raw_config().get("auto_config") or {},
        "auto_users": db.get_raw_config().get("auto_users") or [],
    }
    backup = {
        "app": _BACKUP_APP,
        "version": _BACKUP_VERSION,
        "exported_at": int(time.time()),
        "config": _backup_config(),
        "auto_config": auto_state.get("auto_config") or {},
        "auto_users": auto_state.get("auto_users") or [],
        "sync_config": _backup_sync_config(),
        "authors": db.authors_all(),
    }
    if include_credentials:
        backup.update(_backup_credentials())
    if include_history:
        backup["history"] = db.history_all()
    return backup


def _validate_backup_config_item(key, value):
    """校验单个白名单配置项，返回 (ok, normalized)。"""
    if key == "download_dir":
        if not isinstance(value, str):
            return False, None
        ok, val = validate_download_dir(value)
        return (True, val) if ok else (False, None)
    if key == "download_target":
        s = str(value or "").strip().lower()
        return (True, s) if s in ("server", "local") else (False, None)
    if key == "max_concurrent":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return False, None
        try:
            v = int(value)
        except Exception:
            return False, None
        if isinstance(value, float) and not math.isfinite(value):
            return False, None
        if isinstance(value, float) and not value.is_integer():
            return False, None
        if v < 1 or v > 8:
            return False, None
        return True, v
    if key == "download_threads":
        if isinstance(value, bool):
            return False, None
        try:
            v = int(value)
        except Exception:
            return False, None
        if v < 1 or v > 8:
            return False, None
        return True, v
    if key in ("folder_template", "file_template"):
        if not isinstance(value, str):
            return False, None
        s = value.strip()
        if "\x00" in s or len(s) > 200:
            return False, None
        return True, s
    if key in ("speed_limit", "max_duration"):
        if isinstance(value, bool):
            return False, None
        try:
            v = int(value)
        except Exception:
            return False, None
        maxv = 1024000 if key == "speed_limit" else 100000
        if v < 0 or v > maxv:
            return False, None
        return True, v
    if key == "proxy":
        if value is None:
            value = ""
        if not isinstance(value, str):
            return False, None
        pv = value.strip()
        if pv:
            try:
                pu = urllib.parse.urlparse(pv)
            except Exception:
                return False, None
            if pu.scheme not in ("http", "https") or not pu.hostname:
                return False, None
        return True, pv
    if key == "login_user":
        if not isinstance(value, str):
            return False, None
        u = value.strip()
        if not u or len(u) > 50 or any(ord(ch) < 32 or ord(ch) == 127 for ch in u):
            return False, None
        return True, u
    if key == "login_password":
        if not isinstance(value, str) or len(value) > 512:
            return False, None
        parts = value.split("$", 3)
        if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
            return False, None
        return True, value
    if key == "douyin_cookie":
        if value is None:
            value = ""
        if not isinstance(value, str):
            return False, None
        ck = value.strip()
        if len(ck) > dy_webclient.MAX_COOKIE_LEN or "\r" in ck or "\n" in ck or "\x00" in ck:
            return False, None
        return True, ck
    if key == "live_record_enabled":
        if isinstance(value, bool):
            return True, value
        if isinstance(value, (int, str)):
            return True, _coerce_bool(value)
        return False, None
    if key in ("live_qn", "live_segment_minutes", "live_reconnect_delay", "live_max_retry"):
        if isinstance(value, bool):
            return False, None
        try:
            v = int(value)
        except Exception:
            return False, None
        if key == "live_qn":
            if v not in (30000, 20000, 10000, 400, 250, 150, 80):
                return False, None
        elif key == "live_segment_minutes":
            if v < 0 or v > 360:
                return False, None
        elif key == "live_reconnect_delay":
            if v < 5 or v > 600:
                return False, None
        elif key == "live_max_retry":
            if v < 0 or v > 100:
                return False, None
        return True, v
    return False, None


def _backup_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def _clean_history_item(item):
    """校验并规范化单条导入历史；不合法返回 None。"""
    if not isinstance(item, dict):
        return None
    aid = item.get("aweme_id")
    if not isinstance(aid, str) or not _AWEME_ID_RE.match(aid):
        return None
    files = item.get("files")
    if not isinstance(files, list):
        files = []
    publish_time = 0
    raw_pt = item.get("publish_time")
    if raw_pt is not None and not isinstance(raw_pt, bool):
        try:
            publish_time = int(raw_pt)
        except Exception:
            publish_time = 0
    now = time.time()
    created_at = None
    raw_ct = item.get("created_at")
    if raw_ct is not None and not isinstance(raw_ct, bool) and isinstance(raw_ct, (int, float, str)):
        try:
            c = float(raw_ct)
            if math.isfinite(c) and _CREATED_AT_MIN <= c <= now + _CREATED_AT_FUTURE_SKEW:
                created_at = c
        except Exception:
            created_at = None
    if created_at is None:
        created_at = now
    co_creators = []
    raw_co = item.get("co_creators")
    if isinstance(raw_co, list):
        for x in raw_co:
            if not isinstance(x, dict):
                continue
            uid = _backup_text(x.get("uid"))
            if not uid:
                continue
            co_creators.append({
                "uid": uid,
                "sec_uid": _backup_text(x.get("sec_uid")),
                "nickname": _backup_text(x.get("nickname")),
                "role_id": x.get("role_id"),
                "role_title": _backup_text(x.get("role_title")),
                "index": x.get("index"),
                "invite_status": x.get("invite_status"),
            })
    is_cooperation = 1 if (item.get("is_cooperation") or co_creators) else 0
    return {
        "aweme_id": aid,
        "kind": _backup_text(item.get("kind")),
        "title": _backup_text(item.get("title")),
        "author": _backup_text(item.get("author")),
        "author_uid": _backup_text(item.get("author_uid")),
        "sec_uid": _backup_text(item.get("sec_uid")),
        "co_creators": co_creators,
        "is_cooperation": is_cooperation,
        "publish_time": publish_time,
        "cover": _backup_text(item.get("cover")),
        "files": files,
        "source_url": _backup_text(item.get("source_url")),
        "created_at": created_at,
    }


def apply_backup(payload, options=None):
    """应用备份对象，返回导入统计；顶层格式错误抛 ValueError（由 handler 转 400）。"""
    options = dict(options or {})
    if not isinstance(payload, dict):
        raise ValueError("备份数据格式不正确")
    app = payload.get("app")
    if app is not None and str(app) != _BACKUP_APP:
        raise ValueError("备份文件不属于 Douyin-Downloader")
    ver = payload.get("version")
    if ver is not None:
        if isinstance(ver, bool) or not isinstance(ver, int) or ver != _BACKUP_VERSION:
            raise ValueError("不支持的备份版本")
    config = payload.get("config")
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("备份配置格式不正确")
    history = payload.get("history")
    if history is None:
        history = []
    if not isinstance(history, list):
        raise ValueError("备份历史记录必须是数组")
    skipped = 0
    if len(history) > _BACKUP_HISTORY_MAX:
        skipped += len(history) - _BACKUP_HISTORY_MAX
        history = history[:_BACKUP_HISTORY_MAX]
    config_patch = {}
    for key, value in config.items():
        if key not in _BACKUP_CONFIG_KEYS:
            continue
        ok, normalized = _validate_backup_config_item(key, value)
        if not ok:
            skipped += 1
            continue
        config_patch[key] = normalized

    auto_config = payload.get("auto_config")
    if auto_config is not None and not isinstance(auto_config, dict):
        skipped += 1
        auto_config = None
    auto_users = payload.get("auto_users")
    if auto_users is not None and not isinstance(auto_users, list):
        skipped += 1
        auto_users = None
    sync_config = payload.get("sync_config")
    if sync_config is not None and not isinstance(sync_config, dict):
        skipped += 1
        sync_config = None
    authors = payload.get("authors")
    if authors is not None and not isinstance(authors, list):
        skipped += 1
        authors = None

    cleaned = []
    for raw_item in history:
        item = _clean_history_item(raw_item)
        if item is None:
            skipped += 1
            continue
        cleaned.append(item)

    applied = {}
    if config_patch and options.get("apply_config", True):
        db.set_config_values(config_patch)
        applied["config_imported"] = len(config_patch)
    else:
        applied["config_imported"] = 0
    if options.get("apply_auto", True) and (auto_config is not None or auto_users is not None):
        # 失败必须向上抛出，由 apply_backup_atomic 从恢复前快照整体回滚；
        # 不再吞掉异常返回“部分成功”，否则数据库会停留在半应用状态。
        if AUTO is not None:
            st = AUTO.import_state(auto_config, auto_users)
            applied["auto_config_imported"] = 1 if auto_config is not None else 0
            applied["auto_users_imported"] = int(st.get("users") or 0)
        else:
            vals = {}
            if auto_config is not None:
                vals["auto_config"] = auto_config
            if auto_users is not None:
                vals["auto_users"] = auto_users
            if vals:
                db.set_config_values(vals)
            applied["auto_config_imported"] = 1 if auto_config is not None else 0
            applied["auto_users_imported"] = len(auto_users or [])
    if options.get("apply_sync", True) and sync_config is not None:
        if SYNC is not None:
            _ur = SYNC.update_config(sync_config)
            if isinstance(_ur, dict) and _ur.get("ok") is False:
                raise RuntimeError(_ur.get("error") or "导入同步配置失败")
        else:
            db.save_sync_config(dy_sync.normalize_config(sync_config))
        applied["sync_config_imported"] = 1
    if options.get("apply_authors", True) and authors is not None:
        ar = db.authors_import(authors)
        applied["authors_imported"] = int(ar.get("imported") or 0)
        applied["authors_updated"] = int(ar.get("updated") or 0)
        skipped += int(ar.get("skipped") or 0)

    cred_n = 0
    if options.get("apply_credentials", True):
        for key, fn in (("baidu_app", ".baidu_app.json"),
                        ("baidu_token", ".blblbdy_token.json")):
            blob = payload.get(key)
            if not isinstance(blob, dict):
                continue
            try:
                d = SYNC.credential_dir() if SYNC is not None else db.DATA_DIR
                p = os.path.join(d, fn)
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(blob, f, ensure_ascii=False, indent=1)
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
                os.chmod(p, 0o600)
                cred_n += 1
            except Exception as e:
                # 凭据只写了一半同样要回滚，不能留下“数据库已回滚、凭据却是新的”状态。
                raise RuntimeError("导入网盘凭据失败：%s" % str(e)[:160]) from e
        applied["credentials_imported"] = cred_n

    if options.get("apply_history", True) and cleaned:
        res = db.history_import(cleaned)
    else:
        res = {"imported": 0, "updated": 0}
    out = {
        "config_imported": applied.get("config_imported", 0),
        "history_imported": int(res.get("imported", 0)),
        "history_updated": int(res.get("updated", 0)),
        "skipped": skipped,
    }
    out.update({k: v for k, v in applied.items() if k != "config_imported"})
    return out


def _create_restore_snapshot():
    """恢复备份前通过 SQLite 在线备份当前数据库；返回快照路径或空串。"""
    try:
        snap_dir = os.path.join(db.DATA_DIR, "restore_snapshots")
        os.makedirs(snap_dir, exist_ok=True)
        dst_path = os.path.join(snap_dir, "dydl-before-restore-%s.db" %
                                time.strftime("%Y%m%d-%H%M%S"))
        with db._LOCK:
            src = sqlite3.connect(db.DB_PATH)
            dst = sqlite3.connect(dst_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        os.chmod(dst_path, 0o600)
        files = sorted(os.path.join(snap_dir, x) for x in os.listdir(snap_dir)
                       if x.endswith(".db"))
        for old in files[:-5]:
            try:
                os.remove(old)
            except OSError:
                pass
        return dst_path
    except Exception as e:
        raise RuntimeError("创建恢复前快照失败：%s" % str(e)[:160])


def _credential_backup_paths():
    d = SYNC.credential_dir() if SYNC is not None else db.DATA_DIR
    return [os.path.join(d, '.baidu_app.json'),
            os.path.join(d, '.blblbdy_token.json')]


def _snapshot_credential_files():
    """记录恢复前的网盘凭据文件内容；不存在的文件记为 None，回滚时删掉。"""
    saved = {}
    for p in _credential_backup_paths():
        try:
            with open(p, 'rb') as f:
                saved[p] = f.read()
        except FileNotFoundError:
            saved[p] = None
    return saved


def _restore_credential_files(saved):
    errors = []
    for p, data in (saved or {}).items():
        try:
            if data is None:
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
            else:
                tmp = p + '.rollback.tmp'
                with open(tmp, 'wb') as f:
                    f.write(data)
                os.chmod(tmp, 0o600)
                os.replace(tmp, p)
        except Exception as e:
            errors.append('%s: %s' % (os.path.basename(p), str(e)[:80]))
    if errors:
        raise RuntimeError('；'.join(errors))


def _restore_db_from_snapshot(snap_path):
    """用恢复前快照覆盖当前数据库；失败时保留快照文件供人工恢复。"""
    if not snap_path or not os.path.isfile(snap_path):
        raise RuntimeError('恢复前快照不存在')
    with db._LOCK:
        src = sqlite3.connect(snap_path)
        dst = sqlite3.connect(db.DB_PATH)
        try:
            src.backup(dst)
            try:
                dst.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            except Exception:
                pass
        finally:
            dst.close()
            src.close()


def _reload_after_db_restore():
    errors = []
    if AUTO is not None:
        try:
            AUTO.reload_after_db_restore()
        except Exception as e:
            errors.append('自动监控状态重载失败：%s' % str(e)[:120])
    if SYNC is not None:
        try:
            SYNC.reload_after_db_restore()
        except Exception as e:
            errors.append('同步状态重载失败：%s' % str(e)[:120])
    try:
        dy_webclient.clear_self_cache()
        dy_account.clear_account_cache()
    except Exception as e:
        errors.append('账号缓存清理失败：%s' % str(e)[:120])
    if errors:
        raise RuntimeError('；'.join(errors))


def apply_backup_atomic(payload, options=None, snapshot_path=None):
    """应用备份；任何一步失败都从恢复前快照整体回滚（数据库 + 网盘凭据）。"""
    opts = dict(options or {})
    snap = snapshot_path or _create_restore_snapshot()
    creds = None
    if opts.get('apply_credentials', True):
        try:
            creds = _snapshot_credential_files()
        except Exception as e:
            raise RuntimeError('保存恢复前网盘凭据失败：%s' % str(e)[:160])
    try:
        return apply_backup(payload, opts)
    except Exception as e:
        is_validation = isinstance(e, ValueError)
        rollback_errors = []
        if creds is not None:
            try:
                _restore_credential_files(creds)
            except Exception as re:
                rollback_errors.append('凭据回滚失败：%s' % str(re)[:160])
        db_restored = False
        try:
            _restore_db_from_snapshot(snap)
            db_restored = True
        except Exception as re:
            rollback_errors.append('数据库回滚失败：%s' % str(re)[:160])
        if db_restored:
            try:
                _reload_after_db_restore()
            except Exception as re:
                rollback_errors.append(str(re)[:200])
        if rollback_errors:
            raise RuntimeError('应用备份失败（%s），回滚不完整（%s），快照：%s' % (
                str(e)[:160], '；'.join(rollback_errors), snap)) from e
        if is_validation:
            # 即使格式校验错误也先回滚（防止未来新增写入后抛 ValueError）；
            # 回滚成功后仍按原样返回 400，不改变接口语义。
            raise
        raise RuntimeError('应用备份失败，已回滚到恢复前状态：%s' % str(e)[:200]) from e


def change_password_patch(raw, data):
    """校验改密请求并生成配置补丁。

    返回 (patch, None) 表示通过；返回 (None, (code, msg, field)) 表示校验失败。
    patch 可能包含 login_user / login_password（新哈希），不会写入其他键。
    """
    raw = raw or {}
    data = data if isinstance(data, dict) else {}
    stored = str(raw.get("login_password") or "")
    old_pw = data.get("old_password")
    old_pw = "" if old_pw is None else str(old_pw)
    if not old_pw:
        return None, (400, "请输入原密码", "old_password")
    if not stored or not auth.verify_password(old_pw, stored):
        return None, (401, "原密码错误", "old_password")

    patch = {}
    uname = data.get("username")
    if uname is not None:
        if not isinstance(uname, str):
            return None, (400, "用户名格式不正确", "username")
        uname = uname.strip()
        if uname:
            if len(uname) > 50:
                return None, (400, "用户名长度需为 1~50 个字符", "username")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in uname):
                return None, (400, "用户名包含非法控制字符", "username")
            patch["login_user"] = uname

    new_pw = data.get("new_password")
    if new_pw is not None and new_pw != "":
        if not isinstance(new_pw, str):
            return None, (400, "新密码格式不正确", "new_password")
        if len(new_pw) < 6 or len(new_pw) > 128:
            return None, (400, "新密码长度需为 6~128 个字符", "new_password")
        patch["login_password"] = auth.hash_password(new_pw)
    return patch, None


# ==================== API 处理器 ====================

def api_health(h, params):
    h._json({"ok": True, "version": __version__, "time": int(time.time())})


def api_me(h, params):
    enabled = bool(AUTH_ENABLED)
    authed = (not enabled) or h._authed()
    out = {"ok": True, "auth_enabled": enabled, "authenticated": authed,
           "needs_login": enabled and not authed, "version": __version__}
    if authed:
        raw = db.get_raw_config()
        out["user"] = str(raw.get("login_user") or "admin")
    h._json(out)


def api_config_get(h, params):
    h._json({"ok": True, "config": _public_config()})


def api_config_save(h, data):
    cfg = db.get_config()
    patch = {}
    if "download_dir" in data:
        ok, val = validate_download_dir(data.get("download_dir"))
        if not ok:
            h._error(val, 400, "download_dir")
            return
        patch["download_dir"] = val
    for k, label in (("max_concurrent", "并发任务"), ("download_threads", "下载线程")):
        if k in data:
            raw_v = data.get(k)
            if isinstance(raw_v, bool) or (isinstance(raw_v, float) and not raw_v.is_integer()):
                h._error(label + "必须是整数", 400, k)
                return
            try:
                v = int(raw_v)
            except Exception:
                h._error(label + "必须是整数", 400, k)
                return
            if v < 1 or v > 8:
                h._error(label + "需在 1~8 之间", 400, k)
                return
            patch[k] = v
    for k, label in (("folder_template", "文件夹模板"), ("file_template", "文件名模板")):
        if k in data:
            s = str(data.get(k) or "").strip()
            if len(s) > 200 or "\x00" in s:
                h._error(label + "不能超过 200 字符", 400, k)
                return
            patch[k] = s
    for k, label, maxv in (("speed_limit", "下载限速", 1024000),
                           ("max_duration", "时长上限", 100000)):
        if k in data:
            raw_v = data.get(k)
            if isinstance(raw_v, bool):
                h._error(label + "必须是整数", 400, k)
                return
            try:
                v = int(raw_v)
            except Exception:
                h._error(label + "必须是整数", 400, k)
                return
            if v < 0 or v > maxv:
                h._error(label + "超出范围", 400, k)
                return
            patch[k] = v
    if "proxy" in data:
        pv = str(data.get("proxy") or "").strip()
        if pv:
            pu = urllib.parse.urlparse(pv)
            if pu.scheme not in ("http", "https") or not pu.hostname:
                h._error("HTTP 代理需以 http:// 或 https:// 开头", 400, "proxy")
                return
        patch["proxy"] = pv
    if "download_target" in data:
        tv = str(data.get("download_target") or "server").strip().lower()
        if tv not in ("server", "local"):
            h._error("下载去向必须是 server 或 local", 400, "download_target")
            return
        patch["download_target"] = tv
    if patch:
        db.set_config_values(patch)
    h._json({"ok": True, "config": _public_config(db.get_config())})


def api_login(h, data):
    ip = _client_ip_from_handler(h)
    allowed, wait = _login_allowed(ip)
    if not allowed:
        h._error("尝试次数过多，请 %d 秒后重试" % wait, 429)
        return
    raw = db.get_raw_config()
    user = str(raw.get("login_user") or "admin")
    stored = str(raw.get("login_password") or "")
    u = str(data.get("username") or "").strip()
    p = str(data.get("password") or "")
    ok = bool(u == user and stored and auth.verify_password(p, stored))
    _login_note(ip, ok)
    if not ok:
        h._error("账号或密码错误", 401)
        return
    h._json({"ok": True, "token": auth.current_token(), "user": user})


def api_logout(h, data):
    h._json({"ok": True})


def api_status(h, params):
    if MANAGER is None:
        h._json({"ok": True, "tasks": [], "active": 0, "running": 0, "total": 0})
        return
    since = None
    try:
        raw = (params.get("since") or [""])[0] if isinstance(params, dict) else ""
        if raw:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                since = parsed
    except Exception:
        since = None
    out = MANAGER.status(since=since)
    out["ok"] = True
    h._json(out)


def api_resolve(h, data):
    text = str(data.get("text") or data.get("url") or "").strip()
    if not text:
        h._error("请输入抖音链接或分享文案", 400)
        return
    cfg = db.get_config()
    items, errors = resolve_text(text, cfg, max_links=5)
    if not items:
        h._json({"ok": False, "items": [], "errors": errors,
                 "error": errors[0] if errors else "未解析到作品"}, 400)
        return
    h._json({"ok": True, "items": items, "errors": errors})


def api_video_resolve(h, data):
    """搜索单个视频：只接受一个视频链接/分享文案或 15~25 位视频 ID。"""
    data = data or {}
    text = str(data.get("text") or data.get("url") or data.get("aweme_id") or "").strip()
    if not text:
        h._error("请输入抖音视频链接或视频 ID", 400)
        return
    low = text.lower()
    if ("douyin.com/user/" in low or "iesdouyin.com/share/user/" in low
            or (text.startswith("MS4wLjAB") and "http" not in low)):
        h._error("这是作者主页链接，请使用作者主页搜索", 400)
        return
    urls = dy_links.extract_urls(text)
    stripped = text
    for u in urls:
        stripped = stripped.replace(u, " ")
    ids = []
    for m in dy_links.RAW_ID_RE.finditer(stripped):
        value = m.group(1)
        if value not in ids:
            ids.append(value)
    if len(urls) + len(ids) > 1:
        h._error("一次只能解析一个视频，请只输入一个视频链接或视频 ID", 400)
        return
    if not urls and not ids:
        h._error("请输入抖音视频链接或 15–25 位视频 ID", 400)
        return
    cfg = db.get_config()
    items, errors = resolve_text(text, cfg, max_links=1)
    if not items:
        h._json({"ok": False, "items": [], "errors": errors,
                 "error": errors[0] if errors else "视频解析失败"}, 400)
        return
    item = items[0]
    h._json({"ok": True, "item": item, "items": [item], "errors": errors})


def api_download(h, data):
    raw = str(data.get("url") or data.get("text") or "").strip()
    if not raw:
        h._error("缺少链接", 400)
        return
    cfg = db.get_config()
    hint_aid = str(data.get("aweme_id") or "").strip()
    item = None
    if hint_aid and re.fullmatch(r"\d{15,25}", hint_aid):
        use_hint = True
        try:
            tgt = dy_links.parse_target(raw)
            if tgt and tgt.get("aweme_id") and str(tgt.get("aweme_id")) != hint_aid:
                use_hint = False
        except Exception:
            pass
        if use_hint:
            cached = item_cache.get(hint_aid)
            if (cached and str(cached.get("aweme_id") or "") == hint_aid
                    and (cached.get("video_urls") or cached.get("images"))):
                item = cached
    if item is None:
        items, errors = resolve_text(raw, cfg, max_links=1)
        if not items:
            h._error(errors[0] if errors else "作品解析失败", 400)
            return
        item = items[0]
    aid = str(item.get("aweme_id") or hint_aid or "")
    if not aid:
        h._error("作品 ID 解析失败", 400)
        return
    source = str(data.get("source") or "").strip()
    force = _coerce_bool(data.get("force", False))
    if MANAGER is None:
        h._error("下载管理器未初始化", 503)
        return
    raw_target = data.get("target")
    if raw_target is None or str(raw_target).strip() == "":
        raw_target = cfg.get("download_target") or "server"
    target = "local" if str(raw_target).strip().lower() == "local" else "server"
    task, status = MANAGER.submit_checked(
        item.get("source_url") or raw, item, source=source, aweme_id=aid, force=force,
        target=target)
    if status == "downloaded":
        h._json({"ok": True, "already_downloaded": True, "history": db.history_get(aid)})
        return
    if status == "active":
        h._json({"ok": True, "already_active": True, "task": task})
        return
    h._json({"ok": True, "task": task, "item": item})


def api_cancel(h, data):
    tid = str(data.get("task_id") or "").strip()
    if not tid:
        h._error("缺少 task_id", 400)
        return
    ok = MANAGER.cancel(tid) if MANAGER is not None else False
    h._json({"ok": bool(ok), "task_id": tid})


def api_local_dl_prepare(h, data):
    """本地转存任务完成后换取短期下载票据（走正常登录鉴权）。"""
    if MANAGER is None:
        h._error("下载管理器未初始化", 503)
        return
    tid = str((data or {}).get("task_id") or "").strip()
    t = MANAGER.get_task(tid)
    if not t:
        h._error("任务不存在或已被清理", 404)
        return
    if t.get("target") != "local":
        h._error("该任务不是「下载到本地」任务", 400)
        return
    if t.get("status") != "done":
        st = t.get("status")
        h._error("任务尚未成功完成，暂不能下载到本地", 409 if st in ("queued", "downloading") else 400)
        return
    res = LOCAL_RELAY.prepare(tid, title=t.get("title") or "", files_hint=t.get("files"))
    h._json(res, 200 if res.get("ok") else (410 if res.get("expired") else 500))


def api_local_dl(h, params):
    """凭短期票据取流（支持 Range 与 zip，完整传完自动清理暂存目录）。"""
    LOCAL_RELAY.serve(h, params)


def api_retry(h, data):
    tid = str(data.get("task_id") or "").strip()
    if not tid:
        h._error("缺少 task_id", 400)
        return
    if MANAGER is None:
        h._error("下载管理器未初始化", 503)
        return
    ctx = MANAGER.task_auto_context(tid)
    on_done = _make_auto_on_done(ctx[0], ctx[1]) if ctx and ctx[0] else None
    task, reason = MANAGER.retry(tid, on_done=on_done)
    if not task:
        h._error(reason or "任务不存在或无法重试",
                 404 if reason == "任务不存在或无法重试" else 409)
        return
    h._json({"ok": True, "task": task})


def api_tasks_clear(h, data):
    n = MANAGER.clear_finished() if MANAGER is not None else 0
    h._json({"ok": True, "removed": n})


def api_tasks_remove(h, data):
    tid = str(data.get("task_id") or "").strip()
    if not tid:
        h._error("缺少 task_id", 400)
        return
    if MANAGER is None:
        h._json({"ok": False, "error": "下载管理器未初始化"})
        return
    ok, err = MANAGER.remove_finished(tid)
    if not ok:
        h._json({"ok": False, "error": err})
        return
    h._json({"ok": True, "task_id": tid})


def api_history_list(h, params):
    page = (params.get("page") or ["1"])[0]
    size = (params.get("page_size") or ["20"])[0]
    q = (params.get("q") or [""])[0]
    author = (params.get("author") or [""])[0]
    sec_uid = (params.get("sec_uid") or [""])[0]
    h._json({"ok": True, **db.history_list(page, size, q=q, author=author, sec_uid=sec_uid)})


def api_history_keys(h, params):
    h._json({"ok": True, "keys": db.history_keys()})


def api_history_clear(h, data):
    author = str(data.get("author") or "").strip()
    sec_uid = str(data.get("sec_uid") or "").strip()
    removed = db.history_clear(author=author, sec_uid=sec_uid)
    h._json({"ok": True, "removed": removed})


def api_history_remove(h, data):
    aid = str(data.get("aweme_id") or "").strip()
    if not aid:
        h._error("缺少 aweme_id", 400)
        return
    db.history_remove(aid)
    h._json({"ok": True})


def api_change_password(h, data):
    raw = db.get_raw_config()
    patch, err = change_password_patch(raw, data)
    if err:
        code, msg, field = err
        h._error(msg, code, field)
        return
    if patch:
        db.set_config_values(patch)
        if "login_password" in patch:
            auth.rotate_token_secret()
    raw2 = db.get_raw_config()
    user = str(raw2.get("login_user") or "admin")
    token = auth.current_token()
    h._json({"ok": True, "token": token, "user": user})


def api_backup_export(h, data):
    include_history = _coerce_bool(data.get("include_history", True))
    h._json({"ok": True, "backup": build_backup(include_history, include_credentials=True)})


def api_backup_import(h, data):
    before = db.get_raw_config()
    try:
        result = apply_backup_atomic(data)
    except ValueError as e:
        h._error(str(e), 400)
        return
    except Exception as e:
        _logger.exception("导入备份失败：%s", str(e)[:160])
        h._error(str(e)[:300] or "导入备份失败", 500)
        return
    after = db.get_raw_config()
    out = {"ok": True, **result}
    if before.get("live_record_enabled") and not after.get("live_record_enabled"):
        try:
            LIVE.stop_all_sessions()
        except Exception:
            pass
    elif after.get("live_record_enabled") and not before.get("live_record_enabled"):
        try:
            threading.Thread(target=_poll_live_auto, daemon=True).start()
        except Exception:
            pass
    cred_changed = any(before.get(k) != after.get(k) for k in ("login_user", "login_password", "douyin_cookie"))
    if before.get("douyin_cookie") != after.get("douyin_cookie"):
        dy_webclient.clear_self_cache()
        dy_account.clear_account_cache()
        if AUTO is not None and hasattr(AUTO, "clear_fail_states"):
            try:
                AUTO.clear_fail_states()
            except Exception:
                pass
        if AUTO is not None:
            try:
                if after.get("douyin_cookie") and hasattr(AUTO, "resume_paused"):
                    AUTO.resume_paused()
                elif not after.get("douyin_cookie") and hasattr(AUTO, "pause_for_login"):
                    AUTO.pause_for_login("no_login")
            except Exception:
                pass
    if before.get("login_password") != after.get("login_password"):
        auth.rotate_token_secret()
    if cred_changed:
        out["credentials_changed"] = True
        out["token"] = auth.current_token()
        out["user"] = str(after.get("login_user") or "admin")
    h._json(out)


# ==================== 抖音 Cookie ====================
def api_cookie_get(h, params):
    ck = str(db.get_raw_config().get("douyin_cookie") or "")
    h._json({"ok": True, "has_cookie": bool(ck), "length": len(ck)})


def api_cookie_save(h, data):
    previous = str(db.get_raw_config().get("douyin_cookie") or "").strip()
    ck = data.get("cookie")
    ck = "" if ck is None else str(ck).strip()
    if len(ck) > dy_webclient.MAX_COOKIE_LEN:
        h._error("Cookie 过长（上限 %d 字符）" % dy_webclient.MAX_COOKIE_LEN, 400, "cookie")
        return
    if "\r" in ck or "\n" in ck or "\x00" in ck:
        h._error("Cookie 不能包含换行符或空字符", 400, "cookie")
        return
    db.set_config_values({"douyin_cookie": ck})
    dy_webclient.clear_self_cache()
    dy_account.clear_account_cache()
    if AUTO is not None and hasattr(AUTO, "clear_fail_states"):
        try:
            AUTO.clear_fail_states()
        except Exception:
            pass
    if ck != previous and AUTO is not None:
        try:
            if ck and hasattr(AUTO, "resume_paused"):
                AUTO.resume_paused()
            elif not ck and hasattr(AUTO, "pause_for_login"):
                AUTO.pause_for_login("no_login")
        except Exception:
            _logger.exception("根据 Cookie 更新调整自动监控状态失败")
    _logger.info("抖音 Cookie 已%s", "更新" if ck else "清除")
    h._json({"ok": True, "has_cookie": bool(ck), "length": len(ck)})


def api_cookie_check(h, data):
    ck = str(db.get_raw_config().get("douyin_cookie") or "").strip()
    if not ck:
        h._json({"ok": True, "valid": False, "reason": "empty",
                 "message": "未设置 Cookie"})
        return
    try:
        res = dy_webclient.check_cookie(ck)
    except Exception as e:
        h._json({"ok": True, "valid": False, "reason": "error",
                 "message": "Cookie 检测失败：%s" % str(e)[:160]})
        return
    valid = bool(res.get("valid")) if isinstance(res, dict) else False
    reason = str((res or {}).get("reason") or ("ok" if valid else "expired"))
    if valid:
        reason = "ok"
    msg = str((res or {}).get("message") or ("Cookie 有效" if valid else "Cookie 无效或已过期"))
    try:
        if AUTO is not None:
            if valid:
                AUTO.resume_paused()
            elif reason in ("empty", "expired"):
                AUTO.pause_for_login(reason)
    except Exception:
        _logger.exception("根据 Cookie 校验结果更新自动监控暂停状态失败")
    h._json({"ok": True, "valid": valid, "reason": reason, "message": msg[:300]})


# ==================== 我的抖音（点赞/收藏） ====================
def api_self_info(h, params):
    force = str((params.get("refresh") or ["0"])[0]).lower() in ("1", "true", "yes")
    try:
        h._json(dy_webclient.self_info(force=force))
    except Exception as e:
        h._json({"ok": False, "logged_in": False, "profile": None,
                 "error": "获取抖音账号信息失败：%s" % str(e)[:160]})


def _api_self_list(h, params, kind):
    cursor = (params.get("cursor") or ["0"])[0]
    count = (params.get("count") or ["18"])[0]
    try:
        res = dy_webclient.self_list(kind, cursor=cursor, count=count)
    except Exception as e:
        h._json({"ok": False, "error": str(e)[:260]})
        return
    h._json({"ok": True, **res})


def api_self_likes(h, params):
    _api_self_list(h, params, "likes")


def api_self_favorites(h, params):
    collects_id = str((params.get("collects_id") or params.get("folder_id") or [""])[0] or "").strip()
    if not collects_id:
        _api_self_list(h, params, "favorites")
        return
    cursor = (params.get("cursor") or ["0"])[0]
    count = (params.get("count") or ["18"])[0]
    try:
        res = dy_webclient.self_folder_items(collects_id, cursor=cursor, count=count)
    except Exception as e:
        h._json({"ok": False, "error": str(e)[:260]})
        return
    h._json({"ok": True, **res})


def api_self_favorite_folders(h, params):
    try:
        res = dy_webclient.self_folders()
    except Exception as e:
        h._json({"ok": False, "error": str(e)[:260]})
        return
    h._json({"ok": True, **res})


def _api_self_remove(h, data, kind):
    data = data or {}
    aid = str(data.get("aweme_id") or "").strip()
    if not re.fullmatch(r"\d{6,30}", aid):
        h._error("缺少或无效的作品 aweme_id", 400)
        return
    try:
        aweme_type = max(0, int(data.get("aweme_type") or 0))
    except Exception:
        aweme_type = 0
    label = "点赞" if kind == "likes" else "收藏"
    try:
        if kind == "likes":
            dy_webclient.remove_like(aid, aweme_type=aweme_type)
        else:
            dy_webclient.remove_favorite(aid, aweme_type=aweme_type)
    except RuntimeError as e:
        h._error(str(e)[:300], 400)
        return
    except Exception as e:
        _logger.exception("取消我的%s失败：%s", label, str(e)[:120])
        h._error("取消%s失败" % label, 502)
        return
    h._json({"ok": True, "kind": kind, "aweme_id": aid})


def api_self_likes_remove(h, data):
    _api_self_remove(h, data, "likes")


def api_self_favorites_remove(h, data):
    _api_self_remove(h, data, "favorites")


# ==================== 用户主页 ====================
def api_user_resolve(h, data):
    text = str(data.get("text") or data.get("url") or "").strip()
    if not text:
        h._error("请输入用户主页链接或 sec_uid", 400)
        return
    try:
        _proxy = str(db.get_config().get("proxy") or "").strip()
    except Exception:
        _proxy = ""
    sec = dy_user.parse_user_input(text, proxy=_proxy)
    if not sec:
        h._error("无法识别用户主页链接", 400)
        return
    try:
        user = dy_webclient.fetch_user_profile(sec)
    except RuntimeError as e:
        h._error(str(e)[:300], 502)
        return
    except Exception as e:
        _logger.exception("解析用户主页失败：%s", str(e)[:120])
        h._error("获取用户信息失败", 502)
        return
    h._json({"ok": True, "user": user})


def api_user_posts(h, params):
    sec = str((params.get("sec_uid") or [""])[0] or "").strip()
    if not sec:
        h._error("缺少 sec_uid", 400)
        return
    page_raw = str((params.get("page") or [""])[0] or "").strip()
    if page_raw:
        count = (params.get("count") or ["12"])[0]
        try:
            res = dy_webclient.fetch_user_posts_page(sec, page=page_raw, count=count)
        except RuntimeError as e:
            h._error(str(e)[:300], 502)
            return
        except Exception as e:
            _logger.exception("获取用户作品分页失败：%s", str(e)[:120])
            h._error("获取用户作品列表失败", 502)
            return
        h._json({"ok": True, **res})
        return
    cursor = (params.get("cursor") or ["0"])[0]
    count = (params.get("count") or ["18"])[0]
    try:
        res = dy_webclient.fetch_user_posts(sec, cursor=cursor, count=count)
    except RuntimeError as e:
        h._error(str(e)[:300], 502)
        return
    except Exception as e:
        _logger.exception("获取用户作品失败：%s", str(e)[:120])
        h._error("获取用户作品列表失败", 502)
        return
    items = res.get("items") or []
    h._json({"ok": True, "items": items,
             "cursor": res.get("cursor") or 0,
             "has_more": bool(res.get("has_more")),
             "user": res.get("user")})


# ==================== 自动监控 ====================
def api_auto_status(h, params):
    if AUTO is None:
        h._error("自动监控未初始化", 503)
        return
    out = AUTO.status()
    out["ok"] = True
    h._json(out)


def api_auto_config(h, data):
    if AUTO is None:
        h._error("自动监控未初始化", 503)
        return
    payload = dict(data or {})
    users_list = payload.pop("users", None)
    if users_list is not None:
        # 前端统一「点保存才生效」：一次事务同时保存配置与完整监控用户列表
        ok, res = AUTO.save_form_state(payload, users_list)
        if not ok:
            h._error(str(res), 400)
            return
        h._json({"ok": True, "config": res["config"], "users": res["users"]})
        return
    ok, res = AUTO.update_config(payload)
    if not ok:
        h._error(str(res), 400)
        return
    h._json({"ok": True, "config": res})


def api_auto_users(h, data):
    if AUTO is None:
        h._error("自动监控未初始化", 503)
        return
    action = str(data.get("action") or "").strip()
    sec = str(data.get("sec_uid") or "").strip()
    try:
        if action == "add":
            users = AUTO.add_user(sec, nickname=data.get("nickname") or "",
                                  avatar=data.get("avatar") or "")
        elif action == "remove":
            users = AUTO.remove_user(sec)
        elif action == "toggle":
            enabled = data.get("enabled")
            if enabled is None:
                enabled_val = None
            elif isinstance(enabled, bool):
                enabled_val = enabled
            elif isinstance(enabled, str):
                low = enabled.strip().lower()
                if low in ("1", "true", "yes", "on"):
                    enabled_val = True
                elif low in ("0", "false", "no", "off"):
                    enabled_val = False
                else:
                    h._error("enabled 格式不正确", 400)
                    return
            else:
                h._error("enabled 必须为布尔值", 400)
                return
            users = AUTO.toggle_user(sec, enabled=enabled_val)
        elif action == "live_record":
            enabled = data.get("enabled")
            if enabled is None:
                enabled_val = None
            else:
                enabled_val = bool(enabled) if not isinstance(enabled, str) else (
                    enabled.strip().lower() in ("1", "true", "yes", "on"))
            users = AUTO.toggle_live_record(sec, enabled=enabled_val)
        elif action == "unblock":
            if not sec:
                h._error("缺少 sec_uid", 400)
                return
            users = AUTO.clear_blocked(sec)
        else:
            h._error("未知操作", 400)
            return
    except ValueError as e:
        h._error(str(e), 400)
        return
    except RuntimeError as e:
        h._error(str(e), 500)
        return
    if action == "live_record":
        if enabled_val is False:
            try:
                if LIVE is not None:
                    LIVE.stop_by_auto_uid(sec)
            except Exception as e:
                _logger.exception("关闭录播开关后停止会话失败：%s", str(e)[:120])
        else:
            try:
                if db.get_config().get("live_record_enabled"):
                    threading.Thread(target=_poll_live_auto, daemon=True).start()
            except Exception:
                pass
    h._json({"ok": True, "users": users})


def api_auto_check(h, data):
    if AUTO is None:
        h._error("自动监控未初始化", 503)
        return
    started = AUTO.check_now()
    h._json({"ok": True, "started": bool(started),
             "message": "" if started else "监控任务正在运行中"})


def api_auto_log_clear(h, data):
    if AUTO is None:
        h._error("自动监控未初始化", 503)
        return
    try:
        AUTO.clear_log()
    except Exception as e:
        h._error("清空日志失败：%s" % str(e)[:120], 500)
        return
    h._json({"ok": True})


def _make_auto_on_done(sec, aid):
    def _on_done(task_id, status, message=""):
        try:
            if AUTO is not None:
                AUTO.on_task_done(sec, aid, status == "done", status, message or "")
        except Exception:
            pass
    return _on_done


def _kick_sync_for_task(task):
    """下载成功后立即唤醒网盘同步，避免等完整稳定期/轮询。"""
    if not isinstance(task, dict) or task.get("status") != "done" or task.get("target") == "local":
        return
    files = task.get("files") or []
    if files and SYNC is not None:
        try:
            SYNC.kick(files)
        except Exception:
            pass


def _auto_submit_entry(url, entry):
    """自动监控提交器：带完整作品数据入队，回调交回 AutoMonitor 处理重试/冷却。"""
    if MANAGER is None:
        raise RuntimeError("下载管理器未初始化")
    entry = dict(entry or {})
    sec = str(entry.get("monitor_sec_uid") or entry.get("sec_uid") or "")
    aid = str(entry.get("aweme_id") or "")
    if not sec or not aid:
        raise RuntimeError("自动监控任务缺少用户或作品标识")
    task, status = MANAGER.submit_checked(
        url, entry, source="auto", on_done=_make_auto_on_done(sec, aid),
        aweme_id=aid, monitor_sec_uid=sec)
    if status in ("downloaded", "active"):
        return {"skipped": status}
    return task


# ==================== 百度网盘同步 ====================
def _need_sync(h):
    if SYNC is None:
        h._error("网盘同步未初始化", 503)
        return False
    return True


def api_sync_status(h, params):
    if not _need_sync(h):
        return
    h._json(SYNC.status())


def api_sync_log(h, params):
    if not _need_sync(h):
        return
    after = (params.get("after") or ["0"])[0]
    try:
        after = int(after)
    except Exception:
        after = 0
    h._json(SYNC.log_after(after))


def api_sync_log_export(h, params):
    if not _need_sync(h):
        return
    h._json({"ok": True, "text": SYNC.export_logs()})


def api_sync_auth_url(h, params):
    if not _need_sync(h):
        return
    try:
        url = SYNC.auth_url()
    except Exception as e:
        _logger.warning("生成百度授权链接失败：%s", str(e)[:200])
        h._json({"ok": False, "error": str(e)[:300] or "无法生成授权链接"})
        return
    h._json({"ok": True, "url": url, "token_file": SYNC.token_file(),
             "authorized": SYNC.authorized()})


def api_sync_config(h, data):
    if not _need_sync(h):
        return
    try:
        h._json(SYNC.update_config(data))
    except Exception as e:
        h._error("保存同步配置失败：%s" % str(e)[:160], 400)


def api_sync_scan(h, data):
    if not _need_sync(h):
        return
    h._json(SYNC.scan_now())


def api_sync_backup_now(h, data):
    if not _need_sync(h):
        return
    try:
        h._json(SYNC.backup_meta_now())
    except Exception as e:
        _logger.exception("设置备份失败：%s", str(e)[:120])
        h._json({"ok": False, "error": "备份失败，详情见服务端日志"}, 500)


def api_sync_restore_backup(h, data):
    """从百度网盘下载最新备份并应用；恢复前自动做本地数据库快照。"""
    if not _need_sync(h):
        return
    try:
        res = SYNC.download_meta_backup()
        if not res.get("ok"):
            h._error(res.get("error") or "下载网盘备份失败", 400)
            return
        payload = res.get("payload") or {}
        snap = _create_restore_snapshot()
        before = db.get_raw_config()
        out = apply_backup_atomic(payload, {
            "apply_config": True,
            "apply_auto": True,
            "apply_sync": True,
            "apply_authors": True,
            "apply_credentials": False,
            "apply_history": True,
        }, snapshot_path=snap)
        after = db.get_raw_config()
        if not after.get("live_record_enabled"):
            try:
                LIVE.stop_all_sessions()
            except Exception:
                pass
        elif before.get("live_record_enabled") != after.get("live_record_enabled"):
            try:
                threading.Thread(target=_poll_live_auto, daemon=True).start()
            except Exception:
                pass
        if before.get("douyin_cookie") != after.get("douyin_cookie"):
            dy_webclient.clear_self_cache()
            dy_account.clear_account_cache()
            if AUTO is not None and hasattr(AUTO, "clear_fail_states"):
                try:
                    AUTO.clear_fail_states()
                except Exception:
                    pass
            if AUTO is not None:
                try:
                    if after.get("douyin_cookie") and hasattr(AUTO, "resume_paused"):
                        AUTO.resume_paused()
                    elif not after.get("douyin_cookie") and hasattr(AUTO, "pause_for_login"):
                        AUTO.pause_for_login("no_login")
                except Exception:
                    pass
        if before.get("login_password") != after.get("login_password"):
            auth.rotate_token_secret()
        out.update({
            "ok": True,
            "source": "baidu",
            "remote_file": res.get("remote_file") or "",
            "size": res.get("size") or 0,
            "exported_at": payload.get("exported_at") or "",
            "snapshot": snap or "",
            "token": auth.current_token(),
            "user": str(after.get("login_user") or "admin"),
        })
        try:
            SYNC._log("info", "已从网盘恢复设置/记录备份（导出时间：%s）"
                      % (payload.get("exported_at") or "未知"))
        except Exception:
            pass
        h._json(out)
    except ValueError as e:
        h._error(str(e)[:200], 400)
    except Exception as e:
        _logger.exception("从网盘恢复备份失败：%s", str(e)[:120])
        h._json({"ok": False, "error": str(e)[:300] or "恢复备份失败，详情见服务端日志"}, 500)


def api_sync_auth_code(h, data):
    if not _need_sync(h):
        return
    try:
        h._json(SYNC.authorize(str(data.get("code") or "")))
    except Exception as e:
        h._json({"ok": False, "error": str(e)[:200] or "授权失败"})


def api_sync_reset_failed(h, data):
    if not _need_sync(h):
        return
    h._json(SYNC.reset_failed())


def api_sync_reset_auth(h, data):
    if not _need_sync(h):
        return
    try:
        h._json(SYNC.reset_auth())
    except Exception as e:
        h._error("清除授权失败：%s" % str(e)[:160], 500)


# ==================== 直播录制 ====================
_LIVE_AUTO_STOP = threading.Event()
_LIVE_AUTO_INTERVAL = 90


def _live_profile_force(sec_uid):
    """直播自动检测专用：绕过资料 10 分钟缓存，获取实时 live_status/room_id。"""
    return dy_webclient.fetch_user_profile(sec_uid, force=True)


def _poll_live_auto(users=None):
    if LIVE is None:
        return 0
    cfg = db.get_config()
    if not cfg.get("live_record_enabled"):
        return 0
    if users is None:
        try:
            users = AUTO.export_state().get("auto_users") or [] if AUTO is not None else []
        except Exception:
            users = []
    try:
        return int(LIVE.poll_live_states(
            users, profile_fn=_live_profile_force, cfg=cfg) or 0)
    except Exception as e:
        _logger.warning("直播自动检测失败：%s", str(e)[:160])
        return 0


def _live_auto_loop():
    while not _LIVE_AUTO_STOP.is_set():
        try:
            if db.get_config().get("live_record_enabled"):
                _poll_live_auto()
        except Exception as e:
            try:
                _logger.warning("直播自动检测调度异常：%s", str(e)[:160])
            except Exception:
                pass
        _LIVE_AUTO_STOP.wait(_LIVE_AUTO_INTERVAL)


def api_live_status(h, params):
    if LIVE is None:
        h._error("直播录制未初始化", 503)
        return
    out = LIVE.status()
    try:
        out["config"] = normalize_live_config(db.get_config())
    except Exception:
        pass
    h._json({"ok": True, **out})


def api_live_log(h, params):
    if LIVE is None:
        h._error("直播录制未初始化", 503)
        return
    after = (params.get("after") or ["0"])[0]
    try:
        after = int(after)
    except Exception:
        after = 0
    h._json({"ok": True, **LIVE.get_logs(after)})


def api_live_start(h, data):
    if LIVE is None:
        h._error("直播录制未初始化", 503)
        return
    url = str(data.get("url") or "").strip()
    if not url:
        h._error("请输入直播间链接", 400)
        return
    try:
        session = LIVE.start(url)
    except ValueError as e:
        h._error(str(e)[:200], 400)
        return
    except RuntimeError as e:
        h._error(str(e)[:300], 409)
        return
    except Exception as e:
        _logger.exception("开始直播录制失败：%s", str(e)[:120])
        h._error("开始直播录制失败", 500)
        return
    h._json({"ok": True, "session": session})


def api_live_stop(h, data):
    if LIVE is None:
        h._error("直播录制未初始化", 503)
        return
    sid = str(data.get("id") or data.get("session_id") or "").strip()
    if not sid:
        h._error("缺少会话 id", 400)
        return
    ok = LIVE.stop(sid)
    if not ok:
        h._error("会话不存在或已结束", 404)
        return
    h._json({"ok": True})


def api_live_config(h, data):
    if LIVE is None:
        h._error("直播录制未初始化", 503)
        return
    data = data if isinstance(data, dict) else {}
    patch = {k: v for k, v in data.items() if k in DEFAULT_LIVE_CONFIG}
    if not patch:
        h._error("没有可保存的直播设置项", 400)
        return
    raw = db.get_config()
    merged = {k: raw.get(k, DEFAULT_LIVE_CONFIG.get(k)) for k in DEFAULT_LIVE_CONFIG}
    merged.update(patch)
    norm = normalize_live_config(merged)
    db.set_config_values({k: norm[k] for k in DEFAULT_LIVE_CONFIG})
    stopped = 0
    if not norm.get("live_record_enabled"):
        try:
            stopped = LIVE.stop_all_sessions()
        except Exception:
            stopped = 0
    elif LIVE is not None:
        try:
            threading.Thread(target=_poll_live_auto, daemon=True).start()
        except Exception:
            pass
    out = {"ok": True, "config": norm}
    if stopped:
        out["stopped"] = stopped
    h._json(out)


def _avatar_cache_dir():
    return os.path.join(db.DATA_DIR, ".cache", "avatars")


def _avatar_cache_key(url, width):
    return hashlib.sha256(("avatar|%d|%s" % (int(width), str(url))).encode("utf-8")).hexdigest()


def _avatar_cache_path(key):
    return os.path.join(_avatar_cache_dir(), key[:2], key + ".webp")


def _avatar_cache_get(key):
    p = _avatar_cache_path(key)
    try:
        if not os.path.isfile(p):
            return None
        st = os.stat(p)
        if time.time() - st.st_mtime > _AVATAR_CACHE_TTL:
            os.remove(p)
            if _AVATAR_CACHE_BYTES is not None:
                with _AVATAR_CACHE_LOCK:
                    _AVATAR_CACHE_BYTES = max(0, _AVATAR_CACHE_BYTES - st.st_size)
            return None
        os.utime(p, None)
        with open(p, "rb") as f:
            return f.read()
    except OSError:
        return None


def _avatar_cache_put(key, data):
    global _AVATAR_CACHE_BYTES
    p = _avatar_cache_path(key)
    with _AVATAR_CACHE_LOCK:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            try:
                old_size = os.path.getsize(p)
            except OSError:
                old_size = 0
            tmp = p + ".%d.tmp" % threading.get_ident()
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
            if _AVATAR_CACHE_BYTES is None:
                n = 0
                for dp, _dn, fns in os.walk(_avatar_cache_dir()):
                    for fn in fns:
                        try:
                            n += os.path.getsize(os.path.join(dp, fn))
                        except OSError:
                            pass
                _AVATAR_CACHE_BYTES = n
            else:
                _AVATAR_CACHE_BYTES = max(0, _AVATAR_CACHE_BYTES + len(data) - old_size)
            if _AVATAR_CACHE_BYTES > _AVATAR_CACHE_MAX_BYTES:
                files = []
                for dp, _dn, fns in os.walk(_avatar_cache_dir()):
                    for fn in fns:
                        if not fn.endswith(".webp"):
                            continue
                        fp = os.path.join(dp, fn)
                        try:
                            st = os.stat(fp)
                            files.append((st.st_mtime, st.st_size, fp))
                        except OSError:
                            pass
                files.sort(key=lambda x: x[0])
                target = int(_AVATAR_CACHE_MAX_BYTES * 0.8)
                for _mt, sz, fp in files:
                    if _AVATAR_CACHE_BYTES <= target:
                        break
                    try:
                        os.remove(fp)
                        _AVATAR_CACHE_BYTES -= sz
                    except OSError:
                        pass
        except OSError:
            pass


def _avatar_convert(data, ct, width):
    """头像转 WebP 缩放；GIF/动图或转换失败返回原图且不缓存。"""
    if ct in ("image/gif", "image/svg+xml"):
        return data, ct, False
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(data))
        if getattr(im, "is_animated", False):
            return data, ct, False
        im = ImageOps.exif_transpose(im)
        if im.width > width:
            nh = max(1, int(round(im.height * width / float(im.width))))
            im = im.resize((width, nh), Image.Resampling.LANCZOS)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
        out = io.BytesIO()
        im.save(out, format="WEBP", quality=80, method=4)
        res = out.getvalue()
        if not res:
            raise ValueError("empty webp")
        return res, "image/webp", True
    except Exception:
        return data, ct or "application/octet-stream", False


def api_thumbnail(h, params):
    """受限缩略图代理：域名白名单 + 图片校验 + 8MB 上限 + 并发 1。

    仅 `avatar=1` 的头像类请求使用服务端小缓存（30MB LRU / 7 天 / WebP）；
    封面、多图、预览等非头像请求不落服务端缓存。
    """
    url = str((params.get("url") or [""])[0] or "").strip()
    if not url or not _media_allowed(url):
        h._error("不支持的缩略图地址", 400)
        return
    avatar = str((params.get("avatar") or [""])[0] or "").strip().lower() in ("1", "true", "yes")
    try:
        w = int((params.get("w") or ["160"])[0])
    except Exception:
        w = 160
    w = max(32, min(2048, w))
    avatar_key = _avatar_cache_key(url, w) if avatar else ""
    if avatar:
        cached = _avatar_cache_get(avatar_key)
        if cached is not None:
            h._send_bytes(cached, 200, "image/webp",
                          {"Cache-Control": "private, max-age=86400"})
            return
    if not _THUMB_SEM.acquire(timeout=6.0):
        h._error("缩略图代理繁忙，请稍后重试", 503)
        return
    try:
        if avatar:
            cached = _avatar_cache_get(avatar_key)
            if cached is not None:
                h._send_bytes(cached, 200, "image/webp",
                              {"Cache-Control": "private, max-age=86400"})
                return
        body, ct, last_err = _fetch_thumbnail_body(url)
        if body is None:
            h._error(last_err or "缩略图获取失败", 502)
            return
        if avatar:
            out, out_ct, cacheable = _avatar_convert(body, ct, w)
            if cacheable:
                _avatar_cache_put(avatar_key, out)
                h._send_bytes(out, 200, out_ct,
                              {"Cache-Control": "private, max-age=86400"})
            else:
                h._send_bytes(out, 200, out_ct,
                              {"Cache-Control": "private, max-age=300"})
            return
        h._send_bytes(body, 200, ct, {"Cache-Control": "private, max-age=86400"})
    finally:
        _THUMB_SEM.release()


def _fetch_thumbnail_body(url):
    # 不同 CDN 节点对 TLS 指纹的敏感度不同：部分封面节点用浏览器指纹会连接超时，
    # 而普通客户端指纹能很快返回。先普通请求，失败再退回 chrome 指纹。
    body, ct, last_err = None, "", ""
    for imp in (None, "chrome"):
        ses_kwargs = {"verify": True, "headers": {"User-Agent": DY_UA}}
        if imp:
            ses_kwargs["impersonate"] = imp
        session = cffi_requests.Session(**ses_kwargs)
        resp = None
        try:
            resp = session.get(url, timeout=8, headers={"Referer": "https://www.douyin.com/"})
            status = int(resp.status_code or 0)
            if status != 200:
                last_err = "缩略图获取失败（HTTP %s）" % status
                continue
            ct_try = str(resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            body_try = resp.content or b""
            if not ct_try.startswith("image/"):
                last_err = "缩略图返回非图片内容"
                continue
            if not body_try or len(body_try) > 8 * 1024 * 1024:
                last_err = "缩略图过大或为空"
                continue
            body, ct = body_try, ct_try
            break
        except Exception as e:
            last_err = "缩略图获取失败：%s" % str(e)[:80]
        finally:
            if resp is not None:
                try: resp.close()
                except Exception: pass
            try: session.close()
            except Exception: pass
    return body, ct, last_err


_ROUTES_GET.update({
    "/api/health": api_health,
    "/api/local_dl": api_local_dl,
    "/api/me": api_me,
    "/api/config": api_config_get,
    "/api/status": api_status,
    "/api/history": api_history_list,
    "/api/history/keys": api_history_keys,
    "/api/thumbnail": api_thumbnail,
    "/api/cookie": api_cookie_get,
    "/api/self/info": api_self_info,
    "/api/self/likes": api_self_likes,
    "/api/self/favorites": api_self_favorites,
    "/api/self/favorite-folders": api_self_favorite_folders,
    "/api/user/posts": api_user_posts,
    "/api/auto/status": api_auto_status,
    "/api/sync/status": api_sync_status,
    "/api/sync/log": api_sync_log,
    "/api/sync/log/export": api_sync_log_export,
    "/api/sync/auth_url": api_sync_auth_url,
    "/api/live/status": api_live_status,
    "/api/live/log": api_live_log,
})
_ROUTES_POST.update({
    "/api/login": api_login,
    "/api/logout": api_logout,
    "/api/change_password": api_change_password,
    "/api/resolve": api_resolve,
    "/api/video/resolve": api_video_resolve,
    "/api/download": api_download,
    "/api/local_dl/prepare": api_local_dl_prepare,
    "/api/cancel": api_cancel,
    "/api/retry": api_retry,
    "/api/tasks/clear": api_tasks_clear,
    "/api/tasks/remove": api_tasks_remove,
    "/api/config": api_config_save,
    "/api/history/remove": api_history_remove,
    "/api/history/clear": api_history_clear,
    "/api/backup/export": api_backup_export,
    "/api/backup/import": api_backup_import,
    "/api/cookie": api_cookie_save,
    "/api/cookie/check": api_cookie_check,
    "/api/self/likes/remove": api_self_likes_remove,
    "/api/self/favorites/remove": api_self_favorites_remove,
    "/api/user/resolve": api_user_resolve,
    "/api/auto/config": api_auto_config,
    "/api/auto/users": api_auto_users,
    "/api/auto/check": api_auto_check,
    "/api/auto/log/clear": api_auto_log_clear,
    "/api/sync/config": api_sync_config,
    "/api/sync/scan": api_sync_scan,
    "/api/sync/backup_now": api_sync_backup_now,
    "/api/sync/restore_backup": api_sync_restore_backup,
    "/api/sync/auth_code": api_sync_auth_code,
    "/api/sync/reset_failed": api_sync_reset_failed,
    "/api/sync/reset_auth": api_sync_reset_auth,
    "/api/live/start": api_live_start,
    "/api/live/stop": api_live_stop,
    "/api/live/config": api_live_config,
})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    global AUTH_ENABLED, MANAGER, AUTO, LIVE, SYNC
    _setup_logging()
    db.init_db()
    auth.ensure_default_user(log_fn)
    cfg = db.get_config()
    host = (os.environ.get("DY_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port, src = _resolve_port(cfg)
    mode = _auth_mode()
    if mode == "off":
        AUTH_ENABLED = False
    elif mode == "on":
        AUTH_ENABLED = True
    else:
        AUTH_ENABLED = not _is_loopback(host)
    MANAGER = DownloadManager(log_fn)
    MANAGER.local_cleaner = LOCAL_RELAY.cleanup_task
    try:
        LOCAL_RELAY.cleanup_startup()
        LOCAL_RELAY.start_gc()
    except Exception as _e:
        _logger.warning("本地暂存清理初始化失败：%s", str(_e)[:160])
    AUTO = AutoMonitor(log_fn=log_fn,
                       submit_fn=lambda url: MANAGER.submit(url, None, source="auto"),
                       submit_entry_fn=_auto_submit_entry)
    LIVE = LiveManager(log_fn=log_fn,
                       download_root_getter=lambda: get_download_base(db.get_config()),
                       account_name_getter=lambda: dy_account.get_account_name(db.get_config()),
                       config_getter=db.get_config)
    SYNC = CloudSync(BASE_DIR, lambda: [get_download_base(db.get_config())], db,
                     backup_builder=build_backup,
                     account_name_getter=lambda: dy_account.get_account_name(db.get_config()))
    MANAGER.finished_hook = _kick_sync_for_task
    try:
        server = _Server((host, port), Handler)
    except OSError as e:
        _logger.error("无法监听 %s:%s：%s", host, port, e)
        raise SystemExit(1)
    restored = MANAGER.restore_pending(on_done_factory=_make_auto_on_done)
    try:
        AUTO.start()
    except Exception as e:
        _logger.warning("自动监控启动失败：%s", str(e)[:160])
    try:
        threading.Thread(target=_live_auto_loop, name="dy-live-auto", daemon=True).start()
    except Exception as e:
        _logger.warning("直播自动检测启动失败：%s", str(e)[:160])
    try:
        SYNC.start()
    except Exception as e:
        _logger.warning("网盘同步启动失败：%s", str(e)[:160])
    _logger.info("Douyin-Downloader %s 已启动：http://%s:%s (数据=%s, 下载=%s, 鉴权=%s, 端口来源=%s)",
                 __version__, host, server.server_address[1], DATA_DIR,
                 get_download_base(cfg), "on" if AUTH_ENABLED else "off", src)
    if restored:
        _logger.info("已恢复 %d 个中断任务", restored)
    if AUTH_ENABLED and not os.environ.get("DY_PASSWORD"):
        _logger.warning("当前启用了登录鉴权但未设置 DY_PASSWORD，默认账号可能为 admin/admin；请尽快设置环境变量 DY_PASSWORD 后重启")

    def _graceful(signum=None, frame=None):
        _logger.info("收到停止信号，正在关闭…")
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _graceful)
        signal.signal(signal.SIGINT, _graceful)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _graceful()
    finally:
        try:
            LOCAL_RELAY.stop_gc()
        except Exception:
            pass
        for _m in (AUTO, SYNC):
            try:
                _m.stop()
            except Exception:
                pass
        try:
            LIVE.shutdown()
        except Exception:
            pass
        server.server_close()


if __name__ == "__main__":
    main()
