# -*- coding: utf-8 -*-
"""单用户口令哈希与访问令牌（PBKDF2 + HMAC）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time

from . import db

_ITER = 200_000


def hash_password(password, salt=None):
    salt_b = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt_b, _ITER)
    return "pbkdf2_sha256$%d$%s$%s" % (
        _ITER, base64.b64encode(salt_b).decode("ascii"),
        base64.b64encode(dk).decode("ascii"))


def verify_password(password, stored):
    try:
        alg, it, salt_b64, hash_b64 = str(stored or "").split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        salt_b = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt_b, int(it))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def derive_token(password_hash):
    key = str(password_hash or "").encode("utf-8")
    return hmac.new(key, b"dydl-token-v1", hashlib.sha256).hexdigest()


def ensure_default_user(log_fn=None):
    raw = db.get_raw_config()
    changed = {}
    if not raw.get("login_user"):
        changed["login_user"] = os.environ.get("DY_USER") or "admin"
    if not raw.get("login_password"):
        env_pw = os.environ.get("DY_PASSWORD")
        pwd = env_pw or "admin"
        changed["login_password"] = hash_password(pwd)
        if log_fn:
            if env_pw:
                log_fn("info", "已按 DY_PASSWORD 初始化登录账号")
            else:
                log_fn("warn", "未设置 DY_PASSWORD，已初始化默认账号 admin/admin，请尽快设置环境变量后重置数据库")
    if changed:
        db.set_config_values(changed)
    raw = db.get_raw_config()
    return raw.get("login_user") or "admin", raw.get("login_password") or ""


_TOKEN_LOCK = threading.Lock()


def _token_secret():
    raw = db.get_raw_config()
    sec = str(raw.get("token_secret") or "")
    if sec:
        return sec
    with _TOKEN_LOCK:
        raw = db.get_raw_config()
        sec = str(raw.get("token_secret") or "")
        if not sec:
            sec = secrets.token_hex(32)
            db.set_config_values({"token_secret": sec})
        return sec


def rotate_token_secret():
    with _TOKEN_LOCK:
        sec = secrets.token_hex(32)
        db.set_config_values({"token_secret": sec})
        return derive_token(sec)


def current_token():
    return derive_token(_token_secret())


def verify_token(token):
    expected = current_token()
    if not expected or not token:
        return False
    try:
        return hmac.compare_digest(str(token), expected)
    except Exception:
        return False
