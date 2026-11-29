"""API cuối kỳ: kết chuyển lợi nhuận đầu năm, đánh giá lại ngoại tệ, số dư theo phân loại, báo cáo lưu chuyển tiền tệ (B03)."""
import re

from .. import cashflow, periodops
from ..util import ApiError, need_date, need_int, today
from ..web import csv_response, need_body, period, route

CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")


def _year(v):
    if v in (None, ""):
        v = int(today()[:4])
    elif isinstance(v, str):
        v = int(v) if v.isascii() and v.isdigit() and len(v) <= 6 else -1
    return need_int(v, "Năm", 2000, 2100)


def _rates_from_query(q):
    """USD:25432.5,EUR:27800  ->  {"USD": "25432.5", "EUR": "27800"}"""
    raw = q.get("rates") or ""
    if len(raw) > 400 or not raw:
        raise ApiError(400, "Cần nhập tỷ giá, ví dụ USD:25432.5")
    out = {}
    for part in raw.split(","):
        cur, sep, val = part.partition(":")
        if not sep:
            raise ApiError(400, "Tỷ giá nhập theo dạng USD:25432.5, các loại cách nhau bằng dấu phẩy")
        out[cur.strip().upper()] = val.strip()
    return periodops.need_rates(out)


@route("GET", "/api/period/rollover", role="accountant")
def h_rollover_preview(ctx, m, q, b):
    return periodops.rollover_preview(ctx.conn, ctx.tid, _year(q.get("year")))


@route("POST", "/api/period/rollover", role="accountant")
def h_rollover_run(ctx, m, q, b):
    b = need_body(b)
    return periodops.rollover_run(ctx.conn, ctx.user, _year(b.get("year")))


@route("GET", "/api/period/class-balances", role="accountant")
def h_class_balances(ctx, m, q, b):
    as_of = need_date(q.get("as_of") or today(), "Ngày")
    acct = q.get("account") or None
    if acct is not None and not re.fullmatch(r"[0-9]{3,10}", acct):
        raise ApiError(400, "Mã tài khoản không hợp lệ")
    return {"as_of": as_of, "rows": periodops.class_balances(ctx.conn, ctx.tid, as_of, acct)}


@route("GET", "/api/fx/balances", role="accountant")
def h_fx_balances(ctx, m, q, b):
    as_of = need_date(q.get("as_of") or today(), "Ngày")
    return {"as_of": as_of, "rows": periodops.fx_balances(ctx.conn, ctx.tid, as_of)}


@route("GET", "/api/fx/preview", role="accountant")
def h_fx_preview(ctx, m, q, b):
    as_of = need_date(q.get("as_of") or today(), "Ngày")
    return periodops.fx_preview(ctx.conn, ctx.tid, as_of, _rates_from_query(q))


@route("POST", "/api/fx/revalue", role="accountant")
def h_fx_run(ctx, m, q, b):
    b = need_body(b)
    as_of = need_date(b.get("date"), "Ngày đánh giá lại")
    return periodops.fx_run(ctx.conn, ctx.user, as_of, periodops.need_rates(b.get("rates")))


@route("GET", "/api/statements/b03")
def h_b03(ctx, m, q, b):
    frm, to = period(q)
    branch = q.get("branch") or None
    if branch is not None and not CODE_RE.fullmatch(branch):
        raise ApiError(400, "Mã chi nhánh không hợp lệ")
    d = cashflow.build(ctx.conn, ctx.tid, frm, to, branch)
    if q.get("format") == "csv":
        rows = [[r["code"], r["name"], "" if r["cur"] is None else r["cur"], "" if r["prev"] is None else r["prev"]]
                for r in d["rows"]]
        return csv_response(["Mã số", "Chỉ tiêu", "Kỳ này", "Kỳ trước"], rows, f"b03-dn-{frm}-{to}.csv")
    return d
