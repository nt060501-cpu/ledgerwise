"""Nghiệp vụ cuối kỳ và đầu năm: kết chuyển lợi nhuận đầu năm (4212 sang 4211), đánh giá lại số dư ngoại tệ, số dư theo phân loại.

Tất cả thao tác ghi chạy trong một giao dịch db.tx: lập lại cho cùng ngày sẽ thay chứng từ cũ (chưa khóa sổ) mà không nhân đôi.
"""
import re

from . import db, ledger
from .util import ApiError, need_date

RETAINED_PREV, RETAINED_CUR = "4211", "4212"
GAIN_ACCT, LOSS_ACCT = "515", "635"


# ---------------------------------------------------------------- kết chuyển lợi nhuận đầu năm
def _rollover_desc(year):
    return f"Kết chuyển lợi nhuận sau thuế chưa phân phối năm nay sang năm trước, đầu năm {year}"


def rollover_amount(conn, tid, year):
    """Số dư ròng TK 4212 (Nợ trừ Có) đến hết 31/12 năm trước, không tính chứng từ kết chuyển đầu năm cùng ngày."""
    day = f"{year}-01-01"
    return conn.execute(
        "SELECT COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
        " WHERE l.tenant_id=? AND v.status='posted' AND l.account_code=? AND v.date < ?",
        (tid, RETAINED_CUR, day)).fetchone()["n"]


def rollover_preview(conn, tid, year):
    net = rollover_amount(conn, tid, year)
    return {"year": year, "date": f"{year}-01-01", "net": net,
            "lines": _rollover_lines(net) if net else []}


def _rollover_lines(net):
    desc = "Kết chuyển lợi nhuận năm trước"
    if net < 0:    # TK 4212 dư Có (lãi): Nợ 4212, Có 4211
        return [{"description": desc, "debit_account": RETAINED_CUR, "credit_account": RETAINED_PREV, "amount": -net}]
    return [{"description": desc, "debit_account": RETAINED_PREV, "credit_account": RETAINED_CUR, "amount": net}]


def rollover_run(conn, user, year):
    tid = user["tenant_id"]
    day = f"{year}-01-01"
    with db.tx(conn):
        old = [r["id"] for r in conn.execute(
            "SELECT id FROM vouchers WHERE tenant_id=? AND vtype='rollover' AND date=?", (tid, day))]
        for vid in old:
            ledger.delete_voucher_tx(conn, user, vid)
        net = rollover_amount(conn, tid, year)
        if net == 0:
            raise ApiError(400, "TK 4212 không có số dư cần kết chuyển (chưa kết chuyển lãi lỗ năm trước hoặc đã chuyển hết)")
        vid = ledger.save_voucher_tx(conn, user, None, {"date": day, "description": _rollover_desc(year),
                                                         "lines": _rollover_lines(net)}, vtype="rollover", post=True)
    return {"voucher_id": vid, "net": net, "replaced": len(old)}


# ---------------------------------------------------------------- số dư theo phân loại
def class_balances(conn, tid, as_of, account=None):
    """Số dư (Nợ trừ Có) của từng (tài khoản, đối tượng, phân loại) có tài khoản được phân loại kỳ hạn."""
    q = ("SELECT l.account_code AS account, l.partner_id AS pid, l.fs_class AS cls, SUM(l.debit - l.credit) AS net"
         " FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ?"
         + (" AND l.account_code LIKE ?" if account else "") + " GROUP BY l.account_code, l.partner_id, l.fs_class HAVING net <> 0"
         " ORDER BY l.account_code, l.partner_id, l.fs_class")
    args = (tid, as_of) + ((account + "%",) if account else ())
    out = []
    for r in conn.execute(q, args):
        if ledger.class_options(r["account"]) is None or r["account"][:3] in ("111", "112", "113"):
            continue
        out.append({"account": r["account"], "partner_id": r["pid"], "class": r["cls"], "net": r["net"]})
    return out


# ---------------------------------------------------------------- đánh giá lại ngoại tệ
_RATE_KEY = re.compile(r"([A-Z]{3})(@[0-9]{3,10})?")


def need_rates(rates):
    """Tỷ giá cuối kỳ: khóa "USD" (mọi tài khoản) hoặc "USD@112" (riêng nhóm tài khoản, ví dụ tiền gửi không kỳ hạn theo tỷ giá
    của ngân hàng nơi mở tài khoản). Giá trị tính theo đơn vị 1/1000 đồng."""
    if not isinstance(rates, dict) or not rates or len(rates) > 30:
        raise ApiError(400, "Cần nhập tỷ giá cuối kỳ cho từng loại ngoại tệ")
    out = {}
    for key, v in rates.items():
        mt = _RATE_KEY.fullmatch(key) if isinstance(key, str) else None
        if not mt or mt.group(1) == "VND":
            raise ApiError(400, f"Mã ngoại tệ {str(key)[:14]!r} không hợp lệ")
        out[key] = ledger._dec(v, f"Tỷ giá {key}", 3, 10**7)
    return out


def _rate_for(rates, cur, account):
    best = None
    for key, v in rates.items():
        c, _, pre = key.partition("@")
        if c != cur:
            continue
        if pre == "":
            best = best or (0, v)
        elif account.startswith(pre) and (best is None or len(pre) > best[0]):
            best = (len(pre), v)
    return None if best is None else best[1]


def _non_monetary(g):
    """Trả trước cho người bán, người mua trả tiền trước bằng ngoại tệ không phải khoản mục tiền tệ (TK 413 mục 1.3):
    không đánh giá lại."""
    return (g["account"].startswith("131") and g["book"] < 0) or (g["account"].startswith("331") and g["book"] > 0)


def fx_groups(conn, tid, as_of):
    q = ("SELECT l.account_code AS account, l.partner_id AS pid, l.fx_currency AS cur, l.fs_class AS cls,"
         " SUM(l.debit - l.credit) AS book,"
         " SUM(CASE WHEN l.debit > 0 THEN l.fx_amount WHEN l.credit > 0 THEN -l.fx_amount ELSE 0 END) AS fx"
         " FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
         " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.fx_currency <> ''"
         " GROUP BY l.account_code, l.partner_id, l.fx_currency, l.fs_class HAVING book <> 0 OR fx <> 0"
         " ORDER BY l.account_code, l.fx_currency, l.partner_id")
    return [dict(r) for r in conn.execute(q, (tid, as_of))]


def _target(fx_cents, rate_milli):
    n = (abs(fx_cents) * rate_milli + 50000) // 100000
    return n if fx_cents >= 0 else -n


def fx_plan(conn, tid, as_of, rates):
    """Tính chênh lệch đánh giá lại từng nhóm (tài khoản, đối tượng, ngoại tệ). diff > 0: số dư ròng bên Nợ tăng."""
    groups = [g for g in fx_groups(conn, tid, as_of) if not _non_monetary(g)]
    missing = sorted({g["cur"] for g in groups if _rate_for(rates, g["cur"], g["account"]) is None})
    if missing:
        raise ApiError(400, "Thiếu tỷ giá cuối kỳ cho: " + ", ".join(missing))
    plan = []
    for g in groups:
        rate = _rate_for(rates, g["cur"], g["account"])
        t = _target(g["fx"], rate)
        plan.append({**g, "rate": rate, "target": t, "diff": t - g["book"]})
    return plan


def _reval_desc(date):
    return f"Đánh giá lại số dư ngoại tệ tại ngày {date}"


def fx_lines(plan):
    """Dòng bút toán: mỗi nhóm có chênh lệch một dòng; chênh lệch thuần ghi vào TK 515 (lãi) hoặc 635 (lỗ)."""
    lines, net = [], 0
    for g in plan:
        d = g["diff"]
        if d == 0:
            continue
        net += d
        row = {"description": f"Đánh giá lại {g['cur']}", "account": g["account"], "partner_id": g["pid"],
               "currency": g["cur"], "rate": f"{g['rate'] // 1000}.{g['rate'] % 1000:03d}", "class": g["cls"]}
        row.update({"debit": d, "credit": 0} if d > 0 else {"debit": 0, "credit": -d})
        lines.append(row)
    if net > 0:
        lines.append({"description": "Lãi chênh lệch tỷ giá do đánh giá lại", "account": GAIN_ACCT, "debit": 0, "credit": net})
    elif net < 0:
        lines.append({"description": "Lỗ chênh lệch tỷ giá do đánh giá lại", "account": LOSS_ACCT, "debit": -net, "credit": 0})
    return lines, net


def fx_preview(conn, tid, as_of, rates):
    plan = fx_plan(conn, tid, as_of, rates)
    lines, net = fx_lines(plan)
    return {"as_of": as_of, "groups": plan, "net": net, "lines": len(lines)}


def fx_run(conn, user, as_of, rates):
    tid = user["tenant_id"]
    desc = _reval_desc(as_of)
    with db.tx(conn):
        old = [r["id"] for r in conn.execute(
            "SELECT id FROM vouchers WHERE tenant_id=? AND vtype='revaluation' AND date=?", (tid, as_of))]
        for vid in old:        # lập lại: xóa chứng từ cũ cùng ngày rồi tính trên số dư đã bỏ chứng từ đó
            ledger.delete_voucher_tx(conn, user, vid)
        plan = fx_plan(conn, tid, as_of, rates)
        lines, net = fx_lines(plan)
        if not lines:
            raise ApiError(400, "Không có chênh lệch đánh giá lại ngoại tệ tại ngày này")
        vid = ledger.save_voucher_tx(conn, user, None, {"date": as_of, "description": desc, "lines": lines},
                                     vtype="revaluation", post=True)
    return {"voucher_id": vid, "net": net, "replaced": len(old), "lines": len(lines)}


def fx_balances(conn, tid, as_of):
    """Số dư ngoại tệ hiện có theo (tài khoản, đối tượng, ngoại tệ) để người dùng đối chiếu."""
    return fx_groups(conn, tid, as_of)
