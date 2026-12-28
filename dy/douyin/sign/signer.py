# -*- coding: utf-8 -*-
"""DYD 抖音 Web 请求签名与纯 HTTP 客户端。

A-Bogus / WebSign 算法来自 Evil0ctal/Douyin_TikTok_Download_API
(Apache-2.0)，本文件是针对 DYD 的适配层：只负责为当前登录 Cookie
构造带 a_bogus / x-secsdk-web-signature / uifid 的请求并发送。

算法依赖的模块：
- abogus.py / sm3.py / websign.py（vendored，保留原始声明）
"""
from __future__ import annotations

import hashlib
import random
import urllib.parse

from curl_cffi import requests as cffi_requests

from .abogus import ABogus, browser_info_from_screen
from . import websign

__all__ = [
    "SIGN_USER_AGENT",
    "SIGN_IMPERSONATE",
    "build_likes_params",
    "build_bookmarks_params",
    "build_profile_other_params",
    "build_posts_params",
    "build_detail_params",
    "build_digg_params",
    "build_collect_params",
    "build_collects_params",
    "build_collect_videos_params",
    "sign_query",
    "request_likes",
    "request_bookmarks",
    "request_collects",
    "request_collect_videos",
    "request_profile_other",
    "request_posts",
    "request_detail",
    "request_digg",
    "request_collect",
]

# 与 Evil0ctal 原生签名默认身份保持一致（Mac Chrome 146 + MacIntel 几何）。
SIGN_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)
SIGN_IMPERSONATE = "chrome146"
_BROWSER_INFO = browser_info_from_screen(1920, 1080, "MacIntel")
_MS_TOKEN_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-"

_LIKES_API = "https://www.douyin.com/aweme/v1/web/aweme/favorite/"
_BOOKMARKS_API = "https://www.douyin.com/aweme/v1/web/aweme/listcollection/"
_PROFILE_OTHER_API = "https://www.douyin.com/aweme/v1/web/user/profile/other/"
_POSTS_API = "https://www.douyin.com/aweme/v1/web/aweme/post/"
_DETAIL_API = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
_DIGG_API = "https://www.douyin.com/aweme/v1/web/commit/item/digg/"
_COLLECT_API = "https://www.douyin.com/aweme/v1/web/aweme/collect/"
_COLLECTS_API = "https://www.douyin.com/aweme/v1/web/collects/list/"
_COLLECTS_VIDEO_API = "https://www.douyin.com/aweme/v1/web/collects/video/list/"

# 抖音只对部分接口要求 x-secsdk-web-signature。与公开实现保持一致，
# 其他接口只带 a_bogus；这样 Cookie 缺少 UIFID 时也不会把未受保护接口全部拦死。
_SIGN_PROTECTED_PATHS = frozenset({
    "/aweme/v1/web/aweme/detail/",
    "/aweme/v1/web/aweme/post/",
    "/aweme/v1/web/aweme/favorite/",
    "/aweme/v1/web/aweme/listcollection/",
    "/aweme/v1/web/aweme/collect/",
    "/aweme/v1/web/mix/aweme/",
    "/aweme/v1/web/tab/feed/",
    "/aweme/v1/web/mix/list/",
    "/aweme/v1/web/music/aweme/",
    "/aweme/v1/web/music/list/",
    "/aweme/v1/web/mix/detail/",
    "/aweme/v1/web/mix/listcollection/",
    "/aweme/v1/web/music/detail/",
    "/aweme/v1/web/collects/list/",
    "/aweme/v1/web/collects/video/list/",
    "/aweme/v1/web/commit/item/digg/",
})


def _is_sign_protected(url):
    try:
        path = urllib.parse.urlsplit(str(url or "")).path or "/"
    except Exception:
        return False
    if not path.startswith("/"):
        path = "/" + path
    if not path.endswith("/"):
        path += "/"
    return path in _SIGN_PROTECTED_PATHS


def _fake_ms_token():
    rng = random.SystemRandom()
    return "".join(rng.choice(_MS_TOKEN_ALPHABET) for _ in range(126)) + "=="


def _cookie_dict(cookie):
    out = {}
    for part in str(cookie or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
    return out


def _split_pair(part):
    name, _, value = part.partition("=")
    return urllib.parse.unquote_plus(name), urllib.parse.unquote_plus(value)


def _base_params():
    """与 Evil0ctal 原生签名默认身份一致的 Web 客户端参数。"""
    return {
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "pc_client_type": "1",
        "version_code": "290100",
        "version_name": "29.1.0",
        "cookie_enabled": "true",
        "screen_width": "1920",
        "screen_height": "1080",
        "browser_language": "zh-CN",
        "browser_platform": "MacIntel",
        "browser_name": "Chrome",
        "browser_version": "146.0.0.0",
        "browser_online": "true",
        "engine_name": "Blink",
        "engine_version": "146.0.0.0",
        "os_name": "Mac OS",
        "os_version": "10.15.7",
        "cpu_core_num": "12",
        "device_memory": "8",
        "platform": "PC",
        "downlink": "10",
        "effective_type": "4g",
        "round_trip_time": "0",
        "update_version_code": "170400",
    }


def build_likes_params(sec_uid, cursor=0, count=18):
    params = _base_params()
    params.update({
        "sec_user_id": str(sec_uid),
        "max_cursor": str(max(0, int(cursor or 0))),
        "count": str(max(1, min(50, int(count or 18)))),
        "publish_video_strategy_type": "2",
    })
    return params


def build_bookmarks_params():
    params = _base_params()
    params.update({
        "publish_video_strategy_type": "2",
        "pc_libra_divert": "Mac OS",
    })
    return params


def build_profile_other_params(sec_uid):
    params = _base_params()
    params.update({
        "sec_user_id": str(sec_uid),
        "publish_video_strategy_type": "2",
        "personal_center_strategy": "1",
    })
    return params


def build_posts_params(sec_uid, cursor=0, count=18):
    params = _base_params()
    params.update({
        "sec_user_id": str(sec_uid),
        "max_cursor": str(max(0, int(cursor or 0))),
        "locate_query": "false",
        "show_live_replay_strategy": "1",
        "need_time_list": "1",
        "time_list_query": "0",
        "whale_cut_token": "",
        "cut_version": "1",
        "count": str(max(1, min(50, int(count or 18)))),
        "publish_video_strategy_type": "2",
        "from_user_page": "1",
    })
    return params


def build_detail_params(aweme_id):
    params = _base_params()
    params.update({
        "aweme_id": str(aweme_id or "").strip(),
        "dyn_server_params": "{}",
    })
    return params


def _build_write_params():
    params = _base_params()
    params.update({"pc_libra_divert": "Mac OS"})
    return params


def build_digg_params():
    return _build_write_params()


def build_collect_params():
    return _build_write_params()


def build_collects_params(cursor=0, count=20):
    """收藏夹文件夹列表参数：只列当前 Cookie 账号自己的收藏夹。"""
    params = _base_params()
    params.update({
        "cursor": str(max(0, int(cursor or 0))),
        "count": str(max(1, min(50, int(count or 20)))),
    })
    return params


def build_collect_videos_params(collects_id, cursor=0, count=18):
    """某个收藏夹内的作品列表参数；抖音的字段名是 collects_id。"""
    params = _base_params()
    params.update({
        "collects_id": str(collects_id or "").strip(),
        "cursor": str(max(0, int(cursor or 0))),
        "count": str(max(1, min(50, int(count or 18)))),
    })
    return params


def sign_query(params, body="", cookie="", url=""):
    """返回 (signed_query, signed_headers)。body 必须是实际发送的字节串。

    所有请求都会带 A-Bogus；只有受保护路径才附加 WebSign/UIFID，
    并且优先使用 Cookie 中的真实 msToken（缺失时才生成临时值）。
    """
    cookie = str(cookie or "").strip()
    if not cookie:
        raise RuntimeError("Cookie 为空，无法生成签名")
    cookies = _cookie_dict(cookie)
    qp = dict(params or {})
    if not qp.get("msToken"):
        qp["msToken"] = cookies.get("msToken") or _fake_ms_token()
    query = urllib.parse.urlencode(qp)
    bogus = ABogus(SIGN_USER_AGENT, browser_info=_BROWSER_INFO).get_value(
        query, body=str(body or "")
    )
    signed = "%s&a_bogus=%s" % (query, urllib.parse.quote(bogus, safe=""))
    if not _is_sign_protected(url):
        return signed, {}
    uifid = websign.pick_uifid(cookies) or ""
    if not uifid:
        raise RuntimeError("Cookie 缺少 UIFID，无法生成抖音安全签名，请重新获取 Cookie")
    pairs = [_split_pair(p) for p in signed.split("&") if p]
    web_id = cookies.get("s_v_web_id") or ""
    if web_id:
        for name in websign.VERIFY_FP_PARAMS:
            pairs.append((name, web_id))
    signed_query, _sig, headers = websign.sign(pairs, uifid)
    return signed_query, headers


def _headers(cookie, referer=None, extra=None):
    h = {
        "User-Agent": SIGN_USER_AGENT,
        "Cookie": cookie,
        "Accept": "*/*",
        "x-tt-argus": "1",
    }
    if referer:
        h["Referer"] = referer
    if extra:
        h.update(extra)
    return h


def _send(method, url, headers, body=None, timeout=25, proxy=None, verify=True):
    kwargs = {
        "headers": headers,
        "timeout": timeout,
        "verify": verify,
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}
    # 优先使用与 UA 匹配的 Chrome 146 TLS 指纹；老版本 curl_cffi 回退。
    last_err = None
    for imp in (SIGN_IMPERSONATE, "chrome136", "chrome"):
        try:
            call_kwargs = dict(kwargs)
            call_kwargs["impersonate"] = imp
            if method.upper() == "POST":
                return cffi_requests.post(url, data=body, **call_kwargs)
            return cffi_requests.get(url, **call_kwargs)
        except Exception as e:
            last_err = e
            msg = str(e).lower()
            if "impersonate" in msg or "profile" in msg or "not supported" in msg:
                continue
            raise
    raise RuntimeError("curl_cffi 请求失败：%s" % str(last_err)[:160])


def _parse_response(resp):
    status = int(getattr(resp, "status_code", 0) or 0)
    text = str(getattr(resp, "text", "") or "")
    if status == 200:
        try:
            data = resp.json()
        except Exception:
            return status, None, text[:260]
        if isinstance(data, dict):
            return status, data, text[:260]
    return status, None, text[:260]


def request_likes(sec_uid, cursor=0, count=18, *, cookie, timeout=25,
                  proxy=None, verify=True):
    """请求点赞列表；返回 (http_status, json_dict_or_None, text_snippet)。"""
    params = build_likes_params(sec_uid, cursor, count)
    signed_query, extra = sign_query(params, cookie=cookie, url=_LIKES_API)
    headers = _headers(
        cookie,
        referer="https://www.douyin.com/user/%s?showTab=like" % urllib.parse.quote(
            str(sec_uid), safe=""
        ),
        extra=extra,
    )
    resp = _send("GET", _LIKES_API + "?" + signed_query, headers,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def request_bookmarks(cursor=0, count=18, *, cookie, timeout=25,
                      proxy=None, verify=True):
    """请求收藏（全部书签）列表；POST body 参与 a_bogus 签名。"""
    body = "count=%d&cursor=%d" % (
        max(1, min(50, int(count or 18))),
        max(0, int(cursor or 0)),
    )
    signed_query, extra = sign_query(
        build_bookmarks_params(), body=body, cookie=cookie, url=_BOOKMARKS_API)
    headers = _headers(
        cookie,
        referer=("https://www.douyin.com/user/self"
                 "?from_tab_name=main&showTab=favorite_collection"),
        extra={
            "Content-Type": "application/x-www-form-urlencoded",
            "x-secsdk-csrf-token": "DOWNGRADE",
            **extra,
        },
    )
    resp = _send("POST", _BOOKMARKS_API + "?" + signed_query, headers, body=body,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def request_collects(cursor=0, count=20, *, cookie, timeout=25,
                     proxy=None, verify=True):
    """请求当前账号的收藏夹（文件夹）列表。"""
    params = build_collects_params(cursor, count)
    signed_query, extra = sign_query(params, cookie=cookie, url=_COLLECTS_API)
    headers = _headers(
        cookie,
        referer=("https://www.douyin.com/user/self"
                 "?from_tab_name=main&showTab=favorite_collection"),
        extra=extra,
    )
    resp = _send("GET", _COLLECTS_API + "?" + signed_query, headers,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def request_collect_videos(collects_id, cursor=0, count=18, *, cookie, timeout=25,
                           proxy=None, verify=True):
    """请求某个收藏夹内的作品列表。"""
    params = build_collect_videos_params(collects_id, cursor, count)
    signed_query, extra = sign_query(params, cookie=cookie, url=_COLLECTS_VIDEO_API)
    headers = _headers(
        cookie,
        referer=("https://www.douyin.com/user/self"
                 "?from_tab_name=main&showTab=favorite_collection"),
        extra=extra,
    )
    resp = _send("GET", _COLLECTS_VIDEO_API + "?" + signed_query, headers,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def _get_signed(api, params, sec_uid, *, cookie, timeout=25,
                proxy=None, verify=True):
    signed_query, extra = sign_query(params, cookie=cookie, url=api)
    headers = _headers(
        cookie,
        referer="https://www.douyin.com/user/%s" % urllib.parse.quote(
            str(sec_uid), safe=""
        ),
        extra=extra,
    )
    resp = _send("GET", api + "?" + signed_query, headers,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def request_profile_other(sec_uid, *, cookie, timeout=20, proxy=None, verify=True):
    """请求作者主页资料接口；返回 (http_status, json_dict_or_None, snippet)。"""
    return _get_signed(_PROFILE_OTHER_API, build_profile_other_params(sec_uid),
                       sec_uid, cookie=cookie, timeout=timeout,
                       proxy=proxy, verify=verify)


def request_posts(sec_uid, cursor=0, count=18, *, cookie, timeout=25,
                  proxy=None, verify=True):
    """请求作者作品列表（一页）；返回 (http_status, json_dict_or_None, snippet)。"""
    return _get_signed(_POSTS_API, build_posts_params(sec_uid, cursor, count),
                       sec_uid, cookie=cookie, timeout=timeout,
                       proxy=proxy, verify=verify)


def request_detail(aweme_id, *, cookie, timeout=25, proxy=None, verify=True):
    """请求单个作品详情；返回 (http_status, json_dict_or_None, text_snippet)。"""
    aid = str(aweme_id or "").strip()
    params = build_detail_params(aid)
    signed_query, extra = sign_query(params, cookie=cookie, url=_DETAIL_API)
    headers = _headers(
        cookie,
        referer="https://www.douyin.com/video/%s" % urllib.parse.quote(aid, safe=""),
        extra=extra,
    )
    resp = _send("GET", _DETAIL_API + "?" + signed_query, headers,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def _post_signed(api, params, body, referer, *, cookie, timeout=25,
                 proxy=None, verify=True):
    """带签名的 form POST（点赞/收藏等写操作）。返回 (http_status, json_or_None, snippet)。"""
    signed_query, extra = sign_query(params, body=body, cookie=cookie, url=api)
    headers = _headers(
        cookie,
        referer=referer,
        extra={
            "Content-Type": "application/x-www-form-urlencoded",
            "x-secsdk-csrf-token": "DOWNGRADE",
            **extra,
        },
    )
    resp = _send("POST", api + "?" + signed_query, headers, body=body,
                 timeout=timeout, proxy=proxy, verify=verify)
    return _parse_response(resp)


def request_digg(aweme_id, like=True, item_type=0, uid="", *, cookie, timeout=25,
                 proxy=None, verify=True):
    """点赞（like=True）/ 取消点赞（like=False）。返回 (http_status, json_or_None, snippet)。"""
    aid = str(aweme_id or "").strip()
    if not aid:
        raise RuntimeError("aweme_id 不能为空")
    body = urllib.parse.urlencode({
        "aweme_id": aid,
        "type": 1 if like else 0,
        "item_type": int(item_type or 0),
    })
    params = build_digg_params()
    if uid:
        # 抖音前端的安全 SDK 对 digg 接口会追加 uid=<MD5(当前用户 uid)>（diggParams 策略）
        params["uid"] = hashlib.md5(str(uid).encode("utf-8")).hexdigest()
    referer = "https://www.douyin.com/video/%s" % urllib.parse.quote(aid, safe="")
    return _post_signed(_DIGG_API, params, body, referer,
                        cookie=cookie, timeout=timeout, proxy=proxy, verify=verify)


def request_collect(aweme_id, collect=True, aweme_type=0, *, cookie, timeout=25,
                    proxy=None, verify=True):
    """收藏（collect=True）/ 取消收藏（collect=False）。返回 (http_status, json_or_None, snippet)。"""
    aid = str(aweme_id or "").strip()
    if not aid:
        raise RuntimeError("aweme_id 不能为空")
    body = urllib.parse.urlencode({
        "aweme_id": aid,
        "action": 1 if collect else 0,
        "aweme_type": int(aweme_type or 0),
    })
    referer = ("https://www.douyin.com/user/self"
               "?from_tab_name=main&showTab=favorite_collection")
    return _post_signed(_COLLECT_API, build_collect_params(), body, referer,
                        cookie=cookie, timeout=timeout, proxy=proxy, verify=verify)
