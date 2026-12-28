# -*- coding: utf-8 -*-
"""抖音用户输入解析与用户信息规范化。"""
from __future__ import annotations

import re
import urllib.parse

from . import links

# sec_uid 形如 MS4wLjABAAAA...，由字母数字、- 和 _ 组成
_SEC_UID_RE = re.compile(r"(?<![A-Za-z0-9_-])(MS4wLjAB[A-Za-z0-9_-]{8,180})(?![A-Za-z0-9_-])")
_SEC_UID_VALUE_RE = re.compile(r"^MS4wLjAB[A-Za-z0-9_-]{8,180}$")
_USER_PATH_RE = re.compile(r"^/(?:share/)?user/([A-Za-z0-9_-]{8,200})/?$")
_MAX_INPUT_LEN = 4000


def _valid_sec_uid(value):
    s = str(value or "").strip()
    return s if _SEC_UID_VALUE_RE.match(s) else ""


def _sec_uid_from_url(url, proxy=""):
    """从单个抖音 URL 提取用户 sec_uid；不是用户链接返回 None。"""
    try:
        p = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return None
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or not links._host_allowed(host):
        return None
    if host in links.SHORT_HOSTS:
        try:
            final = links.resolve_short(url, proxy=proxy)
        except Exception:
            return None
        if not final:
            return None
        try:
            fp = urllib.parse.urlparse(final)
        except Exception:
            return None
        if not links._host_allowed(fp.hostname or ""):
            return None
        m = _USER_PATH_RE.match(fp.path or "/")
        return _valid_sec_uid(m.group(1)) if m else None
    m = _USER_PATH_RE.match(p.path or "/")
    if not m:
        return None
    return _valid_sec_uid(m.group(1))


def parse_user_input(text, proxy=""):
    """从输入文本解析用户 sec_uid；作品链接/非抖音链接/无法识别返回 None。

    支持:
      - https://www.douyin.com/user/{sec_uid}
      - https://www.iesdouyin.com/share/user/{sec_uid}
      - 纯 sec_uid（MS4wLjAB...）
      - v.douyin.com 短链（跟随跳转并校验抖音域名/跳数，最终需落到 /user/{sec_uid}）
    作品链接（/video/{id}、/note/{id}、/share/video/{id} 等）返回 None，交给旧解析逻辑。
    """
    raw = str(text if text is not None else "").strip()
    if not raw or len(raw) > _MAX_INPUT_LEN:
        return None
    urls = links.extract_urls(raw)
    # 先尝试 URL 中的用户主页链接（最多处理 5 个短链）
    if urls:
        short_tried = 0
        for u in urls[:5]:
            try:
                host = (urllib.parse.urlparse(u).hostname or "").lower()
            except Exception:
                continue
            if host in links.SHORT_HOSTS:
                if short_tried >= 3:
                    continue
                short_tried += 1
            sec = _sec_uid_from_url(u, proxy=proxy)
            if sec:
                return sec
    # 再从剩余文本里找纯 sec_uid（排除已识别 URL 的文本，避免把作品链接里的片段误判）
    remaining = raw
    for u in urls:
        remaining = remaining.replace(u, " ")
    m = _SEC_UID_RE.search(remaining)
    if m:
        return _valid_sec_uid(m.group(1)) or None
    return None


def _first_url(obj):
    if isinstance(obj, dict):
        urls = obj.get("url_list") or []
        if isinstance(urls, list):
            for u in urls:
                if isinstance(u, str) and u.startswith(("http://", "https://")):
                    return u
        return ""
    if isinstance(obj, str) and obj.startswith(("http://", "https://")):
        return obj
    return ""


def _as_int(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except Exception:
            return 0
    text = str(value if value is not None else "").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except Exception:
        return 0


def normalize_user(raw, sec_uid=""):
    """把抖音 profile 的 user 对象（或 {user: ...} 包装）规范化为统一结构。"""
    if not isinstance(raw, dict):
        raw = {}
    u = raw.get("user") if isinstance(raw.get("user"), dict) else raw
    if not isinstance(u, dict):
        u = {}
    sec = str(u.get("sec_uid") or sec_uid or "").strip()
    avatar = (_first_url(u.get("avatar_larger"))
              or _first_url(u.get("avatar_medium"))
              or _first_url(u.get("avatar_thumb"))
              or _first_url(u.get("avatar_300x300"))
              or _first_url(u.get("avatar_168x168")))
    room_raw = u.get("room_id")
    if room_raw is None or room_raw == "":
        room_str = u.get("room_id_str")
        room_id = str(room_str) if room_str not in (None, "") else "0"
    else:
        room_id = str(room_raw)
    unique_id = str(u.get("unique_id") or "").strip()
    if not unique_id:
        short_id = str(u.get("short_id") or "").strip()
        if short_id and short_id != "0":
            unique_id = short_id
    return {
        "sec_uid": sec,
        "uid": str(u.get("uid") or ""),
        "unique_id": unique_id,
        "nickname": str(u.get("nickname") or "").strip(),
        "avatar": avatar,
        "signature": str(u.get("signature") or ""),
        "aweme_count": _as_int(u.get("aweme_count")),
        "following_count": _as_int(u.get("following_count")),
        "follower_count": _as_int(u.get("follower_count")),
        "total_favorited": _as_int(u.get("total_favorited")),
        "live_status": _as_int(u.get("live_status")),
        "room_id": room_id,
    }
