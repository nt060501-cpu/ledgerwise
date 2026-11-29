"""Tài khoản và kiểm soát nhạy cảm: đặt lại mật khẩu qua email, yêu cầu mở khóa sổ có phê duyệt chéo."""
import hashlib
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

from .. import audit as aud
from .. import auth, db, ledger
from ..util import ApiError, need_date, need_int, need_str, now
from ..web import need_body, route

RESET_TTL = 1800            # liên kết đặt lại mật khẩu có hiệu lực 30 phút
UNLOCK_TTL_HOURS = 24       # yêu cầu mở khóa sổ chờ phê duyệt tối đa 24 giờ
GENERIC_RESET = {"ok": True, "message": "Nếu tên đăng nhập có địa chỉ email đã đăng ký, một liên kết đặt lại mật khẩu (hiệu lực 30 phút) đã được gửi."}


def _th(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


# ---------------------------------------------------------------- tùy chọn công khai
@route("GET", "/api/auth/options", public=True)
def h_auth_options(ctx, m, q, b):
    return {"password_reset": ctx.srv.mailer is not None}


# ---------------------------------------------------------------- đặt lại mật khẩu
def _send_reset(mailer, to, token, username):
    link = f"{mailer.base_url}/#/reset?token={token}"
    body = (f"Xin chào,\n\nCó yêu cầu đặt lại mật khẩu cho tài khoản \"{username}\". Mở liên kết sau trong 30 phút để đặt mật khẩu mới:\n\n{link}\n\n"
            "Nếu bạn không yêu cầu, hãy bỏ qua thư này; mật khẩu hiện tại vẫn giữ nguyên. Không chuyển tiếp thư này cho ai.\n")
    try:
        mailer.send(to, "Đặt lại mật khẩu phần mềm kế toán", body)
    except Exception:
        import sys
        import traceback
        traceback.print_exc(file=sys.stderr)


@route("POST", "/api/password-reset/request", public=True)
def h_reset_request(ctx, m, q, b):
    t0 = time.perf_counter()
    try:
        return _reset_request(ctx, b)
    finally:                          # thời gian phản hồi không đổi dù tài khoản có tồn tại hay không
        rest = 0.06 - (time.perf_counter() - t0)
        if rest > 0:
            time.sleep(rest)


def _reset_request(ctx, b):
    if ctx.srv.mailer is None:
        raise ApiError(404, "Tính năng đặt lại mật khẩu qua email chưa được bật")
    b = need_body(b)
    username = b.get("username")
    if not isinstance(username, str) or not username or len(username) > 40 or not username.isascii():
        return GENERIC_RESET
    lim = ctx.srv.limiter
    if not lim.hit(f"pwreset:ip:{ctx.ip}", 10, 3600) or not lim.hit(f"pwreset:u:{username.lower()}", 3, 3600):
        raise ApiError(429, "Quá nhiều yêu cầu đặt lại mật khẩu, vui lòng thử lại sau")
    row = ctx.conn.execute("SELECT id, tenant_id, username, email FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if row and row["email"]:
        token = secrets.token_urlsafe(32)
        with db.tx(ctx.conn):
            ctx.conn.execute("DELETE FROM password_resets WHERE expires_at < ?", (int(time.time()),))
            # giữ tối đa 4 liên kết còn hiệu lực: người khác gửi yêu cầu dồn dập không làm mất liên kết của chủ tài khoản (giới hạn 3 yêu cầu mỗi giờ mỗi tên)
            ctx.conn.execute("DELETE FROM password_resets WHERE user_id=? AND rowid NOT IN"
                             " (SELECT rowid FROM password_resets WHERE user_id=? ORDER BY rowid DESC LIMIT 4)", (row["id"], row["id"]))
            ctx.conn.execute("INSERT INTO password_resets(token_hash,user_id,expires_at) VALUES(?,?,?)",
                             (_th(token), row["id"], int(time.time()) + RESET_TTL))
            aud.audit(ctx.conn, row["tenant_id"], {"id": row["id"], "username": row["username"]}, "auth.reset_requested", "user", row["id"], "")
        # gửi ở luồng riêng để thời gian phản hồi không cho biết tài khoản có tồn tại hay không
        threading.Thread(target=_send_reset, args=(ctx.srv.mailer, row["email"], token, row["username"]), daemon=True).start()
    return GENERIC_RESET


@route("POST", "/api/password-reset/confirm", public=True)
def h_reset_confirm(ctx, m, q, b):
    if ctx.srv.mailer is None:
        raise ApiError(404, "Tính năng đặt lại mật khẩu qua email chưa được bật")
    b = need_body(b)
    bad = ApiError(400, "Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn")
    if not ctx.srv.limiter.hit(f"pwreset:confirm:{ctx.ip}", 20, 3600):
        raise ApiError(429, "Quá nhiều lần thử, vui lòng thử lại sau")
    token, new = b.get("token"), b.get("new_password")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", token):
        raise bad
    c = ctx.conn
    r = c.execute("SELECT pr.token_hash, pr.used, pr.expires_at, u.* FROM password_resets pr JOIN users u ON u.id=pr.user_id"
                  " WHERE pr.token_hash=?", (_th(token),)).fetchone()
    if not r or r["used"] or r["expires_at"] < int(time.time()) or not r["active"]:
        raise bad
    ukey = f"u:{r['username'].lower()}"
    auth.check_password_policy(new, r["username"])    # kiểm tra mật khẩu mới TRƯỚC khi tiêu hao mã OTP, mã khôi phục
    if r["totp_enabled"]:   # đặt lại mật khẩu không được vòng qua yếu tố thứ hai
        code = b.get("otp")
        if not code:
            raise ApiError(401, "otp_required")
        auth.begin_attempt(c, ukey)
        if isinstance(code, str) and auth.RECOVERY_RE.fullmatch(code.strip().upper()):
            ok = auth.use_recovery_code(c, r["id"], code)
        else:
            step = auth.verify_totp(ctx.srv.fieldkey.dec(r["totp_secret"]), code, r["totp_last_step"])
            ok = step is not None and c.execute("UPDATE users SET totp_last_step=? WHERE id=? AND totp_last_step<?",
                                                (step, r["id"], step)).rowcount == 1
        if not ok:
            raise ApiError(400, "Mã xác thực hoặc mã khôi phục không đúng")
    salt, ph = auth.hash_password(new)
    with db.tx(c):
        won = c.execute("UPDATE password_resets SET used=1 WHERE token_hash=? AND used=0", (r["token_hash"],))
        if won.rowcount == 0:      # hai yêu cầu song song cùng liên kết: chỉ một yêu cầu thắng
            raise bad
        c.execute("UPDATE users SET pw_salt=?, pw_hash=?, pw_changed_at=?, must_change_pw=0 WHERE id=?", (salt, ph, now(), r["id"]))
        auth.drop_user_sessions(c, r["id"])
        auth.clear_failures(c, ukey)
        aud.audit(c, r["tenant_id"], {"id": r["id"], "username": r["username"]}, "auth.reset_done", "user", r["id"], "")
    return {"ok": True}


# ---------------------------------------------------------------- mở khóa sổ có phê duyệt
OWNER_SEASON_HOURS = 24      # tài khoản mới thành Quản trị phải đủ 24 giờ mới được tính là người phê duyệt


def _cutoff():
    return (datetime.now() - timedelta(hours=OWNER_SEASON_HOURS)).isoformat(timespec="seconds")


def _owner_count(conn, tid):
    """Số Quản trị đủ điều kiện phê duyệt (đang dùng, đã là Quản trị tối thiểu 24 giờ hoặc có từ trước khi có cột thời điểm)."""
    return conn.execute("SELECT COUNT(*) AS n FROM users WHERE tenant_id=? AND role='owner' AND active=1"
                        " AND (owner_since='' OR owner_since<=?)", (tid, _cutoff())).fetchone()["n"]


def _is_eligible(conn, uid):
    return conn.execute("SELECT 1 FROM users WHERE id=? AND role='owner' AND active=1 AND (owner_since='' OR owner_since<=?)",
                        (uid, _cutoff())).fetchone() is not None


def _check_pw(ctx, password):
    row = ctx.conn.execute("SELECT * FROM users WHERE id=?", (ctx.user["id"],)).fetchone()
    if not isinstance(password, str) or len(password) > 128 or not auth.verify_password_limited(
            ctx.conn, row["id"], password, row["pw_salt"], row["pw_hash"]):
        raise ApiError(400, "Mật khẩu không đúng")


def _apply_unlock(conn, tid, new_date):
    conn.execute("INSERT INTO settings(tenant_id,key,value) VALUES(?,?,?)"
                 " ON CONFLICT(tenant_id,key) DO UPDATE SET value=excluded.value", (tid, "lock_date", new_date))


def _row(r):
    return {k: r[k] for k in ("id", "requested_by", "new_lock_date", "old_lock_date", "reason", "status", "decided_by", "created_at", "decided_at")}


@route("GET", "/api/settings/unlock-requests", role="owner")
def h_unlock_list(ctx, m, q, b):
    rows = ctx.conn.execute(
        "SELECT r.*, u.username AS requester, d.username AS decider FROM unlock_requests r JOIN users u ON u.id=r.requested_by"
        " LEFT JOIN users d ON d.id=r.decided_by WHERE r.tenant_id=? ORDER BY r.id DESC LIMIT 50", (ctx.tid,)).fetchall()
    return {"lock_date": ledger.get_settings(ctx.conn, ctx.tid).get("lock_date") or "", "owners": _owner_count(ctx.conn, ctx.tid),
            "requests": [{**_row(r), "requester": r["requester"], "decider": r["decider"]} for r in rows]}


@route("POST", "/api/settings/unlock-request", role="owner")
def h_unlock_request(ctx, m, q, b):
    b = need_body(b)
    c = ctx.conn
    reason = need_str(b.get("reason"), "Lý do mở khóa", 300)
    if len(reason) < 10:
        raise ApiError(400, "Lý do mở khóa sổ cần ít nhất 10 ký tự")
    new = need_date(b["new_lock_date"], "Ngày khóa sổ mới") if b.get("new_lock_date") else ""
    _check_pw(ctx, b.get("password"))
    with db.tx(c):
        old = ledger.get_settings(c, ctx.tid).get("lock_date") or ""
        if not old:
            raise ApiError(400, "Chưa khóa sổ nên không cần mở khóa")
        if new and new >= old:
            raise ApiError(400, "Ngày khóa sổ mới phải trước ngày khóa hiện tại (muốn khóa thêm, sửa trong Cài đặt)")
        if _owner_count(c, ctx.tid) < 2:      # chỉ một quản trị: thực hiện ngay, đã nhập lại mật khẩu, có lý do, ghi nhật ký
            c.execute("INSERT INTO unlock_requests(tenant_id,requested_by,new_lock_date,old_lock_date,reason,status,decided_by,created_at,decided_at)"
                      " VALUES(?,?,?,?,?,'approved',?,?,?)", (ctx.tid, ctx.user["id"], new, old, reason, ctx.user["id"], now(), now()))
            _apply_unlock(c, ctx.tid, new)
            aud.audit(c, ctx.tid, ctx.user, "settings.unlock", "settings", "", f"{old} -> {new or 'mở hoàn toàn'}; {reason[:150]}")
            return {"status": "approved", "lock_date": new}
        c.execute("UPDATE unlock_requests SET status='cancelled', decided_at=? WHERE tenant_id=? AND requested_by=? AND status='pending'",
                  (now(), ctx.tid, ctx.user["id"]))
        rid = c.execute("INSERT INTO unlock_requests(tenant_id,requested_by,new_lock_date,old_lock_date,reason,status,created_at)"
                        " VALUES(?,?,?,?,?,'pending',?)", (ctx.tid, ctx.user["id"], new, old, reason, now())).lastrowid
        aud.audit(c, ctx.tid, ctx.user, "settings.unlock_request", "unlock_request", rid, f"{old} -> {new or 'mở hoàn toàn'}; {reason[:150]}")
    return {"status": "pending", "id": rid}


@route("POST", "/api/settings/unlock-request/([0-9]{1,15})/(approve|reject|cancel)", role="owner")
def h_unlock_decide(ctx, m, q, b):
    b = need_body(b)
    rid, action, c = int(m.group(1)), m.group(2), ctx.conn
    if action == "approve":
        _check_pw(ctx, b.get("password"))
    late = False
    with db.tx(c):
        r = c.execute("SELECT * FROM unlock_requests WHERE id=? AND tenant_id=?", (rid, ctx.tid)).fetchone()
        if not r:
            raise ApiError(404, "Không tìm thấy yêu cầu")
        if r["status"] != "pending":
            raise ApiError(409, "Yêu cầu đã được xử lý")
        if action == "cancel":
            if r["requested_by"] != ctx.user["id"]:
                raise ApiError(403, "Chỉ người lập yêu cầu mới được hủy")
            status = "cancelled"
        elif action == "reject":
            status = "rejected"
        else:
            if r["requested_by"] == ctx.user["id"]:
                raise ApiError(403, "Người lập yêu cầu không được tự phê duyệt")
            if not _is_eligible(c, ctx.user["id"]):
                raise ApiError(403, "Tài khoản Quản trị mới được thêm dưới 24 giờ chưa được phê duyệt mở khóa sổ")
            created = datetime.fromisoformat(r["created_at"])
            if datetime.now() - created > timedelta(hours=UNLOCK_TTL_HOURS):
                c.execute("UPDATE unlock_requests SET status='cancelled', decided_at=? WHERE id=?", (now(), rid))
                late = True      # lưu việc hủy rồi mới báo lỗi (ném lỗi trong giao dịch sẽ hoàn tác)
            else:
                current = ledger.get_settings(c, ctx.tid).get("lock_date") or ""
                if current != r["old_lock_date"]:
                    raise ApiError(409, "Ngày khóa sổ đã thay đổi kể từ khi lập yêu cầu, hãy lập yêu cầu mới")
                _apply_unlock(c, ctx.tid, r["new_lock_date"])
                status = "approved"
        if not late:
            c.execute("UPDATE unlock_requests SET status=?, decided_by=?, decided_at=? WHERE id=?", (status, ctx.user["id"], now(), rid))
            aud.audit(c, ctx.tid, ctx.user, "settings.unlock_" + action, "unlock_request", rid,
                      f"{r['old_lock_date']} -> {r['new_lock_date'] or 'mở hoàn toàn'}")
    if late:
        raise ApiError(409, "Yêu cầu đã quá 24 giờ, hãy lập yêu cầu mới")
    return {"status": status}
