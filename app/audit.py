"""Nhật ký thao tác chỉ ghi thêm, nối băm HMAC-SHA256 theo từng doanh nghiệp.

Mỗi dòng có số thứ tự theo doanh nghiệp (seq) và mã HMAC của (mã băm dòng trước, các trường, thời gian). Khóa HMAC nằm
NGOÀI tệp dữ liệu (tệp audit.key cạnh CSDL, quyền 0600, hoặc biến môi trường KETOAN_AUDIT_KEY), nên người chỉ lấy được tệp
CSDL không thể sửa nhật ký rồi tính lại chuỗi. Khóa phải được sao lưu riêng, không để chung với bản sao lưu CSDL.
Xóa các dòng CUỐI không làm đứt chuỗi; muốn phát hiện, hãy lưu "mốc" (số thứ tự, mã băm) ở nơi khác và đối chiếu bằng
verify_chain(expect_seq, expect_hash).

Không ghi mật khẩu, mã OTP, token hay nội dung chứng từ vào nhật ký; chỉ ghi số chứng từ, ngày, tổng tiền và trạng thái.
Hàm audit() phải được gọi bên trong giao dịch db.tx().
"""
import hashlib
import hmac
import json
import os
import secrets
import threading

from .util import now

GENESIS = "0" * 64
_KEYS = {}
_LOCK = threading.Lock()


def _db_path(conn):
    row = conn.execute("PRAGMA database_list").fetchone()
    return (row[2] or "") if row else ""


def _load_key(path):
    env = os.environ.get("KETOAN_AUDIT_KEY")
    if env:
        key = bytes.fromhex(env)
        if len(key) < 16:
            raise ValueError("KETOAN_AUDIT_KEY phải dài tối thiểu 16 byte (32 ký tự hex)")
        return key
    if not path:
        return secrets.token_bytes(32)   # CSDL trong bộ nhớ: khóa tạm theo tiến trình
    key_path = os.path.join(os.path.dirname(os.path.abspath(path)), "audit.key")
    try:
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(key_path, "r", encoding="ascii") as f:
            return bytes.fromhex(f.read().strip())
    key = secrets.token_bytes(32)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key.hex())
    return key


def _key(conn):
    path = _db_path(conn)
    with _LOCK:
        if path not in _KEYS:
            _KEYS[path] = _load_key(path)
        return _KEYS[path]


def _digest(key, prev_hash, tid, seq, uid, uname, action, entity, entity_id, detail, at):
    # JSON có độ dài và dấu ngoặc rõ ràng: ranh giới giữa các trường không mơ hồ
    payload = json.dumps([prev_hash, tid, seq, uid, uname, action, entity, str(entity_id), detail, at],
                         ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def audit(conn, tid, user, action, entity, entity_id="", detail=""):
    key = _key(conn)
    row = conn.execute(
        "SELECT seq, hash FROM audit_log WHERE tenant_id=? ORDER BY id DESC LIMIT 1", (tid,)
    ).fetchone()
    prev = row["hash"] if row else GENESIS
    seq = (row["seq"] if row else 0) + 1
    uid = user["id"] if user else None
    uname = user["username"] if user else None
    at = now()
    h = _digest(key, prev, tid, seq, uid, uname, action, entity, entity_id, detail, at)
    conn.execute(
        "INSERT INTO audit_log(tenant_id,user_id,username,action,entity,entity_id,detail,at,seq,prev_hash,hash)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (tid, uid, uname, action, entity, str(entity_id), detail, at, seq, prev, h),
    )


def verify_chain(conn, tid, expect_seq=None, expect_hash=None):
    key = _key(conn)
    prev, n, at_anchor = GENESIS, 0, None
    for r in conn.execute("SELECT * FROM audit_log WHERE tenant_id=? ORDER BY id", (tid,)):
        expect = _digest(key, prev, tid, r["seq"], r["user_id"], r["username"], r["action"], r["entity"],
                         r["entity_id"], r["detail"], r["at"])
        if r["seq"] != n + 1 or r["prev_hash"] != prev or not hmac.compare_digest(r["hash"], expect):
            return {"ok": False, "checked": n, "first_bad_id": r["id"], "head": None,
                    "reason": "Chuỗi băm không khớp: nhật ký đã bị sửa, chèn hoặc đổi thứ tự."}
        prev, n = r["hash"], n + 1
        if expect_seq is not None and r["seq"] == expect_seq:
            at_anchor = r["hash"]
    result = {"ok": True, "checked": n, "first_bad_id": None, "head": {"seq": n, "hash": prev}, "reason": ""}
    if expect_seq is not None:
        if expect_seq > n:
            result.update(ok=False, reason=f"Nhật ký chỉ còn {n} dòng, ít hơn mốc đã lưu ({expect_seq}): có dấu hiệu bị xóa các dòng cuối.")
        elif expect_seq >= 1 and (at_anchor is None or not hmac.compare_digest(at_anchor, str(expect_hash or ""))):
            result.update(ok=False, reason=f"Mã băm tại dòng {expect_seq} khác mốc đã lưu: nhật ký đã bị thay đổi.")
    return result