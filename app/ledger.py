"""Lõi sổ cái: dựng bút toán kép từ chứng từ, ghi sổ, khoá sổ.

Nguyên tắc: mọi chứng từ đều quy về các dòng bút toán một bên (Nợ hoặc Có); tổng Nợ phải
bằng tổng Có; tài khoản phải là tài khoản chi tiết đang dùng; tài khoản theo dõi đối tượng
(131, 331, ...) bắt buộc có đối tượng; không sửa chứng từ trong kỳ đã khoá sổ.
"""
import json

from . import audit as aud
from . import db, seed
from .util import ApiError, need_date, need_int, need_str, now

VTYPES = {
    "general": ("CT", "Chứng từ nghiệp vụ khác"),
    "cash_receipt": ("PT", "Phiếu thu"),
    "cash_payment": ("PC", "Phiếu chi"),
    "bank_receipt": ("BC", "Giấy báo có"),
    "bank_payment": ("BN", "Giấy báo nợ"),
    "purchase": ("MH", "Mua hàng"),
    "sale": ("BH", "Bán hàng"),
    "opening": ("SD", "Số dư đầu kỳ"),
    "closing": ("KC", "Kết chuyển cuối kỳ"),
    "cogs": ("GV", "Giá vốn hàng bán"),
    "depreciation": ("KH", "Khấu hao tài sản cố định"),
    "revaluation": ("DG", "Đánh giá lại số dư ngoại tệ"),
    "reclass": ("PL", "Phân loại lại kỳ hạn"),
    "rollover": ("CN", "Kết chuyển lợi nhuận đầu năm"),
    "payroll": ("LG", "Lương và các khoản trích theo lương"),
    "costing": ("GT", "Tập hợp chi phí, giá thành"),
    "tax": ("TX", "Thuế"),
}
INVENTORY_PREFIXES = ("152", "153", "155", "156")
MONEY_PREFIX = {"cash_receipt": "111", "cash_payment": "111", "bank_receipt": "112", "bank_payment": "112"}
MAX_ROWS = 300            # chứng từ người dùng nhập tay
# chứng từ hệ thống tự sinh: nhiều dòng (mỗi mặt hàng, tài sản một dòng); nhập theo dạng dòng Nợ/Có/số tiền như chứng từ khác
AUTO_TYPES = ["closing", "cogs", "depreciation", "rollover", "payroll", "costing", "tax"]
# 'revaluation' và 'reclass' có cách nhập riêng (xem build); cùng giới hạn số dòng như chứng từ tự sinh
MAX_AUTO_ROWS = 5000


def register_vtype(code, prefix, label, auto=True):
    """Mô-đun mở rộng khai báo loại chứng từ mới. auto=True: nhập như chứng từ khác (Nợ/Có/số tiền), cho phép nhiều dòng."""
    import re
    if not re.fullmatch(r"[a-z_]{3,20}", code) or not re.fullmatch(r"[A-Z]{2}", prefix):
        raise ValueError("mã loại hoặc tiền tố chứng từ không hợp lệ")
    if code in VTYPES:
        return
    if any(v[0] == prefix for v in VTYPES.values()):
        raise ValueError(f"tiền tố {prefix} đã dùng")
    VTYPES[code] = (prefix, label)
    if auto:
        AUTO_TYPES.append(code)


def get_settings(conn, tid):
    s = dict(seed.DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key, value FROM settings WHERE tenant_id=?", (tid,)):
        s[r["key"]] = r["value"]
    return s


def vat_rates(settings):
    return [int(x) for x in settings["vat_rates"].split(",") if x.strip() != ""]


def need_qty(v, field):
    """Số lượng tối đa 3 chữ số thập phân, trả về đơn vị phần nghìn (số nguyên)."""
    from decimal import Decimal, InvalidOperation
    if isinstance(v, bool) or v in (None, ""):
        raise ApiError(400, f"{field} không được để trống")
    if not str(v).isascii() or len(str(v)) > 40:
        raise ApiError(400, f"{field} không hợp lệ")
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        raise ApiError(400, f"{field} không hợp lệ")
    if not d.is_finite() or d <= 0 or d > Decimal("1000000000"):
        raise ApiError(400, f"{field} phải lớn hơn 0 và không vượt quá 1.000.000.000")
    milli = d * 1000
    if milli != milli.to_integral_value():
        raise ApiError(400, f"{field} chỉ được tối đa 3 chữ số thập phân")
    return int(milli)


def vat_amount(amount, rate):
    """Làm tròn nửa lên theo từng dòng hàng, tính bằng số nguyên."""
    return (amount * rate + 50) // 100


def assert_unlocked(settings, date):
    lock = settings.get("lock_date") or ""
    if lock and date <= lock:
        raise ApiError(409, f"Kỳ kế toán đã khóa sổ đến hết ngày {lock[8:]}/{lock[5:7]}/{lock[:4]}")


# ---- thuộc tính mở rộng của dòng bút toán: phân loại báo cáo, đối tượng tập hợp chi phí, ngoại tệ ----
import re as _re
from decimal import Decimal as _Dec, InvalidOperation as _Inv

from . import fs_mapping

MONETARY = ("111", "112", "113", "128", "1381", "1388", "131", "141", "244", "331", "334", "338", "341", "343", "344")
OBJ_RE = _re.compile(r"[A-Za-z0-9._-]{1,20}")
CUR_RE = _re.compile(r"[A-Z]{3}")
FX_MAX_CENTS = 10**13
MAX_LINE = 10**13          # trần số tiền một dòng bút toán (đồng): tổng vẫn nằm trong khoảng số nguyên chính xác của trình duyệt
MAX_VOUCHERS = 500_000     # hạn mức số chứng từ mỗi doanh nghiệp (báo cáo duyệt toàn bộ dòng của kỳ)


def is_monetary(account):
    return account.startswith(MONETARY)


def class_options(account):
    """Các phân loại báo cáo cho một tài khoản (danh sách (mã, nhãn)) hoặc None nếu tài khoản không cần phân loại."""
    best = None
    for prefix, opts in fs_mapping.CLASS_OPTIONS:
        if account.startswith(prefix) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, opts)
    return best[1] if best else None


def need_class(account, v, label):
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or len(v) > 4:
        raise ApiError(400, f"{label}: phân loại không hợp lệ")
    opts = class_options(account)
    if not opts or v not in {c for c, _ in opts}:
        raise ApiError(400, f"{label}: phân loại '{v}' không áp dụng cho TK {account}")
    return v


def need_object(v, label):
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or not OBJ_RE.fullmatch(v):
        raise ApiError(400, f"{label}: mã đối tượng tập hợp chi phí chỉ gồm chữ, số, . _ - (tối đa 20 ký tự)")
    return v


def _dec(v, field, places, maxv):
    if isinstance(v, bool) or v in (None, ""):
        raise ApiError(400, f"{field} không được để trống")
    s = str(v)
    if not s.isascii() or len(s) > 40:      # Decimal chấp nhận cả chữ số Unicode (Ả Rập, Thái...): chỉ nhận chữ số ASCII
        raise ApiError(400, f"{field} không hợp lệ")
    try:
        d = _Dec(s)
    except _Inv:
        raise ApiError(400, f"{field} không hợp lệ")
    if not d.is_finite() or d <= 0 or d > maxv:
        raise ApiError(400, f"{field} phải lớn hơn 0 và không vượt quá {maxv}")
    scaled = d * (10 ** places)
    if scaled != scaled.to_integral_value():
        raise ApiError(400, f"{field} chỉ được tối đa {places} chữ số thập phân")
    return int(scaled)


def need_fx(r, label):
    """Ngoại tệ trên một dòng: trả về None hoặc (mã tiền, số tiền ngoại tệ theo 1/100, tỷ giá theo 1/1000 đồng, số tiền VND).
    VND = làm tròn nửa lên (số ngoại tệ × tỷ giá)."""
    cur = r.get("currency")
    if cur in (None, ""):
        if r.get("fx_amount") not in (None, "") or r.get("rate") not in (None, ""):
            raise ApiError(400, f"{label}: thiếu mã ngoại tệ")
        return None
    if not isinstance(cur, str) or not CUR_RE.fullmatch(cur) or cur == "VND":
        raise ApiError(400, f"{label}: mã ngoại tệ gồm 3 chữ cái in hoa (ví dụ USD), không phải VND")
    cents = _dec(r.get("fx_amount"), f"{label}: số tiền ngoại tệ", 2, 10**11)
    milli = _dec(r.get("rate"), f"{label}: tỷ giá", 3, 10**7)
    vnd = (cents * milli + 50000) // 100000
    if vnd < 1:
        raise ApiError(400, f"{label}: số tiền quy đổi phải lớn hơn 0")
    if vnd > MAX_LINE:
        raise ApiError(400, f"{label}: số tiền quy đổi vượt giới hạn {MAX_LINE:,} đ".replace(",", "."))
    return cur, cents, milli, vnd


def need_branch(conn, tid, code):
    if code in (None, ""):
        return ""
    if not isinstance(code, str) or not OBJ_RE.fullmatch(code):
        raise ApiError(400, "Mã chi nhánh không hợp lệ")
    row = conn.execute("SELECT active FROM branches WHERE tenant_id=? AND code=?", (tid, code)).fetchone()
    if row is None:
        raise ApiError(400, f"Chi nhánh {code} không tồn tại")
    if not row["active"]:
        raise ApiError(400, f"Chi nhánh {code} đã ngừng sử dụng")
    return code


class Builder:
    def __init__(self, conn, tid):
        self.accts = {
            r["code"]: r for r in conn.execute("SELECT * FROM accounts WHERE tenant_id=?", (tid,))
        }
        self.conn, self.tid = conn, tid
        self._partners, self._items = {}, {}   # bộ nhớ đệm tra cứu theo id (luôn kèm tenant_id)
        self.entries = []
        self.moves = []
        self.default_pid = None

    def item(self, row, i, direction, account, amount):
        """Đọc mã hàng và số lượng trên dòng chứng từ; ghi nhận một dòng nhập hoặc xuất kho."""
        iid = row.get("item_id")
        if iid in (None, ""):
            return None
        iid = need_int(iid, f"Dòng {i}: mã hàng", 1, 2**62)
        if iid not in self._items:
            self._items[iid] = self.conn.execute("SELECT * FROM items WHERE id=? AND tenant_id=?", (iid, self.tid)).fetchone()
        it = self._items[iid]
        if it is None:
            raise ApiError(400, f"Dòng {i}: mã hàng không tồn tại")
        if not it["active"]:
            raise ApiError(400, f"Dòng {i}: mã hàng {it['code']} đã ngừng sử dụng")
        qty = need_qty(row.get("quantity"), f"Dòng {i}: số lượng")
        if direction == "in" and account != it["inv_account"]:
            raise ApiError(400, f"Dòng {i}: hàng {it['code']} nhập vào TK {it['inv_account']}, không phải TK {account}")
        self.moves.append({"item_id": iid, "direction": direction, "qty_milli": qty,
                           "amount": amount if direction == "in" else 0})
        return {"item_id": iid, "quantity": qty / 1000}

    def acct(self, code, label):
        a = self.accts.get(code)
        if a is None:
            raise ApiError(400, f"{label}: tài khoản {code or '(trống)'} không tồn tại")
        if not a["postable"]:
            raise ApiError(400, f"{label}: tài khoản {code} là tài khoản tổng hợp, hãy chọn tài khoản chi tiết")
        if not a["active"]:
            raise ApiError(400, f"{label}: tài khoản {code} đã ngừng sử dụng")
        return a

    def pid(self, v, label="Đối tượng"):
        if v in (None, ""):
            return None
        v = need_int(v, label, 1, 2**62)
        if v not in self._partners:
            self._partners[v] = self.conn.execute(
                "SELECT 1 FROM partners WHERE id=? AND tenant_id=?", (v, self.tid)).fetchone() is not None
        if not self._partners[v]:
            raise ApiError(400, f"{label} không tồn tại")
        return v

    def _entry(self, code, debit, credit, contra, pid, desc, ex=None):
        a = self.accts[code]
        ex = ex or {}
        if debit > MAX_LINE or credit > MAX_LINE:
            raise ApiError(400, f"Số tiền một dòng bút toán vượt giới hạn {MAX_LINE:,} đ".replace(",", "."))
        self.entries.append({
            "account": code, "debit": debit, "credit": credit, "contra": contra,
            "partner_id": (pid or self.default_pid) if a["tracks_partner"] else None,
            "description": desc,
            "cls": ex.get("cls", ""), "obj": ex.get("obj", ""),
            "fx_cur": ex.get("fx_cur", ""), "fx_amt": ex.get("fx_amt", 0), "fx_rate": ex.get("fx_rate", 0),
        })

    def pair(self, dr, cr, amount, pid, desc, ex_dr=None, ex_cr=None):
        if dr == cr:
            raise ApiError(400, f"Tài khoản Nợ và Có không được trùng nhau ({dr})")
        self._entry(dr, amount, 0, cr, pid, desc, ex_dr)
        self._entry(cr, 0, amount, dr, pid, desc, ex_cr)

    def single(self, code, debit, credit, pid, desc, ex=None):
        self._entry(code, debit, credit, None, pid, desc, ex)

    def row_extra(self, r, i, dr, cr):
        """Đọc phân loại báo cáo, đối tượng tập hợp chi phí và ngoại tệ trên một dòng nhập.
        Trả về (thuộc tính bên Nợ, thuộc tính bên Có, ngoại tệ hoặc None)."""
        lab = f"Dòng {i}"
        obj = need_object(r.get("object"), lab)
        ex_dr = {"cls": need_class(dr, r.get("dr_class"), lab), "obj": obj}
        ex_cr = {"cls": need_class(cr, r.get("cr_class"), lab), "obj": obj}
        fx = need_fx(r, lab)
        if fx:
            cur, cents, milli, _vnd = fx
            if not (is_monetary(dr) or is_monetary(cr)):
                raise ApiError(400, f"{lab}: ngoại tệ chỉ áp dụng khi có tài khoản tiền tệ (tiền, công nợ, vay...)")
            for ex, acc in ((ex_dr, dr), (ex_cr, cr)):
                if is_monetary(acc):
                    ex.update(fx_cur=cur, fx_amt=cents, fx_rate=milli)
        return ex_dr, ex_cr, fx

    def fx_pair(self, r, i, dr, cr, fx, ex_dr, ex_cr, pid, desc):
        """Tất toán khoản mục tiền tệ có gốc ngoại tệ theo tỷ giá ghi sổ (book_rate): bên tài khoản tiền ghi theo tỷ giá giao dịch
        thực tế (rate), bên còn lại (phải thu, phải trả...) ghi theo tỷ giá ghi sổ; chênh lệch ghi ngay vào TK 515 (lãi) hoặc
        TK 635 (lỗ), theo hướng dẫn xử lý chênh lệch tỷ giá phát sinh trong kỳ (TK 413 mục 1.4.4 Thông tư 99/2025/TT-BTC)."""
        lab = f"Dòng {i}"
        cur, cents, milli, actual = fx
        book_milli = _dec(r.get("book_rate"), f"{lab}: tỷ giá ghi sổ", 3, 10**7)
        cash_dr, cash_cr = dr.startswith(("111", "112", "113")), cr.startswith(("111", "112", "113"))
        if cash_dr == cash_cr:
            raise ApiError(400, f"{lab}: tỷ giá ghi sổ chỉ dùng khi một bên là tài khoản tiền (111, 112, 113) và bên kia là khoản mục tiền tệ")
        other = cr if cash_dr else dr
        if not is_monetary(other):
            raise ApiError(400, f"{lab}: TK {other} không phải khoản mục tiền tệ có gốc ngoại tệ")
        booked = (cents * book_milli + 50000) // 100000
        if booked < 1:
            raise ApiError(400, f"{lab}: số tiền quy đổi theo tỷ giá ghi sổ phải lớn hơn 0")
        diff = actual - booked
        gain, loss = "515", "635"
        self.acct(gain, lab)
        self.acct(loss, lab)
        ex_cash = {**(ex_dr if cash_dr else ex_cr), "fx_rate": milli}
        ex_oth = {**(ex_cr if cash_dr else ex_dr), "fx_rate": book_milli}
        if cash_dr:       # thu tiền: Nợ tiền theo tỷ giá thực tế, Có phải thu theo tỷ giá ghi sổ
            self._entry(dr, actual, 0, cr, pid, desc, ex_cash)
            self._entry(cr, 0, booked, dr, pid, desc, ex_oth)
            if diff > 0:
                self._entry(gain, 0, diff, dr, None, "Lãi chênh lệch tỷ giá: " + desc[:470])
            elif diff < 0:
                self._entry(loss, -diff, 0, dr, None, "Lỗ chênh lệch tỷ giá: " + desc[:470])
        else:             # chi tiền: Nợ phải trả theo tỷ giá ghi sổ, Có tiền theo tỷ giá thực tế
            self._entry(dr, booked, 0, cr, pid, desc, ex_oth)
            self._entry(cr, 0, actual, dr, pid, desc, ex_cash)
            if diff > 0:
                self._entry(loss, diff, 0, cr, None, "Lỗ chênh lệch tỷ giá: " + desc[:470])
            elif diff < 0:
                self._entry(gain, 0, -diff, cr, None, "Lãi chênh lệch tỷ giá: " + desc[:470])
        return {"book_rate": f"{book_milli // 1000}.{book_milli % 1000:03d}"}

    @staticmethod
    def echo(ex_dr, ex_cr, fx):
        """Các trường mở rộng cần lưu lại trong dữ liệu chứng từ để mở lại sửa được."""
        e = {}
        if ex_dr.get("cls"):
            e["dr_class"] = ex_dr["cls"]
        if ex_cr.get("cls"):
            e["cr_class"] = ex_cr["cls"]
        if ex_dr.get("obj"):
            e["object"] = ex_dr["obj"]
        if fx:
            e.update(currency=fx[0], fx_amount=f"{fx[1] // 100}.{fx[1] % 100:02d}", rate=f"{fx[2] // 1000}.{fx[2] % 1000:03d}")
        return e

    def finish(self):
        td = sum(e["debit"] for e in self.entries)
        tc = sum(e["credit"] for e in self.entries)
        if td != tc:
            raise ApiError(400, f"Chứng từ không cân: tổng Nợ {td} khác tổng Có {tc}")
        if td <= 0:
            raise ApiError(400, "Chứng từ phải có số tiền lớn hơn 0")
        for e in self.entries:
            if self.accts[e["account"]]["tracks_partner"] and not e["partner_id"]:
                raise ApiError(400, f"Tài khoản {e['account']} yêu cầu chọn đối tượng (khách hàng, nhà cung cấp, nhân viên)")
        return td


def build(conn, tid, vtype, p, settings):
    """Kiểm tra dữ liệu và dựng bút toán. Trả về (dữ liệu chuẩn hoá, danh sách bút toán, tổng tiền)."""
    if not isinstance(vtype, str) or vtype not in VTYPES:
        raise ApiError(400, "Loại chứng từ không hợp lệ")
    if not isinstance(p, dict):
        raise ApiError(400, "Dữ liệu chứng từ không hợp lệ")
    b = Builder(conn, tid)
    date = need_date(p.get("date"), "Ngày chứng từ")
    desc = need_str(p.get("description"), "Diễn giải", 500, False)
    b.default_pid = b.pid(p.get("partner_id"))
    clean = {"vtype": vtype, "date": date, "description": desc, "partner_id": b.default_pid,
             "branch": need_branch(conn, tid, p.get("branch"))}
    key = "items" if vtype in ("purchase", "sale") else "lines"
    rows = p.get(key)
    if not isinstance(rows, list) or not rows:
        raise ApiError(400, "Chứng từ cần có ít nhất một dòng")
    limit = MAX_AUTO_ROWS if (vtype in AUTO_TYPES or vtype in ("reclass", "revaluation")) else MAX_ROWS
    if len(rows) > limit:
        raise ApiError(400, f"Chứng từ có quá nhiều dòng (tối đa {limit})")
    if any(not isinstance(r, dict) for r in rows):
        raise ApiError(400, "Dòng chứng từ không hợp lệ")
    out = []

    def line_desc(r, i):
        return need_str(r.get("description") or desc, f"Dòng {i}: diễn giải", 500, False)

    if vtype in MONEY_PREFIX:
        is_in = vtype.endswith("receipt")
        default_money = settings["cash_account" if vtype.startswith("cash") else "bank_account"]
        money = need_str(p.get("money_account") or default_money, "Tài khoản tiền", 10)
        b.acct(money, "Tài khoản tiền")
        if not money.startswith(MONEY_PREFIX[vtype]):
            raise ApiError(400, f"Tài khoản tiền phải thuộc nhóm {MONEY_PREFIX[vtype]}")
        clean["money_account"] = money
        okey = "credit_account" if is_in else "debit_account"
        for i, r in enumerate(rows, 1):
            other = need_str(r.get(okey), f"Dòng {i}: tài khoản {'có' if is_in else 'nợ'}", 10)
            b.acct(other, f"Dòng {i}")
            dr_a, cr_a = (money, other) if is_in else (other, money)
            ex_dr, ex_cr, fx = b.row_extra(r, i, dr_a, cr_a)
            amt = fx[3] if fx else need_int(r.get("amount"), f"Dòng {i}: số tiền", 1)
            pid = b.pid(r.get("partner_id"), f"Dòng {i}: đối tượng")
            d = line_desc(r, i)
            book = {}
            if fx and r.get("book_rate") not in (None, ""):
                book = b.fx_pair(r, i, dr_a, cr_a, fx, ex_dr, ex_cr, pid, d)
            else:
                b.pair(dr_a, cr_a, amt, pid, d, ex_dr, ex_cr)
            out.append({"description": d, okey: other, "amount": amt, "partner_id": pid, **b.echo(ex_dr, ex_cr, fx), **book})

    elif vtype == "general" or vtype in AUTO_TYPES:
        for i, r in enumerate(rows, 1):
            dr = need_str(r.get("debit_account"), f"Dòng {i}: tài khoản nợ", 10)
            cr = need_str(r.get("credit_account"), f"Dòng {i}: tài khoản có", 10)
            b.acct(dr, f"Dòng {i}")
            b.acct(cr, f"Dòng {i}")
            ex_dr, ex_cr, fx = b.row_extra(r, i, dr, cr)
            amt = fx[3] if fx else need_int(r.get("amount"), f"Dòng {i}: số tiền", 1)
            pid = b.pid(r.get("partner_id"), f"Dòng {i}: đối tượng")
            d = line_desc(r, i)
            inv = b.item(r, i, "in", dr, amt)   # nhập kho thành phẩm, vật tư ngay trên chứng từ nghiệp vụ khác (ví dụ nhập kho thành phẩm)
            book = {}
            if fx and r.get("book_rate") not in (None, ""):
                book = b.fx_pair(r, i, dr, cr, fx, ex_dr, ex_cr, pid, d)
            else:
                b.pair(dr, cr, amt, pid, d, ex_dr, ex_cr)
            out.append({"description": d, "debit_account": dr, "credit_account": cr,
                        "amount": amt, "partner_id": pid, **b.echo(ex_dr, ex_cr, fx), **book, **(inv or {})})

    elif vtype in ("purchase", "sale"):
        is_buy = vtype == "purchase"
        st = p.get("settlement") or "payable"
        if not isinstance(st, str):
            raise ApiError(400, "Hình thức thanh toán không hợp lệ")
        base = settings["payable" if is_buy else "receivable"]
        counter = {"payable": base, "cash": settings["cash_account"], "bank": settings["bank_account"]}.get(st)
        if counter is None:
            raise ApiError(400, "Hình thức thanh toán không hợp lệ")
        b.acct(counter, "Tài khoản thanh toán")
        vat_acct = settings["vat_in" if is_buy else "vat_out"]
        allowed = vat_rates(settings)
        clean["settlement"] = st
        clean["invoice_symbol"] = need_str(p.get("invoice_symbol"), "Ký hiệu hóa đơn", 30, False)
        clean["invoice_no"] = need_str(p.get("invoice_no"), "Số hóa đơn", 30, False)
        inv_date = p.get("invoice_date")
        clean["invoice_date"] = need_date(inv_date, "Ngày hóa đơn") if inv_date else ""
        akey = "debit_account" if is_buy else "credit_account"
        for i, r in enumerate(rows, 1):
            acc = need_str(r.get(akey), f"Dòng {i}: tài khoản {'nợ' if is_buy else 'doanh thu'}", 10)
            b.acct(acc, f"Dòng {i}")
            amt = need_int(r.get("amount"), f"Dòng {i}: thành tiền", 1)
            rate = r.get("vat_rate")
            if rate in (None, ""):
                rate = None
            else:
                rate = need_int(rate, f"Dòng {i}: thuế suất", 0, 100)
                if rate not in allowed:
                    raise ApiError(400, f"Dòng {i}: thuế suất {rate} % chưa được bật trong Cài đặt")
                until = settings.get("vat8_until") or ""
                if rate == 8 and until and date > until:
                    raise ApiError(400, f"Dòng {i}: thuế suất 8 % chỉ áp dụng đến hết ngày {until[8:]}/{until[5:7]}/{until[:4]} "
                                        "(Nghị quyết 204/2025/QH15). Nếu đã được gia hạn, quản trị cập nhật ngày này trong Cài đặt sau khi kiểm chứng văn bản.")
            d = line_desc(r, i)
            inv = b.item(r, i, "in" if is_buy else "out", acc, amt)
            ex_acc = {"cls": need_class(acc, r.get("class"), f"Dòng {i}"), "obj": need_object(r.get("object"), f"Dòng {i}")}
            (b.pair(acc, counter, amt, None, d, ex_acc) if is_buy else b.pair(counter, acc, amt, None, d, None, ex_acc))
            vat = vat_amount(amt, rate) if rate else 0
            if vat > 0:
                b.acct(vat_acct, "Tài khoản thuế GTGT")
                vd = ("Thuế GTGT: " + d)[:500]
                (b.pair(vat_acct, counter, vat, None, vd) if is_buy else b.pair(counter, vat_acct, vat, None, vd))
            extra = {k: v for k, v in (("class", ex_acc["cls"]), ("object", ex_acc["obj"])) if v}
            out.append({"description": d, akey: acc, "amount": amt, "vat_rate": rate, **extra, **(inv or {})})

    elif vtype == "reclass":
        # Chuyển một phần số dư của tài khoản từ phân loại này sang phân loại khác (ví dụ nợ dài hạn đến hạn trả sang ngắn hạn);
        # số dư tài khoản không đổi, chỉ đổi cột phân loại báo cáo.
        for i, r in enumerate(rows, 1):
            acc = need_str(r.get("account"), f"Dòng {i}: tài khoản", 10)
            b.acct(acc, f"Dòng {i}")
            side = r.get("side")
            if side not in ("asset", "liability"):
                raise ApiError(400, f"Dòng {i}: chọn khoản mục là tài sản (dư Nợ) hay nợ phải trả (dư Có)")
            c_from = need_class(acc, r.get("from_class"), f"Dòng {i}")
            c_to = need_class(acc, r.get("to_class"), f"Dòng {i}")
            if c_from == c_to:
                raise ApiError(400, f"Dòng {i}: phân loại cũ và phân loại mới phải khác nhau")
            amt = need_int(r.get("amount"), f"Dòng {i}: số tiền", 1)
            pid = b.pid(r.get("partner_id"), f"Dòng {i}: đối tượng")
            d = line_desc(r, i)
            plus, minus = (c_to, c_from) if side == "asset" else (c_from, c_to)
            b.single(acc, amt, 0, pid, d, {"cls": plus})
            b.single(acc, 0, amt, pid, d, {"cls": minus})
            out.append({"description": d, "account": acc, "side": side, "from_class": c_from, "to_class": c_to,
                        "amount": amt, "partner_id": pid})

    elif vtype == "revaluation":
        # Điều chỉnh do đánh giá lại số dư ngoại tệ (app/fxreval.py lập dòng): mỗi dòng một bút toán một bên
        for i, r in enumerate(rows, 1):
            acc = need_str(r.get("account"), f"Dòng {i}: tài khoản", 10)
            b.acct(acc, f"Dòng {i}")
            debit = need_int(r.get("debit") or 0, f"Dòng {i}: Nợ", 0)
            credit = need_int(r.get("credit") or 0, f"Dòng {i}: Có", 0)
            if (debit > 0) == (credit > 0):
                raise ApiError(400, f"Dòng {i}: nhập số tiền Nợ hoặc Có (chỉ một trong hai)")
            pid = b.pid(r.get("partner_id"), f"Dòng {i}: đối tượng")
            cur = r.get("currency") or ""
            if cur and not (isinstance(cur, str) and CUR_RE.fullmatch(cur) and cur != "VND"):
                raise ApiError(400, f"Dòng {i}: mã ngoại tệ không hợp lệ")
            rate = _dec(r.get("rate"), f"Dòng {i}: tỷ giá", 3, 10**7) if cur else 0
            cls = need_class(acc, r.get("class"), f"Dòng {i}")
            d = line_desc(r, i)
            b.single(acc, debit, credit, pid, d, {"cls": cls, "fx_cur": cur, "fx_amt": 0, "fx_rate": rate})
            out.append({"description": d, "account": acc, "debit": debit, "credit": credit, "partner_id": pid,
                        **({"currency": cur, "rate": f"{rate // 1000}.{rate % 1000:03d}"} if cur else {}),
                        **({"class": cls} if cls else {})})

    else:  # opening
        for i, r in enumerate(rows, 1):
            acc = need_str(r.get("account"), f"Dòng {i}: tài khoản", 10)
            b.acct(acc, f"Dòng {i}")
            debit = need_int(r.get("debit") or 0, f"Dòng {i}: dư Nợ", 0)
            credit = need_int(r.get("credit") or 0, f"Dòng {i}: dư Có", 0)
            if (debit > 0) == (credit > 0):
                raise ApiError(400, f"Dòng {i}: nhập số dư Nợ hoặc số dư Có (chỉ một trong hai)")
            pid = b.pid(r.get("partner_id"), f"Dòng {i}: đối tượng")
            inv = None
            if r.get("item_id") not in (None, ""):
                if debit <= 0:
                    raise ApiError(400, f"Dòng {i}: tồn kho đầu kỳ phải nhập ở cột dư Nợ")
                inv = b.item(r, i, "in", acc, debit)
            cls = need_class(acc, r.get("class"), f"Dòng {i}")
            obj = need_object(r.get("object"), f"Dòng {i}")
            b.single(acc, debit, credit, pid, "Số dư đầu kỳ", {"cls": cls, "obj": obj})
            out.append({"account": acc, "debit": debit, "credit": credit, "partner_id": pid,
                        **({"class": cls} if cls else {}), **({"object": obj} if obj else {}), **(inv or {})})

    clean[key] = out
    total = b.finish()
    return clean, b.entries, total, b.moves


def next_no(conn, tid, vtype, date):
    prefix = VTYPES[vtype][0]
    ckey = f"{prefix}{date[2:4]}"
    conn.execute(
        "INSERT INTO counters(tenant_id,key,value) VALUES(?,?,1)"
        " ON CONFLICT(tenant_id,key) DO UPDATE SET value=value+1",
        (tid, ckey),
    )
    n = conn.execute("SELECT value FROM counters WHERE tenant_id=? AND key=?", (tid, ckey)).fetchone()["value"]
    return f"{prefix}{date[2:4]}-{n:05d}"


def _insert_lines(conn, tid, vid, entries):
    conn.executemany(
        "INSERT INTO voucher_lines(tenant_id,voucher_id,seq,account_code,debit,credit,contra_account,partner_id,description,"
        "fs_class,object_code,fx_currency,fx_amount,fx_rate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(tid, vid, i, e["account"], e["debit"], e["credit"], e["contra"], e["partner_id"], e["description"],
          e.get("cls", ""), e.get("obj", ""), e.get("fx_cur", ""), e.get("fx_amt", 0), e.get("fx_rate", 0))
         for i, e in enumerate(entries, 1)],
    )


def save_voucher_tx(conn, user, vid, p, vtype=None, post=False):
    """Lập hoặc sửa chứng từ. PHẢI gọi bên trong giao dịch db.tx() đang mở (dùng cho thao tác gồm nhiều bước)."""
    tid = user["tenant_id"]
    settings = get_settings(conn, tid)
    old = None
    if vid is not None:
        old = conn.execute("SELECT * FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
        if not old:
            raise ApiError(404, "Không tìm thấy chứng từ")
        vtype = old["vtype"]
        assert_unlocked(settings, old["date"])
    clean, entries, total, moves = build(conn, tid, vtype, p, settings)
    assert_unlocked(settings, clean["date"])
    ts = now()
    meta = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if old is None:
        if conn.execute("SELECT COUNT(*) AS n FROM vouchers WHERE tenant_id=?", (tid,)).fetchone()["n"] >= MAX_VOUCHERS:
            raise ApiError(409, f"Đã đạt giới hạn {MAX_VOUCHERS:,} chứng từ mỗi doanh nghiệp".replace(",", "."))
        no = next_no(conn, tid, vtype, clean["date"])
        status = "posted" if post else "draft"
        cur = conn.execute(
            "INSERT INTO vouchers(tenant_id,vtype,no,date,description,partner_id,total,status,meta,"
            "created_by,created_at,updated_at,posted_at,branch_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, vtype, no, clean["date"], clean["description"], clean["partner_id"], total, status,
             meta, user["id"], ts, ts, ts if post else None, clean["branch"]),
        )
        vid = cur.lastrowid
        action = "voucher.create"
    else:
        no = old["no"]
        status = "posted" if post else old["status"]
        conn.execute(
            "UPDATE vouchers SET date=?,description=?,partner_id=?,total=?,status=?,meta=?,updated_at=?,"
            "posted_at=?,branch_code=? WHERE id=? AND tenant_id=?",
            (clean["date"], clean["description"], clean["partner_id"], total, status, meta, ts,
             ts if status == "posted" else None, clean["branch"], vid, tid),
        )
        conn.execute("DELETE FROM voucher_lines WHERE voucher_id=? AND tenant_id=?", (vid, tid))
        conn.execute("DELETE FROM stock_moves WHERE voucher_id=? AND tenant_id=?", (vid, tid))
        action = "voucher.update"
    _insert_lines(conn, tid, vid, entries)
    conn.executemany(
        "INSERT INTO stock_moves(tenant_id,voucher_id,seq,item_id,direction,qty_milli,amount,date) VALUES(?,?,?,?,?,?,?,?)",
        [(tid, vid, i, mv["item_id"], mv["direction"], mv["qty_milli"], mv["amount"], clean["date"])
         for i, mv in enumerate(moves, 1)])
    aud.audit(conn, tid, user, action, "voucher", vid, f"{no}; {clean['date']}; {total}; {status}")
    return vid


def save_voucher(conn, user, vid, p, vtype=None, post=False):
    with db.tx(conn):
        return save_voucher_tx(conn, user, vid, p, vtype, post)

def set_status(conn, user, vid, status):
    tid = user["tenant_id"]
    with db.tx(conn):
        v = conn.execute("SELECT * FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
        if not v:
            raise ApiError(404, "Không tìm thấy chứng từ")
        assert_unlocked(get_settings(conn, tid), v["date"])
        if v["status"] == status:
            return
        conn.execute(
            "UPDATE vouchers SET status=?, posted_at=?, updated_at=? WHERE id=? AND tenant_id=?",
            (status, now() if status == "posted" else None, now(), vid, tid),
        )
        aud.audit(conn, tid, user, "voucher.post" if status == "posted" else "voucher.unpost",
                  "voucher", vid, f"{v['no']}; {v['date']}; {v['total']}")


def delete_voucher_tx(conn, user, vid):
    """Xóa chứng từ. PHẢI gọi bên trong giao dịch db.tx() đang mở."""
    tid = user["tenant_id"]
    v = conn.execute("SELECT * FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
    if not v:
        raise ApiError(404, "Không tìm thấy chứng từ")
    assert_unlocked(get_settings(conn, tid), v["date"])
    conn.execute("DELETE FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid))
    aud.audit(conn, tid, user, "voucher.delete", "voucher", vid, f"{v['no']}; {v['date']}; {v['total']}")


def delete_voucher(conn, user, vid):
    with db.tx(conn):
        delete_voucher_tx(conn, user, vid)


def get_voucher(conn, tid, vid):
    v = conn.execute(
        "SELECT v.*, p.code AS partner_code, p.name AS partner_name FROM vouchers v"
        " LEFT JOIN partners p ON p.id=v.partner_id WHERE v.id=? AND v.tenant_id=?", (vid, tid),
    ).fetchone()
    if not v:
        raise ApiError(404, "Không tìm thấy chứng từ")
    entries = [
        dict(r) for r in conn.execute(
            "SELECT l.seq, l.account_code, a.name AS account_name, l.debit, l.credit, l.contra_account,"
            " l.partner_id, l.description, l.fs_class, l.object_code, l.fx_currency, l.fx_amount, l.fx_rate FROM voucher_lines l"
            " JOIN accounts a ON a.tenant_id=l.tenant_id AND a.code=l.account_code"
            " WHERE l.voucher_id=? AND l.tenant_id=? ORDER BY l.seq", (vid, tid))
    ]
    voucher = {k: v[k] for k in v.keys() if k != "meta"}
    return {"voucher": voucher, "meta": json.loads(v["meta"]), "entries": entries}


def _like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_vouchers(conn, tid, vtype=None, frm=None, to=None, status=None, q=None, limit=200, offset=0):
    sql = (
        "SELECT v.id, v.vtype, v.no, v.date, v.description, v.total, v.status,"
        " p.code AS partner_code, p.name AS partner_name,"
        " json_extract(v.meta, '$.invoice_no') AS invoice_no"
        " FROM vouchers v LEFT JOIN partners p ON p.id=v.partner_id WHERE v.tenant_id=?"
    )
    args = [tid]
    if vtype:
        sql += " AND v.vtype=?"; args.append(vtype)
    if frm:
        sql += " AND v.date>=?"; args.append(frm)
    if to:
        sql += " AND v.date<=?"; args.append(to)
    if status:
        sql += " AND v.status=?"; args.append(status)
    if q:
        sql += (" AND (v.no LIKE ? ESCAPE '\\' OR v.description LIKE ? ESCAPE '\\'"
                " OR p.name LIKE ? ESCAPE '\\' OR json_extract(v.meta,'$.invoice_no') LIKE ? ESCAPE '\\')")
        args += [_like(q)] * 4
    sql += " ORDER BY v.date DESC, v.id DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    return [dict(r) for r in conn.execute(sql, args)]
