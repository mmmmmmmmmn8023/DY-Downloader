# -*- coding: utf-8 -*-
"""下载任务管理与媒体下载（流式 .part、取消、重试、图文逐张下载）。"""
from __future__ import annotations

import errno
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from curl_cffi import requests as cffi_requests

from ..core import account, db, author_dir as author_dir_mod
from ..core.util import render_template, safe_join, sanitize_filename
from ..douyin.client import UA, resolve_text

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.abspath(os.environ.get("DY_DATA_DIR") or os.path.join(BASE_DIR, "data"))
DOWNLOAD_DIR = os.path.abspath(os.environ.get("DY_DOWNLOAD_DIR") or os.path.join(BASE_DIR, "downloads"))
MIN_FREE_BYTES = 200 * 1024 * 1024
MAX_CONCURRENT_CAP = 8
LOCAL_CONCURRENT_CAP = 2
LOCAL_STAGE_ROOT = os.path.join(DATA_DIR, ".local_stage")

_LOCAL_ALLOWED_EXT = frozenset({
    ".mp4", ".flv", ".mov", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".txt",
})
_LOCAL_MIME = {
    ".mp4": "video/mp4", ".flv": "video/x-flv", ".mov": "video/quicktime",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8",
    ".zip": "application/zip",
}
_LOCAL_TICKET_TTL = 1800
_LOCAL_IDLE_CLEAN_S = 1800
_LOCAL_HARD_AGE_S = 6 * 3600
_LOCAL_TASK_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")


def _parse_range_header(raw, size):
    if not raw:
        return 0, max(0, size - 1), False
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", str(raw).strip())
    if not m or size <= 0:
        return None
    a, b = m.group(1), m.group(2)
    if not a and not b:
        return None
    if not a:
        suffix = int(b)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(a)
        end = int(b) if b else size - 1
        end = min(end, size - 1)
    if start < 0 or start > end or start >= size:
        return None
    return start, end, True


def _disposition_header(filename):
    ext = os.path.splitext(filename or "")[1] or ".bin"
    ascii_base = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(filename or "")[0]).strip("._")
    ascii_name = (ascii_base[:80] or "download") + re.sub(r"[^A-Za-z0-9.]", "", ext).lower()
    return 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (
        ascii_name, quote(filename or "download", safe=""))


class LocalStageRelay:
    """「下载到本地」暂存与浏览器回传：独立目录、票据鉴权、Range 支持、传完即删。"""

    def __init__(self, stage_root):
        self.stage_root = os.path.abspath(stage_root)
        self._lock = threading.RLock()
        self._tickets = {}
        self._gc_stop = threading.Event()
        self._gc_thread = None

    def _task_dir(self, task_id):
        tid = str(task_id or "")
        if not _LOCAL_TASK_ID_RE.fullmatch(tid):
            return None
        root_real = os.path.realpath(self.stage_root)
        candidate = os.path.join(root_real, tid)
        if os.path.dirname(os.path.realpath(candidate)) != root_real:
            return None
        return candidate

    def _safe_rmtree(self, task_id):
        d = self._task_dir(task_id)
        if not d:
            return False
        shutil.rmtree(d, ignore_errors=True)
        return True

    def cleanup_task(self, task_id):
        with self._lock:
            tid = str(task_id or "")
            for tk in [k for k, v in self._tickets.items() if v.get("task_id") == tid]:
                self._tickets.pop(tk, None)
        self._safe_rmtree(task_id)

    def cleanup_startup(self):
        try:
            os.makedirs(self.stage_root, exist_ok=True)
            names = os.listdir(self.stage_root)
        except OSError:
            return
        for name in names:
            if _LOCAL_TASK_ID_RE.fullmatch(name):
                self._safe_rmtree(name)

    def collect_files(self, task_id, files_hint=None):
        task_dir = self._task_dir(task_id)
        if not task_dir or not os.path.isdir(task_dir):
            return []
        root_real = os.path.realpath(task_dir)
        candidates = []
        if isinstance(files_hint, (list, tuple)):
            candidates = [p for p in files_hint if isinstance(p, str)]
        else:
            for dp, _, fns in os.walk(task_dir):
                for fn in fns:
                    if fn.startswith(".") or fn.startswith("_ffmpeg_"):
                        continue
                    if fn in ("__bundle.zip", "__bundle.zip.tmp"):
                        continue
                    candidates.append(os.path.join(dp, fn))
        out = []
        seen = set()
        for p in sorted(candidates):
            if os.path.basename(p).startswith("_ffmpeg_"):
                continue
            if os.path.splitext(p)[1].lower() not in _LOCAL_ALLOWED_EXT:
                continue
            real = os.path.realpath(p)
            if not real.startswith(root_real + os.sep):
                continue
            if not os.path.isfile(real) or real in seen:
                continue
            seen.add(real)
            out.append(real)
        return out

    def _build_zip(self, task_dir, files, title):
        zip_path = os.path.join(task_dir, "__bundle.zip")
        tmp_path = zip_path + ".tmp"
        try:
            z_mtime = os.path.getmtime(zip_path) if os.path.isfile(zip_path) else 0
            fresh = z_mtime and all(os.path.getmtime(f) <= z_mtime for f in files)
            if not fresh:
                with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                    for f in files:
                        arc = os.path.relpath(f, task_dir).replace(os.sep, "/")
                        zf.write(f, arcname=arc)
                os.replace(tmp_path, zip_path)
        finally:
            if os.path.isfile(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        clean_title = re.sub(r'[\\/:*?"<>|\r\n\x00]+', "_", str(title or "")).strip()[:60]
        name = (clean_title or "本地文件-" + task_dir.rsplit(os.sep, 1)[-1][:8]) + ".zip"
        return zip_path, name

    def prepare(self, task_id, title="", files_hint=None):
        task_dir = self._task_dir(task_id)
        if not task_dir:
            return {"ok": False, "expired": True, "error": "本地暂存目录无效"}
        files = self.collect_files(task_id, files_hint)
        if not files:
            return {"ok": False, "expired": True,
                    "error": "本地暂存文件已清理或不存在，请重新下载"}
        try:
            if len(files) == 1:
                serve_path, filename, mode = files[0], os.path.basename(files[0]), "file"
            else:
                serve_path, filename = self._build_zip(task_dir, files, title)
                mode = "zip"
        except Exception as e:
            return {"ok": False, "error": "打包本地文件失败：%s" % str(e)[:120]}
        ticket = secrets.token_urlsafe(24)
        now = time.time()
        entry = {
            "task_id": str(task_id), "task_dir": task_dir, "path": serve_path,
            "filename": filename, "created": now, "last_touch": now,
            "expires": now + _LOCAL_TICKET_TTL, "uses": 200, "refs": 0, "done": False,
        }
        with self._lock:
            self._tickets[ticket] = entry
        return {"ok": True, "url": "/api/local_dl?ticket=" + quote(ticket, safe=""),
                "mode": mode, "name": filename, "count": len(files)}

    def _release_ref(self, entry, completed):
        task_id = entry["task_id"]
        remove_dir = False
        with self._lock:
            entry["refs"] = max(0, int(entry.get("refs") or 0) - 1)
            entry["last_touch"] = time.time()
            if completed:
                entry["done"] = True
            group = [v for v in self._tickets.values() if v.get("task_id") == task_id]
            any_reader = any(v.get("refs", 0) > 0 for v in group)
            any_done = any(v.get("done") for v in group)
            if not any_reader and any_done:
                for tk in [k for k, v in self._tickets.items() if v.get("task_id") == task_id]:
                    self._tickets.pop(tk, None)
                remove_dir = True
        if remove_dir:
            self._safe_rmtree(task_id)

    def serve(self, handler, params):
        def _qp(name):
            v = (params or {}).get(name)
            if isinstance(v, (list, tuple)):
                return v[0] if v else ""
            return v or ""

        ticket = str(_qp("ticket") or "").strip()
        now = time.time()
        entry = None
        with self._lock:
            e = self._tickets.get(ticket)
            if e and now >= e.get("expires", 0):
                self._tickets.pop(ticket, None)
                e = None
            if e and int(e.get("uses") or 0) > 0:
                e["uses"] -= 1
                e["refs"] = int(e.get("refs") or 0) + 1
                e["last_touch"] = now
                entry = e
        if entry is None:
            try:
                handler._json({"ok": False, "error": "下载链接已过期或已被使用完，请重新获取"}, 410)
            except Exception:
                pass
            return

        completed = False
        try:
            serve_path = entry["path"]
            task_dir_real = os.path.realpath(entry["task_dir"])
            real = os.path.realpath(serve_path)
            if (os.path.dirname(task_dir_real) != os.path.realpath(self.stage_root)
                    or not real.startswith(task_dir_real + os.sep)
                    or not os.path.isfile(real)):
                handler._json({"ok": False, "error": "本地暂存文件已清理，请重新下载"}, 410)
                return
            size = os.path.getsize(real)
            rng = _parse_range_header(handler.headers.get("Range"), size)
            if rng is None:
                handler.close_connection = True
                handler.send_response(416)
                handler.send_header("Content-Range", "bytes */%d" % size)
                handler.send_header("Content-Length", "0")
                handler.send_header("Connection", "close")
                handler.end_headers()
                return
            start, end, is_range = rng
            length = max(0, end - start + 1)
            ext = os.path.splitext(real)[1].lower()
            ct = _LOCAL_MIME.get(ext, "application/octet-stream")
            handler.close_connection = True
            handler.send_response(206 if is_range else 200)
            handler.send_header("Content-Type", ct)
            handler.send_header("Content-Length", str(length))
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Disposition", _disposition_header(entry["filename"]))
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("X-Accel-Buffering", "no")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Connection", "close")
            if is_range:
                handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            handler.end_headers()
            try:
                handler.connection.settimeout(60)
            except Exception:
                pass
            sent = 0
            with open(real, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(262144, remaining))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
                    sent += len(chunk)
            # 仅完整文件（200）写满才清理暂存；部分 Range（206）完成后保留供后续分段/续传。
            completed = (not is_range and sent == length)
        except Exception:
            completed = False
        finally:
            self._release_ref(entry, completed)

    def start_gc(self):
        with self._lock:
            if self._gc_thread is not None:
                return
            self._gc_stop.clear()
            t = threading.Thread(target=self._gc_loop, name="dydl-local-stage-gc", daemon=True)
            self._gc_thread = t
            t.start()

    def stop_gc(self):
        self._gc_stop.set()

    def _sweep_once(self):
        now = time.time()
        to_remove = []
        with self._lock:
            by_task = {}
            for tk, v in self._tickets.items():
                if now >= v.get("expires", 0) and v.get("refs", 0) == 0:
                    self._tickets.pop(tk, None)
                    continue
                by_task.setdefault(v.get("task_id"), []).append(v)
            for tid, entries in by_task.items():
                if not tid or any(v.get("refs", 0) > 0 for v in entries):
                    continue
                last_touch = max(v.get("last_touch", 0) for v in entries)
                created = min(v.get("created", now) for v in entries)
                if now - last_touch > _LOCAL_IDLE_CLEAN_S or now - created > _LOCAL_HARD_AGE_S:
                    for tk in [k for k, v in self._tickets.items() if v.get("task_id") == tid]:
                        self._tickets.pop(tk, None)
                    to_remove.append(tid)
            active_tids = {v.get("task_id") for v in self._tickets.values()}
        try:
            for name in os.listdir(self.stage_root):
                if not _LOCAL_TASK_ID_RE.fullmatch(name) or name in active_tids:
                    continue
                d = self._task_dir(name)
                if d and now - os.path.getmtime(d) > _LOCAL_IDLE_CLEAN_S:
                    to_remove.append(name)
        except OSError:
            pass
        for tid in set(to_remove):
            self._safe_rmtree(tid)

    def _gc_loop(self):
        while not self._gc_stop.wait(30.0):
            try:
                self._sweep_once()
            except Exception:
                pass


def _move_into(src, dest):
    """尽量用原子 rename；DATA_DIR 与下载目录跨文件系统时回退 shutil.move。"""
    try:
        os.replace(src, dest)
    except OSError as e:
        if getattr(e, "errno", None) == errno.EXDEV:
            shutil.move(src, dest)
        else:
            raise


class DownloadCancelled(Exception):
    pass


class ExpiredMediaError(Exception):
    pass


def validate_download_dir(value):
    raw = str(value or "").strip()
    if not raw:
        return True, ""
    if "\x00" in raw:
        return False, "下载目录包含非法字符"
    if os.environ.get("DY_ALLOW_ANY_DOWNLOAD_DIR") == "1":
        p = os.path.abspath(os.path.expanduser(raw))
        return True, p
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        return False, "下载目录必须是绝对路径"
    real = os.path.realpath(expanded)
    roots = [os.path.realpath(DOWNLOAD_DIR), os.path.realpath(BASE_DIR)]
    env_dir = os.environ.get("DY_DOWNLOAD_DIR")
    if env_dir:
        roots.append(os.path.realpath(env_dir))
    for root in roots:
        if real == root or real.startswith(root + os.sep):
            try:
                os.makedirs(real, exist_ok=True)
            except OSError as e:
                return False, "无法创建下载目录：%s" % str(e)[:80]
            return True, os.path.abspath(expanded)
    return False, "下载目录必须在程序目录或默认 downloads 目录内"


def get_download_base(cfg=None):
    cfg = cfg if cfg is not None else db.get_config()
    d = str(cfg.get("download_dir") or "").strip()
    if d:
        return os.path.abspath(os.path.expanduser(d))
    return DOWNLOAD_DIR


def _ext_from_ct(ct, url="", default=""):
    ct = str(ct or "").split(";")[0].strip().lower()
    table = {
        "image/webp": ".webp", "image/jpeg": ".jpg", "image/jpg": ".jpg",
        "image/png": ".png", "image/gif": ".gif", "video/mp4": ".mp4",
        "video/x-flv": ".flv", "video/quicktime": ".mov",
    }
    if ct in table:
        return table[ct]
    path = str(url or "").split("?", 1)[0].lower()
    for suf in (".mp4", ".webp", ".jpg", ".jpeg", ".png", ".gif", ".mov", ".flv"):
        if path.endswith(suf):
            return ".jpg" if suf == ".jpeg" else suf
    return default


def _download_file(session, url, dest_tmp, cancel_ev, on_bytes=None, timeout=30, speed_limit=0):
    if cancel_ev is not None and cancel_ev.is_set():
        raise DownloadCancelled()
    if not url:
        raise RuntimeError("下载地址为空")
    resp = None
    try:
        resp = session.get(url, stream=True, timeout=timeout, headers={
            "Referer": "https://www.douyin.com/",
        })
        status = int(resp.status_code or 0)
        if status in (403, 404, 410):
            raise ExpiredMediaError("媒体地址失效（HTTP %s）" % status)
        if status not in (200, 206):
            raise RuntimeError("媒体下载失败（HTTP %s）" % status)
        ct = resp.headers.get("content-type", "") or ""
        ctl = ct.split(";")[0].strip().lower()
        if ctl.startswith("text/") or "json" in ctl:
            raise ExpiredMediaError("媒体地址返回非媒体内容（%s）" % ctl)
        try:
            total = int(resp.headers.get("content-length") or 0)
        except Exception:
            total = 0
        done = 0
        speed_bps = max(0, int(speed_limit or 0)) * 1024
        started = time.monotonic()
        os.makedirs(os.path.dirname(dest_tmp) or ".", exist_ok=True)
        with open(dest_tmp, "wb") as f:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if cancel_ev is not None and cancel_ev.is_set():
                    raise DownloadCancelled()
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if speed_bps > 0:
                    target = done / speed_bps
                    delay = target - (time.monotonic() - started)
                    if delay > 0:
                        if cancel_ev is not None:
                            if cancel_ev.wait(delay):
                                raise DownloadCancelled()
                        else:
                            time.sleep(delay)
                if on_bytes:
                    try:
                        on_bytes(done, total)
                    except Exception:
                        pass
        if done <= 0:
            raise RuntimeError("下载内容为空")
        # HTTP 200 不等于完整下载：已知 Content-Length 时校验落盘字节数，
        # 避免连接中途断开却把残缺文件写成成功并进入历史/网盘。
        if total > 0 and done != total:
            raise RuntimeError("下载内容不完整（%d/%d）" % (done, total))
        return {"content_type": ctl, "size": done, "total": total}
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if cancel_ev is not None and cancel_ev.is_set() and os.path.isfile(dest_tmp):
            try:
                os.remove(dest_tmp)
            except OSError:
                pass


MIN_MULTITHREAD_BYTES = 256 * 1024


def _content_range_total(value):
    # Content-Range: bytes 0-0/854614
    try:
        text = str(value or "")
        if "/" not in text:
            return 0
        total = text.rsplit("/", 1)[1].strip()
        if total == "*":
            return 0
        n = int(total)
        return n if n > 0 else 0
    except Exception:
        return 0


def _media_content_type_ok(ctl, kind):
    ctl = str(ctl or "").strip().lower()
    if not ctl or ctl == "application/octet-stream":
        return True
    if kind == "video":
        return ctl.startswith("video/")
    return ctl.startswith("image/")


def _download_video_ranges(session_factory, url, dest_tmp, total, threads, cancel_ev,
                           on_bytes=None, timeout=30):
    """按 HTTP Range 分片并发下载并合并；失败时清理分片。"""
    threads = max(1, min(int(threads or 1), 8))
    chunk = max(1, (int(total) + threads - 1) // threads)
    ranges = []
    start = 0
    idx = 0
    while start < int(total):
        end = min(int(total) - 1, start + chunk - 1)
        ranges.append((start, end, idx))
        start = end + 1
        idx += 1
    part_paths = [dest_tmp + ".part%d" % i for i in range(len(ranges))]
    abort = threading.Event()
    done_lock = threading.Lock()
    done = [0]
    real_errors = []

    def _worker(start_pos, end_pos, part_idx):
        path = part_paths[part_idx]
        sess = session_factory()
        resp = None
        try:
            resp = sess.get(url, stream=True, timeout=timeout, headers={
                "Referer": "https://www.douyin.com/",
                "Range": "bytes=%d-%d" % (start_pos, end_pos),
            })
            status = int(resp.status_code or 0)
            if status in (403, 404, 410):
                raise ExpiredMediaError("媒体地址失效（HTTP %s）" % status)
            if status != 206:
                raise RuntimeError("Range 下载失败（HTTP %s）" % status)
            cr = str(resp.headers.get("content-range") or "")
            try:
                _rng = cr.split(" ", 1)[1].split("/", 1)[0]
                _a, _b = _rng.split("-", 1)
                if int(_a) != start_pos or int(_b) != end_pos:
                    raise RuntimeError("Range 响应范围不匹配：%s" % cr)
            except RuntimeError:
                raise
            except Exception:
                raise RuntimeError("Range 响应缺少有效的 Content-Range")
            ctl = str(resp.headers.get("content-type", "") or "").split(";")[0].strip().lower()
            if not _media_content_type_ok(ctl, "video"):
                raise ExpiredMediaError("媒体地址返回非视频内容（%s）" % ctl)
            expect_len = end_pos - start_pos + 1
            wrote = 0
            with open(path, "wb") as f:
                for piece in resp.iter_content(chunk_size=64 * 1024):
                    if cancel_ev is not None and cancel_ev.is_set():
                        raise DownloadCancelled()
                    if abort.is_set():
                        return
                    if not piece:
                        continue
                    f.write(piece)
                    wrote += len(piece)
                    with done_lock:
                        done[0] += len(piece)
                        cur = done[0]
                    if on_bytes:
                        try:
                            on_bytes(cur, total)
                        except Exception:
                            pass
            if wrote != expect_len:
                raise RuntimeError("Range 分片长度不匹配（%d/%d）" % (wrote, expect_len))
        except Exception as e:
            real_errors.append(e)
            abort.set()
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            try:
                sess.close()
            except Exception:
                pass

    try:
        with ThreadPoolExecutor(max_workers=len(ranges)) as pool:
            futs = [pool.submit(_worker, a, b, i) for (a, b, i) in ranges]
            for f in futs:
                try:
                    f.result()
                except Exception as e:
                    real_errors.append(e)
        if cancel_ev is not None and cancel_ev.is_set():
            raise DownloadCancelled()
        if abort.is_set() or real_errors:
            for e in real_errors:
                if isinstance(e, ExpiredMediaError):
                    raise e
            raise (real_errors[0] if real_errors else RuntimeError("Range 分片下载失败"))
        with open(dest_tmp, "wb") as out:
            for path in part_paths:
                with open(path, "rb") as f:
                    shutil.copyfileobj(f, out, length=1024 * 1024)
        if os.path.getsize(dest_tmp) != int(total):
            raise RuntimeError("分片合并后文件大小不匹配")
        return {"content_type": "video/*", "size": int(total), "total": int(total)}
    finally:
        for path in part_paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass


def _download_video(session, url, dest_tmp, cancel_ev, threads=1, on_bytes=None,
                    timeout=30, speed_limit=0, session_factory=None):
    """视频下载：线程数>1 且限速=0 时尝试 Range 分片并发，否则单流下载。"""
    try:
        threads = max(1, min(8, int(threads or 1)))
    except Exception:
        threads = 1
    try:
        speed_limit = max(0, int(speed_limit or 0))
    except Exception:
        speed_limit = 0
    if threads <= 1 or speed_limit > 0 or session_factory is None:
        return _download_file(session, url, dest_tmp, cancel_ev, on_bytes=on_bytes,
                              timeout=timeout, speed_limit=speed_limit)
    # 先探测 Range 是否可用；不可用时回退单流。
    resp = None
    try:
        resp = session.get(url, stream=True, timeout=timeout, headers={
            "Referer": "https://www.douyin.com/",
            "Range": "bytes=0-0",
        })
        status = int(resp.status_code or 0)
        if status in (403, 404, 410):
            raise ExpiredMediaError("媒体地址失效（HTTP %s）" % status)
        if status == 206:
            total = _content_range_total(resp.headers.get("content-range"))
            ctl = str(resp.headers.get("content-type", "") or "").split(";")[0].strip().lower()
            if not _media_content_type_ok(ctl, "video"):
                raise ExpiredMediaError("媒体地址返回非视频内容（%s）" % ctl)
            if total >= MIN_MULTITHREAD_BYTES:
                resp.close()
                resp = None
                try:
                    return _download_video_ranges(session_factory, url, dest_tmp, total, threads,
                                                  cancel_ev, on_bytes=on_bytes, timeout=timeout)
                except (DownloadCancelled, ExpiredMediaError):
                    raise
                except Exception:
                    # 分片失败时回退单流；若单流仍失败由外层决定是否换下一个 URL
                    return _download_file(session, url, dest_tmp, cancel_ev,
                                          on_bytes=on_bytes, timeout=timeout,
                                          speed_limit=speed_limit)
        elif status not in (200, 206):
            raise RuntimeError("媒体下载失败（HTTP %s）" % status)
    except ExpiredMediaError:
        raise
    except Exception:
        # 探测阶段网络异常：交给单流下载再试一次
        pass
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
    return _download_file(session, url, dest_tmp, cancel_ev, on_bytes=on_bytes,
                          timeout=timeout, speed_limit=0)


DEFAULT_FOLDER_TEMPLATE = "{author_dir}/{type}/{date}-{title}"
DEFAULT_FILE_TEMPLATE = "{title}-{author}-{id}"
MAX_FILE_BASE_CHARS = 80
_TITLE_MARKER = "__DY_TITLE_MARKER__"


def build_file_base(template, variables):
    """渲染文件名主体；超过长度上限时只压缩 title，保留作者/ID/日期。"""
    tpl = str(template or "").strip() or DEFAULT_FILE_TEMPLATE
    full = render_template(tpl, variables, default=DEFAULT_FILE_TEMPLATE, segment_max=4096).replace("/", "_")
    if len(full) <= MAX_FILE_BASE_CHARS:
        return full
    title = str(variables.get("title") or "无标题")
    probe_vars = dict(variables)
    probe_vars["title"] = _TITLE_MARKER
    probe = render_template(tpl, probe_vars, default=DEFAULT_FILE_TEMPLATE, segment_max=4096).replace("/", "_")
    count = probe.count(_TITLE_MARKER)
    if not count:
        return full
    overhead = len(probe) - len(_TITLE_MARKER) * count
    avail = max(1, (MAX_FILE_BASE_CHARS - overhead) // count)
    short = sanitize_filename(title, avail)
    out_vars = dict(variables)
    out_vars["title"] = short
    return render_template(tpl, out_vars, default=DEFAULT_FILE_TEMPLATE, segment_max=4096).replace("/", "_")
# 收藏夹/喜欢来源：去掉模板里的作者层，放到固定来源目录下
_SOURCE_FOLDER_PREFIX = {
    "likes": "收藏夹/我的喜欢",
    "favorites": "收藏夹/我的收藏",
}


def normalize_source(source):
    s = str(source or "").strip().lower()
    if s in ("like", "likes", "喜欢", "点赞"):
        return "likes"
    if s in ("favorite", "favorites", "fav", "收藏", "我的收藏"):
        return "favorites"
    return ""


def strip_author_folder_layer(template):
    """来源目录模式：去掉模板中的作者层（含 {author} 的路径段）。"""
    parts = [p.strip() for p in str(template or "").split("/") if p.strip()]
    kept = [p for p in parts if "{author}" not in p and "{author_dir}" not in p]
    return "/".join(kept) or "{type}/{date}-{title}"


def render_folder_template(folder_template, variables, source=""):
    tpl = str(folder_template or "").strip() or DEFAULT_FOLDER_TEMPLATE
    src = normalize_source(source)
    prefix = _SOURCE_FOLDER_PREFIX.get(src)
    if prefix:
        tpl = (prefix + "/" + strip_author_folder_layer(tpl)).strip("/")
    return render_template(tpl, variables, default=DEFAULT_FOLDER_TEMPLATE)


class DownloadManager:
    def __init__(self, log_fn=None):
        self._log = log_fn or (lambda level, msg: None)
        self._lock = threading.RLock()
        self._tasks = {}
        self._cancel_events = {}
        self._done_callbacks = {}
        self._pending_run = set()  # 已入队但 _run 尚未取出的 task_id，防清理误删取消事件
        self.finished_hook = None
        self.local_cleaner = None
        self._version_seq = int(time.time() * 1000)
        self._executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_CAP + 2,
                                            thread_name_prefix="dydl")
        self._local_executor = ThreadPoolExecutor(max_workers=LOCAL_CONCURRENT_CAP,
                                                  thread_name_prefix="dydl-local")
        self._gate_cv = threading.Condition()
        self._running = 0
        self._local_gate_cv = threading.Condition()
        self._local_running = 0

    # ---------------------------- 任务表 ----------------------------
    def _set(self, task_id, **kw):
        with self._lock:
            t = self._tasks.get(task_id)
            if t is not None:
                t.update(kw)
                self._version_seq += 1
                t["_v"] = self._version_seq

    def _get(self, task_id):
        with self._lock:
            t = self._tasks.get(task_id)
            return dict(t) if t else None

    def find_active(self, aweme_id, target=None):
        aid = str(aweme_id or "")
        if not aid:
            return None
        with self._lock:
            for t in self._tasks.values():
                if t.get("aweme_id") != aid or t.get("status") not in ("queued", "downloading"):
                    continue
                if target is not None:
                    t_target = "local" if t.get("target") == "local" else "server"
                    want_target = "local" if target == "local" else "server"
                    if t_target != want_target:
                        continue
                return dict(t)
        return None

    def get_task(self, task_id):
        return self._get(task_id)

    def _clean_local_stage(self, task_id):
        fn = self.local_cleaner
        if callable(fn):
            try:
                fn(task_id)
            except Exception:
                pass
        return None

    @staticmethod
    def _queue_payload(task, item):
        """download_queue 落库负载：只保存恢复所需的最小元数据，不存媒体直链/图像列表。"""
        payload = {"source": task.get("source") or ""}
        aid = str(task.get("aweme_id") or "").strip()
        if aid:
            payload["aweme_id"] = aid
        sec = str(task.get("monitor_sec_uid") or "").strip()
        if sec:
            payload["auto"] = {"sec_uid": sec}
        if isinstance(item, dict) and item:
            meta = {}
            for key in ("aweme_id", "kind", "title", "author", "cover", "sec_uid",
                        "author_uid", "author_unique_id", "publish_time",
                        "duration_sec", "desc"):
                if key in item and item.get(key) is not None:
                    meta[key] = item.get(key)
            if meta:
                payload["item"] = meta
        return payload

    @staticmethod
    def _item_has_media(item):
        if not isinstance(item, dict):
            return False
        return bool(item.get("video_urls") or item.get("images"))

    def submit(self, source_url, item=None, restored=False, task_id=None, source="",
               on_done=None, aweme_id="", monitor_sec_uid="", target="server"):
        task_id = str(task_id or uuid.uuid4().hex[:12])
        now = time.time()
        item = item or {}
        src = normalize_source(source or item.get("_source") or "")
        auto_sec = str(monitor_sec_uid or item.get("monitor_sec_uid") or "").strip()
        target = "local" if target == "local" else "server"
        task = {
            "task_id": task_id,
            "source_url": str(source_url or ""),
            "aweme_id": str(aweme_id or item.get("aweme_id") or ""),
            "kind": str(item.get("kind") or ""),
            "title": str(item.get("title") or "解析中…"),
            "author": str(item.get("author") or ""),
            "cover": str(item.get("cover") or ""),
            "status": "queued",
            "progress": 0,
            "message": "排队中",
            "error_code": "",
            "files": [],
            "created_at": now,
            "finished_at": 0,
            "restored": bool(restored),
            "source": src,
            "monitor_sec_uid": auto_sec,
            "target": target,
            "_item": item or None,
        }
        with self._lock:
            self._tasks[task_id] = task
            self._version_seq += 1
            task["_v"] = self._version_seq
            self._cancel_events[task_id] = threading.Event()
            if callable(on_done):
                self._done_callbacks[task_id] = on_done
        try:
            # 本地转存不进 download_queue（重启不恢复），使用独立线程池与并发槽
            if target != "local":
                db.queue_add(task_id, task["source_url"], self._queue_payload(task, item))
            with self._lock:
                self._pending_run.add(task_id)
            if target == "local":
                self._local_executor.submit(self._run, task_id)
            else:
                self._executor.submit(self._run, task_id)
        except Exception:
            with self._lock:
                self._tasks.pop(task_id, None)
                self._cancel_events.pop(task_id, None)
                self._done_callbacks.pop(task_id, None)
                self._pending_run.discard(task_id)
            try:
                db.queue_remove(task_id)
            except Exception:
                pass
            raise
        return self.public_task(task_id)

    def submit_checked(self, source_url, item=None, source="", on_done=None,
                       aweme_id="", monitor_sec_uid="", force=False, target="server"):
        """原子地检查历史/活跃任务后入队，返回 (task, status)。

        status: submitted / downloaded / active。检查与入队在同一把锁内完成，
        避免手动下载、自动监控并发时同时通过检查产生重复任务。
        """
        item = item or {}
        aid = str(aweme_id or item.get("aweme_id") or "").strip()
        target = "local" if target == "local" else "server"
        with self._lock:
            if aid and not force and target != "local":
                try:
                    if db.history_get(aid):
                        return None, "downloaded"
                except Exception:
                    pass
            if aid:
                active = self.find_active(aid, target=target)
                if active:
                    return active, "active"
            task = self.submit(source_url, item, source=source, on_done=on_done,
                               aweme_id=aweme_id, monitor_sec_uid=monitor_sec_uid,
                               target=target)
            return task, "submitted"

    def public_task(self, task_id):
        t = self._get(task_id)
        if not t:
            return None
        is_local = t.get("target") == "local"
        return {
            "task_id": t["task_id"],
            "target": "local" if is_local else "server",
            "aweme_id": t.get("aweme_id") or "",
            "kind": t.get("kind") or "",
            "title": t.get("title") or "",
            "author": t.get("author") or "",
            "cover": t.get("cover") or "",
            "status": t["status"],
            "progress": int(t.get("progress") or 0),
            "message": t.get("message") or "",
            "error_code": t.get("error_code") or "",
            "files": [] if is_local else list(t.get("files") or []),
            "created_at": t.get("created_at") or 0,
            "finished_at": t.get("finished_at") or 0,
            "_v": int(t.get("_v") or 0),
        }

    def status(self, since=None):
        with self._lock:
            versions = {tid: int(t.get("_v") or 0) for tid, t in self._tasks.items()}
            if isinstance(since, dict):
                changed = {}
                removed = []
                for tid, t in self._tasks.items():
                    v = int(t.get("_v") or 0)
                    try:
                        prev = int(since.get(tid, -1))
                    except (TypeError, ValueError):
                        prev = -1
                    if prev < 0 or v > prev:
                        item = self.public_task(tid)
                        if item:
                            changed[tid] = item
                removed = [str(tid) for tid in since.keys() if tid not in self._tasks]
                active = sum(1 for t in self._tasks.values()
                             if t.get("status") in ("queued", "downloading"))
                return {
                    "changed": changed,
                    "removed": removed,
                    "versions": versions,
                    "active": active,
                    "running": self._running,
                    "total": len(self._tasks),
                }
            rows = [self.public_task(tid) for tid in self._tasks]
            rows = [r for r in rows if r]
            active = sum(1 for r in rows if r["status"] in ("queued", "downloading"))
        rows.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        return {
            "tasks": rows[:80],
            "active": active,
            "running": self._running,
            "total": len(rows),
            "versions": versions,
        }

    def cancel(self, task_id):
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.get("status") not in ("queued", "downloading"):
                return False
            ev = self._cancel_events.get(task_id)
            if ev:
                ev.set()
            if t.get("status") == "queued":
                self._set(task_id, status="cancelled", message="已取消",
                          finished_at=time.time())
            else:
                self._set(task_id, message="正在取消…")
        db.queue_remove(task_id)
        return True

    def clear_finished(self):
        removed = 0
        removed_local = []
        with self._lock:
            for tid in list(self._tasks):
                if self._tasks[tid].get("status") in ("done", "error", "cancelled"):
                    if self._tasks[tid].get("target") == "local":
                        removed_local.append(tid)
                    self._tasks.pop(tid, None)
                    if tid not in self._pending_run:
                        self._cancel_events.pop(tid, None)
                    removed += 1
        for tid in removed_local:
            self._clean_local_stage(tid)
        return removed

    def remove_finished(self, task_id):
        """删除单条已结束任务；活跃任务拒绝删除。返回 (ok, error)。"""
        with self._lock:
            t = self._tasks.get(task_id)
            if not t:
                return False, "任务不存在"
            if t.get("status") not in ("done", "error", "cancelled"):
                return False, "只有已结束的任务可以删除"
            self._tasks.pop(task_id, None)
            if task_id not in self._pending_run:
                self._cancel_events.pop(task_id, None)
                self._done_callbacks.pop(task_id, None)
        was_local = t.get("target") == "local"
        try:
            db.queue_remove(task_id)
        except Exception:
            pass
        if was_local:
            self._clean_local_stage(task_id)
        return True, ""

    def _prune_finished(self, max_total=300, keep=150):
        """任务表超过上限时淘汰最旧的已结束任务，避免长期运行内存持续增长。"""
        with self._lock:
            if len(self._tasks) <= max_total:
                return 0
            finished = [(tid, t) for tid, t in self._tasks.items()
                        if t.get("status") in ("done", "error", "cancelled")]
            finished.sort(key=lambda kv: (kv[1].get("finished_at")
                                         or kv[1].get("created_at") or 0))
            remove_n = max(0, len(finished) - keep)
            for tid, _ in finished[:remove_n]:
                self._tasks.pop(tid, None)
                if tid not in self._pending_run:
                    self._cancel_events.pop(tid, None)
                    self._done_callbacks.pop(tid, None)
            return remove_n

    def _drop_item(self, task_id):
        """任务已开始解析/下载后释放 _item（可能含大量图片/视频 URL）。"""
        with self._lock:
            t = self._tasks.get(task_id)
            if t is not None and t.get("_item"):
                t["_item"] = None

    def _task_aweme_id(self, task):
        """尽量从任务字段或源链接提取 aweme_id（不联网，仅解析 URL）。"""
        aid = str(task.get("aweme_id") or "").strip()
        if aid:
            return aid
        try:
            from ..douyin.links import parse_target
            tgt = parse_target(task.get("source_url") or "")
            return str((tgt or {}).get("aweme_id") or "").strip()
        except Exception:
            return ""

    def task_auto_context(self, task_id):
        """返回自动监控上下文 (sec_uid, aweme_id)；非自动任务返回 None。"""
        t = self._get(task_id)
        if not t:
            return None
        sec = str(t.get("monitor_sec_uid") or "").strip()
        if not sec:
            return None
        return sec, self._task_aweme_id(t)

    def retry(self, task_id, on_done=None):
        """重试已结束任务；返回 (task, reason)，reason 为空表示已提交。"""
        with self._lock:
            t = self._get(task_id)
            if not t or not t.get("source_url"):
                return None, "任务不存在或无法重试"
            if t.get("status") in ("queued", "downloading"):
                return self.public_task(task_id), ""
            target = "local" if t.get("target") == "local" else "server"
            aid = self._task_aweme_id(t)
            if aid:
                if target != "local":
                    try:
                        if db.history_get(aid):
                            return None, "该作品已下载过，无需重试"
                    except Exception:
                        pass
                try:
                    if self.find_active(aid, target=target):
                        return None, "该作品正在下载中，请稍候"
                except Exception:
                    pass
            auto_sec = str(t.get("monitor_sec_uid") or "").strip()
            task = self.submit(t["source_url"], None, restored=True,
                               source=t.get("source") or "", on_done=on_done,
                               aweme_id=aid, monitor_sec_uid=auto_sec,
                               target=target)
            return task, ""

    def restore_pending(self, on_done_factory=None):
        rows = db.queue_load()
        if not rows:
            return 0
        restored = 0
        for r in rows:
            try:
                payload = r.get("item") if isinstance(r.get("item"), dict) else {}
                meta = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                aid = str(payload.get("aweme_id") or meta.get("aweme_id") or "").strip()
                auto = payload.get("auto") if isinstance(payload.get("auto"), dict) else {}
                auto_sec = str(auto.get("sec_uid") or "").strip()
                if aid:
                    try:
                        if db.history_get(aid):
                            db.queue_remove(r["task_id"])
                            self._log("info", "恢复任务跳过：作品 %s 已下载" % aid)
                            continue
                    except Exception:
                        pass
                item = dict(meta) if meta else None
                if item is not None and aid and not item.get("aweme_id"):
                    item["aweme_id"] = aid
                on_done = None
                if callable(on_done_factory) and auto_sec and aid:
                    try:
                        on_done = on_done_factory(auto_sec, aid)
                    except Exception:
                        on_done = None
                self.submit(r.get("source_url") or "", item, restored=True,
                            task_id=r["task_id"], source=payload.get("source") or "",
                            on_done=on_done, aweme_id=aid, monitor_sec_uid=auto_sec)
                restored += 1
            except Exception as e:
                self._log("warn", "恢复任务 %s 失败：%s" % (r.get("task_id"), e))
        return restored

    # ---------------------------- 执行 ----------------------------
    def _acquire_slot(self, task_id):
        ev = self._cancel_events.get(task_id)
        t0 = self._get(task_id) or {}
        if t0.get("target") == "local":
            while True:
                if ev is not None and ev.is_set():
                    raise DownloadCancelled()
                with self._local_gate_cv:
                    if self._local_running < LOCAL_CONCURRENT_CAP:
                        self._local_running += 1
                        return
                    self._local_gate_cv.wait(0.5)
            return
        while True:
            if ev is not None and ev.is_set():
                raise DownloadCancelled()
            try:
                maxc = max(1, min(MAX_CONCURRENT_CAP, int(db.get_config().get("max_concurrent") or 2)))
            except Exception:
                maxc = 2
            with self._gate_cv:
                if self._running < maxc:
                    self._running += 1
                    return
                self._gate_cv.wait(0.5)

    def _release_slot(self, task_id):
        t0 = self._get(task_id) or {}
        if t0.get("target") == "local":
            with self._local_gate_cv:
                self._local_running = max(0, self._local_running - 1)
                self._local_gate_cv.notify_all()
            return
        with self._gate_cv:
            self._running = max(0, self._running - 1)
            self._gate_cv.notify_all()

    def _run(self, task_id):
        ev = self._cancel_events.get(task_id) or threading.Event()
        acquired = False
        final_status = "error"
        final_message = ""
        try:
            if ev.is_set():
                raise DownloadCancelled()
            self._acquire_slot(task_id)
            acquired = True
            if ev.is_set():
                raise DownloadCancelled()
            task = self._get(task_id) or {}
            is_local = task.get("target") == "local"
            local_root = os.path.join(LOCAL_STAGE_ROOT, task_id) if is_local else ""
            self._set(task_id, status="downloading", progress=2, message="解析作品…")
            cfg = db.get_config()
            source_url = task.get("source_url") or ""
            source_kind = task.get("source") or ""
            item = None
            if not task.get("restored"):
                item = task.get("_item")
                if not self._item_has_media(item):
                    item = None
            if not item:
                self._set(task_id, message="重新解析作品…", progress=3)
                items, errors = resolve_text(source_url, cfg, max_links=1)
                if not items:
                    raise RuntimeError(errors[0] if errors else "作品解析失败")
                item = items[0]
            self._drop_item(task_id)
            self._set(task_id, aweme_id=item.get("aweme_id") or task.get("aweme_id") or "",
                      kind=item.get("kind") or "", title=item.get("title") or "",
                      author=item.get("author") or "", cover=item.get("cover") or "")
            try:
                files = self._download_item(task_id, item, cfg, ev, source=source_kind,
                                            root_dir=local_root)
            except ExpiredMediaError:
                # 媒体直链过期：重新解析一次再试
                self._set(task_id, message="媒体链接过期，重新解析…", progress=5)
                items2, errors2 = resolve_text(source_url, cfg, max_links=1, fresh=True)
                if not items2:
                    raise RuntimeError("媒体链接过期，重新解析失败：%s" % (errors2[0] if errors2 else ""))
                item2 = items2[0]
                self._set(task_id, aweme_id=item2.get("aweme_id") or "",
                          kind=item2.get("kind") or "", title=item2.get("title") or "",
                          author=item2.get("author") or "", cover=item2.get("cover") or "")
                files = self._download_item(task_id, item2, cfg, ev, source=source_kind,
                                            root_dir=local_root)
                item = item2
            if ev.is_set():
                for _p in files:
                    try:
                        if os.path.isfile(_p):
                            os.remove(_p)
                    except OSError:
                        pass
                raise DownloadCancelled()
            if not is_local:
                _hist_err = None
                for _h_attempt in range(3):
                    try:
                        db.history_add(item, files)
                        _hist_err = None
                        break
                    except Exception as _he:
                        _hist_err = _he
                        if _h_attempt < 2:
                            time.sleep(0.4 * (_h_attempt + 1))
                if _hist_err is not None:
                    raise RuntimeError("文件已保存，但写入下载历史失败：%s" % str(_hist_err)[:160])
            n = len(files)
            if item.get("kind") == "image":
                msg = "下载完成（图文 %d 张）" % len(item.get("images") or [])
            else:
                msg = "下载完成（视频）"
            if is_local:
                msg = "已准备完成，正在保存到本机"
            self._set(task_id, status="done", progress=100, message=msg,
                      files=files, finished_at=time.time())
            final_status, final_message = "done", msg
            self._log("info", "任务 %s 完成：%s" % (task_id, item.get("title") or ""))
        except DownloadCancelled:
            self._set(task_id, status="cancelled", message="已取消", finished_at=time.time())
            final_status, final_message = "cancelled", "已取消"
            self._log("info", "任务 %s 已取消" % task_id)
        except Exception as e:
            msg = str(e) or "下载失败"
            self._set(task_id, status="error", message=msg[:300],
                      error_code=getattr(e, "code", "") or "", finished_at=time.time())
            final_status, final_message = "error", msg
            self._log("error", "任务 %s 失败：%s" % (task_id, msg[:200]))
        finally:
            if acquired:
                self._release_slot(task_id)
            db.queue_remove(task_id)
            _cur_t = self._get(task_id) or {}
            _is_local = _cur_t.get("target") == "local"
            if _is_local and final_status != "done":
                self._clean_local_stage(task_id)
            with self._lock:
                cb = self._done_callbacks.pop(task_id, None)
            if cb is not None:
                try:
                    cb(task_id, final_status, final_message)
                except Exception as e:
                    self._log("warn", "任务 %s 完成回调异常：%s" % (task_id, str(e)[:160]))
            hook = self.finished_hook
            if callable(hook) and not _is_local:
                try:
                    hook(self.public_task(task_id))
                except Exception as e:
                    self._log("warn", "任务 %s 完成钩子异常：%s" % (task_id, str(e)[:160]))
            self._drop_item(task_id)
            with self._lock:
                self._pending_run.discard(task_id)
                self._cancel_events.pop(task_id, None)
            try:
                self._prune_finished()
            except Exception:
                pass

    def _resolve_author_uid(self, item):
        """作者数字 UID：优先作品字段，其次历史记录，最后查作者资料；失败回退未知UID。"""
        uid = str(item.get("author_uid") or "").strip()
        if uid:
            return uid
        sec = str(item.get("sec_uid") or "").strip()
        author = str(item.get("author") or "").strip()
        try:
            found = db.author_uid_lookup(sec_uid=sec, author=author)
            if found:
                return found
        except Exception:
            pass
        if sec:
            try:
                from ..douyin import webclient
                prof = webclient.fetch_user_profile(sec)
                u = str((prof or {}).get("uid") or "").strip()
                if u:
                    return u
            except Exception:
                pass
        return "未知UID"

    def _download_item(self, task_id, item, cfg, ev, source="", root_dir=""):
        base = root_dir or get_download_base(cfg)
        try:
            base = os.path.join(base, account.get_account_name(cfg))
        except Exception:
            base = os.path.join(base, "default")
        max_duration = max(0, int(cfg.get("max_duration") or 0))
        duration_sec = float(item.get("duration_sec") or 0)
        if max_duration > 0 and duration_sec > max_duration * 60:
            raise RuntimeError("作品时长超过下载设置上限（%d 分钟）" % max_duration)
        speed_limit = max(0, int(cfg.get("speed_limit") or 0))
        try:
            download_threads = max(1, min(8, int(cfg.get("download_threads") or 2)))
        except Exception:
            download_threads = 2
        os.makedirs(base, exist_ok=True)
        try:
            free = shutil.disk_usage(base).free
        except OSError:
            free = 0
        if free and free < MIN_FREE_BYTES:
            raise RuntimeError("磁盘空间不足（剩余 %.0f MB）" % (free / 1024 / 1024))
        uid = self._resolve_author_uid(item)
        if uid and uid != "未知UID" and not str(item.get("author_uid") or "").strip():
            try:
                item["author_uid"] = uid
            except Exception:
                pass
        # 稳定作者目录：UID<uid>_<首次昵称>，昵称变化不影响目录。
        author_info = author_dir_mod.resolve_author(
            uid if uid and uid != "未知UID" else "",
            nickname=item.get("author") or "",
            sec_uid=item.get("sec_uid") or "",
            unique_id=item.get("author_unique_id") or "",
        )
        display_author = author_info.get("first_nickname") or item.get("author") or "未知作者"
        try:
            item["author"] = display_author
        except Exception:
            pass
        vars_ = {
            "author": display_author,
            "author_dir": author_info.get("author_dir") or author_dir_mod.fallback_author_dir(display_author),
            "title": item.get("title") or "无标题",
            "date": time.strftime("%Y-%m-%d", time.localtime(int(item.get("publish_time") or 0))),
            "id": item.get("aweme_id") or "",
            "type": "图文" if item.get("kind") == "image" else "视频",
            "uid": uid or "未知UID",
        }
        folder_rel = render_folder_template(cfg.get("folder_template"), vars_, source=source)
        file_base = build_file_base(cfg.get("file_template") or DEFAULT_FILE_TEMPLATE, vars_)
        if not file_base:
            file_base = str(item.get("aweme_id") or "video")
        final_dir = safe_join(base, folder_rel)
        if not final_dir:
            raise RuntimeError("保存目录越界，请检查命名模板")
        stage = os.path.join(DATA_DIR, ".cache", "tasks", task_id)
        if os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(stage, exist_ok=True)
        _dl_headers = {"User-Agent": UA}
        if str(cfg.get("douyin_cookie") or "").strip():
            _dl_headers["Cookie"] = str(cfg.get("douyin_cookie") or "").strip()
        session = cffi_requests.Session(
            impersonate="chrome", verify=True,
            headers=_dl_headers,
        )
        proxy = str(cfg.get("proxy") or "").strip()
        if proxy:
            session.proxies = {"http": proxy, "https": proxy}

        def _new_session():
            sess = cffi_requests.Session(impersonate="chrome", verify=True, headers=_dl_headers)
            if proxy:
                sess.proxies = {"http": proxy, "https": proxy}
            return sess
        try:
            plans = []  # (stage_name, final_name)
            desc = str(item.get("desc") or "").strip()
            if desc:
                text_name = "文案.txt"
                with open(os.path.join(stage, text_name), "w", encoding="utf-8") as f:
                    f.write(desc)
                plans.append((text_name, file_base + "_文案.txt"))

            if item.get("kind") == "image":
                imgs = item.get("images") or []
                if not imgs:
                    raise RuntimeError("该图文作品没有图片")
                total = len(imgs)
                done_n = 0
                done_lock = threading.Lock()
                results = [None] * total

                def _one(idx, img):
                    url = img.get("url") if isinstance(img, dict) else str(img)
                    if not url:
                        raise RuntimeError("第 %d 张图片地址为空" % (idx + 1))
                    tmp = os.path.join(stage, "img_%03d.part" % idx)
                    _img_headers = {"User-Agent": UA}
                    if str(cfg.get("douyin_cookie") or "").strip():
                        _img_headers["Cookie"] = str(cfg.get("douyin_cookie") or "").strip()
                    sess = cffi_requests.Session(
                        impersonate="chrome", verify=True,
                        headers=_img_headers)
                    if proxy:
                        sess.proxies = {"http": proxy, "https": proxy}
                    try:
                        if ev.is_set():
                            raise DownloadCancelled()
                        res = _download_file(sess, url, tmp, ev, speed_limit=speed_limit)
                        ct = res.get("content_type") or ""
                        if ct and not ct.lower().startswith("image/"):
                            # 有的 CDN 回 application/octet-stream，按 URL 兜底
                            if ct and ct.lower() not in ("application/octet-stream",):
                                raise RuntimeError("第 %d 张图片返回非图片内容（%s）" % (idx + 1, ct))
                        ext = _ext_from_ct(ct, url, ".jpg")
                        final_stage_name = "img_%03d%s" % (idx, ext)
                        os.replace(tmp, os.path.join(stage, final_stage_name))
                        return idx, final_stage_name, ext
                    finally:
                        sess.close()

                _img_workers = 1 if speed_limit > 0 else min(3, total)
                with ThreadPoolExecutor(max_workers=_img_workers) as pool:
                    futs = [pool.submit(_one, i, im) for i, im in enumerate(imgs)]
                    for fut in futs:
                        idx, sname, ext = fut.result()
                        if ev.is_set():
                            raise DownloadCancelled()
                        with done_lock:
                            done_n += 1
                            pct = 5 + int(85 * done_n / total)
                            self._set(task_id, progress=pct,
                                      message="下载图片 %d/%d" % (done_n, total))
                        results[idx] = (sname, ext)
                for i, (sname, ext) in enumerate(results):
                    if total > 1:
                        fname = "%s_%02d%s" % (file_base, i + 1, ext)
                    else:
                        fname = "%s%s" % (file_base, ext)
                    plans.append((sname, fname))
            else:
                urls = item.get("video_urls") or []
                if not urls:
                    raise RuntimeError("该视频没有可用下载地址")
                last_err = None
                video_sname = None
                for url in urls[:4]:
                    tmp = os.path.join(stage, "video.part")
                    def _prog(done, total, _tid=task_id):
                        if total > 0:
                            pct = 5 + int(80 * min(1.0, done / total))
                            self._set(_tid, progress=pct, message="下载视频中 %d%%" % pct)
                    try:
                        res = _download_video(session, url, tmp, ev, threads=download_threads,
                                              on_bytes=_prog, speed_limit=speed_limit,
                                              session_factory=_new_session)
                        ct = (res.get("content_type") or "").lower()
                        if ct and not (ct.startswith("video/") or ct == "application/octet-stream"):
                            raise RuntimeError("视频地址返回非视频内容（%s）" % ct)
                        ext = _ext_from_ct(ct, url, ".mp4")
                        if ext not in (".mp4", ".mov", ".flv"):
                            ext = ".mp4"
                        video_sname = "video" + ext
                        os.replace(tmp, os.path.join(stage, video_sname))
                        last_err = None
                        break
                    except DownloadCancelled:
                        raise
                    except ExpiredMediaError:
                        last_err = ExpiredMediaError("视频地址失效")
                        continue
                    except Exception as e:
                        if not isinstance(last_err, ExpiredMediaError):
                            last_err = e
                        continue
                if video_sname is None:
                    if isinstance(last_err, ExpiredMediaError):
                        raise last_err
                    raise RuntimeError(str(last_err or "视频下载失败"))
                _vext = os.path.splitext(video_sname)[1] or ".mp4"
                plans.append((video_sname, file_base + _vext))
                # 封面（可选，失败不阻塞）
                if item.get("cover"):
                    try:
                        ctmp = os.path.join(stage, "cover.part")
                        cres = _download_file(session, item["cover"], ctmp, ev, timeout=6, speed_limit=speed_limit)
                        cext = _ext_from_ct(cres.get("content_type"), item["cover"], ".jpg")
                        csname = "cover" + cext
                        os.replace(ctmp, os.path.join(stage, csname))
                        plans.append((csname, file_base + "_封面" + cext))
                    except DownloadCancelled:
                        raise
                    except Exception:
                        pass
                self._set(task_id, progress=92, message="正在保存…")

            files = []
            try:
                if ev.is_set():
                    raise DownloadCancelled()
                os.makedirs(final_dir, exist_ok=True)
                for sname, fname in plans:
                    if ev.is_set():
                        raise DownloadCancelled()
                    src = os.path.join(stage, sname)
                    if not os.path.isfile(src):
                        continue
                    dest = safe_join(final_dir, fname)
                    if not dest:
                        raise RuntimeError("文件名越界")
                    _move_into(src, dest)
                    files.append(dest)
                if ev.is_set():
                    raise DownloadCancelled()
                if not files:
                    raise RuntimeError("没有生成任何文件")
                return files
            except Exception:
                for _p in files:
                    try:
                        if os.path.isfile(_p):
                            os.remove(_p)
                    except OSError:
                        pass
                raise
        finally:
            try:
                session.close()
            except Exception:
                pass
            shutil.rmtree(stage, ignore_errors=True)
