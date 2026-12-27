# -*- coding: utf-8 -*-
"""抖音扫码登录 Playwright worker 子进程。

stdout 逐行输出 JSON 事件（父进程按行读取）：
  {"type":"qr","image":"<base64 PNG>","expires_in":56}
  {"type":"status","status":"scanned"|"confirmed","message":"..."}
  {"type":"success","cookie":"name=value; ..."}
  {"type":"expired","message":"..."}
  {"type":"error","error":"..."}

由 dy/douyin/qr_login.py 用 Playwright 环境的 Python 启动；
Cookie 只通过 stdout 交给父进程写入配置，不写日志、不打印到 stderr。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0"
)
LAUNCH_ARGS = [
    "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
    "--disable-extensions", "--disable-background-networking",
    "--no-first-run", "--disable-sync", "--mute-audio",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
]
# 小服务器优化：二维码从 get_qrcode 接口的 base64 获取，不需要完整样式/图片渲染
VIEWPORT = {"width": 1000, "height": 700}
LOGIN_URL = "https://www.douyin.com/user/self"
LOGIN_READY_TIMEOUT = 35.0   # 等待登录层/二维码
QR_HARD_TIMEOUT = 150.0      # 二维码生成后最长等待扫码时间
DEBUG_LOG = os.environ.get("DY_QR_DEBUG_LOG") or "/tmp/dyd_qr_debug.log"


def _debug(msg):
    """临时诊断日志：只记录事件/状态，不记录 Cookie 值。"""
    try:
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), str(msg)[:320]))
    except Exception:
        pass


def _emit(obj):
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _safe_error(exc):
    text = str(exc or "").replace("\r", " ").replace("\n", " ").strip()
    text = re.sub(r"(https?://[^\s?]+)\?[^\s]+", r"\1?<redacted>", text)
    return (text or exc.__class__.__name__)[:240]


def _cookie_header(context):
    """拼接抖音登录 Cookie 头（仅 douyin.com 域，同名优先 path=/）。"""
    try:
        cookies = context.cookies()
    except Exception:
        return ""
    picked = {}
    for c in cookies:
        try:
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            domain = str(c.get("domain") or "").lower().lstrip(".")
            path = str(c.get("path") or "/")
            if not name or not value:
                continue
            if not (domain == "douyin.com" or domain.endswith(".douyin.com")):
                continue
            if name not in picked or path == "/":
                picked[name] = value
        except Exception:
            continue
    if not picked:
        return ""
    return "; ".join("%s=%s" % (k, picked[k]) for k in picked)


def main():
    state = {"qr_seen": False, "expires_at": 0.0, "last_status": "new",
             "last_raw": "", "last_cookie_names": ""}
    _debug("worker_start")
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        _emit({"type": "error", "error": "服务端未安装 Playwright：%s" % _safe_error(e)})
        return
    with sync_playwright() as p:
        browser = None
        try:
            browser = p.chromium.launch(headless=True, args=LAUNCH_ARGS)
            _debug("browser_launched")
            context = browser.new_context(
                user_agent=USER_AGENT, viewport=VIEWPORT, locale="zh-CN",
                service_workers="block", reduced_motion="reduce")
            page = context.new_page()

            def route_block(route):
                try:
                    if route.request.resource_type in ("image", "media", "font", "stylesheet"):
                        route.abort()
                    else:
                        route.continue_()
                except Exception:
                    pass
            page.route("**/*", route_block)

            def on_response(resp):
                try:
                    url = resp.url
                except Exception:
                    return
                if "/passport/web/get_qrcode/" in url:
                    try:
                        data = resp.json() or {}
                    except Exception:
                        return
                    d = data.get("data") or {}
                    qr = str(d.get("qrcode") or "").strip()
                    err = d.get("error_code")
                    if not qr:
                        _emit({"type": "error", "error": "抖音返回空二维码%s" % (
                            ("（error_code=%s）" % err) if err is not None else "")})
                        return
                    now = time.time()
                    expires_in = 60
                    try:
                        exp = int(d.get("expire_time") or 0)
                        if exp > now:
                            expires_in = max(5, min(180, int(exp - now)))
                    except Exception:
                        pass
                    state["qr_seen"] = True
                    state["expires_at"] = now + expires_in
                    _debug("get_qrcode qr_len=%d expires_in=%d err=%s" % (len(qr), expires_in, err))
                    _emit({"type": "qr", "image": qr, "expires_in": expires_in})
                elif "/passport/web/check_qrconnect/" in url:
                    try:
                        data = resp.json() or {}
                    except Exception:
                        return
                    d = data.get("data") or {}
                    raw = str(d.get("status") or "").strip().lower()
                    er = d.get("error_code")
                    desc = str(d.get("description") or "").strip()
                    if raw != state["last_raw"] or er not in (0, None):
                        state["last_raw"] = raw
                        _debug("check_qrconnect raw=%s err=%s desc=%s keys=%s" % (
                            raw, er, desc[:100],
                            ",".join(sorted((d or {}).keys()))[:120]))
                    if er not in (0, None):
                        # 非零错误码（如 2046 安全验证/登录校验不通过）：明确报错，
                        # 不能静默忽略，否则前端会一直停在等待扫码。
                        msg = desc[:160] if desc else "抖音登录校验未通过"
                        _debug("check_qrconnect_fatal err=%s" % er)
                        _emit({"type": "error",
                               "error": "%s（error_code=%s）" % (msg, er)})
                        state["fatal"] = True
                        return
                    if raw in ("new", ""):
                        return
                    if any(x in raw for x in ("expire", "cancel", "invalid", "fail")):
                        _debug("check_qrconnect_expired raw=%s" % raw)
                        _emit({"type": "expired", "message": "二维码已失效，请点击刷新"})
                        state["fatal"] = True
                        return
                    st = "confirmed" if raw in (
                        "confirmed", "success", "confirm", "logined", "login") else "scanned"
                    if st != state["last_status"]:
                        state["last_status"] = st
                        _emit({
                            "type": "status",
                            "status": st,
                            "message": ("已扫码，请在手机上确认登录"
                                        if st == "scanned" else "已确认，正在完成登录"),
                        })

            page.on("response", on_response)
            try:
                page.goto(LOGIN_URL, wait_until="commit", timeout=25000)
                _debug("goto_done")
            except Exception:
                _debug("goto_error_or_timeout")
                pass

            start = time.time()
            clicked = False
            while time.time() - start < LOGIN_READY_TIMEOUT and not state["qr_seen"]:
                try:
                    page.wait_for_timeout(250)
                except Exception:
                    pass
                if not clicked and (time.time() - start) > 10:
                    try:
                        el = page.get_by_text("登录", exact=True).first
                        if el.count() > 0 and el.is_visible():
                            box = el.bounding_box()
                            if box:
                                page.mouse.click(box["x"] + box["width"] / 2,
                                                 box["y"] + box["height"] / 2)
                                clicked = True
                                _debug("fallback_click_login")
                    except Exception:
                        pass
            if not state["qr_seen"]:
                _emit({"type": "error", "error": "未能获取到抖音登录二维码，请稍后重试"})
                return

            hard_end = time.time() + QR_HARD_TIMEOUT
            while time.time() < hard_end:
                try:
                    page.wait_for_timeout(400)
                except Exception:
                    pass
                if state.get("fatal"):
                    return
                try:
                    names = {str(c.get("name") or "") for c in context.cookies()
                             if c.get("value")}
                except Exception:
                    names = set()
                key_names = sorted(n for n in names if n in (
                    "sessionid", "sessionid_ss", "sid_tt", "sid_guard",
                    "uid_tt", "UIFID", "ttwid", "passport_csrf_token"))
                sig = ",".join(key_names)
                if sig != state["last_cookie_names"]:
                    state["last_cookie_names"] = sig
                    _debug("cookie_key_names=%s total=%d" % (sig, len(names)))
                if "sessionid" in names or "sid_tt" in names:
                    try:
                        page.wait_for_timeout(900)
                    except Exception:
                        pass
                    ck = _cookie_header(context)
                    if ck:
                        _debug("emit_success cookie_len=%d key_names=%s" % (len(ck), sig))
                        _emit({"type": "success", "cookie": ck})
                        return
                if state["expires_at"] and time.time() > state["expires_at"] + 1:
                    _debug("expired")
                    _emit({"type": "expired", "message": "二维码已过期，请点击刷新"})
                    return
            _debug("hard_timeout_expired")
            _emit({"type": "expired", "message": "二维码已过期，请点击刷新"})
        except Exception as e:
            _debug("worker_error=%s" % _safe_error(e))
            _emit({"type": "error", "error": "扫码登录浏览器异常：%s" % _safe_error(e)})
        finally:
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
