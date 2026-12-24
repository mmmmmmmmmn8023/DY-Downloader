# -*- coding: utf-8 -*-
"""抖音浏览器辅助工作进程（独立子进程）。

从 stdin 读取一个 JSON job，向 stdout 输出一个 JSON 结果后立即 os._exit(0)。
只依赖标准库与 Playwright，不 import 项目内其它模块，可由独立的 Playwright
虚拟环境 Python 运行（见 webclient._browser_python）。

支持 action:
  - user_posts   {action, sec_uid, cursor=0, count=18, cookie="", include_user=False}
  - user_bundle  {action, sec_uid, cursor=0, count=18, cookie=""}  (user_posts + 用户信息)
  - user_profile {action, sec_uid, cookie=""}
  - check_cookie {action, cookie}

stdout 只输出一行 JSON（UTF-8），不打印 Cookie 或任何日志。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0")
VIEWPORT = {"width": 1440, "height": 900}
LAUNCH_ARGS = ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
               "--blink-settings=imagesEnabled=false"]
SEC_UID_RE = re.compile(r"^[A-Za-z0-9_-]{8,200}$")
MAX_COOKIE_LEN = 16384

POSTS_DEADLINE = 72.0
PROFILE_DEADLINE = 68.0
COOKIE_DEADLINE = 55.0
SELF_DEADLINE = 72.0

# 在页面上下文里 fetch，由页面自身 JS 自动附加 Argus 签名（a_bogus 等）。
FETCH_JS = """async ({url, timeout, method, body, headers}) => {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const opts = {credentials: 'include', signal: ctrl.signal};
    if (method) opts.method = method;
    if (headers) opts.headers = headers;
    if (body !== undefined && body !== null) opts.body = body;
    const r = await fetch(url, opts);
    const text = await r.text();
    return {status: r.status, text: text};
  } catch (e) {
    return {status: 0, error: String(e)};
  } finally {
    clearTimeout(timer);
  }
}"""


def _short(value, limit=300):
    text = str(value if value is not None else "")
    text = text.replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _to_int(value, default=0):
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


def _emit(result):
    """输出一行 JSON 并立即退出（避免 Playwright 关闭阶段卡住）。"""
    try:
        data = json.dumps(result, ensure_ascii=False).encode("utf-8") + b"\n"
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except Exception:
        pass
    os._exit(0)


def _parse_cookie_header(text):
    """把原始 Cookie 头字符串解析为 Playwright add_cookies 的 cookie 列表。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    cookies = []
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or name.startswith("$"):
            continue
        if any(ch in name for ch in "\r\n\t ") or any(ch in value for ch in "\r\n"):
            continue
        cookies.append({"name": name, "value": value, "url": "https://www.douyin.com"})
        if len(cookies) >= 300:
            break
    return cookies


def _inject_cookies(context, cookies):
    if not cookies:
        return
    try:
        context.add_cookies(cookies)
        return
    except Exception:
        pass
    # 某个 Cookie 字段异常时逐个注入，跳过非法项
    for cookie in cookies:
        try:
            context.add_cookies([cookie])
        except Exception:
            continue


def _route_light(route):
    """抓取 API 不需要图片/音视频/字体，拦截掉以降低内存与页面卡住概率。"""
    try:
        if route.request.resource_type in ("image", "media", "font"):
            route.abort()
        else:
            route.continue_()
    except Exception:
        try:
            route.continue_()
        except Exception:
            pass


def _scrub(text, secret_values):
    out = str(text if text is not None else "")
    for secret in secret_values:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "***")
    return out


def _cookie_secrets(job):
    raw = str(job.get("cookie") or "")
    secrets = []
    if raw:
        secrets.append(raw)
        for part in raw.split(";"):
            part = part.strip()
            if "=" in part:
                value = part.split("=", 1)[1].strip()
                if len(value) >= 4:
                    secrets.append(value)
    return secrets


def _sleep(seconds):
    try:
        time.sleep(float(seconds))
    except Exception:
        pass


def _goto(page, url, timeout_ms):
    timeout_ms = max(3000, int(timeout_ms))
    try:
        # 抖音页面会一直加载埋点/长连接，等 domcontentloaded 可能阻塞二三十秒；
        # 只要文档提交后页面 JS 已开始执行即可，后面再固定等待让页面初始化。
        page.goto(url, wait_until="commit", timeout=min(timeout_ms, 15000))
        return True
    except Exception:
        # 超时/部分加载时页面可能已经可用，交由后续 fetch 判定；完全失败再重试
        try:
            return page.url.startswith("https://www.douyin.com/")
        except Exception:
            return False


def _page_fetch(page, path, timeout_ms, method=None, body=None, headers=None):
    """在页面上下文 fetch 并解析 JSON；返回 (data_or_None, error_message)。"""
    timeout_ms = max(1500, int(timeout_ms))
    try:
        payload = {"url": path, "timeout": timeout_ms}
        if method:
            payload["method"] = method
        if body is not None:
            payload["body"] = body
        if headers:
            payload["headers"] = headers
        res = page.evaluate(FETCH_JS, payload)
    except Exception as e:
        return None, "页面请求异常：%s" % _short(e, 160)
    if not isinstance(res, dict):
        return None, "页面请求返回格式异常"
    if res.get("error"):
        return None, "页面请求失败：%s" % _short(res.get("error"), 160)
    status = _to_int(res.get("status"), 0)
    text = res.get("text")
    if status != 200:
        return None, "接口返回 HTTP %s" % status
    if not text or not str(text).strip():
        return None, "接口返回为空"
    try:
        data = json.loads(text)
    except Exception:
        return None, "接口返回内容不是 JSON"
    if not isinstance(data, dict):
        return None, "接口返回 JSON 结构异常"
    return data, ""


def _profile_api_path(sec_uid):
    return ("/aweme/v1/web/user/profile/other/?device_platform=webapp&aid=6383"
            "&channel=channel_pc_web&sec_user_id=" + urllib.parse.quote(sec_uid, safe=""))


def _posts_api_path(sec_uid, cursor, count):
    return ("/aweme/v1/web/aweme/post/?device_platform=webapp&aid=6383"
            "&channel=channel_pc_web&sec_user_id=" + urllib.parse.quote(sec_uid, safe="")
            + "&max_cursor=%d&count=%d" % (int(cursor), int(count)))


def _profile_from(data):
    """从 profile/other 响应提取 user 对象；返回 (user_or_None, error_message)。"""
    if not isinstance(data, dict):
        return None, "接口返回 JSON 结构异常"
    code = data.get("status_code")
    user = data.get("user")
    if code == 0 and isinstance(user, dict) and user:
        return user, ""
    msg = _short(data.get("status_msg"), 80)
    if code not in (0, None):
        return None, "接口返回 status_code=%s%s" % (code, ("（%s）" % msg) if msg else "")
    return None, "接口未返回用户信息"


def _posts_from(data):
    """解析作品列表响应；返回 (valid, items, next_cursor, has_more, error)。"""
    if not isinstance(data, dict):
        return False, [], 0, False, "接口返回 JSON 结构异常"
    code = data.get("status_code")
    items = data.get("aweme_list")
    has_more = bool(_to_int(data.get("has_more"), 0))
    next_cursor = _to_int(data.get("max_cursor"), 0)
    if code != 0:
        msg = _short(data.get("status_msg"), 80)
        return False, [], 0, False, "接口返回 status_code=%s%s" % (code, ("（%s）" % msg) if msg else "")
    if not isinstance(items, list):
        return False, [], 0, False, "接口未返回作品列表"
    # 空列表但 has_more 仍为真，通常是风控/未就绪，值得重试
    if not items and has_more:
        return False, [], 0, False, "接口返回空作品列表（可能被风控）"
    return True, items, next_cursor, has_more, ""


def _clean_url_list(value, limit=3):
    if isinstance(value, dict):
        value = value.get("url_list") or []
    out = []
    if isinstance(value, list):
        for u in value:
            if isinstance(u, str) and u and u not in out:
                out.append(u)
                if len(out) >= limit:
                    break
    return out


def _slim_profile(user):
    """只保留页面展示需要的用户字段（头像/昵称/统计），避免把整包用户数据回传。"""
    if not isinstance(user, dict):
        return {}
    out = {}
    for k in ("sec_uid", "uid", "nickname", "unique_id", "signature",
              "aweme_count", "following_count", "follower_count",
              "total_favorited", "favoriting_count", "favorite_permission",
              "live_status", "room_id", "room_id_str"):
        if k in user:
            out[k] = user.get(k)
    for k in ("avatar_larger", "avatar_medium", "avatar_thumb",
              "avatar_300x300", "avatar_168x168"):
        urls = _clean_url_list(user.get(k), 2)
        if urls:
            out[k] = {"url_list": urls}
    return out


def _collect_count_value(value):
    """兼容 user_collect_count 的 dict / int 两种响应结构。"""
    if isinstance(value, dict):
        total = 0
        for it in (value.get("collect_count_list") or []):
            if isinstance(it, dict):
                total += max(0, _to_int(it.get("collect_count"), 0))
        return total
    return max(0, _to_int(value, 0))


def _slim_aweme(raw):
    """裁剪点赞/收藏接口返回的 aweme 对象，保留 normalize_item 所需字段。"""
    if not isinstance(raw, dict):
        return {}
    author = _slim_profile(raw.get("author") if isinstance(raw.get("author"), dict) else {})
    video_raw = raw.get("video") if isinstance(raw.get("video"), dict) else {}
    video = {}
    for k in ("cover", "origin_cover", "dynamic_cover", "raw_cover",
              "play_addr", "download_addr", "play_addr_h264", "play_addr_265"):
        urls = _clean_url_list(video_raw.get(k), 3)
        if urls:
            video[k] = {"url_list": urls}
    video["duration"] = video_raw.get("duration") or raw.get("duration") or 0
    images = []
    raw_images = raw.get("images")
    if isinstance(raw_images, list):
        for im in raw_images:
            if not isinstance(im, dict):
                continue
            item = {
                "url_list": _clean_url_list(im.get("url_list"), 3),
                "download_url_list": _clean_url_list(im.get("download_url_list"), 3),
            }
            if item["url_list"] or item["download_url_list"]:
                images.append(item)
    return {
        "aweme_id": raw.get("aweme_id") or raw.get("id"),
        "desc": raw.get("desc") or raw.get("title") or "",
        "create_time": raw.get("create_time") or 0,
        "author": author,
        "video": video,
        "images": images,
    }


_SELF_PROFILE_PATH = ("/aweme/v1/web/user/profile/self/?device_platform=webapp"
                      "&aid=6383&channel=channel_pc_web")


def _self_profile_api(page, deadline):
    """获取当前登录账号资料；返回 (profile_or_None, error_message, not_logged_in)。"""
    last_err = "未知错误"
    for attempt in range(2):
        remain = deadline - time.monotonic()
        if remain < 3:
            break
        data, err = _page_fetch(
            page, _SELF_PROFILE_PATH,
            min(15000, max(3000, int(remain * 1000))))
        if data is not None:
            code = data.get("status_code")
            user = data.get("user")
            if code == 0 and isinstance(user, dict) and user:
                prof = _slim_profile(user)
                prof["favoriting_count"] = _to_int(user.get("favoriting_count"), 0)
                prof["user_collect_count"] = _collect_count_value(
                    data.get("user_collect_count"))
                prof["user_watchlater_count"] = _to_int(data.get("user_watchlater_count"), 0)
                return prof, "", False
            msg = _short(data.get("status_msg"), 80)
            if code == 8 or "未登录" in msg:
                return None, "Cookie 无效或已过期", True
            last_err = "接口返回 status_code=%s%s" % (code, ("（%s）" % msg) if msg else "")
        else:
            last_err = err
        if attempt == 0:
            _sleep(2.5)
    return None, last_err, False


def _self_profile_action(page, deadline):
    _goto(page, "https://www.douyin.com/", 20000)
    _sleep(3.0)
    prof, err, not_login = _self_profile_api(page, deadline)
    if prof is None:
        return {"ok": False, "error": "获取我的抖音信息失败：%s" % err, "not_logged_in": not_login}
    return {"ok": True, "profile": prof}


def _self_list_path(sec_uid, cursor, count):
    return ("/aweme/v1/web/aweme/favorite/?device_platform=webapp&aid=6383"
            "&channel=channel_pc_web&sec_user_id=" + urllib.parse.quote(sec_uid, safe="")
            + "&max_cursor=%d&min_cursor=0&whale_cut_token=&cut_version=1"
              "&count=%d&publish_video_strategy_type=2&version_code=170400&version_name=17.4.0"
            % (int(cursor), int(count)))


_FAVORITES_PATH = ("/aweme/v1/web/aweme/listcollection/?device_platform=webapp&aid=6383"
                   "&channel=channel_pc_web&publish_video_strategy_type=2"
                   "&version_code=170400&version_name=17.4.0")


def _self_list_action(job, page, deadline):
    kind = str(job.get("kind") or "likes")
    if kind not in ("likes", "favorites"):
        return {"ok": False, "error": "无效的列表类型"}
    cursor = max(0, _to_int(job.get("cursor"), 0))
    count = max(1, min(50, _to_int(job.get("count"), 18) or 18))
    _goto(page, "https://www.douyin.com/", 20000)
    _sleep(3.0)
    sec_uid = str(job.get("sec_uid") or "").strip()
    if sec_uid and not SEC_UID_RE.match(sec_uid):
        sec_uid = ""
    not_login = False
    if not sec_uid:
        prof, err, not_login = _self_profile_api(page, deadline)
        if prof is None:
            return {"ok": False, "error": err or "Cookie 无效或未登录抖音",
                    "not_logged_in": not_login}
        sec_uid = str(prof.get("sec_uid") or "")
    if not sec_uid:
        return {"ok": False, "error": "未获取到当前账号 sec_uid"}
    last_err = "未知错误"
    for attempt in range(3):
        remain = deadline - time.monotonic()
        if remain < 4:
            break
        timeout_ms = min(30000, max(6000, int(remain * 1000)))
        if kind == "likes":
            data, err2 = _page_fetch(page, _self_list_path(sec_uid, cursor, count), timeout_ms)
        else:
            data, err2 = _page_fetch(
                page, _FAVORITES_PATH, timeout_ms,
                method="POST",
                body="count=%d&cursor=%d" % (count, cursor),
                headers={"Content-Type": "application/x-www-form-urlencoded"})
        if data is not None:
            code = data.get("status_code")
            msg = _short(data.get("status_msg"), 80)
            if code not in (0, None):
                if code == 8 or "未登录" in msg:
                    return {"ok": False, "error": "Cookie 无效或已过期", "not_logged_in": True}
                last_err = "接口返回 status_code=%s%s" % (code, ("（%s）" % msg) if msg else "")
            else:
                items = data.get("aweme_list")
                if not isinstance(items, list):
                    last_err = "接口未返回%s列表" % ("点赞" if kind == "likes" else "收藏")
                else:
                    has_more = bool(_to_int(data.get("has_more"), 0))
                    if not items and has_more:
                        last_err = "接口返回空列表（可能被风控）"
                        if attempt < 2:
                            _sleep(2.5 if attempt == 0 else 3.5)
                            continue
                        return {"ok": False,
                                "error": "获取我的%s失败：%s" % (
                                    "点赞" if kind == "likes" else "收藏", last_err)}
                    if kind == "likes":
                        next_cursor = _to_int(data.get("max_cursor"), cursor)
                    else:
                        next_cursor = _to_int(
                            data.get("cursor", data.get("max_cursor")), 0)
                    return {
                        "ok": True,
                        "kind": kind,
                        "items": [_slim_aweme(x) for x in items if isinstance(x, dict)],
                        "cursor": next_cursor,
                        "has_more": has_more,
                    }
        else:
            last_err = err2
        if attempt == 0:
            _sleep(2.0)
        elif attempt == 1:
            _sleep(3.0)
    return {"ok": False,
            "error": "获取我的%s失败：%s" % ("点赞" if kind == "likes" else "收藏", last_err)}


def _dom_nickname(page):
    try:
        title = str(page.title() or "").strip()
    except Exception:
        return ""
    m = re.match(r"^(.+?)的抖音(?:$|\s|-|—)", title)
    if m:
        return m.group(1).strip()[:80]
    return ""


def _user_profile(job, page, deadline):
    sec_uid = str(job.get("sec_uid") or "").strip()
    if not SEC_UID_RE.match(sec_uid):
        return {"ok": False, "error": "无效的用户 sec_uid"}
    page_url = "https://www.douyin.com/user/" + urllib.parse.quote(sec_uid, safe="")
    _goto(page, page_url, 25000)
    _sleep(4.5)
    last_err = "未知错误"
    for attempt in range(3):
        remain = deadline - time.monotonic()
        if remain < 2:
            break
        data, err = _page_fetch(
            page, _profile_api_path(sec_uid),
            min(15000, max(3000, int(remain * 1000))))
        if data is not None:
            user, perr = _profile_from(data)
            if user is not None:
                return {"ok": True, "user": user}
            last_err = perr
        else:
            last_err = err
        if attempt == 0:
            _sleep(3.0)
        elif attempt == 1:
            remain = deadline - time.monotonic()
            if remain > 8:
                _goto(page, page_url, min(20000, max(3000, int((remain - 5) * 1000))))
                _sleep(4.0)
            else:
                break
    # DOM 兜底：至少拿到昵称
    nick = _dom_nickname(page)
    if nick:
        return {
            "ok": True,
            "user": {
                "sec_uid": sec_uid,
                "uid": "",
                "nickname": nick,
                "signature": "",
                "avatar_larger": {},
                "avatar_thumb": {},
                "aweme_count": 0,
                "following_count": 0,
                "follower_count": 0,
                "total_favorited": 0,
                "live_status": 0,
                "room_id": 0,
            },
            "partial": True,
        }
    return {"ok": False, "error": "获取用户信息失败：%s" % last_err}


def _user_posts(job, page, deadline, include_user):
    sec_uid = str(job.get("sec_uid") or "").strip()
    if not SEC_UID_RE.match(sec_uid):
        return {"ok": False, "error": "无效的用户 sec_uid"}
    cursor = max(0, _to_int(job.get("cursor"), 0))
    count = _to_int(job.get("count"), 18)
    count = max(1, min(50, count))
    page_url = "https://www.douyin.com/user/" + urllib.parse.quote(sec_uid, safe="")
    _goto(page, page_url, 25000)
    _sleep(4.5)

    user_raw = None
    if include_user:
        for attempt in range(2):
            if attempt > 0:
                if deadline - time.monotonic() < 6:
                    break
                _sleep(3.0)
            remain = deadline - time.monotonic()
            if remain < 4:
                break
            data, _err = _page_fetch(
                page, _profile_api_path(sec_uid),
                min(12000, max(3000, int(remain * 1000))))
            if data is not None:
                user, _perr = _profile_from(data)
                if user is not None:
                    user_raw = user
                    break

    last_err = "未知错误"
    for attempt in range(3):
        remain = deadline - time.monotonic()
        if remain < 2:
            break
        data, err = _page_fetch(
            page, _posts_api_path(sec_uid, cursor, count),
            min(15000, max(3000, int(remain * 1000))))
        if data is not None:
            # 翻页到末尾时接口可能只返回 {"status_code":0}（无 aweme_list）；
            # 第一页出现这种响应才视为异常，后续页直接按「没有更多」处理。
            if cursor > 0 and "aweme_list" not in data and data.get("status_code") == 0:
                return {
                    "ok": True,
                    "status_code": 0,
                    "items": [],
                    "cursor": 0,
                    "has_more": False,
                    "user": user_raw if include_user else None,
                }
            valid, items, next_cursor, has_more, perr = _posts_from(data)
            if valid:
                return {
                    "ok": True,
                    "status_code": _to_int(data.get("status_code"), 0),
                    "items": items,
                    "cursor": next_cursor,
                    "has_more": has_more,
                    "user": user_raw if include_user else None,
                }
            last_err = perr
        else:
            last_err = err
        if attempt == 0:
            _sleep(3.0)
        elif attempt == 1:
            remain = deadline - time.monotonic()
            if remain > 8:
                _goto(page, page_url, min(20000, max(3000, int((remain - 5) * 1000))))
                _sleep(4.0)
            else:
                break
    return {"ok": False, "error": "获取用户作品失败：%s" % last_err}


def _check_cookie(page, deadline):
    base = "https://www.douyin.com/"
    _goto(page, base, 20000)
    _sleep(3.0)
    api = ("/aweme/v1/web/user/profile/self/?device_platform=webapp&aid=6383"
           "&channel=channel_pc_web")
    last_err = "未知错误"
    for attempt in range(3):
        remain = deadline - time.monotonic()
        if remain < 2:
            break
        data, err = _page_fetch(
            page, api, min(12000, max(3000, int(remain * 1000))))
        if data is not None:
            code = data.get("status_code")
            user = data.get("user")
            msg = _short(data.get("status_msg"), 80)
            if code == 0 and isinstance(user, dict) and user:
                prof = _slim_profile(user)
                prof["favoriting_count"] = _to_int(user.get("favoriting_count"), 0)
                prof["user_collect_count"] = _collect_count_value(
                    data.get("user_collect_count"))
                prof["user_watchlater_count"] = _to_int(
                    data.get("user_watchlater_count"), 0)
                return {"ok": True, "valid": True,
                        "message": "Cookie 有效，登录状态正常",
                        "profile": prof}
            if code == 0:
                return {"ok": True, "valid": False,
                        "message": "Cookie 无效或已过期（未获取到登录用户）"}
            if code == 8 or "未登录" in msg:
                return {"ok": True, "valid": False,
                        "message": "Cookie 无效或已过期" + ("（%s）" % msg if msg else "")}
            last_err = "接口返回 status_code=%s%s" % (code, ("（%s）" % msg) if msg else "")
        else:
            last_err = err
        if attempt == 0:
            _sleep(3.0)
        elif attempt == 1:
            remain = deadline - time.monotonic()
            if remain > 8:
                _goto(page, base, min(15000, max(3000, int((remain - 4) * 1000))))
                _sleep(3.0)
            else:
                break
    return {"ok": False, "error": "Cookie 校验失败：%s" % last_err}


def run_job(job):
    if not isinstance(job, dict):
        return {"ok": False, "error": "任务格式不正确"}
    action = str(job.get("action") or "").strip()
    if action not in ("user_posts", "user_bundle", "user_profile", "check_cookie",
                      "self_profile", "self_list"):
        return {"ok": False, "error": "未知的浏览器动作：%s" % _short(action, 40)}
    cookie_text = str(job.get("cookie") or "")
    if len(cookie_text) > MAX_COOKIE_LEN:
        return {"ok": False, "error": "Cookie 过长"}
    cookies = _parse_cookie_header(cookie_text)
    if action == "check_cookie" and not cookies:
        return {"ok": True, "valid": False, "message": "Cookie 为空或格式不正确"}

    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        return {"ok": False, "error": "浏览器环境不可用（Playwright 未安装）：%s" % type(e).__name__}

    deadline = time.monotonic() + {
        "check_cookie": COOKIE_DEADLINE,
        "user_profile": PROFILE_DEADLINE,
        "self_profile": SELF_DEADLINE,
        "self_list": SELF_DEADLINE,
    }.get(action, POSTS_DEADLINE)

    try:
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True, args=list(LAUNCH_ARGS))
        context = browser.new_context(
            user_agent=UA,
            locale="zh-CN",
            viewport=dict(VIEWPORT),
            timezone_id="Asia/Shanghai",
        )
        try:
            context.route("**/*", _route_light)
        except Exception:
            pass
        _inject_cookies(context, cookies)
        page = context.new_page()
        page.set_default_timeout(15000)
        if action == "check_cookie":
            return _check_cookie(page, deadline)
        if action == "self_profile":
            return _self_profile_action(page, deadline)
        if action == "self_list":
            return _self_list_action(job, page, deadline)
        if action == "user_profile":
            return _user_profile(job, page, deadline)
        if action == "user_bundle":
            return _user_posts(job, page, deadline, include_user=True)
        return _user_posts(
            job, page, deadline,
            include_user=bool(job.get("include_user", False)))
    except Exception as e:
        return {"ok": False, "error": "浏览器执行异常：%s" % _short(e, 200)}


def main():
    job = {}
    try:
        raw = sys.stdin.buffer.read()
        job = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(job, dict):
            raise ValueError("job 不是 JSON 对象")
    except Exception as e:
        _emit({"ok": False, "error": "无效的任务输入：%s" % _short(e, 160)})
    try:
        result = run_job(job)
    except Exception as e:
        result = {"ok": False, "error": "浏览器执行异常：%s" % _short(e, 200)}
    secrets = _cookie_secrets(job)
    if isinstance(result, dict):
        for key in ("error", "message"):
            if key in result and isinstance(result[key], str):
                result[key] = _scrub(result[key], secrets)
    _emit(result)


if __name__ == "__main__":
    main()
