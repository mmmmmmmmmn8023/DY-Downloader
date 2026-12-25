# -*- coding: utf-8 -*-
"""抖音直播取流 worker 子进程。

stdin:
    {"action": "resolve", "url": "https://live.douyin.com/646041702694"}
stdout:
    成功 {"ok": true, "stream_url": "...", "title": "...", "author": "...", "room_id": "..."}
    失败 {"ok": false, "error": "..."}

由 dy/live/manager.py 通过 browser python（Playwright 环境）启动；只向 stdout 输出单个 JSON。
拿到流地址后尽快输出，不调用 browser.close()（Playwright 关闭浏览器可能很慢），
直接 os._exit(0)，由父进程 killpg 清理整个进程组。
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import signal
import sys
import time
import urllib.parse

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0"
)
LAUNCH_ARGS = ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]
VIEWPORT = {"width": 1440, "height": 900}

OVERALL_TIMEOUT = 30.0          # 总超时（秒）
META_WAIT_AFTER_STREAM = 8.0    # 拿到流地址后等待标题/作者的最长时间
M3U8_GRACE = 1.5                # 仅捕获到 m3u8 时短暂等待 FLV
REQUEST_FALLBACK_GRACE = 1.2    # 仅捕获到 request（无 response）时的等待

_GENERIC_TITLES = (
    "抖音直播",
    "抖音直播电脑版",
    "抖音",
)
_ROOM_TITLE_RE = re.compile(r"^(?P<author>[^\-_|]{1,80}?)的抖音直播(?:间)?")
_NICKNAME_RE = re.compile(r'nickname\\*"\s*:\s*\\*"([^"\\]{1,80})\\*"')
_NICKNAME_QUOT_RE = re.compile(r'nickname&quot;:&quot;([^&]{1,80})&quot;')
_TITLE_SUFFIX_RE = re.compile(r"\s*(?:[-_|]\s*)+抖音直播.*$")


def _safe_error(exc):
    text = str(exc).replace("\x00", " ").strip()
    # 去掉可能出现的带签名 URL 查询串
    text = re.sub(r"(https?://[^\s?]+)\?[^\s]+", r"\1?<redacted>", text)
    return (text or exc.__class__.__name__)[:300]


def _room_id_from_url(url):
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
        if parsed.scheme and parsed.netloc:
            host = (parsed.hostname or "").lower()
            if host == "live.douyin.com" or host.endswith(".live.douyin.com"):
                m = re.match(r"^/(\d+)(?:/|$)", parsed.path or "")
                if m:
                    return m.group(1)
        return ""
    except Exception:
        return ""


def _is_stream_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if path.endswith(".flv"):
        if ("douyincdn.com" in host or "pull-flv" in host or "pull-flv" in path
                or "pull-flv" in url.lower()):
            return "flv"
    if path.endswith(".m3u8"):
        if ("douyincdn.com" in host or "douyin" in host or "pull" in host
                or host.startswith("live-") or "live" in host):
            return "m3u8"
    return None


def _parse_room_title(raw_title):
    """从「XXX的抖音直播间 - 抖音直播」提取 (标题, 作者)；无法识别返回 (None, None)。"""
    t = re.sub(r"\s+", " ", str(raw_title or "")).strip()
    if not t or "抖音直播" not in t:
        return None, None
    if t.startswith("抖音直播") or t in _GENERIC_TITLES:
        return None, None
    m = _ROOM_TITLE_RE.match(t)
    if not m:
        return None, None
    author = m.group("author").strip()
    if not author or author in ("抖音", "抖音直播"):
        return None, None
    title = _TITLE_SUFFIX_RE.sub("", t).strip()
    if not title:
        title = "%s的抖音直播间" % author
    return title[:120], author[:80]


def _extract_author_from_html(html):
    if not html:
        return ""
    try:
        text = html_lib.unescape(html)
    except Exception:
        text = html
    candidates = []
    # 优先 anchorInfo / data-anchor-info 附近
    for m in re.finditer(r"anchorInfo\",?\{|data-anchor-info=|anchorInfo", text):
        snippet = text[m.start():m.start() + 4000]
        for nm in _NICKNAME_RE.finditer(snippet):
            candidates.append(nm.group(1))
    for nm in _NICKNAME_RE.finditer(text):
        candidates.append(nm.group(1))
    for nm in _NICKNAME_QUOT_RE.finditer(html or ""):
        candidates.append(nm.group(1))
    bad = {"", "$undefined", "undefined", "null", "None", "抖音", "抖音直播"}
    for cand in candidates:
        cand = html_lib.unescape(cand).strip()
        if not cand or cand in bad or len(cand) > 80:
            continue
        if "\n" in cand or "\r" in cand:
            continue
        return cand[:80]
    return ""


class _Deadline(Exception):
    pass


def _on_stream_response(resp, state):
    try:
        url = resp.url
        kind = _is_stream_url(url)
        if not kind:
            return
        status = int(getattr(resp, "status", 0) or 0)
        if status not in (200, 206):
            return
        now = time.monotonic()
        if kind == "flv":
            if not state.get("flv"):
                state["flv"] = url
            state["flv_at"] = now
        else:
            if not state.get("m3u8"):
                state["m3u8"] = url
                state["m3u8_at"] = now
    except Exception:
        return


def _on_stream_request(req, state):
    try:
        url = req.url
        kind = _is_stream_url(url)
        if not kind:
            return
        if kind == "flv":
            if not state.get("req_flv"):
                state["req_flv"] = url
                state["req_flv_at"] = time.monotonic()
        else:
            if not state.get("req_m3u8"):
                state["req_m3u8"] = url
                state["req_m3u8_at"] = time.monotonic()
    except Exception:
        return


def _pick_stream(state, now):
    if state.get("flv"):
        return state["flv"]
    if state.get("m3u8") and (now - state.get("m3u8_at", now)) >= M3U8_GRACE:
        return state["m3u8"]
    # 只有 request、没有 response（极少数情况）才兜底
    if (not state.get("m3u8")) and state.get("req_flv") and (
            now - state.get("req_flv_at", now)) >= REQUEST_FALLBACK_GRACE:
        return state["req_flv"]
    if state.get("req_m3u8") and (now - state.get("req_m3u8_at", now)) >= REQUEST_FALLBACK_GRACE:
        return state["req_m3u8"]
    return None


def _result_from_state(state, stream_url):
    room_id = state.get("room_id") or ""
    title = state.get("title") or ""
    author = state.get("author") or ""
    if not title and author:
        title = "%s的抖音直播间" % author
    return {
        "ok": True,
        "stream_url": stream_url,
        "title": title,
        "author": author,
        "room_id": room_id,
    }


def _resolve_inner(url, state):
    from playwright.sync_api import sync_playwright

    room_id = _room_id_from_url(url)
    state["room_id"] = room_id
    deadline = time.monotonic() + OVERALL_TIMEOUT

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=LAUNCH_ARGS)
        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport=VIEWPORT,
            locale="zh-CN",
        )
        page = context.new_page()
        page.on("response", lambda r: _on_stream_response(r, state))
        page.on("request", lambda r: _on_stream_request(r, state))

        goto_timeout = max(1.0, min(20.0, deadline - time.monotonic() - 0.5))
        try:
            page.goto(url, wait_until="commit", timeout=int(goto_timeout * 1000))
        except Exception:
            # 即使 goto 超时/被打断，事件里也可能已经捕获到流
            pass

        stream_url = None
        while time.monotonic() < deadline:
            now = time.monotonic()
            stream_url = _pick_stream(state, now)
            if stream_url:
                break
            try:
                page.wait_for_timeout(200)
            except Exception:
                time.sleep(0.2)

        if not stream_url:
            # 最后再检查一次（可能只有 request 候选）
            now = time.monotonic()
            stream_url = _pick_stream(state, now)
            if not stream_url:
                m3u8 = state.get("m3u8") or state.get("req_m3u8")
                if m3u8:
                    stream_url = m3u8
        if not stream_url:
            raise RuntimeError("未捕获到直播流地址（可能未开播、已下播或受访问限制）")

        state["stream_url"] = stream_url

        meta_deadline = min(deadline, time.monotonic() + META_WAIT_AFTER_STREAM)
        last_content_at = 0.0
        while True:
            now = time.monotonic()
            title = ""
            try:
                title = page.title() or ""
            except Exception:
                title = ""
            parsed_title, author = _parse_room_title(title)
            if author:
                state["title"] = parsed_title or ("%s的抖音直播间" % author)
                state["author"] = author
                break
            if now >= meta_deadline:
                break
            if now - last_content_at >= 1.0:
                last_content_at = now
                try:
                    content = page.content()
                except Exception:
                    content = ""
                found = _extract_author_from_html(content)
                if found:
                    state["author"] = found
                    state["title"] = "%s的抖音直播间" % found
                    break
            try:
                page.wait_for_timeout(200)
            except Exception:
                time.sleep(0.2)

        return _result_from_state(state, stream_url)


def resolve(req):
    """执行一次取流；返回可 JSON 序列化的 dict。"""
    if not isinstance(req, dict):
        return {"ok": False, "error": "请求格式无效"}
    action = str(req.get("action") or "")
    if action != "resolve":
        return {"ok": False, "error": "未知操作：%s" % (action[:30] or "空")}
    url = str(req.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "缺少直播间链接"}
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or (
            host != "live.douyin.com" and not host.endswith(".live.douyin.com")):
        return {"ok": False, "error": "仅支持 live.douyin.com 的直播间链接"}

    state = {}
    old_handler = None
    try:
        old_handler = signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, OVERALL_TIMEOUT + 2.0)
    except Exception:
        old_handler = None
    try:
        return _resolve_inner(url, state)
    except _Deadline:
        if state.get("stream_url"):
            return _result_from_state(state, state["stream_url"])
        return {"ok": False, "error": "解析直播流超时"}
    except Exception as exc:
        if state.get("stream_url"):
            # 已经拿到流地址，元数据失败不影响录制
            return _result_from_state(state, state["stream_url"])
        msg = _safe_error(exc)
        if "Executable doesn't exist" in msg or "playwright install" in msg:
            msg = "浏览器内核不可用，请检查 Playwright 浏览器目录配置"
        return {"ok": False, "error": "解析直播流失败：%s" % msg}
    finally:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
            if old_handler is not None:
                signal.signal(signal.SIGALRM, old_handler)
        except Exception:
            pass


def _on_alarm(signum, frame):
    raise _Deadline()


def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    try:
        sys.stdout.flush()
    except Exception:
        pass


def main():
    req = None
    try:
        raw = sys.stdin.read()
        req = json.loads(raw) if raw and raw.strip() else {}
    except Exception:
        _emit({"ok": False, "error": "输入 JSON 无效"})
        os._exit(0)
    try:
        result = resolve(req)
    except Exception as exc:
        result = {"ok": False, "error": _safe_error(exc)}
    _emit(result)
    os._exit(0)


if __name__ == "__main__":
    main()
