# -*- coding: utf-8 -*-
"""抖音分享页解析：_ROUTER_DATA -> 统一作品结构。"""
from __future__ import annotations

import json
import re
import urllib.parse

from .cooperation import parse_cooperation

MEDIA_HOST_SUFFIXES = (
    "douyinvod.com", "douyinpic.com", "snssdk.com", "douyinstatic.com",
    "byteimg.com", "bytecdn.cn", "bytedance.com", "pstatp.com",
    "douyincdn.com", "ibytedtos.com", "bytecdntp.com", "bytegoofy.com",
)


class ParseError(Exception):
    def __init__(self, message, code="parse_failed"):
        super().__init__(message)
        self.code = code


def _media_allowed(url):
    try:
        p = urllib.parse.urlparse(str(url or ""))
        h = (p.hostname or "").lower()
        if p.scheme not in ("http", "https"):
            return False
        return any(h == d or h.endswith("." + d) for d in MEDIA_HOST_SUFFIXES)
    except Exception:
        return False


def _extract_router_data(html):
    idx = str(html or "").find("window._ROUTER_DATA")
    if idx < 0:
        idx = str(html or "").find("_ROUTER_DATA")
    if idx < 0:
        raise ParseError("分享页未找到作品数据（可能被风控或页面结构变化）", "no_router_data")
    start = html.find("{", idx)
    if start < 0:
        raise ParseError("分享页数据格式异常", "bad_router_data")
    try:
        data, _ = json.JSONDecoder().raw_decode(html[start:])
        return data
    except Exception as e:
        raise ParseError("分享页数据解析失败：%s" % str(e)[:80], "bad_router_data")


def _first_allowed(urls):
    for u in (urls or []):
        if isinstance(u, str) and _media_allowed(u):
            return u
    return ""


def _video_urls(video):
    out = []
    for key in ("play_addr", "download_addr", "play_addr_h264", "play_addr_265"):
        obj = (video or {}).get(key) or {}
        if not isinstance(obj, dict):
            continue
        for u in (obj.get("url_list") or []):
            if not isinstance(u, str):
                continue
            cands = []
            if "/playwm/" in u:
                cands.append(u.replace("/playwm/", "/play/"))
            cands.append(u)
            for c in cands:
                if _media_allowed(c) and c not in out:
                    out.append(c)
    return out


def _cover_url(item, video):
    for key in ("cover", "origin_cover", "dynamic_cover", "raw_cover"):
        obj = (video or {}).get(key) or {}
        if isinstance(obj, dict):
            u = _first_allowed(obj.get("url_list") or [])
            if u:
                return u
    imgs = item.get("images") or []
    if imgs and isinstance(imgs[0], dict):
        return _first_allowed(imgs[0].get("url_list") or [])
    return ""


def _image_list(item):
    out = []
    for x in (item.get("images") or []):
        if not isinstance(x, dict):
            continue
        u = _first_allowed(x.get("url_list") or []) or _first_allowed(x.get("download_url_list") or [])
        if not u:
            continue
        out.append({
            "url": u,
            "width": int(x.get("width") or 0),
            "height": int(x.get("height") or 0),
        })
    return out


def parse_share_html(html, aweme_id="", request_url=""):
    """解析 _ROUTER_DATA 里的作品详情，返回统一 dict。"""
    data = _extract_router_data(html)
    loader = data.get("loaderData") if isinstance(data, dict) else None
    if not isinstance(loader, dict):
        raise ParseError("分享页无作品数据", "no_loader")
    found = None
    filters = []
    for _, page in loader.items():
        if not isinstance(page, dict):
            continue
        vr = page.get("videoInfoRes")
        if not isinstance(vr, dict):
            continue
        items = vr.get("item_list") or []
        fl = vr.get("filter_list") or []
        if isinstance(fl, list):
            for f in fl:
                if isinstance(f, dict):
                    filters.append(f)
        if isinstance(items, list) and items:
            target = str(aweme_id or "")
            for it in items:
                if isinstance(it, dict) and (not target or str(it.get("aweme_id") or it.get("id") or "") == target):
                    found = it
                    break
            if found is None and not target and isinstance(items[0], dict):
                found = items[0]
            if found is not None:
                break
    if found is None:
        reasons = []
        for f in filters:
            r = str(f.get("filter_reason") or "")
            if r:
                reasons.append(r)
        reason = ",".join(reasons)
        if "SYSTEM_ITEM_NOT_EXIST" in reason:
            raise ParseError("作品不存在或已被删除", "not_exist")
        if "new_share_low_version" in reason or "story" in reason:
            raise ParseError("该作品分享页暂不支持（可能为特定版本/新类型作品）", "unsupported_share")
        raise ParseError("未能解析到作品内容" + ("（%s）" % reason[:60] if reason else ""), "no_item")

    aid = str(found.get("aweme_id") or found.get("id") or aweme_id or "")
    author = found.get("author") or {}
    video = found.get("video") or {}
    images = _image_list(found)
    video_urls = _video_urls(video)
    if images:
        video_urls = []  # 图文作品的 video 字段可能只有背景音乐，不作视频下载
    title = _clean_title(found.get("desc"))
    if not title:
        title = "无标题"
    duration = video.get("duration") or found.get("duration") or 0
    try:
        duration = float(duration or 0)
        if duration > 1000:
            duration = duration / 1000.0
    except Exception:
        duration = 0.0
    kind = "image" if images else ("video" if video_urls else "unknown")
    if kind == "unknown":
        raise ParseError("该作品没有可下载的视频或图片", "no_media")
    canonical = "https://www.iesdouyin.com/share/%s/%s/" % (
        "note" if kind == "image" else "video", aid)
    coop = parse_cooperation(found)
    return {
        "aweme_id": aid,
        "kind": kind,
        "title": title,
        "desc": title,
        "author": str(author.get("nickname") or author.get("name") or "未知作者"),
        "author_uid": str(author.get("uid") or ""),
        "sec_uid": str(author.get("sec_uid") or ""),
        "avatar": _first_allowed((author.get("avatar_thumb") or {}).get("url_list") or []),
        "cover": _cover_url(found, video),
        "duration_sec": round(duration, 1),
        "publish_time": int(found.get("create_time") or 0),
        "images": images,
        "video_urls": video_urls,
        "share_url": canonical,
        "request_url": request_url,
        "is_cooperation": coop["is_cooperation"],
        "co_creators": coop["co_creators"],
        "co_creator_nums": coop["co_creator_nums"],
        "cooperation_tag": coop["cooperation_tag"],
    }


def _clean_title(desc):
    s = str(desc or "").strip()
    if not s:
        return ""
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"复制此链接.*$", "", s, flags=re.S)
    s = re.sub(r"打开(?:Dou音|抖音)搜索.*$", "", s, flags=re.S)
    s = re.sub(r"[ \t]+", " ", s).strip(" \n\r\t-:_/")
    return s.strip()
