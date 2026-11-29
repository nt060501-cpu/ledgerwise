"""Báo cáo lưu chuyển tiền tệ (Mẫu B03-DN) theo phương pháp trực tiếp, lập từ sổ cái.

Mỗi chứng từ có dòng tiền được phân tích: dòng tiền ròng của chứng từ (Nợ trừ Có trên các dòng tiền và tương đương tiền) được
phân bổ cho từng dòng đối ứng không phải tiền theo tài khoản và phân loại báo cáo của dòng đó. Dòng đối ứng bên Có là nguồn
thu (số dương), dòng đối ứng bên Nợ là khoản chi (số âm). Chuyển khoản giữa các tài khoản tiền trong cùng chứng từ bị loại.

Tiền và tương đương tiền gồm TK 111, 112, 113 không bị hạn chế sử dụng (phân loại "") và TK 1281, 1288 phân loại "E" (kỳ hạn gốc
không quá 3 tháng). Chứng từ số dư đầu kỳ (opening) tính vào số đầu kỳ (mã 60), chứng từ đánh giá lại ngoại tệ (revaluation)
tính vào chỉ tiêu 61. Cách phân loại theo hướng dẫn lập B03-DN của Thông tư 99/2025/TT-BTC (Công báo 1581 + 1582): các điểm
phải suy luận từ tài khoản đối ứng được ghi ở BUCKET_NOTES để BTC, BQC rà.
"""
import datetime
import itertools

from . import statements
from .fs_mapping import B03_LINES

CASH_ACCTS = ("111", "112", "113")
EQUIV_ACCTS = ("1281", "1288")
EXCLUDED_VTYPES = ("opening", "revaluation")

BUCKET_NOTES = (
    "Dòng tiền được phân loại theo tài khoản đối ứng và phân loại báo cáo của dòng đó; khoản thanh lý TSCĐ, BĐSĐT phải gắn phân loại "
    "\"thanh lý\" (TL) trên dòng doanh thu, thu nhập, chi phí thì mới vào chỉ tiêu 22. Lãi cho vay, lãi tiền gửi có kỳ hạn, cổ tức phải "
    "gắn phân loại I trên TK 515 thì mới vào chỉ tiêu 27, nếu không vào chỉ tiêu 01 (đúng hướng dẫn: lãi tiền gửi không kỳ hạn thuộc 01). "
    "Chi phí đi vay: TK 635 phân loại B hoặc TK 335 vào chỉ tiêu 04. Nợ phải thu từ thanh lý (TK 131 phân loại TL) và nợ mua TSCĐ "
    "(TK 331 phân loại TS) khi thu, trả bằng tiền được xếp vào chỉ tiêu 22, 21. Giao dịch mua bán lại trái phiếu Chính phủ (TK 171) "
    "xếp vào 23, 24 (bên mua)."
)


def _starts(acct, prefixes):
    return acct.startswith(prefixes)


def is_cash_line(acct, cls):
    if _starts(acct, CASH_ACCTS):
        return cls == ""
    if _starts(acct, EQUIV_ACCTS):
        return cls == "E"
    return False


def bucket(acct, cls, inflow):
    """Chỉ tiêu B03 cho một dòng đối ứng không phải tiền. inflow=True: dòng bên Có (nguồn thu tiền)."""
    a = acct
    # tiền bị hạn chế sử dụng, tiền gửi có kỳ hạn trên 3 tháng, cho vay, mua công cụ nợ
    if _starts(a, CASH_ACCTS) or _starts(a, ("1281", "1282", "1283", "1288", "171")):
        return "24" if inflow else "23"
    if _starts(a, ("221", "222", "2281", "2288")):
        return "26" if inflow else "25"
    if _starts(a, ("211", "212", "213", "215", "217", "241")):
        return "22" if inflow else "21"
    if a.startswith("331") and cls == "TS":
        return "22" if inflow else "21"
    if a.startswith("131") and cls == "TL":
        return "22"
    if _starts(a, ("511", "632", "711", "811")) and cls == "TL":
        return "22"
    if a.startswith("515"):
        return ("27" if cls == "I" else "01") if inflow else "07"
    if _starts(a, ("511", "131", "3331", "521", "121")):
        return "01" if inflow else "02"
    if a.startswith("3412"):
        return "33" if inflow else "35"
    if _starts(a, ("341", "343")) or a.startswith("41112"):
        return "33" if inflow else "34"
    if _starts(a, ("411", "419")):
        return "31" if inflow else "32"
    if _starts(a, ("332", "421")):
        return "31" if inflow else "36"
    if a.startswith("3334") or a.startswith("8211"):
        return "06" if inflow else "05"
    if a.startswith("334"):
        return "06" if inflow else "03"
    if a.startswith(("335",)) or (a.startswith("635") and cls == "B"):
        return "06" if inflow else "04"
    if _starts(a, ("331", "151", "152", "153", "154", "155", "156", "157", "158", "133", "242", "6", "635")):
        return "02" if inflow else "02"
    return "06" if inflow else "07"


# Tài khoản có quy tắc phân loại rõ (kể cả các tài khoản hướng dẫn xếp vào "thu khác", "chi khác": 06, 07)
SPECIFIC = ("111", "112", "113", "1281", "1282", "1283", "1288", "171", "221", "222", "2281", "2288", "211", "212", "213",
            "215", "217", "241", "331", "131", "511", "632", "711", "811", "515", "3331", "521", "121", "341", "343", "411",
            "419", "332", "421", "3334", "8211", "334", "335", "635", "151", "152", "153", "154", "155", "156", "157", "158",
            "133", "242", "6", "1383", "141", "244", "333", "338", "344", "352", "353", "356", "138")


def _classified(acct):
    return acct.startswith(SPECIFIC)


def _cash_balance(conn, tid, as_of, branch):
    q = ("SELECT l.account_code AS a, l.fs_class AS c, SUM(l.debit - l.credit) AS n FROM voucher_lines l"
         " JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ?"
         + (" AND v.branch_code = ?" if branch else "") + " GROUP BY l.account_code, l.fs_class")
    args = (tid, as_of) + ((branch,) if branch else ())
    return sum(r["n"] for r in conn.execute(q, args) if is_cash_line(r["a"], r["c"]))


def _period_values(conn, tid, frm, to, branch):
    """Trả về ({mã: số tiền}, danh sách khoản chưa phân loại rõ)."""
    vals = {c: 0 for c in ("01", "02", "03", "04", "05", "06", "07", "21", "22", "23", "24", "25", "26", "27",
                           "31", "32", "33", "34", "35", "36", "60", "61")}
    unclassified = {}
    q = ("SELECT v.id AS vid, v.vtype AS vt, l.account_code AS a, l.fs_class AS c, l.debit AS d, l.credit AS cr"
         " FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.status='posted'"
         " AND v.date BETWEEN ? AND ?" + (" AND v.branch_code = ?" if branch else "") + " ORDER BY v.id, l.seq")
    args = (tid, frm, to) + ((branch,) if branch else ())
    opening_cash = 0
    fx_effect = 0
    for _vid, grp in itertools.groupby(conn.execute(q, args), key=lambda r: r["vid"]):   # theo luồng: chỉ giữ dòng của một chứng từ
        lines = list(grp)
        vt = lines[0]["vt"]
        cash = sum(r["d"] - r["cr"] for r in lines if is_cash_line(r["a"], r["c"]))
        if vt == "opening":
            opening_cash += cash
            continue
        if vt == "revaluation":
            fx_effect += cash
            continue
        if cash == 0:
            continue
        for r in lines:
            if is_cash_line(r["a"], r["c"]):
                continue
            contrib = r["cr"] - r["d"]          # Có: nguồn thu (+), Nợ: khoản chi (-)
            if contrib == 0:
                continue
            code = bucket(r["a"], r["c"], contrib > 0)
            vals[code] += contrib
            if not _classified(r["a"]):
                unclassified[r["a"]] = unclassified.get(r["a"], 0) + contrib
    prev_day = (datetime.date.fromisoformat(frm) - datetime.timedelta(days=1)).isoformat()
    vals["60"] = _cash_balance(conn, tid, prev_day, branch) + opening_cash
    vals["61"] = fx_effect
    return vals, unclassified


def _spec():
    lines = []
    for ln in B03_LINES:
        ln = dict(ln)
        if ln.get("code") and not ln["f"]:
            ln["f"] = [(1, "B", ln["code"])]
        lines.append(ln)
    return {"form": "B03-DN", "title": "BÁO CÁO LƯU CHUYỂN TIỀN TỆ (phương pháp trực tiếp)", "lines": lines}


def build(conn, tid, frm, to, branch=None):
    from .statements import _rows, _same_day_prev_year
    spec = _spec()
    pf = _same_day_prev_year(datetime.date.fromisoformat(frm))
    pt = _same_day_prev_year(datetime.date.fromisoformat(to))
    cur_v, unclassified = _period_values(conn, tid, frm, to, branch)
    prev_v, _ = _period_values(conn, tid, pf.isoformat(), pt.isoformat(), branch)
    cur = statements.evaluate(spec["lines"], lambda kind, arg, opts: cur_v[arg])
    prev = statements.evaluate(spec["lines"], lambda kind, arg, opts: prev_v[arg])
    cash_end = _cash_balance(conn, tid, to, branch)
    ok = cur["70"] == cash_end
    checks = [{"ok": ok, "message": "Tiền và tương đương tiền cuối kỳ (mã 70) bằng số dư các tài khoản tiền trên sổ cái" +
               ("" if ok else f" (lệch {cur['70'] - cash_end} đ; kiểm tra chứng từ tiền có phân loại bị hạn chế sử dụng hoặc "
                              "TK 1281, 1288 chưa gắn phân loại E)")}]
    warnings = []
    if unclassified:
        names = ", ".join(f"{a} ({n:,}".replace(",", ".") + " đ)" for a, n in sorted(unclassified.items()))
        warnings.append("Các dòng đối ứng sau chưa có quy tắc phân loại riêng nên xếp vào chỉ tiêu 06 (thu) hoặc 07 (chi): " + names)
    return {"form": spec["form"], "title": spec["title"], "from": frm, "to": to, "prev_from": pf.isoformat(),
            "prev_to": pt.isoformat(), "branch": branch or "", "rows": _rows(spec, cur, prev), "checks": checks,
            "warnings": warnings, "unmapped": [], "unsupported": [],
            "basis": "Mẫu B03-DN theo Phụ lục IV Thông tư 99/2025/TT-BTC, phương pháp trực tiếp. " + BUCKET_NOTES}
