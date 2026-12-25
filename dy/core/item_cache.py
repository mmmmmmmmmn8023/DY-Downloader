# -*- coding: utf-8 -*-
"""作品解析结果短期内存缓存（LRU + TTL）。

用途：
- 手动解析（/api/resolve、作者作品接口、我的列表）拿到完整 item 后，
  点击下载时可直接复用，避免再次请求抖音详情接口；
- 仅缓存成功解析、含 aweme_id 的 dict；媒体直链过期时由下载器使用
  fresh 解析重新获取，不依赖本缓存。

缓存是进程内状态，默认 5 分钟、最多 256 条；读写均返回深拷贝，
避免下载线程修改 item 时影响缓存中的副本。
"""
from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict

TTL_SECONDS = 300.0
MAX_ENTRIES = 256

_LOCK = threading.Lock()
_CACHE = OrderedDict()  # aweme_id -> (stored_at, item)


def _aid(value):
    return str(value or "").strip()


def _purge_expired_locked(now):
    expired = [k for k, (ts, _item) in _CACHE.items()
               if now - float(ts or 0) > TTL_SECONDS]
    for key in expired:
        _CACHE.pop(key, None)


def get(aweme_id):
    """命中时返回缓存 item 的深拷贝，未命中/过期返回 None。"""
    aid = _aid(aweme_id)
    if not aid:
        return None
    now = time.time()
    with _LOCK:
        ent = _CACHE.get(aid)
        if not ent:
            return None
        ts, item = ent
        if now - float(ts or 0) > TTL_SECONDS:
            _CACHE.pop(aid, None)
            return None
        _CACHE.move_to_end(aid)
    try:
        return copy.deepcopy(item)
    except Exception:
        return None


def put(aweme_id, item):
    """写入缓存；非 dict 或缺少 aweme_id 时忽略。"""
    aid = _aid(aweme_id)
    if not aid or not isinstance(item, dict):
        return False
    try:
        snapshot = copy.deepcopy(item)
    except Exception:
        return False
    now = time.time()
    with _LOCK:
        _purge_expired_locked(now)
        _CACHE[aid] = (now, snapshot)
        _CACHE.move_to_end(aid)
        while len(_CACHE) > MAX_ENTRIES:
            _CACHE.popitem(last=False)
    return True


def clear():
    with _LOCK:
        _CACHE.clear()


def stats():
    now = time.time()
    with _LOCK:
        _purge_expired_locked(now)
        return {"entries": len(_CACHE), "ttl_seconds": TTL_SECONDS,
                "max_entries": MAX_ENTRIES}
