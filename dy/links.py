# -*- coding: utf-8 -*-
"""抖音链接解析：提取短链/视频/图文链接，短链逐跳校验域名。"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request

URL_RE = re.compile(r"https?://[^\s<>\"'，。！？、）)]+", re.I)
BARE_SHORT_RE = re.compile(r"(?i)(?:^|[\s，。；;、])(v\.douyin\.com/[A-Za-z0-9_\-]+/?)(?=$|[\s，。；;、])")
RAW_ID_RE = re.compile(r"(?<!\d)(\d{15,25})(?!\d)")

ALLOWED_HOSTS = ("douyin.com", "iesdouyin.com")
SHORT_HOSTS = frozenset({"v.douyin.com", "www.v.douyin.com"})

_KIND_PATTERNS = (
    (re.compile(r"/share/note/(\d{15,25})"), "image"),
    (re.compile(r"/share/slides/(\d{15,25})"), "image"),
    (re.compile(r"/share/video/(\d{15,25})"), "video"),
    (re.compile(r"/note/(\d{15,25})"), "image"),
    (re.compile(r"/video/(\d{15,25})"), "video"),
)


def _host_allowed(host, short_only=False):
    h = str(host or "").lower().strip(".")
    if short_only:
        return h in SHORT_HOSTS
    return h in ALLOWED_HOSTS or any(h.endswith("." + d) for d in ALLOWED_HOSTS)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _clean_url(u):
    u = str(u or "").strip().strip("<>\"'")
    u = u.rstrip(".,;，。；！？!?)）")
    return u


def extract_urls(text):
    raw = str(text or "")
    found = []
    for m in URL_RE.finditer(raw):
        u = _clean_url(m.group(0))
        if u and u not in found:
            found.append(u)
    for m in BARE_SHORT_RE.finditer(raw):
        u = "https://" + _clean_url(m.group(1))
        if u not in found:
            found.append(u)
    return found


def parse_target(url):
    """从抖音 URL 提取 aweme_id 与类型提示（video/image）。"""
    try:
        p = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return None
    path = p.path or "/"
    for pat, kind in _KIND_PATTERNS:
        m = pat.search(path)
        if m:
            return {"aweme_id": m.group(1), "hint": kind}
    qs = urllib.parse.parse_qs(p.query or "")
    for key in ("modal_id", "vid", "item_id"):
        vals = qs.get(key) or []
        for v in vals:
            if re.fullmatch(r"\d{15,25}", str(v or "")):
                return {"aweme_id": str(v), "hint": None}
    return None


def resolve_short(url, proxy="", timeout=8):
    """v.douyin.com 短链 → 最终抖音 URL；仅允许抖音域名，最多 5 跳。"""
    cur = str(url or "").strip()
    for _ in range(5):
        if not cur or len(cur) > 2000:
            raise ValueError("短链为空或过长")
        pu = urllib.parse.urlparse(cur)
        if pu.scheme not in ("http", "https"):
            raise ValueError("短链协议不支持")
        if not _host_allowed(pu.hostname or "", short_only=True):
            raise ValueError("仅支持 v.douyin.com 短链")
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        handlers.append(_NoRedirect())
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(cur, headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 10; Pixel 4) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.douyin.com/",
        })
        status, headers = None, None
        try:
            with opener.open(req, timeout=timeout) as resp:
                status, headers = resp.status, resp.headers
        except urllib.error.HTTPError as e:
            status, headers = e.code, e.headers
            try:
                e.close()
            except Exception:
                pass
        except Exception as e:
            raise RuntimeError("短链请求失败：%s" % str(e)[:80])
        if status in (301, 302, 303, 307, 308):
            loc = (headers.get("Location") if headers else "") or ""
            if not loc:
                raise ValueError("短链未返回跳转地址")
            nxt = urllib.parse.urljoin(cur, loc)
            np = urllib.parse.urlparse(nxt)
            if np.scheme not in ("http", "https") or not _host_allowed(np.hostname or ""):
                raise ValueError("短链跳转到了非抖音域名")
            cur = nxt
            if parse_target(cur):
                return cur
            # 跳到了非短链域名（如用户主页 / 其他分享页）：直接返回该抖音 URL，
            # 交给调用方判断是作品还是作者主页；不能继续用短链域名白名单校验它。
            if not _host_allowed(np.hostname or "", short_only=True):
                return cur
            continue
        if status is not None and 200 <= status < 400:
            return cur
        raise RuntimeError("短链返回 HTTP %s" % status)
    raise RuntimeError("短链跳转次数过多")


def resolve_input(text, proxy="", max_links=5):
    """从粘贴文本解析为 [{url, final_url, aweme_id, hint}]；返回 (targets, errors)。"""
    raw = str(text or "").strip()
    if not raw:
        return [], ["请输入抖音链接或分享文案"]
    if len(raw) > 4000:
        return [], ["输入内容过长（上限 4000 字符）"]
    urls = extract_urls(raw)
    if not urls:
        ids = []
        for m in RAW_ID_RE.finditer(raw):
            if m.group(1) not in ids:
                ids.append(m.group(1))
        if ids:
            urls = ["https://www.iesdouyin.com/share/video/%s/" % i for i in ids[:max_links]]
    if not urls:
        return [], ["未识别到抖音链接或作品 ID"]
    targets, errors, seen = [], [], set()
    for u in urls[:max_links]:
        try:
            pu = urllib.parse.urlparse(u)
            if not _host_allowed(pu.hostname or ""):
                errors.append("仅支持抖音链接：%s" % u[:80])
                continue
            final = u
            if (pu.hostname or "").lower() in SHORT_HOSTS:
                final = resolve_short(u, proxy=proxy)
            tgt = parse_target(final)
            if not tgt:
                errors.append("无法从链接识别作品 ID：%s" % final[:100])
                continue
            if tgt["aweme_id"] in seen:
                continue
            seen.add(tgt["aweme_id"])
            tgt["url"] = u
            tgt["final_url"] = final
            targets.append(tgt)
        except Exception as e:
            errors.append(str(e)[:120])
    return targets, errors
