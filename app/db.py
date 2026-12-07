# -*- coding: utf-8 -*-
"""SQLite 存储层：账号、题库、练习、错题、设置与正式考试。"""
import datetime
import hashlib
import json
import os
import re
import secrets
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("SHUATI_DB") or os.path.join(BASE_DIR, "data", "shuati.db")

ROLE_SUPER = "super_admin"
ROLE_BANK = "bank_admin"
ROLE_EXAM = "exam_admin"
ROLE_USER = "user"
ADMIN_ROLES = (ROLE_SUPER, ROLE_BANK, ROLE_EXAM)
ROLE_LABELS = {ROLE_SUPER: "超级管理员", ROLE_BANK: "题库管理员",
               ROLE_EXAM: "考试管理员", ROLE_USER: "普通用户"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    sort_index  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    police_no      TEXT NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    department_id  INTEGER,
    role           TEXT NOT NULL DEFAULT 'user',
    password_hash  TEXT NOT NULL,
    password_salt  TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'active',
    must_change    INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    last_login_at  TEXT,
    FOREIGN KEY (department_id) REFERENCES departments(id)
);
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);
CREATE INDEX IF NOT EXISTS idx_users_dept ON users(department_id);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    remember     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    ip           TEXT NOT NULL DEFAULT '',
    ua           TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS invite_codes (
    code        TEXT PRIMARY KEY,
    role        TEXT NOT NULL DEFAULT 'user',
    max_uses    INTEGER NOT NULL DEFAULT 1,
    used_count  INTEGER NOT NULL DEFAULT 0,
    expires_at  TEXT,
    status      TEXT NOT NULL DEFAULT 'active',
    created_by  INTEGER,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (created_by) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS banks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    sort_index  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_bank_order (
    user_id     INTEGER NOT NULL,
    bank_id     INTEGER NOT NULL,
    sort_index  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, bank_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (bank_id) REFERENCES banks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_bank_order ON user_bank_order(user_id, sort_index);

CREATE TABLE IF NOT EXISTS questions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_id     INTEGER NOT NULL,
    qtype       TEXT NOT NULL CHECK (qtype IN ('single','multi','judge')),
    stem        TEXT NOT NULL,
    options     TEXT NOT NULL DEFAULT '[]',
    answer      TEXT NOT NULL,
    analysis    TEXT NOT NULL DEFAULT '',
    chapter     TEXT NOT NULL DEFAULT '',
    difficulty  INTEGER NOT NULL DEFAULT 3,
    tag         TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    sort_index  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (bank_id) REFERENCES banks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_question_fp ON questions(bank_id, fingerprint);
CREATE INDEX IF NOT EXISTS idx_question_bank ON questions(bank_id, sort_index);
CREATE INDEX IF NOT EXISTS idx_question_type ON questions(qtype);

CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mode        TEXT NOT NULL,
    bank_ids    TEXT NOT NULL DEFAULT '[]',
    title       TEXT NOT NULL DEFAULT '',
    total       INTEGER NOT NULL DEFAULT 0,
    answered    INTEGER NOT NULL DEFAULT 0,
    correct     INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'ongoing',
    score       REAL,
    duration    INTEGER,
    config      TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_session_mode ON sessions(mode, created_at);

CREATE TABLE IF NOT EXISTS answers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    user_answer TEXT NOT NULL DEFAULT '',
    is_correct  INTEGER NOT NULL DEFAULT 0,
    spent       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_answer ON answers(session_id, question_id);
CREATE INDEX IF NOT EXISTS idx_answer_created ON answers(created_at);
CREATE INDEX IF NOT EXISTS idx_answer_question ON answers(question_id);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (user_id, key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER,
    action     TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    ip         TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);

CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    type       TEXT NOT NULL DEFAULT '',
    link_kind  TEXT NOT NULL DEFAULT '',
    title      TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    related_id INTEGER,
    is_read    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read, id);

CREATE TABLE IF NOT EXISTS bank_submissions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_bank_id INTEGER NOT NULL,
    submitter_id  INTEGER NOT NULL,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    question_count INTEGER NOT NULL DEFAULT 0,
    payload       TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending',
    review_note   TEXT NOT NULL DEFAULT '',
    reviewer_id   INTEGER,
    target_bank_id INTEGER,
    created_at    TEXT NOT NULL,
    reviewed_at   TEXT,
    FOREIGN KEY (source_bank_id) REFERENCES banks(id),
    FOREIGN KEY (submitter_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS exams (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    mode          TEXT NOT NULL DEFAULT 'random',
    bank_ids      TEXT NOT NULL DEFAULT '[]',
    total         INTEGER NOT NULL,
    counts        TEXT NOT NULL DEFAULT '{}',
    points        TEXT NOT NULL DEFAULT '{}',
    pass_score    INTEGER NOT NULL DEFAULT 80,
    duration_sec  INTEGER NOT NULL,
    open_at       TEXT NOT NULL,
    close_at      TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'draft',
    pool_size     INTEGER NOT NULL DEFAULT 120,
    final_rule    TEXT NOT NULL DEFAULT 'best',
    shuffle_options INTEGER NOT NULL DEFAULT 0,
    created_by    INTEGER,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exams_status ON exams(status, open_at);

CREATE TABLE IF NOT EXISTS exam_papers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id       INTEGER NOT NULL,
    seq           INTEGER NOT NULL,
    paper_code    TEXT NOT NULL,
    payload       TEXT NOT NULL,
    assigned_count INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_paper ON exam_papers(exam_id, seq);

CREATE TABLE IF NOT EXISTS exam_attempts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id       INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    paper_id      INTEGER NOT NULL,
    round_type    TEXT NOT NULL,
    attempt_no    INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'ongoing',
    score         REAL,
    correct_count INTEGER NOT NULL DEFAULT 0,
    total_count   INTEGER NOT NULL DEFAULT 0,
    started_at    TEXT NOT NULL,
    deadline_at   TEXT NOT NULL,
    submitted_at  TEXT,
    duration_sec  INTEGER,
    answers_json  TEXT NOT NULL DEFAULT '{}',
    wrong_added   INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (paper_id) REFERENCES exam_papers(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_attempt ON exam_attempts(exam_id, user_id, round_type);
CREATE INDEX IF NOT EXISTS idx_exam_attempt_user ON exam_attempts(user_id, exam_id);

CREATE TABLE IF NOT EXISTS exam_attempt_answers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id  INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    qtype       TEXT NOT NULL,
    user_answer TEXT NOT NULL DEFAULT '',
    is_correct  INTEGER NOT NULL DEFAULT 0,
    points      INTEGER NOT NULL DEFAULT 0,
    got_points  INTEGER NOT NULL DEFAULT 0,
    sort_index  INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (attempt_id) REFERENCES exam_attempts(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_attempt_answer ON exam_attempt_answers(attempt_id, question_id);

CREATE TABLE IF NOT EXISTS exam_wrong_pending (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE(exam_id, user_id, question_id)
);
"""

DEFAULT_SETTINGS = {
    "instant": "1",
    "shuffleOptions": "0",
    "clearStreak": "2",
    "theme": "light",
    "examPerMinute": "1",
}

DEFAULT_DEPARTMENTS = ["系统管理", "情指中心", "政治部", "法制大队", "治安大队",
                       "刑侦大队", "交警大队", "派出所"]

INITIAL_ADMINS = [
    ("000001", "超级管理员", ROLE_SUPER),
    ("000002", "题库管理员", ROLE_BANK),
    ("000003", "考试管理员", ROLE_EXAM),
]


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _cols(conn, table):
    try:
        return [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
    except Exception:
        return []


def _add_col(conn, table, name, ddl):
    if name not in _cols(conn, table):
        conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))


def _rename_legacy(conn, table, new_name):
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    if table not in names:
        return
    suffix = ""
    n = 1
    while new_name + suffix in names:
        suffix = "_%d" % n
        n += 1
    conn.execute("ALTER TABLE %s RENAME TO %s" % (table, new_name + suffix))


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                                 salt.encode("utf-8"), 120000).hex()
    return digest, salt


def verify_password(password, digest, salt):
    got, _ = hash_password(password, salt)
    return secrets.compare_digest(got, digest or "")


def create_user(conn, police_no, name, department_id, role, password, must_change=0):
    pwd_hash, salt = hash_password(password)
    ts = now()
    cur = conn.execute(
        """INSERT INTO users(police_no,name,department_id,role,password_hash,password_salt,
               status,must_change,created_at,updated_at)
           VALUES(?,?,?,?,?,?, 'active', ?,?,?)""",
        (police_no, name, department_id, role, pwd_hash, salt, int(must_change), ts, ts))
    return cur.lastrowid


def ensure_initial_data(conn):
    ts = now()
    for idx, name in enumerate(DEFAULT_DEPARTMENTS):
        conn.execute("INSERT OR IGNORE INTO departments(name,sort_index,created_at) VALUES(?,?,?)",
                     (name, idx, ts))
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    sys_dept = conn.execute("SELECT id FROM departments WHERE name='系统管理'").fetchone()
    admin_password = os.environ.get("SHUATI_ADMIN_PASSWORD")
    generated = False
    if not admin_password:
        # 新库不再使用公开的 Admin@12345：生成一次性初始密码，首次登录必须修改。
        admin_password = "St_" + secrets.token_urlsafe(12)
        generated = True
    created_any = False
    for police_no, name, role in INITIAL_ADMINS:
        row = conn.execute("SELECT id FROM users WHERE police_no=?", (police_no,)).fetchone()
        if not row:
            create_user(conn, police_no, name, sys_dept["id"] if sys_dept else None,
                        role, admin_password, must_change=1)
            created_any = True
        else:
            # 已存在的预置管理员不改密码，只补齐空角色。
            conn.execute("UPDATE users SET role=? WHERE id=? AND role IN ('','user')",
                         (role, row["id"]))
    if generated and created_any:
        pwd_file = os.path.join(os.path.dirname(DB_PATH), "initial_admin_password.txt")
        try:
            with open(pwd_file, "w", encoding="utf-8") as f:
                f.write("首次安装管理员密码（登录后必须修改）：%s\n" % admin_password)
                f.write("账号：000001 / 000002 / 000003\n")
            os.chmod(pwd_file, 0o600)
        except Exception:
            print("WARNING: 无法写入初始管理员密码文件 %s，请重置管理员密码" % pwd_file)
    # 所有旧设置给超级管理员复制一份，后续每个用户独立。
    super_row = conn.execute("SELECT id FROM users WHERE role=? ORDER BY id LIMIT 1", (ROLE_SUPER,)).fetchone()
    if super_row:
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO user_settings(user_id,key,value) VALUES(?,?,?)",
                         (super_row["id"], k, v))
    return super_row["id"] if super_row else None


def init_db():
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # 导入不再去重：移除旧库上的题目指纹唯一索引，允许同一题库保留完全相同的题目。
        conn.execute("DROP INDEX IF EXISTS uq_question_fp")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_question_fp ON questions(bank_id, fingerprint)")
        # 只在首次升级旧库时执行“旧数据归超级管理员”的迁移。
        # 之前每次启动都把私有题库改成公共，导致用户私有题库/被驳回投稿意外出现在公共题库。
        legacy_multiuser = "user_id" not in _cols(conn, "answers")
        _add_col(conn, "banks", "owner_id", "INTEGER")
        _add_col(conn, "banks", "is_public", "INTEGER NOT NULL DEFAULT 0")
        _add_col(conn, "banks", "status", "TEXT NOT NULL DEFAULT 'active'")
        _add_col(conn, "banks", "deleted_at", "TEXT")
        _add_col(conn, "banks", "source_bank_id", "INTEGER")
        _add_col(conn, "banks", "submission_id", "INTEGER")
        _add_col(conn, "sessions", "user_id", "INTEGER")
        _add_col(conn, "answers", "user_id", "INTEGER")
        _add_col(conn, "notifications", "link_kind", "TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_banks_owner ON banks(owner_id, status, is_public)")
        # 用户维度查询是首页、统计、错题、练习记录的主路径；旧库没有这两个索引，会随答题量增长全表扫描。
        conn.execute("CREATE INDEX IF NOT EXISTS idx_answer_user ON answers(user_id, created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_session_user ON sessions(user_id, id)")
        # 旧通知补齐跳转类型：投稿审核/考试按事件类型即可；通过/驳回旧记录关联的是投稿ID，
        # 改为题库ID后再跳转，避免题库ID与投稿ID重叠时打开错误题库。
        conn.execute("""UPDATE notifications SET link_kind='submission'
                        WHERE type='submission_pending' AND link_kind=''""")
        conn.execute("""UPDATE notifications SET link_kind='exam'
                        WHERE type='exam_published' AND link_kind=''""")
        conn.execute("""UPDATE notifications
                        SET related_id=(SELECT s.source_bank_id FROM bank_submissions s
                                        WHERE s.id=notifications.related_id),
                            link_kind='bank'
                        WHERE type IN ('submission_approved','submission_rejected')
                          AND link_kind=''
                          AND related_id IN (SELECT id FROM bank_submissions)""")

        # 重点题阈值从“错 3 次”下调为“错 2 次”：旧库中已错 2 次以上但未标重点的题目一次性补标。
        # 用 user_version 记标记，只执行一次，避免覆盖用户手动取消的重点。
        if (conn.execute("PRAGMA user_version").fetchone()[0] or 0) < 1:
            if "starred" in _cols(conn, "wrong"):
                conn.execute("UPDATE wrong SET starred=1 WHERE wrong_count >= 2 AND starred=0")
            conn.execute("PRAGMA user_version = 1")

        # 旧版 wrong/favorites/progress 以题目为主键，无法容纳多用户，整体改名保留。
        if "user_id" not in _cols(conn, "wrong"):
            _rename_legacy(conn, "wrong", "wrong_v109")
            conn.execute("""CREATE TABLE IF NOT EXISTS wrong (
                user_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                wrong_count INTEGER NOT NULL DEFAULT 1,
                streak INTEGER NOT NULL DEFAULT 0,
                last_answer TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                starred INTEGER NOT NULL DEFAULT 0,
                first_at TEXT NOT NULL,
                last_at TEXT NOT NULL,
                PRIMARY KEY (user_id, question_id),
                FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_wrong_user ON wrong(user_id, last_at)")
            old = "wrong_v109"
            if old in [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
                conn.execute("""INSERT OR IGNORE INTO wrong(user_id,question_id,wrong_count,streak,
                    last_answer,note,starred,first_at,last_at)
                    SELECT 0,question_id,wrong_count,streak,last_answer,note,starred,first_at,last_at FROM wrong_v109""")
        if "user_id" not in _cols(conn, "favorites"):
            _rename_legacy(conn, "favorites", "favorites_v109")
            conn.execute("""CREATE TABLE IF NOT EXISTS favorites (
                user_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, question_id),
                FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
            )""")
            if "favorites_v109" in [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
                conn.execute("""INSERT OR IGNORE INTO favorites(user_id,question_id,created_at)
                    SELECT 0,question_id,created_at FROM favorites_v109""")
        if "user_id" not in _cols(conn, "progress"):
            _rename_legacy(conn, "progress", "progress_v109")
            conn.execute("""CREATE TABLE IF NOT EXISTS progress (
                user_id INTEGER NOT NULL,
                bank_id INTEGER NOT NULL,
                mode TEXT NOT NULL DEFAULT 'seq',
                last_qid INTEGER,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, bank_id)
            )""")
            if "progress_v109" in [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
                conn.execute("""INSERT OR IGNORE INTO progress(user_id,bank_id,mode,last_qid,updated_at)
                    SELECT 0,bank_id,mode,last_qid,updated_at FROM progress_v109""")

        if "sort_index" not in _cols(conn, "banks"):
            conn.execute("ALTER TABLE banks ADD COLUMN sort_index INTEGER NOT NULL DEFAULT 0")
            ids = [r[0] for r in conn.execute("SELECT id FROM banks ORDER BY id DESC").fetchall()]
            for pos, bank_id in enumerate(ids):
                conn.execute("UPDATE banks SET sort_index=? WHERE id=?", (pos, bank_id))

        super_id = ensure_initial_data(conn)

        # 旧数据全部划给超级管理员；旧题库作为公共只读题库，普通用户开箱可用。
        if super_id:
            if legacy_multiuser:
                conn.execute("UPDATE banks SET owner_id=? WHERE owner_id IS NULL", (super_id,))
                conn.execute("UPDATE banks SET is_public=1 WHERE is_public=0 AND status='active'")
                conn.execute("UPDATE sessions SET user_id=? WHERE user_id IS NULL", (super_id,))
                conn.execute("UPDATE answers SET user_id=? WHERE user_id IS NULL", (super_id,))
                for table in ("wrong", "favorites", "progress"):
                    try:
                        conn.execute("UPDATE %s SET user_id=? WHERE user_id=0" % table, (super_id,))
                    except Exception:
                        pass
            # 修复历史异常：普通用户的私有题库不应因旧迁移而变成公共题库。
            conn.execute("""UPDATE banks SET is_public=0
                            WHERE status='active' AND is_public=1 AND submission_id IS NULL
                              AND owner_id IS NOT NULL
                              AND owner_id NOT IN (SELECT id FROM users
                                                   WHERE role IN ('super_admin','bank_admin','exam_admin'))""")
            # 已注销账号的警号要释放，避免重新注册时仍提示“该警号已经注册”。
            conn.execute("""UPDATE users
                            SET police_no='del_' || id || '_' || police_no
                            WHERE status='deleted' AND substr(police_no,1,4) <> 'del_'""")
            # 用户设置统一从默认值起步。
            for uid in [r[0] for r in conn.execute("SELECT id FROM users")]:
                for k, v in DEFAULT_SETTINGS.items():
                    conn.execute("INSERT OR IGNORE INTO user_settings(user_id,key,value) VALUES(?,?,?)",
                                 (uid, k, v))
        conn.commit()
    finally:
        conn.close()


def get_settings(user_id=None, conn=None):
    own = conn is None
    if own:
        conn = connect()
    try:
        data = dict(DEFAULT_SETTINGS)
        if user_id:
            rows = conn.execute("SELECT key,value FROM user_settings WHERE user_id=?", (user_id,)).fetchall()
            data.update({r["key"]: r["value"] for r in rows})
        return data
    finally:
        if own:
            conn.close()


def set_settings(user_id, values, conn=None):
    own = conn is None
    if own:
        conn = connect()
    try:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                conn.execute("""INSERT INTO user_settings(user_id,key,value) VALUES(?,?,?)
                    ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value""",
                             (user_id, k, str(v)))
    finally:
        if own:
            conn.close()


def row_to_question(row, with_answer=True):
    opts = []
    try:
        opts = json.loads(row["options"] or "[]")
    except Exception:
        opts = []
    data = {
        "id": row["id"],
        "bank_id": row["bank_id"],
        "qtype": row["qtype"],
        "stem": row["stem"],
        "options": opts,
        "chapter": row["chapter"],
        "difficulty": row["difficulty"],
        "tag": row["tag"],
        "sort_index": row["sort_index"],
    }
    if with_answer:
        data["answer"] = "".join(sorted(set(re.sub(r"[^A-Z]", "", str(row["answer"] or "").upper()))))
        data["analysis"] = row["analysis"]
    return data
