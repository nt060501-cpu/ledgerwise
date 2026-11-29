"""In chứng từ: dữ liệu cho trang in (#/print/<id>) và hàm đọc số tiền thành chữ tiếng Việt.

Trang in nằm ở app/static/modules/print.js. API chỉ đọc (vai trò viewer trở lên), luôn lọc theo tenant_id.
Bố cục khối ký tên là thông lệ, không phải mẫu bắt buộc: chưa đối chiếu với hướng dẫn chứng từ kế toán của
Thông tư 99/2025/TT-BTC (xem docs/2026.11.23-Mo_Dun_Hoa_Don_Nhap_Lieu_In.md).
"""
from .. import ledger
from ..web import route

# ---------------------------------------------------------------- đọc số thành chữ
_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
MAX_WORDS = 10 ** 18


def _group(n, seen_higher):
    """Đọc một nhóm 3 chữ số (1..999). seen_higher: phía trên đã có nhóm khác 0, nên phải đọc đủ
    "không trăm" và "linh" (ví dụ 1.001 là "một nghìn không trăm linh một")."""
    h, t, u = n // 100, (n // 10) % 10, n % 10
    out = []
    if h or seen_higher:
        out.append(_DIGITS[h] + " trăm")
    if t == 0:
        if u:
            if h or seen_higher:
                out.append("linh")
            out.append(_DIGITS[u])
    elif t == 1:
        out.append("mười")
        if u == 5:
            out.append("lăm")
        elif u:
            out.append(_DIGITS[u])
    else:
        out.append(_DIGITS[t] + " mươi")
        if u == 1:
            out.append("mốt")
        elif u == 4:
            out.append("tư")
        elif u == 5:
            out.append("lăm")
        elif u:
            out.append(_DIGITS[u])
    return " ".join(out)


def _below_billion(n, seen_higher):
    parts = []
    for size, name in ((10 ** 6, "triệu"), (10 ** 3, "nghìn"), (1, "")):
        g = (n // size) % 1000
        if g:
            parts.append((_group(g, seen_higher) + " " + name).strip())
            seen_higher = True
    return " ".join(parts)


def _words(n):
    if n < 10 ** 9:
        return _below_billion(n, False)
    q, r = divmod(n, 10 ** 9)
    s = _words(q) + " tỷ"
    return s + (" " + _below_billion(r, True) if r else "")


def number_words(n):
    """Đọc số nguyên thành chữ, không kèm đơn vị tiền. Số âm đọc thêm "âm" ở đầu."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError("cần số nguyên")
    if abs(n) >= MAX_WORDS:
        raise ValueError("số quá lớn để đọc thành chữ")
    if n == 0:
        return _DIGITS[0]
    return ("âm " if n < 0 else "") + _words(abs(n))


def vnd_words(n):
    """Số tiền đồng thành chữ, ví dụ 123456 thành "một trăm hai mươi ba nghìn bốn trăm năm mươi sáu đồng chẵn".

    Quy ước: "mốt" sau "mươi" (hai mươi mốt), "lăm" sau mười và mươi (mười lăm, hai mươi lăm), "tư" khi hàng đơn vị là 4
    và hàng chục từ hai trở lên (hai mươi tư; còn "mười bốn", "một trăm linh bốn"), "linh" khi hàng chục là 0 mà phía trên có số.
    """
    return number_words(n) + " đồng chẵn"


def capitalize_first(s):
    return s[:1].upper() + s[1:]


# ---------------------------------------------------------------- tiêu đề và khối ký tên
TITLES = {
    "cash_receipt": "PHIẾU THU",
    "cash_payment": "PHIẾU CHI",
    "bank_receipt": "GIẤY BÁO CÓ",
    "bank_payment": "GIẤY BÁO NỢ",
    "purchase": "CHỨNG TỪ MUA HÀNG",
    "sale": "CHỨNG TỪ BÁN HÀNG",
    "general": "CHỨNG TỪ KẾ TOÁN",
}
PARTNER_LABEL = {
    "cash_receipt": "Người nộp tiền", "cash_payment": "Người nhận tiền", "bank_receipt": "Đối tượng",
    "bank_payment": "Đối tượng", "purchase": "Nhà cung cấp", "sale": "Khách hàng",
}
SIGNATURES = {
    "cash_receipt": ("Giám đốc", "Kế toán trưởng", "Người nộp tiền", "Người lập phiếu", "Thủ quỹ"),
    "cash_payment": ("Giám đốc", "Kế toán trưởng", "Người nhận tiền", "Người lập phiếu", "Thủ quỹ"),
    "bank_receipt": ("Giám đốc", "Kế toán trưởng", "Người lập biểu"),
    "bank_payment": ("Giám đốc", "Kế toán trưởng", "Người lập biểu"),
    "purchase": ("Giám đốc", "Kế toán trưởng", "Thủ kho", "Người giao hàng", "Người lập phiếu"),
    "sale": ("Giám đốc", "Kế toán trưởng", "Thủ kho", "Người nhận hàng", "Người lập phiếu"),
}
SIGNATURES_DEFAULT = ("Giám đốc", "Kế toán trưởng", "Người lập biểu")


def title_for(vtype):
    if vtype in TITLES:
        return TITLES[vtype]
    label = ledger.VTYPES.get(vtype, ("", "Chứng từ"))[1]
    return ("CHỨNG TỪ " + label.upper())[:80]


def _text(s, maxlen=500):
    return s if isinstance(s, str) and len(s) <= maxlen else ""


@route("GET", "/api/print/([0-9]{1,15})")
def h_print(ctx, m, q, b):
    c, tid = ctx.conn, ctx.tid
    got = ledger.get_voucher(c, tid, int(m.group(1)))          # lọc theo tenant, 404 nếu không thuộc doanh nghiệp
    v, meta = got["voucher"], got["meta"]
    vtype = v["vtype"]
    t = c.execute("SELECT name, tax_code, address FROM tenants WHERE id=?", (tid,)).fetchone()
    entries = [dict(r) for r in c.execute(
        "SELECT l.seq, l.account_code, a.name AS account_name, l.debit, l.credit, l.description,"
        " p.code AS partner_code, p.name AS partner_name FROM voucher_lines l"
        " JOIN accounts a ON a.tenant_id=l.tenant_id AND a.code=l.account_code"
        " LEFT JOIN partners p ON p.id=l.partner_id AND p.tenant_id=l.tenant_id"
        " WHERE l.voucher_id=? AND l.tenant_id=? ORDER BY l.seq", (v["id"], tid))]
    partner = None
    if v.get("partner_id"):
        p = c.execute("SELECT code, name, tax_code, address FROM partners WHERE id=? AND tenant_id=?",
                      (v["partner_id"], tid)).fetchone()
        partner = dict(p) if p else None
    branch = None
    if v.get("branch_code"):
        br = c.execute("SELECT code, name FROM branches WHERE tenant_id=? AND code=?", (tid, v["branch_code"])).fetchone()
        branch = dict(br) if br else {"code": v["branch_code"], "name": ""}
    total = v["total"]
    td = sum(e["debit"] for e in entries)
    tc = sum(e["credit"] for e in entries)
    invoice = None
    if vtype in ("purchase", "sale") and (meta.get("invoice_no") or meta.get("invoice_symbol")):
        invoice = {"symbol": _text(meta.get("invoice_symbol"), 30), "no": _text(meta.get("invoice_no"), 30),
                   "date": _text(meta.get("invoice_date"), 10)}
    return {
        "tenant": dict(t),
        "voucher": {k: v[k] for k in ("id", "vtype", "no", "date", "description", "status", "total")},
        "title": title_for(vtype),
        "type_label": ledger.VTYPES.get(vtype, ("", ""))[1],
        "partner_label": PARTNER_LABEL.get(vtype, "Đối tượng"),
        "partner": partner,
        "branch": branch,
        "invoice": invoice,
        "entries": entries,
        "total_debit": td,
        "total_credit": tc,
        "total": total,
        "amount_words": vnd_words(total),
        "signatures": list(SIGNATURES.get(vtype, SIGNATURES_DEFAULT)),
    }
