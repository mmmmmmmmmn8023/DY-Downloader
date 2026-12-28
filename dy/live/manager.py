# -*- coding: utf-8 -*-
"""抖音直播录制管理：解析直播间、ffmpeg 录制、会话状态（主进程，不依赖 Playwright）。

直播取流由子进程 dy/live/worker.py 完成（使用浏览器 Python 环境），本模块通过
subprocess 调用它，并用 ffmpeg 录制 FLV，最后重命名 .part 为最终文件。

会话字段（status() 返回）：
    id, room_id, url, title, author,
    status ("recording" | "stopping" | "done" | "error"),
    started_at (int 时间戳), stopped_at (int 时间戳，未结束为 0),
    file (**绝对路径**，始终指向最终 .flv 文件；录制中实际写入 `<file>.part`),
    size (int 字节，实时读取当前文件大小，不存在为 0),
    error (str，无错误为空串)

活动会话（recording/stopping）不参与裁剪；其余会话总数与活动会话合计最多保留最近 20 个。
"""
from __future__ import annotations

import collections
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

from ..core.util import date_str, sanitize_filename

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORKER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
DEFAULT_DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")
_FFMPEG_DIR = os.path.join(BASE_DIR, "ffmpeg")
_FFMPEG_PATH = os.path.join(_FFMPEG_DIR, "ffmpeg.exe")

MAX_CONCURRENT = 3
MAX_SESSIONS = 20
STARTUP_CHECK_SECONDS = 0.5     # 启动后观察 ffmpeg 是否立刻退出
STOP_GRACE_SECONDS = 8.0        # stop 时 SIGTERM 后等待退出的上限
RESOLVE_TIMEOUT_SECONDS = 40.0  # 取流子进程超时
STOP_ERROR_LIMIT = 300

_LIVE_URL_RE = re.compile(r"^/(\d+)/?$")


def _is_runnable(path):
    """文件存在且当前平台可以执行（Windows 看扩展名，POSIX 看可执行位）。"""
    if not path or not os.path.isfile(path):
        return False
    if os.name == "nt":
        return path.lower().endswith((".exe", ".bat", ".cmd"))
    return os.access(path, os.X_OK)


def find_ffmpeg():
    """查找 ffmpeg：DY_FFMPEG → 项目 ffmpeg/ffmpeg.exe → 项目 ffmpeg/ffmpeg → PATH。"""
    for p in (
        (os.environ.get("DY_FFMPEG") or "").strip(),
        _FFMPEG_PATH,
        os.path.join(_FFMPEG_DIR, "ffmpeg"),
        os.path.join(_FFMPEG_DIR, "ffmpeg-static"),
    ):
        if _is_runnable(p):
            return p
    return shutil.which("ffmpeg") or None


DEFAULT_LIVE_CONFIG = {
    "live_record_enabled": False,
    "live_qn": 10000,
    "live_segment_minutes": 30,
    "live_reconnect_delay": 30,
    "live_max_retry": 10,
}
LIVE_QN_LABEL = {10000: "原画", 400: "蓝光", 250: "超清", 150: "高清", 80: "流畅"}


def normalize_live_config(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_LIVE_CONFIG)
    v = raw.get("live_record_enabled", False)
    if isinstance(v, str):
        out["live_record_enabled"] = v.strip().lower() in ("1", "true", "yes", "on")
    else:
        out["live_record_enabled"] = bool(v)
    try:
        qn = int(raw.get("live_qn", 10000) or 10000)
    except Exception:
        qn = 10000
    out["live_qn"] = qn if qn in LIVE_QN_LABEL else 10000
    for k, lo, hi, default in (("live_segment_minutes", 0, 360, 30),
                               ("live_reconnect_delay", 5, 600, 30),
                               ("live_max_retry", 0, 100, 10)):
        try:
            iv = int(raw.get(k, default) if raw.get(k) is not None else default)
        except Exception:
            iv = default
        out[k] = max(lo, min(hi, iv))
    return out


# ---------------------------------------------------------------------------
# 浏览器 Python / 环境解析
# ---------------------------------------------------------------------------
def get_browser_python():
    """live_worker.py 使用的 Python：DY_BROWSER_PYTHON > <BASE>/.venv > 当前解释器。"""
    env_py = (os.environ.get("DY_BROWSER_PYTHON") or "").strip()
    if env_py:
        return env_py
    venv_py = os.path.join(BASE_DIR, ".venv", "bin", "python")
    if os.path.exists(venv_py):
        return venv_py
    return sys.executable


def get_browser_path():
    """Playwright 浏览器目录：DY_BROWSER_PATH > <BASE>/.browser（存在时）> None。"""
    env_path = (os.environ.get("DY_BROWSER_PATH") or "").strip()
    if env_path:
        return env_path
    local = os.path.join(BASE_DIR, ".browser")
    if os.path.exists(local):
        return local
    return None


def build_worker_env():
    env = os.environ.copy()
    bpath = get_browser_path()
    if bpath:
        env["PLAYWRIGHT_BROWSERS_PATH"] = bpath
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


# ---------------------------------------------------------------------------
# 直播间 URL 解析
# ---------------------------------------------------------------------------
def parse_live_url(url):
    """解析直播间链接，返回 (规范化 URL, room_id/room_id)。

    仅接受 live.douyin.com/{数字}（可带 http/https、结尾斜杠、查询参数），
    或携带 room_id/web_rid 查询参数的 live.douyin.com 链接。其余抛 ValueError。
    """
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("直播间链接不能为空")
    candidate = raw if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw) else "https://" + raw
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except Exception:
        raise ValueError("无效的直播间链接")
    if parsed.scheme not in ("http", "https"):
        raise ValueError("无效的直播间链接，仅支持 live.douyin.com/{房间号}")
    host = (parsed.hostname or "").lower()
    if host != "live.douyin.com":
        if host.endswith("douyin.com"):
            raise ValueError("仅支持 live.douyin.com 的直播间链接")
        raise ValueError("无效的直播间链接，仅支持 live.douyin.com/{房间号}")
    m = _LIVE_URL_RE.match(parsed.path or "")
    if m:
        room_id = m.group(1)
    else:
        q = urllib.parse.parse_qs(parsed.query or "")
        rid = ((q.get("room_id") or q.get("web_rid") or [""])[0] or "").strip()
        if not rid.isdigit():
            raise ValueError("无效的直播间链接，房间号必须是数字")
        room_id = rid
    if not room_id:
        raise ValueError("无效的直播间链接，缺少房间号")
    return "https://live.douyin.com/%s" % room_id, room_id


def low_priority_cmd(cmd):
    """给 ffmpeg 命令加低 CPU/IO 优先级（POSIX）；Windows 或命令不存在时原样返回。"""
    cmd = list(cmd or [])
    if not cmd or os.name != "posix":
        return cmd
    exe = str(cmd[0] or "")
    if not exe or not (os.path.isfile(exe) or shutil.which(exe)):
        return cmd
    prefix = []
    if shutil.which("ionice"):
        prefix += ["ionice", "-c2", "-n7"]
    if shutil.which("nice"):
        prefix += ["nice", "-n", "10"]
    return prefix + cmd if prefix else cmd


# ---------------------------------------------------------------------------
# 子进程 / 进程组辅助
# ---------------------------------------------------------------------------
def _kill_process_group(pid, sig=signal.SIGKILL):
    if not pid:
        return
    try:
        if hasattr(os, "killpg"):
            os.killpg(pid, sig)
            return
    except ProcessLookupError:
        return
    except Exception:
        pass
    try:
        os.kill(pid, sig)
    except Exception:
        pass


def _parse_worker_output(stdout_text):
    """从 worker stdout 中解析单个 JSON 对象（容忍额外无关行）。"""
    text = str(stdout_text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def resolve_live_stream(url, timeout=RESOLVE_TIMEOUT_SECONDS):
    """默认 resolver：以子进程方式运行 live_worker.py 取流，返回 worker 结果 dict。

    失败抛 RuntimeError（中文消息）。进程组（含 Chromium）无论成功失败都会被清理。
    """
    if not os.path.isfile(WORKER_PATH):
        raise RuntimeError("直播解析模块缺失：%s" % WORKER_PATH)
    py = get_browser_python()
    env = build_worker_env()
    payload = json.dumps({"action": "resolve", "url": url}, ensure_ascii=False)
    try:
        proc = subprocess.Popen(
            [py, WORKER_PATH],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except Exception as exc:
        raise RuntimeError("无法启动直播解析进程：%s" % str(exc)[:200])
    out, err = "", ""
    timed_out = False
    try:
        try:
            out, err = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(proc.pid, signal.SIGKILL)
            try:
                out, err = proc.communicate(timeout=3)
            except Exception:
                out = out or ""
                err = err or ""
    finally:
        # 即使主进程已退出，也清理可能遗留的 Chromium 子进程
        _kill_process_group(proc.pid, signal.SIGKILL)
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)
        except Exception:
            pass
    if timed_out:
        raise RuntimeError("解析直播流超时（%.0fs）" % timeout)
    data = _parse_worker_output(out)
    if not isinstance(data, dict):
        tail = [ln.strip() for ln in (err or "").splitlines() if ln.strip()][-3:]
        raise RuntimeError("解析直播流失败：%s" % ("；".join(tail)[:200] or "解析进程无有效输出"))
    if not data.get("ok"):
        raise RuntimeError(str(data.get("error") or "解析直播流失败")[:300])
    stream_url = str(data.get("stream_url") or "").strip()
    if not stream_url or not stream_url.startswith(("http://", "https://")):
        raise RuntimeError("解析直播流失败：未返回有效的拉流地址")
    return {
        "ok": True,
        "stream_url": stream_url,
        "title": str(data.get("title") or "").strip(),
        "author": str(data.get("author") or "").strip(),
        "room_id": str(data.get("room_id") or "").strip(),
    }


# ---------------------------------------------------------------------------
# ffmpeg stderr 收集
# ---------------------------------------------------------------------------
def _pump_stderr(stream, buf):
    try:
        for line in stream:
            line = (line or "").strip()
            if line:
                buf.append(line[:300])
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _stderr_summary(buf):
    lines = [ln for ln in list(buf or []) if ln]
    if not lines:
        return ""
    text = " | ".join(lines[-4:])
    text = re.sub(r"(https?://[^\s?]+)\?[^\s]+", r"\1?<redacted>", text)
    return text[:STOP_ERROR_LIMIT]


class LiveManager:
    """直播录制管理器（线程安全，使用 RLock）。"""

    def __init__(self, log_fn=None, download_root_getter=None, ffmpeg=None, resolver=None,
                 account_name_getter=None, config_getter=None):
        self._log_fn = log_fn
        self._download_root_getter = download_root_getter
        self._account_name_getter = account_name_getter
        if ffmpeg:
            ff = ffmpeg
        else:
            ff = find_ffmpeg() or "ffmpeg"
        self.ffmpeg = ff
        self._resolver = resolver or resolve_live_stream
        self._config_getter = config_getter
        self._lock = threading.RLock()
        self._poll_lock = threading.Lock()  # 自动检测互斥：90s 定时器/手动触发不重复 poll
        self._sessions = []
        self._pending_rooms = set()  # 正在解析、尚未产生会话的直播间（占并发名额）
        self._logs = collections.deque(maxlen=100)
        self._log_seq = 0
        self._auto_state = {}

    def _live_cfg(self, cfg=None):
        if isinstance(cfg, dict):
            return normalize_live_config(cfg)
        if callable(self._config_getter):
            try:
                base = self._config_getter()
                if isinstance(base, dict):
                    return normalize_live_config(base)
            except Exception:
                pass
        return normalize_live_config({"live_record_enabled": True})

    # ---------------------------- 日志 / 目录 ----------------------------
    def _log(self, level, msg):
        text = str(msg)
        with self._lock:
            self._log_seq += 1
            self._logs.append((self._log_seq, time.time(), str(level or "info"), text[:500]))
        if self._log_fn is not None:
            try:
                self._log_fn(level, text)
            except Exception:
                pass
        else:
            try:
                print("[live][%s] %s" % (level, text), flush=True)
            except Exception:
                pass

    def get_logs(self, after=0):
        try:
            after = int(after or 0)
        except Exception:
            after = 0
        with self._lock:
            last_id = self._logs[-1][0] if self._logs else 0
            if after > last_id:
                rows = list(self._logs)
            else:
                rows = [r for r in self._logs if r[0] > after]
            logs = [{"id": i, "ts": int(t), "level": lv, "text": tx}
                    for i, t, lv, tx in rows]
        return {"logs": logs, "last_id": last_id}

    def _default_download_root(self):
        env_dir = (os.environ.get("DY_DOWNLOAD_DIR") or "").strip()
        if env_dir:
            return env_dir
        return DEFAULT_DOWNLOAD_DIR

    def _download_root(self):
        root = None
        if callable(self._download_root_getter):
            try:
                root = self._download_root_getter()
            except Exception as exc:
                raise RuntimeError("获取直播下载目录失败：%s" % str(exc)[:200])
        if not root:
            root = self._default_download_root()
        return os.path.abspath(os.path.expanduser(str(root)))

    def _account_name(self):
        if callable(self._account_name_getter):
            try:
                name = str(self._account_name_getter() or "").strip()
                if name:
                    return os.path.basename(name.replace("/", "_"))[:80] or "default"
            except Exception:
                pass
        return "default"

    # ---------------------------- 会话工具 ----------------------------
    @staticmethod
    def _file_size(path):
        try:
            if path and os.path.isfile(path):
                return os.path.getsize(path)
        except OSError:
            pass
        return 0

    @staticmethod
    def _remove_file(path):
        if not path:
            return
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    @staticmethod
    def _is_active_status(status):
        return status in ("recording", "stopping")

    def _find_locked(self, session_id):
        sid = str(session_id or "")
        if not sid:
            return None
        for sess in self._sessions:
            if sess.get("id") == sid:
                return sess
        return None

    def _active_locked(self):
        return sum(1 for s in self._sessions if self._is_active_status(s.get("status")))

    def _size_of(self, sess):
        final_path = sess.get("_final") or sess.get("file") or ""
        part_path = sess.get("_part") or (final_path + ".part" if final_path else "")
        if self._is_active_status(sess.get("status")):
            paths = [part_path, final_path]
        else:
            paths = [final_path, part_path]
        for path in paths:
            if not path:
                continue
            try:
                if os.path.isfile(path):
                    return os.path.getsize(path)
            except OSError:
                continue
        return 0

    def _public_locked(self, sess):
        return {
            "id": sess["id"],
            "auto_uid": str(sess.get("_auto_uid") or ""),
            "room_id": sess["room_id"],
            "url": sess["url"],
            "title": sess["title"],
            "author": sess["author"],
            "status": sess["status"],
            "started_at": int(sess.get("started_at") or 0),
            "stopped_at": int(sess.get("stopped_at") or 0),
            "file": sess["file"],
            "size": self._size_of(sess),
            "error": sess.get("error") or "",
        }

    def _prune_locked(self):
        """保留最近 20 个会话；录制中/停止中的会话永不清理。"""
        active = [s for s in self._sessions if self._is_active_status(s.get("status"))]
        allow_done = max(0, MAX_SESSIONS - len(active))
        done = [s for s in self._sessions if not self._is_active_status(s.get("status"))]
        if len(done) <= allow_done:
            return
        keep = done[-allow_done:] if allow_done > 0 else []
        keep_ids = {id(s) for s in active + keep}
        self._sessions = [s for s in self._sessions if id(s) in keep_ids]

    def _allocate_output_locked(self, root, author, title, started_at):
        author_name = sanitize_filename(author or "未知主播", 80) or "未知主播"
        title_name = sanitize_filename(title or "直播", 80) or "直播"
        date_part = date_str(started_at) or time.strftime("%Y-%m-%d", time.localtime(started_at))
        outdir = os.path.join(root, self._account_name(), "录播", author_name)
        os.makedirs(outdir, exist_ok=True)
        base = "%s-%s" % (date_part, title_name)
        active_files = {
            s.get("file") for s in self._sessions
            if self._is_active_status(s.get("status"))
        }
        for idx in range(1, 1000):
            suffix = "" if idx == 1 else "_%d" % idx
            final_path = os.path.join(outdir, base + suffix + ".flv")
            part_path = final_path + ".part"
            if final_path in active_files:
                continue
            if os.path.exists(final_path) or os.path.exists(part_path):
                continue
            return final_path, part_path
        # 极端兜底（同名超过 999 个）
        final_path = os.path.join(outdir, "%s-%d.flv" % (base, int(time.time())))
        return final_path, final_path + ".part"

    # ---------------------------- 对外接口 ----------------------------
    def status(self):
        with self._lock:
            self._prune_locked()
            rows = [self._public_locked(s) for s in self._sessions]
            active = sum(1 for s in self._sessions if self._is_active_status(s.get("status")))
            return {"sessions": rows, "active": active}

    def get(self, session_id):
        with self._lock:
            sess = self._find_locked(session_id)
            return self._public_locked(sess) if sess else None

    def is_active(self, session_id):
        with self._lock:
            sess = self._find_locked(session_id)
            return bool(sess and self._is_active_status(sess.get("status")))

    def start(self, url, auto_uid="", auto_name="", cfg=None):
        """开始录制一个直播间，返回新 session（公开字段 dict）。失败抛 ValueError/RuntimeError。"""
        live_cfg = self._live_cfg(cfg)
        if not live_cfg.get("live_record_enabled"):
            raise RuntimeError("直播录制总开关未开启，请先在「直播录制」中开启")
        norm_url, room_id = parse_live_url(url)
        with self._lock:
            for sess in self._sessions:
                if sess.get("room_id") == room_id and self._is_active_status(sess.get("status")):
                    raise RuntimeError("该直播间已在录制")
            if room_id in self._pending_rooms:
                raise RuntimeError("该直播间正在解析中，请稍候")
            if self._active_locked() + len(self._pending_rooms) >= MAX_CONCURRENT:
                raise RuntimeError("同时录制的直播间数量已达上限（%d）" % MAX_CONCURRENT)
            self._pending_rooms.add(room_id)
        try:
            try:
                resolved = self._resolver(norm_url)
            except ValueError as exc:
                raise RuntimeError("解析直播流失败：%s" % str(exc)[:300])
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError("解析直播流失败：%s" % str(exc)[:300])
            if not isinstance(resolved, dict):
                raise RuntimeError("解析直播流失败：返回数据无效")
            stream_url = str(resolved.get("stream_url") or "").strip()
            if not stream_url:
                raise RuntimeError("解析直播流失败：未返回拉流地址")
            raw_author = str(resolved.get("author") or "").strip()
            raw_title = str(resolved.get("title") or "").strip()
            author = raw_author or "未知主播"
            if not raw_author:
                m = re.match(r"^(.{1,80}?)的抖音直播间", raw_title)
                if m and m.group(1).strip():
                    author = m.group(1).strip()
            title = raw_title or ("%s的抖音直播间" % author if raw_author else "直播")
            started_at = int(time.time())
            root = self._download_root()
            with self._lock:
                try:
                    final_path, part_path = self._allocate_output_locked(root, author, title, started_at)
                    # 预先占位 .part，避免并发 start 撞名；ffmpeg -y 会覆盖
                    with open(part_path, "wb"):
                        pass
                except OSError as exc:
                    raise RuntimeError("无法创建直播录制目录或文件：%s" % str(exc)[:200])

            cmd = [
                self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
                "-i", stream_url,
            ]
            try:
                seg_min = int(live_cfg.get("live_segment_minutes") or 0)
            except Exception:
                seg_min = 0
            # 仅自动录制按分段循环重启；手动录制若也加 -t，默认 30 分钟会直接
            # 在首段结束后停止，且没有自动续录。手动会话不传 -t，录到手动停止/断流。
            if seg_min > 0 and str(auto_uid or "").strip():
                cmd += ["-t", str(seg_min * 60)]
            cmd += [
                "-c", "copy", "-f", "flv", part_path,
            ]
            cmd = low_priority_cmd(cmd)
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
            except Exception as exc:
                self._remove_file(part_path)
                raise RuntimeError("启动 ffmpeg 失败：%s" % str(exc)[:200])

            stderr_buf = collections.deque(maxlen=10)
            reader = threading.Thread(
                target=_pump_stderr, args=(proc.stderr, stderr_buf),
                daemon=True, name="live-ffmpeg-stderr-%s" % room_id,
            )
            reader.start()

            check_secs = max(0.0, float(STARTUP_CHECK_SECONDS or 0))
            if check_secs > 0:
                time.sleep(check_secs)
            rc = proc.poll()

            if rc is not None and rc != 0:
                # 启动即失败：清理、记录一条 error 会话并报错
                reader.join(timeout=1.0)
                summary = _stderr_summary(stderr_buf)
                _kill_process_group(proc.pid, signal.SIGKILL)
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
                self._remove_file(part_path)
                err_text = ("启动录制失败：%s" % summary) if summary else "启动录制失败：ffmpeg 已退出（退出码 %s）" % rc
                sess = {
                    "id": uuid.uuid4().hex[:12],
                    "room_id": room_id,
                    "url": norm_url,
                    "title": title,
                    "author": author,
                    "status": "error",
                    "started_at": started_at,
                    "stopped_at": int(time.time()),
                    "file": final_path,
                    "error": err_text,
                    "_final": final_path,
                    "_part": part_path,
                    "_proc": None,
                    "_stderr": None,
                    "_reader": None,
                    "_thread": None,
                    "_stop_requested": False,
                    "_auto_uid": str(auto_uid or ""),
                    "_auto_name": str(auto_name or ""),
                }
                with self._lock:
                    self._sessions.append(sess)
                    self._prune_locked()
                self._log("error", "直播间 %s 启动录制失败：%s" % (room_id, err_text[:200]))
                raise RuntimeError(err_text)

            sess = {
                "id": uuid.uuid4().hex[:12],
                "room_id": room_id,
                "url": norm_url,
                "title": title,
                "author": author,
                "status": "recording",
                "started_at": started_at,
                "stopped_at": 0,
                "file": final_path,
                "error": "",
                "_final": final_path,
                "_part": part_path,
                "_proc": proc,
                "_stderr": stderr_buf,
                "_reader": reader,
                "_thread": None,
                "_stop_requested": False,
                "_auto_uid": str(auto_uid or ""),
                "_auto_name": str(auto_name or ""),
            }
            with self._lock:
                self._sessions.append(sess)
                self._prune_locked()
            waiter = threading.Thread(
                target=self._wait_session, args=(sess,),
                daemon=True, name="live-wait-%s" % sess["id"],
            )
            sess["_thread"] = waiter
            waiter.start()
            self._log("info", "开始录制直播：%s（%s）-> %s" % (author, title, final_path))
            with self._lock:
                return self._public_locked(sess)
        finally:
            with self._lock:
                self._pending_rooms.discard(room_id)

    def _signal_group(self, proc, sig):
        if proc is None:
            return
        try:
            if proc.poll() is not None:
                return
        except Exception:
            pass
        _kill_process_group(proc.pid, sig)

    def _wait_session(self, sess):
        """等待 ffmpeg 结束，落盘 .part → 最终文件并更新会话状态。"""
        proc = sess.get("_proc")
        try:
            if proc is not None:
                proc.wait()
        except Exception:
            pass
        reader = sess.get("_reader")
        if reader is not None:
            try:
                reader.join(timeout=2.0)
            except Exception:
                pass

        with self._lock:
            stop_requested = bool(sess.get("_stop_requested"))
            rc = proc.returncode if proc is not None else None
            part_path = sess.get("_part")
            final_path = sess.get("_final") or sess.get("file")
        part_size = self._file_size(part_path)
        final_size = self._file_size(final_path)
        moved = False
        move_error = ""
        if part_size > 0:
            try:
                os.replace(part_path, final_path)
                moved = True
            except OSError as exc:
                move_error = "重命名录制文件失败：%s" % str(exc)[:150]
        elif final_size <= 0:
            # 空文件：清理空 .part，保留 error 记录
            self._remove_file(part_path)
        else:
            moved = True
        recorded = bool(moved or final_size > 0)
        summary = _stderr_summary(sess.get("_stderr") or [])

        if move_error:
            status = "error"
            error = move_error
        elif stop_requested:
            status = "done"
            error = ""
        elif rc not in (0, None):
            status = "error"
            error = summary or ("ffmpeg 退出码 %s" % rc)
        elif not recorded:
            status = "error"
            error = summary or "录制文件为空"
        else:
            status = "done"
            error = ""

        stopped_at = int(time.time())
        # 自动会话结束/失败后按 live_reconnect_delay 退避，不要立刻重录；
        # 用户主动停止则标记 halted，直到主播下播/状态重置后才允许再次自动开录。
        _auto_uid = str(sess.get("_auto_uid") or "").strip()
        if _auto_uid:
            with self._lock:
                st = self._auto_state.setdefault(
                    _auto_uid, {"attempts": 0, "next_retry": 0.0, "halted": False})
                if stop_requested:
                    st["halted"] = True
                    st["next_retry"] = 0.0
                elif status in ("done", "error"):
                    try:
                        _delay = max(5, int(self._live_cfg().get("live_reconnect_delay") or 30))
                    except Exception:
                        _delay = 30
                    st["next_retry"] = time.time() + _delay
        with self._lock:
            sess["status"] = status
            sess["stopped_at"] = stopped_at
            sess["error"] = error[:STOP_ERROR_LIMIT]
            sess["_proc"] = None
            sess["_stderr"] = None
            sess["_reader"] = None
            self._prune_locked()
            final_now = sess.get("file") or ""

        if status == "error":
            self._log(
                "error",
                "直播录制结束（%s / %s）：错误：%s" % (
                    sess.get("author") or "", sess.get("title") or "", error[:200]),
            )
        else:
            self._log(
                "info",
                "直播录制结束（%s / %s）-> %s" % (
                    sess.get("author") or "", sess.get("title") or "", final_now),
            )

    def stop(self, session_id):
        """请求停止录制；找不到/已结束返回 False，否则尽快停止并等待落盘，返回 True。"""
        with self._lock:
            sess = self._find_locked(session_id)
            if sess is None:
                return False
            if not self._is_active_status(sess.get("status")):
                return False
            if sess["status"] == "stopping":
                return True
            sess["status"] = "stopping"
            sess["_stop_requested"] = True
            proc = sess.get("_proc")
            thread = sess.get("_thread")
        if proc is not None:
            self._signal_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=STOP_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                _kill_process_group(proc.pid, signal.SIGKILL)
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    pass
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=5.0)
            except Exception:
                pass
        return True

    def stop_by_auto_uid(self, sec_uid):
        """停止某个监控作者名下的自动录制会话，返回请求停止的数量。"""
        sec = str(sec_uid or "").strip()
        if not sec:
            return 0
        with self._lock:
            ids = [s["id"] for s in self._sessions
                   if s.get("_auto_uid") == sec and self._is_active_status(s.get("status"))]
        for sid in ids:
            try:
                self.stop(sid)
            except Exception:
                pass
        return len(ids)

    def stop_all_sessions(self):
        """停止所有正在录制/停止中的会话，返回要求停止的数量。"""
        with self._lock:
            ids = [s["id"] for s in self._sessions
                   if self._is_active_status(s.get("status"))]
        for sid in ids:
            try:
                self.stop(sid)
            except Exception:
                pass
        return len(ids)

    def poll_live_states(self, users, profile_fn=None, cfg=None, now=None):
        """检查监控用户的直播状态；开播自动录、下播自动停。返回本轮新开录数量。"""
        if not self._poll_lock.acquire(blocking=False):
            return 0
        try:
            return self._poll_live_states_locked(users, profile_fn=profile_fn, cfg=cfg, now=now)
        finally:
            self._poll_lock.release()

    def _poll_live_states_locked(self, users, profile_fn=None, cfg=None, now=None):
        live_cfg = self._live_cfg(cfg)
        if not live_cfg.get("live_record_enabled"):
            return 0
        if not callable(profile_fn):
            return 0
        now_ts = float(now if now is not None else time.time())
        max_retry = int(live_cfg.get("live_max_retry") or 0)
        delay = int(live_cfg.get("live_reconnect_delay") or 30)
        started = 0
        for u in users or []:
            if not isinstance(u, dict):
                continue
            sec0 = str(u.get("sec_uid") or "").strip()
            if not u.get("live_record"):
                if sec0:
                    try:
                        self.stop_by_auto_uid(sec0)
                        self._auto_state.pop(sec0, None)
                    except Exception:
                        pass
                continue
            sec = str(u.get("sec_uid") or "").strip()
            if not sec:
                continue
            nickname = str(u.get("nickname") or u.get("author") or sec[-8:])
            try:
                prof = profile_fn(sec)
            except Exception as e:
                self._log("warn", "直播状态检测失败 %s：%s" % (nickname, str(e)[:120]))
                continue
            if not isinstance(prof, dict):
                continue
            try:
                live_status = int(prof.get("live_status") or 0)
            except Exception:
                live_status = 0
            room_id = str(prof.get("room_id") or "").strip()
            if live_status != 1 or not room_id or room_id == "0":
                with self._lock:
                    auto_active = [
                        s for s in self._sessions
                        if s.get("_auto_uid") == sec and
                        self._is_active_status(s.get("status"))
                    ]
                for s in auto_active:
                    try:
                        self.stop(s["id"])
                    except Exception:
                        pass
                self._auto_state.pop(sec, None)
                continue
            with self._lock:
                any_active = [s for s in self._sessions
                              if self._is_active_status(s.get("status"))
                              and str(s.get("room_id") or "") == room_id]
                auto_active = [s for s in any_active if s.get("_auto_uid") == sec]
            if any_active:
                if auto_active:
                    st = self._auto_state.setdefault(
                        sec, {"attempts": 0, "next_retry": 0.0, "halted": False})
                    if any(now_ts - float(s.get("started_at") or 0) >= 60 for s in auto_active):
                        st["attempts"] = 0
                        st["halted"] = False
                continue
            st = self._auto_state.setdefault(
                sec, {"attempts": 0, "next_retry": 0.0, "halted": False})
            if st.get("halted"):
                continue
            if st["attempts"] > max_retry:
                if not st.get("halted"):
                    st["halted"] = True
                    self._log("error", "直播自动录制：%s 连续失败/重连 %d 次，已停止自动恢复"
                              % (nickname, st["attempts"]))
                continue
            if now_ts < float(st.get("next_retry") or 0):
                continue
            try:
                self.start("https://live.douyin.com/%s" % room_id,
                           auto_uid=sec, auto_name=nickname, cfg=live_cfg)
                st["attempts"] += 1
                st["next_retry"] = 0.0
                st["halted"] = False
                started += 1
                self._log("info", "自动录播：检测到 %s 开播，已开始录制（房间 %s）"
                          % (nickname, room_id))
            except Exception as e:
                st["attempts"] += 1
                st["next_retry"] = now_ts + delay
                self._log("warn", "自动录播：%s 开播录制失败（第 %d 次）：%s"
                          % (nickname, st["attempts"], str(e)[:150]))
        return started

    def shutdown(self):
        """停止所有正在录制/停止中的会话。"""
        with self._lock:
            ids = [
                s["id"] for s in self._sessions
                if self._is_active_status(s.get("status"))
            ]
        for sid in ids:
            try:
                self.stop(sid)
            except Exception as exc:
                self._log("warn", "停止直播录制 %s 失败：%s" % (sid, str(exc)[:120]))
