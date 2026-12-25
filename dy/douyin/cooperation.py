# -*- coding: utf-8 -*-
"""解析抖音共创信息：保留主作者 author，另存 co_creators / is_cooperation。"""
from __future__ import annotations

import json


def parse_cooperation(raw):
    if not isinstance(raw, dict):
        raw = {}
    ci = raw.get("cooperation_info")
    if not isinstance(ci, dict):
        ci = {}
    extra = ci.get("extra")
    info = {}
    if isinstance(extra, str):
        try:
            info = json.loads(extra) if extra.strip() else {}
        except Exception:
            info = {}
    elif isinstance(extra, dict):
        info = extra
    if not isinstance(info, dict):
        info = {}
    creators = []
    seen = set()
    for x in ci.get("co_creators") or []:
        if not isinstance(x, dict):
            continue
        uid = str(x.get("uid") or "").strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        creators.append({
            "uid": uid,
            "sec_uid": str(x.get("sec_uid") or "").strip(),
            "nickname": str(x.get("nickname") or "").strip(),
            "role_id": x.get("role_id"),
            "role_title": str(x.get("role_title") or "").strip(),
            "index": x.get("index"),
            "invite_status": x.get("invite_status"),
        })
    try:
        flag = int(info.get("is_cooperation") or 0)
    except Exception:
        flag = 0
    return {
        "is_cooperation": bool(flag or creators),
        "co_creators": creators,
        "co_creator_nums": ci.get("co_creator_nums") or len(creators),
        "cooperation_tag": str(ci.get("tag") or ""),
    }
