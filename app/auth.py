"""Mật khẩu, phiên đăng nhập, khoá đăng nhập sai, xác thực hai lớp (TOTP, RFC 6238).

Chỉ dùng thư viện chuẩn. Mật khẩu băm PBKDF2-HMAC-SHA256 600.000 vòng, số vòng lưu kèm
mã băm để nâng cấp về sau. Token phiên là 256 bit ngẫu nhiên, trong CSDL chỉ lưu mã băm.
"""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time

from . import db
from .util import ApiError

ITERATIONS = 600_000
SESSION_ABS_SECS = 12 * 3600      # tối đa 12 giờ kể từ lúc đăng nhập
SESSION_IDLE_SECS = 30 * 60       # tự thoát nếu không thao tác 30 phút
MAX_SESSIONS_PER_USER = 5
MAX_FAILS = 5                     # sai 5 lần thì khoá
LOCK_SECS = 15 * 60
FAIL_WINDOW_SECS = 15 * 60

# Gốc từ phổ biến. Mật khẩu bị từ chối nếu phần chữ cái (đã quy đổi các ký tự thay chữ như @, 0, 3) trùng một gốc
# hoặc chỉ là gốc đó kèm tối đa 3 chữ cái, vì kẻ tấn công luôn thử các biến thể kiểu "Admin@123456" trước tiên.
_ROOTS = (
    "password", "passw0rd", "matkhau", "admin", "administrator", "root", "welcome", "qwerty", "qwertyuiop", "asdfghjkl",
    "iloveyou", "letmein", "ketoan", "congty", "monkey", "dragon", "master", "login", "secret", "football",
    "baseball", "sunshine", "princess", "hanoi", "saigon", "vietnam", "abcdef", "abcdefgh", "trustno", "changeme",
    "default", "guest", "test", "demo", "user",
)
_LEET_A = str.maketrans({"@": "a", "$": "s", "0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "!": "i", "|": "l"})
_LEET_B = str.maketrans({"@": "a", "$": "s", "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "!": "i", "|": "i"})
_SEQUENCES = ("123456", "234567", "345678", "456789", "567890", "654321", "987654", "876543", "765432", "098765",
              "abcdef", "qwerty", "asdfgh", "zxcvbn", "1q2w3e", "111111", "000000")


def _is_common(password):
    low = password.lower()
    if any(s in low for s in _SEQUENCES):
        return True
    for variant in (low, low.translate(_LEET_A), low.translate(_LEET_B)):
        letters = re.sub(r"[^a-z]", "", variant)
        for r in _ROOTS:
            if letters == r or (letters.startswith(r) and len(letters) - len(r) <= 3):
                return True
    return False

# ---------- mật khẩu ----------
def hash_password(password, salt_hex=None, iterations=ITERATIONS):
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return salt.hex(), f"{iterations}${digest.hex()}"


def verify_password(password, salt_hex, stored):
    try:
        it_s, hex_digest = stored.split("$", 1)
        iterations = int(it_s)
    except ValueError:
        return False
    _, calc = hash_password(password, salt_hex, iterations)
    return hmac.compare_digest(calc.split("$", 1)[1], hex_digest)


_DUMMY = hash_password("khong-ton-tai")


def burn_time(password):
    """Tốn thời gian tương đương khi tên đăng nhập không tồn tại (chống dò tài khoản qua độ trễ)."""
    verify_password(password, *_DUMMY)


def check_password_policy(password, username=""):
    if not isinstance(password, str):
        raise ApiError(400, "Mật khẩu không hợp lệ")
    if len(password) < 12:
        raise ApiError(400, "Mật khẩu tối thiểu 12 ký tự")
    if len(password) > 128:
        raise ApiError(400, "Mật khẩu tối đa 128 ký tự")
    classes = sum(
        bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
    )
    if classes < 3:
        raise ApiError(400, "Mật khẩu cần có ít nhất 3 trong 4 nhóm: chữ thường, chữ hoa, số, ký tự đặc biệt")
    low = password.lower()
    if username and username.lower() in low:
        raise ApiError(400, "Mật khẩu không được chứa tên đăng nhập")
    if len(set(password)) < 5 or _is_common(password):
        raise ApiError(400, "Mật khẩu quá dễ đoán (chứa từ phổ biến hoặc chuỗi liên tiếp)")


# ---------- khoá đăng nhập sai (lưu trong CSDL để không mất khi khởi động lại) ----------
def begin_attempt(conn, key, max_fails=MAX_FAILS):
    """Đếm một lần thử TRƯỚC khi kiểm tra mật khẩu, trong giao dịch khoá ghi: các yêu cầu song song không thể cùng
    lọt qua cổng khoá. Lần thử thứ max_fails vẫn được kiểm tra nhưng đặt khoá cho các lần sau.
    Khi người dùng chứng minh đúng, gọi clear_failures() hoặc release_attempt()."""
    t = int(time.time())
    with db.tx(conn):
        row = conn.execute("SELECT fails, locked_until, updated_at FROM login_failures WHERE key=?", (key,)).fetchone()
        if row and row["locked_until"] > t:
            raise ApiError(429, "Đăng nhập sai quá nhiều lần. Vui lòng thử lại sau ít phút.")
        fails = 1 if (not row or t - row["updated_at"] > FAIL_WINDOW_SECS) else row["fails"] + 1
        locked = t + LOCK_SECS if fails >= max_fails else 0
        conn.execute(
            "INSERT INTO login_failures(key,fails,locked_until,updated_at) VALUES(?,?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET fails=excluded.fails,"
            " locked_until=excluded.locked_until, updated_at=excluded.updated_at",
            (key, fails, locked, t),
        )
        # dọn các dòng đã hết hạn để bảng không phình vô hạn
        conn.execute("DELETE FROM login_failures WHERE updated_at < ? AND locked_until < ?",
                     (t - 2 * FAIL_WINDOW_SECS, t))


def release_attempt(conn, key, max_fails=MAX_FAILS):
    """Hoàn lại một lần đã đếm (dùng khi mật khẩu đúng nhưng chưa xong, hoặc khi khoá khác từ chối yêu cầu)."""
    with db.tx(conn):
        row = conn.execute("SELECT fails, locked_until FROM login_failures WHERE key=?", (key,)).fetchone()
        if not row:
            return
        fails = max(row["fails"] - 1, 0)
        if fails == 0:
            conn.execute("DELETE FROM login_failures WHERE key=?", (key,))
        else:
            conn.execute("UPDATE login_failures SET fails=?, locked_until=? WHERE key=?",
                         (fails, row["locked_until"] if fails >= max_fails else 0, key))


def clear_failures(conn, key):
    conn.execute("DELETE FROM login_failures WHERE key=?", (key,))


def verify_password_limited(conn, user_id, password, salt_hex, stored):
    """Xác minh lại mật khẩu của người đã đăng nhập (đổi mật khẩu, bật tắt TOTP) với giới hạn số lần như đăng nhập."""
    key = f"pw:{user_id}"
    begin_attempt(conn, key)
    ok = verify_password(password, salt_hex, stored)
    if ok:
        with db.tx(conn):
            clear_failures(conn, key)
    return ok

# ---------- phiên ----------
def _th(token):
    return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()


def create_session(conn, user_id, channel_id=None):
    t = int(time.time())
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO sessions(token_hash,user_id,created_at,expires_at,last_seen,channel_id) VALUES(?,?,?,?,?,?)",
        (_th(token), user_id, t, t + SESSION_ABS_SECS, t, channel_id),
    )
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (t,))
    conn.execute(
        "DELETE FROM sessions WHERE user_id=? AND rowid NOT IN ("
        " SELECT rowid FROM sessions WHERE user_id=? ORDER BY rowid DESC LIMIT ?)",
        (user_id, user_id, MAX_SESSIONS_PER_USER),
    )
    return token


def user_for_token(conn, token, channel_id=None):
    if not token or len(token) > 100:
        return None
    t = int(time.time())
    row = conn.execute(
        "SELECT u.id, u.tenant_id, u.username, u.full_name, u.role, u.must_change_pw,"
        " u.totp_enabled, s.last_seen, s.channel_id FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash=? AND s.expires_at>? AND s.last_seen>? AND u.active=1",
        (_th(token), t, t - SESSION_IDLE_SECS),
    ).fetchone()
    if not row:
        return None
    # Phiên tạo qua kênh mã hóa tầng ứng dụng chỉ dùng được qua đúng kênh đó: cookie bị nghe lén ở chặng không TLS vô dụng nếu thiếu khóa kênh
    if row["channel_id"] is not None and row["channel_id"] != channel_id:
        return None
    if t - row["last_seen"] > 60:
        conn.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (t, _th(token)))
    user = dict(row)
    user.pop("last_seen", None)
    user.pop("channel_id", None)
    return user


def drop_session(conn, token):
    conn.execute("DELETE FROM sessions WHERE token_hash=?", (_th(token),))


def drop_user_sessions(conn, user_id, except_token=None):
    if except_token:
        conn.execute(
            "DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, _th(except_token))
        )
    else:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ---------- TOTP ----------
def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _hotp(secret_b32, counter):
    key = base64.b32decode(secret_b32)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def totp_now(secret_b32, at=None):
    return _hotp(secret_b32, int((at or time.time()) // 30))


def verify_totp(secret_b32, code, last_step, at=None):
    """Trả về bước thời gian hợp lệ (để lưu chống dùng lại mã), hoặc None."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code.strip()):
        return None
    now_step = int((at or time.time()) // 30)
    for step in (now_step - 1, now_step, now_step + 1):
        if step > last_step and hmac.compare_digest(_hotp(secret_b32, step), code.strip()):
            return step
    return None


# ---------- mã khôi phục xác thực hai lớp ----------
RECOVERY_RE = re.compile(r"[A-Z2-7]{5}-[A-Z2-7]{5}")
RECOVERY_COUNT = 10
RECOVERY_ITERS = 20_000


def _rhash(code, salt):
    return hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), bytes.fromhex(salt), RECOVERY_ITERS).hex()


def generate_recovery_codes(conn, user_id):
    """Thay toàn bộ mã khôi phục cũ bằng 10 mã mới (mỗi mã 50 bit). Trả về danh sách mã dạng văn bản, chỉ hiển thị một lần."""
    conn.execute("DELETE FROM totp_recovery WHERE user_id=?", (user_id,))
    codes = []
    for _ in range(RECOVERY_COUNT):
        raw = base64.b32encode(secrets.token_bytes(7)).decode("ascii")[:10]
        code = f"{raw[:5]}-{raw[5:]}"
        salt = secrets.token_hex(8)
        conn.execute("INSERT INTO totp_recovery(user_id,code_hash,salt) VALUES(?,?,?)", (user_id, _rhash(code, salt), salt))
        codes.append(code)
    return codes


def use_recovery_code(conn, user_id, code):
    """Tiêu hao một mã khôi phục hợp lệ chưa dùng. Cập nhật có điều kiện trong chính câu lệnh: hai yêu cầu song song cùng mã chỉ một yêu cầu thắng."""
    if not isinstance(code, str):
        return False
    code = code.strip().upper()
    if not RECOVERY_RE.fullmatch(code):
        return False
    ok = False
    for r in conn.execute("SELECT id, code_hash, salt FROM totp_recovery WHERE user_id=? AND used_at IS NULL", (user_id,)).fetchall():
        if hmac.compare_digest(_rhash(code, r["salt"]), r["code_hash"]):
            ok = conn.execute("UPDATE totp_recovery SET used_at=? WHERE id=? AND used_at IS NULL",
                              (time.strftime("%Y-%m-%dT%H:%M:%S"), r["id"])).rowcount == 1
    return ok


def recovery_left(conn, user_id):
    return conn.execute("SELECT COUNT(*) AS n FROM totp_recovery WHERE user_id=? AND used_at IS NULL", (user_id,)).fetchone()["n"]
