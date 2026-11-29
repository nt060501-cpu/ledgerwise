"""Kho và giá vốn theo phương pháp bình quân gia quyền cuối kỳ (theo tháng).

Nhập kho: dòng mua hàng có mã hàng, và dòng số dư đầu kỳ có mã hàng. Xuất kho: dòng bán hàng có mã hàng.
Mỗi tháng: đơn giá bình quân = (giá trị tồn đầu + giá trị nhập) / (số lượng tồn đầu + số lượng nhập).
Giá trị xuất = số lượng xuất x đơn giá bình quân, làm tròn nửa lên; nếu xuất hết thì lấy trọn giá trị còn lại.
Việc tính giá lập chứng từ giá vốn (Nợ 632, Có tài khoản kho) cho từng tháng, lập lại sẽ thay chứng từ cũ.
Số lượng lưu theo phần nghìn (3 chữ số thập phân), giá trị là số nguyên đồng.
"""
import calendar
import re

from . import db, ledger
from .util import ApiError

COGS_ACCT = "632"
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


def need_month(v, field):
    if not isinstance(v, str) or not _MONTH.fullmatch(v):
        raise ApiError(400, f"{field} không hợp lệ (cần dạng YYYY-MM)")
    return v


def month_end(m):
    y, mo = int(m[:4]), int(m[5:])
    return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}"


def month_start(m):
    return m + "-01"


MAX_MONTHS = 120


def months_between(a, b):
    """Danh sách tháng từ a đến b (tối đa 120 tháng mỗi lần để tránh yêu cầu tính toán quá lớn)."""
    n = (int(b[:4]) - int(a[:4])) * 12 + int(b[5:]) - int(a[5:]) + 1
    if n > MAX_MONTHS:
        raise ApiError(400, f"Khoảng thời gian tối đa {MAX_MONTHS} tháng mỗi lần")
    out, y, mo = [], int(a[:4]), int(a[5:])
    for _ in range(max(n, 0)):  # đếm số tháng đã tính trước, không so sánh chuỗi để vòng lặp luôn dừng
        out.append(f"{y:04d}-{mo:02d}")
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return out


def _series(raw):
    """Chạy bình quân qua các tháng có phát sinh của một mặt hàng."""
    out, pq, pv = {}, 0, 0
    for mon in sorted(raw):
        r = raw[mon]
        aq, av, oq = pq + r["in_q"], pv + r["in_v"], r["out_q"]
        if oq == 0 or aq <= 0:
            ov = 0
        elif oq >= aq:
            ov = av
        else:
            ov = (2 * oq * av + aq) // (2 * aq)
        cq, cv = aq - oq, av - ov
        out[mon] = {"open_q": pq, "open_v": pv, "in_q": r["in_q"], "in_v": r["in_v"], "out_q": oq, "out_v": ov,
                    "close_q": cq, "close_v": cv, "neg": oq > aq}
        pq, pv = cq, cv
    return out


def _all_series(conn, tid):
    raw = {}
    q = ("SELECT m.item_id AS iid, substr(m.date,1,7) AS mon, m.direction AS d, SUM(m.qty_milli) AS q, SUM(m.amount) AS a"
         " FROM stock_moves m JOIN vouchers v ON v.id=m.voucher_id WHERE m.tenant_id=? AND v.status='posted'"
         " GROUP BY m.item_id, mon, m.direction")
    for r in conn.execute(q, (tid,)):
        slot = raw.setdefault(r["iid"], {}).setdefault(r["mon"], {"in_q": 0, "in_v": 0, "out_q": 0})
        if r["d"] == "in":
            slot["in_q"] += r["q"]
            slot["in_v"] += r["a"]
        else:
            slot["out_q"] += r["q"]
    return {iid: _series(months) for iid, months in raw.items()}


def _state_before(series, month):
    last = None
    for mon in sorted(series):
        if mon < month:
            last = series[mon]
    return (last["close_q"], last["close_v"]) if last else (0, 0)


def _cogs_totals(conn, tid):
    return {r["mon"]: r["t"] for r in conn.execute(
        "SELECT substr(date,1,7) AS mon, SUM(total) AS t FROM vouchers"
        " WHERE tenant_id=? AND vtype='cogs' AND status='posted' GROUP BY mon", (tid,))}


def summary(conn, tid, m_from, m_to):
    if m_from > m_to:
        raise ApiError(400, "Từ tháng phải trước hoặc bằng đến tháng")
    items = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM items WHERE tenant_id=? ORDER BY code", (tid,))}
    series = _all_series(conn, tid)
    rows, tot = [], dict(open_v=0, in_v=0, out_v=0, close_v=0)
    negative = []
    for iid, it in items.items():
        s = series.get(iid)
        if not s:
            continue
        oq, ov = _state_before(s, m_from)
        iq = iv = xq = xv = 0
        for mon, r in s.items():
            if m_from <= mon <= m_to:
                iq += r["in_q"]; iv += r["in_v"]; xq += r["out_q"]; xv += r["out_v"]
            if mon <= m_to and r["neg"]:
                negative.append(f"{it['code']} (tháng {mon[5:]}/{mon[:4]})")
        cq, cv = oq + iq - xq, ov + iv - xv
        if not any((oq, ov, iq, iv, xq, xv)):
            continue
        rows.append({"item_id": iid, "code": it["code"], "name": it["name"], "unit": it["unit"], "inv_account": it["inv_account"],
                     "open_q": oq / 1000, "open_v": ov, "in_q": iq / 1000, "in_v": iv, "out_q": xq / 1000, "out_v": xv,
                     "close_q": cq / 1000, "close_v": cv})
        for k, v in (("open_v", ov), ("in_v", iv), ("out_v", xv), ("close_v", cv)):
            tot[k] += v
    # đối chiếu giá trị tồn kho với số dư sổ cái của các tài khoản kho
    end = month_end(m_to)
    gl = []
    for a in conn.execute("SELECT code, name FROM accounts WHERE tenant_id=? AND postable=1 ORDER BY code", (tid,)):
        if not a["code"].startswith(ledger.INVENTORY_PREFIXES):
            continue
        net = conn.execute(
            "SELECT COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
            " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.account_code=?", (tid, end, a["code"])).fetchone()["n"]
        stock = sum(r["close_v"] for r in rows if r["inv_account"] == a["code"])
        if net or stock:
            gl.append({"account": a["code"], "name": a["name"], "stock_value": stock, "gl_balance": net, "diff": net - stock})
    # tháng có giá vốn tính ra nhưng chưa lập (hoặc lệch) chứng từ giá vốn
    cogs = _cogs_totals(conn, tid)
    computed = {}
    for s in series.values():
        for mon, r in s.items():
            computed[mon] = computed.get(mon, 0) + r["out_v"]
    pending = [{"month": mon, "computed": computed.get(mon, 0), "posted": cogs.get(mon, 0)}
               for mon in sorted(set(computed) | set(cogs))
               if mon <= m_to and computed.get(mon, 0) != cogs.get(mon, 0)]
    return {"from_month": m_from, "to_month": m_to, "rows": rows, "totals": tot, "negative": negative,
            "gl_check": gl, "pending": pending}


def card(conn, tid, item_id, m_from, m_to):
    it = conn.execute("SELECT * FROM items WHERE id=? AND tenant_id=?", (item_id, tid)).fetchone()
    if not it:
        raise ApiError(404, "Không tìm thấy mã hàng")
    s = _all_series(conn, tid).get(item_id, {})
    oq, ov = _state_before(s, m_from)
    bal = oq
    rows = []
    q = ("SELECT m.date, v.no, v.id AS vid, v.description, m.direction AS d, m.qty_milli AS q, m.amount AS a"
         " FROM stock_moves m JOIN vouchers v ON v.id=m.voucher_id WHERE m.tenant_id=? AND m.item_id=? AND v.status='posted'"
         " AND m.date BETWEEN ? AND ? ORDER BY m.date, v.id, m.seq")
    for r in conn.execute(q, (tid, item_id, month_start(m_from), month_end(m_to))):
        bal += r["q"] if r["d"] == "in" else -r["q"]
        rows.append({"date": r["date"], "no": r["no"], "voucher_id": r["vid"], "description": r["description"],
                     "in_q": r["q"] / 1000 if r["d"] == "in" else 0, "in_v": r["a"] if r["d"] == "in" else 0,
                     "out_q": r["q"] / 1000 if r["d"] == "out" else 0, "balance_q": bal / 1000})
    return {"item": {"id": it["id"], "code": it["code"], "name": it["name"], "unit": it["unit"]},
            "from_month": m_from, "to_month": m_to, "open_q": oq / 1000, "open_v": ov, "rows": rows,
            "monthly": [{"month": mon, "avg_cost_note": None, **{k: (v / 1000 if k.endswith("_q") else v) for k, v in r.items() if k != "neg"}}
                        for mon, r in s.items() if m_from <= mon <= m_to]}


def _costing_tx(conn, user, m_from, m_to):
    tid = user["tenant_id"]
    if m_from > m_to:
        raise ApiError(400, "Từ tháng phải trước hoặc bằng đến tháng")
    if not conn.execute("SELECT 1 FROM accounts WHERE tenant_id=? AND code=? AND postable=1 AND active=1", (tid, COGS_ACCT)).fetchone():
        raise ApiError(400, f"Tài khoản {COGS_ACCT} chưa có hoặc đã ngừng sử dụng")
    items = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM items WHERE tenant_id=?", (tid,))}
    series = _all_series(conn, tid)
    bad = [f"{items[iid]['code']} (tháng {mon[5:]}/{mon[:4]})"
           for iid, s in series.items() for mon, r in s.items() if r["neg"] and mon <= m_to]
    if bad:
        raise ApiError(400, "Xuất quá số lượng tồn kho, không thể tính giá xuất: " + "; ".join(bad))
    lock = ledger.get_settings(conn, tid).get("lock_date") or ""
    plan = []
    for mon in months_between(m_from, m_to):
        desc = f"Giá vốn hàng bán tháng {mon[5:]}/{mon[:4]}"
        lines = [{"description": f"Giá vốn {items[iid]['code']} - {items[iid]['name']}"[:200], "debit_account": COGS_ACCT,
                  "credit_account": items[iid]["inv_account"], "amount": s[mon]["out_v"]}
                 for iid, s in sorted(series.items(), key=lambda kv: items[kv[0]]["code"])
                 if mon in s and s[mon]["out_v"] > 0]
        old = [r["id"] for r in conn.execute(
            "SELECT id FROM vouchers WHERE tenant_id=? AND vtype='cogs' AND description=? AND date=?", (tid, desc, month_end(mon)))]
        if (lines or old) and lock and month_end(mon) <= lock:
            raise ApiError(409, f"Tháng {mon[5:]}/{mon[:4]} đã khóa sổ, không thể tính lại giá vốn")
        plan.append((mon, desc, lines, old))
    result, removed = [], 0
    for mon, desc, lines, old in plan:
        for vid in old:
            ledger.delete_voucher_tx(conn, user, vid)
            removed += 1
        if lines:
            vid = ledger.save_voucher_tx(conn, user, None, {"date": month_end(mon), "description": desc, "lines": lines},
                                      vtype="cogs", post=True)
            result.append({"month": mon, "voucher_id": vid, "total": sum(x["amount"] for x in lines)})
    return {"months": result, "replaced": removed}


def costing(conn, user, m_from, m_to):
    with db.tx(conn):
        return _costing_tx(conn, user, m_from, m_to)
