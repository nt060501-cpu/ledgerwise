"""Máy chủ HTTP (chỉ dùng thư viện chuẩn).

Biện pháp an ninh áp dụng ở lớp này:
- Phiên bằng cookie HttpOnly + SameSite=Strict (+ Secure khi chạy TLS); token không lộ cho JavaScript.
- Chống CSRF: bắt buộc tiêu đề X-Requested-With và kiểm tra Origin trùng Host cho mọi thao tác ghi.
- Chống dò mật khẩu: khoá theo tên đăng nhập và theo IP (lưu CSDL), giới hạn tần suất, trả lỗi đồng nhất.
- Phân quyền theo vai trò kiểm tra ở máy chủ; mọi truy vấn đều ràng buộc tenant_id.
- Tiêu đề CSP chặt (không script/style nội tuyến), nosniff, DENY frame, no-store cho API, HSTS khi có TLS.
- Giới hạn kích thước yêu cầu, thời gian chờ socket; không trả stack trace ra ngoài.
"""
import csv
import io
import json
import mimetypes
import os
import re
import socket
import sqlite3
import ssl
import sys
import threading
import time
import traceback
from collections import deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from . import audit as aud
from . import auth, channel, db, fieldcrypt, fs_mapping, ledger, mailer, reports, seed
from .util import ApiError, need_date, need_int, need_str, now, today

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MAX_BODY = 2 * 1024 * 1024
COOKIE = "ketoan_session"
RANK = {"viewer": 1, "accountant": 2, "owner": 3}
USERNAME_RE = re.compile(r"[A-Za-z0-9._-]{3,40}")
CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")
ISSUER = "Ledgerwise"

SEC_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

from .web import (ROUTES, QUOTAS, Ctx, Raw, _csv, _csv_safe, _need_body, _paging, _period, _quota,  # noqa: E402,F401
                  route)


class Limiter:
    def __init__(self):
        self.h, self.lock = {}, threading.Lock()

    def allowed(self, key, limit, window):
        """Kiểm tra còn hạn mức hay không, không tiêu hao hạn mức."""
        t = time.time()
        with self.lock:
            q = self.h.get(key)
            if not q:
                return True
            while q and q[0] < t - window:
                q.popleft()
            return len(q) < limit

    def hit(self, key, limit, window):
        t = time.time()
        with self.lock:
            q = self.h.setdefault(key, deque())
            while q and q[0] < t - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(t)
            self.n = getattr(self, "n", 0) + 1
            if self.n % 2000 == 0:   # dọn mọi khóa đã không còn dấu thời gian trong vòng 1 giờ (cửa sổ dài nhất)
                for k in [k for k, v in self.h.items() if not v or v[-1] < t - 3600]:
                    del self.h[k]
            return True


def _me(conn, user):
    t = conn.execute("SELECT name, tax_code, address FROM tenants WHERE id=?", (user["tenant_id"],)).fetchone()
    return {
        "user": {k: user[k] for k in ("id", "username", "full_name", "role")}
        | {"must_change_pw": bool(user["must_change_pw"]), "totp_enabled": bool(user["totp_enabled"]),
           "recovery_left": auth.recovery_left(conn, user["id"]) if user["totp_enabled"] else 0},
        "tenant": dict(t),
        "settings": ledger.get_settings(conn, user["tenant_id"]),
        "vtypes": {k: v[1] for k, v in ledger.VTYPES.items()},
        "class_options": fs_mapping.CLASS_OPTIONS,
    }


def _login_ok(ctx, user_row):
    with db.tx(ctx.conn):
        token = auth.create_session(ctx.conn, user_row["id"], ctx.channel_id)
        aud.audit(ctx.conn, user_row["tenant_id"], dict(user_row), "auth.login", "user", user_row["id"], "")
    ctx.cookie = (token, auth.SESSION_ABS_SECS)
    # Đọc thẳng từ bảng người dùng, không qua token phiên vừa tạo (đăng nhập đồng thời có thể đã thu hồi phiên đó).
    u = dict(ctx.conn.execute(
        "SELECT id, tenant_id, username, full_name, role, must_change_pw, totp_enabled FROM users WHERE id=?",
        (user_row["id"],)).fetchone())
    return _me(ctx.conn, u)


# ===================== xác thực =====================
@route("GET", "/api/health", public=True)
def h_health(ctx, m, q, b):
    return {"ok": True}


@route("POST", "/api/register", public=True)
def h_register(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    n_tenants = c.execute("SELECT COUNT(*) AS n FROM tenants").fetchone()["n"]
    if n_tenants > 0 and not ctx.srv.open_registration:
        raise ApiError(403, "Hệ thống không mở đăng ký tự do. Vui lòng liên hệ quản trị để được cấp tài khoản doanh nghiệp.")
    if not ctx.srv.limiter.allowed(f"reg:{ctx.ip}", 5, 3600):
        raise ApiError(429, "Đã tạo quá nhiều doanh nghiệp từ địa chỉ này, vui lòng thử lại sau")
    company = need_str(b.get("company"), "Tên doanh nghiệp", 200)
    tax_code = need_str(b.get("tax_code"), "Mã số thuế", 14, False)
    if tax_code and not re.fullmatch(r"[0-9]{10}(-[0-9]{3})?|[0-9]{13}", tax_code):
        raise ApiError(400, "Mã số thuế không đúng định dạng (10 hoặc 13 chữ số)")
    address = need_str(b.get("address"), "Địa chỉ", 300, False)
    username = need_str(b.get("username"), "Tên đăng nhập", 40)
    if not USERNAME_RE.fullmatch(username):
        raise ApiError(400, "Tên đăng nhập 3 đến 40 ký tự: chữ, số, dấu chấm, gạch dưới, gạch ngang")
    full_name = need_str(b.get("full_name"), "Họ tên", 100)
    password = b.get("password")
    auth.check_password_policy(password, username)
    salt, ph = auth.hash_password(password)
    try:
        with db.tx(c):
            tid = c.execute("INSERT INTO tenants(name,tax_code,address,created_at) VALUES(?,?,?,?)",
                            (company, tax_code, address, now())).lastrowid
            uid = c.execute(
                "INSERT INTO users(tenant_id,username,full_name,role,pw_salt,pw_hash,pw_changed_at,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)", (tid, username, full_name, "owner", salt, ph, now(), now())).lastrowid
            seed.seed_tenant(c, tid)
            aud.audit(c, tid, {"id": uid, "username": username}, "tenant.create", "tenant", tid, company[:100])
    except sqlite3.IntegrityError:
        raise ApiError(409, "Tên đăng nhập đã tồn tại")
    ctx.srv.limiter.hit(f"reg:{ctx.ip}", 5, 3600)  # chỉ tính các lần đăng ký thành công
    row = c.execute("SELECT id, tenant_id, username FROM users WHERE id=?", (uid,)).fetchone()
    return _login_ok(ctx, row)


@route("POST", "/api/login", public=True)
def h_login(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    username = b.get("username")
    password = b.get("password")
    generic = ApiError(401, "Tên đăng nhập hoặc mật khẩu không đúng")
    if (not isinstance(username, str) or not isinstance(password, str) or not username or len(username) > 40
            or len(password) > 128 or not username.isascii()):
        # Tên đăng nhập luôn là ASCII; từ chối sớm để ký tự đồng dạng (ví dụ ký hiệu Kelvin) không dồn lần sai vào khóa của người khác.
        raise generic
    ukey, ikey = f"u:{username.lower()}", f"ip:{ctx.ip}"
    if not ctx.srv.limiter.hit(f"login:{ctx.ip}", 60, 600):
        raise ApiError(429, "Quá nhiều yêu cầu đăng nhập, vui lòng thử lại sau")
    auth.begin_attempt(c, ikey, 30)
    try:
        auth.begin_attempt(c, ukey)
    except ApiError:
        auth.release_attempt(c, ikey, 30)  # tài khoản đang bị khóa: không tính vào IP của người đang thử
        raise
    row = c.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()

    def fail(reason):
        # Lần thử đã được đếm từ trước khi kiểm tra; ở đây chỉ ghi nhật ký.
        if row:
            with db.tx(c):
                aud.audit(c, row["tenant_id"], {"id": row["id"], "username": row["username"]},
                          "auth.login_failed", "user", row["id"], reason)
        raise generic

    if not row:
        auth.burn_time(password)
        fail("")
    if not auth.verify_password(password, row["pw_salt"], row["pw_hash"]):
        fail("sai mật khẩu")
    if row["totp_enabled"]:
        code = b.get("otp")
        if not code:
            auth.release_attempt(c, ukey)           # mật khẩu đã đúng, đang chờ mã thứ hai: không phải lần đoán sai
            auth.release_attempt(c, ikey, 30)
            raise ApiError(401, "otp_required")
        if isinstance(code, str) and auth.RECOVERY_RE.fullmatch(code.strip().upper()):
            if not auth.use_recovery_code(c, row["id"], code):
                fail("sai hoặc đã dùng mã khôi phục")
            with db.tx(c):
                aud.audit(c, row["tenant_id"], {"id": row["id"], "username": row["username"]}, "auth.recovery_used", "user", row["id"],
                          f"còn {auth.recovery_left(c, row['id'])} mã")
        else:
            secret = ctx.srv.fieldkey.dec(row["totp_secret"])
            step = auth.verify_totp(secret, code, row["totp_last_step"])
            if step is None:
                fail("sai mã OTP")
            # Điều kiện trong chính câu lệnh UPDATE: hai yêu cầu song song cùng mã OTP thì chỉ một yêu cầu thắng.
            won = c.execute("UPDATE users SET totp_last_step=? WHERE id=? AND totp_last_step<?", (step, row["id"], step))
            if won.rowcount == 0:
                fail("mã OTP đã được dùng")
            if ctx.srv.fieldkey.key is not None and not str(row["totp_secret"]).startswith("enc1:"):   # mã hóa lại dữ liệu cũ
                c.execute("UPDATE users SET totp_secret=? WHERE id=?", (ctx.srv.fieldkey.enc(secret), row["id"]))
    with db.tx(c):
        auth.clear_failures(c, ukey)
    auth.release_attempt(c, ikey, 30)
    return _login_ok(ctx, row)


@route("POST", "/api/logout", pw_ok=True)
def h_logout(ctx, m, q, b):
    with db.tx(ctx.conn):
        auth.drop_session(ctx.conn, ctx.token)
    if ctx.channel_id and ctx.srv.channels is not None:
        ctx.srv.channels.drop(ctx.channel_id)       # đăng xuất thì hủy luôn khóa kênh
    ctx.cookie = ("", 0)
    return {"ok": True}


@route("GET", "/api/me", pw_ok=True)
def h_me(ctx, m, q, b):
    return _me(ctx.conn, ctx.user)


def _confirm_password(ctx, row, password, message="Mật khẩu không đúng"):
    """Yêu cầu nhập lại mật khẩu cho thao tác nhạy cảm, có giới hạn số lần sai như đăng nhập."""
    if not isinstance(password, str) or len(password) > 128 or not auth.verify_password_limited(
            ctx.conn, row["id"], password, row["pw_salt"], row["pw_hash"]):
        raise ApiError(400, message)


@route("POST", "/api/me/password", pw_ok=True)
def h_change_pw(ctx, m, q, b):
    b = _need_body(b)
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    _confirm_password(ctx, row, b.get("old_password"), "Mật khẩu hiện tại không đúng")
    new = b.get("new_password")
    auth.check_password_policy(new, row["username"])
    if new == b.get("old_password"):
        raise ApiError(400, "Mật khẩu mới phải khác mật khẩu cũ")
    salt, ph = auth.hash_password(new)
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE users SET pw_salt=?, pw_hash=?, pw_changed_at=?, must_change_pw=0 WHERE id=?",
                         (salt, ph, now(), row["id"]))
        auth.drop_user_sessions(ctx.conn, row["id"], ctx.token)
        aud.audit(ctx.conn, ctx.tid, ctx.user, "auth.password_change", "user", row["id"], "")
    ctx.user["must_change_pw"] = 0
    return _me(ctx.conn, ctx.user)


@route("POST", "/api/me/totp/setup")
def h_totp_setup(ctx, m, q, b):
    b = _need_body(b)
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    if row["totp_enabled"]:
        raise ApiError(409, "Đã bật xác thực hai lớp. Hãy tắt trước khi cài lại.")
    _confirm_password(ctx, row, b.get("password"))   # người chỉ giữ phiên (không biết mật khẩu) không thể chiếm yếu tố thứ hai
    secret = auth.new_totp_secret()
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE users SET totp_secret=?, totp_last_step=0 WHERE id=?",
                         (ctx.srv.fieldkey.enc(secret), ctx.user["id"]))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "auth.totp_setup", "user", ctx.user["id"], "")
    label = quote(f"{ISSUER}:{ctx.user['username']}")
    return {"secret": secret, "uri": f"otpauth://totp/{label}?secret={secret}&issuer={ISSUER}&digits=6&period=30"}


@route("POST", "/api/me/totp/enable")
def h_totp_enable(ctx, m, q, b):
    b = _need_body(b)
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    if not row["totp_secret"]:
        raise ApiError(400, "Chưa tạo khoá xác thực. Hãy bấm Cài đặt xác thực hai lớp trước.")
    _confirm_password(ctx, row, b.get("password"))
    step = auth.verify_totp(ctx.srv.fieldkey.dec(row["totp_secret"]), b.get("code"), row["totp_last_step"])
    if step is None:
        raise ApiError(400, "Mã xác thực không đúng")
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE users SET totp_enabled=1, totp_last_step=? WHERE id=?", (step, ctx.user["id"]))
        auth.drop_user_sessions(ctx.conn, ctx.user["id"], ctx.token)
        codes = auth.generate_recovery_codes(ctx.conn, ctx.user["id"])
        aud.audit(ctx.conn, ctx.tid, ctx.user, "auth.totp_enable", "user", ctx.user["id"], "")
    return {"ok": True, "recovery_codes": codes}


@route("POST", "/api/me/totp/recovery")
def h_totp_recovery(ctx, m, q, b):
    """Tạo lại bộ mã khôi phục (mã cũ vô hiệu). Cần mật khẩu và mã OTP hiện tại."""
    b = _need_body(b)
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    if not row["totp_enabled"]:
        raise ApiError(400, "Chưa bật xác thực hai lớp")
    _confirm_password(ctx, row, b.get("password"))
    step = auth.verify_totp(ctx.srv.fieldkey.dec(row["totp_secret"]), b.get("code"), row["totp_last_step"])
    if step is None:
        raise ApiError(400, "Mã xác thực không đúng")
    with db.tx(ctx.conn):
        won = ctx.conn.execute("UPDATE users SET totp_last_step=? WHERE id=? AND totp_last_step<?", (step, row["id"], step))
        if won.rowcount == 0:
            raise ApiError(400, "Mã xác thực đã được dùng")
        codes = auth.generate_recovery_codes(ctx.conn, row["id"])
        aud.audit(ctx.conn, ctx.tid, ctx.user, "auth.recovery_regenerate", "user", row["id"], "")
    return {"recovery_codes": codes}


@route("POST", "/api/me/totp/disable")
def h_totp_disable(ctx, m, q, b):
    b = _need_body(b)
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    if not row["totp_enabled"]:
        raise ApiError(400, "Chưa bật xác thực hai lớp")
    _confirm_password(ctx, row, b.get("password"))
    step = auth.verify_totp(ctx.srv.fieldkey.dec(row["totp_secret"]), b.get("code"), row["totp_last_step"])
    if step is None:
        raise ApiError(400, "Mã xác thực không đúng")
    with db.tx(ctx.conn):
        ctx.conn.execute("UPDATE users SET totp_enabled=0, totp_secret=NULL WHERE id=?", (row["id"],))
        ctx.conn.execute("DELETE FROM totp_recovery WHERE user_id=?", (row["id"],))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "auth.totp_disable", "user", row["id"], "")
    return {"ok": True}

# ===================== danh mục tài khoản =====================
@route("GET", "/api/accounts")
def h_accounts(ctx, m, q, b):
    rows = ctx.conn.execute(
        "SELECT code,name,parent_code,normal_side,postable,tracks_partner,active FROM accounts"
        " WHERE tenant_id=? ORDER BY code", (ctx.tid,))
    return [dict(r) for r in rows]


@route("POST", "/api/accounts", role="owner")
def h_account_create(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    _quota(c, "accounts", ctx.tid, "tài khoản")
    code = need_str(b.get("code"), "Mã tài khoản", 10)
    if not re.fullmatch(r"[0-9]{3,10}", code):
        raise ApiError(400, "Mã tài khoản gồm tối thiểu 3 chữ số")
    name = need_str(b.get("name"), "Tên tài khoản", 200)
    side = b.get("normal_side")
    if side not in ("D", "C"):
        raise ApiError(400, "Bên dư thông thường phải là Nợ hoặc Có")
    parent = need_str(b.get("parent_code"), "Tài khoản cha", 10, False) or None
    with db.tx(c):
        if c.execute("SELECT 1 FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone():
            raise ApiError(409, "Mã tài khoản đã tồn tại")
        if parent:
            if not code.startswith(parent) or code == parent:
                raise ApiError(400, "Mã tài khoản con phải bắt đầu bằng mã tài khoản cha")
            if not c.execute("SELECT 1 FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, parent)).fetchone():
                raise ApiError(400, "Tài khoản cha không tồn tại")
            if c.execute("SELECT 1 FROM voucher_lines WHERE tenant_id=? AND account_code=? LIMIT 1", (ctx.tid, parent)).fetchone():
                raise ApiError(400, "Tài khoản cha đã phát sinh số liệu nên không thể chia nhỏ")
            c.execute("UPDATE accounts SET postable=0 WHERE tenant_id=? AND code=?", (ctx.tid, parent))
        c.execute("INSERT INTO accounts(tenant_id,code,name,parent_code,normal_side,postable,tracks_partner)"
                  " VALUES(?,?,?,?,?,1,?)", (ctx.tid, code, name, parent, side, 1 if b.get("tracks_partner") else 0))
        aud.audit(c, ctx.tid, ctx.user, "account.create", "account", code, name[:100])
    return {"ok": True}


@route("PUT", "/api/accounts/([0-9]{3,10})", role="owner")
def h_account_update(ctx, m, q, b):
    b = _need_body(b)
    c, code = ctx.conn, m.group(1)
    with db.tx(c):
        a = c.execute("SELECT * FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone()
        if not a:
            raise ApiError(404, "Không tìm thấy tài khoản")
        name = need_str(b.get("name", a["name"]), "Tên tài khoản", 200)
        active = 1 if b.get("active", a["active"]) else 0
        tracks = 1 if b.get("tracks_partner", a["tracks_partner"]) else 0
        if tracks != a["tracks_partner"] and c.execute(
                "SELECT 1 FROM voucher_lines WHERE tenant_id=? AND account_code=? LIMIT 1", (ctx.tid, code)).fetchone():
            raise ApiError(400, "Tài khoản đã phát sinh số liệu, không đổi được thiết lập theo dõi đối tượng")
        c.execute("UPDATE accounts SET name=?, active=?, tracks_partner=? WHERE tenant_id=? AND code=?",
                  (name, active, tracks, ctx.tid, code))
        aud.audit(c, ctx.tid, ctx.user, "account.update", "account", code, f"active={active}")
    return {"ok": True}


# ===================== đối tượng =====================
KINDS = {"customer": "KH", "supplier": "NCC", "employee": "NV", "other": "DT"}


@route("GET", "/api/partners")
def h_partners(ctx, m, q, b):
    sql = "SELECT id,code,name,kind,tax_code,address,phone,active FROM partners WHERE tenant_id=?"
    args = [ctx.tid]
    if q.get("kind") in KINDS:
        sql += " AND kind=?"; args.append(q["kind"])
    if q.get("q"):
        sql += " AND (name LIKE ? ESCAPE '\\' OR code LIKE ? ESCAPE '\\' OR tax_code LIKE ? ESCAPE '\\')"
        args += [ledger._like(q["q"][:100])] * 3
    sql += " ORDER BY code LIMIT 2000"
    rows = [dict(r) for r in ctx.conn.execute(sql, args)]
    if ctx.user["role"] == "viewer":       # mã số thuế, địa chỉ, điện thoại cá nhân của người lao động: chỉ kế toán và quản trị
        for r in rows:
            if r["kind"] == "employee":
                r["tax_code"] = r["address"] = r["phone"] = ""
    return rows


def _partner_fields(b):
    kind = b.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ApiError(400, "Loại đối tượng không hợp lệ")
    tax = need_str(b.get("tax_code"), "Mã số thuế", 14, False)
    if tax and not re.fullmatch(r"[0-9]{10}(-[0-9]{3})?|[0-9]{13}|[0-9]{12}", tax):
        raise ApiError(400, "Mã số thuế/CCCD không đúng định dạng")
    return (need_str(b.get("name"), "Tên đối tượng", 200), kind, tax,
            need_str(b.get("address"), "Địa chỉ", 300, False), need_str(b.get("phone"), "Điện thoại", 30, False))


@route("POST", "/api/partners", role="accountant")
def h_partner_create(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    name, kind, tax, addr, phone = _partner_fields(b)
    _quota(c, "partners", ctx.tid, "đối tượng")
    code = need_str(b.get("code"), "Mã đối tượng", 20, False)
    if code and not CODE_RE.fullmatch(code):
        raise ApiError(400, "Mã đối tượng chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang")
    try:
        with db.tx(c):
            if not code:
                while True:
                    ck = "P" + KINDS[kind]
                    c.execute("INSERT INTO counters(tenant_id,key,value) VALUES(?,?,1)"
                              " ON CONFLICT(tenant_id,key) DO UPDATE SET value=value+1", (ctx.tid, ck))
                    n = c.execute("SELECT value FROM counters WHERE tenant_id=? AND key=?", (ctx.tid, ck)).fetchone()["value"]
                    code = f"{KINDS[kind]}{n:04d}"
                    if not c.execute("SELECT 1 FROM partners WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone():
                        break
            pid = c.execute("INSERT INTO partners(tenant_id,code,name,kind,tax_code,address,phone) VALUES(?,?,?,?,?,?,?)",
                            (ctx.tid, code, name, kind, tax, addr, phone)).lastrowid
            aud.audit(c, ctx.tid, ctx.user, "partner.create", "partner", pid, code)
    except sqlite3.IntegrityError:
        raise ApiError(409, "Mã đối tượng đã tồn tại")
    return {"id": pid, "code": code}


@route("PUT", "/api/partners/([0-9]{1,15})", role="accountant")
def h_partner_update(ctx, m, q, b):
    b = _need_body(b)
    pid = int(m.group(1))
    name, kind, tax, addr, phone = _partner_fields(b)
    with db.tx(ctx.conn):
        r = ctx.conn.execute(
            "UPDATE partners SET name=?,kind=?,tax_code=?,address=?,phone=?,active=? WHERE id=? AND tenant_id=?",
            (name, kind, tax, addr, phone, 1 if b.get("active", True) else 0, pid, ctx.tid))
        if r.rowcount == 0:
            raise ApiError(404, "Không tìm thấy đối tượng")
        aud.audit(ctx.conn, ctx.tid, ctx.user, "partner.update", "partner", pid, "")
    return {"ok": True}


# ===================== chứng từ =====================
@route("GET", "/api/vouchers")
def h_vouchers(ctx, m, q, b):
    vt = q.get("vtype") or None
    if vt and vt not in ledger.VTYPES:
        raise ApiError(400, "Loại chứng từ không hợp lệ")
    frm = need_date(q["from"], "Từ ngày") if q.get("from") else None
    to = need_date(q["to"], "Đến ngày") if q.get("to") else None
    st = q.get("status") or None
    if st not in (None, "draft", "posted"):
        raise ApiError(400, "Trạng thái không hợp lệ")
    limit, offset = _paging(q)
    rows = ledger.list_vouchers(ctx.conn, ctx.tid, vt, frm, to, st, (q.get("q") or "")[:100] or None, limit, offset)
    if ctx.user["role"] == "viewer":       # chứng từ lương chứa lương từng người: chỉ kế toán và quản trị
        rows = [r for r in rows if r["vtype"] != "payroll"]
    return rows


@route("GET", "/api/vouchers/([0-9]{1,15})")
def h_voucher_get(ctx, m, q, b):
    d = ledger.get_voucher(ctx.conn, ctx.tid, int(m.group(1)))
    if ctx.user["role"] == "viewer" and d["voucher"]["vtype"] == "payroll":
        raise ApiError(403, "Chứng từ lương chỉ dành cho kế toán và quản trị")
    return d


@route("POST", "/api/vouchers", role="accountant")
def h_voucher_create(ctx, m, q, b):
    b = _need_body(b)
    vid = ledger.save_voucher(ctx.conn, ctx.user, None, b, vtype=b.get("vtype"), post=bool(b.get("post")))
    return ledger.get_voucher(ctx.conn, ctx.tid, vid)


@route("PUT", "/api/vouchers/([0-9]{1,15})", role="accountant")
def h_voucher_update(ctx, m, q, b):
    b = _need_body(b)
    vid = ledger.save_voucher(ctx.conn, ctx.user, int(m.group(1)), b, post=bool(b.get("post")))
    return ledger.get_voucher(ctx.conn, ctx.tid, vid)


@route("POST", "/api/vouchers/([0-9]{1,15})/(post|unpost)", role="accountant")
def h_voucher_status(ctx, m, q, b):
    ledger.set_status(ctx.conn, ctx.user, int(m.group(1)), "posted" if m.group(2) == "post" else "draft")
    return {"ok": True}


@route("DELETE", "/api/vouchers/([0-9]{1,15})", role="accountant")
def h_voucher_delete(ctx, m, q, b):
    ledger.delete_voucher(ctx.conn, ctx.user, int(m.group(1)))
    return {"ok": True}


# ===================== báo cáo =====================
@route("GET", "/api/reports/dashboard")
def h_dashboard(ctx, m, q, b):
    try:
        year = int(q.get("year") or today()[:4])
    except ValueError:
        raise ApiError(400, "Năm không hợp lệ")
    if not 2000 <= year <= 2100:
        raise ApiError(400, "Năm không hợp lệ")
    return reports.dashboard(ctx.conn, ctx.tid, year)


@route("GET", "/api/reports/(trial|ledger|journal|partners)")
def h_report(ctx, m, q, b):
    kind = m.group(1)
    frm, to = _period(q)
    fmt = q.get("format")
    branch = q.get("branch") or None
    if branch is not None and not CODE_RE.fullmatch(branch):
        raise ApiError(400, "Mã chi nhánh không hợp lệ")
    if kind == "trial":
        d = reports.trial_balance(ctx.conn, ctx.tid, frm, to, branch)
        if fmt == "csv":
            return _csv(["Mã TK", "Tên tài khoản", "Dư đầu kỳ Nợ", "Dư đầu kỳ Có", "Phát sinh Nợ", "Phát sinh Có",
                         "Dư cuối kỳ Nợ", "Dư cuối kỳ Có"],
                        [[r["code"], r["name"], r["open_d"], r["open_c"], r["pd"], r["pc"], r["close_d"], r["close_c"]]
                         for r in d["rows"]], f"can-doi-so-phat-sinh-{frm}-{to}.csv")
        return d
    if kind == "journal":
        d = reports.journal(ctx.conn, ctx.tid, frm, to, branch)
        if fmt == "csv":
            return _csv(["Ngày", "Số chứng từ", "Diễn giải", "Tài khoản", "Tên tài khoản", "Nợ", "Có"],
                        [[r["date"], r["no"], r["description"], r["account_code"], r["account_name"], r["debit"], r["credit"]]
                         for r in d["rows"]], f"nhat-ky-chung-{frm}-{to}.csv")
        return d
    acct = need_str(q.get("account") or ("131" if kind == "partners" else ""), "Tài khoản", 10)
    if ctx.user["role"] == "viewer" and acct.startswith("334"):
        raise ApiError(403, "Sổ chi tiết phải trả người lao động chỉ dành cho kế toán và quản trị")
    if kind == "ledger":
        d = reports.ledger(ctx.conn, ctx.tid, acct, frm, to, branch)
        if fmt == "csv":
            return _csv(["Ngày", "Số chứng từ", "Diễn giải", "TK", "TK đối ứng", "Đối tượng", "Nợ", "Có", "Dư Nợ", "Dư Có"],
                        [[r["date"], r["no"], r["description"], r["account"], r["contra"], r["partner"], r["debit"],
                          r["credit"], r["bal_d"], r["bal_c"]] for r in d["rows"]], f"so-cai-{acct}-{frm}-{to}.csv")
        return d
    d = reports.partner_balances(ctx.conn, ctx.tid, acct, frm, to, branch)
    if fmt == "csv":
        return _csv(["Mã", "Tên đối tượng", "Dư đầu kỳ Nợ", "Dư đầu kỳ Có", "Phát sinh Nợ", "Phát sinh Có",
                     "Dư cuối kỳ Nợ", "Dư cuối kỳ Có"],
                    [[r["code"], r["name"], r["open_d"], r["open_c"], r["pd"], r["pc"], r["close_d"], r["close_c"]]
                     for r in d["rows"]], f"cong-no-{acct}-{frm}-{to}.csv")
    return d


@route("GET", "/api/items")
def h_items(ctx, m, q, b):
    sql = "SELECT id,code,name,unit,inv_account,active FROM items WHERE tenant_id=?"
    args = [ctx.tid]
    if q.get("q"):
        sql += " AND (name LIKE ? ESCAPE '\\' OR code LIKE ? ESCAPE '\\')"
        args += [ledger._like(q["q"][:100])] * 2
    return [dict(r) for r in ctx.conn.execute(sql + " ORDER BY code LIMIT 3000", args)]


def _item_fields(ctx, b):
    name = need_str(b.get("name"), "Tên hàng", 200)
    unit = need_str(b.get("unit"), "Đơn vị tính", 20, False)
    acc = need_str(b.get("inv_account") or "156", "Tài khoản kho", 10)
    a = ctx.conn.execute("SELECT postable, active FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, acc)).fetchone()
    if not a or not a["postable"] or not a["active"] or not acc.startswith(ledger.INVENTORY_PREFIXES):
        raise ApiError(400, "Tài khoản kho phải là tài khoản chi tiết thuộc nhóm 152, 153, 155 hoặc 156")
    return name, unit, acc


@route("POST", "/api/items", role="accountant")
def h_item_create(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    name, unit, acc = _item_fields(ctx, b)
    _quota(c, "items", ctx.tid, "mã hàng")
    code = need_str(b.get("code"), "Mã hàng", 20, False)
    if code and not CODE_RE.fullmatch(code):
        raise ApiError(400, "Mã hàng chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang")
    try:
        with db.tx(c):
            if not code:
                while True:
                    c.execute("INSERT INTO counters(tenant_id,key,value) VALUES(?,'IHH',1)"
                              " ON CONFLICT(tenant_id,key) DO UPDATE SET value=value+1", (ctx.tid,))
                    n = c.execute("SELECT value FROM counters WHERE tenant_id=? AND key='IHH'", (ctx.tid,)).fetchone()["value"]
                    code = f"HH{n:04d}"
                    if not c.execute("SELECT 1 FROM items WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone():
                        break
            iid = c.execute("INSERT INTO items(tenant_id,code,name,unit,inv_account) VALUES(?,?,?,?,?)",
                            (ctx.tid, code, name, unit, acc)).lastrowid
            aud.audit(c, ctx.tid, ctx.user, "item.create", "item", iid, code)
    except sqlite3.IntegrityError:
        raise ApiError(409, "Mã hàng đã tồn tại")
    return {"id": iid, "code": code}


@route("PUT", "/api/items/([0-9]{1,15})", role="accountant")
def h_item_update(ctx, m, q, b):
    b = _need_body(b)
    iid = int(m.group(1))
    name, unit, acc = _item_fields(ctx, b)
    with db.tx(ctx.conn):
        row = ctx.conn.execute("SELECT inv_account FROM items WHERE id=? AND tenant_id=?", (iid, ctx.tid)).fetchone()
        if not row:
            raise ApiError(404, "Không tìm thấy mã hàng")
        if acc != row["inv_account"] and ctx.conn.execute(
                "SELECT 1 FROM stock_moves WHERE item_id=? LIMIT 1", (iid,)).fetchone():
            raise ApiError(400, "Hàng đã phát sinh nhập xuất kho, không đổi được tài khoản kho")
        ctx.conn.execute("UPDATE items SET name=?, unit=?, inv_account=?, active=? WHERE id=? AND tenant_id=?",
                         (name, unit, acc, 1 if b.get("active", True) else 0, iid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "item.update", "item", iid, "")
    return {"ok": True}


def _months(q):
    from . import inventory
    y, mo = today()[:4], today()[5:7]
    m_from = inventory.need_month(q.get("from_month") or f"{y}-01", "Từ tháng")
    m_to = inventory.need_month(q.get("to_month") or f"{y}-{mo}", "Đến tháng")
    return m_from, m_to


@route("GET", "/api/inventory/summary")
def h_inv_summary(ctx, m, q, b):
    from . import inventory
    m_from, m_to = _months(q)
    d = inventory.summary(ctx.conn, ctx.tid, m_from, m_to)
    if q.get("format") == "csv":
        return _csv(["Mã hàng", "Tên hàng", "ĐVT", "Tài khoản", "Tồn đầu SL", "Tồn đầu GT", "Nhập SL", "Nhập GT",
                     "Xuất SL", "Xuất GT", "Tồn cuối SL", "Tồn cuối GT"],
                    [[r["code"], r["name"], r["unit"], r["inv_account"], r["open_q"], r["open_v"], r["in_q"], r["in_v"],
                      r["out_q"], r["out_v"], r["close_q"], r["close_v"]] for r in d["rows"]],
                    f"nhap-xuat-ton-{m_from}-{m_to}.csv")
    return d


@route("GET", "/api/inventory/card")
def h_inv_card(ctx, m, q, b):
    from . import inventory
    m_from, m_to = _months(q)
    try:
        iid = int(q.get("item") or 0)
    except ValueError:
        raise ApiError(400, "Mã hàng không hợp lệ")
    if not 0 < iid < 2**62:
        raise ApiError(400, "Mã hàng không hợp lệ")
    return inventory.card(ctx.conn, ctx.tid, iid, m_from, m_to)


@route("POST", "/api/inventory/costing", role="accountant")
def h_inv_costing(ctx, m, q, b):
    from . import inventory
    b = _need_body(b)
    m_from = inventory.need_month(b.get("from_month"), "Từ tháng")
    m_to = inventory.need_month(b.get("to_month"), "Đến tháng")
    return inventory.costing(ctx.conn, ctx.user, m_from, m_to)


def _asset_fields(ctx, b):
    from . import inventory
    name = need_str(b.get("name"), "Tên tài sản", 200)
    cost = need_int(b.get("cost"), "Nguyên giá", 1)
    salvage = need_int(b.get("salvage") or 0, "Giá trị thanh lý ước tính", 0)
    if salvage >= cost:
        raise ApiError(400, "Giá trị thanh lý ước tính phải nhỏ hơn nguyên giá")
    life = need_int(b.get("life_months"), "Số tháng sử dụng", 1, 1200)
    start = inventory.need_month(b.get("start_month"), "Tháng bắt đầu khấu hao")
    disposed = b.get("disposed_month") or None
    if disposed:
        disposed = inventory.need_month(disposed, "Tháng thanh lý")
        if disposed < start:
            raise ApiError(400, "Tháng thanh lý không được trước tháng bắt đầu khấu hao")
    accts = {}
    for key, label, ok in (("asset_account", "Tài khoản nguyên giá", lambda c: c.startswith("21") and not c.startswith("214")),
                           ("accum_account", "Tài khoản hao mòn", lambda c: c.startswith("214")),
                           ("expense_account", "Tài khoản chi phí khấu hao", lambda c: c.startswith("6"))):
        code = need_str(b.get(key), label, 10)
        a = ctx.conn.execute("SELECT postable, active FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone()
        if not a or not a["postable"] or not a["active"] or not ok(code):
            raise ApiError(400, f"{label} không hợp lệ")
        accts[key] = code
    return name, cost, salvage, life, start, disposed, accts


@route("GET", "/api/assets")
def h_assets(ctx, m, q, b):
    from . import assets, inventory
    month = inventory.need_month(q.get("month") or today()[:7], "Tháng")
    return assets.schedule(ctx.conn, ctx.tid, month)


@route("POST", "/api/assets", role="accountant")
def h_asset_create(ctx, m, q, b):
    b = _need_body(b)
    from . import assets
    name, cost, salvage, life, start, disposed, ac = _asset_fields(ctx, b)
    _quota(ctx.conn, "fixed_assets", ctx.tid, "tài sản cố định")
    assets.assert_schedule_unlocked(ctx.conn, ctx.tid, None, {"cost": cost, "salvage": salvage, "life_months": life,
                                                              "start_month": start, "disposed_month": disposed})
    code = need_str(b.get("code"), "Mã tài sản", 20)
    if not CODE_RE.fullmatch(code):
        raise ApiError(400, "Mã tài sản chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang")
    try:
        with db.tx(ctx.conn):
            aid = ctx.conn.execute(
                "INSERT INTO fixed_assets(tenant_id,code,name,cost,salvage,life_months,start_month,disposed_month,"
                "asset_account,accum_account,expense_account) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (ctx.tid, code, name, cost, salvage, life, start, disposed, ac["asset_account"], ac["accum_account"],
                 ac["expense_account"])).lastrowid
            aud.audit(ctx.conn, ctx.tid, ctx.user, "asset.create", "asset", aid, f"{code}; {cost}")
    except sqlite3.IntegrityError:
        raise ApiError(409, "Mã tài sản đã tồn tại")
    return {"id": aid}


@route("PUT", "/api/assets/([0-9]{1,15})", role="accountant")
def h_asset_update(ctx, m, q, b):
    b = _need_body(b)
    from . import assets
    aid = int(m.group(1))
    name, cost, salvage, life, start, disposed, ac = _asset_fields(ctx, b)
    with db.tx(ctx.conn):
        old = ctx.conn.execute("SELECT * FROM fixed_assets WHERE id=? AND tenant_id=?", (aid, ctx.tid)).fetchone()
        if not old:
            raise ApiError(404, "Không tìm thấy tài sản")
        assets.assert_schedule_unlocked(ctx.conn, ctx.tid, dict(old), {
            "cost": cost, "salvage": salvage, "life_months": life, "start_month": start, "disposed_month": disposed})
        r = ctx.conn.execute(
            "UPDATE fixed_assets SET name=?,cost=?,salvage=?,life_months=?,start_month=?,disposed_month=?,"
            "asset_account=?,accum_account=?,expense_account=? WHERE id=? AND tenant_id=?",
            (name, cost, salvage, life, start, disposed, ac["asset_account"], ac["accum_account"], ac["expense_account"],
             aid, ctx.tid))
        if r.rowcount == 0:
            raise ApiError(404, "Không tìm thấy tài sản")
        aud.audit(ctx.conn, ctx.tid, ctx.user, "asset.update", "asset", aid, f"{cost}; {life}; {disposed or ''}")
    return {"ok": True}


@route("POST", "/api/assets/depreciation", role="accountant")
def h_asset_depreciation(ctx, m, q, b):
    from . import assets, inventory
    b = _need_body(b)
    return assets.depreciate(ctx.conn, ctx.user, inventory.need_month(b.get("from_month"), "Từ tháng"),
                             inventory.need_month(b.get("to_month"), "Đến tháng"))


@route("GET", "/api/closing/preview", role="accountant")
def h_closing_preview(ctx, m, q, b):
    from . import closing
    frm, to = _period(q)
    lines, profit = closing.compute(ctx.conn, ctx.tid, frm, to)
    return {"from": frm, "to": to, "lines": lines, "profit": profit,
            "skipped": closing.skipped_production_costs(ctx.conn, ctx.tid, frm, to)}


@route("POST", "/api/closing", role="accountant")
def h_closing_run(ctx, m, q, b):
    from . import closing
    b = _need_body(b)
    frm = need_date(b.get("from"), "Từ ngày")
    to = need_date(b.get("to"), "Đến ngày")
    if frm > to:
        raise ApiError(400, "Từ ngày phải trước hoặc bằng đến ngày")
    return closing.run(ctx.conn, ctx.user, frm, to)


@route("GET", "/api/statements/(b01|b02)")
def h_statement(ctx, m, q, b):
    from . import statements
    form = {"b01": "B01-DN", "b02": "B02-DN"}[m.group(1)]
    branch = q.get("branch") or None
    if branch is not None and not CODE_RE.fullmatch(branch):
        raise ApiError(400, "Mã chi nhánh không hợp lệ")
    if form == "B01-DN":
        d = statements.build(ctx.conn, ctx.tid, form, as_of=need_date(q.get("as_of") or today(), "Ngày lập báo cáo"),
                             branch=branch)
        cols = ["Số cuối kỳ", "Số đầu năm"]
    else:
        frm, to = _period(q)
        d = statements.build(ctx.conn, ctx.tid, form, frm=frm, to=to, branch=branch)
        cols = ["Kỳ này", "Kỳ trước"]
    if q.get("format") == "csv":
        rows = [[r["code"], r["name"], "" if r["cur"] is None else r["cur"], "" if r["prev"] is None else r["prev"]]
                for r in d["rows"]]
        stamp = d.get("as_of") or f"{d['from']}-{d['to']}"
        return _csv(["Mã số", "Chỉ tiêu"] + cols, rows, f"{form.lower()}-{stamp}.csv")
    return d


# ===================== cài đặt, người dùng, nhật ký =====================
SETTING_ACCTS = ("cash_account", "bank_account", "receivable", "payable", "vat_in", "vat_out")


@route("GET", "/api/settings")
def h_settings(ctx, m, q, b):
    return _me(ctx.conn, ctx.user)


@route("PUT", "/api/settings", role="owner")
def h_settings_update(ctx, m, q, b):
    b = _need_body(b)
    c = ctx.conn
    changed = []
    with db.tx(c):
        if "tenant" in b:
            t = _need_body(b["tenant"])
            name = need_str(t.get("name"), "Tên doanh nghiệp", 200)
            tax = need_str(t.get("tax_code"), "Mã số thuế", 14, False)
            if tax and not re.fullmatch(r"[0-9]{10}(-[0-9]{3})?|[0-9]{13}", tax):
                raise ApiError(400, "Mã số thuế không đúng định dạng")
            c.execute("UPDATE tenants SET name=?, tax_code=?, address=? WHERE id=?",
                      (name, tax, need_str(t.get("address"), "Địa chỉ", 300, False), ctx.tid))
            changed.append("tenant")
        s = b.get("settings") or {}
        _need_body(s)
        for k, v in s.items():
            if k in SETTING_ACCTS:
                a = c.execute("SELECT postable, active FROM accounts WHERE tenant_id=? AND code=?", (ctx.tid, str(v))).fetchone()
                if not a or not a["postable"] or not a["active"]:
                    raise ApiError(400, f"Tài khoản {v} không hợp lệ cho thiết lập {k}")
                v = str(v)
            elif k == "lock_date":
                v = need_date(v, "Ngày khóa sổ") if v else ""
                old_lock = ledger.get_settings(c, ctx.tid).get("lock_date") or ""
                if old_lock and (not v or v < old_lock):
                    raise ApiError(409, "Mở khóa hoặc lùi ngày khóa sổ phải đi qua \"Yêu cầu mở khóa sổ\" (cần nhập lại mật khẩu, nêu lý do "
                                        "và, nếu doanh nghiệp có từ hai quản trị, cần quản trị khác phê duyệt)")
            elif k == "vat_rates":
                try:
                    rates = sorted({int(x) for x in str(v).split(",") if x.strip() != ""})
                except ValueError:
                    raise ApiError(400, "Thuế suất không hợp lệ")
                if not rates or any(r < 0 or r > 100 for r in rates):
                    raise ApiError(400, "Thuế suất phải từ 0 đến 100")
                v = ",".join(map(str, rates))
            elif k == "vat8_until":
                v = need_date(v, "Ngày hết hiệu lực thuế suất 8 %")
            elif k in ("eps_weighted_shares", "eps_dilutive_shares", "eps_bonus_fund"):
                v = str(need_int(int(v) if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 15 else v,
                                 "Số liệu tính lãi trên cổ phiếu", 0, 10**13))
            else:
                raise ApiError(400, f"Thiết lập không hợp lệ: {k}")
            c.execute("INSERT INTO settings(tenant_id,key,value) VALUES(?,?,?)"
                      " ON CONFLICT(tenant_id,key) DO UPDATE SET value=excluded.value", (ctx.tid, k, v))
            changed.append(f"{k}={v}" if k in ("lock_date", "vat_rates") else k)
        aud.audit(c, ctx.tid, ctx.user, "settings.update", "settings", "", "; ".join(changed))
    return _me(c, ctx.user)


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){1,4}")


def _need_email(v):
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or len(v) > 254 or not v.isascii() or not EMAIL_RE.fullmatch(v.strip()):
        raise ApiError(400, "Địa chỉ email không hợp lệ")
    return v.strip()


@route("GET", "/api/users", role="owner")
def h_users(ctx, m, q, b):
    return [dict(r) for r in ctx.conn.execute(
        "SELECT id,username,full_name,role,email,active,totp_enabled,created_at FROM users WHERE tenant_id=? ORDER BY id",
        (ctx.tid,))]


def _confirm_admin(ctx, b):
    """Thêm hoặc sửa tài khoản Quản trị là thao tác nhạy cảm (quyết định cả việc phê duyệt chéo): bắt buộc nhập lại mật khẩu của người thao tác."""
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    _confirm_password(ctx, row, b.get("admin_password"), "Cần nhập lại mật khẩu của bạn để thêm hoặc sửa tài khoản Quản trị")


@route("POST", "/api/users", role="owner")
def h_user_create(ctx, m, q, b):
    b = _need_body(b)
    username = need_str(b.get("username"), "Tên đăng nhập", 40)
    if not USERNAME_RE.fullmatch(username):
        raise ApiError(400, "Tên đăng nhập 3 đến 40 ký tự: chữ, số, dấu chấm, gạch dưới, gạch ngang")
    role = b.get("role")
    if not isinstance(role, str) or role not in RANK:
        raise ApiError(400, "Vai trò không hợp lệ")
    _quota(ctx.conn, "users", ctx.tid, "người dùng")
    if role == "owner":
        _confirm_admin(ctx, b)
    full_name = need_str(b.get("full_name"), "Họ tên", 100)
    email = _need_email(b.get("email"))
    auth.check_password_policy(b.get("password"), username)
    salt, ph = auth.hash_password(b["password"])
    try:
        with db.tx(ctx.conn):
            uid = ctx.conn.execute(
                "INSERT INTO users(tenant_id,username,full_name,role,email,pw_salt,pw_hash,pw_changed_at,must_change_pw,created_at,owner_since)"
                " VALUES(?,?,?,?,?,?,?,?,1,?,?)",
                (ctx.tid, username, full_name, role, email, salt, ph, now(), now(), now() if role == "owner" else "")).lastrowid
            aud.audit(ctx.conn, ctx.tid, ctx.user, "user.create", "user", uid, f"{username}; {role}")
    except sqlite3.IntegrityError:
        raise ApiError(409, "Tên đăng nhập đã tồn tại")
    return {"id": uid}


@route("PUT", "/api/users/([0-9]{1,15})", role="owner")
def h_user_update(ctx, m, q, b):
    b = _need_body(b)
    uid, c = int(m.group(1)), ctx.conn
    if uid == ctx.user["id"]:
        raise ApiError(400, "Không thể đổi vai trò hoặc khoá chính tài khoản đang đăng nhập")
    pre = c.execute("SELECT role FROM users WHERE id=? AND tenant_id=?", (uid, ctx.tid)).fetchone()
    if pre and (pre["role"] == "owner" or b.get("role") == "owner"):
        _confirm_admin(ctx, b)        # đụng tới tài khoản Quản trị: nhập lại mật khẩu
    with db.tx(c):
        u = c.execute("SELECT * FROM users WHERE id=? AND tenant_id=?", (uid, ctx.tid)).fetchone()
        if not u:
            raise ApiError(404, "Không tìm thấy người dùng")
        role = b.get("role", u["role"])
        if not isinstance(role, str) or role not in RANK:
            raise ApiError(400, "Vai trò không hợp lệ")
        active = 1 if b.get("active", u["active"]) else 0
        full_name = need_str(b.get("full_name", u["full_name"]), "Họ tên", 100)
        email = _need_email(b["email"]) if "email" in b else u["email"]
        c.execute("UPDATE users SET role=?, active=?, full_name=?, email=? WHERE id=?", (role, active, full_name, email, uid))
        if role == "owner" and u["role"] != "owner":
            c.execute("UPDATE users SET owner_since=? WHERE id=?", (now(), uid))
        notes = [f"role={role}", f"active={active}"]
        kill = role != u["role"] or not active
        if b.get("reset_password"):
            auth.check_password_policy(b["reset_password"], u["username"])
            salt, ph = auth.hash_password(b["reset_password"])
            c.execute("UPDATE users SET pw_salt=?, pw_hash=?, pw_changed_at=?, must_change_pw=1 WHERE id=?",
                      (salt, ph, now(), uid))
            notes.append("reset_password"); kill = True
        if b.get("reset_totp"):
            c.execute("UPDATE users SET totp_enabled=0, totp_secret=NULL WHERE id=?", (uid,))
            c.execute("DELETE FROM totp_recovery WHERE user_id=?", (uid,))
            notes.append("reset_totp"); kill = True
        if kill:
            auth.drop_user_sessions(c, uid)
        aud.audit(c, ctx.tid, ctx.user, "user.update", "user", uid, "; ".join(notes))
    return {"ok": True}


@route("GET", "/api/audit", role="owner")
def h_audit(ctx, m, q, b):
    limit, offset = _paging(q)
    return [dict(r) for r in ctx.conn.execute(
        "SELECT id,username,action,entity,entity_id,detail,at FROM audit_log WHERE tenant_id=?"
        " ORDER BY id DESC LIMIT ? OFFSET ?", (ctx.tid, limit, offset))]


@route("GET", "/api/audit/verify", role="owner")
def h_audit_verify(ctx, m, q, b):
    seq, h = q.get("expect_seq"), q.get("expect_hash")
    if seq is not None:
        if not re.fullmatch(r"[0-9]{1,12}", seq) or not re.fullmatch(r"[0-9a-f]{64}", h or ""):
            raise ApiError(400, "Mốc đối chiếu không hợp lệ (cần số thứ tự và mã băm 64 ký tự hex)")
        seq = int(seq)
    return aud.verify_chain(ctx.conn, ctx.tid, seq, h)


# ===================== HTTP =====================
from . import modules as _modules  # noqa: E402

from . import bundle as _bundle  # noqa: E402
from .bundle import MODULE_PRELUDE  # noqa: E402,F401  (giữ tên cũ cho mã đã tham chiếu)

_modules.load_all()   # nạp các mô-đun mở rộng (app/modules/mod_*.py): đăng ký API, bảng, loại chứng từ


SAFE_INT = 2**53 - 1
# (mẫu đường dẫn, số lần tối đa, cửa sổ giây); giới hạn nhỏ hơn 100 áp cho thao tác ghi (POST, PUT, DELETE), từ 100 trở lên cho thao tác đọc
HEAVY = [
    (re.compile(r"/api/(closing|inventory/costing|assets/depreciation|fx/revalue|period/rollover)"), 30, 600),
    (re.compile(r"/api/(statements|reports)/[a-z0-9]+"), 200, 60),
]


def _check_safe_ints(obj):
    """Trình duyệt đọc số JSON bằng số thực 64 bit: số nguyên vượt 2^53 - 1 sẽ hiển thị sai (lẳng lặng). Từ chối thay vì trả số sai."""
    stack = [obj]
    n = 0
    while stack:
        x = stack.pop()
        n += 1
        if n > 2_000_000:
            return
        if isinstance(x, bool):
            continue
        if isinstance(x, int):
            if abs(x) > SAFE_INT:
                raise ApiError(422, "Có số liệu vượt giới hạn hiển thị chính xác (9.007.199.254.740.991). Hãy chia nhỏ kỳ báo cáo hoặc kiểm tra dữ liệu nhập.")
        elif isinstance(x, dict):
            stack.extend(x.values())
        elif isinstance(x, (list, tuple)):
            stack.extend(x)


class Handler(BaseHTTPRequestHandler):
    server_version = "KeToan"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 20

    READ_DEADLINE = 30   # giây: từ lúc bắt đầu chờ yêu cầu đến khi nhận đủ tiêu đề và thân (chống giữ kết nối bằng cách gửi chậm từng byte)

    def handle_one_request(self):
        t = threading.Timer(self.READ_DEADLINE, self._deadline_abort)
        t.daemon = True
        self._deadline = t
        t.start()
        try:
            super().handle_one_request()
        finally:
            t.cancel()

    def _deadline_abort(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        if self.server.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), (fmt % args).split("?")[0]))

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_PUT(self): self._dispatch("PUT")
    def do_DELETE(self): self._dispatch("DELETE")
    def do_HEAD(self): self._dispatch("HEAD")
    def do_OPTIONS(self): self._dispatch("OPTIONS")

    def _send(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SEC_HEADERS.items():
            self.send_header(k, v)
        if self.server.tls:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status, obj, extra=None):
        h = {"Cache-Control": "no-store"}
        h.update(extra or {})
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", h)

    def _bad_framing(self, status, message):
        self.close_connection = True  # không tin được ranh giới yêu cầu kế tiếp trên kết nối này
        raise ApiError(status, message)

    def _read_raw(self):
        """Đọc trọn thân yêu cầu của MỌI phương thức để kết nối keep-alive không bị lệch đồng bộ (request smuggling)."""
        if self.headers.get("Transfer-Encoding") is not None:
            self._bad_framing(400, "Không hỗ trợ Transfer-Encoding")
        values = self.headers.get_all("Content-Length") or []
        if len({v.strip() for v in values}) > 1:
            self._bad_framing(400, "Content-Length không nhất quán")
        if not values:
            return b""
        v = values[0].strip()
        if not re.fullmatch(r"[0-9]{1,10}", v):
            self._bad_framing(400, "Content-Length không hợp lệ")
        length = int(v)
        if length > MAX_BODY:
            self._bad_framing(413, "Dữ liệu gửi lên quá lớn")
        return self.rfile.read(length) if length else b""

    def _parse_json(self, raw):
        if not raw:
            return {}
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            raise ApiError(415, "Chỉ chấp nhận application/json")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise ApiError(400, "JSON không hợp lệ")

    def _dispatch(self, method):
        try:
            raw = self._read_raw()
            self._deadline.cancel()   # đã nhận đủ yêu cầu: không cắt khi xử lý lâu
            if len(self.path) > 4096:
                raise ApiError(414, "Địa chỉ quá dài")
            parsed = urlparse(self.path)
            path = parsed.path
            if method in ("HEAD", "OPTIONS"):
                self._send(405, b"", "text/plain")
            elif path.startswith("/api/"):
                self._api(method, path, parsed.query, raw)
            elif method == "GET" and self.server.serve_static:
                self._static(path)
            elif method == "GET":     # chế độ chỉ API: backend không phục vụ giao diện, mọi đường dẫn ngoài /api/ là 404
                raise ApiError(404, "Không tìm thấy")
            else:
                self._send(405, b"", "text/plain")
        except ApiError as e:
            self._json(e.status, {"error": e.message})
        except (ConnectionError, TimeoutError, ssl.SSLError):
            self.close_connection = True
        except Exception:  # lỗi không lường trước: ghi log, trả 500 chung, không để lộ chi tiết
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            try:
                self._json(500, {"error": "Lỗi hệ thống. Vui lòng thử lại hoặc liên hệ quản trị."})
            except Exception:
                pass

    def _modules_js(self):
        """Gộp giao diện của các mô-đun (static/modules/*.js, tên tệp trong danh sách trắng) thành một tệp /modules.js.
        Mỗi mô-đun được bọc trong hàm riêng; các hàm tiện ích của app.js (window.KETOAN, nạp sau) có sẵn dưới dạng biến cục bộ."""
        self._send(200, _bundle.modules_js(STATIC), "text/javascript; charset=utf-8", {"Cache-Control": "no-cache"})

    def _static(self, path):
        if path == "/modules.js":
            return self._modules_js()
        name = "index.html" if path in ("/", "") else path[1:]
        # Danh sách trắng tên tệp phẳng: loại mọi đường dẫn con, ký tự đặc biệt, luồng dữ liệu NTFS (:), tên thiết bị
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}", name) or name.endswith("."):   # Windows bỏ dấu chấm cuối
            return self._send(404, "Không tìm thấy".encode("utf-8"), "text/plain; charset=utf-8")
        full = os.path.join(STATIC, name)
        try:
            ok = os.path.isfile(full) and os.path.realpath(full).startswith(os.path.realpath(STATIC) + os.sep)
        except (OSError, ValueError):
            ok = False
        if not ok:
            return self._send(404, "Không tìm thấy".encode("utf-8"), "text/plain; charset=utf-8")
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}.get(
            os.path.splitext(full)[1].lower(), "application/octet-stream")
        with open(full, "rb") as f:
            data = f.read()
        self._send(200, data, ctype, {"Cache-Control": "no-cache"})

    def _client_ip(self):
        """Chỉ tin X-Forwarded-For khi chạy sau reverse proxy TLS (lấy giá trị proxy thêm vào cuối)."""
        if self.server.trust_proxy and (not self.server.proxy_ips or self.client_address[0] in self.server.proxy_ips):
            xff = self.headers.get_all("X-Forwarded-For")      # proxy có thể thêm dòng riêng: lấy phần tử cuối của toàn bộ giá trị
            if xff:
                return ",".join(xff).split(",")[-1].strip()[:45] or self.client_address[0]
        return self.client_address[0]

    def _csrf_ok(self):
        if self.headers.get("X-Requested-With") != "ketoan-web":
            return False
        origin = self.headers.get("Origin")
        if origin:
            host = urlparse(origin).netloc
            if host.lower() != (self.headers.get("Host") or "").lower():
                return False
        return True

    def _token(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            c = SimpleCookie()
            c.load(raw)
            name = self.server.cookie_name
            return c[name].value if name in c else None
        except Exception:
            return None

    def _api(self, method, path, query, raw):
        ip = self._client_ip()
        if not self.server.limiter.hit(f"api:{ip}", 600, 60):
            raise ApiError(429, "Quá nhiều yêu cầu, vui lòng thử lại sau")
        if path.startswith("/api/_ch/"):
            return self._channel_api(method, path, raw, ip)
        if self.server.app_enc == "required" and path != "/api/health":
            raise ApiError(426, "Máy chủ yêu cầu kết nối mã hóa tầng ứng dụng. Hãy tải lại trang bằng trình duyệt được hỗ trợ (HTTPS hoặc localhost).")
        body = self._parse_json(raw) if method in ("POST", "PUT") else None
        result, cookie = self._exec(method, path, query, body, self._token(), ip, None, method == "GET" or self._csrf_ok())
        self._reply(result, cookie)

    def _reply(self, result, cookie):
        extra = self._cookie_header(cookie)
        if isinstance(result, Raw):
            extra.update({"Cache-Control": "no-store",
                          "Content-Disposition": f'attachment; filename="{result.filename or "export.csv"}"'})
            return self._send(200, result.body, result.ctype, extra)
        self._json(200, result, extra)

    def _cookie_header(self, cookie):
        if cookie is None:
            return {}
        val, age = cookie
        flags = f"{self.server.cookie_name}={val}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"
        if self.server.secure_cookie:
            flags += "; Secure"
        return {"Set-Cookie": flags}

    def _exec(self, method, path, query, body, token, ip, chan_id, csrf_ok):
        """Thực thi một lệnh gọi API (đã giải mã nếu đi qua kênh bảo mật). Trả về (kết quả, cookie cần đặt)."""
        matches = [(r, fn, role, pub, pwok) for (mt, r, fn, role, pub, pwok) in ROUTES if r.fullmatch(path) and mt == method]
        if not matches:
            if any(r.fullmatch(path) for (_, r, *_x) in ROUTES):
                raise ApiError(405, "Phương thức không được hỗ trợ")
            raise ApiError(404, "Không tìm thấy")
        rx, fn, role, public, pw_ok = matches[0]
        if method != "GET" and not csrf_ok:
            raise ApiError(403, "Yêu cầu bị từ chối (kiểm tra nguồn gốc)")
        conn = db.connect(self.server.db_path)
        try:
            user = None if public else auth.user_for_token(conn, token, chan_id)
            if not public:
                if not user:
                    raise ApiError(401, "Chưa đăng nhập hoặc phiên đã hết hạn")
                if RANK[user["role"]] < RANK[role]:
                    raise ApiError(403, "Bạn không có quyền thực hiện thao tác này")
                if user["must_change_pw"] and not pw_ok:
                    raise ApiError(403, "Vui lòng đổi mật khẩu trước khi tiếp tục")
            else:
                user = auth.user_for_token(conn, token, chan_id) if token else None
            ctx = Ctx(conn, user, token, ip, self.server)
            ctx.channel_id = chan_id
            if user is not None:
                for rx_h, limit, window in HEAVY:
                    if rx_h.fullmatch(path) and (method != "GET") == (limit < 100):
                        if not self.server.limiter.hit(f"heavy:{user['tenant_id']}:{rx_h.pattern}", limit, window):
                            raise ApiError(429, "Thao tác nặng được gọi quá nhiều lần trong thời gian ngắn, vui lòng thử lại sau ít phút")
            qs = {k: v[0] for k, v in parse_qs(query, keep_blank_values=False).items()}
            try:
                result = fn(ctx, rx.fullmatch(path), qs, body)
            except sqlite3.IntegrityError:
                raise ApiError(409, "Dữ liệu trùng hoặc vi phạm ràng buộc")
            except (TypeError, OverflowError, AttributeError):
                # Kiểu dữ liệu hoặc số ngoài dự kiến do đầu vào của máy khách: ghi log và trả 400 thay vì 500.
                traceback.print_exc(file=sys.stderr)
                raise ApiError(400, "Dữ liệu gửi lên không hợp lệ")
            if not isinstance(result, Raw):
                _check_safe_ints(result)
            return result, ctx.cookie
        except ApiError:
            raise
        except Exception:
            traceback.print_exc(file=sys.stderr)
            raise ApiError(500, "Lỗi hệ thống. Vui lòng thử lại hoặc liên hệ quản trị.")
        finally:
            conn.close()

    # ---- kênh mã hóa tầng ứng dụng (xem app/channel.py) ----
    def _channel_api(self, method, path, raw, ip):
        srv = self.server
        nostore = {"Cache-Control": "no-store"}
        if path == "/api/_ch/info" and method == "GET":
            if srv.channels is None:
                return self._json(200, {"mode": "off", "available": channel.AVAILABLE}, nostore)
            return self._json(200, {"mode": srv.app_enc, "available": True,
                                    "fp": srv.channels.identity.pretty_fingerprint()}, nostore)
        if srv.channels is None:
            raise ApiError(404, "Không tìm thấy")
        if path == "/api/_ch/open" and method == "POST":
            if not srv.limiter.hit(f"chopen:{ip}", 120, 3600):
                raise ApiError(429, "Quá nhiều yêu cầu thiết lập kênh, vui lòng thử lại sau")
            b = self._parse_json(raw)
            if not isinstance(b, dict):
                raise ApiError(400, "Dữ liệu không hợp lệ")
            try:
                return self._json(200, srv.channels.open(b.get("cpub"), b.get("cn")), nostore)
            except channel.ChannelError as e:
                raise ApiError(e.status, e.message)
        if path == "/api/_ch/call" and method == "POST":
            return self._channel_call(raw, ip)
        raise ApiError(404, "Không tìm thấy")

    def _channel_call(self, raw, ip):
        srv = self.server
        nostore = {"Cache-Control": "no-store"}
        cid = self.headers.get("X-Ketoan-Channel") or ""
        ch = srv.channels.get(cid)
        if ch is None:
            return self._json(409, {"error": "Kênh mã hóa đã hết hạn, đang thiết lập lại", "channel": "expired"}, nostore)
        b = self._parse_json(raw)
        if not isinstance(b, dict):
            raise ApiError(400, "Dữ liệu không hợp lệ")
        try:
            inner, iv = srv.channels.decrypt(ch, b.get("iv"), b.get("d"))
        except channel.ChannelError as e:
            return self._json(e.status, {"error": e.message, "channel": e.code or "error"}, nostore)
        method, p = inner.get("m"), inner.get("p")
        cookie = None
        try:
            if method not in ("GET", "POST", "PUT", "DELETE") or not isinstance(p, str) or len(p) > 4096 \
                    or not p.startswith("/api/") or p.startswith("/api/_ch/"):
                raise ApiError(400, "Yêu cầu bên trong kênh không hợp lệ")
            parsed = urlparse(p)
            body = inner.get("b") if method in ("POST", "PUT") else None
            if method in ("POST", "PUT") and body is None:
                body = {}
            result, cookie = self._exec(method, parsed.path, parsed.query, body, self._token(), ip, cid, True)
            payload = channel.raw_to_json(result) if isinstance(result, Raw) else {"k": "json", "d": result}
            payload["s"] = 200
        except ApiError as e:
            payload = {"k": "json", "d": {"error": e.message}, "s": e.status}
        iv_out, data = srv.channels.encrypt(ch, iv, payload)
        self._json(200, {"iv": iv_out, "d": data}, self._cookie_header(cookie))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows: SO_REUSEADDR cho phép tiến trình khác bind trùng cổng đang nghe (chiếm kết nối), nên chỉ bật ở hệ điều hành khác
    allow_reuse_address = os.name != "nt"
    request_queue_size = 64
    max_connections = 256   # trần số kết nối đồng thời, vượt thì đóng ngay thay vì tạo thêm luồng

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_connections)
        self._ip_lock, self._ip_count = threading.Lock(), {}
        super().__init__(*args, **kwargs)

    serve_static = True     # False: chế độ chỉ API (bản tách riêng)
    proxy_ips = frozenset() # rỗng: tin X-Forwarded-For từ mọi nguồn khi trust_proxy; có giá trị: chỉ tin từ các địa chỉ này
    max_per_ip = 64         # trần kết nối đồng thời từ một địa chỉ (không áp khi chạy sau proxy vì mọi kết nối đến từ proxy)

    def process_request(self, request, client_address):
        ip = client_address[0]
        with self._ip_lock:
            per_ip = self._ip_count.get(ip, 0)
            from_proxy = getattr(self, "trust_proxy", False) and (not self.proxy_ips or ip in self.proxy_ips)
            over = not from_proxy and per_ip >= self.max_per_ip
            if not over:
                self._ip_count[ip] = per_ip + 1
        if over or not self._slots.acquire(blocking=False):
            if not over:
                with self._ip_lock:
                    self._ip_count[ip] -= 1
            try:
                self.shutdown_request(request)
            except Exception:
                pass
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()
            with self._ip_lock:
                n = self._ip_count.get(client_address[0], 1) - 1
                if n <= 0:
                    self._ip_count.pop(client_address[0], None)
                else:
                    self._ip_count[client_address[0]] = n

    def handle_error(self, request, client_address):
        # Máy khách ngắt kết nối, hết thời gian chờ hoặc bắt tay TLS lỗi là chuyện bình thường, không ghi traceback.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


def make_server(db_path, host="127.0.0.1", port=8080, open_registration=False,
                certfile=None, keyfile=None, verbose=False, behind_tls_proxy=False, app_encryption="off", api_only=False,
                trust_proxy=False, proxy_ips=None):
    if app_encryption not in channel.MODES:
        raise ValueError("app_encryption phải là off, optional hoặc required")
    if app_encryption != "off" and not channel.AVAILABLE:
        if app_encryption == "required":
            raise RuntimeError("Chế độ mã hóa tầng ứng dụng bắt buộc cần thư viện cryptography (pip install cryptography)")
        sys.stderr.write("CẢNH BÁO: chưa cài thư viện cryptography nên tắt mã hóa tầng ứng dụng (pip install cryptography).\n")
        app_encryption = "off"
    db.init(db_path)
    srv = Server((host, port), Handler)
    srv.serve_static = not api_only
    srv.trust_proxy = bool(behind_tls_proxy or trust_proxy)
    srv.proxy_ips = frozenset(proxy_ips or ())
    fk_path = None if db_path == ":memory:" else os.path.join(os.path.dirname(os.path.abspath(db_path)), "field.key")
    srv.fieldkey = fieldcrypt.FieldKey(fk_path)    # mã hóa khóa TOTP khi lưu
    srv.mailer = mailer.from_env()                 # gửi thư đặt lại mật khẩu; None nếu chưa cấu hình SMTP
    srv.app_enc = app_encryption
    srv.channels = None
    if app_encryption != "off":
        key_path = None if db_path == ":memory:" else os.path.join(os.path.dirname(os.path.abspath(db_path)), "channel.key")
        srv.channels = channel.Registry(channel.Identity.load(key_path))
    srv.db_path = db_path
    srv.open_registration = open_registration
    srv.verbose = verbose
    srv.limiter = Limiter()
    has_tls = bool(certfile and keyfile)
    srv.tls = has_tls or bool(behind_tls_proxy)  # quyết định cờ Secure của cookie và tiêu đề HSTS (--trust-proxy không có TLS thì không bật)
    srv.secure_cookie = srv.tls
    # Tiền tố __Host- buộc cookie phải Secure, Path=/, không có Domain: chặn ứng dụng khác cùng máy ghi đè cookie phiên.
    srv.cookie_name = "__Host-" + COOKIE if srv.secure_cookie else COOKIE
    if has_tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    return srv