"""Quản lý chi nhánh. Bảng branches đã có trong db.py; chứng từ lưu mã chi nhánh ở cột vouchers.branch_code (ledger.need_branch
kiểm tra mã tồn tại và còn dùng khi lập chứng từ). Mô-đun này thêm API: mọi người dùng xem được, chỉ chủ sở hữu (owner) tạo, sửa,
ngừng dùng; không xóa chi nhánh đã có chứng từ.
"""
import re

from .. import audit as aud, db
from ..util import ApiError, need_date, today
from ..web import need_body, quota, register_quota, route
from .mod_einvoice import clean_text

register_quota("branches", 500)
CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")      # trùng quy tắc ledger.OBJ_RE dùng cho need_branch


def _code(v):
    if not isinstance(v, str) or not CODE_RE.fullmatch(v.strip()):
        raise ApiError(400, "Mã chi nhánh chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang (tối đa 20 ký tự)")
    return v.strip()


def _count(conn, tid, code):
    return conn.execute("SELECT COUNT(*) AS n FROM vouchers WHERE tenant_id=? AND branch_code=?", (tid, code)).fetchone()["n"]


@route("GET", "/api/branches")
def h_list(ctx, m, q, b):
    """Mảng chi nhánh của doanh nghiệp [{code, name, active, voucher_count}] (viewer đọc được); app.js dùng làm S.branches."""
    c, tid = ctx.conn, ctx.tid
    counts = {r["branch_code"]: r["n"] for r in c.execute(
        "SELECT branch_code, COUNT(*) AS n FROM vouchers WHERE tenant_id=? GROUP BY branch_code", (tid,))}
    return [{"code": r["code"], "name": r["name"], "active": r["active"], "voucher_count": counts.get(r["code"], 0)}
            for r in c.execute("SELECT code, name, active FROM branches WHERE tenant_id=? ORDER BY code", (tid,))]


@route("GET", "/api/branches/summary")
def h_summary(ctx, m, q, b):
    """Số chứng từ theo chi nhánh trong kỳ (mặc định cả năm hiện tại): trong kỳ, đã ghi sổ, chưa ghi sổ, ngày chứng từ gần nhất,
    và tổng mọi kỳ (total_all). Dòng cuối là các chứng từ không gắn chi nhánh (code rỗng)."""
    frm = need_date(q["from"], "Từ ngày") if q.get("from") else today()[:4] + "-01-01"
    to = need_date(q["to"], "Đến ngày") if q.get("to") else today()
    if frm > to:
        raise ApiError(400, "Từ ngày phải trước hoặc bằng đến ngày")
    c, tid = ctx.conn, ctx.tid
    stat = {r["branch_code"]: dict(r) for r in c.execute(
        "SELECT branch_code, COUNT(*) AS total, SUM(status='posted') AS posted, SUM(status='draft') AS draft, MAX(date) AS last_date"
        " FROM vouchers WHERE tenant_id=? AND date>=? AND date<=? GROUP BY branch_code", (tid, frm, to))}
    alls = {r["branch_code"]: r["n"] for r in c.execute(
        "SELECT branch_code, COUNT(*) AS n FROM vouchers WHERE tenant_id=? GROUP BY branch_code", (tid,))}

    def row(code, name, active):
        s = stat.get(code, {})
        return {"code": code, "name": name, "active": active, "total": s.get("total", 0), "posted": s.get("posted") or 0,
                "draft": s.get("draft") or 0, "last_date": s.get("last_date") or "", "total_all": alls.get(code, 0)}
    rows = [row(r["code"], r["name"], r["active"]) for r in c.execute(
        "SELECT code, name, active FROM branches WHERE tenant_id=? ORDER BY code", (tid,))]
    rows.append(row("", "(Không gắn chi nhánh)", 1))
    return {"from": frm, "to": to, "rows": rows}


@route("POST", "/api/branches", role="owner")
def h_create(ctx, m, q, b):
    b = need_body(b)
    c, tid = ctx.conn, ctx.tid
    code = _code(b.get("code"))
    name = clean_text(b.get("name"), "Tên chi nhánh", 200, True)
    quota(c, "branches", tid, "chi nhánh")
    with db.tx(c):
        if c.execute("SELECT 1 FROM branches WHERE tenant_id=? AND code=?", (tid, code)).fetchone():
            raise ApiError(409, "Mã chi nhánh đã tồn tại")
        c.execute("INSERT INTO branches(tenant_id,code,name,active) VALUES(?,?,?,1)", (tid, code, name))
        aud.audit(c, tid, ctx.user, "branch.create", "branch", code, name[:100])
    return {"code": code, "name": name, "active": 1}


@route("PUT", "/api/branches/([A-Za-z0-9._-]{1,20})", role="owner")
def h_update(ctx, m, q, b):
    b = need_body(b)
    c, tid, code = ctx.conn, ctx.tid, m.group(1)
    with db.tx(c):
        cur = c.execute("SELECT code, name, active FROM branches WHERE tenant_id=? AND code=?", (tid, code)).fetchone()
        if cur is None:
            raise ApiError(404, "Không tìm thấy chi nhánh")
        name = clean_text(b.get("name", cur["name"]), "Tên chi nhánh", 200, True)
        active = b.get("active", bool(cur["active"]))
        if not isinstance(active, (bool, int)) or active not in (True, False, 0, 1):
            raise ApiError(400, "Trạng thái không hợp lệ")
        active = 1 if active else 0
        c.execute("UPDATE branches SET name=?, active=? WHERE tenant_id=? AND code=?", (name, active, tid, code))
        aud.audit(c, tid, ctx.user, "branch.update", "branch", code, f"active={active}")
    return {"code": code, "name": name, "active": active}


@route("DELETE", "/api/branches/([A-Za-z0-9._-]{1,20})", role="owner")
def h_delete(ctx, m, q, b):
    c, tid, code = ctx.conn, ctx.tid, m.group(1)
    with db.tx(c):
        if c.execute("SELECT 1 FROM branches WHERE tenant_id=? AND code=?", (tid, code)).fetchone() is None:
            raise ApiError(404, "Không tìm thấy chi nhánh")
        n = _count(c, tid, code)
        if n:
            raise ApiError(409, f"Chi nhánh đã có {n} chứng từ, không xóa được; hãy chuyển sang ngừng sử dụng")
        c.execute("DELETE FROM branches WHERE tenant_id=? AND code=?", (tid, code))
        aud.audit(c, tid, ctx.user, "branch.delete", "branch", code, "")
    return {"ok": True}
