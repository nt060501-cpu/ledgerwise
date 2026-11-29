"""Phần dùng chung của lớp web: bảng định tuyến, ngữ cảnh yêu cầu, hạn mức bản ghi, tiện ích phân trang và xuất CSV.

Mô-đun nghiệp vụ trong app/modules/mod_*.py chỉ import từ đây (không import app.server) để tránh vòng phụ thuộc.
"""
import csv
import io
import re

from .util import ApiError, need_date, today

ROUTES = []


def route(method, pattern, role="viewer", public=False, pw_ok=False):
    """Đăng ký một đường dẫn API. Mẫu là regex đầy đủ (fullmatch); nhóm bắt được truyền qua m.group(n)."""
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn, role, public, pw_ok))
        return fn

    return deco


class Ctx:
    def __init__(self, conn, user, token, ip, srv):
        self.conn, self.user, self.token, self.ip, self.srv = conn, user, token, ip, srv
        self.cookie = None  # (giá trị, max-age) nếu cần đặt/xoá cookie
        self.channel_id = None   # mã kênh mã hóa tầng ứng dụng nếu yêu cầu đi qua kênh

    @property
    def tid(self):
        return self.user["tenant_id"]


class Raw:
    """Phản hồi nhị phân (tệp tải về)."""

    def __init__(self, body, ctype, filename=None):
        self.body, self.ctype, self.filename = body, ctype, filename


QUOTAS = {"partners": 50000, "items": 50000, "fixed_assets": 20000, "accounts": 5000, "users": 200}


def register_quota(table, limit):
    """Mô-đun khai báo hạn mức bản ghi cho bảng của mình (bảng phải có cột tenant_id)."""
    if not re.fullmatch(r"[a-z_]{1,40}", table):
        raise ValueError("tên bảng không hợp lệ")
    QUOTAS[table] = limit


def quota(conn, table, tid, label):
    """Hạn mức bản ghi mỗi doanh nghiệp: một tài khoản bị chiếm quyền không thể làm phình dữ liệu dùng chung vô hạn."""
    if table not in QUOTAS:
        raise ValueError("bảng không có hạn mức")
    n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE tenant_id=?", (tid,)).fetchone()["n"]
    if n >= QUOTAS[table]:
        raise ApiError(409, f"Đã đạt giới hạn {QUOTAS[table]} {label} mỗi doanh nghiệp")


def need_body(b):
    if not isinstance(b, dict):
        raise ApiError(400, "Dữ liệu gửi lên không hợp lệ")
    return b


def paging(q):
    try:
        limit = max(1, min(500, int(q.get("limit", 200))))
        offset = max(0, min(10**9, int(q.get("offset", 0))))
    except ValueError:
        raise ApiError(400, "Tham số phân trang không hợp lệ")
    return limit, offset


def period(q):
    frm = need_date(q.get("from") or today()[:4] + "-01-01", "Từ ngày")
    to = need_date(q.get("to") or today(), "Đến ngày")
    if frm > to:
        raise ApiError(400, "Từ ngày phải trước hoặc bằng đến ngày")
    return frm, to


def csv_safe(v):
    """Chống chèn công thức khi mở bằng bảng tính (CSV injection)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def csv_response(header, rows, name):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(header)
    for r in rows:
        w.writerow([csv_safe(x) for x in r])
    return Raw(("﻿" + out.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", name)


# Tên cũ (dùng trong server.py)
_quota, _need_body, _paging, _period, _csv_safe, _csv = quota, need_body, paging, period, csv_safe, csv_response
