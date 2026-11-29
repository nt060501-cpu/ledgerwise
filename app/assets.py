"""Tài sản cố định và khấu hao đường thẳng theo tháng.

Mức khấu hao mỗi tháng = (nguyên giá - giá trị thanh lý ước tính) / số tháng sử dụng, làm tròn xuống; tháng cuối
lấy phần còn lại để tổng khấu hao đúng bằng giá trị phải khấu hao. Khấu hao bắt đầu từ tháng bắt đầu tính và dừng từ
tháng thanh lý. Mức khấu hao là hàm của tham số tài sản nên lập lại cho cùng kỳ luôn ra cùng kết quả.
"""
from . import db, ledger
from .inventory import month_end, months_between
from .util import ApiError


def _idx(start, month):
    return (int(month[:4]) - int(start[:4])) * 12 + int(month[5:]) - int(start[5:])


def monthly_amount(a, month):
    idx = _idx(a["start_month"], month)
    if idx < 0 or idx >= a["life_months"]:
        return 0
    if a["disposed_month"] and month >= a["disposed_month"]:
        return 0
    depreciable = a["cost"] - a["salvage"]
    base = depreciable // a["life_months"]
    return depreciable - base * (a["life_months"] - 1) if idx == a["life_months"] - 1 else base


def accumulated(a, month):
    """Hao mòn lũy kế đến hết tháng `month`."""
    n = _idx(a["start_month"], month) + 1
    if a["disposed_month"]:
        n = min(n, _idx(a["start_month"], a["disposed_month"]))
    if n <= 0:
        return 0
    depreciable = a["cost"] - a["salvage"]
    if n >= a["life_months"]:
        return depreciable
    return (depreciable // a["life_months"]) * n


def _rows(conn, tid):
    return [dict(r) for r in conn.execute("SELECT * FROM fixed_assets WHERE tenant_id=? ORDER BY code", (tid,))]


def schedule(conn, tid, month):
    rows, tot = [], dict(cost=0, month_dep=0, accumulated=0, remaining=0)
    for a in _rows(conn, tid):
        acc = accumulated(a, month)
        disposed = bool(a["disposed_month"] and a["disposed_month"] <= month)
        row = {"id": a["id"], "code": a["code"], "name": a["name"], "cost": a["cost"], "salvage": a["salvage"],
               "life_months": a["life_months"], "start_month": a["start_month"], "disposed_month": a["disposed_month"],
               "asset_account": a["asset_account"], "accum_account": a["accum_account"], "expense_account": a["expense_account"],
               "month_dep": monthly_amount(a, month), "accumulated": acc, "remaining": a["cost"] - acc, "disposed": disposed}
        rows.append(row)
        if not disposed:  # tài sản đã thanh lý được coi là đã xóa khỏi sổ cái bằng bút toán thanh lý
            for k in tot:
                tot[k] += row[k]
    # đối chiếu sổ tài sản với sổ cái
    end = month_end(month)
    gl = []
    for kind, field, sign in (("Nguyên giá", "asset_account", 1), ("Hao mòn lũy kế", "accum_account", -1)):
        for acct in sorted({r[field] for r in rows}):
            net = conn.execute(
                "SELECT COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
                " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.account_code=?", (tid, end, acct)).fetchone()["n"]
            reg = sum(r["cost"] if field == "asset_account" else r["accumulated"]
                      for r in rows if r[field] == acct and not r["disposed"])
            gl.append({"kind": kind, "account": acct, "register": reg, "gl_balance": sign * net, "diff": sign * net - reg})
    return {"month": month, "rows": rows, "totals": tot, "gl_check": gl}


def _depreciate_tx(conn, user, m_from, m_to):
    tid = user["tenant_id"]
    if m_from > m_to:
        raise ApiError(400, "Từ tháng phải trước hoặc bằng đến tháng")
    assets = _rows(conn, tid)
    lock = ledger.get_settings(conn, tid).get("lock_date") or ""
    plan = []
    for mon in months_between(m_from, m_to):
        desc = f"Khấu hao tài sản cố định tháng {mon[5:]}/{mon[:4]}"
        lines = [{"description": f"Khấu hao {a['code']} - {a['name']}"[:200], "debit_account": a["expense_account"],
                  "credit_account": a["accum_account"], "amount": monthly_amount(a, mon)}
                 for a in assets if monthly_amount(a, mon) > 0]
        old = [r["id"] for r in conn.execute(
            "SELECT id FROM vouchers WHERE tenant_id=? AND vtype='depreciation' AND description=? AND date=?",
            (tid, desc, month_end(mon)))]
        if (lines or old) and lock and month_end(mon) <= lock:
            raise ApiError(409, f"Tháng {mon[5:]}/{mon[:4]} đã khóa sổ, không thể lập lại khấu hao")
        plan.append((mon, desc, lines, old))
    result, replaced = [], 0
    for mon, desc, lines, old in plan:
        for vid in old:
            ledger.delete_voucher_tx(conn, user, vid)
            replaced += 1
        if lines:
            vid = ledger.save_voucher_tx(conn, user, None, {"date": month_end(mon), "description": desc, "lines": lines},
                                      vtype="depreciation", post=True)
            result.append({"month": mon, "voucher_id": vid, "total": sum(x["amount"] for x in lines)})
    return {"months": result, "replaced": replaced}


def depreciate(conn, user, m_from, m_to):
    with db.tx(conn):
        return _depreciate_tx(conn, user, m_from, m_to)

def _shift(month, n):
    k = int(month[:4]) * 12 + int(month[5:]) - 1 + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


def assert_schedule_unlocked(conn, tid, old, new):
    """Chặn tạo hoặc sửa tài sản làm đổi mức khấu hao của tháng đã khóa sổ (sổ tài sản của kỳ khóa không được đổi)."""
    lock = ledger.get_settings(conn, tid).get("lock_date") or ""
    if not lock:
        return
    last = lock[:7] if lock == month_end(lock[:7]) else _shift(lock[:7], -1)  # tháng cuối đã khóa trọn
    starts = [x["start_month"] for x in (old, new) if x]
    first = min(starts)
    end = max(_shift(x["start_month"], x["life_months"] - 1) for x in (old, new) if x)
    upper = min(last, end)
    if first > upper:
        return
    for k in range(min(_idx(first, upper) + 1, 3000)):   # tối đa khoảng 2 vòng đời tài sản (1200 tháng mỗi vòng)
        mon = _shift(first, k)
        before = monthly_amount(old, mon) if old else 0
        after = monthly_amount(new, mon)
        if before != after:
            raise ApiError(409, f"Thay đổi này làm đổi khấu hao tháng {mon[5:]}/{mon[:4]} đã khóa sổ")
