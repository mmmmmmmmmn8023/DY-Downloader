# -*- coding: utf-8 -*-
"""稳定作者目录：以 UID 前缀锁定作者目录名，昵称只作为首次可读后缀。

目录格式: UID<uid>_<首次昵称>
昵称变化、短链接变化都不改变 author_dir。
"""
from __future__ import annotations

import re
import time

from . import db

_INVALID = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')
_WS = re.compile(r'\s+')
_EMOJI = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+')
_MAX_DIR = 80
_PREFIX_MAX = 60
def _ensure_tables(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS authors (
            uid              TEXT PRIMARY KEY,
            sec_uid          TEXT NOT NULL DEFAULT '',
            unique_id        TEXT NOT NULL DEFAULT '',
            current_nickname TEXT NOT NULL DEFAULT '',
            first_nickname   TEXT NOT NULL DEFAULT '',
            author_dir       TEXT NOT NULL DEFAULT '',
            created_at       REAL NOT NULL DEFAULT 0,
            updated_at       REAL NOT NULL DEFAULT 0
        );
        """
    )


def _clean_nickname(name):
    s = str(name or '').strip()
    s = _INVALID.sub('_', s)
    s = _WS.sub(' ', s).strip(' .')
    return s


def sanitize_folder_name(name, max_len=80):
    s = _clean_nickname(name)
    s = _EMOJI.sub('', s).strip(' .')
    if not s:
        s = '未命名'
    if max_len > 0 and len(s) > max_len:
        s = s[:max_len].rstrip(' .') or '未命名'
    return s


def make_author_dir(uid, first_nickname):
    uid = str(uid or '').strip()
    if not uid or not re.fullmatch(r'\d{5,30}', uid):
        return ''
    max_nick = max(1, _MAX_DIR - len(uid) - 1)
    nick = sanitize_folder_name(first_nickname, max_nick)
    return (nick + '-' + uid)[:_MAX_DIR]


def fallback_author_dir(author):
    """没有 UID 的旧数据/收藏来源：保留原昵称目录，不伪造 UID。"""
    return sanitize_folder_name(author, _PREFIX_MAX)


def _upsert_author(conn, uid, sec_uid='', unique_id='', nickname='', now=None):
    uid = str(uid or '').strip()
    if not uid:
        return None
    now = float(now or time.time())
    row = conn.execute('SELECT * FROM authors WHERE uid=?', (uid,)).fetchone()
    nick = _clean_nickname(nickname)
    if row is None:
        first = nick or '未命名'
        author_dir = make_author_dir(uid, first)
        conn.execute(
            'INSERT INTO authors(uid,sec_uid,unique_id,current_nickname,first_nickname,author_dir,created_at,updated_at) '
            'VALUES(?,?,?,?,?,?,?,?)',
            (uid, str(sec_uid or '').strip(), str(unique_id or '').strip(), nick, first, author_dir, now, now),
        )
        return {'uid': uid, 'sec_uid': str(sec_uid or '').strip(), 'unique_id': str(unique_id or '').strip(),
                'current_nickname': nick, 'first_nickname': first, 'author_dir': author_dir}
    old_nick = str(row['current_nickname'] or '').strip()
    old_first = str(row['first_nickname'] or '').strip()
    old_dir = str(row['author_dir'] or '').strip()
    if old_nick and not old_first:
        old_first = _clean_nickname(old_nick) or '未命名'
    first = old_first or nick or '未命名'
    author_dir = old_dir or make_author_dir(uid, first)
    new_sec = str(sec_uid or '').strip() or str(row['sec_uid'] or '')
    new_unique = str(unique_id or '').strip() or str(row['unique_id'] or '')
    new_nick = nick or old_nick
    conn.execute(
        'UPDATE authors SET sec_uid=?,unique_id=?,current_nickname=?,first_nickname=?,author_dir=?,updated_at=? WHERE uid=?',
        (new_sec, new_unique, new_nick, first, author_dir, now, uid),
    )
    return {'uid': uid, 'sec_uid': new_sec, 'unique_id': new_unique,
            'current_nickname': new_nick, 'first_nickname': first, 'author_dir': author_dir}


def resolve_author(uid, nickname='', sec_uid='', unique_id=''):
    """返回锁定后的作者信息；首次调用生成 author_dir，之后永不修改。"""
    uid = str(uid or '').strip()
    if not uid or not re.fullmatch(r'\d{5,30}', uid):
        fallback = fallback_author_dir(nickname or '未知作者')
        return {'uid': '', 'sec_uid': str(sec_uid or ''), 'unique_id': str(unique_id or ''),
                'current_nickname': _clean_nickname(nickname), 'first_nickname': _clean_nickname(nickname) or '未知作者',
                'author_dir': fallback, 'fallback': True}
    now = time.time()
    with db._LOCK:
        conn = db._connect()
        try:
            _ensure_tables(conn)
            info = _upsert_author(conn, uid, sec_uid=sec_uid, unique_id=unique_id, nickname=nickname, now=now)
            conn.commit()
            info['fallback'] = False
            return info
        finally:
            conn.close()


def resolve_author_dir(uid, nickname=''):
    info = resolve_author(uid, nickname)
    return info['author_dir']


def record_profile(profile):
    """抓取作者资料后调用：只更新昵称/sec_uid，不改 author_dir。"""
    if not isinstance(profile, dict):
        return ''
    uid = str(profile.get('uid') or '').strip()
    if not uid:
        return ''
    info = resolve_author(uid, nickname=profile.get('nickname') or '', sec_uid=profile.get('sec_uid') or '',
                          unique_id=profile.get('unique_id') or '')
    sec_uid = str(profile.get('sec_uid') or info.get('sec_uid') or '').strip()
    if sec_uid:
        with db._LOCK:
            conn = db._connect()
            try:
                conn.execute(
                    "UPDATE downloads SET sec_uid=? WHERE author_uid=? AND COALESCE(sec_uid,'')=''",
                    (sec_uid, uid),
                )
                conn.commit()
            finally:
                conn.close()
    return info['author_dir']


def author_info(uid):
    uid = str(uid or '').strip()
    if not uid:
        return None
    with db._LOCK:
        conn = db._connect()
        try:
            _ensure_tables(conn)
            r = conn.execute('SELECT * FROM authors WHERE uid=?', (uid,)).fetchone()
            if r is None:
                return None
            out = dict(r)
            return out
        finally:
            conn.close()
