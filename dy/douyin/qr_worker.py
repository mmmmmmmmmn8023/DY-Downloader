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
import urllib.parse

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
PASSWORD_OPEN_TIMEOUT = 45.0
PASSWORD_SUBMIT_TIMEOUT = 40.0
SECURITY_VERIFY_ERROR = "需要安全验证，请稍后再试"
VERIFY_PHRASES = (
    "需要安全验证", "请完成安全验证", "请完成验证", "拖动滑块", "滑块验证",
    "身份验证", "手机验证", "短信验证", "请输入验证码", "获取验证码",
    "账号存在风险", "操作存在风险", "操作频繁", "登录环境异常",
    "为了你的账号安全", "为保障账号安全",
)
PWD_ERROR_PHRASES = (
    "密码错误", "账号或密码错误", "密码不正确", "账号不存在",
    "账号未注册", "账号已被封禁", "账号异常",
)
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


def _read_start_payload():
    try:
        if sys.stdin is None:
            return {}
        line = sys.stdin.readline()
        if not line:
            return {}
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _nonzero(value):
    if value is None:
        return False
    try:
        return int(value) != 0
    except Exception:
        return True


def _text_center(page, text, root_sel=None):
    try:
        return page.evaluate(
            """([text, rootSel]) => {
                const root = rootSel ? document.querySelector(rootSel) : document;
                if (!root) return null;
                const els = [...root.querySelectorAll('*')];
                const cands = els.filter(e => e.children.length === 0 &&
                    (e.innerText || '').trim() === text);
                for (const c of cands) {
                    const r = c.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0) {
                        return {x: r.x + r.width / 2, y: r.y + r.height / 2};
                    }
                }
                return null;
            }""", [text, root_sel or ""])
    except Exception:
        return None


def _has_login_modal(page):
    try:
        return bool(page.evaluate("() => !!document.querySelector('#douyin-login-new-id')"))
    except Exception:
        return False


def _wait_login_modal(page, timeout):
    deadline = time.time() + timeout
    last_click = 0.0
    while time.time() < deadline:
        try:
            page.wait_for_timeout(250)
        except Exception:
            pass
        if _has_login_modal(page):
            _debug("pw_login_modal_ready")
            return True
        if time.time() - last_click >= 2.0:
            box = _text_center(page, "登录")
            if box:
                try:
                    page.mouse.click(box["x"], box["y"])
                    last_click = time.time()
                    _debug("pw_clicked_outer_login")
                except Exception:
                    pass
    return _has_login_modal(page)


def _click_password_tab(page, deadline):
    last_click = 0.0
    while time.time() < deadline:
        try:
            if page.evaluate("() => !!document.querySelector('#douyin-login-new-id input[type=\\'password\\']')"):
                return True
        except Exception:
            pass
        if time.time() - last_click >= 1.5:
            try:
                ok = page.evaluate("""() => {
                    const root = document.querySelector('#douyin-login-new-id') || document;
                    const els = [...root.querySelectorAll('*')];
                    const cands = els.filter(e => e.children.length === 0 &&
                        (e.innerText || '').trim() === '密码登录');
                    if (cands.length) { cands[cands.length - 1].click(); return true; }
                    return false;
                }""")
                if ok:
                    last_click = time.time()
                    _debug("pw_clicked_password_tab")
            except Exception:
                pass
        try:
            page.wait_for_timeout(300)
        except Exception:
            pass
    try:
        return bool(page.evaluate("() => !!document.querySelector('#douyin-login-new-id input[type=\\'password\\']')"))
    except Exception:
        return False


def _fill_selector(page, selectors, value):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="attached", timeout=5000)
            loc.fill(value, timeout=5000)
            try:
                if loc.input_value(timeout=2000):
                    return sel
            except Exception:
                return sel
        except Exception:
            pass
    for sel in selectors:
        try:
            ok = page.evaluate("""([sel, val]) => {
                const el = document.querySelector(sel);
                if (!el) return false;
                const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                setter.call(el, val);
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
                return true;
            }""", [sel, value])
            if ok:
                v = page.evaluate("(sel) => { const e=document.querySelector(sel); return e ? e.value : ''; }", sel)
                if v:
                    return sel
        except Exception:
            pass
    return ""


def _run_password(page, context, phone, password):
    """账号密码登录流程。密码只在内存中使用，不写日志/不返回。"""
    state = {
        "submitted": False, "verify": False, "pwd_error": False,
        "generic": False, "error_msg": "", "last_sig": "",
        "last_cookie_names": "",
    }

    def classify(msg, keys, is_err):
        msg = str(msg or "")
        if any(w in msg for w in PWD_ERROR_PHRASES) or "密码" in msg or "账号" in msg:
            state["pwd_error"] = True
            state["error_msg"] = msg[:120]
            return
        key_set = set(keys or [])
        if any(k in key_set for k in (
                "captcha", "account_flow", "biz_params", "pack",
                "encrypt_uid", "verify", "verify_type")):
            state["verify"] = True
            return
        if any(w in msg for w in VERIFY_PHRASES):
            state["verify"] = True
            return
        if is_err:
            state["generic"] = True
            state["error_msg"] = msg[:120]

    def on_pw_resp(resp):
        if not state["submitted"]:
            return
        try:
            url = resp.url
            if "/passport/" not in url:
                return
            path = urllib.parse.urlsplit(url).path
            if any(x in path for x in (
                    "get_sec_ts", "ticket_guard", "get_client_cert", "challenge")):
                return
            try:
                data = resp.json() or {}
            except Exception:
                return
            if not isinstance(data, dict):
                return
            d = data.get("data") if isinstance(data.get("data"), dict) else {}
            sc = data.get("status_code")
            ec = data.get("error_code", d.get("error_code"))
            msg = ""
            for k in ("status_msg", "description", "message", "msg"):
                v = data.get(k) or d.get(k)
                if isinstance(v, str) and v.strip():
                    msg = v.strip()
                    break
            keys = sorted(set(list(data.keys()) + list(d.keys())))
            is_err = _nonzero(sc) or _nonzero(ec)
            sig = "%s|%s|%s|%s" % (path, sc, ec, msg[:80])
            if is_err or any(k in keys for k in ("captcha", "account_flow", "biz_params")):
                if sig != state["last_sig"]:
                    state["last_sig"] = sig
                    _debug("pw_resp path=%s sc=%s ec=%s msg=%s keys=%s" % (
                        path, sc, ec, msg[:100], ",".join(keys)[:100]))
                classify(msg, keys, is_err)
        except Exception:
            pass

    page.on("response", on_pw_resp)
    try:
        page.goto(LOGIN_URL, wait_until="commit", timeout=25000)
        _debug("pw_goto_done")
    except Exception:
        _debug("pw_goto_error_or_timeout")
    if not _wait_login_modal(page, PASSWORD_OPEN_TIMEOUT):
        _emit({"type": "error", "error": "未能打开抖音登录窗口，请稍后重试"})
        return
    if not _click_password_tab(page, time.time() + 15):
        _debug("pw_password_tab_failed")
        _emit({"type": "error", "error": "未能打开账号密码登录表单，请稍后重试"})
        return
    psel = _fill_selector(page, [
        "#douyin-login-new-id input[type='tel']",
        "#douyin-login-new-id input[placeholder*='手机号']",
    ], phone)
    wsel = _fill_selector(page, ["#douyin-login-new-id input[type='password']"], password)
    if not psel or not wsel:
        _debug("pw_fill_failed phone=%s pwd=%s" % (bool(psel), bool(wsel)))
        _emit({"type": "error", "error": "未能填写登录表单，请稍后重试"})
        return
    _debug("pw_form_filled")
    _emit({"type": "status", "status": "submitting", "message": "正在提交账号密码…"})
    state["submitted"] = True

    box = _text_center(page, "登录", "#douyin-login-new-id")
    clicked = False
    if box:
        try:
            page.mouse.click(box["x"], box["y"])
            clicked = True
            _debug("pw_submit_clicked")
        except Exception:
            pass
    if not clicked:
        try:
            page.evaluate("""() => {
                const root = document.querySelector('#douyin-login-new-id') || document;
                const els = [...root.querySelectorAll('*')];
                const cands = els.filter(e => e.children.length === 0 &&
                    (e.innerText || '').trim() === '登录');
                if (cands.length) { cands[0].click(); return true; }
                return false;
            }""")
            clicked = True
            _debug("pw_submit_js_clicked")
        except Exception:
            pass
    if not clicked:
        _emit({"type": "error", "error": "未能点击登录按钮，请稍后重试"})
        return

    deadline = time.time() + PASSWORD_SUBMIT_TIMEOUT
    last_text_check = 0.0
    while time.time() < deadline:
        try:
            page.wait_for_timeout(400)
        except Exception:
            pass
        try:
            names = {str(c.get("name") or "") for c in context.cookies() if c.get("value")}
        except Exception:
            names = set()
        sig = ",".join(sorted(n for n in names if n in (
            "sessionid", "sessionid_ss", "sid_tt", "sid_guard",
            "uid_tt", "UIFID", "ttwid", "passport_csrf_token")))
        if sig != state["last_cookie_names"]:
            state["last_cookie_names"] = sig
            _debug("pw_cookie_names=%s total=%d" % (sig, len(names)))
        if "sessionid" in names or "sid_tt" in names:
            try:
                page.wait_for_timeout(900)
            except Exception:
                pass
            ck = _cookie_header(context)
            if ck:
                _debug("pw_emit_success cookie_len=%d" % len(ck))
                _emit({"type": "success", "cookie": ck})
                return
        if state["verify"]:
            _debug("pw_verify_detected")
            _emit({"type": "error", "error": SECURITY_VERIFY_ERROR})
            return
        if state["pwd_error"]:
            _debug("pw_pwd_error_detected")
            _emit({"type": "error", "error": "抖音账号或密码错误，请检查后重试"})
            return
        now = time.time()
        if now - last_text_check >= 1.0:
            last_text_check = now
            try:
                text = page.evaluate("""() => {
                    const m = document.querySelector('#douyin-login-new-id');
                    if (m) return (m.innerText || '');
                    return (document.body && document.body.innerText || '').slice(0, 3000);
                }""")
            except Exception:
                text = ""
            if text:
                if any(w in text for w in VERIFY_PHRASES):
                    _debug("pw_verify_dom_detected")
                    _emit({"type": "error", "error": SECURITY_VERIFY_ERROR})
                    return
                if any(w in text for w in PWD_ERROR_PHRASES):
                    _debug("pw_pwd_error_dom_detected")
                    _emit({"type": "error", "error": "抖音账号或密码错误，请检查后重试"})
                    return
    try:
        names = {str(c.get("name") or "") for c in context.cookies() if c.get("value")}
        if "sessionid" in names or "sid_tt" in names:
            ck = _cookie_header(context)
            if ck:
                _emit({"type": "success", "cookie": ck})
                return
    except Exception:
        pass
    if state["verify"]:
        _emit({"type": "error", "error": SECURITY_VERIFY_ERROR})
        return
    if state["pwd_error"]:
        _emit({"type": "error", "error": "抖音账号或密码错误，请检查后重试"})
        return
    _debug("pw_timeout_or_unknown")
    _emit({"type": "error", "error": SECURITY_VERIFY_ERROR})


def main():
    payload = _read_start_payload()
    mode = str(payload.get("mode") or "qr").strip().lower()
    if mode not in ("qr", "password"):
        mode = "qr"
    phone = re.sub(r"\D", "", str(payload.get("phone") or ""))
    password = str(payload.get("password") or "")
    state = {"qr_seen": False, "expires_at": 0.0, "last_status": "new",
             "last_raw": "", "last_cookie_names": ""}
    _debug("worker_start mode=%s" % mode)
    if mode == "password" and (not phone or not password):
        _emit({"type": "error", "error": "请输入抖音手机号和密码"})
        return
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

            if mode == "password":
                _run_password(page, context, phone, password)
                return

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
