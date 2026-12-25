# -*- coding: utf-8 -*-
"""抖音请求客户端：优先签名详情接口，失败回退分享页解析。"""
from __future__ import annotations

import logging
import threading
import time

from curl_cffi import requests as cffi_requests

from ..core import item_cache
from . import links
from .parser import ParseError, parse_share_html

_logger = logging.getLogger("dydl.client")

UA = ("Mozilla/5.0 (Linux; Android 10; Pixel 4) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")

_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_UNTIL = 0.0


def cooldown_remaining():
    with _COOLDOWN_LOCK:
        return max(0.0, _COOLDOWN_UNTIL - time.time())


def _note_rate_limit(seconds=60):
    global _COOLDOWN_UNTIL
    with _COOLDOWN_LOCK:
        _COOLDOWN_UNTIL = max(_COOLDOWN_UNTIL, time.time() + seconds)


class DouyinClient:
    def __init__(self, proxy="", verify_tls=True, timeout=15, cookie=""):
        self.proxy = str(proxy or "").strip()
        self.verify_tls = bool(verify_tls)
        self.timeout = timeout
        self.cookie = str(cookie or "").strip()
        req_headers = {
            "User-Agent": UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if self.cookie:
            req_headers["Cookie"] = self.cookie
        self.session = cffi_requests.Session(
            impersonate="chrome",
            verify=self.verify_tls,
            headers=req_headers,
        )
        if self.proxy:
            self.session.proxies = {"http": self.proxy, "https": self.proxy}

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass

    def _fetch_share_html(self, aweme_id, kind):
        path = "note" if kind == "image" else "video"
        url = "https://www.iesdouyin.com/share/%s/%s/" % (path, aweme_id)
        rem = cooldown_remaining()
        if rem > 0:
            raise RuntimeError("抖音请求冷却中，请 %d 秒后重试" % int(rem))
        resp = None
        try:
            resp = self.session.get(url, timeout=self.timeout, headers={
                "Referer": "https://www.douyin.com/",
            })
            status = int(resp.status_code or 0)
            if status in (412, 429):
                _note_rate_limit(60)
                raise RuntimeError("抖音触发限流（HTTP %s），请稍后重试" % status)
            if status != 200:
                raise RuntimeError("分享页请求失败（HTTP %s）" % status)
            html = resp.text
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
        return url, parse_share_html(html, aweme_id=aweme_id, request_url=url)

    def _fetch_detail_api(self, aweme_id):
        """用登录 Cookie 的签名详情接口解析作品；返回统一 item。"""
        from .sign.signer import request_detail
        from .webclient import normalize_item

        status, data, _snippet = request_detail(
            aweme_id, cookie=self.cookie, timeout=self.timeout,
            proxy=self.proxy or None, verify=self.verify_tls)
        if status in (412, 429):
            _note_rate_limit(60)
            raise RuntimeError("详情接口触发限流（HTTP %s）" % status)
        if status != 200:
            raise RuntimeError("详情接口请求失败（HTTP %s）" % status)
        if not isinstance(data, dict):
            raise RuntimeError("详情接口返回非 JSON 数据")
        code = data.get("status_code")
        if code not in (0, None):
            msg = str(data.get("status_msg") or "").strip()
            if code == 8 or "未登录" in msg:
                raise RuntimeError("Cookie 无效或已过期")
            raise RuntimeError("详情接口返回 status_code=%s%s" % (
                code, ("（%s）" % msg[:60]) if msg else ""))
        detail = data.get("aweme_detail")
        if not isinstance(detail, dict) or not detail:
            raise RuntimeError("详情接口未返回作品数据")
        item = normalize_item(detail)
        got = str(item.get("aweme_id") or "").strip()
        if got and got != str(aweme_id):
            raise RuntimeError("详情接口返回作品 ID 不一致")
        if not got:
            item["aweme_id"] = str(aweme_id)
        if item.get("kind") not in ("video", "image"):
            raise ParseError("详情接口未返回可下载媒体", "no_media")
        if not (item.get("video_urls") or item.get("images")):
            raise ParseError("详情接口未返回可下载媒体", "no_media")
        return item

    def fetch_item(self, aweme_id, hint=None, source_url="", fresh=False):
        """按作品 ID 获取详情；优先复用短期缓存，否则签名详情接口，失败回退分享页。"""
        aid = str(aweme_id or "").strip()
        if not aid:
            raise ValueError("缺少作品 ID")
        if not fresh:
            cached = item_cache.get(aid)
            if cached and (cached.get("video_urls") or cached.get("images")):
                cached["source_url"] = (source_url or cached.get("source_url")
                                        or cached.get("share_url")
                                        or "https://www.iesdouyin.com/share/video/%s/" % aid)
                cached["final_url"] = cached["source_url"]
                _logger.debug("作品 %s 使用解析缓存", aid)
                return cached
        detail_err = None
        if self.cookie:
            try:
                item = self._fetch_detail_api(aid)
                item["source_url"] = (source_url or item.get("share_url")
                                      or "https://www.iesdouyin.com/share/video/%s/" % aid)
                item["final_url"] = item["source_url"]
                item_cache.put(aid, item)
                _logger.debug("作品 %s 使用详情接口解析成功", aid)
                return item
            except Exception as e:
                detail_err = e
                _logger.warning("作品 %s 详情接口解析失败，回退分享页：%s",
                                aid, str(e)[:160])
        kinds = [hint] if hint in ("video", "image") else ["video", "image"]
        last = None
        for kind in kinds:
            try:
                url, item = self._fetch_share_html(aid, kind)
                item["source_url"] = source_url or url
                item["final_url"] = source_url or url
                item_cache.put(aid, item)
                return item
            except ParseError as e:
                last = e
                continue
            except Exception as e:
                last = e
                break
        if isinstance(last, ParseError):
            raise RuntimeError(str(last))
        if last is None and detail_err is not None:
            raise RuntimeError(str(detail_err))
        raise RuntimeError(str(last) if last else "获取作品失败")


def resolve_text(text, cfg=None, max_links=5, fresh=False):
    """解析粘贴文本中的多个抖音链接 -> ({items, errors})。"""
    cfg = dict(cfg or {})
    proxy = str(cfg.get("proxy") or "").strip()
    targets, errors = links.resolve_input(text, proxy=proxy, max_links=max_links)
    if not targets:
        return [], errors
    client = DouyinClient(proxy=proxy, verify_tls=True,
                          cookie=str(cfg.get("douyin_cookie") or ""))
    items, errors = [], list(errors or [])
    seen = set()
    try:
        for t in targets:
            aid = t["aweme_id"]
            if aid in seen:
                continue
            seen.add(aid)
            try:
                item = client.fetch_item(aid, hint=t.get("hint"),
                                         source_url=t.get("url") or t.get("final_url"),
                                         fresh=fresh)
                items.append(item)
            except Exception as e:
                errors.append("作品 %s 解析失败：%s" % (aid, str(e)[:140]))
    finally:
        client.close()
    return items, errors
