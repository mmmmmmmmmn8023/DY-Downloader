# -*- coding: utf-8 -*-
"""抖音扫码登录会话管理（主进程侧，不直接 import Playwright）。

与 qr_worker.py 子进程通信；Cookie 只暂存在内存里，由 server.py 校验并保存，
不会返回给前端，也不会写入日志。
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORKER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qr_worker.py")
START_TIMEOUT = 45.0


def _browser_python():
    env_py = (os.environ.get("DY_BROWSER_PYTHON") or "").strip()
    if env_py:
        return env_py
    venv_py = os.path.join(BASE_DIR, ".venv", "bin", "python")
    if os.path.exists(venv_py):
        return venv_py
    return sys.executable


def _worker_env():
    env = os.environ.copy()
    bpath = (os.environ.get("DY_BROWSER_PATH") or "").strip()
    if not bpath:
        local = os.path.join(BASE_DIR, ".browser")
        if os.path.isdir(local):
            bpath = local
    if bpath:
        env["PLAYWRIGHT_BROWSERS_PATH"] = bpath
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def _kill_group(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


class QrLoginManager:
    """单用户应用：同一时间只保留一个扫码会话。"""

    def __init__(self):
        self._lock = threading.RLock()
        self._session_id = ""
        self._proc = None
        self._thread = None
        self._mode = "qr"
        self._state = "idle"
        self._image = ""
        self._message = ""
        self._error = ""
        self._expires_at = 0.0
        self._cookie = ""
        self._cookie_taken = False
        self._first_event = threading.Event()

    def _close_unlocked(self):
        proc = self._proc
        self._proc = None
        self._session_id = ""
        self._mode = "qr"
        self._state = "idle"
        self._image = ""
        self._message = ""
        self._error = ""
        self._expires_at = 0.0
        self._cookie = ""
        self._cookie_taken = False
        try:
            self._first_event.set()
        except Exception:
            pass
        _kill_group(proc)

    def close(self, session_id=None):
        with self._lock:
            if session_id and self._session_id and str(session_id) != self._session_id:
                return False
            self._close_unlocked()
            return True

    def _spawn_unlocked(self, sid, payload):
        try:
            proc = subprocess.Popen(
                [_browser_python(), WORKER_PATH],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_worker_env(),
                start_new_session=True,
            )
        except Exception as e:
            raise RuntimeError("无法启动登录进程：%s" % str(e)[:160])
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            proc.stdin.close()
        except Exception:
            pass
        self._proc = proc
        t = threading.Thread(target=self._reader, args=(sid, proc),
                             daemon=True, name="dyd-login-reader")
        self._thread = t
        t.start()

    def start(self):
        if not os.path.isfile(WORKER_PATH):
            raise RuntimeError("扫码登录模块缺失：%s" % WORKER_PATH)
        with self._lock:
            self._close_unlocked()
            sid = uuid.uuid4().hex
            self._session_id = sid
            self._mode = "qr"
            self._state = "starting"
            ev = threading.Event()
            self._first_event = ev
            try:
                self._spawn_unlocked(sid, {"mode": "qr"})
            except RuntimeError as e:
                self._state = "error"
                self._error = str(e)
                raise
            except Exception as e:
                self._state = "error"
                self._error = "无法启动扫码登录进程：%s" % str(e)[:160]
                raise RuntimeError(self._error)
        ev.wait(START_TIMEOUT)
        with self._lock:
            if self._session_id != sid:
                raise RuntimeError("扫码会话已失效，请重试")
            if self._state == "error" or not self._image:
                err = self._error or "生成二维码超时，请重试"
                self._close_unlocked()
                raise RuntimeError(err)
            self._state = "waiting"
            self._message = "请使用抖音 App 扫描二维码"
            expires_in = max(0, int(self._expires_at - time.time()))
            return {"session_id": sid, "image": self._image,
                    "expires_in": expires_in}

    def start_password(self, phone, password):
        """发起抖音账号密码登录；密码只经 stdin 传给 worker，不保存/不写日志。"""
        if not os.path.isfile(WORKER_PATH):
            raise RuntimeError("登录模块缺失：%s" % WORKER_PATH)
        with self._lock:
            self._close_unlocked()
            sid = uuid.uuid4().hex
            self._session_id = sid
            self._mode = "password"
            self._state = "starting"
            self._message = "正在打开抖音登录页面…"
            self._first_event = threading.Event()
            try:
                self._spawn_unlocked(sid, {
                    "mode": "password",
                    "phone": str(phone or "").strip(),
                    "password": str(password or ""),
                })
            except RuntimeError as e:
                self._state = "error"
                self._error = str(e)
                raise
            except Exception as e:
                self._state = "error"
                self._error = "无法启动账号密码登录进程：%s" % str(e)[:160]
                raise RuntimeError(self._error)
            return {"session_id": sid}

    def _reader(self, sid, proc):
        finished = False
        try:
            for line in proc.stdout:
                line = str(line or "").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if not isinstance(ev, dict):
                    continue
                typ = ev.get("type")
                self._handle_event(sid, ev)
                if typ in ("success", "error", "expired"):
                    finished = True
                    break
        except Exception:
            pass
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            with self._lock:
                if self._session_id == sid and not finished and \
                        self._state not in ("success", "expired", "error"):
                    self._state = "error"
                    self._error = ("登录进程异常退出，请稍后重试"
                                   if self._mode == "password"
                                   else "扫码进程异常退出，请刷新二维码")
                    self._first_event.set()
            _kill_group(proc)

    def _handle_event(self, sid, ev):
        with self._lock:
            if self._session_id != sid:
                return
            typ = ev.get("type")
            if typ == "qr":
                img = str(ev.get("image") or "").strip()
                if not img:
                    return
                self._image = img
                try:
                    exp = int(ev.get("expires_in") or 60)
                except Exception:
                    exp = 60
                self._expires_at = time.time() + max(5, min(180, exp))
                if self._state in ("starting", "expired"):
                    self._state = "waiting"
                self._message = "请使用抖音 App 扫描二维码"
                self._first_event.set()
            elif typ == "status":
                st = str(ev.get("status") or "")
                msg = str(ev.get("message") or "")
                if self._state not in ("success", "error", "expired"):
                    if self._mode == "password":
                        if st in ("opening", "submitting", "verifying"):
                            self._state = st
                            if msg:
                                self._message = msg
                    elif self._state in ("waiting", "scanned", "confirmed"):
                        if st in ("scanned", "confirmed"):
                            self._state = st
                            self._message = msg
            elif typ == "success":
                ck = str(ev.get("cookie") or "").strip()
                if ck:
                    self._cookie = ck
                    self._state = "success"
                    self._message = "登录成功"
                else:
                    self._state = "error"
                    self._error = "登录成功但未获取到 Cookie"
                self._first_event.set()
            elif typ == "expired":
                self._state = "expired"
                self._message = str(ev.get("message") or "二维码已过期，请点击刷新")
                self._first_event.set()
            elif typ == "error":
                self._state = "error"
                self._error = str(ev.get("error") or "扫码登录失败")[:240]
                self._first_event.set()

    def poll(self, session_id):
        with self._lock:
            sid = str(session_id or "").strip()
            if not self._session_id or sid != self._session_id:
                return {"status": "expired",
                        "message": "二维码已失效，请重新生成", "expires_in": 0}
            st = self._state
            rem = max(0, int(self._expires_at - time.time())) if self._expires_at else 0
            if self._mode == "password":
                pst = "opening" if st in ("starting", "idle") else st
                msg = ("正在打开抖音登录页面…" if pst == "opening"
                       else (self._error if st == "error" else (self._message or "")))
                out = {"status": pst, "message": msg, "expires_in": 0}
                if st == "error":
                    out["error"] = self._error
                return out
            out = {
                "status": "waiting" if st in ("starting", "idle") else st,
                "message": self._error if st == "error" else (self._message or ""),
                "expires_in": rem,
            }
            if self._image and st in ("waiting", "scanned", "confirmed"):
                out["image"] = self._image
            if st == "error":
                out["error"] = self._error
            return out

    def take_cookie(self, session_id):
        with self._lock:
            sid = str(session_id or "").strip()
            if not self._session_id or sid != self._session_id:
                return ""
            if self._state != "success" or self._cookie_taken:
                return ""
            self._cookie_taken = True
            ck = self._cookie
            self._cookie = ""
            return ck


QR = QrLoginManager()
atexit.register(QR.close)
