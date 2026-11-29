"""Tiện ích dùng chung: lỗi API và kiểm tra dữ liệu đầu vào."""
import datetime
import re


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def today():
    return datetime.date.today().isoformat()


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def need_date(v, field="Ngày"):
    if not isinstance(v, str) or not _DATE_RE.fullmatch(v):
        raise ApiError(400, f"{field} không hợp lệ (cần dạng YYYY-MM-DD)")
    try:
        datetime.date.fromisoformat(v)
    except ValueError:
        raise ApiError(400, f"{field} không hợp lệ")
    if not 1900 <= int(v[:4]) <= 2100:
        raise ApiError(400, f"{field} phải nằm trong khoảng năm 1900 đến 2100")
    return v


def need_str(v, field, maxlen=200, required=True):
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ApiError(400, f"{field} không hợp lệ")
    v = v.strip()
    if required and not v:
        raise ApiError(400, f"{field} không được để trống")
    if len(v) > maxlen:
        raise ApiError(400, f"{field} quá dài (tối đa {maxlen} ký tự)")
    return v


def need_int(v, field, lo=0, hi=10**13):
    """Số nguyên (đồng Việt Nam không có phần lẻ)."""
    if isinstance(v, bool):
        raise ApiError(400, f"{field} không hợp lệ")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if not isinstance(v, int):
        raise ApiError(400, f"{field} phải là số nguyên")
    if v < lo or v > hi:
        raise ApiError(400, f"{field} nằm ngoài giới hạn cho phép")
    return v
