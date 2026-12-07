# -*- coding: utf-8 -*-
"""轻松刷题 APP 服务端：标准库 HTTP + SQLite，无第三方依赖。

启动：python3 app/server.py [--port 8099]
"""
import argparse
import base64
import csv as csvmod
import datetime
import hashlib
import io
import json
import mimetypes
import os
import queue
import random
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db  # noqa: E402
import importer  # noqa: E402

BASE_DIR = db.BASE_DIR
STATIC_DIR = os.path.join(BASE_DIR, "app", "static")
MAX_BODY = 200 * 1024 * 1024
MAX_NORMAL_BODY = 2 * 1024 * 1024
MAX_IMPORT_BODY = 120 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message = message
        self.code = code


# ------------------------------------------------------------------ 工具
def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def parse_dt(s):
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.datetime.now()


def as_list(value, sep=","):
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(v) for v in value if str(v) != ""]
    return [x for x in re.split(sep, str(value)) if x]


def parse_ts(s):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(str(s), fmt)
        except Exception:
            pass
    return datetime.datetime.now()


def parse_ts_strict(s):
    """校验用户输入的时间，解析失败返回 None，避免“非法时间=现在”。"""
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(str(s).strip(), fmt)
        except Exception:
            pass
    return None


def to_int(value, default=0, minimum=None, maximum=None):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    if minimum is not None:
        n = max(minimum, n)
    if maximum is not None:
        n = min(maximum, n)
    return n


def clean_text(value, max_len=0):
    text = str(value or "").strip()
    return text[:max_len] if max_len else text


def canon_answer(value):
    """多选答案统一成去重、按字母排序的规范形式，避免 DBA 与 ABD 被判成不同答案。"""
    letters = re.sub(r"[^A-Z]", "", str(value or "").upper())
    return "".join(sorted(set(letters)))



_LOGIN_LOCK = threading.Lock()
_LOGIN_FAILS = {}
_LOGIN_WINDOW = 10 * 60
_LOGIN_MAX_FAILS = 5


def _login_key(handler, police_no):
    ip = (getattr(handler, "client_ip", "") or handler.address_string() or "unknown").strip()
    return "%s|%s" % (ip, str(police_no or "").strip().lower())


def _login_blocked(handler, police_no):
    key = _login_key(handler, police_no)
    with _LOGIN_LOCK:
        item = _LOGIN_FAILS.get(key)
        if not item:
            return False
        count, last = item
        if time.time() - last > _LOGIN_WINDOW:
            _LOGIN_FAILS.pop(key, None)
            return False
        return count >= _LOGIN_MAX_FAILS


def _record_login_fail(handler, police_no):
    key = _login_key(handler, police_no)
    with _LOGIN_LOCK:
        item = _LOGIN_FAILS.get(key)
        count = item[0] + 1 if item and time.time() - item[1] <= _LOGIN_WINDOW else 1
        _LOGIN_FAILS[key] = (count, time.time())
        if len(_LOGIN_FAILS) > 2000:
            cutoff = time.time() - _LOGIN_WINDOW
            for k, v in list(_LOGIN_FAILS.items()):
                if v[1] < cutoff:
                    _LOGIN_FAILS.pop(k, None)


def _clear_login_fail(handler, police_no):
    with _LOGIN_LOCK:
        _LOGIN_FAILS.pop(_login_key(handler, police_no), None)


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def placeholders(n):
    return ",".join(["?"] * n)


def bank_scope(user):
    """返回当前用户可见题库的 SQL 条件和参数。"""
    if not user:
        return "b.status='active' AND b.is_public=1", []
    if user.get("role") in db.ADMIN_ROLES:
        return "b.status='active' AND b.is_public=1", []
    return "b.status='active' AND (b.is_public=1 OR b.owner_id=?)", [user["id"]]


def can_read_bank(user, bank):
    if not user or not bank or bank["status"] != "active":
        return False
    if user.get("role") in db.ADMIN_ROLES:
        return bool(bank["is_public"])
    return bool(bank["is_public"]) or bank["owner_id"] == user["id"]


def can_manage_bank(user, bank):
    if not user or not bank or bank["status"] != "active":
        return False
    role = user.get("role")
    if role == db.ROLE_SUPER:
        return True
    if role == db.ROLE_BANK:
        return bool(bank["is_public"])
    return bank["owner_id"] == user["id"] and not bank["is_public"]


def can_delete_bank(user, bank):
    """超级管理员可维护全部题库；题库管理员可维护公共题库；普通用户只能删自己的私有题库。"""
    if not user or not bank or bank["status"] != "active":
        return False
    role = user.get("role")
    if bank["is_public"]:
        return role in (db.ROLE_SUPER, db.ROLE_BANK)
    # 考试管理员的私有题库也允许自己删除；题库管理员的私有题库仅可读。
    if role == db.ROLE_BANK:
        return False
    return bank["owner_id"] == user["id"]


def ensure_bank_editable(conn, bank_id):
    """题库进入待审核后锁定，防止投稿人审核前继续修改内容绕过审核。"""
    pending = conn.execute(
        "SELECT id FROM bank_submissions WHERE source_bank_id=? AND status='pending' LIMIT 1",
        (bank_id,)).fetchone()
    if pending:
        raise ApiError("该题库正在审核中，暂不能修改；请等待审核结果或先撤回投稿", 409)



def user_public(row):
    return {
        "id": row["id"], "police_no": row["police_no"], "name": row["name"],
        "department_id": row["department_id"], "role": row["role"],
        "role_label": db.ROLE_LABELS.get(row["role"], row["role"]),
        "must_change": row["must_change"], "last_login_at": row["last_login_at"],
    }


def require_user(handler):
    if not getattr(handler, "user", None):
        raise ApiError("请先登录", 401)
    return handler.user


def require_admin(handler, roles=None):
    user = require_user(handler)
    roles = roles or db.ADMIN_ROLES
    if user["role"] not in roles:
        raise ApiError("没有权限执行该操作", 403)
    return user


def new_token():
    return secrets.token_urlsafe(32)


def token_digest(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def create_auth_session(conn, user_id, remember, ip="", ua=""):
    token = new_token()
    ttl = 30 * 24 * 3600 if remember else 12 * 3600
    created = datetime.datetime.now()
    expires = created + datetime.timedelta(seconds=ttl)
    conn.execute(
        """INSERT INTO auth_sessions(token_hash,user_id,remember,created_at,last_seen_at,expires_at,ip,ua)
           VALUES(?,?,?,?,?,?,?,?)""",
        (token_digest(token), user_id, 1 if remember else 0, fmt_ts(created), fmt_ts(created),
         fmt_ts(expires), ip[:80], ua[:300]))
    return token, int(expires.timestamp())


class WriteQueue:
    """单写队列：正式考试开始/存卷/交卷串行落库，避免 100 人同时写 SQLite。"""

    def __init__(self):
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()

    def _worker(self):
        while True:
            fn, done = self.q.get()
            try:
                conn = db.connect()
                try:
                    result = fn(conn)
                    conn.commit()
                    done["result"] = result
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    done["error"] = exc
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                done["error"] = exc
            finally:
                done["event"].set()
                self.q.task_done()

    def run(self, fn, timeout=60):
        done = {"event": threading.Event()}
        self.q.put((fn, done))
        if not done["event"].wait(timeout):
            raise ApiError("服务器繁忙，请稍后重试", 503)
        if done.get("error"):
            if isinstance(done["error"], ApiError):
                raise done["error"]
            raise done["error"]
        return done.get("result")


WRITE_QUEUE = WriteQueue()



def build_filter(bank_id=None, bank_ids=None, qtypes=None, chapter=None, keyword=None):
    where, params = [], []
    if bank_id:
        where.append("q.bank_id = ?")
        params.append(int(bank_id))
    elif bank_ids:
        where.append("q.bank_id IN (%s)" % placeholders(len(bank_ids)))
        params.extend([int(b) for b in bank_ids])
    if qtypes:
        where.append("q.qtype IN (%s)" % placeholders(len(qtypes)))
        params.extend(qtypes)
    if chapter:
        where.append("q.chapter = ?")
        params.append(chapter)
    if keyword:
        where.append("(q.stem LIKE ? OR q.analysis LIKE ? OR q.tag LIKE ?)")
        params.extend(["%" + keyword + "%"] * 3)
    return (" WHERE " + " AND ".join(where)) if where else "", params


def question_row(row, include_answer=True):
    data = db.row_to_question(row, include_answer)
    for extra in ("wrong_count", "starred", "favorite", "last_answer", "note", "last_at"):
        if extra in row.keys():
            data[extra] = row[extra]
    return data


def get_question(conn, qid, uid=None, include_answer=True):
    row = conn.execute(
        """SELECT q.*, w.wrong_count, w.starred, w.note, w.last_answer,
                  (SELECT 1 FROM favorites f WHERE f.question_id = q.id AND f.user_id = ?) AS favorite
           FROM questions q LEFT JOIN wrong w ON w.question_id = q.id AND w.user_id = ?
           WHERE q.id = ?""",
        (uid or -1, uid or -1, qid),
    ).fetchone()
    if not row:
        raise ApiError("题目不存在", 404)
    return question_row(row, include_answer)


def get_questions(conn, qids, uid=None, include_answer=True):
    """批量取题，顺序与 qids 一致，避免一次练习逐题查询。"""
    ids = [int(x) for x in qids]
    if not ids:
        return []
    found = {}
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        rows = conn.execute(
            """SELECT q.*, w.wrong_count, w.starred, w.note, w.last_answer,
                      (SELECT 1 FROM favorites f WHERE f.question_id = q.id AND f.user_id = ?) AS favorite
               FROM questions q LEFT JOIN wrong w ON w.question_id = q.id AND w.user_id = ?
               WHERE q.id IN (%s)""" % placeholders(len(chunk)),
            [uid or -1, uid or -1] + chunk,
        ).fetchall()
        for row in rows:
            found[row["id"]] = question_row(row, include_answer)
    return [found[i] for i in ids if i in found]


def audit(handler, action, detail=""):
    try:
        conn = db.connect()
        conn.execute("INSERT INTO audit_logs(user_id,action,detail,ip,created_at) VALUES(?,?,?,?,?)",
                     (getattr(handler, "user", None) and handler.user["id"], action,
                      str(detail)[:2000], getattr(handler, "client_ip", "") or "", now()))
        conn.commit()
        conn.close()
    except Exception:
        pass


def notify_user(conn, user_id, ntype, title, body, related_id=None, link_kind=""):
    conn.execute(
        """INSERT INTO notifications(user_id,type,link_kind,title,body,related_id,is_read,created_at)
           VALUES(?,?,?,?,?,?,0,?)""",
        (user_id, ntype, link_kind, title, body, related_id, now()))


# ------------------------------------------------------------------ 账号
def h_health(handler, m, body, query):
    return {"ok": True, "version": "1.3.4"}


def h_auth_status(handler, m, body, query):
    return {"user": handler.user, "departments": _departments()}


def _departments():
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT id,name,sort_index FROM departments ORDER BY sort_index,id")]
    finally:
        conn.close()


def h_departments_public(handler, m, body, query):
    return {"items": _departments()}


def _login_reply(handler, conn, user, remember):
    token, expires = create_auth_session(
        conn, user["id"], remember,
        getattr(handler, "client_ip", "") or "",
        (handler.headers.get("User-Agent") or ""))
    conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (now(), user["id"]))
    conn.commit()
    handler.set_auth_cookie(token, remember)
    return {"user": user_public(user), "expires_at": expires}


def h_auth_login(handler, m, body, query):
    police_no = str(body.get("police_no") or "").strip()
    password = str(body.get("password") or "")
    remember = bool(body.get("remember"))
    if not police_no or not password:
        raise ApiError("请输入警号和密码")
    if _login_blocked(handler, police_no):
        raise ApiError("密码错误次数过多，请 10 分钟后再试", 429)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE police_no=?", (police_no,)).fetchone()
        if not row or row["status"] != "active" or not db.verify_password(
                password, row["password_hash"], row["password_salt"]):
            _record_login_fail(handler, police_no)
            raise ApiError("警号或密码错误", 401)
        _clear_login_fail(handler, police_no)
        handler.user = user_public(row)
        return _login_reply(handler, conn, row, remember)
    finally:
        conn.close()


def h_auth_register(handler, m, body, query):
    invite = str(body.get("invite") or "").strip().upper()
    police_no = str(body.get("police_no") or "").strip()
    name = str(body.get("name") or "").strip()
    password = str(body.get("password") or "")
    department_id = body.get("department_id")
    if not invite:
        raise ApiError("请输入邀请码")
    if not re.match(r"^[0-9A-Za-z_-]{3,30}$", police_no):
        raise ApiError("警号需为 3-30 位字母、数字或下划线")
    if not name or len(name) > 30:
        raise ApiError("请输入姓名（30 字以内）")
    if len(password) < 6:
        raise ApiError("密码至少 6 位")
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT * FROM invite_codes WHERE code=?", (invite,)).fetchone()
        if not inv or inv["status"] != "active":
            raise ApiError("邀请码无效或已停用", 403)
        if inv["used_count"] >= inv["max_uses"]:
            raise ApiError("邀请码使用次数已用完", 403)
        expires = parse_ts_strict(inv["expires_at"]) if inv["expires_at"] else None
        if inv["expires_at"] and not expires:
            raise ApiError("邀请码有效期异常，请联系管理员", 403)
        if expires and expires < datetime.datetime.now():
            raise ApiError("邀请码已过期", 403)
        if conn.execute("SELECT 1 FROM users WHERE police_no=?", (police_no,)).fetchone():
            raise ApiError("该警号已经注册", 409)
        try:
            dept_id = int(department_id) if department_id else None
        except (TypeError, ValueError):
            raise ApiError("部门参数不正确")
        if dept_id and not conn.execute("SELECT 1 FROM departments WHERE id=?", (dept_id,)).fetchone():
            raise ApiError("部门不存在")
        cur = conn.execute(
            """UPDATE invite_codes SET used_count=used_count+1
               WHERE code=? AND status='active' AND used_count<max_uses""", (invite,))
        if cur.rowcount != 1:
            raise ApiError("邀请码使用次数已用完", 403)
        role = inv["role"] if inv["role"] in db.ROLE_LABELS else db.ROLE_USER
        uid = db.create_user(conn, police_no, name, dept_id, role, password, must_change=0)
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        handler.user = user_public(row)
        return _login_reply(handler, conn, row, True)
    finally:
        conn.close()


def h_auth_logout(handler, m, body, query):
    token = getattr(handler, "auth_token", "")
    if token:
        conn = db.connect()
        try:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash=?", (token_digest(token),))
            conn.commit()
        finally:
            conn.close()
    handler.clear_auth_cookie()
    return {"ok": True}


def h_auth_password(handler, m, body, query):
    user = require_user(handler)
    old = str(body.get("old_password") or "")
    new = str(body.get("new_password") or "")
    if len(new) < 6:
        raise ApiError("新密码至少 6 位")
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        if not db.verify_password(old, row["password_hash"], row["password_salt"]):
            raise ApiError("原密码不正确", 403)
        if old == new:
            raise ApiError("新密码不能与原密码相同")
        pwd_hash, salt = db.hash_password(new)
        conn.execute("UPDATE users SET password_hash=?,password_salt=?,must_change=0,updated_at=? WHERE id=?",
                     (pwd_hash, salt, now(), user["id"]))
        token = getattr(handler, "auth_token", "")
        if token:
            conn.execute("DELETE FROM auth_sessions WHERE user_id=? AND token_hash<>?",
                         (user["id"], token_digest(token)))
        conn.commit()
        fresh = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        return {"ok": True, "user": user_public(fresh)}
    finally:
        conn.close()


def _active_super_admin_count(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE role=? AND status='active'", (db.ROLE_SUPER,)).fetchone()[0]


def _deactivate_account(conn, target):
    """注销账号：释放注册警号，禁止登录，清理会话；个人私有题库与待审投稿一并关闭。"""
    base = "del_%s_%s" % (target["id"], target["police_no"])
    released, n = base, 1
    while conn.execute("SELECT 1 FROM users WHERE police_no=?", (released,)).fetchone():
        released = "%s_%s" % (base, n)
        n += 1
    conn.execute("UPDATE users SET police_no=?, status='deleted', updated_at=? WHERE id=?",
                 (released, now(), target["id"]))
    conn.execute("DELETE FROM auth_sessions WHERE user_id=?", (target["id"],))
    conn.execute(
        """UPDATE bank_submissions SET status='rejected',
               review_note='题库所属账号已注销，投稿自动关闭', reviewed_at=?
           WHERE status='pending' AND source_bank_id IN (
               SELECT id FROM banks WHERE owner_id=? AND is_public=0 AND status='active')""",
        (now(), target["id"]))
    conn.execute(
        """UPDATE banks SET status='deleted', deleted_at=?, updated_at=?
           WHERE owner_id=? AND is_public=0 AND status='active'""",
        (now(), now(), target["id"]))


def h_auth_delete_account(handler, m, body, query):
    user = require_user(handler)
    password = str(body.get("password") or "")
    if not password:
        raise ApiError("请输入当前密码")
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        if not target or target["status"] != "active":
            raise ApiError("账号不存在或已注销", 404)
        if not db.verify_password(password, target["password_hash"], target["password_salt"]):
            raise ApiError("密码不正确", 403)
        if target["role"] == db.ROLE_SUPER:
            raise ApiError("系统管理员账号不支持注销", 409)
        _deactivate_account(conn, target)
        conn.commit()
        audit(handler, "self_delete_account", "user=%s" % target["police_no"])
        handler.clear_auth_cookie()
        return {"ok": True}
    finally:
        conn.close()


# ------------------------------------------------------------------ 管理员：用户 / 邀请码 / 部门
def h_admin_users(handler, m, body, query):
    require_admin(handler)
    q = (query.get("q") or "").strip()
    role = query.get("role") or ""
    conn = db.connect()
    try:
        where, params = ["u.status <> 'deleted'"], []
        if q:
            where.append("(u.police_no LIKE ? OR u.name LIKE ?)")
            params += ["%" + q + "%", "%" + q + "%"]
        if role:
            where.append("u.role=?")
            params.append(role)
        sql = """SELECT u.*, d.name AS department FROM users u
                 LEFT JOIN departments d ON d.id=u.department_id""" + (
            " WHERE " + " AND ".join(where) if where else "") + " ORDER BY u.id"
        items = []
        for r in conn.execute(sql, params):
            item = dict(r)
            item.pop("password_hash", None)
            item.pop("password_salt", None)
            item["role_label"] = db.ROLE_LABELS.get(r["role"], r["role"])
            items.append(item)
        return {"items": items}
    finally:
        conn.close()


def h_admin_reset_password(handler, m, body, query):
    actor = require_admin(handler)
    target_id = int(m.group(1))
    password = str(body.get("password") or "")
    if len(password) < 6:
        raise ApiError("新密码至少 6 位")
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not target:
            raise ApiError("用户不存在", 404)
        if target["role"] in db.ADMIN_ROLES and actor["role"] != db.ROLE_SUPER:
            raise ApiError("只有超级管理员可以重置其他管理员密码", 403)
        pwd_hash, salt = db.hash_password(password)
        conn.execute("UPDATE users SET password_hash=?,password_salt=?,must_change=1,updated_at=? WHERE id=?",
                     (pwd_hash, salt, now(), target_id))
        conn.execute("DELETE FROM auth_sessions WHERE user_id=?", (target_id,))
        conn.commit()
        audit(handler, "reset_password", "user=%s" % target["police_no"])
        return {"ok": True}
    finally:
        conn.close()


def h_admin_delete_user(handler, m, body, query):
    actor = require_admin(handler)
    target_id = int(m.group(1))
    if target_id == actor["id"]:
        raise ApiError("不能在这里删除自己的账号，请使用账户里的注销账号", 409)
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not target or target["status"] != "active":
            raise ApiError("用户不存在或已删除", 404)
        if target["role"] in db.ADMIN_ROLES and actor["role"] != db.ROLE_SUPER:
            raise ApiError("只有超级管理员可以删除管理员账号", 403)
        if target["role"] == db.ROLE_SUPER:
            raise ApiError("系统管理员账号不支持删除", 409)
        _deactivate_account(conn, target)
        conn.commit()
        audit(handler, "admin_delete_user", "user=%s" % target["police_no"])
        return {"ok": True}
    finally:
        conn.close()


def _reset_practice_stats(conn, user_id):
    answers = conn.execute(
        "SELECT COUNT(*) FROM answers WHERE user_id=?", (user_id,)).fetchone()[0]
    sessions = conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE user_id=?", (user_id,)).fetchone()[0]
    progress = conn.execute(
        "SELECT COUNT(*) FROM progress WHERE user_id=?", (user_id,)).fetchone()[0]
    conn.execute("DELETE FROM answers WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM progress WHERE user_id=?", (user_id,))
    return {"cleared_answers": answers, "cleared_sessions": sessions,
            "cleared_progress": progress}


def h_stats_reset(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        result = _reset_practice_stats(conn, user["id"])
        conn.commit()
        audit(handler, "reset_own_stats", "user=%s answers=%s sessions=%s" % (
            user["police_no"], result["cleared_answers"], result["cleared_sessions"]))
        return {"ok": True, **result}
    finally:
        conn.close()


def h_admin_reset_user_stats(handler, m, body, query):
    actor = require_admin(handler)
    target_id = int(m.group(1))
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not target or target["status"] == "deleted":
            raise ApiError("用户不存在或已注销", 404)
        if target["role"] in db.ADMIN_ROLES and actor["role"] != db.ROLE_SUPER:
            raise ApiError("只有超级管理员可以重置管理员数据", 403)
        result = _reset_practice_stats(conn, target_id)
        conn.commit()
        audit(handler, "reset_user_stats", "user=%s answers=%s sessions=%s" % (
            target["police_no"], result["cleared_answers"], result["cleared_sessions"]))
        return {"ok": True, **result}
    finally:
        conn.close()


def h_admin_user_department(handler, m, body, query):
    actor = require_admin(handler)
    target_id = int(m.group(1))
    raw_dept = body.get("department_id")
    dept_id = None
    if raw_dept not in (None, "", 0, "0"):
        try:
            dept_id = int(raw_dept)
        except (TypeError, ValueError):
            raise ApiError("部门参数不正确")
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not target or target["status"] != "active":
            raise ApiError("用户不存在或已注销", 404)
        if dept_id is not None and not conn.execute(
                "SELECT 1 FROM departments WHERE id=?", (dept_id,)).fetchone():
            raise ApiError("部门不存在", 404)
        conn.execute("UPDATE users SET department_id=?,updated_at=? WHERE id=?",
                     (dept_id, now(), target_id))
        conn.commit()
        audit(handler, "change_user_department", "user=%s dept=%s" % (target["police_no"], dept_id))
        return {"ok": True, "department_id": dept_id}
    finally:
        conn.close()


def h_admin_user_role(handler, m, body, query):
    actor = require_admin(handler)
    if actor["role"] != db.ROLE_SUPER:
        raise ApiError("只有超级管理员可以调整用户角色", 403)
    target_id = int(m.group(1))
    role = str(body.get("role") or "")
    if role not in db.ROLE_LABELS:
        raise ApiError("角色不正确")
    conn = db.connect()
    try:
        target = conn.execute("SELECT * FROM users WHERE id=?", (target_id,)).fetchone()
        if not target or target["status"] != "active":
            raise ApiError("用户不存在或已注销", 404)
        if (target["role"] == db.ROLE_SUPER and role != db.ROLE_SUPER
                and _active_super_admin_count(conn) <= 1):
            raise ApiError("至少需要保留一个超级管理员", 409)
        conn.execute("UPDATE users SET role=?,updated_at=? WHERE id=?", (role, now(), target_id))
        conn.commit()
        audit(handler, "change_role", "user=%s role=%s" % (target["police_no"], role))
        return {"ok": True}
    finally:
        conn.close()


def h_admin_invites(handler, m, body, query):
    require_admin(handler)
    conn = db.connect()
    try:
        items = [dict(r) for r in conn.execute(
            """SELECT i.*, u.name AS creator_name FROM invite_codes i
               LEFT JOIN users u ON u.id=i.created_by
               WHERE i.status='active' AND i.used_count<i.max_uses
                 AND (i.expires_at IS NULL OR i.expires_at='' OR i.expires_at>=?)
               ORDER BY i.created_at DESC LIMIT 200""", (now(),))]
        return {"items": items}
    finally:
        conn.close()


def h_admin_invite_create(handler, m, body, query):
    actor = require_admin(handler)
    role = str(body.get("role") or db.ROLE_USER)
    if role not in db.ROLE_LABELS:
        raise ApiError("角色不正确")
    if role in db.ADMIN_ROLES and actor["role"] != db.ROLE_SUPER:
        raise ApiError("只有超级管理员可以创建管理员邀请码", 403)
    code = str(body.get("code") or "").strip().upper()
    if code and not re.match(r"^[0-9A-Z_-]{4,32}$", code):
        raise ApiError("邀请码只能使用字母、数字、下划线，4-32 位")
    max_uses = to_int(body.get("max_uses"), 1, 1, 1000)
    expires_raw = str(body.get("expires_at") or "").strip()
    expires_at = None
    if expires_raw:
        dt = parse_ts_strict(expires_raw)
        if not dt:
            raise ApiError("有效期格式不正确")
        if dt <= datetime.datetime.now():
            raise ApiError("有效期必须晚于当前时间")
        expires_at = fmt_ts(dt)
    conn = db.connect()
    try:
        if code and conn.execute("SELECT 1 FROM invite_codes WHERE code=?", (code,)).fetchone():
            raise ApiError("邀请码已存在，请换一个", 409)
        for _ in range(20):
            if not code:
                code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
            if not conn.execute("SELECT 1 FROM invite_codes WHERE code=?", (code,)).fetchone():
                break
        else:
            raise ApiError("邀请码生成失败，请重试", 500)
        try:
            conn.execute(
                """INSERT INTO invite_codes(code,role,max_uses,used_count,expires_at,status,created_by,created_at)
                   VALUES(?,?,?,0,?,'active',?,?)""",
                (code, role, max_uses, expires_at, actor["id"], now()))
        except sqlite3.IntegrityError:
            raise ApiError("邀请码已存在，请换一个", 409)
        conn.commit()
        audit(handler, "create_invite", "code=%s role=%s max=%s" % (code, role, max_uses))
        return {"code": code, "role": role, "max_uses": max_uses}
    finally:
        conn.close()


def h_admin_invite_disable(handler, m, body, query):
    actor = require_admin(handler)
    code = str(m.group(1) or "").upper()
    conn = db.connect()
    try:
        inv = conn.execute("SELECT * FROM invite_codes WHERE code=?", (code,)).fetchone()
        if not inv:
            raise ApiError("邀请码不存在", 404)
        if inv["role"] in db.ADMIN_ROLES and actor["role"] != db.ROLE_SUPER:
            raise ApiError("只有超级管理员可以停用管理员邀请码", 403)
        conn.execute("UPDATE invite_codes SET status='disabled' WHERE code=?", (code,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_admin_departments(handler, m, body, query):
    require_admin(handler)
    conn = db.connect()
    try:
        items = [dict(r) for r in conn.execute(
            "SELECT d.*, (SELECT COUNT(*) FROM users u WHERE u.department_id=d.id AND u.status='active') AS user_count "
            "FROM departments d ORDER BY d.sort_index,d.id")]
        by_id = {d["id"]: d for d in items}
        for d in items:
            d["users"] = []
        for u in conn.execute(
                """SELECT u.id,u.police_no,u.name,u.role,u.department_id FROM users u
                   WHERE u.status='active' AND u.department_id IS NOT NULL
                   ORDER BY u.name,u.id"""):
            if u["department_id"] in by_id:
                by_id[u["department_id"]]["users"].append({
                    "id": u["id"], "police_no": u["police_no"], "name": u["name"],
                    "role": u["role"], "role_label": db.ROLE_LABELS.get(u["role"], u["role"]),
                })
        return {"items": items}
    finally:
        conn.close()


def h_admin_departments_reorder(handler, m, body, query):
    require_admin(handler)
    raw = body.get("ids")
    if not isinstance(raw, list) or not raw:
        raise ApiError("排序列表不能为空")
    wanted = []
    for x in raw:
        try:
            wanted.append(int(x))
        except (TypeError, ValueError):
            raise ApiError("排序列表格式不正确")
    if len(set(wanted)) != len(wanted):
        raise ApiError("排序列表存在重复部门")
    conn = db.connect()
    try:
        existing = [r["id"] for r in conn.execute(
            "SELECT id FROM departments ORDER BY sort_index,id").fetchall()]
        unknown = [i for i in wanted if i not in existing]
        if unknown:
            raise ApiError("部门不存在，请刷新后重试")
        ordered = wanted + [i for i in existing if i not in wanted]
        for pos, dept_id in enumerate(ordered):
            conn.execute("UPDATE departments SET sort_index=? WHERE id=?", (pos, dept_id))
        conn.commit()
        audit(handler, "reorder_departments", "ids=%s" % ",".join(str(i) for i in ordered))
        return {"ok": True, "ids": ordered}
    finally:
        conn.close()


def h_admin_department_create(handler, m, body, query):
    require_admin(handler)
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 40:
        raise ApiError("部门名称不能为空且不超过 40 字")
    conn = db.connect()
    try:
        if conn.execute("SELECT 1 FROM departments WHERE name=?", (name,)).fetchone():
            raise ApiError("部门已存在", 409)
        next_sort = conn.execute("SELECT COALESCE(MAX(sort_index),-1)+1 FROM departments").fetchone()[0]
        conn.execute("INSERT INTO departments(name,sort_index,created_at) VALUES(?,?,?)",
                     (name, next_sort, now()))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_admin_department_update(handler, m, body, query):
    require_admin(handler)
    dept_id = int(m.group(1))
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 40:
        raise ApiError("部门名称不能为空且不超过 40 字")
    conn = db.connect()
    try:
        dept = conn.execute("SELECT * FROM departments WHERE id=?", (dept_id,)).fetchone()
        if not dept:
            raise ApiError("部门不存在", 404)
        if conn.execute("SELECT 1 FROM departments WHERE name=? AND id<>?",
                        (name, dept_id)).fetchone():
            raise ApiError("部门名称已存在", 409)
        conn.execute("UPDATE departments SET name=? WHERE id=?", (name, dept_id))
        conn.commit()
        audit(handler, "rename_department", "dept=%s->%s" % (dept["name"], name))
        return {"ok": True, "name": name}
    finally:
        conn.close()


def h_admin_department_delete(handler, m, body, query):
    require_admin(handler)
    dept_id = int(m.group(1))
    conn = db.connect()
    try:
        dept = conn.execute("SELECT * FROM departments WHERE id=?", (dept_id,)).fetchone()
        if not dept:
            raise ApiError("部门不存在", 404)
        user_count = conn.execute(
            "SELECT COUNT(*) FROM users WHERE department_id=?", (dept_id,)).fetchone()[0]
        conn.execute("UPDATE users SET department_id=NULL WHERE department_id=?", (dept_id,))
        conn.execute("DELETE FROM departments WHERE id=?", (dept_id,))
        conn.commit()
        audit(handler, "delete_department", "dept=%s users_cleared=%s" % (dept["name"], user_count))
        return {"ok": True, "cleared_users": user_count}
    finally:
        conn.close()


# ------------------------------------------------------------------ 题库投稿审核
def h_bank_submit(handler, m, body, query):
    user = require_user(handler)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank or bank["status"] != "active":
            raise ApiError("题库不存在", 404)
        if not can_manage_bank(user, bank) or bank["is_public"]:
            raise ApiError("只能提交自己的私有题库", 403)
        if conn.execute("SELECT 1 FROM bank_submissions WHERE source_bank_id=? AND status='pending'",
                        (bank_id,)).fetchone():
            raise ApiError("该题库已有待审核的投稿", 409)
        rows = conn.execute("SELECT * FROM questions WHERE bank_id=? ORDER BY sort_index,id", (bank_id,)).fetchall()
        if not rows:
            raise ApiError("空题库不能提交")
        payload = []
        for r in rows:
            payload.append({
                "qtype": r["qtype"], "stem": r["stem"],
                "options": json.loads(r["options"] or "[]"), "answer": r["answer"],
                "analysis": r["analysis"], "chapter": r["chapter"],
                "difficulty": r["difficulty"], "tag": r["tag"], "fingerprint": r["fingerprint"],
            })
        conn.execute(
            """INSERT INTO bank_submissions(source_bank_id,submitter_id,name,description,question_count,
                   payload,status,created_at) VALUES(?,?,?,?,?,?,'pending',?)""",
            (bank_id, user["id"], bank["name"], bank["description"], len(payload),
             json.dumps(payload, ensure_ascii=False), now()))
        sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for admin in conn.execute(
                "SELECT id FROM users WHERE status='active' AND role IN (?,?)",
                (db.ROLE_SUPER, db.ROLE_BANK)).fetchall():
            if admin["id"] == user["id"]:
                continue
            notify_user(conn, admin["id"], "submission_pending", "新的题库投稿",
                        "%s（%s）提交了私有题库「%s」，共 %s 题。点击本通知可直接进入题库审核页面处理。" %
                        (user.get("name") or "用户", user["police_no"], bank["name"], len(payload)),
                        sid, "submission")
        conn.commit()
        audit(handler, "submit_bank", "bank=%s questions=%s" % (bank["name"], len(payload)))
        return {"ok": True, "question_count": len(payload)}
    finally:
        conn.close()


def h_admin_submissions(handler, m, body, query):
    require_admin(handler, (db.ROLE_SUPER, db.ROLE_BANK))
    status = query.get("status") or "pending"
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT s.id,s.source_bank_id,s.name,s.description,s.question_count,s.status,s.review_note,
                      s.created_at,s.reviewed_at,u.name AS submitter_name,u.police_no,
                      r.name AS reviewer_name
               FROM bank_submissions s JOIN users u ON u.id=s.submitter_id
               LEFT JOIN users r ON r.id=s.reviewer_id
               WHERE s.status=? ORDER BY s.id DESC LIMIT 200""", (status,)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


def h_admin_submission_detail(handler, m, body, query):
    require_admin(handler, (db.ROLE_SUPER, db.ROLE_BANK))
    sid = int(m.group(1))
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM bank_submissions WHERE id=?", (sid,)).fetchone()
        if not row:
            raise ApiError("投稿不存在", 404)
        data = dict(row)
        data["questions"] = json.loads(row["payload"] or "[]")
        data.pop("payload", None)
        return data
    finally:
        conn.close()


def _fingerprint(q):
    return importer.fingerprint({
        "qtype": q.get("qtype"), "stem": q.get("stem"),
        "options": q.get("options") or [], "answer": q.get("answer")})


def h_admin_review_submission(handler, m, body, query):
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_BANK))
    sid = int(m.group(1))
    action = str(body.get("action") or "")
    note = str(body.get("note") or "").strip()
    if action not in ("approve", "reject"):
        raise ApiError("审核动作不正确")
    if action == "reject" and not note:
        raise ApiError("驳回必须填写原因")
    conn = db.connect()
    try:
        sub = conn.execute("SELECT * FROM bank_submissions WHERE id=?", (sid,)).fetchone()
        if not sub:
            raise ApiError("投稿不存在", 404)
        if sub["status"] != "pending":
            raise ApiError("该投稿已处理", 409)
        if action == "reject":
            conn.execute("UPDATE bank_submissions SET status='rejected',review_note=?,reviewer_id=?,reviewed_at=? WHERE id=?",
                         (note, actor["id"], now(), sid))
            # 防止历史异常数据把该投稿关联的“公共题库”继续留在公共列表。
            conn.execute("UPDATE banks SET status='deleted',deleted_at=? WHERE submission_id=? AND is_public=1",
                         (now(), sid))
            notify_user(conn, sub["submitter_id"], "submission_rejected", "题库投稿被驳回",
                        "你投稿的题库「%s」未通过审核。驳回原因：%s" % (sub["name"], note),
                        sub["source_bank_id"], "bank")
            conn.commit()
            audit(handler, "reject_submission", "id=%s reason=%s" % (sid, note))
            return {"ok": True}
        source = conn.execute(
            "SELECT * FROM banks WHERE id=? AND status='active' AND is_public=0",
            (sub["source_bank_id"],)).fetchone()
        if not source:
            raise ApiError("投稿对应的私有题库已删除，无法转为公共题库", 409)
        name = clean_text(body.get("name"), 60) or clean_text(sub["name"], 60) or source["name"]
        # 审核通过前再次比对快照：即使历史数据在待审期间被改动，也不能发布未审核内容。
        try:
            snapshot = json.loads(sub["payload"] or "[]")
        except Exception:
            snapshot = []
        current_rows = conn.execute(
            "SELECT * FROM questions WHERE bank_id=? ORDER BY sort_index,id", (source["id"],)).fetchall()
        snapshot_fps = [_fingerprint(x) for x in snapshot if isinstance(x, dict)]
        current_fps = [_fingerprint({
            "qtype": r["qtype"], "stem": r["stem"],
            "options": json.loads(r["options"] or "[]"), "answer": r["answer"],
        }) for r in current_rows]
        if snapshot_fps != current_fps:
            raise ApiError("题库内容在审核期间发生变化，已阻止通过；请驳回后让用户重新提交", 409)
        added = conn.execute("SELECT COUNT(*) FROM questions WHERE bank_id=?",
                             (source["id"],)).fetchone()[0]
        conn.execute("""UPDATE banks SET name=?, description=?, is_public=1,
                       submission_id=?, updated_at=? WHERE id=?""",
                     (name, sub["description"], sid, now(), source["id"]))
        conn.execute("""UPDATE bank_submissions SET status='approved',review_note=?,reviewer_id=?,
                       target_bank_id=?,reviewed_at=? WHERE id=?""",
                     (note, actor["id"], source["id"], now(), sid))
        notify_user(conn, sub["submitter_id"], "submission_approved", "题库投稿已通过",
                    "你投稿的题库「%s」已通过审核，已转为公共题库，共收录 %s 题。" %
                    (name, added), source["id"], "bank")
        conn.commit()
        audit(handler, "approve_submission", "id=%s bank=%s questions=%s" % (sid, source["id"], added))
        return {"ok": True, "bank_id": source["id"], "added": added, "skipped": 0}
    finally:
        conn.close()



def h_overview(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        scope, scope_params = bank_scope(user)
        banks = [dict(r) for r in conn.execute(
            """SELECT b.*, COUNT(q.id) AS question_count,
                      (SELECT COUNT(*) FROM questions x WHERE x.bank_id=b.id AND x.qtype='single') AS single_count,
                      (SELECT COUNT(*) FROM questions x WHERE x.bank_id=b.id AND x.qtype='multi') AS multi_count,
                      (SELECT COUNT(*) FROM questions x WHERE x.bank_id=b.id AND x.qtype='judge') AS judge_count
               FROM banks b
               LEFT JOIN questions q ON q.bank_id = b.id
               LEFT JOIN user_bank_order o ON o.bank_id=b.id AND o.user_id=?
               WHERE """ + scope +
            " GROUP BY b.id ORDER BY COALESCE(o.sort_index, b.sort_index), b.id",
            [user["id"]] + scope_params)]
        total_q = sum(b["question_count"] for b in banks)
        wrong_count = conn.execute(
            """SELECT COUNT(*) FROM wrong w
               JOIN questions q ON q.id=w.question_id JOIN banks b ON b.id=q.bank_id
               WHERE w.user_id=? AND """ + scope,
            [user["id"]] + scope_params).fetchone()[0]
        starred = conn.execute(
            """SELECT COUNT(*) FROM wrong w
               JOIN questions q ON q.id=w.question_id JOIN banks b ON b.id=q.bank_id
               WHERE w.user_id=? AND w.starred=1 AND """ + scope,
            [user["id"]] + scope_params).fetchone()[0]
        today_row = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM answers
               WHERE user_id=? AND substr(created_at,1,10)=?""", (user["id"], today())).fetchone()
        answered = conn.execute("SELECT COUNT(*) FROM answers WHERE user_id=?", (user["id"],)).fetchone()[0]
        correct = conn.execute("SELECT COALESCE(SUM(is_correct),0) FROM answers WHERE user_id=?",
                               (user["id"],)).fetchone()[0]
        latest = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM (
                   SELECT is_correct,
                          ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY id DESC) AS rn
                   FROM answers WHERE user_id=?
               ) WHERE rn=1""", (user["id"],)).fetchone()
        recent = [dict(r) for r in conn.execute(
            """SELECT id, mode, title, total, correct, score, status, created_at, finished_at
               FROM sessions WHERE user_id=? ORDER BY id DESC LIMIT 5""", (user["id"],))]
        private_count = conn.execute(
            "SELECT COUNT(*) FROM banks WHERE owner_id=? AND is_public=0 AND status='active'",
            (user["id"],)).fetchone()[0]
        pending = 0
        if user["role"] in (db.ROLE_SUPER, db.ROLE_BANK):
            pending = conn.execute("SELECT COUNT(*) FROM bank_submissions WHERE status='pending'").fetchone()[0]
        return {
            "banks": banks,
            "user": user,
            "private_count": private_count,
            "private_limit": 5,
            "can_create_private": private_count < 5,
            "pending_submissions": pending,
            "totals": {
                "banks": len(banks), "questions": total_q, "wrong": wrong_count, "starred": starred,
                "today_answered": today_row["n"], "today_correct": today_row["c"],
                "today_accuracy": round(today_row["c"] / today_row["n"] * 100, 1) if today_row["n"] else 0,
                "answered": latest["n"], "correct": latest["c"],
                "accuracy": round(latest["c"] / latest["n"] * 100, 1) if latest["n"] else 0,
                "attempts": answered,
                "cumulative_accuracy": round(correct / answered * 100, 1) if answered else 0,
            },
            "recent": recent,
            "settings": db.get_settings(user["id"], conn),
        }
    finally:
        conn.close()


def h_bank_create(handler, m, body, query):
    user = require_user(handler)
    if user.get("role") == db.ROLE_EXAM:
        raise ApiError("考试管理员不创建题库，请使用现有公共题库", 403)
    name = clean_text(body.get("name"), 60)
    if not name:
        raise ApiError("题库名称不能为空且不超过 60 字")
    desc = clean_text(body.get("description"), 500)
    conn = db.connect()
    try:
        is_admin = user.get("role") in db.ADMIN_ROLES
        can_publish = user.get("role") in (db.ROLE_SUPER, db.ROLE_BANK)
        if not is_admin:
            private_count = conn.execute(
                "SELECT COUNT(*) FROM banks WHERE owner_id=? AND is_public=0 AND status='active'",
                (user["id"],)).fetchone()[0]
            if private_count >= 5:
                raise ApiError("私有题库最多 5 个，请先删除一个再新建", 409)
        next_sort = conn.execute("SELECT COALESCE(MAX(sort_index),-1)+1 FROM banks").fetchone()[0]
        cur = conn.execute(
            """INSERT INTO banks(name,description,sort_index,created_at,updated_at,owner_id,is_public,status)
               VALUES(?,?,?,?,?,?,?,'active')""",
            (name, desc, next_sort, now(), now(), user["id"],
             1 if can_publish else 0))
        conn.commit()
        return {"id": cur.lastrowid, "name": name, "is_public": 1 if can_publish else 0}
    finally:
        conn.close()


def h_bank_reorder(handler, m, body, query):
    user = require_user(handler)
    ids = body.get("ids")
    if not isinstance(ids, list):
        raise ApiError("排序参数不正确")
    wanted = []
    for raw in ids:
        try:
            bank_id = int(raw)
        except (TypeError, ValueError):
            continue
        if bank_id not in wanted:
            wanted.append(bank_id)
    conn = db.connect()
    try:
        scope, params = bank_scope(user)
        existing = [r["id"] for r in conn.execute(
            """SELECT b.id FROM banks b
               LEFT JOIN user_bank_order o ON o.bank_id=b.id AND o.user_id=?
               WHERE """ + scope + " ORDER BY COALESCE(o.sort_index, b.sort_index), b.id",
            [user["id"]] + params).fetchall()]
        if not wanted:
            raise ApiError("排序列表不能为空")
        unknown = [i for i in wanted if i not in existing]
        if unknown:
            raise ApiError("题库不存在，请刷新后重试")
        ordered = wanted + [i for i in existing if i not in wanted]
        for pos, bank_id in enumerate(ordered):
            conn.execute(
                """INSERT INTO user_bank_order(user_id,bank_id,sort_index) VALUES(?,?,?)
                   ON CONFLICT(user_id,bank_id) DO UPDATE SET sort_index=excluded.sort_index""",
                (user["id"], bank_id, pos))
        conn.commit()
        return {"ok": True, "ids": ordered}
    finally:
        conn.close()


def h_bank_update(handler, m, body, query):
    user = require_user(handler)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank:
            raise ApiError("题库不存在", 404)
        if not can_manage_bank(user, bank):
            raise ApiError("没有权限修改该题库", 403)
        ensure_bank_editable(conn, bank_id)
        fields, params = [], []
        for key in ("name", "description"):
            if key in body:
                max_len = 60 if key == "name" else 500
                value = clean_text(body[key], max_len)
                if key == "name" and not value:
                    raise ApiError("题库名称不能为空")
                fields.append("%s = ?" % key)
                params.append(value)
        if not fields:
            raise ApiError("没有需要更新的字段")
        fields.append("updated_at = ?")
        params.extend([now(), bank_id])
        conn.execute("UPDATE banks SET %s WHERE id = ?" % ", ".join(fields), params)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_bank_delete(handler, m, body, query):
    user = require_user(handler)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank:
            raise ApiError("题库不存在", 404)
        if not can_delete_bank(user, bank):
            raise ApiError("没有权限删除该题库", 403)
        conn.execute(
            """UPDATE bank_submissions SET status='rejected',
                   review_note='源题库已删除，投稿自动关闭', reviewed_at=?
               WHERE status='pending' AND source_bank_id=?""", (now(), bank_id))
        conn.execute("UPDATE banks SET status='deleted',deleted_at=?,updated_at=? WHERE id=?",
                     (now(), now(), bank_id))
        conn.execute("DELETE FROM user_bank_order WHERE bank_id=?", (bank_id,))
        conn.commit()
        audit(handler, "delete_bank", "bank=%s" % bank_id)
        return {"ok": True}
    finally:
        conn.close()


def h_bank_copy(handler, m, body, query):
    user = require_user(handler)
    if user.get("role") in db.ADMIN_ROLES:
        raise ApiError("管理员不创建私有题库，请直接使用公共题库", 403)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank or bank["status"] != "active" or not bank["is_public"]:
            raise ApiError("公共题库不存在", 404)
        private_count = conn.execute(
            "SELECT COUNT(*) FROM banks WHERE owner_id=? AND is_public=0 AND status='active'",
            (user["id"],)).fetchone()[0]
        if private_count >= 5:
            raise ApiError("私有题库最多 5 个，请先删除一个再复制", 409)
        next_sort = conn.execute("SELECT COALESCE(MAX(sort_index),-1)+1 FROM banks").fetchone()[0]
        name = clean_text(body.get("name"), 60) or clean_text(bank["name"] + "（我的）", 60)
        cur = conn.execute(
            """INSERT INTO banks(name,description,sort_index,created_at,updated_at,owner_id,is_public,status,source_bank_id)
               VALUES(?,?,?,?,?,?,0,'active',?)""",
            (name, bank["description"], next_sort, now(), now(), user["id"], bank_id))
        new_id = cur.lastrowid
        rows = conn.execute("SELECT * FROM questions WHERE bank_id=? ORDER BY sort_index,id", (bank_id,)).fetchall()
        for r in rows:
            conn.execute(
                """INSERT INTO questions(bank_id,qtype,stem,options,answer,analysis,chapter,difficulty,
                       tag,fingerprint,sort_index,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (new_id, r["qtype"], r["stem"], r["options"], r["answer"], r["analysis"], r["chapter"],
                 r["difficulty"], r["tag"], r["fingerprint"], r["sort_index"], now()))
        conn.commit()
        return {"id": new_id, "name": name, "question_count": len(rows)}
    finally:
        conn.close()


def h_bank_questions(handler, m, body, query):
    user = require_user(handler)
    bank_id = int(m.group(1))
    page = to_int(query.get("page"), 1, 1, 100000)
    size = to_int(query.get("size"), 50, 1, 200)
    qtypes = [t for t in as_list(query.get("qtype")) if t in ("single", "multi", "judge")]
    keyword = (query.get("q") or "").strip()
    chapter = query.get("chapter") or None
    where, params = build_filter(bank_id=bank_id, qtypes=qtypes, chapter=chapter, keyword=keyword)
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank or not can_read_bank(user, bank):
            raise ApiError("题库不存在或无权查看", 404)
        total = conn.execute("SELECT COUNT(*) FROM questions q" + where, params).fetchone()[0]
        rows = conn.execute(
            """SELECT q.*,
                      w.wrong_count, w.starred, w.note,
                      (SELECT 1 FROM favorites f WHERE f.question_id=q.id AND f.user_id=?) AS favorite
               FROM questions q
               LEFT JOIN wrong w ON w.question_id=q.id AND w.user_id=?""" + where +
            " ORDER BY q.sort_index, q.id LIMIT ? OFFSET ?",
            [user["id"], user["id"]] + params + [size, (page - 1) * size],
        ).fetchall()
        chapters = [(r["chapter"], r["n"]) for r in conn.execute(
            "SELECT chapter, COUNT(*) AS n FROM questions WHERE bank_id=? AND chapter<>'' GROUP BY chapter ORDER BY MIN(sort_index)",
            (bank_id,))]
        return {"total": total, "page": page, "size": size, "items": [question_row(r) for r in rows],
                "chapters": chapters}
    finally:
        conn.close()


def h_bank_detail(handler, m, body, query):
    user = require_user(handler)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
        if not bank or not can_read_bank(user, bank):
            raise ApiError("题库不存在或无权查看", 404)
        counts = conn.execute(
            """SELECT COUNT(*) AS total, SUM(qtype='single') AS single,
                      SUM(qtype='multi') AS multi, SUM(qtype='judge') AS judge FROM questions WHERE bank_id=?""",
            (bank_id,)).fetchone()
        prog = conn.execute("SELECT last_qid, updated_at FROM progress WHERE user_id=? AND bank_id=?",
                            (user["id"], bank_id)).fetchone()
        data = dict(bank)
        data.update({k: (counts[k] or 0) for k in ("total", "single", "multi", "judge")})
        data["progress"] = dict(prog) if prog else None
        data["can_manage"] = can_manage_bank(user, bank)
        data["can_delete"] = can_delete_bank(user, bank)
        return data
    finally:
        conn.close()


# ------------------------------------------------------------------ 导入
def h_import_preview(handler, m, body, query):
    filename = body.get("filename") or ""
    data_b64 = body.get("data") or ""
    if "," in data_b64[:60] and data_b64.strip().startswith("data:"):
        data_b64 = data_b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(data_b64, validate=False)
    except Exception:
        raise ApiError("文件内容解析失败")
    if not raw:
        raise ApiError("文件内容为空")
    try:
        result = importer.parse_file(filename, raw)
    except ValueError as e:
        raise ApiError(str(e))
    if len(result["rows"]) > 5000:
        result["rows"] = result["rows"][:5000]
        result["warnings"].append("题目超过 5000 条，仅预览前 5000 条，请分批导入")
    return result


def h_import_commit(handler, m, body, query):
    user = require_user(handler)
    rows = body.get("rows") or []
    if not isinstance(rows, list) or not rows:
        raise ApiError("没有可导入的题目")
    if len(rows) > 5000:
        raise ApiError("单次最多导入 5000 题，请分批导入")
    conn = db.connect()
    try:
        raw_bank_id = body.get("bank_id")
        if raw_bank_id not in (None, "", 0, "0"):
            try:
                bank_id = int(raw_bank_id)
            except (TypeError, ValueError):
                raise ApiError("目标题库参数不正确")
            bank = conn.execute("SELECT * FROM banks WHERE id=?", (bank_id,)).fetchone()
            if not bank or bank["status"] != "active":
                raise ApiError("目标题库不存在", 404)
            if not can_manage_bank(user, bank):
                raise ApiError("没有权限向该题库导入题目", 403)
            ensure_bank_editable(conn, bank_id)
        else:
            if user.get("role") == db.ROLE_EXAM:
                raise ApiError("考试管理员不创建题库，请导入到现有公共题库或联系题库管理员", 403)
            is_admin = user.get("role") in db.ADMIN_ROLES
            can_publish = user.get("role") in (db.ROLE_SUPER, db.ROLE_BANK)
            if not is_admin:
                private_count = conn.execute(
                    "SELECT COUNT(*) FROM banks WHERE owner_id=? AND is_public=0 AND status='active'",
                    (user["id"],)).fetchone()[0]
                if private_count >= 5:
                    raise ApiError("私有题库最多 5 个，请先删除一个再新建", 409)
            name = clean_text(body.get("bank_name"), 60) or "未命名题库"
            desc = clean_text(body.get("description"), 500) or "由文件导入"
            next_sort = conn.execute("SELECT COALESCE(MAX(sort_index),-1)+1 FROM banks").fetchone()[0]
            cur = conn.execute(
                """INSERT INTO banks(name,description,sort_index,created_at,updated_at,owner_id,is_public,status)
                   VALUES(?,?,?,?,?,?,?,'active')""",
                (name, desc, next_sort, now(), now(), user["id"],
                 1 if can_publish else 0))
            bank_id = cur.lastrowid

        max_idx = conn.execute("SELECT COALESCE(MAX(sort_index),0) FROM questions WHERE bank_id=?", (bank_id,)).fetchone()[0]
        added = skipped = failed = 0
        errors = []
        for raw in rows:
            try:
                q = importer.normalize_row(raw)
            except Exception:
                failed += 1
                if len(errors) < 20:
                    errors.append({"stem": "", "message": "题目格式错误"})
                continue
            if q["status"] != "ok":
                failed += 1
                if len(errors) < 20:
                    errors.append({"stem": q.get("stem", "")[:40], "message": q.get("message") or "格式错误"})
                continue
            fp = importer.fingerprint(q)
            max_idx += 1
            try:
                cur = conn.execute(
                    """INSERT INTO questions(bank_id, qtype, stem, options, answer, analysis, chapter,
                                             difficulty, tag, fingerprint, sort_index, created_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (bank_id, q["qtype"], q["stem"], json.dumps(q["options"], ensure_ascii=False),
                     q["answer"], q.get("analysis", ""), q.get("chapter", ""), q.get("difficulty", 3),
                     q.get("tag", ""), fp, max_idx, now()))
                if cur.rowcount:
                    added += 1
                else:
                    skipped += 1
            except sqlite3.IntegrityError:
                skipped += 1
            except Exception:
                failed += 1
                if len(errors) < 20:
                    errors.append({"stem": q.get("stem", "")[:40], "message": "写入失败"})
        conn.execute("UPDATE banks SET updated_at=? WHERE id=?", (now(), bank_id))
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM questions WHERE bank_id=?", (bank_id,)).fetchone()[0]
        dup_row = conn.execute(
            """SELECT COUNT(*) AS groups, COALESCE(SUM(n - 1), 0) AS extra
               FROM (SELECT COUNT(*) AS n FROM questions
                     WHERE bank_id=? AND fingerprint<>''
                     GROUP BY fingerprint HAVING COUNT(*)>1)""",
            (bank_id,)).fetchone()
        return {"bank_id": bank_id, "added": added, "skipped": skipped, "failed": failed,
                "errors": errors, "bank_total": total,
                "duplicate_groups": dup_row["groups"], "duplicate_count": dup_row["extra"]}
    finally:
        conn.close()


def _dedup_question_fingerprint(row):
    if row["fingerprint"]:
        return row["fingerprint"]
    try:
        options = json.loads(row["options"] or "[]")
    except Exception:
        options = []
    return importer.fingerprint({"qtype": row["qtype"], "stem": row["stem"],
                                 "options": options, "answer": row["answer"]})


def h_bank_deduplicate(handler, m, body, query):
    """清理同一题库内完全重复的题目：保留最早一道，已有历史记录的重复题不删除。"""
    user = require_user(handler)
    bank_id = int(m.group(1))
    conn = db.connect()
    try:
        bank = conn.execute("SELECT * FROM banks WHERE id=? AND status='active'", (bank_id,)).fetchone()
        if not bank:
            raise ApiError("题库不存在", 404)
        if not can_manage_bank(user, bank):
            raise ApiError("没有权限去重该题库", 403)
        ensure_bank_editable(conn, bank_id)
        rows = conn.execute(
            "SELECT id, fingerprint, qtype, stem, options, answer FROM questions WHERE bank_id=? ORDER BY id",
            (bank_id,)).fetchall()
        groups = {}
        for row in rows:
            fp = _dedup_question_fingerprint(row)
            if not fp:
                continue
            groups.setdefault(fp, []).append(row)
        duplicate_groups = [g for g in groups.values() if len(g) > 1]
        duplicate_count = sum(len(g) - 1 for g in duplicate_groups)

        referenced = set()

        def add_refs(ids):
            for qid in ids or []:
                try:
                    referenced.add(int(qid))
                except (TypeError, ValueError):
                    pass

        for table in ("answers", "wrong", "favorites", "exam_wrong_pending"):
            try:
                add_refs([r[0] for r in conn.execute(
                    "SELECT DISTINCT question_id FROM %s" % table).fetchall()])
            except sqlite3.OperationalError:
                pass
        for r in conn.execute("SELECT config FROM sessions").fetchall():
            try:
                add_refs((json.loads(r["config"] or "{}").get("question_ids") or []))
            except Exception:
                pass
        for r in conn.execute("SELECT payload FROM exam_papers").fetchall():
            try:
                add_refs([q.get("id") for q in json.loads(r["payload"] or "[]")
                          if isinstance(q, dict)])
            except Exception:
                pass

        removed = kept = 0
        for group in duplicate_groups:
            keeper = min(int(g["id"]) for g in group)
            for row in group:
                qid = int(row["id"])
                if qid == keeper:
                    continue
                if qid in referenced:
                    kept += 1
                    continue
                conn.execute("DELETE FROM questions WHERE id=?", (qid,))
                removed += 1
        if removed:
            conn.execute("UPDATE banks SET updated_at=? WHERE id=?", (now(), bank_id))
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM questions WHERE bank_id=?", (bank_id,)).fetchone()[0]
        remaining = conn.execute(
            """SELECT COUNT(*) FROM (SELECT COUNT(*) AS n FROM questions
               WHERE bank_id=? AND fingerprint<>''
               GROUP BY fingerprint HAVING COUNT(*)>1)""", (bank_id,)).fetchone()[0]
        if removed:
            audit(handler, "deduplicate_bank",
                  "bank=%s removed=%s kept=%s groups=%s" % (bank_id, removed, kept, len(duplicate_groups)))
        return {"ok": True, "bank_id": bank_id, "bank_total": total,
                "duplicate_groups": len(duplicate_groups), "duplicate_count": duplicate_count,
                "removed": removed, "kept": kept, "remaining_groups": remaining}
    finally:
        conn.close()


# ------------------------------------------------------------------ 题目
def h_question_update(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if not row:
            raise ApiError("题目不存在", 404)
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (row["bank_id"],)).fetchone()
        if not can_manage_bank(user, bank):
            raise ApiError("没有权限修改该题库的题目", 403)
        ensure_bank_editable(conn, row["bank_id"])
        qtype = str(body.get("qtype", row["qtype"]) or "")
        if qtype not in ("single", "multi", "judge"):
            raise ApiError("题型不正确")
        stem = clean_text(body.get("stem", row["stem"]), 20000)
        if not stem:
            raise ApiError("题干不能为空")
        raw_options = body.get("options")
        if raw_options is None:
            raw_options = json.loads(row["options"] or "[]")
        if not isinstance(raw_options, list):
            raise ApiError("选项格式不正确")
        options = []
        for o in raw_options:
            if not isinstance(o, dict):
                raise ApiError("选项格式不正确")
            text = clean_text(o.get("text"), 5000)
            if not text:
                continue
            key = str(o.get("key", "")).strip().upper()[:1]
            if not re.match(r"^[A-Z]$", key):
                raise ApiError("选项编号只能是一个大写字母")
            if any(x["key"] == key for x in options):
                raise ApiError("选项编号不能重复")
            options.append({"key": key, "text": text})
        raw_answer = str(body.get("answer", row["answer"]) or "").strip().upper()
        answer = re.sub(r"[^A-Z]", "", raw_answer)
        if qtype == "judge":
            options = [{"key": "A", "text": "正确"}, {"key": "B", "text": "错误"}]
            if raw_answer in ("正确", "对", "√", "TRUE", "T"):
                answer = "A"
            elif raw_answer in ("错误", "错", "×", "FALSE", "F"):
                answer = "B"
        if qtype == "judge" and answer not in ("A", "B"):
            raise ApiError("判断题答案只能是 正确/错误")
        if qtype in ("single", "multi") and len(options) < 2:
            raise ApiError("选择题至少需要两个选项")
        if qtype == "single" and len(answer) != 1:
            raise ApiError("单选题只能有一个答案")
        if qtype == "multi" and len(answer) < 2:
            raise ApiError("多选题至少两个答案")
        keys = [o["key"] for o in options]
        if qtype == "multi":
            # 多选题答案入库即规范化：去重并按选项字母排序，避免同一组答案因输入顺序不同被判错。
            answer = "".join(sorted(set(answer), key=lambda ch: keys.index(ch) if ch in keys else 99))
        if not answer or any(k not in keys for k in answer):
            raise ApiError("题干、答案或选项不完整")
        # 判断题、单选题保持单字母；多选题上面的排序已处理。
        if qtype == "single" and (len(answer) != 1 or answer not in keys):
            raise ApiError("单选题只能有一个答案")
        difficulty = to_int(body.get("difficulty", row["difficulty"]), -1)
        if difficulty < 1 or difficulty > 5:
            raise ApiError("难度必须是 1-5 的整数")
        fingerprint = importer.fingerprint({"qtype": qtype, "stem": stem, "options": options, "answer": answer})
        try:
            conn.execute(
                """UPDATE questions SET qtype=?, stem=?, options=?, answer=?, analysis=?, chapter=?,
                       difficulty=?, tag=?, fingerprint=? WHERE id=?""",
                (qtype, stem, json.dumps(options, ensure_ascii=False), answer,
                 clean_text(body.get("analysis", row["analysis"]), 5000),
                 clean_text(body.get("chapter", row["chapter"]), 100),
                 difficulty, clean_text(body.get("tag", row["tag"]), 100), fingerprint, qid))
        except sqlite3.IntegrityError:
            raise ApiError("保存失败：数据库校验冲突，请刷新后重试", 409)
        conn.execute("UPDATE banks SET updated_at=? WHERE id=?", (now(), row["bank_id"]))
        conn.commit()
        return {"ok": True, "question": get_question(conn, qid, user["id"])}
    finally:
        conn.close()


def h_question_delete(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if not row:
            raise ApiError("题目不存在", 404)
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (row["bank_id"],)).fetchone()
        if not can_manage_bank(user, bank):
            raise ApiError("没有权限删除该题库的题目", 403)
        ensure_bank_editable(conn, row["bank_id"])
        conn.execute("DELETE FROM questions WHERE id=?", (qid,))
        conn.execute("UPDATE banks SET updated_at=? WHERE id=?", (now(), row["bank_id"]))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_question_get(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        qid = int(m.group(1))
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if not row:
            raise ApiError("题目不存在", 404)
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (row["bank_id"],)).fetchone()
        if not can_read_bank(user, bank):
            raise ApiError("无权查看该题目", 403)
        return get_question(conn, qid, user["id"])
    finally:
        conn.close()


def h_chapters(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        bank_id = query.get("bank_id")
        if bank_id:
            bank = conn.execute("SELECT * FROM banks WHERE id=?", (int(bank_id),)).fetchone()
            if not bank or not can_read_bank(user, bank):
                raise ApiError("题库不存在或无权查看", 404)
        scope, params = bank_scope(user)
        rows = conn.execute(
            """SELECT q.chapter, COUNT(*) AS n FROM questions q JOIN banks b ON b.id=q.bank_id
               WHERE """ + scope + " AND q.chapter<>''" +
            (" AND q.bank_id=?" if bank_id else "") +
            " GROUP BY q.chapter ORDER BY q.chapter",
            params + ([int(bank_id)] if bank_id else [])).fetchall()
        return {"items": [{"chapter": r["chapter"], "count": r["n"]} for r in rows]}
    finally:
        conn.close()


# ------------------------------------------------------------------ 练习
def _session_title(mode, labels):
    return {"seq": "顺序刷题", "random": "随机刷题", "type": "专项练习", "wrong": "错题专练",
            "favorite": "收藏练习", "exam": "模拟考试"}.get(mode, "练习") + (
        " · " + labels if labels else "")


def h_practice_start(handler, m, body, query):
    user = require_user(handler)
    mode = body.get("mode") or "random"
    if mode not in ("random", "seq", "type", "wrong", "favorite"):
        raise ApiError("未知的练习模式")
    try:
        bank_ids = [int(x) for x in as_list(body.get("bank_ids"))]
        if body.get("bank_id"):
            bank_ids = [int(body.get("bank_id"))]
    except (TypeError, ValueError):
        raise ApiError("题库参数不正确")
    qtypes = [t for t in as_list(body.get("qtypes")) if t in ("single", "multi", "judge")]
    chapter = body.get("chapter") or None
    count = to_int(body.get("count"), 300 if mode == "wrong" else 20, 1, 300)
    shuffle_options = bool(body.get("shuffle_options"))
    conn = db.connect()
    try:
        scope, scope_params = bank_scope(user)
        visible_ids = [r["id"] for r in conn.execute(
            "SELECT b.id FROM banks b WHERE " + scope, scope_params).fetchall()]
        if bank_ids:
            if any(i not in visible_ids for i in bank_ids):
                raise ApiError("所选题库不存在或无权访问", 403)
        else:
            bank_ids = visible_ids
        if not bank_ids:
            raise ApiError("当前没有可用题库", 404)
        if mode == "wrong" and to_int(body.get("question_id"), 0) > 0:
            qid = to_int(body.get("question_id"), 0)
            row = conn.execute(
                """SELECT q.id FROM wrong w JOIN questions q ON q.id=w.question_id
                   JOIN banks b ON b.id=q.bank_id
                   WHERE w.user_id=? AND q.id=? AND """ + scope,
                [user["id"], qid] + scope_params).fetchone()
            if not row:
                raise ApiError("该题不在错题本中或题库已不可用", 404)
            ids = [row["id"]]
            start_index = 0
        elif mode == "wrong":
            rows = conn.execute(
                """SELECT q.id FROM wrong w JOIN questions q ON q.id=w.question_id
                   WHERE w.user_id=? %s %s ORDER BY w.wrong_count DESC, w.last_at DESC""" % (
                    "AND q.bank_id IN (%s)" % placeholders(len(bank_ids)) if bank_ids else "",
                    "AND q.qtype IN (%s)" % placeholders(len(qtypes)) if qtypes else "",
                ),
                (user["id"],) + tuple(bank_ids) + tuple(qtypes)).fetchall()
            if body.get("only_starred"):
                rows = conn.execute(
                    """SELECT q.id FROM wrong w JOIN questions q ON q.id=w.question_id
                       WHERE w.user_id=? AND w.starred=1""" +
                    (" AND q.bank_id IN (%s)" % placeholders(len(bank_ids)) if bank_ids else "") +
                    (" AND q.qtype IN (%s)" % placeholders(len(qtypes)) if qtypes else "") +
                    " ORDER BY w.wrong_count DESC, w.last_at DESC",
                    (user["id"],) + tuple(bank_ids) + tuple(qtypes)).fetchall()
            ids = [r["id"] for r in rows]
            if not ids:
                raise ApiError("错题本是空的，先去练习吧", 404)
            ids = ids[:count]
            start_index = 0
        elif mode == "favorite":
            where, params = build_filter(bank_ids=bank_ids, qtypes=qtypes)
            ids = [r["id"] for r in conn.execute(
                "SELECT q.id FROM favorites f JOIN questions q ON q.id=f.question_id" + where +
                " AND f.user_id=? ORDER BY f.created_at DESC", params + [user["id"]]).fetchall()]
            if not ids:
                raise ApiError("收藏夹是空的，先在练习里收藏几道题", 404)
            start_index = 0
        else:
            where, params = build_filter(bank_ids=bank_ids, qtypes=qtypes, chapter=chapter)
            if mode == "seq":
                ids = [r["id"] for r in conn.execute(
                    "SELECT q.id FROM questions q" + where + " ORDER BY q.bank_id, q.sort_index, q.id", params).fetchall()]
                start_index = 0
                if body.get("resume") and body.get("bank_id"):
                    prog = conn.execute("SELECT last_qid FROM progress WHERE user_id=? AND bank_id=?",
                                        (user["id"], int(body.get("bank_id")))).fetchone()
                    if prog and prog["last_qid"] in ids:
                        nxt = ids.index(prog["last_qid"]) + 1
                        start_index = nxt if nxt < len(ids) else 0
            elif mode in ("random", "type"):
                if mode == "type" and not qtypes:
                    raise ApiError("请选择题型")
                ids = [r["id"] for r in conn.execute(
                    "SELECT q.id FROM questions q" + where + " ORDER BY RANDOM() LIMIT ?", params + [count]).fetchall()]
                start_index = 0
            if not ids:
                raise ApiError("没有符合条件的题目", 404)

        resumed = start_index > 0
        # 顺序刷题按批下发，首屏只取 50 题；其余用 /practice/more 续取
        batch_size = 50 if mode == "seq" else 300
        all_ids = ids
        window = all_ids[start_index:start_index + batch_size]
        start_index_note = start_index
        start_index = 0
        bank_names = [r["name"] for r in conn.execute(
            "SELECT name FROM banks WHERE id IN (%s)" % placeholders(len(bank_ids)), bank_ids)] if bank_ids else []
        title = _session_title(mode, "、".join(bank_names))
        config = {"question_ids": all_ids, "start_index": start_index_note,
                  "shuffle_options": shuffle_options, "delivered": len(window)}
        cur = conn.execute(
            """INSERT INTO sessions(mode, bank_ids, title, total, config, created_at, user_id)
               VALUES(?,?,?,?,?,?,?)""",
            (mode, json.dumps(bank_ids), title, len(all_ids), json.dumps(config), now(), user["id"]))
        sid = cur.lastrowid
        conn.commit()
        questions = get_questions(conn, window, user["id"], include_answer=False)
        total_count = len(all_ids) - start_index_note
        return {"session_id": sid, "mode": mode, "title": title, "total": total_count,
                "start_index": 0, "offset": start_index_note, "resumed": resumed,
                "batch": len(window), "has_more": len(window) < total_count,
                "questions": questions}
    finally:
        conn.close()


def h_practice_more(handler, m, body, query):
    """顺序刷题续取下一批题目，避免一次下发整库。"""
    user = require_user(handler)
    sid = to_int(body.get("session_id"), 0)
    offset = to_int(body.get("offset"), 0, 0, 100000)
    conn = db.connect()
    try:
        session = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not session or session["user_id"] != user["id"]:
            raise ApiError("练习不存在", 404)
        if session["status"] != "ongoing":
            raise ApiError("该练习已结束，请重新开始", 409)
        try:
            cfg = json.loads(session["config"] or "{}")
        except Exception:
            cfg = {}
        ids = [int(x) for x in (cfg.get("question_ids") or [])]
        base = to_int(cfg.get("start_index"), 0, 0, 100000)
        start = base + offset
        batch = ids[start:start + 50]
        if not batch:
            return {"questions": [], "offset": offset, "total": max(0, len(ids) - base), "has_more": False}
        cfg["delivered"] = offset + len(batch)
        conn.execute("UPDATE sessions SET config=? WHERE id=?", (json.dumps(cfg), sid))
        conn.commit()
        return {"questions": get_questions(conn, batch, user["id"], False),
                "offset": offset, "total": max(0, len(ids) - base),
                "has_more": start + len(batch) < len(ids)}
    finally:
        conn.close()


def _update_wrong(conn, uid, qid, correct, user_answer, settings):
    row = conn.execute("SELECT wrong_count, streak, starred FROM wrong WHERE user_id=? AND question_id=?",
                       (uid, qid)).fetchone()
    if not correct:
        if row:
            wrong_count = row["wrong_count"] + 1
            # 错 2 次即自动标记为重点题
            starred = 1 if (row["starred"] or wrong_count >= 2) else 0
            conn.execute(
                """UPDATE wrong SET wrong_count=?, streak=0, last_answer=?, last_at=?, starred=?
                   WHERE user_id=? AND question_id=?""",
                (wrong_count, user_answer, now(), starred, uid, qid))
        else:
            conn.execute(
                """INSERT INTO wrong(user_id,question_id,wrong_count,streak,last_answer,first_at,last_at,starred)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (uid, qid, 1, 0, user_answer, now(), now(), 0))
        return
    if row:
        streak = row["streak"] + 1
        clear = int(settings.get("clearStreak", "2") or 0)
        if clear and streak >= clear:
            conn.execute("DELETE FROM wrong WHERE user_id=? AND question_id=?", (uid, qid))
        else:
            conn.execute("UPDATE wrong SET streak=?, last_answer=?, last_at=? WHERE user_id=? AND question_id=?",
                         (streak, user_answer, now(), uid, qid))


def h_practice_answer(handler, m, body, query):
    user = require_user(handler)
    sid = to_int(body.get("session_id"), 0)
    qid = to_int(body.get("question_id"), 0)
    user_answer = str(body.get("answer") or "")[:20].upper().replace(" ", "")
    spent = to_int(body.get("spent"), 0, 0, 86400)
    conn = db.connect()
    try:
        session = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not session or session["user_id"] != user["id"]:
            raise ApiError("练习不存在", 404)
        if session["status"] != "ongoing":
            raise ApiError("该练习已结束，请重新开始", 409)
        try:
            allowed = {int(x) for x in (json.loads(session["config"] or "{}").get("question_ids") or [])}
        except Exception:
            allowed = set()
        if qid not in allowed:
            raise ApiError("该题不属于当前练习，请刷新后重试", 403)
        q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if not q:
            raise ApiError("题目不存在", 404)
        correct = canon_answer(user_answer) == canon_answer(q["answer"])
        conn.execute(
            """INSERT INTO answers(session_id, question_id, user_answer, is_correct, spent, created_at, user_id)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(session_id, question_id) DO UPDATE SET
                 user_answer=excluded.user_answer, is_correct=excluded.is_correct, spent=excluded.spent""",
            (sid, qid, user_answer, 1 if correct else 0, spent, now(), user["id"]))
        _update_wrong(conn, user["id"], qid, correct, user_answer, db.get_settings(user["id"], conn))
        stat = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM answers WHERE session_id=?", (sid,)).fetchone()
        conn.execute("UPDATE sessions SET answered=?, correct=? WHERE id=?", (stat["n"], stat["c"], sid))
        if session["mode"] == "seq":
            conn.execute(
                """INSERT INTO progress(user_id,bank_id,mode,last_qid,updated_at) VALUES(?,?,'seq',?,?)
                   ON CONFLICT(user_id,bank_id) DO UPDATE SET last_qid=excluded.last_qid, updated_at=excluded.updated_at""",
                (user["id"], q["bank_id"], qid, now()))
        conn.commit()
        w = conn.execute("SELECT wrong_count, starred FROM wrong WHERE user_id=? AND question_id=?",
                         (user["id"], qid)).fetchone()
        return {"correct": correct, "answer": q["answer"], "analysis": q["analysis"],
                "answered": stat["n"], "correct_count": stat["c"],
                "wrong_count": w["wrong_count"] if w else 0, "starred": w["starred"] if w else 0}
    finally:
        conn.close()


def h_practice_finish(handler, m, body, query):
    user = require_user(handler)
    sid = to_int(body.get("session_id"), 0)
    conn = db.connect()
    try:
        session = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not session or session["user_id"] != user["id"]:
            raise ApiError("练习不存在", 404)
        if session["status"] != "ongoing":
            raise ApiError("练习已结束", 409)
        duration = to_int((datetime.datetime.now() - parse_dt(session["created_at"])).total_seconds(), 0, 0, 86400)
        conn.execute("UPDATE sessions SET status='finished', finished_at=?, duration=? WHERE id=?",
                     (now(), duration, sid))
        conn.commit()
        stat = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM answers WHERE session_id=?", (sid,)).fetchone()
        return {"answered": stat["n"], "correct": stat["c"], "duration": duration,
                "accuracy": round(stat["c"] / stat["n"] * 100, 1) if stat["n"] else 0}
    finally:
        conn.close()


# ------------------------------------------------------------------ 考试
def h_exam_start(handler, m, body, query):
    user = require_user(handler)
    try:
        bank_ids = [int(x) for x in as_list(body.get("bank_ids"))]
    except (TypeError, ValueError):
        raise ApiError("题库参数不正确")
    total = to_int(body.get("total"), 20, 10, 300)
    total = total - total % 10
    duration = to_int(body.get("duration"), 0)
    if duration and duration < 60:
        raise ApiError("考试时长至少 1 分钟")
    duration = min(24 * 3600, duration)
    settings = db.get_settings(user["id"])
    shuffle_options = bool(body.get("shuffle_options"))
    ratios = body.get("ratios") or {}
    if not isinstance(ratios, dict):
        raise ApiError("题型比例格式不正确")
    conn = db.connect()
    try:
        scope, scope_params = bank_scope(user)
        visible_ids = [r["id"] for r in conn.execute(
            "SELECT b.id FROM banks b WHERE " + scope, scope_params).fetchall()]
        if bank_ids and any(i not in visible_ids for i in bank_ids):
            raise ApiError("所选题库不存在或无权访问", 403)
        if not bank_ids:
            bank_ids = visible_ids
        if not bank_ids:
            raise ApiError("当前没有可用题库", 404)
        where, params = build_filter(bank_ids=bank_ids)
        base = where or " WHERE 1=1"
        avail = {}
        for r in conn.execute("SELECT qtype, COUNT(*) AS n FROM questions q" + where + " GROUP BY qtype", params):
            avail[r["qtype"]] = r["n"]
        if sum(avail.values()) == 0:
            raise ApiError("所选题库没有题目")
        if ratios:
            try:
                weights = {k: float(ratios.get(k, 0) or 0) for k in ("single", "multi", "judge")}
            except (TypeError, ValueError):
                raise ApiError("题型比例格式不正确")
            if any(v < 0 for v in weights.values()):
                raise ApiError("题型比例不能为负数")
        else:
            weights = {k: avail.get(k, 0) for k in ("single", "multi", "judge")}
        if sum(weights.values()) <= 0:
            weights = {k: avail.get(k, 0) for k in ("single", "multi", "judge")}
        want = {}
        for k in weights:
            want[k] = int(round(total * weights[k] / sum(weights.values()))) if sum(weights.values()) else 0
        # 修正因四舍五入产生的差额，优先补给题量充足、占比高的题型
        diff = total - sum(want.values())
        order = sorted(want, key=lambda k: (-weights[k], avail.get(k, 0)))
        i = 0
        while diff != 0 and order:
            k = order[i % len(order)]
            if diff > 0 and want[k] < avail.get(k, 0):
                want[k] += 1
                diff -= 1
            elif diff < 0 and want[k] > 0:
                want[k] -= 1
                diff += 1
            i += 1
            if i > 1000:
                break
        # 某题型题目不足时，用其他题型补齐
        short = total - sum(min(want[k], avail.get(k, 0)) for k in want)
        ids = []
        for k in ("single", "multi", "judge"):
            n = min(want.get(k, 0), avail.get(k, 0))
            if n > 0:
                ids += [r["id"] for r in conn.execute(
                    "SELECT q.id FROM questions q" + base + " AND q.qtype=? ORDER BY RANDOM() LIMIT ?",
                    params + [k, n]).fetchall()]
        if short > 0:
            extra = [r["id"] for r in conn.execute(
                "SELECT q.id FROM questions q" + base + " ORDER BY RANDOM() LIMIT ?", params + [short + len(ids)]).fetchall()]
            for x in extra:
                if len(ids) >= total:
                    break
                if x not in ids:
                    ids.append(x)
        ids = ids[:total]
        if not ids:
            raise ApiError("没有可抽取的题目", 404)
        if duration <= 0:
            duration = len(ids) * max(1, to_int(settings.get("examPerMinute"), 1, 1, 10)) * 60
        detail = {k: 0 for k in ("single", "multi", "judge")}
        for r in conn.execute("SELECT qtype, COUNT(*) AS n FROM questions WHERE id IN (%s) GROUP BY qtype" % placeholders(len(ids)), ids):
            detail[r["qtype"]] = r["n"]
        title = "模拟考试 · %d 题" % len(ids)
        config = {"question_ids": ids, "shuffle_options": shuffle_options, "duration": duration,
                  "composition": detail, "start_index": 0}
        cur = conn.execute(
            """INSERT INTO sessions(mode, bank_ids, title, total, config, created_at, user_id)
               VALUES('exam',?,?,?,?,?,?)""",
            (json.dumps(bank_ids), title, len(ids), json.dumps(config), now(), user["id"]))
        sid = cur.lastrowid
        conn.commit()
        questions = [get_question(conn, i, user["id"], include_answer=False) for i in ids]
        return {"session_id": sid, "title": title, "total": len(ids), "duration": duration,
                "composition": detail, "questions": questions, "started_at": now()}
    finally:
        conn.close()


def h_exam_submit(handler, m, body, query):
    user = require_user(handler)
    sid = to_int(body.get("session_id"), 0)
    user_answers = body.get("answers") or {}
    if isinstance(user_answers, list):
        user_answers = {str(a.get("question_id")): a.get("answer", "")
                        for a in user_answers if isinstance(a, dict)}
    if not isinstance(user_answers, dict):
        raise ApiError("答案格式不正确")
    conn = db.connect()
    try:
        session = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not session or session["user_id"] != user["id"]:
            raise ApiError("考试不存在", 404)
        if session["status"] != "ongoing":
            raise ApiError("该考试已交卷，不能重复提交", 409)
        config = json.loads(session["config"] or "{}")
        ids = config.get("question_ids") or []
        settings = db.get_settings(user["id"], conn)
        items, correct = [], 0
        for qid in ids:
            q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if not q:
                continue
            ua = str(user_answers.get(str(qid), "") or "")[:20].upper().replace(" ", "")
            ok = canon_answer(ua) == canon_answer(q["answer"])
            correct += 1 if ok else 0
            conn.execute(
                """INSERT INTO answers(session_id, question_id, user_answer, is_correct, spent, created_at, user_id)
                   VALUES(?,?,?,?,0,?,?)
                   ON CONFLICT(session_id, question_id) DO UPDATE SET
                     user_answer=excluded.user_answer, is_correct=excluded.is_correct""",
                (sid, qid, ua, 1 if ok else 0, now(), user["id"]))
            _update_wrong(conn, user["id"], qid, ok, ua, settings)
            items.append({"id": q["id"], "qtype": q["qtype"], "stem": q["stem"],
                          "options": json.loads(q["options"] or "[]"),
                          "answer": q["answer"], "analysis": q["analysis"],
                          "chapter": q["chapter"], "bank_id": q["bank_id"],
                          "user_answer": ua, "correct": ok})
        total = len(items)
        duration = to_int((datetime.datetime.now() - started).total_seconds(), 0, 0, 86400)
        score = round(correct / total * 100, 1) if total else 0
        conn.execute(
            """UPDATE sessions SET answered=?, correct=?, status='finished', score=?, duration=?,
                   finished_at=? WHERE id=?""",
            (total, correct, score, duration, now(), sid))
        conn.commit()
        return {"score": score, "correct": correct, "total": total, "duration": duration,
                "items": items, "session_id": sid, "title": session["title"],
                "created_at": session["created_at"],
                "composition": config.get("composition")}
    finally:
        conn.close()


# ------------------------------------------------------------------ 会话/记录
def h_sessions(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        mode = query.get("mode")
        rows = conn.execute(
            """SELECT id, mode, title, total, answered, correct, score, duration, status, created_at, finished_at
               FROM sessions WHERE user_id=? %s ORDER BY id DESC LIMIT 50""" % (
                "AND mode=?" if mode else ""),
            (user["id"], mode) if mode else (user["id"],)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


def h_session_detail(handler, m, body, query):
    user = require_user(handler)
    sid = int(m.group(1))
    conn = db.connect()
    try:
        s = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not s or s["user_id"] != user["id"]:
            raise ApiError("记录不存在", 404)
        config = json.loads(s["config"] or "{}")
        ids = config.get("question_ids") or []
        ans = {r["question_id"]: r["user_answer"] for r in conn.execute(
            "SELECT question_id, user_answer FROM answers WHERE session_id=?", (sid,))}
        items = []
        for qid in ids:
            row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if not row:
                continue
            q = question_row(row, True)
            q["user_answer"] = ans.get(qid, "")
            q["correct"] = canon_answer(q["user_answer"]) == canon_answer(q["answer"])
            items.append(q)
        data = dict(s)
        data["config"] = config
        data["items"] = items
        return data
    finally:
        conn.close()


def h_session_delete(handler, m, body, query):
    user = require_user(handler)
    sid = int(m.group(1))
    conn = db.connect()
    try:
        s = conn.execute("SELECT id FROM sessions WHERE id=? AND user_id=?", (sid, user["id"])).fetchone()
        if not s:
            raise ApiError("记录不存在", 404)
        conn.execute("DELETE FROM answers WHERE session_id=? AND user_id=?", (sid, user["id"]))
        conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ------------------------------------------------------------------ 错题本 / 收藏
def h_wrong(handler, m, body, query):
    user = require_user(handler)
    bank_id = query.get("bank_id")
    qtypes = as_list(query.get("qtype"))
    only_starred = query.get("starred") == "1"
    page = to_int(query.get("page"), 1, 1, 100000)
    size = to_int(query.get("size"), 200, 1, 500)
    scope, scope_params = bank_scope(user)
    where = ["w.user_id=?", scope]
    params = [user["id"]] + scope_params
    if bank_id:
        where.append("q.bank_id=?")
        params.append(int(bank_id))
    if qtypes:
        where.append("q.qtype IN (%s)" % placeholders(len(qtypes)))
        params.extend(qtypes)
    if only_starred:
        where.append("w.starred=1")
    conn = db.connect()
    try:
        base = """FROM wrong w JOIN questions q ON q.id=w.question_id JOIN banks b ON b.id=q.bank_id
               WHERE """ + " AND ".join(where)
        stats = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(w.starred),0) AS s " + base, params).fetchone()
        rows = conn.execute(
            """SELECT q.*, w.wrong_count, w.streak, w.starred, w.note, w.last_answer, w.last_at, b.name AS bank_name
               """ + base + " ORDER BY w.wrong_count DESC, w.last_at DESC LIMIT ? OFFSET ?",
            params + [size, (page - 1) * size]).fetchall()
        items = [question_row(r) for r in rows]
        for item, r in zip(items, rows):
            item["bank_name"] = r["bank_name"]
        total = stats["n"]
        return {"items": items, "total": total, "starred": stats["s"], "page": page, "size": size,
                "has_more": (page - 1) * size + len(items) < total}
    finally:
        conn.close()


def h_wrong_star(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        cur = conn.execute("UPDATE wrong SET starred=? WHERE user_id=? AND question_id=?",
                           (1 if body.get("starred") else 0, user["id"], qid))
        if cur.rowcount == 0:
            raise ApiError("该题不在错题本中", 404)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_wrong_note(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        cur = conn.execute("UPDATE wrong SET note=? WHERE user_id=? AND question_id=?",
                           (str(body.get("note") or "")[:500], user["id"], qid))
        if cur.rowcount == 0:
            raise ApiError("该题不在错题本中", 404)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_wrong_delete(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        conn.execute("DELETE FROM wrong WHERE user_id=? AND question_id=?", (user["id"], qid))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def _batch_delete_ids(body):
    ids = body.get("ids")
    if not isinstance(ids, list):
        raise ApiError("请选择要删除的题目")
    out = []
    for raw in ids:
        try:
            qid = int(raw)
        except (TypeError, ValueError):
            continue
        if qid > 0 and qid not in out:
            out.append(qid)
    if not out:
        raise ApiError("请选择要删除的题目")
    return out


def h_wrong_batch_delete(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        if body.get("all"):
            deleted = conn.execute("DELETE FROM wrong WHERE user_id=?", (user["id"],)).rowcount
        else:
            ids = _batch_delete_ids(body)
            deleted = conn.execute(
                "DELETE FROM wrong WHERE user_id=? AND question_id IN (%s)" % placeholders(len(ids)),
                [user["id"]] + ids).rowcount
        conn.commit()
        return {"ok": True, "deleted": deleted}
    finally:
        conn.close()


def h_favorites_batch_delete(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        if body.get("all"):
            deleted = conn.execute("DELETE FROM favorites WHERE user_id=?", (user["id"],)).rowcount
        else:
            ids = _batch_delete_ids(body)
            deleted = conn.execute(
                "DELETE FROM favorites WHERE user_id=? AND question_id IN (%s)" % placeholders(len(ids)),
                [user["id"]] + ids).rowcount
        conn.commit()
        return {"ok": True, "deleted": deleted}
    finally:
        conn.close()


def h_favorite_toggle(handler, m, body, query):
    user = require_user(handler)
    qid = int(m.group(1))
    conn = db.connect()
    try:
        exists = conn.execute("SELECT 1 FROM favorites WHERE user_id=? AND question_id=?",
                              (user["id"], qid)).fetchone()
        if exists:
            conn.execute("DELETE FROM favorites WHERE user_id=? AND question_id=?", (user["id"], qid))
            state = False
        else:
            q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if not q:
                raise ApiError("题目不存在", 404)
            bank = conn.execute("SELECT * FROM banks WHERE id=?", (q["bank_id"],)).fetchone()
            if not can_read_bank(user, bank):
                raise ApiError("题目所在题库不可访问", 403)
            conn.execute("INSERT INTO favorites(user_id,question_id,created_at) VALUES(?,?,?)",
                         (user["id"], qid, now()))
            state = True
        conn.commit()
        return {"favorite": state}
    finally:
        conn.close()


def h_favorites(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        scope, scope_params = bank_scope(user)
        rows = conn.execute(
            """SELECT q.*, w.wrong_count, w.starred, b.name AS bank_name, 1 AS favorite
               FROM favorites f JOIN questions q ON q.id=f.question_id
               JOIN banks b ON b.id=q.bank_id
               LEFT JOIN wrong w ON w.question_id=q.id AND w.user_id=?
               WHERE f.user_id=? AND """ + scope + """
               ORDER BY f.created_at DESC""",
            (user["id"], user["id"]) + tuple(scope_params)).fetchall()
        items = [question_row(r) for r in rows]
        for item, r in zip(items, rows):
            item["bank_name"] = r["bank_name"]
        return {"items": items, "total": len(items)}
    finally:
        conn.close()


# ------------------------------------------------------------------ 统计
def h_stats(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        uid = user["id"]
        latest = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM (
                   SELECT is_correct,
                          ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY id DESC) AS rn
                   FROM answers WHERE user_id=?
               ) WHERE rn=1""", (uid,)).fetchone()
        totals = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(is_correct),0) AS c FROM answers WHERE user_id=?",
                              (uid,)).fetchone()
        by_type = []
        for r in conn.execute(
                """WITH latest AS (
                       SELECT question_id, is_correct,
                              ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY id DESC) AS rn
                       FROM answers WHERE user_id=?
                   )
                   SELECT q.qtype, COUNT(*) AS n, COALESCE(SUM(l.is_correct),0) AS c
                   FROM latest l JOIN questions q ON q.id=l.question_id
                   WHERE l.rn=1 GROUP BY q.qtype""", (uid,)):
            by_type.append({"qtype": r["qtype"], "answered": r["n"], "correct": r["c"],
                            "accuracy": round(r["c"] / r["n"] * 100, 1) if r["n"] else 0})
        recent_rows = conn.execute("SELECT is_correct FROM answers WHERE user_id=? ORDER BY id DESC LIMIT 60",
                                   (uid,)).fetchall()
        recent = recent_rows[:30]
        prev = recent_rows[30:60]
        recent_correct = sum(1 for x in recent if x["is_correct"])
        prev_correct = sum(1 for x in prev if x["is_correct"])
        recent_accuracy = round(recent_correct / len(recent) * 100, 1) if recent else 0
        prev_accuracy = round(prev_correct / len(prev) * 100, 1) if prev else None
        delta = round(recent_accuracy - prev_accuracy, 1) if prev_accuracy is not None else None
        days = []
        today_date = datetime.date.today()
        daily_rows = conn.execute(
            """SELECT substr(created_at,1,10) AS d, COUNT(*) AS n,
                      COALESCE(SUM(is_correct),0) AS c
               FROM answers WHERE user_id=? GROUP BY substr(created_at,1,10)""", (uid,)).fetchall()
        daily = {r["d"]: (r["n"], r["c"]) for r in daily_rows}

        def range_stats(start_day, end_day):
            n = c = 0
            for offset in range((end_day - start_day).days + 1):
                d = (start_day + datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
                if d in daily:
                    n += daily[d][0]
                    c += daily[d][1]
            return n, c

        for i in range(6, -1, -1):
            d = (today_date - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
            n, c = daily.get(d, (0, 0))
            days.append({"date": d, "answered": n, "correct": c,
                         "accuracy": round(c / n * 100, 1) if n else 0})
        periods = []
        for key, label, span, compare in (
                ("today", "今天", 1, "较昨日"), ("5", "近 5 天", 5, "较前 5 天"),
                ("7", "近一周", 7, "较前一周"), ("15", "近 15 天", 15, "较前 15 天"),
                ("30", "近一个月", 30, "较前一月")):
            start_day = today_date - datetime.timedelta(days=span - 1)
            end_day = today_date
            n, c = range_stats(start_day, end_day)
            prev_end = start_day - datetime.timedelta(days=1)
            prev_start = prev_end - datetime.timedelta(days=span - 1)
            pn, pc = range_stats(prev_start, prev_end)
            accuracy_value = round(c / n * 100, 1) if n else 0
            prev_accuracy = round(pc / pn * 100, 1) if pn else None
            periods.append({
                "key": key, "label": label, "days": span, "compare": compare,
                "answered": n, "correct": c, "accuracy": accuracy_value,
                "prev_answered": pn, "prev_accuracy": prev_accuracy,
                "delta": round(accuracy_value - prev_accuracy, 1) if (n and prev_accuracy is not None) else None,
            })
        banks = []
        scope, scope_params = bank_scope(user)
        bank_rows = conn.execute(
            """WITH latest AS (
                   SELECT question_id, is_correct,
                          ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY id DESC) AS rn
                   FROM answers WHERE user_id=?
               )
               SELECT b.id, b.name,
                      COUNT(q.id) AS total,
                      COUNT(DISTINCT CASE WHEN l.question_id IS NOT NULL THEN q.id END) AS answered,
                      COALESCE(SUM(CASE WHEN l.is_correct=1 THEN 1 ELSE 0 END), 0) AS correct
               FROM banks b
               LEFT JOIN user_bank_order o ON o.bank_id=b.id AND o.user_id=?
               LEFT JOIN questions q ON q.bank_id=b.id
               LEFT JOIN latest l ON l.question_id=q.id AND l.rn=1
               WHERE """ + scope +
            " GROUP BY b.id ORDER BY COALESCE(o.sort_index, b.sort_index), b.id",
            [uid, uid] + scope_params).fetchall()
        for r in bank_rows:
            total = r["total"] or 0
            done = r["answered"] or 0
            right = r["correct"] or 0
            banks.append({"id": r["id"], "name": r["name"], "total": total, "answered": done,
                          "coverage": round(done / total * 100, 1) if total else 0, "correct": right})
        wrong_stats = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(SUM(w.starred),0) AS s FROM wrong w
               JOIN questions q ON q.id=w.question_id JOIN banks b ON b.id=q.bank_id
               WHERE w.user_id=? AND """ + scope,
            [uid] + scope_params).fetchone()
        exams = conn.execute(
            """SELECT COUNT(*) AS n, COALESCE(AVG(score),0) AS avg, COALESCE(MAX(score),0) AS best
               FROM sessions WHERE user_id=? AND mode='exam' AND status='finished'""", (uid,)).fetchone()
        formal = conn.execute(
            """SELECT COUNT(*) AS n FROM exam_attempts WHERE user_id=? AND status='submitted'""", (uid,)).fetchone()
        return {
            "answered": latest["n"], "correct": latest["c"],
            "accuracy": round(latest["c"] / latest["n"] * 100, 1) if latest["n"] else 0,
            "attempts": totals["n"],
            "cumulative_accuracy": round(totals["c"] / totals["n"] * 100, 1) if totals["n"] else 0,
            "recent": {"answered": len(recent), "correct": recent_correct, "accuracy": recent_accuracy,
                       "prev_answered": len(prev), "prev_accuracy": prev_accuracy, "delta": delta},
            "today": days[-1]["answered"] if days else 0,
            "today_correct": days[-1]["correct"] if days else 0,
            "today_accuracy": days[-1]["accuracy"] if days else 0,
            "periods": periods,
            "by_type": by_type, "days": days, "banks": banks,
            "wrong": wrong_stats["n"], "starred": wrong_stats["s"],
            "exams": {"count": exams["n"], "avg": round(exams["avg"], 1), "best": exams["best"]},
            "formal_exams": formal["n"],
        }
    finally:
        conn.close()


def h_settings_get(handler, m, body, query):
    user = require_user(handler)
    return {"settings": db.get_settings(user["id"])}


def h_settings_set(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        db.set_settings(user["id"], body.get("settings") or body, conn)
        conn.commit()
        return {"settings": db.get_settings(user["id"], conn)}
    finally:
        conn.close()


def h_notifications(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute(
            """SELECT id,type,link_kind,title,body,related_id,is_read,created_at
               FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100""",
            (user["id"],))]
        unread = conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
            (user["id"],)).fetchone()[0]
        return {"items": rows, "unread": unread}
    finally:
        conn.close()


def h_notification_read(handler, m, body, query):
    user = require_user(handler)
    nid = int(m.group(1))
    conn = db.connect()
    try:
        conn.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?",
                     (nid, user["id"]))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_notifications_read_all(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        conn.execute("UPDATE notifications SET is_read=1 WHERE user_id=? AND is_read=0",
                     (user["id"],))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def h_export(handler, m, body, query):
    user = require_user(handler)
    bank_id = query.get("bank_id")
    fmt = (query.get("fmt") or "csv").lower()
    conn = db.connect()
    try:
        if not bank_id:
            raise ApiError("请指定题库")
        bank = conn.execute("SELECT * FROM banks WHERE id=?", (to_int(bank_id, 0),)).fetchone()
        if not bank or not can_read_bank(user, bank):
            raise ApiError("题库不存在或无权导出", 404)
        rows = conn.execute(
            "SELECT * FROM questions WHERE bank_id=? ORDER BY sort_index, id", (bank["id"],)).fetchall()
        if fmt == "json":
            data = {"bank": bank["name"], "questions": []}
            for r in rows:
                item = db.row_to_question(r, True)
                item["bank"] = bank["name"]
                data["questions"].append(item)
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            return handler.send_file(payload, "%s.json" % bank["name"], "application/json; charset=utf-8")
        import csv as _csv
        out = [["题型", "题干", "选项A", "选项B", "选项C", "选项D", "选项E", "选项F", "答案", "解析", "章节", "难度", "标签"]]
        type_map = {"single": "单选题", "multi": "多选题", "judge": "判断题"}
        for r in rows:
            opts = json.loads(r["options"] or "[]")
            texts = {o["key"]: o["text"] for o in opts}
            ans = r["answer"]
            if r["qtype"] == "judge":
                ans = "正确" if ans == "A" else "错误"
            out.append([type_map.get(r["qtype"], r["qtype"]), r["stem"]] +
                       [texts.get(k, "") for k in "ABCDEF"] +
                       [ans, r["analysis"], r["chapter"], str(r["difficulty"]), r["tag"]])
        buf = io.StringIO()
        w = csvmod.writer(buf)
        w.writerows(out)
        payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return handler.send_file(payload, "%s.csv" % bank["name"], "text/csv; charset=utf-8")
    finally:
        conn.close()


def h_backup(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        data = {"version": "1.3.4", "exported_at": now(), "user": user,
                "banks": [], "questions": [], "wrong": [], "favorites": []}
        scope, params = bank_scope(user)
        bank_ids = [r["id"] for r in conn.execute("SELECT b.id FROM banks b WHERE " + scope, params)]
        data["banks"] = [dict(r) for r in conn.execute(
            "SELECT * FROM banks WHERE id IN (%s)" % placeholders(len(bank_ids)), bank_ids)] if bank_ids else []
        data["questions"] = [dict(r) for r in conn.execute(
            "SELECT * FROM questions WHERE bank_id IN (%s) ORDER BY id" % placeholders(len(bank_ids)),
            bank_ids)] if bank_ids else []
        data["wrong"] = [dict(r) for r in conn.execute("SELECT * FROM wrong WHERE user_id=?", (user["id"],))]
        data["favorites"] = [dict(r) for r in conn.execute(
            "SELECT * FROM favorites WHERE user_id=?", (user["id"],))]
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return handler.send_file(payload, "shuati-backup-%s.json" % datetime.datetime.now().strftime("%Y%m%d"),
                                 "application/json; charset=utf-8")
    finally:
        conn.close()


# ------------------------------------------------------------------ 正式考试
QORDER = ("single", "multi", "judge")


def _json_dict(value):
    try:
        return json.loads(value or "{}")
    except Exception:
        return {}


def _exam_view(row):
    data = dict(row)
    try:
        bank_ids = json.loads(row["bank_ids"] or "[]")
    except Exception:
        bank_ids = []
    data["bank_ids"] = bank_ids if isinstance(bank_ids, list) else []
    data["counts"] = _json_dict(row["counts"])
    data["points"] = _json_dict(row["points"])
    return data


def _exam_window(exam):
    now_dt = datetime.datetime.now()
    open_at = parse_ts(exam["open_at"])
    close_at = parse_ts(exam["close_at"])
    if now_dt < open_at:
        return "upcoming"
    if now_dt > close_at:
        return "closed"
    return "open"


def _validate_exam_config(data):
    def int_field(obj, key, default=0):
        value = (obj or {}).get(key, default)
        try:
            return int(value if value not in (None, "") else default)
        except (TypeError, ValueError):
            raise ApiError("题量或分值必须是非负整数")

    counts = {k: int_field(data.get("counts"), k) for k in QORDER}
    points = {k: int_field(data.get("points"), k) for k in QORDER}
    if any(counts[k] < 0 for k in QORDER):
        raise ApiError("每种题型的数量必须是非负整数")
    total = sum(counts.values())
    if total <= 0 or total > 300:
        raise ApiError("单选、多选、判断题数量合计必须在 1-300 题之间")
    if any(points[k] <= 0 for k in QORDER):
        raise ApiError("每种题型的分值必须为正整数")
    if points["multi"] <= points["single"] or points["multi"] <= points["judge"]:
        raise ApiError("多选题每题分值必须高于单选题和判断题")
    total_score = sum(counts[k] * points[k] for k in QORDER)
    pass_score = int_field(data, "pass_score", 80)
    if pass_score < 1 or pass_score > total_score:
        raise ApiError("及格分必须在 1-%d 之间" % total_score)
    duration = int_field(data, "duration_sec")
    if duration < 60 or duration > 24 * 3600:
        raise ApiError("考试时长必须在 1 分钟到 24 小时之间")
    open_at = parse_ts_strict(data.get("open_at"))
    close_at = parse_ts_strict(data.get("close_at"))
    if not open_at or not close_at:
        raise ApiError("考试开放或结束时间格式不正确")
    if close_at <= open_at:
        raise ApiError("结束时间必须晚于开始时间")
    try:
        bank_ids = [int(x) for x in as_list(data.get("bank_ids"))]
    except (TypeError, ValueError):
        raise ApiError("题库参数不正确")
    if not bank_ids:
        raise ApiError("请选择公共题库")
    return total, counts, points, pass_score, duration, open_at, close_at, bank_ids


def _select_exam_questions(conn, bank_ids, counts, points):
    where = "q.bank_id IN (%s)" % placeholders(len(bank_ids))
    avail = {}
    for r in conn.execute("SELECT qtype,COUNT(*) AS n FROM questions q WHERE " + where + " GROUP BY qtype", bank_ids):
        avail[r["qtype"]] = r["n"]
    for t in QORDER:
        if counts[t] > avail.get(t, 0):
            raise ApiError("%s数量不足：需要 %d 道，题库只有 %d 道" % (
                db.ROLE_LABELS.get(t, t), counts[t], avail.get(t, 0)))
    items = []
    for t in QORDER:
        if not counts[t]:
            continue
        rows = conn.execute(
            "SELECT * FROM questions q WHERE " + where + " AND q.qtype=? ORDER BY RANDOM() LIMIT ?",
            bank_ids + [t, counts[t]]).fetchall()
        for r in rows:
            items.append({
                "id": r["id"], "qtype": r["qtype"], "stem": r["stem"],
                "options": json.loads(r["options"] or "[]"), "answer": r["answer"],
                "analysis": r["analysis"], "chapter": r["chapter"],
                "points": points[t],
            })
    if len(items) != sum(counts.values()):
        raise ApiError("题库题目不足，无法完成组卷")
    return items


def _paper_id_set(items):
    return frozenset(str(q.get("id")) for q in (items or []) if isinstance(q, dict))


def _paper_ids_from_row(paper):
    try:
        return _paper_id_set(json.loads(paper["payload"] or "[]"))
    except Exception:
        return frozenset()


def _pick_paper_items(conn, exam, avoid_ids=None, tries=8):
    data = _exam_view(exam)
    total, counts, points, _, _, _, _, bank_ids = _validate_exam_config(data)
    items = []
    for _ in range(max(1, tries)):
        items = _select_exam_questions(conn, bank_ids, counts, points)
        if avoid_ids is None or _paper_id_set(items) != avoid_ids:
            return items
    return items


def _shuffle_paper_options(items, enabled):
    """正式试卷生成时固定打乱选项顺序，保证同一份试卷作答与成绩解析顺序一致。"""
    if not enabled:
        return items
    for q in items:
        if q.get("qtype") != "judge" and len(q.get("options") or []) > 1:
            random.shuffle(q["options"])
    return items


def _append_exam_paper(conn, exam, avoid_ids=None):
    max_seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0) AS n FROM exam_papers WHERE exam_id=?", (exam["id"],)
    ).fetchone()["n"]
    items = _pick_paper_items(conn, exam, avoid_ids)
    _shuffle_paper_options(items, bool(exam["shuffle_options"]))
    seq = int(max_seq) + 1
    code = "%s-%03d" % (exam["id"], seq)
    cur = conn.execute(
        "INSERT INTO exam_papers(exam_id,seq,paper_code,payload,created_at) VALUES(?,?,?,?,?)",
        (exam["id"], seq, code, json.dumps(items, ensure_ascii=False), now()))
    return conn.execute("SELECT * FROM exam_papers WHERE id=?", (cur.lastrowid,)).fetchone()


def _generate_exam_papers(conn, exam_id):
    exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
    if not exam:
        raise ApiError("考试不存在", 404)
    data = _exam_view(exam)
    total, counts, points, _, _, _, _, bank_ids = _validate_exam_config(data)
    conn.execute("DELETE FROM exam_papers WHERE exam_id=?", (exam_id,))
    same = exam["mode"] == "same"
    # 正考、补考必须使用两套不同的试卷，因此至少生成两套。
    n = 2 if same else max(2, min(500, int(exam["pool_size"] or 120)))
    prev_ids = None
    for seq in range(1, n + 1):
        items = _select_exam_questions(conn, bank_ids, counts, points)
        if same and seq == 2 and prev_ids is not None:
            for _ in range(8):
                if _paper_id_set(items) != prev_ids:
                    break
                items = _select_exam_questions(conn, bank_ids, counts, points)
        _shuffle_paper_options(items, bool(exam["shuffle_options"]))
        code = "%s-%03d" % (exam_id, seq)
        conn.execute(
            "INSERT INTO exam_papers(exam_id,seq,paper_code,payload,created_at) VALUES(?,?,?,?,?)",
            (exam_id, seq, code, json.dumps(items, ensure_ascii=False), now()))
        if same:
            prev_ids = _paper_id_set(items)
    return n


def _paper_public(payload):
    return [{k: v for k, v in item.items() if k not in ("answer", "analysis")} for item in payload]


def h_formal_exams(handler, m, body, query):
    user = require_user(handler)
    conn = db.connect()
    try:
        # 本人已到交卷时间还在“答题中”的答卷，读取列表时顺带自动交卷
        try:
            _settle_expired_attempts(conn, user_id=user["id"])
        except Exception:
            pass
        rows = conn.execute(
            """SELECT id,title,description,mode,total,counts,points,pass_score,duration_sec,
                      open_at,close_at,status,pool_size,final_rule,created_at
               FROM exams WHERE status IN ('published','closed') ORDER BY id DESC LIMIT 100""").fetchall()
        items = []
        for r in rows:
            item = _exam_view(r)
            item["window"] = _exam_window(r)
            attempts = [dict(a) for a in conn.execute(
                """SELECT id,round_type,attempt_no,status,score,correct_count,total_count,
                          started_at,deadline_at,submitted_at,duration_sec
                   FROM exam_attempts WHERE exam_id=? AND user_id=? ORDER BY attempt_no""",
                (r["id"], user["id"]))]
            # 已结束且本人从未参加的考试不再挂在用户列表里（避免测试考试长期占位）
            if not attempts and (r["status"] == "closed" or item["window"] == "closed"):
                continue
            item["attempts"] = attempts
            item["normal"] = next((a for a in attempts if a["round_type"] == "normal"), None)
            item["makeup"] = next((a for a in attempts if a["round_type"] == "makeup"), None)
            item["can_start"] = bool(
                r["status"] == "published" and item["window"] == "open" and
                not (item["normal"] and item["makeup"]) and
                not any(a["status"] == "ongoing" for a in attempts))
            items.append(item)
        return {"items": items, "now": now()}
    finally:
        conn.close()


def _attempt_payload(attempt, exam):
    paper = None
    try:
        paper = json.loads(attempt["paper_payload"] or "[]")
    except Exception:
        pass
    return paper or []


def _attempt_view(conn, attempt, include_answers=False):
    exam = conn.execute("SELECT * FROM exams WHERE id=?", (attempt["exam_id"],)).fetchone()
    paper = conn.execute("SELECT * FROM exam_papers WHERE id=?", (attempt["paper_id"],)).fetchone()
    payload = json.loads(paper["payload"] or "[]") if paper else []
    # 用户交卷后即可查看本次答题明细；考试尚未交卷时不提前泄露答案。
    released = attempt["status"] == "submitted"
    data = {
        "attempt_id": attempt["id"], "exam_id": exam["id"], "title": exam["title"],
        "mode": exam["mode"], "round_type": attempt["round_type"], "attempt_no": attempt["attempt_no"],
        "status": attempt["status"], "score": attempt["score"], "correct_count": attempt["correct_count"],
        "total_count": attempt["total_count"], "started_at": attempt["started_at"],
        "deadline_at": attempt["deadline_at"], "submitted_at": attempt["submitted_at"],
        "duration_sec": attempt["duration_sec"], "pass_score": exam["pass_score"],
        "pass": (attempt["score"] or 0) >= exam["pass_score"] if attempt["score"] is not None else None,
        "questions": _paper_public(payload) if attempt["status"] == "ongoing" else [],
        "answers": _json_dict(attempt["answers_json"]),
        "released": released,
        "exam_window": _exam_window(exam),
    }
    if include_answers and released:
        for q in payload:
            q["answer"] = canon_answer(q.get("answer"))
        data["detail"] = payload
        data["questions"] = payload
    return data


def h_formal_start(handler, m, body, query):
    user = require_user(handler)
    exam_id = to_int(body.get("exam_id"), 0)

    def tx(conn):
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            raise ApiError("考试不存在", 404)
        _settle_expired_attempts(conn, exam_id=exam_id, user_id=user["id"], commit=False)
        ongoing = conn.execute(
            """SELECT * FROM exam_attempts WHERE exam_id=? AND user_id=? AND status='ongoing'
               ORDER BY id DESC LIMIT 1""", (exam_id, user["id"])).fetchone()
        if ongoing:
            data = _attempt_view(conn, ongoing, False)
            left = int((parse_ts(ongoing["deadline_at"]) - datetime.datetime.now()).total_seconds())
            data["remaining_sec"] = max(0, left)
            return data
        if exam["status"] != "published":
            raise ApiError("该考试未开放", 403)
        if _exam_window(exam) != "open":
            raise ApiError("不在考试开放时间", 403)
        normal = conn.execute("SELECT * FROM exam_attempts WHERE exam_id=? AND user_id=? AND round_type='normal'",
                              (exam_id, user["id"])).fetchone()
        makeup = conn.execute("SELECT * FROM exam_attempts WHERE exam_id=? AND user_id=? AND round_type='makeup'",
                              (exam_id, user["id"])).fetchone()
        if normal and makeup:
            raise ApiError("正考和补考机会都已使用", 403)
        round_type = "makeup" if normal else "normal"
        attempt_no = 2 if round_type == "makeup" else 1
        papers = conn.execute(
            "SELECT * FROM exam_papers WHERE exam_id=? ORDER BY assigned_count ASC, RANDOM()",
            (exam_id,)).fetchall()
        paper = None
        if exam["mode"] == "same":
            # 同卷模式：正考统一第一套，补考统一最后一套；旧考试只有一套时补生成一套。
            if round_type == "makeup":
                normal_paper = next((p for p in papers if p["id"] == normal["paper_id"]), None)
                normal_ids = _paper_ids_from_row(normal_paper) if normal_paper else frozenset()
                ordered = sorted(papers, key=lambda p: p["seq"], reverse=True)
                paper = next((p for p in ordered if _paper_ids_from_row(p) != normal_ids), None)
                if not paper:
                    if len(papers) < 2:
                        paper = _append_exam_paper(conn, exam, normal_ids)
                    else:
                        paper = ordered[0] if ordered else None
            else:
                paper = sorted(papers, key=lambda p: p["seq"])[0] if papers else None
        elif round_type == "makeup" and normal:
            normal_paper = next((p for p in papers if p["id"] == normal["paper_id"]), None)
            normal_ids = _paper_ids_from_row(normal_paper) if normal_paper else frozenset()
            others = [p for p in papers if p["id"] != normal["paper_id"]]
            paper = next((p for p in others if _paper_ids_from_row(p) != normal_ids), None)
            if not paper:
                if others:
                    paper = others[0]
                else:
                    paper = _append_exam_paper(conn, exam, normal_ids)
        else:
            paper = papers[0] if papers else None
        if not paper:
            paper = _append_exam_paper(conn, exam)
        conn.execute("UPDATE exam_papers SET assigned_count=assigned_count+1 WHERE id=?", (paper["id"],))
        started = datetime.datetime.now()
        deadline = started + datetime.timedelta(seconds=int(exam["duration_sec"]))
        cur = conn.execute(
            """INSERT INTO exam_attempts(exam_id,user_id,paper_id,round_type,attempt_no,status,
                   started_at,deadline_at,answers_json) VALUES(?,?,?,?,?,'ongoing',?,?,'{}')""",
            (exam_id, user["id"], paper["id"], round_type, attempt_no,
             fmt_ts(started), fmt_ts(deadline)))
        attempt = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (cur.lastrowid,)).fetchone()
        data = _attempt_view(conn, attempt, False)
        data["remaining_sec"] = int((deadline - datetime.datetime.now()).total_seconds())
        return data

    return WRITE_QUEUE.run(tx, 30)


def h_formal_save(handler, m, body, query):
    user = require_user(handler)
    attempt_id = to_int(body.get("attempt_id"), 0)
    answers = body.get("answers") or {}
    if not isinstance(answers, dict):
        raise ApiError("答案格式不正确")
    if len(answers) > 350:
        raise ApiError("答案数量超过试卷题量")

    def tx(conn):
        attempt = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,)).fetchone()
        if not attempt or attempt["user_id"] != user["id"]:
            raise ApiError("考试记录不存在", 404)
        if attempt["status"] != "ongoing":
            raise ApiError("该考试已交卷", 409)
        if datetime.datetime.now() > parse_ts(attempt["deadline_at"]):
            raise ApiError("考试时间已到", 403)
        paper = conn.execute("SELECT payload FROM exam_papers WHERE id=?", (attempt["paper_id"],)).fetchone()
        try:
            allowed = {str(x.get("id")) for x in json.loads(paper["payload"] or "[]")}
        except Exception:
            allowed = set()
        clean = {}
        for k, v in answers.items():
            key = str(k)
            if key in allowed:
                clean[key] = str(v or "")[:20].upper().replace(" ", "")
        conn.execute("UPDATE exam_attempts SET answers_json=? WHERE id=?",
                     (json.dumps(clean, ensure_ascii=False), attempt_id))
        return {"ok": True}
    return WRITE_QUEUE.run(tx, 20)


def _add_attempt_wrong(conn, attempt, exam):
    rows = conn.execute(
        """SELECT question_id,user_answer FROM exam_attempt_answers
           WHERE attempt_id=? AND is_correct=0""", (attempt["id"],)).fetchall()
    for r in rows:
        try:
            conn.execute(
                """INSERT INTO wrong(user_id,question_id,wrong_count,streak,last_answer,first_at,last_at,starred)
                   VALUES(?,?,1,0,?,?,?,0)
                   ON CONFLICT(user_id,question_id) DO UPDATE SET
                     wrong_count=wrong_count+1, streak=0, last_answer=excluded.last_answer, last_at=excluded.last_at""",
                (attempt["user_id"], r["question_id"], r["user_answer"] or "", now(), now()))
        except Exception:
            pass
    conn.execute("UPDATE exam_attempts SET wrong_added=1 WHERE id=?", (attempt["id"],))


def _grade_attempt(conn, attempt, exam, ans):
    """按给定答案判分并落库为已交卷，返回更新后的答卷。"""
    paper = conn.execute("SELECT * FROM exam_papers WHERE id=?", (attempt["paper_id"],)).fetchone()
    payload = json.loads(paper["payload"] or "[]") if paper else []
    allowed = {str(q["id"]) for q in payload}
    clean = {str(k): str(v or "")[:20].upper().replace(" ", "")
             for k, v in (ans or {}).items() if str(k) in allowed}
    score = 0
    correct = 0
    for idx, q in enumerate(payload):
        ua = str(clean.get(str(q["id"]), "") or "").upper().replace(" ", "")
        ok = canon_answer(ua) == canon_answer(str(q["answer"]))
        got = int(q.get("points") or 0) if ok else 0
        score += got
        correct += 1 if ok else 0
        conn.execute(
            """INSERT OR REPLACE INTO exam_attempt_answers(attempt_id,question_id,qtype,user_answer,
                   is_correct,points,got_points,sort_index) VALUES(?,?,?,?,?,?,?,?)""",
            (attempt["id"], q["id"], q["qtype"], ua, 1 if ok else 0,
             int(q.get("points") or 0), got, idx))
    started = parse_ts(attempt["started_at"])
    submitted = datetime.datetime.now()
    deadline = parse_ts(attempt["deadline_at"])
    duration = int((submitted - started).total_seconds())
    if submitted > deadline:
        duration = max(0, int((deadline - started).total_seconds()))
    conn.execute(
        """UPDATE exam_attempts SET status='submitted',score=?,correct_count=?,total_count=?,
               submitted_at=?,duration_sec=?,answers_json=? WHERE id=?""",
        (float(score), correct, len(payload), fmt_ts(submitted), duration,
         json.dumps({str(k): str(v) for k, v in clean.items()}, ensure_ascii=False), attempt["id"]))
    row = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (attempt["id"],)).fetchone()
    _add_attempt_wrong(conn, row, exam)
    return row


def _settle_expired_attempts(conn, exam_id=None, user_id=None, commit=True):
    """把已到交卷时间（或考试已结束/窗口已关闭）却仍挂在“答题中”的答卷按已保存答案自动交卷。"""
    sql = "SELECT * FROM exam_attempts WHERE status='ongoing'"
    args = []
    if exam_id is not None:
        sql += " AND exam_id=?"
        args.append(exam_id)
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    rows = conn.execute(sql, args).fetchall()
    if not rows:
        return 0
    exams = {}
    done = 0
    current = datetime.datetime.now()
    for a in rows:
        if a["exam_id"] not in exams:
            exams[a["exam_id"]] = conn.execute(
                "SELECT * FROM exams WHERE id=?", (a["exam_id"],)).fetchone()
        exam = exams[a["exam_id"]]
        if not exam:
            continue
        expired = exam["status"] == "closed" or _exam_window(exam) == "closed"
        if not expired:
            try:
                expired = current > parse_ts(a["deadline_at"])
            except Exception:
                expired = False
        if not expired:
            continue
        paper = conn.execute("SELECT payload FROM exam_papers WHERE id=?", (a["paper_id"],)).fetchone()
        payload = json.loads(paper["payload"] or "[]") if paper else []
        allowed = {str(q["id"]) for q in payload}
        saved = {str(k): v for k, v in _json_dict(a["answers_json"]).items() if str(k) in allowed}
        _grade_attempt(conn, a, exam, saved)
        done += 1
    if done and commit:
        conn.commit()
    return done


def h_formal_submit(handler, m, body, query):
    user = require_user(handler)
    attempt_id = to_int(body.get("attempt_id"), 0)
    raw_answers = body.get("answers") or {}
    if isinstance(raw_answers, list):
        if len(raw_answers) > 350:
            raise ApiError("答案数量超过试卷题量")
        ans_map = {str(a.get("question_id")): a.get("answer", "")
                   for a in raw_answers if isinstance(a, dict)}
    elif isinstance(raw_answers, dict):
        ans_map = dict(raw_answers)
    else:
        ans_map = {}

    def tx(conn):
        attempt = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,)).fetchone()
        if not attempt or attempt["user_id"] != user["id"]:
            raise ApiError("考试记录不存在", 404)
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (attempt["exam_id"],)).fetchone()
        if attempt["status"] == "submitted":
            return _attempt_view(conn, attempt, True)
        if attempt["status"] != "ongoing":
            raise ApiError("该考试不能交卷", 409)
        deadline = parse_ts(attempt["deadline_at"])
        late = datetime.datetime.now() > deadline + datetime.timedelta(seconds=60)
        paper = conn.execute("SELECT * FROM exam_papers WHERE id=?", (attempt["paper_id"],)).fetchone()
        payload = json.loads(paper["payload"] or "[]") if paper else []
        allowed = {str(q["id"]) for q in payload}
        saved = {str(k): v for k, v in _json_dict(attempt["answers_json"]).items()
                 if str(k) in allowed}
        if late:
            # 超过截止时间后不再信任请求体，只按截止前已保存的答案判卷，
            # 避免用户在自动交卷失败后补交正确答案。
            ans = saved
        else:
            ans = dict(saved)
            ans.update({str(k): v for k, v in ans_map.items() if str(k) in allowed})
        attempt = _grade_attempt(conn, attempt, exam, ans)
        return _attempt_view(conn, attempt, True)
    return WRITE_QUEUE.run(tx, 30)


def h_formal_result(handler, m, body, query):
    user = require_user(handler)
    attempt_id = int(m.group(1))
    conn = db.connect()
    try:
        attempt = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,)).fetchone()
        if not attempt or attempt["user_id"] != user["id"]:
            raise ApiError("考试记录不存在", 404)
        if attempt["status"] == "ongoing":
            # 打开成绩页时若已到点，先按已保存答案自动交卷再展示
            _settle_expired_attempts(conn, exam_id=attempt["exam_id"], user_id=user["id"])
            attempt = conn.execute("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,)).fetchone()
        return _attempt_view(conn, attempt, True)
    finally:
        conn.close()


def h_admin_exams(handler, m, body, query):
    require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    conn = db.connect()
    try:
        # 先结算已到点/已结束的“答题中”答卷，避免统计口径长期挂着僵尸数据
        try:
            _settle_expired_attempts(conn)
        except Exception:
            pass
        rows = conn.execute(
            """SELECT e.*,
                      (SELECT COUNT(DISTINCT a.user_id) FROM exam_attempts a
                       JOIN users u ON u.id=a.user_id WHERE a.exam_id=e.id
                       AND u.role NOT IN ('super_admin','bank_admin','exam_admin')) AS attempt_count,
                      (SELECT COUNT(DISTINCT a.user_id) FROM exam_attempts a
                       JOIN users u ON u.id=a.user_id WHERE a.exam_id=e.id AND a.status='submitted'
                       AND u.role NOT IN ('super_admin','bank_admin','exam_admin')) AS submitted_count,
                      (SELECT COUNT(DISTINCT a.user_id) FROM exam_attempts a
                       JOIN users u ON u.id=a.user_id WHERE a.exam_id=e.id AND a.status='ongoing'
                       AND u.role NOT IN ('super_admin','bank_admin','exam_admin')) AS ongoing_count
               FROM exams e ORDER BY e.id DESC LIMIT 100""").fetchall()
        items = []
        for r in rows:
            item = _exam_view(r)
            item["window"] = _exam_window(r)
            items.append(item)
        return {"items": items}
    finally:
        conn.close()


def h_admin_exam_create(handler, m, body, query):
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    title = clean_text(body.get("title"), 60)
    if not title:
        raise ApiError("考试名称不能为空且不超过 60 字")
    description = clean_text(body.get("description"), 500)
    data = dict(body)
    data["open_at"] = body.get("open_at") or now()
    data["close_at"] = body.get("close_at") or "2099-12-31 23:59:59"
    total, counts, points, pass_score, duration, open_at, close_at, bank_ids = _validate_exam_config(data)
    conn = db.connect()
    try:
        for bid in bank_ids:
            bank = conn.execute("SELECT * FROM banks WHERE id=? AND status='active' AND is_public=1",
                                (bid,)).fetchone()
            if not bank:
                raise ApiError("只能选择公共题库，题库 %s 不可用" % bid)
        mode = "same" if str(body.get("mode")) == "same" else "random"
        pool_size = to_int(body.get("pool_size"), 120, 1, 500)
        if mode == "same":
            pool_size = 1
        final_rule = "makeup" if str(body.get("final_rule")) == "makeup" else "best"
        cur = conn.execute(
            """INSERT INTO exams(title,description,mode,bank_ids,total,counts,points,pass_score,duration_sec,
                   open_at,close_at,status,pool_size,final_rule,shuffle_options,created_by,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,'draft',?,?,?,?,?,?)""",
            (title, description, mode, json.dumps(bank_ids),
             total, json.dumps(counts), json.dumps(points), pass_score, duration,
             fmt_ts(open_at), fmt_ts(close_at), pool_size, final_rule,
             1 if body.get("shuffle_options") else 0, actor["id"], now(), now()))
        exam_id = cur.lastrowid
        papers = _generate_exam_papers(conn, exam_id)
        conn.execute("UPDATE exams SET status='published',updated_at=? WHERE id=?", (now(), exam_id))
        total_score = sum(counts[k] * points[k] for k in QORDER)
        for student in conn.execute(
                "SELECT id FROM users WHERE status='active' AND role=?", (db.ROLE_USER,)).fetchall():
            notify_user(conn, student["id"], "exam_published", "新的正式考试",
                        "管理员发布了正式考试「%s」：共 %s 题，总分 %s 分，时长 %s 分钟。开放时间 %s 至 %s。点击本通知可直接进入正式考试。" %
                        (title, total, total_score, duration // 60,
                         fmt_ts(open_at)[:16], fmt_ts(close_at)[:16]), exam_id, "exam")
        conn.commit()
        audit(handler, "create_exam", "id=%s title=%s papers=%s" % (exam_id, title, papers))
        return {"id": exam_id, "papers": papers, "status": "published"}
    finally:
        conn.close()


def h_admin_exam_close(handler, m, body, query):
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    exam_id = int(m.group(1))
    conn = db.connect()
    try:
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            raise ApiError("考试不存在", 404)
        conn.execute("UPDATE exams SET status='closed',updated_at=? WHERE id=?", (now(), exam_id))
        # 结束考试即刻把还在答题的人按已保存答案自动交卷，答题中人数立即归零
        settled = _settle_expired_attempts(conn, exam_id=exam_id)
        for attempt in conn.execute(
                "SELECT * FROM exam_attempts WHERE exam_id=? AND status='submitted' AND wrong_added=0",
                (exam_id,)).fetchall():
            _add_attempt_wrong(conn, attempt, exam)
        conn.commit()
        audit(handler, "close_exam", "id=%s auto_submitted=%s" % (exam_id, settled))
        return {"ok": True, "auto_submitted": settled}
    finally:
        conn.close()


def h_admin_exam_delete(handler, m, body, query):
    """删除正式考试：已到期限或已停用的考试可直接删除，不再受“有人答题中”限制。"""
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    exam_id = int(m.group(1))
    conn = db.connect()
    try:
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            raise ApiError("考试不存在", 404)
        if exam["status"] != "closed" and exam["status"] != "draft" and _exam_window(exam) != "closed":
            raise ApiError("考试还在进行中，请先在列表点“结束考试”，或等考试到期后再删除", 409)
        stat = conn.execute(
            """SELECT COUNT(*) AS n,
                      COALESCE(SUM(CASE WHEN status='ongoing' THEN 1 ELSE 0 END),0) AS ongoing,
                      COALESCE(SUM(CASE WHEN status='submitted' THEN 1 ELSE 0 END),0) AS submitted
               FROM exam_attempts WHERE exam_id=?""", (exam_id,)).fetchone()
        attempt_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM exam_attempts WHERE exam_id=?", (exam_id,)).fetchall()]
        if attempt_ids:
            conn.execute(
                "DELETE FROM exam_attempt_answers WHERE attempt_id IN (%s)" % placeholders(len(attempt_ids)),
                attempt_ids)
        conn.execute("DELETE FROM exam_attempts WHERE exam_id=?", (exam_id,))
        conn.execute("DELETE FROM exam_papers WHERE exam_id=?", (exam_id,))
        conn.execute("DELETE FROM exams WHERE id=?", (exam_id,))
        # 这场考试的站内通知一起清掉，避免用户点通知进入已删除的考试
        conn.execute("DELETE FROM notifications WHERE link_kind='exam' AND related_id=?", (exam_id,))
        conn.commit()
        audit(handler, "delete_exam", "id=%s title=%s attempts=%s ongoing=%s" % (
            exam_id, exam["title"], stat["n"], stat["ongoing"]))
        return {"ok": True, "title": exam["title"], "attempts": stat["n"],
                "ongoing": stat["ongoing"], "submitted": stat["submitted"]}
    finally:
        conn.close()


def _final_score(normal, makeup, rule):
    if rule == "makeup" and makeup and makeup["score"] is not None:
        return makeup["score"]
    scores = [a["score"] for a in (normal, makeup) if a and a["score"] is not None]
    return max(scores) if scores else None


def _attempt_status_text(attempt):
    if not attempt:
        return "未参加"
    status = attempt["status"] or ""
    return {"ongoing": "答题中", "submitted": "已交卷"}.get(status, status or "未参加")


def h_admin_exam_results(handler, m, body, query):
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    exam_id = int(m.group(1))
    include_admins = str(query.get("include_admins") or "").lower() in ("1", "true", "yes")
    conn = db.connect()
    try:
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            raise ApiError("考试不存在", 404)
        _settle_expired_attempts(conn, exam_id=exam_id)
        role_sql = "" if include_admins else (
            " AND u.role NOT IN ('super_admin','bank_admin','exam_admin')")
        attempts_by_user = {}
        for a in conn.execute("SELECT * FROM exam_attempts WHERE exam_id=?", (exam_id,)).fetchall():
            attempts_by_user.setdefault(a["user_id"], {})[a["round_type"]] = dict(a)
        rows = []
        for u in conn.execute(
                """SELECT u.id,u.police_no,u.name,d.name AS department FROM users u
                   LEFT JOIN departments d ON d.id=u.department_id
                   WHERE u.status='active'""" + role_sql + " ORDER BY u.id"):
            attempts = attempts_by_user.get(u["id"], {})
            normal = attempts.get("normal")
            makeup = attempts.get("makeup")
            final = _final_score(normal, makeup, exam["final_rule"])
            normal_status = _attempt_status_text(normal)
            makeup_status = _attempt_status_text(makeup)
            rows.append({
                "user_id": u["id"], "police_no": u["police_no"], "name": u["name"],
                "department": u["department"] or "",
                "normal_status": normal["status"] if normal else "未参加",
                "normal_status_text": normal_status,
                "normal_score": normal["score"] if normal else None,
                "makeup_status": makeup["status"] if makeup else "未参加",
                "makeup_status_text": makeup_status,
                "makeup_score": makeup["score"] if makeup else None,
                "final_score": final,
                "passed": bool(final is not None and final >= exam["pass_score"]),
                "normal_duration": normal["duration_sec"] if normal else None,
                "makeup_duration": makeup["duration_sec"] if makeup else None,
            })
        return {"exam": _exam_view(exam), "items": rows, "count": len(rows),
                "attended": sum(1 for r in rows if r["normal_status_text"] != "未参加" or r["makeup_status_text"] != "未参加"),
                "submitted": sum(1 for r in rows if r["normal_status"] == "submitted" or r["makeup_status"] == "submitted")}
    finally:
        conn.close()


def h_admin_exam_export(handler, m, body, query):
    actor = require_admin(handler, (db.ROLE_SUPER, db.ROLE_EXAM))
    exam_id = int(m.group(1))
    kind = (query.get("type") or "summary").lower()
    include_admins = str(query.get("include_admins") or "").lower() in ("1", "true", "yes")
    role_sql = "" if include_admins else (
        " AND u.role NOT IN ('super_admin','bank_admin','exam_admin')")
    conn = db.connect()
    try:
        exam = conn.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone()
        if not exam:
            raise ApiError("考试不存在", 404)
        _settle_expired_attempts(conn, exam_id=exam_id)
        out = []
        attempts_by_user = {}
        for a in conn.execute("SELECT * FROM exam_attempts WHERE exam_id=?", (exam_id,)).fetchall():
            attempts_by_user.setdefault(a["user_id"], {})[a["round_type"]] = a
        if kind == "detail":
            out.append(["警号", "姓名", "部门", "轮次", "题号", "题型", "题干", "满分", "得分", "作答", "正确答案", "是否正确"])
            for a in conn.execute(
                    """SELECT a.*,u.police_no,u.name,d.name AS department FROM exam_attempts a
                       JOIN users u ON u.id=a.user_id LEFT JOIN departments d ON d.id=u.department_id
                       WHERE a.exam_id=? AND a.status='submitted'""" + role_sql +
                    " ORDER BY u.police_no,a.attempt_no",
                    (exam_id,)):
                paper = conn.execute("SELECT payload FROM exam_papers WHERE id=?", (a["paper_id"],)).fetchone()
                payload = json.loads(paper["payload"] or "[]") if paper else []
                ans_rows = {r["question_id"]: r for r in conn.execute(
                    "SELECT * FROM exam_attempt_answers WHERE attempt_id=?", (a["id"],))}
                for i, q in enumerate(payload, 1):
                    ar = ans_rows.get(q["id"])
                    out.append([a["police_no"], a["name"], a["department"] or "",
                                "正考" if a["round_type"] == "normal" else "补考", i,
                                q["qtype"], q["stem"], q.get("points", 0),
                                ar["got_points"] if ar else 0, ar["user_answer"] if ar else "",
                                q["answer"], "是" if (ar and ar["is_correct"]) else "否"])
            filename = "%s_答题明细.csv" % exam["title"]
        else:
            out.append(["警号", "姓名", "部门", "参考状态", "正考状态", "正考分", "补考状态", "补考分", "最终分", "是否及格", "正考用时(秒)", "补考用时(秒)"])
            for u in conn.execute(
                    """SELECT u.id,u.police_no,u.name,d.name AS department FROM users u
                       LEFT JOIN departments d ON d.id=u.department_id WHERE u.status='active'""" +
                    role_sql + " ORDER BY u.id"):
                attempts = attempts_by_user.get(u["id"], {})
                normal = attempts.get("normal")
                makeup = attempts.get("makeup")
                final = _final_score(normal, makeup, exam["final_rule"])
                normal_status = _attempt_status_text(normal)
                makeup_status = _attempt_status_text(makeup)
                attended = "已参考" if (normal or makeup) else "未参考"
                out.append([u["police_no"], u["name"], u["department"] or "", attended,
                            normal_status,
                            normal["score"] if normal and normal["status"] == "submitted" else "",
                            makeup_status,
                            makeup["score"] if makeup and makeup["status"] == "submitted" else "",
                            final if final is not None else "",
                            ("是" if final >= exam["pass_score"] else "否") if final is not None else "—",
                            normal["duration_sec"] if normal else "",
                            makeup["duration_sec"] if makeup else ""])
            filename = "%s_成绩汇总.csv" % exam["title"]
        buf = io.StringIO()
        w = csvmod.writer(buf)
        w.writerows(out)
        payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
        audit(handler, "export_exam", "id=%s type=%s" % (exam_id, kind))
        return handler.send_file(payload, filename, "text/csv; charset=utf-8")
    finally:
        conn.close()


# ------------------------------------------------------------------ HTTP
ROUTES = [
    ("GET", r"/api/health", h_health),
    ("GET", r"/api/auth/status", h_auth_status),
    ("POST", r"/api/auth/login", h_auth_login),
    ("POST", r"/api/auth/register", h_auth_register),
    ("POST", r"/api/auth/logout", h_auth_logout),
    ("POST", r"/api/auth/password", h_auth_password),
    ("POST", r"/api/auth/delete_account", h_auth_delete_account),
    ("GET", r"/api/departments", h_departments_public),
    ("GET", r"/api/overview", h_overview),
    ("POST", r"/api/banks", h_bank_create),
    ("POST", r"/api/banks/reorder", h_bank_reorder),
    ("POST", r"/api/banks/(\d+)/submit", h_bank_submit),
    ("POST", r"/api/banks/(\d+)/copy", h_bank_copy),
    ("POST", r"/api/banks/(\d+)/deduplicate", h_bank_deduplicate),
    ("PATCH", r"/api/banks/(\d+)", h_bank_update),
    ("DELETE", r"/api/banks/(\d+)", h_bank_delete),
    ("GET", r"/api/banks/(\d+)", h_bank_detail),
    ("GET", r"/api/banks/(\d+)/questions", h_bank_questions),
    ("GET", r"/api/chapters", h_chapters),
    ("POST", r"/api/import/preview", h_import_preview),
    ("POST", r"/api/import/commit", h_import_commit),
    ("GET", r"/api/questions/(\d+)", h_question_get),
    ("PATCH", r"/api/questions/(\d+)", h_question_update),
    ("DELETE", r"/api/questions/(\d+)", h_question_delete),
    ("POST", r"/api/practice/start", h_practice_start),
    ("POST", r"/api/practice/more", h_practice_more),
    ("POST", r"/api/practice/answer", h_practice_answer),
    ("POST", r"/api/practice/finish", h_practice_finish),
    ("POST", r"/api/exam/start", h_exam_start),
    ("POST", r"/api/exam/submit", h_exam_submit),
    ("GET", r"/api/formal/exams", h_formal_exams),
    ("POST", r"/api/formal/start", h_formal_start),
    ("POST", r"/api/formal/save", h_formal_save),
    ("POST", r"/api/formal/submit", h_formal_submit),
    ("GET", r"/api/formal/attempt/(\d+)", h_formal_result),
    ("GET", r"/api/sessions", h_sessions),
    ("GET", r"/api/sessions/(\d+)", h_session_detail),
    ("DELETE", r"/api/sessions/(\d+)", h_session_delete),
    ("GET", r"/api/wrong", h_wrong),
    ("POST", r"/api/wrong/batch_delete", h_wrong_batch_delete),
    ("POST", r"/api/wrong/(\d+)/star", h_wrong_star),
    ("POST", r"/api/wrong/(\d+)/note", h_wrong_note),
    ("DELETE", r"/api/wrong/(\d+)", h_wrong_delete),
    ("POST", r"/api/favorites/batch_delete", h_favorites_batch_delete),
    ("POST", r"/api/favorites/(\d+)", h_favorite_toggle),
    ("GET", r"/api/favorites", h_favorites),
    ("GET", r"/api/stats", h_stats),
    ("POST", r"/api/stats/reset", h_stats_reset),
    ("GET", r"/api/settings", h_settings_get),
    ("POST", r"/api/settings", h_settings_set),
    ("GET", r"/api/notifications", h_notifications),
    ("POST", r"/api/notifications/read_all", h_notifications_read_all),
    ("POST", r"/api/notifications/(\d+)/read", h_notification_read),
    ("GET", r"/api/export", h_export),
    ("GET", r"/api/backup", h_backup),
    ("GET", r"/api/admin/users", h_admin_users),
    ("POST", r"/api/admin/users/(\d+)/reset_password", h_admin_reset_password),
    ("POST", r"/api/admin/users/(\d+)/reset_stats", h_admin_reset_user_stats),
    ("POST", r"/api/admin/users/(\d+)/department", h_admin_user_department),
    ("DELETE", r"/api/admin/users/(\d+)", h_admin_delete_user),
    ("POST", r"/api/admin/users/(\d+)/role", h_admin_user_role),
    ("GET", r"/api/admin/invites", h_admin_invites),
    ("POST", r"/api/admin/invites", h_admin_invite_create),
    ("POST", r"/api/admin/invites/([0-9A-Za-z_-]+)/disable", h_admin_invite_disable),
    ("GET", r"/api/admin/departments", h_admin_departments),
    ("POST", r"/api/admin/departments", h_admin_department_create),
 ("POST", r"/api/admin/departments/reorder", h_admin_departments_reorder),
    ("POST", r"/api/admin/departments/(\d+)", h_admin_department_update),
    ("DELETE", r"/api/admin/departments/(\d+)", h_admin_department_delete),
    ("GET", r"/api/admin/submissions", h_admin_submissions),
    ("GET", r"/api/admin/submissions/(\d+)", h_admin_submission_detail),
    ("POST", r"/api/admin/submissions/(\d+)/review", h_admin_review_submission),
    ("GET", r"/api/admin/exams", h_admin_exams),
    ("POST", r"/api/admin/exams", h_admin_exam_create),
    ("POST", r"/api/admin/exams/(\d+)/close", h_admin_exam_close),
    ("DELETE", r"/api/admin/exams/(\d+)", h_admin_exam_delete),
    ("GET", r"/api/admin/exams/(\d+)/results", h_admin_exam_results),
    ("GET", r"/api/admin/exams/(\d+)/export", h_admin_exam_export),
]

PUBLIC_PATHS = {
    "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/register",
    "/api/departments",
}
FORCE_PASSWORD_PATHS = {
    "/api/health", "/api/auth/status", "/api/auth/password", "/api/auth/logout",
}



class Handler(BaseHTTPRequestHandler):
    server_version = "ShuaTi/1.3"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("SHUATI_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---- 登录态
    def load_auth(self):
        self.user = None
        self.auth_token = ""
        peer = ""
        try:
            peer = (self.client_address or ("",))[0]
        except Exception:
            peer = self.address_string() or ""
        xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        # 只信任本机 CGI/反代传来的 XFF；直连 18099 的客户端不能伪造 IP 绕过登录限流。
        trust_xff = peer in ("127.0.0.1", "::1") or os.environ.get("SHUATI_TRUST_PROXY") == "1"
        self.client_ip = (xff if (trust_xff and xff) else peer or self.address_string() or "")
        raw_cookie = self.headers.get("Cookie") or ""
        try:
            cookie = SimpleCookie(raw_cookie)
            token = cookie.get("shuati_sid").value if cookie.get("shuati_sid") else ""
        except Exception:
            token = ""
        if not token:
            return
        self.auth_token = token
        conn = db.connect()
        try:
            row = conn.execute(
                """SELECT u.* FROM auth_sessions s JOIN users u ON u.id=s.user_id
                   WHERE s.token_hash=? AND s.expires_at>? AND u.status='active'""",
                (token_digest(token), now())).fetchone()
            if row:
                self.user = user_public(row)
                conn.execute("UPDATE auth_sessions SET last_seen_at=? WHERE token_hash=?",
                             (now(), token_digest(token)))
                conn.commit()
            else:
                self.auth_token = ""
        finally:
            conn.close()

    def set_auth_cookie(self, token, remember):
        ttl = 30 * 24 * 3600 if remember else 12 * 3600
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        secure = "; Secure" if (proto == "https" or os.environ.get("SHUATI_COOKIE_SECURE") == "1") else ""
        self._pending_cookies.append(
            ("Set-Cookie", "shuati_sid=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax%s" % (token, ttl, secure)))

    def clear_auth_cookie(self):
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        secure = "; Secure" if (proto == "https" or os.environ.get("SHUATI_COOKIE_SECURE") == "1") else ""
        self._pending_cookies.append(
            ("Set-Cookie", "shuati_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax%s" % secure))

    # ---- 输出
    def send_json(self, data, code=200):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, value in getattr(self, "_pending_cookies", []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def send_file(self, payload, filename, ctype):
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quote(filename))
        self.send_header("Content-Length", str(len(payload)))
        for key, value in getattr(self, "_pending_cookies", []):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def send_error_json(self, code, message):
        self.send_json({"error": message}, code)

    # ---- 请求
    def handle_one(self, method):
        self._pending_cookies = []
        path, _, qs = self.path.partition("?")
        query = {}
        for k, v in urllib.parse.parse_qs(qs).items():
            query[k] = v[-1]
        body = {}
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self.close_connection = True
            return self.send_error_json(400, "请求长度不正确")
        if length < 0:
            self.close_connection = True
            return self.send_error_json(400, "请求长度不正确")
        max_body = MAX_IMPORT_BODY if path in (
            "/api/import/preview", "/api/import/commit") else MAX_NORMAL_BODY
        if length:
            if length > max_body:
                self.close_connection = True
                return self.send_error_json(413, "请求体过大")
            raw = self.rfile.read(length)
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return self.send_error_json(400, "请求体不是合法 JSON")
        if not path.startswith("/api/"):
            if method != "GET":
                return self.send_error_json(405, "不支持的方法")
            return self.serve_static(path)
        self.load_auth()
        if path not in PUBLIC_PATHS and not self.user:
            return self.send_error_json(401, "请先登录")
        if self.user and self.user.get("must_change") and path not in FORCE_PASSWORD_PATHS:
            return self.send_error_json(403, "请先修改初始密码")
        for route_method, pattern, fn in ROUTES:
            m = re.fullmatch(pattern, path)
            if m and route_method == method:
                try:
                    result = fn(self, m, body, query)
                    if result is not None and not isinstance(result, dict):
                        return  # send_file 已处理
                    if result is not None:
                        self.send_json(result)
                except ApiError as e:
                    self.send_error_json(e.code, e.message)
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    self.send_error_json(500, "服务器错误，请稍后重试")
                return
        self.send_error_json(404, "接口不存在")

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")

    def do_PATCH(self):
        self.handle_one("PATCH")

    def do_DELETE(self):
        self.handle_one("DELETE")

    def do_HEAD(self):
        self.handle_one("GET")

    # ---- 静态文件
    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = os.path.normpath(urllib.parse.unquote(path)).lstrip("/\\")
        full = os.path.abspath(os.path.join(STATIC_DIR, rel))
        try:
            if os.path.commonpath([full, os.path.abspath(STATIC_DIR)]) != os.path.abspath(STATIC_DIR):
                return self.send_error_json(403, "禁止访问")
        except ValueError:
            return self.send_error_json(403, "禁止访问")
        if not os.path.isfile(full):
            return self.send_error_json(404, "文件不存在")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            payload = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)


class ShuaTiHTTPServer(ThreadingHTTPServer):
    """100 人同时开考/交卷时，默认 backlog=5 会让部分连接直接被拒绝。"""
    request_queue_size = 256
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="轻松轻松刷题 APP")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8099)))
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    db.init_db()
    httpd = ShuaTiHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print("轻松刷题 APP 已启动：http://%s:%d   数据：%s" % (args.host, args.port, db.DB_PATH), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止")


if __name__ == "__main__":
    main()




