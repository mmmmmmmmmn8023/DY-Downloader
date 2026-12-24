# -*- coding: utf-8 -*-
"""抖音请求客户端（Phase 1：分享页解析，无 Cookie）。"""
from __future__ import annotations

import threading
import time

from curl_cffi import requests as cffi_requests

from . import links
from .parser import ParseError, parse_share_html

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

    def fetch_item(self, aweme_id, hint=None, source_url=""):
        """按作品 ID 获取详情；未知类型先试视频分享页，再试图文分享页。"""
        aid = str(aweme_id or "").strip()
        if not aid:
            raise ValueError("缺少作品 ID")
        kinds = [hint] if hint in ("video", "image") else ["video", "image"]
        last = None
        for kind in kinds:
            try:
                url, item = self._fetch_share_html(aid, kind)
                item["source_url"] = source_url or url
                item["final_url"] = source_url or url
                return item
            except ParseError as e:
                last = e
                continue
            except Exception as e:
                last = e
                break
        if isinstance(last, ParseError):
            raise RuntimeError(str(last))
        raise RuntimeError(str(last) if last else "获取作品失败")


def resolve_text(text, cfg=None, max_links=5):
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
                item = client.fetch_item(aid, hint=t.get("hint"), source_url=t.get("url") or t.get("final_url"))
                items.append(item)
            except Exception as e:
                errors.append("作品 %s 解析失败：%s" % (aid, str(e)[:140]))
    finally:
        client.close()
    return items, errors
