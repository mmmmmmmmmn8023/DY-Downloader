# -*- coding: utf-8 -*-
"""抖音作者/账号数据抓取客户端（纯 HTTP 签名，负责资料、作品列表、点赞/收藏与 Cookie 检测）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

from curl_cffi import requests as cffi_requests

from ..core import db, item_cache
from .cooperation import parse_cooperation
from .sign import (
    request_likes, request_bookmarks, request_profile_other, request_posts,
    request_digg, request_collect, request_collects, request_collect_videos,
)
from .sign.websign import UIFID_COOKIE_NAMES
from .parser import _clean_title, _media_allowed
from .user import normalize_user

MAX_COOKIE_LEN = 16384
SELF_CACHE_KEY = "douyin_self_profile"
SELF_CACHE_TTL = 6 * 3600
_SELF_LIST_CACHE = {}
_SELF_LIST_CACHE_TTL = 300
_SELF_FOLDERS_CACHE = {}
_AUTHOR_PROFILE_CACHE = {}
_AUTHOR_PROFILE_CACHE_TTL = 600
_AUTHOR_POSTS_CACHE = {}
_AUTHOR_POSTS_CACHE_TTL = 60
_USER_PAGE_CACHE = {}
_USER_PAGE_CACHE_TTL = 300
_USER_PAGE_MAX_ENTRIES = 32
_USER_PAGE_MAX_PAGE = 100
_USER_PAGE_LOCK = threading.RLock()
_SELF_PROFILE_URL = ("https://www.douyin.com/aweme/v1/web/user/profile/self/"
                     "?device_platform=webapp&aid=6383&channel=channel_pc_web")
_PROFILE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0")
_SEC_UID_RE = re.compile(r"^[A-Za-z0-9_-]{8,200}$")


def _short_error(value, limit=160):
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _validate_sec_uid(sec_uid):
    s = str(sec_uid if sec_uid is not None else "").strip()
    if not s:
        raise RuntimeError("用户 sec_uid 不能为空")
    if not _SEC_UID_RE.match(s):
        raise RuntimeError("无效的用户 sec_uid")
    return s


def _resolve_cookie(cookie):
    """cookie 为 None 时从 app_config 的 douyin_cookie 读取；显式传入则直接使用。"""
    if cookie is None:
        try:
            value = db.get_raw_config().get("douyin_cookie")
        except Exception:
            value = ""
        cookie = value if isinstance(value, str) else ""
    return str(cookie or "").strip()


def _cookie_tag(cookie):
    return hashlib.sha256(str(cookie or "").encode("utf-8")).hexdigest()[:16]


def _cookie_has_uifid(cookie):
    """WebSign 受保护接口必须有 UIFID，否则登录态看起来有效但请求必然失败。"""
    for part in str(cookie or "").split(";"):
        k, sep, v = part.partition("=")
        if sep and k.strip() in UIFID_COOKIE_NAMES and v.strip():
            return True
    return False


def _collect_total(value):
    """兼容 user_collect_count 的两种响应结构，返回收藏作品总数。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    if isinstance(value, dict):
        total = 0
        items = value.get("collect_count_list")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    total += max(0, _as_int(it.get("collect_count"), 0))
        return total
    return _as_int(value, 0)


def clear_self_cache():
    """Cookie 变化/清除时使缓存的抖音账号资料失效。"""
    _SELF_LIST_CACHE.clear()
    _SELF_FOLDERS_CACHE.clear()
    _AUTHOR_PROFILE_CACHE.clear()
    _AUTHOR_POSTS_CACHE.clear()
    _USER_PAGE_CACHE.clear()
    item_cache.clear()
    try:
        db.set_config_values({SELF_CACHE_KEY: None})
    except Exception:
        pass


def _save_self_profile(raw, cookie=""):
    raw = raw if isinstance(raw, dict) else {}
    u = normalize_user(raw)
    prof = {
        "nickname": u["nickname"],
        "avatar": u["avatar"],
        "sec_uid": u["sec_uid"],
        "uid": u["uid"],
        "unique_id": str(raw.get("unique_id") or ""),
        "signature": u["signature"],
        "aweme_count": u["aweme_count"],
        "following_count": u["following_count"],
        "follower_count": u["follower_count"],
        "total_favorited": u["total_favorited"],
        "favoriting_count": _as_int(raw.get("favoriting_count"), 0),
        "collect_count": _collect_total(raw.get("user_collect_count")),
        "watchlater_count": _as_int(raw.get("user_watchlater_count"), 0),
        "updated_at": int(time.time()),
    }
    cache = {"cookie_tag": _cookie_tag(cookie),
             "fetched_at": int(time.time()), "profile": prof}
    try:
        db.set_config_values({SELF_CACHE_KEY: cache})
    except Exception:
        pass
    return prof


def _read_self_cache(cookie, allow_stale=False):
    try:
        cache = db.get_raw_config().get(SELF_CACHE_KEY)
    except Exception:
        cache = None
    if not isinstance(cache, dict):
        return None
    if cache.get("cookie_tag") != _cookie_tag(cookie):
        return None
    prof = cache.get("profile")
    if not isinstance(prof, dict) or not prof.get("nickname"):
        return None
    if allow_stale:
        return prof
    try:
        fetched = int(cache.get("fetched_at") or 0)
    except Exception:
        fetched = 0
    if fetched and (time.time() - fetched) <= SELF_CACHE_TTL:
        return prof
    return None


def _fetch_self_profile_direct(ck):
    """纯 HTTP 读当前账号资料（该接口不要求 Argus 签名，通常 0.3~1 秒）。"""
    proxy, verify = _http_config()
    headers = {
        "User-Agent": _PROFILE_UA,
        "Cookie": ck,
        "Referer": "https://www.douyin.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    last_err = "请求异常"
    for attempt in range(2):
        try:
            kwargs = {
                "headers": headers,
                "impersonate": "edge",
                "timeout": 15,
                "verify": verify,
            }
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            r = cffi_requests.get(_SELF_PROFILE_URL, **kwargs)
        except Exception as e:
            last_err = "请求异常：%s" % _short_error(e, 120)
            if attempt == 0:
                time.sleep(0.3)
                continue
            return None, last_err, False
        if r.status_code != 200:
            last_err = "HTTP %d" % r.status_code
            if attempt == 0 and r.status_code in (403, 429, 444, 500, 502, 503, 504):
                time.sleep(0.3)
                continue
            return None, last_err, False
        try:
            data = r.json()
        except Exception:
            last_err = "返回内容不是 JSON"
            if attempt == 0:
                time.sleep(0.3)
                continue
            return None, last_err, False
        if not isinstance(data, dict):
            return None, "返回 JSON 结构异常", False
        code = data.get("status_code")
        user = data.get("user")
        msg = str(data.get("status_msg") or "")
        if code == 0 and isinstance(user, dict) and user:
            raw = dict(user)
            raw["user_collect_count"] = _collect_total(data.get("user_collect_count"))
            return raw, "", False
        if code == 8 or "未登录" in msg:
            return None, "Cookie 无效或已过期", True
        last_err = "接口返回 status_code=%s" % code
        if attempt == 0:
            time.sleep(0.3)
            continue
        return None, last_err, False
    return None, last_err, False


def self_info(force=False):
    """当前 Cookie 对应的抖音账号资料（带 6 小时缓存）。绝不返回 Cookie。"""
    ck = _resolve_cookie(None)
    if not ck:
        return {"ok": True, "logged_in": False, "profile": None}
    if not force:
        cached = _read_self_cache(ck)
        if cached:
            return {"ok": True, "logged_in": True, "profile": cached}
    direct_raw, derr, not_login = _fetch_self_profile_direct(ck)
    if direct_raw:
        prof = _save_self_profile(direct_raw, ck)
        return {"ok": True, "logged_in": True, "profile": prof}
    if not_login:
        return {"ok": True, "logged_in": False, "profile": None,
                "error": "Cookie 无效或已过期"}
    if not force:
        stale = _read_self_cache(ck, allow_stale=True)
        if stale:
            return {"ok": True, "logged_in": True, "profile": stale,
                    "stale": True, "warning": derr}
    return {"ok": False, "logged_in": False, "profile": None,
            "error": "获取抖音账号信息失败：%s" % _short_error(derr, 160)}


def self_list(kind, cursor=0, count=18, cookie=None):
    """获取当前账号的点赞/收藏作品（一页）；纯 HTTP 签名请求，失败抛 RuntimeError。"""
    if kind not in ("likes", "favorites"):
        raise RuntimeError("无效的列表类型")
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    cursor_i = max(0, _as_int(cursor, 0))
    count_i = max(1, min(50, _as_int(count, 18) or 18))
    cache_key = (_cookie_tag(ck), kind, cursor_i, count_i)
    cached = _SELF_LIST_CACHE.get(cache_key)
    if cached and (time.time() - cached[0]) <= _SELF_LIST_CACHE_TTL:
        return dict(cached[1])
    sec_uid = ""
    try:
        cached = _read_self_cache(ck, allow_stale=True)
        if cached and cached.get("sec_uid"):
            sec_uid = str(cached["sec_uid"])
        if not sec_uid:
            info = self_info(False)
            sec_uid = str(((info or {}).get("profile") or {}).get("sec_uid") or "")
    except Exception:
        sec_uid = ""
    if not sec_uid:
        raise RuntimeError("未获取到当前账号 sec_uid，请先检测 Cookie 或重新填写")
    try:
        cfg = db.get_config()
    except Exception:
        cfg = {}
    proxy = str(cfg.get("proxy") or "").strip() or None
    verify = True
    label = "点赞" if kind == "likes" else "收藏"
    last_err = "获取我的%s失败" % label
    for attempt in range(2):
        try:
            if kind == "likes":
                status, data, snippet = request_likes(
                    sec_uid, cursor_i, count_i, cookie=ck,
                    proxy=proxy, verify=verify)
            else:
                status, data, snippet = request_bookmarks(
                    cursor_i, count_i, cookie=ck,
                    proxy=proxy, verify=verify)
        except Exception as e:
            last_err = "获取我的%s失败：%s" % (label, _short_error(e, 160))
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        snippet = _short_error(snippet or "", 160)
        if status != 200 or not isinstance(data, dict):
            if kind == "likes" and status == 200 and data is None and not snippet:
                # 点赞列表不公开时抖音可能返回 HTTP 200 空响应，按空列表处理
                items_raw = []
                next_cursor = 0
                has_more = False
            else:
                last_err = "抖音%s接口返回 HTTP %s%s" % (
                    label, status, ("：" + snippet) if snippet else "")
                if attempt == 0 and (status in (403, 429, 500, 502, 503, 504)
                                     or data is None):
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
        else:
            code = data.get("status_code")
            msg = _short_error(data.get("status_msg") or "", 80)
            if code not in (0, None):
                if code == 8 or "未登录" in msg:
                    raise RuntimeError("Cookie 无效或已过期")
                last_err = "抖音接口返回 status_code=%s%s" % (
                    code, ("（%s）" % msg) if msg else "")
                if attempt == 0:
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            items_raw = data.get("aweme_list")
            has_more = bool(_as_int(data.get("has_more"), 0))
            if items_raw is None:
                items_raw = []
            if not isinstance(items_raw, list):
                last_err = "抖音接口未返回%s列表" % label
                if attempt == 0:
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            if not items_raw and has_more:
                last_err = "抖音接口返回空%s列表（可能被风控）" % label
                if attempt == 0:
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            if kind == "likes":
                next_cursor = _as_int(data.get("max_cursor"), cursor_i)
            else:
                next_cursor = _as_int(
                    data.get("cursor", data.get("max_cursor")), 0)
        items = _normalize_items(items_raw)
        res = {
            "items": items,
            "cursor": next_cursor,
            "has_more": bool(has_more),
            "kind": kind,
        }
        try:
            if len(_SELF_LIST_CACHE) > 64:
                _SELF_LIST_CACHE.clear()
            _SELF_LIST_CACHE[cache_key] = (time.time(), dict(res))
        except Exception:
            pass
        return res
    raise RuntimeError(last_err)


def _normalize_self_folders(raw_items):
    """标准化抖音收藏夹列表：id 用 collects_id_str，避免大整数精度丢失。"""
    out = []
    seen = set()
    if not isinstance(raw_items, list):
        return out
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        fid = str(raw.get("collects_id_str") or raw.get("collects_id") or "").strip()
        if not fid or fid in seen:
            continue
        seen.add(fid)
        title = str(raw.get("collects_name") or raw.get("name") or "未命名收藏夹").strip() or "未命名收藏夹"
        out.append({
            "id": fid,
            "title": title,
            "media_count": max(0, _as_int(raw.get("total_number"), 0)),
        })
    return out


def self_folders(cookie=None):
    """获取当前抖音账号的收藏夹（文件夹）列表。仅列当前 Cookie 自己的收藏夹。"""
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    tag = _cookie_tag(ck)
    cached = _SELF_FOLDERS_CACHE.get(tag)
    if cached and (time.time() - cached[0]) <= _SELF_LIST_CACHE_TTL:
        return dict(cached[1])
    proxy, verify = _http_config()
    folders = []
    seen_ids = set()
    cursor = 0
    total = 0
    for _page in range(20):
        data = None
        last_err = "获取收藏夹失败"
        for attempt in range(2):
            try:
                status, data, snippet = request_collects(
                    cursor, 20, cookie=ck, proxy=proxy, verify=verify)
            except Exception as e:
                data = None
                last_err = "获取收藏夹失败：%s" % _short_error(e, 160)
                if attempt == 0:
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            snippet = _short_error(snippet or "", 160)
            if status != 200 or not isinstance(data, dict):
                last_err = "抖音收藏夹接口返回 HTTP %s%s" % (
                    status, ("：" + snippet) if snippet else "")
                if attempt == 0 and (status in (403, 429, 500, 502, 503, 504) or data is None):
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            code = data.get("status_code")
            msg = _short_error(data.get("status_msg") or "", 80)
            if code not in (0, None):
                if code == 8 or "未登录" in msg:
                    raise RuntimeError("Cookie 无效或已过期")
                last_err = "抖音收藏夹接口返回 status_code=%s%s" % (
                    code, ("（%s）" % msg) if msg else "")
                if attempt == 0:
                    time.sleep(0.8)
                    continue
                raise RuntimeError(last_err)
            break
        if data is None:
            raise RuntimeError(last_err)
        for f in _normalize_self_folders(data.get("collects_list")):
            if f["id"] in seen_ids:
                continue
            seen_ids.add(f["id"])
            folders.append(f)
        try:
            total = max(total, int(data.get("total_number") or 0))
        except Exception:
            pass
        has_more = bool(_as_int(data.get("has_more"), 0))
        next_cursor = data.get("cursor")
        if not has_more or next_cursor is None or str(next_cursor) == str(cursor):
            break
        cursor = next_cursor
        time.sleep(0.2)
    res = {"folders": folders, "total": total or len(folders), "has_more": False}
    try:
        if len(_SELF_FOLDERS_CACHE) > 64:
            _SELF_FOLDERS_CACHE.clear()
        _SELF_FOLDERS_CACHE[tag] = (time.time(), dict(res))
    except Exception:
        pass
    return dict(res)


def self_folder_items(collects_id, cursor=0, count=18, cookie=None):
    """获取某个抖音收藏夹内的作品（一页，cursor 为游标）。"""
    fid = str(collects_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", fid):
        raise RuntimeError("无效的收藏夹 ID")
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    cursor_i = max(0, _as_int(cursor, 0))
    count_i = max(1, min(50, _as_int(count, 18) or 18))
    cache_key = (_cookie_tag(ck), "favorites_folder", fid, cursor_i, count_i)
    cached = _SELF_LIST_CACHE.get(cache_key)
    if cached and (time.time() - cached[0]) <= _SELF_LIST_CACHE_TTL:
        return dict(cached[1])
    proxy, verify = _http_config()
    last_err = "获取收藏夹作品失败"
    for attempt in range(2):
        try:
            status, data, snippet = request_collect_videos(
                fid, cursor_i, count_i, cookie=ck,
                proxy=proxy, verify=verify)
        except Exception as e:
            last_err = "获取收藏夹作品失败：%s" % _short_error(e, 160)
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        snippet = _short_error(snippet or "", 160)
        if status != 200 or not isinstance(data, dict):
            last_err = "抖音收藏夹作品接口返回 HTTP %s%s" % (
                status, ("：" + snippet) if snippet else "")
            if attempt == 0 and (status in (403, 429, 500, 502, 503, 504) or data is None):
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        code = data.get("status_code")
        msg = _short_error(data.get("status_msg") or "", 80)
        if code not in (0, None):
            if code == 8 or "未登录" in msg:
                raise RuntimeError("Cookie 无效或已过期")
            last_err = "抖音收藏夹作品接口返回 status_code=%s%s" % (
                code, ("（%s）" % msg) if msg else "")
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        items_raw = data.get("aweme_list")
        if items_raw is None:
            items_raw = []
        if not isinstance(items_raw, list):
            last_err = "抖音接口未返回收藏夹作品列表"
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        has_more = bool(_as_int(data.get("has_more"), 0))
        if not items_raw and has_more:
            last_err = "抖音接口返回空收藏夹作品列表（可能被风控）"
            if attempt == 0:
                time.sleep(0.8)
                continue
            raise RuntimeError(last_err)
        next_cursor = _as_int(data.get("cursor", data.get("max_cursor")), 0)
        res = {
            "items": _normalize_items(items_raw),
            "cursor": next_cursor,
            "has_more": has_more,
            "kind": "favorites",
            "collects_id": fid,
        }
        try:
            if len(_SELF_LIST_CACHE) > 64:
                _SELF_LIST_CACHE.clear()
            _SELF_LIST_CACHE[cache_key] = (time.time(), dict(res))
        except Exception:
            pass
        return res
    raise RuntimeError(last_err)


def _item_type_for_digg(aweme_type):
    """抖音点赞接口的 item_type：XgVideo(107) 为 1，其余为 0。"""
    return 1 if _as_int(aweme_type, 0) == 107 else 0


def _self_remove_aid(aweme_id):
    aid = str(aweme_id or "").strip()
    if not re.fullmatch(r"\d{6,30}", aid):
        raise RuntimeError("缺少或无效的作品 aweme_id")
    return aid


def _self_uid_for_cookie(cookie):
    """取当前账号数字 uid（digg 写接口需要 uid=<md5(uid)> 参数）。"""
    try:
        cached = _read_self_cache(cookie, allow_stale=True)
        if isinstance(cached, dict):
            uid = str(cached.get("uid") or "").strip()
            if uid:
                return uid
    except Exception:
        pass
    try:
        raw, _err, _not_login = _fetch_self_profile_direct(cookie)
        if isinstance(raw, dict):
            prof = _save_self_profile(raw, cookie)
            return str(prof.get("uid") or raw.get("uid") or "").strip()
    except Exception:
        pass
    return ""


def _sync_self_caches_after_remove(kind, cookie):
    """移除后清掉对应列表缓存，并把持久化资料缓存里的计数减一。"""
    tag = _cookie_tag(cookie)
    for key in list(_SELF_LIST_CACHE.keys()):
        try:
            if key[0] == tag and (
                    key[1] == kind
                    or (kind == "favorites" and key[1] == "favorites_folder")):
                _SELF_LIST_CACHE.pop(key, None)
        except Exception:
            pass
    if kind == "favorites":
        _SELF_FOLDERS_CACHE.clear()
    try:
        cache = db.get_raw_config().get(SELF_CACHE_KEY)
        if isinstance(cache, dict) and cache.get("cookie_tag") == tag:
            prof = cache.get("profile")
            if isinstance(prof, dict):
                field = "favoriting_count" if kind == "likes" else "collect_count"
                val = _as_int(prof.get(field), 0)
                if val > 0:
                    prof2 = dict(prof)
                    prof2[field] = val - 1
                    cache2 = dict(cache)
                    cache2["profile"] = prof2
                    db.set_config_values({SELF_CACHE_KEY: cache2})
    except Exception:
        pass


def _self_remove_failed(label, status, data, snippet):
    snippet = _short_error(snippet or "", 160)
    if status != 200 or not isinstance(data, dict):
        if status in (401, 403, 412, 429):
            return "%s失败：抖音接口返回 HTTP %s（可能触发风控，请稍后再试）" % (label, status)
        return "%s失败：%s" % (label, snippet or ("HTTP %s" % status))
    msg = _short_error(data.get("status_msg") or "", 80)
    code = _as_int(data.get("status_code"), -1)
    if code == 8 or "未登录" in msg:
        return "Cookie 无效或已过期"
    if code != 0:
        return "%s失败：status_code=%s%s" % (
            label, data.get("status_code"),
            ("（%s）" % msg) if msg else "")
    return ""


def remove_like(aweme_id, aweme_type=0, cookie=None):
    """取消当前账号对某作品的点赞（写操作，需要完整 Cookie）。"""
    aid = _self_remove_aid(aweme_id)
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    uid = _self_uid_for_cookie(ck)
    if not uid:
        raise RuntimeError("无法获取当前账号 UID，请先刷新「我的抖音」后重试")
    proxy, verify = _http_config()
    try:
        status, data, snippet = request_digg(
            aid, like=False, item_type=_item_type_for_digg(aweme_type), uid=uid,
            cookie=ck, proxy=proxy, verify=verify)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError("取消点赞失败：%s" % _short_error(e, 160))
    err = _self_remove_failed("取消点赞", status, data, snippet)
    if err:
        raise RuntimeError(err)
    if "is_digg" not in data:
        raise RuntimeError("取消点赞失败：接口未返回点赞状态")
    if _as_int(data.get("is_digg"), 1) != 0:
        raise RuntimeError("取消点赞失败：接口返回仍为已点赞")
    _sync_self_caches_after_remove("likes", ck)


def remove_favorite(aweme_id, aweme_type=0, cookie=None):
    """取消当前账号对某作品的收藏（写操作，需要完整 Cookie）。"""
    aid = _self_remove_aid(aweme_id)
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    proxy, verify = _http_config()
    try:
        status, data, snippet = request_collect(
            aid, collect=False, aweme_type=_as_int(aweme_type, 0),
            cookie=ck, proxy=proxy, verify=verify)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError("取消收藏失败：%s" % _short_error(e, 160))
    err = _self_remove_failed("取消收藏", status, data, snippet)
    if err:
        raise RuntimeError(err)
    if "is_collect" in data and _as_int(data.get("is_collect"), 1) != 0:
        raise RuntimeError("取消收藏失败：接口返回仍为已收藏")
    _sync_self_caches_after_remove("favorites", ck)


def _first_url(obj):
    if isinstance(obj, dict):
        urls = obj.get("url_list") or []
        if isinstance(urls, list):
            for u in urls:
                if isinstance(u, str) and _media_allowed(u):
                    return u
    return ""


def _video_urls(video):
    out = []
    if not isinstance(video, dict):
        return out
    for key in ("play_addr", "download_addr", "play_addr_h264", "play_addr_265"):
        obj = video.get(key) or {}
        if not isinstance(obj, dict):
            continue
        for u in obj.get("url_list") or []:
            if not isinstance(u, str):
                continue
            cands = [u]
            if "/playwm/" in u:
                cands = [u.replace("/playwm/", "/play/"), u]
            for cand in cands:
                if _media_allowed(cand) and cand not in out:
                    out.append(cand)
    return out


def normalize_item(raw):
    """把抖音 feed 原始 aweme 对象规范化为与 dy.douyin.parser 输出兼容的作品 dict。"""
    if not isinstance(raw, dict):
        raw = {}
    aweme_id = str(raw.get("aweme_id") or raw.get("id") or "").strip()
    author = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    video = raw.get("video") if isinstance(raw.get("video"), dict) else {}

    images = []
    raw_images = raw.get("images")
    if isinstance(raw_images, list):
        for x in raw_images:
            if not isinstance(x, dict):
                continue
            u = _first_url(x)
            if not u:
                # 少数响应只有 download_url_list
                urls = x.get("download_url_list") or []
                if isinstance(urls, list):
                    for cand in urls:
                        if isinstance(cand, str) and _media_allowed(cand):
                            u = cand
                            break
            if u:
                images.append({"url": u})

    kind = "image" if images else "video"
    title = _clean_title(raw.get("desc"))
    if not title:
        title = "无标题"
    cover = (_first_url(video.get("cover"))
             or _first_url(video.get("origin_cover"))
             or _first_url(video.get("dynamic_cover"))
             or _first_url(video.get("raw_cover"))
             or (images[0]["url"] if images else ""))
    # 卡片封面用接口第一张裁剪图（323×430）；全屏预览尽量取同一 url_list 里的
    # /obj/ 原图（例如 720×1280），避免把 323×430 放大到全屏导致发糊。
    preview_cover = ""
    for _field in ("cover", "raw_cover"):
        _obj = video.get(_field)
        if not isinstance(_obj, dict):
            continue
        for _u in (_obj.get("url_list") or []):
            _s = str(_u or "").strip()
            if not _s:
                continue
            if "/obj/" in _s:
                preview_cover = _s
                break
            if not preview_cover and "tplv-dy-cropcenter" not in _s:
                preview_cover = _s
        if preview_cover:
            break
    if not preview_cover:
        preview_cover = cover
    duration = video.get("duration") or raw.get("duration") or 0
    try:
        duration = float(duration or 0)
        if duration > 1000:
            duration = duration / 1000.0
    except Exception:
        duration = 0.0
    path_kind = "note" if kind == "image" else "video"
    share_url = "https://www.iesdouyin.com/share/%s/%s/" % (path_kind, aweme_id)
    source_url = "https://www.douyin.com/%s/%s" % (path_kind, aweme_id)
    author_uid = str(author.get("uid") or "")
    author_unique_id = str(author.get("unique_id") or "").strip()
    if not author_unique_id:
        _short_id = str(author.get("short_id") or "").strip()
        if _short_id and _short_id != "0":
            author_unique_id = _short_id
    sec_uid = str(author.get("sec_uid") or "")
    try:
        pinned = bool(int(raw.get("is_top") or 0))
    except Exception:
        pinned = bool(raw.get("is_top"))
    avatar = (_first_url(author.get("avatar_thumb"))
              or _first_url(author.get("avatar_larger"))
              or _first_url(author.get("avatar_medium")))
    coop = parse_cooperation(raw)
    aweme_type = _as_int(raw.get("aweme_type"), 0)
    if not aweme_type and kind == "image":
        aweme_type = 68
    result = {
        "aweme_id": aweme_id,
        "kind": kind,
        "aweme_type": aweme_type,
        "title": title,
        "desc": title,
        "author": str(author.get("nickname") or author.get("name") or "未知作者"),
        "author_uid": author_uid,
        "author_unique_id": author_unique_id,
        "sec_uid": sec_uid,
        "pinned": pinned,
        "avatar": avatar,
        "cover": cover,
        "preview_cover": preview_cover,
        "duration_sec": round(duration, 1),
        "publish_time": int(raw.get("create_time") or 0),
        "images": images,
        "video_urls": [] if images else _video_urls(video),
        "share_url": share_url,
        "source_url": source_url,
        "request_url": source_url,
        "final_url": source_url,
        "is_cooperation": coop["is_cooperation"],
        "co_creators": coop["co_creators"],
        "co_creator_nums": coop["co_creator_nums"],
        "cooperation_tag": coop["cooperation_tag"],
    }
    if aweme_id:
        try:
            item_cache.put(aweme_id, result)
        except Exception:
            pass
    return result


def _as_int(value, default=0):
    try:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        text = str(value or "").strip()
        if not text:
            return default
        return int(float(text))
    except Exception:
        return default


def _normalize_items(raw_items):
    items = []
    if not isinstance(raw_items, list):
        return items
    seen = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = normalize_item(raw)
        aid = item.get("aweme_id") or ""
        if not aid or aid in seen:
            continue
        seen.add(aid)
        items.append(item)
    return items


def _http_config():
    try:
        cfg = db.get_config()
    except Exception:
        cfg = {}
    proxy = str(cfg.get("proxy") or "").strip() or None
    verify = True
    return proxy, verify


def _author_profile_http(sec_uid, ck):
    """纯 HTTP 签名获取作者资料；返回 (normalized_user_or_None, error)。"""
    proxy, verify = _http_config()
    last_err = "未知错误"
    for attempt in range(3):
        try:
            status, data, snippet = request_profile_other(
                sec_uid, cookie=ck, proxy=proxy, verify=verify)
        except Exception as e:
            last_err = _short_error(e, 160)
            status, data, snippet = 0, None, ""
        snippet = _short_error(snippet or "", 160)
        if status == 200 and isinstance(data, dict):
            code = data.get("status_code")
            user = data.get("user")
            msg = _short_error(data.get("status_msg") or "", 80)
            if code == 0 and isinstance(user, dict) and user:
                u = normalize_user(user, sec_uid=sec_uid)
                if not u.get("sec_uid"):
                    u["sec_uid"] = sec_uid
                return u, ""
            if code == 8 or "未登录" in msg:
                return None, "Cookie 无效或已过期"
            last_err = "抖音接口返回 status_code=%s%s" % (
                code, ("（%s）" % msg) if msg else "")
        elif status == 200 and not snippet:
            last_err = "抖音资料接口返回空响应"
            break
        else:
            last_err = "抖音资料接口返回 HTTP %s%s" % (
                status, ("：" + snippet) if snippet else "")
        if attempt < 2:
            time.sleep(0.5 * (attempt + 1))
    return None, last_err


def _author_profile_from_cache(sec_uid):
    """资料接口空响应时，用本地作者缓存里已保存的资料兜底（只读）。"""
    sec = str(sec_uid or "").strip()
    if not sec:
        return None
    cache_dir = os.path.join(db.DATA_DIR, "author_cache")
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return None
    skip_words = ("_progress", "rematch", "archive", "resolved", "newdouyin",
                  "process", "match", "fetch", "rename", "login", "migration",
                  "coop_backfill", "redownload", "cleanup", "move", "duplicates")
    for fn in names:
        if not fn.endswith(".json") or any(x in fn for x in skip_words):
            continue
        try:
            with open(os.path.join(cache_dir, fn), "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        prof = d.get("profile")
        if not isinstance(prof, dict):
            continue
        if str(prof.get("sec_uid") or d.get("sec_uid") or "") != sec:
            continue
        return {
            "sec_uid": sec,
            "uid": str(prof.get("uid") or d.get("uid") or ""),
            "unique_id": str(prof.get("unique_id") or ""),
            "nickname": str(prof.get("nickname") or d.get("nickname") or ""),
            "avatar": str(prof.get("avatar") or ""),
            "signature": str(prof.get("signature") or ""),
            "aweme_count": _as_int(prof.get("aweme_count")),
            "following_count": _as_int(prof.get("following_count")),
            "follower_count": _as_int(prof.get("follower_count")),
            "total_favorited": _as_int(prof.get("total_favorited")),
            "live_status": _as_int(prof.get("live_status")),
            "room_id": str(prof.get("room_id") or "0"),
        }
    return None


def _author_posts_http(sec_uid, ck, cursor_i, count_i):
    """纯 HTTP 签名获取作者作品（一页）；返回 (result_or_None, error)。"""
    proxy, verify = _http_config()
    last_err = "未知错误"
    for attempt in range(3):
        try:
            status, data, snippet = request_posts(
                sec_uid, cursor_i, count_i, cookie=ck,
                proxy=proxy, verify=verify)
        except Exception as e:
            last_err = _short_error(e, 160)
            status, data, snippet = 0, None, ""
        snippet = _short_error(snippet or "", 160)
        if status == 200 and isinstance(data, dict):
            code = data.get("status_code")
            msg = _short_error(data.get("status_msg") or "", 80)
            if code not in (0, None):
                if code == 8 or "未登录" in msg:
                    return None, "Cookie 无效或已过期"
                last_err = "抖音接口返回 status_code=%s%s" % (
                    code, ("（%s）" % msg) if msg else "")
            else:
                raw_items = data.get("aweme_list")
                has_more = bool(_as_int(data.get("has_more"), 0))
                if raw_items is None:
                    raw_items = []
                if not isinstance(raw_items, list):
                    last_err = "抖音接口未返回作品列表"
                elif not raw_items and has_more:
                    last_err = "抖音接口返回空作品列表（可能被风控）"
                else:
                    return {
                        "items": _normalize_items(raw_items),
                        "cursor": _as_int(data.get("max_cursor"), cursor_i),
                        "has_more": has_more,
                        "user": None,
                    }, ""
        elif status == 200 and not snippet:
            last_err = "抖音作品接口返回空响应"
        else:
            last_err = "抖音作品接口返回 HTTP %s%s" % (
                status, ("：" + snippet) if snippet else "")
        if attempt < 2:
            time.sleep(0.5 * (attempt + 1))
    return None, last_err


def fetch_user_profile(sec_uid, cookie=None, force=False):
    """抓取并规范化用户资料。失败抛 RuntimeError（中文原因）。"""
    sec = _validate_sec_uid(sec_uid)
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    cache_key = (_cookie_tag(ck), sec)
    cached = _AUTHOR_PROFILE_CACHE.get(cache_key)
    if not force and cached and (time.time() - cached[0]) <= _AUTHOR_PROFILE_CACHE_TTL:
        try:
            from ..core import author_dir
            author_dir.record_profile(cached[1])
        except Exception:
            pass
        return dict(cached[1])
    user, err = _author_profile_http(sec, ck)
    if not user:
        # 先用本地作者缓存补齐完整资料（昵称/抖音号/签名/作品数/统计）
        try:
            cached_user = _author_profile_from_cache(sec)
        except Exception:
            cached_user = None
        if cached_user:
            user = cached_user
            err = ""
    if not user:
        # 资料接口偶尔返回 HTTP 200 空响应；用作者作品首条 author 信息兜底，
        # 避免作者胶囊/主页入口因资料接口空响应直接报错。
        try:
            posts, _perr = _author_posts_http(sec, ck, 0, 18)
        except Exception:
            posts = None
        items = (posts or {}).get("items") if isinstance(posts, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            first = items[0]
            user = {
                "sec_uid": sec,
                "uid": str(first.get("author_uid") or ""),
                "unique_id": str(first.get("author_unique_id") or ""),
                "nickname": str(first.get("author") or ""),
                "avatar": str(first.get("avatar") or ""),
                "signature": "",
                "aweme_count": None,
                "following_count": 0,
                "follower_count": 0,
                "total_favorited": 0,
                "live_status": 0,
                "room_id": "0",
            }
            err = ""
    if not user:
        raise RuntimeError(err or "获取用户信息失败")
    if not user.get("sec_uid"):
        user["sec_uid"] = sec
    if len(_AUTHOR_PROFILE_CACHE) > 128:
        _AUTHOR_PROFILE_CACHE.clear()
    _AUTHOR_PROFILE_CACHE[cache_key] = (time.time(), dict(user))
    try:
        from ..core import author_dir
        author_dir.record_profile(user)
    except Exception:
        pass
    return user


def fetch_user_posts(sec_uid, cursor=0, count=18, cookie=None):
    """抓取用户作品列表（一页）；返回 {items, cursor, has_more, user}，失败抛 RuntimeError。"""
    sec = _validate_sec_uid(sec_uid)
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    cursor_i = max(0, _as_int(cursor, 0))
    count_i = max(1, min(50, _as_int(count, 18) or 18))
    cache_key = (_cookie_tag(ck), sec, cursor_i, count_i)
    cached = _AUTHOR_POSTS_CACHE.get(cache_key)
    if cached and (time.time() - cached[0]) <= _AUTHOR_POSTS_CACHE_TTL:
        return dict(cached[1], items=list(cached[1].get("items") or []))
    res, err = _author_posts_http(sec, ck, cursor_i, count_i)
    if not res:
        raise RuntimeError("获取用户作品列表失败：%s" % (err or "未知错误"))
    if len(_AUTHOR_POSTS_CACHE) > 128:
        _AUTHOR_POSTS_CACHE.clear()
    _AUTHOR_POSTS_CACHE[cache_key] = (time.time(), dict(res))
    return res


def fetch_user_posts_page(sec_uid, page=1, count=12, cookie=None):
    """作者作品分页入口：同一进程内串行处理，避免并发翻页把缓存游标写乱。"""
    with _USER_PAGE_LOCK:
        return _fetch_user_posts_page_impl(sec_uid, page=page, count=count, cookie=cookie)


def _fetch_user_posts_page_impl(sec_uid, page=1, count=12, cookie=None):
    """作者作品分页（B站式翻页，固定每页 count 条）；底层按抖音 cursor 顺序拉取并切片缓存。

    抖音 cursor 接口每次返回条数并不严格等于 count，因此服务端维护
    每个作者的连续条目缓冲，按实际请求页切出固定页大小的数据；
    返回 {items, page, count, total, total_pages, has_more, cursor}。
    """
    sec = _validate_sec_uid(sec_uid)
    ck = _resolve_cookie(cookie)
    if not ck:
        raise RuntimeError("未设置抖音 Cookie，请先在账号设置中填写")
    if len(ck) > MAX_COOKIE_LEN:
        raise RuntimeError("Cookie 过长")
    page_i = min(_USER_PAGE_MAX_PAGE, max(1, _as_int(page, 1)))
    count_i = max(1, min(50, _as_int(count, 12) or 12))
    key = (_cookie_tag(ck), sec, count_i)
    now = time.time()
    state = _USER_PAGE_CACHE.get(key)
    if not state or (now - state.get("ts", 0)) > _USER_PAGE_CACHE_TTL:
        state = {
            "buffer": [], "next_cursor": 0,
            "exhausted": False, "ts": now,
        }
        _USER_PAGE_CACHE[key] = state
        if len(_USER_PAGE_CACHE) > _USER_PAGE_MAX_ENTRIES:
            oldest = sorted(_USER_PAGE_CACHE.items(),
                            key=lambda kv: kv[1].get("ts", 0))[:len(_USER_PAGE_CACHE) - _USER_PAGE_MAX_ENTRIES]
            for k, _v in oldest:
                _USER_PAGE_CACHE.pop(k, None)
    # 需要至少 page_i * count_i 条连续数据；按 cursor 顺序补足到缓冲
    needed = page_i * count_i
    seen_cursors = set()
    while len(state["buffer"]) < needed and not state["exhausted"]:
        cur = _as_int(state.get("next_cursor"), 0)
        if cur in seen_cursors:
            state["exhausted"] = True
            break
        seen_cursors.add(cur)
        res, err = _author_posts_http(sec, ck, cur, count_i)
        if not res:
            raise RuntimeError("获取用户作品列表失败：%s" % (err or "未知错误"))
        added = res.get("items") or []
        if not added:
            # 0 作品作者 / 已翻到底：这是正常空列表，不是错误
            state["exhausted"] = True
            break
        state["buffer"].extend(added)
        next_cursor = _as_int(res.get("cursor"), 0)
        state["next_cursor"] = next_cursor
        if not res.get("has_more") or next_cursor == cur:
            state["exhausted"] = True
        state["ts"] = time.time()
    # 作者作品总数：优先用资料缓存，没有则拉一次资料（资料缓存 10 分钟）
    total = 0
    pk = (_cookie_tag(ck), sec)
    cached_prof = _AUTHOR_PROFILE_CACHE.get(pk)
    if cached_prof and (time.time() - cached_prof[0]) <= _AUTHOR_PROFILE_CACHE_TTL:
        total = _as_int(cached_prof[1].get("aweme_count"), 0)
    else:
        try:
            u = fetch_user_profile(sec, cookie=ck)
            total = _as_int(u.get("aweme_count"), 0)
        except Exception:
            total = 0
    if total > 0:
        total_pages = max(1, int((total + count_i - 1) // count_i))
    else:
        total_pages = max(1, int((len(state["buffer"]) + count_i - 1) // count_i)
                          + (0 if state["exhausted"] else 1))
    if state["exhausted"]:
        total_pages = max(1, min(total_pages,
                                 int((len(state["buffer"]) + count_i - 1) // count_i)))
    if page_i > total_pages:
        page_i = total_pages
    start = (page_i - 1) * count_i
    items = state["buffer"][start:start + count_i]
    has_more = (len(state["buffer"]) > start + len(items)) or (not state["exhausted"])
    return {
        "items": items,
        "page": page_i,
        "count": count_i,
        "total": total,
        "total_pages": total_pages,
        "has_more": has_more,
        "cursor": _as_int(state.get("next_cursor"), 0),
    }


def check_cookie(cookie=None):
    """校验抖音 Cookie 登录态；返回 {valid, reason, message}（失败不抛异常）。

    reason:
      ok / empty / expired / blocked / error
    blocked 表示风控/限流等无法判定 Cookie 是否过期，不应误报为登录失效。
    """
    ck = _resolve_cookie(cookie)
    if not ck:
        return {"valid": False, "reason": "empty", "message": "Cookie 为空，请先填写"}
    if len(ck) > MAX_COOKIE_LEN:
        return {"valid": False, "reason": "error",
                "message": "Cookie 过长（上限 %d 字符）" % MAX_COOKIE_LEN}
    if not _cookie_has_uifid(ck):
        return {"valid": False, "reason": "expired",
                "message": "Cookie 缺少 UIFID，无法生成抖音安全签名，请重新复制完整 Cookie"}
    try:
        direct_raw, derr, not_login = _fetch_self_profile_direct(ck)
    except Exception as e:
        return {"valid": False, "reason": "error",
                "message": "Cookie 校验失败：%s" % _short_error(e, 120)}
    if direct_raw:
        _save_self_profile(direct_raw, ck)
        return {"valid": True, "reason": "ok", "message": "Cookie 有效，登录状态正常"}
    if not_login:
        return {"valid": False, "reason": "expired", "message": "Cookie 无效或已过期"}
    err_text = str(_short_error(derr, 160) or "")
    # 403/429/444 与接口返回其他 status_code 通常属于风控/限流，不代表 Cookie 本身过期。
    blocked = (
        err_text.startswith("HTTP 403") or err_text.startswith("HTTP 429")
        or err_text.startswith("HTTP 444") or "status_code=" in err_text
    )
    return {"valid": False, "reason": "blocked" if blocked else "error",
            "message": "Cookie 校验失败：%s" % err_text}
