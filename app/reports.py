"""Sổ sách và báo cáo quản trị. Chỉ tính các chứng từ đã ghi sổ (status = 'posted').

Chưa có Báo cáo tình hình tài chính / Báo cáo kết quả hoạt động kinh doanh theo mẫu Phụ lục IV
Thông tư 99/2025/TT-BTC: cần đối chiếu mẫu gốc rồi mới dựng (xem tài liệu thiết kế).
"""
from .util import ApiError, today


def _accounts(conn, tid):
    return {r["code"]: dict(r) for r in conn.execute("SELECT * FROM accounts WHERE tenant_id=?", (tid,))}


def _chain(accts, code):
    """Danh sách mã từ tài khoản lá lên tài khoản gốc."""
    out = []
    while code and code in accts:
        out.append(code)
        code = accts[code]["parent_code"]
    return out


def _descendants(accts, root):
    return [c for c in accts if root in _chain(accts, c)]


def _br(branch):
    """Điều kiện lọc theo chi nhánh (mã chi nhánh gắn trên chứng từ) và tham số tương ứng."""
    return (" AND v.branch_code = ?", [branch]) if branch else ("", [])


def _split(net):
    return (net, 0) if net >= 0 else (0, -net)


def trial_balance(conn, tid, frm, to, branch=None):
    accts = _accounts(conn, tid)
    agg = {}
    bsql, bargs = _br(branch)
    sql = (
        "SELECT l.account_code AS code,"
        " COALESCE(SUM(CASE WHEN v.date < ? THEN l.debit - l.credit ELSE 0 END),0) AS open_net,"
        " COALESCE(SUM(CASE WHEN v.date >= ? THEN l.debit ELSE 0 END),0) AS pd,"
        " COALESCE(SUM(CASE WHEN v.date >= ? THEN l.credit ELSE 0 END),0) AS pc"
        " FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ?" + bsql + " GROUP BY l.account_code"
    )
    for r in conn.execute(sql, (frm, frm, frm, tid, to, *bargs)):
        for code in _chain(accts, r["code"]):
            a = agg.setdefault(code, [0, 0, 0])
            a[0] += r["open_net"]; a[1] += r["pd"]; a[2] += r["pc"]
    rows, tot = [], dict(open_d=0, open_c=0, pd=0, pc=0, close_d=0, close_c=0)
    for code in sorted(agg):
        on, pd, pc = agg[code]
        if on == 0 and pd == 0 and pc == 0:
            continue
        od, oc = _split(on)
        cd, cc = _split(on + pd - pc)
        a = accts[code]
        rows.append({"code": code, "name": a["name"], "level": len(_chain(accts, code)),
                     "postable": a["postable"], "open_d": od, "open_c": oc, "pd": pd, "pc": pc,
                     "close_d": cd, "close_c": cc})
        if a["parent_code"] is None:
            for k, v in (("open_d", od), ("open_c", oc), ("pd", pd), ("pc", pc), ("close_d", cd), ("close_c", cc)):
                tot[k] += v
    return {"from": frm, "to": to, "rows": rows, "totals": tot}


def ledger(conn, tid, account, frm, to, branch=None):
    accts = _accounts(conn, tid)
    bsql, bargs = _br(branch)
    if account not in accts:
        raise ApiError(404, "Không tìm thấy tài khoản")
    codes = _descendants(accts, account)
    ph = ",".join("?" * len(codes))
    open_net = conn.execute(
        f"SELECT COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        f" WHERE l.tenant_id=? AND v.status='posted' AND v.date < ? AND l.account_code IN ({ph})" + bsql,
        [tid, frm, *codes, *bargs],
    ).fetchone()["n"]
    od, oc = _split(open_net)
    bal, rows, td, tc = open_net, [], 0, 0
    q = (
        f"SELECT v.id AS voucher_id, v.date, v.no, v.description AS vdesc, l.description AS ldesc,"
        f" l.account_code, l.contra_account, l.debit, l.credit, p.code AS pcode, p.name AS pname"
        f" FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        f" LEFT JOIN partners p ON p.id=l.partner_id"
        f" WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ? AND l.account_code IN ({ph})" + bsql +
        f" ORDER BY v.date, v.id, l.seq, l.id LIMIT 20001"
    )
    result = list(conn.execute(q, [tid, frm, to, *codes, *bargs]))
    truncated = len(result) > 20000
    for r in result[:20000]:
        bal += r["debit"] - r["credit"]
        td += r["debit"]; tc += r["credit"]
        bd, bc = _split(bal)
        rows.append({"voucher_id": r["voucher_id"], "date": r["date"], "no": r["no"],
                     "description": r["ldesc"] or r["vdesc"], "account": r["account_code"],
                     "contra": r["contra_account"] or "", "partner": r["pname"] or "",
                     "debit": r["debit"], "credit": r["credit"], "bal_d": bd, "bal_c": bc})
    cd, cc = _split(bal)
    return {"account": {"code": account, "name": accts[account]["name"]}, "from": frm, "to": to,
            "open_d": od, "open_c": oc, "rows": rows, "total_d": td, "total_c": tc,
            "close_d": cd, "close_c": cc, "truncated": truncated}


def journal(conn, tid, frm, to, branch=None):
    bsql, bargs = _br(branch)
    q = (
        "SELECT v.id AS voucher_id, v.date, v.no, v.vtype, l.description, l.account_code, a.name AS account_name,"
        " l.debit, l.credit FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        " JOIN accounts a ON a.tenant_id=l.tenant_id AND a.code=l.account_code"
        " WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?" + bsql +
        " ORDER BY v.date, v.id, l.seq LIMIT 20001"
    )
    result = [dict(r) for r in conn.execute(q, (tid, frm, to, *bargs))]
    truncated = len(result) > 20000
    result = result[:20000]
    return {"from": frm, "to": to, "rows": result,
            "total_d": sum(r["debit"] for r in result), "total_c": sum(r["credit"] for r in result),
            "truncated": truncated}


def partner_balances(conn, tid, account, frm, to, branch=None):
    accts = _accounts(conn, tid)
    bsql, bargs = _br(branch)
    if account not in accts:
        raise ApiError(404, "Không tìm thấy tài khoản")
    codes = _descendants(accts, account)
    ph = ",".join("?" * len(codes))
    q = (
        f"SELECT l.partner_id, p.code AS pcode, p.name AS pname,"
        f" COALESCE(SUM(CASE WHEN v.date < ? THEN l.debit - l.credit ELSE 0 END),0) AS open_net,"
        f" COALESCE(SUM(CASE WHEN v.date >= ? THEN l.debit ELSE 0 END),0) AS pd,"
        f" COALESCE(SUM(CASE WHEN v.date >= ? THEN l.credit ELSE 0 END),0) AS pc"
        f" FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id LEFT JOIN partners p ON p.id=l.partner_id"
        f" WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.account_code IN ({ph})" + bsql +
        f" GROUP BY l.partner_id ORDER BY p.code"
    )
    rows, tot = [], dict(open_d=0, open_c=0, pd=0, pc=0, close_d=0, close_c=0)
    for r in conn.execute(q, [frm, frm, frm, tid, to, *codes, *bargs]):
        if r["open_net"] == 0 and r["pd"] == 0 and r["pc"] == 0:
            continue
        od, oc = _split(r["open_net"])
        cd, cc = _split(r["open_net"] + r["pd"] - r["pc"])
        rows.append({"partner_id": r["partner_id"], "code": r["pcode"] or "", "name": r["pname"] or "(Không có đối tượng)",
                     "open_d": od, "open_c": oc, "pd": r["pd"], "pc": r["pc"], "close_d": cd, "close_c": cc})
        for k, v in (("open_d", od), ("open_c", oc), ("pd", r["pd"]), ("pc", r["pc"]), ("close_d", cd), ("close_c", cc)):
            tot[k] += v
    return {"account": {"code": account, "name": accts[account]["name"]}, "from": frm, "to": to,
            "rows": rows, "totals": tot}


def dashboard(conn, tid, year):
    to = today()
    frm = f"{year}-01-01"
    end = f"{year}-12-31"

    def net(prefixes, upto):
        cond = " OR ".join("l.account_code LIKE ?" for _ in prefixes)
        r = conn.execute(
            f"SELECT COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
            f" WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND ({cond})",
            [tid, upto, *[p + "%" for p in prefixes]],
        ).fetchone()
        return r["n"]

    # Doanh thu, chi phí: bỏ các dòng kết chuyển sang TK 911 để số liệu không về 0 sau khi kết chuyển.
    months = {m: {"revenue": 0, "expense": 0} for m in range(1, 13)}
    q = (
        "SELECT CAST(substr(v.date,6,2) AS INTEGER) AS m, substr(l.account_code,1,1) AS cls,"
        " COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        " WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?"
        " AND substr(l.account_code,1,1) IN ('5','6','7','8') AND COALESCE(l.contra_account,'') <> '911'"
        " GROUP BY m, cls"
    )
    for r in conn.execute(q, (tid, frm, end)):
        if r["cls"] in ("5", "7"):
            months[r["m"]]["revenue"] += -r["n"]
        else:
            months[r["m"]]["expense"] += r["n"]
    revenue = sum(m["revenue"] for m in months.values())
    expense = sum(m["expense"] for m in months.values())
    return {
        "year": year, "as_of": to,
        "cash": net(["111", "112"], to),
        "receivable": net(["131"], to),
        "payable": -net(["331"], to),
        "revenue": revenue, "expense": expense, "profit": revenue - expense,
        "months": [{"month": m, **months[m]} for m in range(1, 13)],
    }
