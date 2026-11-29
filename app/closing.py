"""Kết chuyển cuối kỳ: đưa số phát sinh của tài khoản loại 5, 6, 7, 8 sang TK 911, rồi kết chuyển
lãi (lỗ) từ TK 911 sang TK 421. Lập lại cho cùng kỳ sẽ thay chứng từ kết chuyển cũ (chưa khóa sổ)."""
from . import db, ledger
from .util import ApiError

CLOSING_ACCT = "911"
RETAINED_ACCT = "4212"  # Lợi nhuận sau thuế chưa phân phối năm nay (Phụ lục II Thông tư 99/2025/TT-BTC)
# Chi phí sản xuất (621, 622, 623, 627) phải kết chuyển vào TK 154 khi tính giá thành, không kết chuyển sang 911.
# Hệ thống chưa tính giá thành nên bỏ qua các tài khoản này và cảnh báo.
PRODUCTION_COST = ("621", "622", "623", "627")


def _desc(frm, to):
    return f"Kết chuyển lãi lỗ kỳ {frm} đến {to}"


def compute(conn, tid, frm, to):
    """Trả về (danh sách dòng bút toán, lãi (lỗ) của kỳ). Bỏ qua các dòng đã đối ứng với TK 911."""
    q = ("SELECT l.account_code AS code, SUM(l.debit - l.credit) AS n FROM voucher_lines l"
         " JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?"
         " AND substr(l.account_code,1,1) IN ('5','6','7','8') AND COALESCE(l.contra_account,'') NOT LIKE '911%'"
         " GROUP BY l.account_code HAVING n <> 0 ORDER BY l.account_code")
    lines, profit = [], 0
    for r in conn.execute(q, (tid, frm, to)):
        n = r["n"]
        if r["code"].startswith(PRODUCTION_COST):
            continue
        if n > 0:   # tài khoản dư Nợ (chi phí, giảm trừ doanh thu): Nợ 911, Có tài khoản
            lines.append({"description": "Kết chuyển " + r["code"], "debit_account": CLOSING_ACCT,
                          "credit_account": r["code"], "amount": n})
        else:       # tài khoản dư Có (doanh thu, thu nhập): Nợ tài khoản, Có 911
            lines.append({"description": "Kết chuyển " + r["code"], "debit_account": r["code"],
                          "credit_account": CLOSING_ACCT, "amount": -n})
        profit -= n
    if profit > 0:
        lines.append({"description": "Kết chuyển lãi", "debit_account": CLOSING_ACCT,
                      "credit_account": RETAINED_ACCT, "amount": profit})
    elif profit < 0:
        lines.append({"description": "Kết chuyển lỗ", "debit_account": RETAINED_ACCT,
                      "credit_account": CLOSING_ACCT, "amount": -profit})
    return lines, profit


def skipped_production_costs(conn, tid, frm, to):
    """Chi phí sản xuất có phát sinh trong kỳ nhưng chưa được kết chuyển vào giá thành."""
    q = ("SELECT l.account_code AS code, SUM(l.debit - l.credit) AS n FROM voucher_lines l"
         " JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?"
         " AND (l.account_code LIKE '621%' OR l.account_code LIKE '622%' OR l.account_code LIKE '623%'"
         " OR l.account_code LIKE '627%') GROUP BY l.account_code HAVING n <> 0")
    return [{"code": r["code"], "net": r["n"]} for r in conn.execute(q, (tid, frm, to))]


def _run_tx(conn, user, frm, to):
    tid = user["tenant_id"]
    lines, profit = compute(conn, tid, frm, to)
    if not lines:
        raise ApiError(400, "Không có số phát sinh doanh thu, chi phí để kết chuyển trong kỳ này")
    for code in (CLOSING_ACCT, RETAINED_ACCT):
        if not conn.execute("SELECT 1 FROM accounts WHERE tenant_id=? AND code=? AND postable=1 AND active=1",
                            (tid, code)).fetchone():
            raise ApiError(400, f"Tài khoản {code} chưa có hoặc đã ngừng sử dụng, không thể kết chuyển")
    desc = _desc(frm, to)
    old = [r["id"] for r in conn.execute(
        "SELECT id FROM vouchers WHERE tenant_id=? AND vtype='closing' AND description=? AND date=?", (tid, desc, to))]
    for vid in old:  # lập lại cho cùng kỳ: thay chứng từ cũ (bị chặn nếu kỳ đã khóa sổ)
        ledger.delete_voucher_tx(conn, user, vid)
    vid = ledger.save_voucher_tx(conn, user, None, {"date": to, "description": desc, "lines": lines},
                              vtype="closing", post=True)
    return {"voucher_id": vid, "profit": profit, "replaced": len(old), "lines": len(lines)}


def run(conn, user, frm, to):
    # Đọc chứng từ cũ, xóa và lập mới trong cùng một giao dịch khóa ghi: không nhân đôi, không mất dữ liệu khi lỗi hoặc chạy song song.
    with db.tx(conn):
        return _run_tx(conn, user, frm, to)
