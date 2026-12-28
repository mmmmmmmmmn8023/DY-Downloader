# -*- coding: utf-8 -*-
"""通用工具：文件名清洗、模板渲染、原子写、格式化。"""
from __future__ import annotations

import os
import re
import time

_ILLEGAL = re.compile(r'[\x00-\x1f\\/:*?"<>|#%&：？＊＂＇＜＞｜＼／]')
_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"] + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)
_EMOJI = re.compile(
    r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\u2B00-\u2BFF]"
    r"[\uFE0F\u200D\U0001F3FB-\U0001F3FF]*"
)


def sanitize_filename(name, max_len=80):
    """清理 Windows/Linux/网盘不安全字符，限制单段长度。"""
    s = str(name if name is not None else "")
    s = _ILLEGAL.sub("_", s)
    s = s.replace("\u3000", "_").replace("\xa0", "_")
    s = _EMOJI.sub("", s)
    s = re.sub(r"[\uFE0F\u200D]", "", s)
    parts = []
    for p in s.split("/"):
        p = p.rstrip(". ").strip()
        if not p:
            p = "_"
        if p.split(".")[0].upper() in _RESERVED:
            p += "_"
        parts.append(p)
    out = "/".join(parts).strip("/")
    out = out[:max_len]
    # 中文/emoji 多字节字符按字符数截断仍可能超过 Linux 255 字节 NAME_MAX；
    # 留出日期/序号/.part/.flv 等后缀余量，按 180 字节保守截断。
    if len(out.encode("utf-8")) > 180:
        b = out.encode("utf-8")[:180]
        while b:
            try:
                out = b.decode("utf-8")
                break
            except UnicodeDecodeError:
                b = b[:-1]
    return out or "unnamed"


def render_template(template, variables, default="{title}", segment_max=80):
    """把 {author}/{title}/{date}/{id}/{type}/{uid} 等占位符替换为清洗后的值。"""
    tpl = str(template or "").strip() or default

    def _rep(m):
        key = m.group(1)
        if key in variables:
            return sanitize_filename(variables.get(key, ""), 80)
        return m.group(0)

    out = re.sub(r"\{(\w+)\}", _rep, tpl)
    out = out.replace("\\", "/").strip("/")
    segs = [sanitize_filename(seg.strip(), segment_max) for seg in out.split("/") if seg.strip()]
    return "/".join(segs) or "unnamed"


def safe_join(base, *paths):
    """在 base 内拼路径；任何越界返回 None。"""
    base_abs = os.path.abspath(base)
    p = os.path.abspath(os.path.join(base_abs, *paths))
    if p != base_abs and not p.startswith(base_abs + os.sep):
        return None
    return p


def date_str(ts):
    try:
        ts = int(ts or 0)
        if ts <= 0:
            return ""
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except Exception:
        return ""
