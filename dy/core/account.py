# -*- coding: utf-8 -*-
"""当前抖音账号昵称目录（下载/直播/网盘同步的账号层）。"""
from __future__ import annotations

import os
import time

from . import db, util

_CACHE = {"name": "", "ts": 0.0}
_TTL = 300.0


def clear_account_cache():
    _CACHE["name"] = ""
    _CACHE["ts"] = 0.0


def get_account_name(cfg=None, force=False):
    """当前抖音账号昵称（清洗为单个目录名）；取不到时回退 DYD 登录用户名。"""
    now = time.time()
    if not force and _CACHE["name"] and (now - float(_CACHE["ts"] or 0)) < _TTL:
        return _CACHE["name"]
    name = ""
    try:
        from ..douyin import webclient
        info = webclient.self_info(force=force)
        if isinstance(info, dict) and info.get("logged_in"):
            prof = info.get("profile") or {}
            name = str(prof.get("nickname") or "").strip()
    except Exception:
        name = ""
    if not name:
        try:
            raw = db.get_raw_config()
            name = str(raw.get("login_user") or "").strip()
        except Exception:
            name = ""
    name = util.sanitize_filename(name or "default").replace("/", "_").strip(" .")
    if not name:
        name = "default"
    # 账号层必须是单个路径段
    name = os.path.basename(name)[:80] or "default"
    _CACHE["name"] = name
    _CACHE["ts"] = now
    return name
