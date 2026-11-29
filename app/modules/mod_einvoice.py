"""Sổ hóa đơn điện tử bán ra (ghi nhận và đối chiếu, KHÔNG phát hành).

Phần mềm này không có chữ ký số và không kết nối cơ quan thuế nên KHÔNG tạo hóa đơn có giá trị pháp lý. Mô-đun chỉ:
  - ghi nhận hóa đơn gắn với chứng từ bán hàng (vtype 'sale'), kiểm tra định dạng, đánh số, mã số thuế, ngày lập;
  - xuất tệp JSON nháp để nhập vào hệ thống của nhà cung cấp dịch vụ hóa đơn điện tử (điểm nối InvoiceProvider);
  - đối chiếu sổ hóa đơn với chứng từ bán hàng.
Trạng thái "đã phát hành" nghĩa là người dùng ghi nhận kết quả sau khi nhà cung cấp đã phát hành thật.
Mô-đun không import thư viện mạng và không gọi ra ngoài (có kiểm thử giữ điều này).

Căn cứ pháp lý và trạng thái kiểm chứng: xem LEGAL_BASIS bên dưới và docs/2026.11.23-Mo_Dun_Hoa_Don_Nhap_Lieu_In.md.
"""
import json
import re
import unicodedata

from .. import audit as aud, db, ledger
from ..util import ApiError, need_date, need_int, now, today
from ..web import Raw, csv_response, need_body, paging, period, quota, register_quota, route

db.register_schema("""
CREATE TABLE IF NOT EXISTS einvoices(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  voucher_id INTEGER REFERENCES vouchers(id) ON DELETE SET NULL,
  voucher_no TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'original' CHECK(kind IN ('original','replacement','adjustment')),
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','issued','cancelled','replaced','adjusted')),
  template_no TEXT NOT NULL DEFAULT '',
  symbol TEXT NOT NULL DEFAULT '',
  number INTEGER CHECK(number IS NULL OR (number BETWEEN 1 AND 99999999)),
  invoice_date TEXT NOT NULL,
  buyer_tax_code TEXT NOT NULL DEFAULT '',
  buyer_name TEXT NOT NULL,
  buyer_address TEXT NOT NULL DEFAULT '',
  total_amount INTEGER NOT NULL,
  tax_amount INTEGER NOT NULL DEFAULT 0,
  tax_authority_code TEXT NOT NULL DEFAULT '',
  related_id INTEGER REFERENCES einvoices(id) ON DELETE SET NULL,
  note TEXT NOT NULL DEFAULT '',
  created_by INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_einvoices_no ON einvoices(tenant_id, template_no, symbol, number) WHERE number IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_einvoices_date ON einvoices(tenant_id, invoice_date);
CREATE INDEX IF NOT EXISTS ix_einvoices_voucher ON einvoices(tenant_id, voucher_id);
CREATE INDEX IF NOT EXISTS ix_einvoices_related ON einvoices(tenant_id, related_id);
""")
register_quota("einvoices", 200000)

KINDS = {"original": "Hóa đơn gốc", "replacement": "Hóa đơn thay thế", "adjustment": "Hóa đơn điều chỉnh"}
STATUSES = {"draft": "Nháp", "issued": "Đã phát hành", "cancelled": "Đã hủy", "replaced": "Bị thay thế", "adjusted": "Bị điều chỉnh"}
MAX_NUMBER = 99_999_999          # tối đa 8 chữ số (nguồn thứ cấp, xem LEGAL_BASIS)
MAX_MONEY = 10 ** 13
MAX_RECON_VOUCHERS = 50000
LIST_CAP = 500

TEMPLATE_RE = re.compile(r"[1-9]")
SYMBOL_RE = re.compile(r"[CKck][0-9]{2}[A-Za-z][A-Za-z0-9]{2}")
SYMBOL_TYPE_LETTERS = "TDLMNBGHXF"
CODE_RE = re.compile(r"[A-Za-z0-9]{1,64}")
NUMBER_RE = re.compile(r"[0-9]{1,8}")

# Văn bản pháp lý đã tra cứu ngày 23/11/2026 (chỉ trang HTML, không tải PDF/DOC). Trạng thái kiểm chứng ghi thẳng.
LEGAL_BASIS = [
    {"van_ban": "Nghị định 254/2026/NĐ-CP (30/6/2026, hiệu lực 01/7/2026): hóa đơn điện tử, chứng từ điện tử",
     "nguon": "https://vanban.chinhphu.vn/?pageid=27160&docid=218689",
     "trang_thai": "Đã đối chiếu số hiệu, ngày ban hành, hiệu lực. Các nguồn thứ cấp nêu văn bản này thay thế Nghị định 123/2020/NĐ-CP và "
                   "Nghị định 70/2025/NĐ-CP từ 01/7/2026; chưa đọc nguyên văn điều khoản bãi bỏ (toàn văn chỉ có dạng PDF/DOC)."},
    {"van_ban": "Thông tư 91/2026/TT-BTC (30/6/2026, hiệu lực 01/7/2026): hướng dẫn về hóa đơn điện tử, chứng từ điện tử",
     "nguon": "https://congbao.chinhphu.vn/van-ban/thong-tu-so-91-2026-tt-btc-470171.htm",
     "trang_thai": "Đã đối chiếu số hiệu và hiệu lực. Cấu trúc mẫu số (1 chữ số từ 1 đến 9) và ký hiệu hóa đơn (6 ký tự: C hoặc K, "
                   "2 chữ số năm, 1 chữ cái loại, 2 ký tự tự chọn) lấy từ bài tóm tắt của bên thứ ba: chưa kiểm chứng nguyên văn."},
    {"van_ban": "Điều 10 Nghị định 254/2026/NĐ-CP: nội dung hóa đơn (người mua: tên, địa chỉ, mã số thuế hoặc số định danh cá nhân)",
     "nguon": "https://xaydungchinhsach.chinhphu.vn/huong-dan-noi-dung-phai-co-khi-lap-hoa-don-dien-tu-119260716103037061.htm",
     "trang_thai": "Đã đối chiếu trên Báo điện tử Chính phủ. Quy tắc số hóa đơn tối đa 8 chữ số, đánh số liên tục: chưa kiểm chứng nguyên văn."},
    {"van_ban": "Quyết định 1233/QĐ-CT (27/8/2026) của Cục Thuế: thành phần dữ liệu nghiệp vụ hóa đơn, chứng từ điện tử (thay Quyết định 1306/QĐ-CT)",
     "nguon": "https://luatvietnam.vn/thue/quyet-dinh-1233-qd-ct-2026-quy-dinh-thanh-phan-du-lieu-hoa-don-chung-tu-dien-tu-446016-d1.html",
     "trang_thai": "Chưa kiểm chứng cấu trúc thẻ XML (phụ lục kỹ thuật chỉ có trong tệp DOC/PDF). Vì vậy tệp xuất là JSON nội bộ, không phải XML chuẩn."},
    {"van_ban": "Thông tư 90/2026/TT-BTC (hiệu lực 01/7/2026): đăng ký thuế, cấu trúc mã số thuế 10 chữ số và 13 chữ số",
     "nguon": "https://thuvienphapluat.vn/van-ban/Thue-Phi-Le-Phi/Thong-tu-90-2026-TT-BTC-dang-ky-thue-280130.aspx",
     "trang_thai": "Cấu trúc 10 + 3 chữ số lấy từ bài tóm tắt. Công thức chữ số kiểm tra KHÔNG tìm thấy trong văn bản pháp luật; đã kiểm chứng bằng "
                   "thực nghiệm trên 8 mã số thuế thật công bố công khai (8/8 khớp). Trạng thái: chưa kiểm chứng chính thống."},
]
NOT_ISSUING = ("Phần mềm này không phát hành hóa đơn có giá trị pháp lý: không có chữ ký số, không kết nối cơ quan thuế. "
               "Việc phát hành thật phải thực hiện qua nhà cung cấp dịch vụ hóa đơn điện tử đủ điều kiện theo quy định hiện hành.")


# ------------------------------------------------------------------ kiểm tra dữ liệu dùng chung
_WS = re.compile(r"[ \t\r\n   ]+")


def clean_text(v, field, maxlen, required=False):
    """Chuỗi văn bản người dùng nhập: NFC, gộp khoảng trắng, từ chối ký tự điều khiển và ký tự định dạng ẩn."""
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ApiError(400, f"{field} không hợp lệ")
    if len(v) > maxlen * 4 + 64:
        raise ApiError(400, f"{field} quá dài (tối đa {maxlen} ký tự)")
    s = _WS.sub(" ", unicodedata.normalize("NFC", v)).strip()
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in s):
        raise ApiError(400, f"{field} chứa ký tự điều khiển không hợp lệ")
    if len(s) > maxlen:
        raise ApiError(400, f"{field} quá dài (tối đa {maxlen} ký tự)")
    if required and not s:
        raise ApiError(400, f"{field} không được để trống")
    return s


_MST_WEIGHTS = (31, 29, 23, 19, 17, 13, 7, 5, 3)


def mst_check_digit(first9):
    """Chữ số kiểm tra N10 = 10 - (tổng N1..N9 nhân trọng số 31,29,23,19,17,13,7,5,3) mod 11.
    Trả về None nếu dư bằng 0 (10 - 0 = 10 không phải một chữ số nên không có mã số thuế nào như vậy)."""
    s = sum(int(ch) * w for ch, w in zip(first9, _MST_WEIGHTS)) % 11
    d = 10 - s
    return d if d < 10 else None


def check_tax_code(v):
    """Kiểm tra mã số thuế người mua. Trả về dict {ok, kind, normalized, message, reason}.
    kind: 'org' (10 chữ số), 'branch' (13 chữ số, ghi dạng 0123456789-001), 'person' (12 chữ số, số định danh cá nhân,
    không có chữ số kiểm tra). reason khi lỗi: 'format' (sai định dạng), 'check' (sai chữ số kiểm tra), 'suffix' (mã đơn vị phụ thuộc 000).
    normalized có giá trị cả khi sai chữ số kiểm tra (miễn đúng định dạng)."""
    def bad(msg, reason, normalized=""):
        return {"ok": False, "kind": "", "normalized": normalized, "message": msg, "reason": reason}
    if not isinstance(v, str):
        return bad("Mã số thuế không hợp lệ", "format")
    s = v.strip()
    if not s:
        return bad("Mã số thuế trống", "format")
    if len(s) == 12 and re.fullmatch(r"[0-9]{12}", s):
        return {"ok": True, "kind": "person", "normalized": s, "reason": "",
                "message": "Số định danh cá nhân 12 chữ số (không kiểm tra chữ số kiểm tra)"}
    if len(s) == 13 and re.fullmatch(r"[0-9]{13}", s):
        s = s[:10] + "-" + s[10:]
    mt = re.fullmatch(r"([0-9]{10})(?:-([0-9]{3}))?", s)
    if not mt:
        return bad("Mã số thuế gồm 10 chữ số, 13 chữ số (dạng 0123456789-001) hoặc 12 chữ số số định danh cá nhân", "format")
    head, suffix = mt.group(1), mt.group(2)
    norm = head + ("-" + suffix if suffix else "")
    want = mst_check_digit(head[:9])
    if want is None or str(want) != head[9]:
        return bad("Chữ số kiểm tra của mã số thuế không đúng", "check", norm)
    if suffix is not None and suffix == "000":
        return bad("Mã đơn vị phụ thuộc (3 chữ số cuối) phải từ 001 đến 999", "suffix", norm)
    return {"ok": True, "kind": "branch" if suffix else "org", "normalized": norm, "message": "", "reason": ""}


def check_symbol(template_no, symbol):
    """Kiểm tra ký hiệu mẫu số (1 chữ số 1-9) và ký hiệu hóa đơn (6 ký tự). Trả về (mẫu số, ký hiệu chuẩn hóa, cảnh báo)."""
    warns = []
    tn = template_no.strip() if isinstance(template_no, str) else ""
    if tn and not TEMPLATE_RE.fullmatch(tn):
        raise ApiError(400, "Ký hiệu mẫu số hóa đơn là một chữ số từ 1 đến 9")
    sy = symbol.strip() if isinstance(symbol, str) else ""
    if sy:
        if not SYMBOL_RE.fullmatch(sy):
            raise ApiError(400, "Ký hiệu hóa đơn gồm 6 ký tự: chữ C (có mã của cơ quan thuế) hoặc K (không có mã), "
                                "2 chữ số cuối của năm lập, 1 chữ cái loại hóa đơn, 2 ký tự chữ hoặc số tự chọn (ví dụ C26TAA)")
        sy = sy.upper()
        if sy[3] not in SYMBOL_TYPE_LETTERS:
            warns.append(f"Ký tự loại hóa đơn '{sy[3]}' không có trong danh sách đã tra cứu ({', '.join(SYMBOL_TYPE_LETTERS)}); "
                         "cần đối chiếu Thông tư 91/2026/TT-BTC.")
    return tn, sy, warns


def _like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _number(v):
    if v in (None, ""):
        return None
    if isinstance(v, str):
        if not NUMBER_RE.fullmatch(v):
            raise ApiError(400, "Số hóa đơn chỉ gồm chữ số (tối đa 8 chữ số)")
        v = int(v)
    n = need_int(v, "Số hóa đơn", 1, MAX_NUMBER)
    return n


# ------------------------------------------------------------------ điểm nối nhà cung cấp hóa đơn điện tử
class InvoiceProvider:
    """Điểm nối nhà cung cấp dịch vụ hóa đơn điện tử. Lớp con sau này cài build_draft/render/submit.
    Mô-đun này KHÔNG gọi mạng: submit mặc định từ chối."""
    id = "base"
    label = ""
    can_submit = False

    def build_draft(self, doc):
        return doc

    def render(self, doc):
        """Trả về (bytes, content-type, đuôi tệp)."""
        raise NotImplementedError

    def submit(self, doc):
        raise ApiError(501, "Chưa gắn nhà cung cấp dịch vụ hóa đơn điện tử: phần mềm chỉ xuất tệp nháp.")


class FileProvider(InvoiceProvider):
    id = "file"
    label = "Tệp JSON nháp (nhập thủ công vào hệ thống của nhà cung cấp)"

    def render(self, doc):
        return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8"), "application/json; charset=utf-8", "json"


PROVIDERS = {}


def register_provider(p):
    PROVIDERS[p.id] = p


register_provider(FileProvider())


# ------------------------------------------------------------------ truy vấn dùng chung
COLS = ("id, voucher_id, voucher_no, kind, status, template_no, symbol, number, invoice_date, buyer_tax_code, buyer_name,"
        " buyer_address, total_amount, tax_amount, tax_authority_code, related_id, note, created_at, updated_at")


def _get(c, tid, iid):
    r = c.execute(f"SELECT {COLS} FROM einvoices WHERE id=? AND tenant_id=?", (iid, tid)).fetchone()
    if r is None:
        raise ApiError(404, "Không tìm thấy hóa đơn")
    return r


def _out(r):
    return dict(r)


def voucher_tax(meta):
    """Tiền thuế GTGT của chứng từ bán hàng, tính lại từng dòng đúng như ledger (làm tròn nửa lên)."""
    t = 0
    for it in meta.get("items") or []:
        rate, amt = it.get("vat_rate"), it.get("amount")
        if isinstance(rate, int) and isinstance(amt, int) and not isinstance(rate, bool) and rate:
            t += ledger.vat_amount(amt, rate)
    return t


def _sale_voucher(c, tid, vid):
    r = c.execute("SELECT id, vtype, no, date, total, status, partner_id, meta FROM vouchers WHERE id=? AND tenant_id=?",
                  (vid, tid)).fetchone()
    if r is None:
        raise ApiError(404, "Không tìm thấy chứng từ")
    if r["vtype"] != "sale":
        raise ApiError(400, "Chỉ gắn hóa đơn bán ra với chứng từ loại Bán hàng")
    return r


def _link_voucher(c, tid, v):
    if v in (None, ""):
        return None, ""
    vid = need_int(v, "Chứng từ", 1, 2 ** 62)
    r = c.execute("SELECT id, vtype, no FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
    if r is None:
        raise ApiError(400, "Chứng từ không tồn tại")
    if r["vtype"] != "sale":
        raise ApiError(400, "Chỉ gắn hóa đơn bán ra với chứng từ loại Bán hàng")
    return r["id"], r["no"]


def _number_gap_warning(c, tid, tn, sy, number, exclude_id):
    r = c.execute("SELECT MAX(number) AS mx FROM einvoices WHERE tenant_id=? AND template_no=? AND symbol=? AND number IS NOT NULL AND id<>?",
                  (tid, tn, sy, exclude_id or 0)).fetchone()
    mx = r["mx"] or 0
    if number > mx + 1:
        if mx == 0:
            return [f"Số đầu tiên của ký hiệu {tn}{sy} là {number}, không phải 1 (hợp lệ nếu bắt đầu sử dụng giữa năm)."]
        return [f"Bỏ cách số: ký hiệu {tn}{sy} đang thiếu số từ {mx + 1} đến {number - 1}."]
    return []


def _need_related(c, tid, rid, kind):
    if rid in (None, ""):
        raise ApiError(400, "Hóa đơn thay thế hoặc điều chỉnh phải chọn hóa đơn gốc")
    rid = need_int(rid, "Hóa đơn gốc", 1, 2 ** 62)
    r = c.execute(f"SELECT {COLS} FROM einvoices WHERE id=? AND tenant_id=?", (rid, tid)).fetchone()
    if r is None:
        raise ApiError(400, "Hóa đơn gốc không tồn tại")
    if r["kind"] == "adjustment":
        raise ApiError(400, "Không thay thế hoặc điều chỉnh một hóa đơn điều chỉnh; hãy chọn hóa đơn gốc")
    if kind == "replacement" and r["status"] != "issued":
        raise ApiError(409, "Chỉ thay thế được hóa đơn ở trạng thái Đã phát hành")
    if kind == "adjustment" and r["status"] not in ("issued", "adjusted"):
        raise ApiError(409, "Chỉ điều chỉnh được hóa đơn ở trạng thái Đã phát hành hoặc Bị điều chỉnh")
    return r


def _fields(c, tid, b, kind, status, cur, related):
    """Đọc và kiểm tra trường hóa đơn. cur: dòng hiện có khi sửa, None khi tạo. Trả về (dict, cảnh báo)."""
    def opt(key, default=None):
        if key in b:
            return b[key]
        return cur[key] if cur is not None else default

    warns = []
    tn, sy, w = check_symbol(opt("template_no", ""), opt("symbol", ""))
    warns += w
    number = _number(opt("number"))
    if number is not None and not (tn and sy):
        raise ApiError(400, "Cần nhập cả mẫu số và ký hiệu hóa đơn khi có số hóa đơn")
    if status == "issued" and not (tn and sy and number is not None):
        raise ApiError(400, "Hóa đơn đã phát hành phải có mẫu số, ký hiệu và số hóa đơn do nhà cung cấp cấp")
    inv_date = need_date(opt("invoice_date"), "Ngày lập hóa đơn")
    if inv_date > today():
        raise ApiError(400, "Ngày lập hóa đơn không được sau ngày hiện tại")
    if sy and sy[1:3] != inv_date[2:4]:
        raise ApiError(400, f"Ký hiệu {sy} có năm {sy[1:3]} nhưng ngày lập hóa đơn thuộc năm {inv_date[:4]}")
    raw_tax = opt("buyer_tax_code", "")
    raw_tax = raw_tax.strip() if isinstance(raw_tax, str) else raw_tax
    tax_code = ""
    if raw_tax not in (None, ""):
        res = check_tax_code(raw_tax)
        if not res["ok"]:
            raise ApiError(400, "Mã số thuế người mua: " + res["message"])
        tax_code = res["normalized"]
    name = clean_text(opt("buyer_name"), "Tên người mua", 200, True)
    addr = clean_text(opt("buyer_address", ""), "Địa chỉ người mua", 300)
    lo = -MAX_MONEY if kind == "adjustment" else 0
    total = need_int(opt("total_amount"), "Tổng tiền thanh toán", lo, MAX_MONEY)
    tax = need_int(opt("tax_amount", 0), "Tiền thuế", lo, MAX_MONEY)
    if abs(tax) > abs(total) or (tax and total and (tax > 0) != (total > 0)):
        raise ApiError(400, "Tiền thuế không được lớn hơn tổng tiền thanh toán và phải cùng dấu")
    code = opt("tax_authority_code", "")
    code = code.strip() if isinstance(code, str) else code
    if code not in (None, "") and (not isinstance(code, str) or not CODE_RE.fullmatch(code)):
        raise ApiError(400, "Mã của cơ quan thuế chỉ gồm chữ và số (tối đa 64 ký tự)")
    code = code or ""
    if code and sy and sy[0] == "K":
        raise ApiError(400, "Ký hiệu K là hóa đơn không có mã của cơ quan thuế, không nhập mã")
    if status == "issued" and sy and sy[0] == "C" and not code:
        warns.append("Ký hiệu C là hóa đơn có mã của cơ quan thuế nhưng chưa nhập mã.")
    note = clean_text(opt("note", ""), "Ghi chú", 500)
    if related is not None:
        vid, vno = related["voucher_id"], related["voucher_no"]
        if b.get("voucher_id") not in (None, "", vid):
            raise ApiError(400, "Hóa đơn thay thế hoặc điều chỉnh phải cùng chứng từ với hóa đơn gốc")
    else:
        vid, vno = _link_voucher(c, tid, opt("voucher_id"))
        if vid is None and cur is not None and "voucher_id" not in b:
            vno = cur["voucher_no"]          # giữ số chứng từ cũ khi chứng từ đã bị xóa (hóa đơn thiếu chứng từ)
    return {"template_no": tn, "symbol": sy, "number": number, "invoice_date": inv_date, "buyer_tax_code": tax_code,
            "buyer_name": name, "buyer_address": addr, "total_amount": total, "tax_amount": tax,
            "tax_authority_code": code, "note": note, "voucher_id": vid, "voucher_no": vno}, warns


def _check_unique(c, tid, f, exclude_id):
    if f["number"] is None:
        return
    r = c.execute("SELECT id FROM einvoices WHERE tenant_id=? AND template_no=? AND symbol=? AND number=? AND id<>?",
                  (tid, f["template_no"], f["symbol"], f["number"], exclude_id or 0)).fetchone()
    if r:
        raise ApiError(409, f"Số hóa đơn {f['number']} đã tồn tại với mẫu số {f['template_no']}, ký hiệu {f['symbol']}")


def _check_one_original(c, tid, f, kind, exclude_id):
    if kind == "original" and f["voucher_id"]:
        r = c.execute("SELECT id, symbol, number FROM einvoices WHERE tenant_id=? AND voucher_id=? AND kind='original'"
                      " AND status IN ('draft','issued','adjusted') AND id<>?", (tid, f["voucher_id"], exclude_id or 0)).fetchone()
        if r:
            raise ApiError(409, f"Chứng từ {f['voucher_no']} đã có hóa đơn gốc (mã nội bộ {r['id']}); "
                                "hãy hủy hóa đơn đó hoặc dùng hóa đơn thay thế, điều chỉnh")


def _after_issue(c, tid, kind, related_id):
    """Khi hóa đơn thay thế hoặc điều chỉnh được ghi nhận phát hành thì hóa đơn gốc đổi trạng thái."""
    if kind == "replacement":
        n = c.execute("UPDATE einvoices SET status='replaced', updated_at=? WHERE id=? AND tenant_id=? AND status='issued'",
                      (now(), related_id, tid)).rowcount
    elif kind == "adjustment":
        n = c.execute("UPDATE einvoices SET status='adjusted', updated_at=? WHERE id=? AND tenant_id=? AND status IN ('issued','adjusted')",
                      (now(), related_id, tid)).rowcount
    else:
        return
    if n != 1:
        raise ApiError(409, "Hóa đơn gốc đã đổi trạng thái, không thể ghi nhận hóa đơn thay thế hoặc điều chỉnh này")


def _detail(c, tid, iid, warnings=None):
    r = _get(c, tid, iid)
    d = _out(r)
    d["kind_label"], d["status_label"] = KINDS[r["kind"]], STATUSES[r["status"]]
    d["related"] = None
    if r["related_id"]:
        x = c.execute("SELECT id, kind, status, template_no, symbol, number FROM einvoices WHERE id=? AND tenant_id=?",
                      (r["related_id"], tid)).fetchone()
        d["related"] = dict(x) if x else None
    d["children"] = [dict(x) for x in c.execute(
        "SELECT id, kind, status, template_no, symbol, number FROM einvoices WHERE related_id=? AND tenant_id=? ORDER BY id LIMIT 50",
        (iid, tid))]
    d["warnings"] = warnings or []
    return d


# ------------------------------------------------------------------ API
@route("GET", "/api/einvoice/info")
def h_info(ctx, m, q, b):
    return {"not_issuing": NOT_ISSUING, "legal_basis": LEGAL_BASIS, "kinds": KINDS, "statuses": STATUSES,
            "symbol_type_letters": SYMBOL_TYPE_LETTERS,
            "providers": [{"id": p.id, "label": p.label, "can_submit": p.can_submit} for p in PROVIDERS.values()]}


@route("GET", "/api/einvoice/check-tax-code")
def h_check_tax(ctx, m, q, b):
    return check_tax_code(q.get("mst", "")[:40])


@route("GET", "/api/einvoice/vouchers")
def h_vouchers(ctx, m, q, b):
    limit = min(200, paging(q)[0])
    sql = ("SELECT v.id, v.no, v.date, v.total, v.status, p.name AS partner_name,"
           " (SELECT COUNT(*) FROM einvoices e WHERE e.tenant_id=v.tenant_id AND e.voucher_id=v.id AND e.status<>'cancelled') AS invoice_count"
           " FROM vouchers v LEFT JOIN partners p ON p.id=v.partner_id AND p.tenant_id=v.tenant_id"
           " WHERE v.tenant_id=? AND v.vtype='sale'")
    args = [ctx.tid]
    if q.get("q"):
        sql += " AND (v.no LIKE ? ESCAPE '\\' OR p.name LIKE ? ESCAPE '\\')"
        args += [_like(q["q"][:100])] * 2
    sql += " ORDER BY v.date DESC, v.id DESC LIMIT ?"
    return [dict(r) for r in ctx.conn.execute(sql, args + [limit])]


@route("GET", "/api/einvoice/prefill/([0-9]{1,15})")
def h_prefill(ctx, m, q, b):
    c, tid = ctx.conn, ctx.tid
    v = _sale_voucher(c, tid, int(m.group(1)))
    meta = json.loads(v["meta"])
    p = c.execute("SELECT code, name, tax_code, address FROM partners WHERE id=? AND tenant_id=?", (v["partner_id"], tid)).fetchone() \
        if v["partner_id"] else None
    existing = [dict(r) for r in c.execute(
        "SELECT id, kind, status, template_no, symbol, number FROM einvoices WHERE tenant_id=? AND voucher_id=? ORDER BY id LIMIT 20",
        (tid, v["id"]))]
    return {"voucher_id": v["id"], "voucher_no": v["no"], "voucher_date": v["date"], "invoice_date": min(v["date"], today()),
            "buyer_name": p["name"] if p else "", "buyer_tax_code": p["tax_code"] if p else "",
            "buyer_address": p["address"] if p else "", "total_amount": v["total"], "tax_amount": voucher_tax(meta),
            "invoice_symbol": meta.get("invoice_symbol", ""), "invoice_no": meta.get("invoice_no", ""),
            "existing": existing}


def _list_sql(tid, q):
    sql = f"SELECT {COLS} FROM einvoices WHERE tenant_id=?"
    args = [tid]
    if q.get("from"):
        sql += " AND invoice_date>=?"; args.append(need_date(q["from"], "Từ ngày"))
    if q.get("to"):
        sql += " AND invoice_date<=?"; args.append(need_date(q["to"], "Đến ngày"))
    if q.get("status"):
        if q["status"] not in STATUSES:
            raise ApiError(400, "Trạng thái không hợp lệ")
        sql += " AND status=?"; args.append(q["status"])
    if q.get("voucher_id"):
        if not re.fullmatch(r"[0-9]{1,15}", q["voucher_id"]):
            raise ApiError(400, "Chứng từ không hợp lệ")
        sql += " AND voucher_id=?"; args.append(int(q["voucher_id"]))
    if q.get("q"):
        sql += (" AND (symbol LIKE ? ESCAPE '\\' OR buyer_name LIKE ? ESCAPE '\\' OR buyer_tax_code LIKE ? ESCAPE '\\'"
                " OR voucher_no LIKE ? ESCAPE '\\' OR CAST(number AS TEXT) LIKE ? ESCAPE '\\')")
        args += [_like(q["q"][:100])] * 5
    return sql + " ORDER BY invoice_date DESC, id DESC", args


@route("GET", "/api/einvoice/invoices")
def h_list(ctx, m, q, b):
    sql, args = _list_sql(ctx.tid, q)
    if q.get("format") == "csv":
        rows = ctx.conn.execute(sql + " LIMIT 50000", args).fetchall()
        return csv_response(
            ["Mẫu số", "Ký hiệu", "Số", "Ngày lập", "Loại", "Trạng thái", "MST người mua", "Tên người mua", "Địa chỉ người mua",
             "Tổng tiền thanh toán", "Tiền thuế", "Mã cơ quan thuế", "Số chứng từ", "Ghi chú"],
            [[r["template_no"], r["symbol"], r["number"] if r["number"] is not None else "", r["invoice_date"], KINDS[r["kind"]],
              STATUSES[r["status"]], r["buyer_tax_code"], r["buyer_name"], r["buyer_address"], r["total_amount"], r["tax_amount"],
              r["tax_authority_code"], r["voucher_no"], r["note"]] for r in rows],
            f"{today().replace('-', '.')}-So_Hoa_Don_Dien_Tu.csv")
    limit, offset = paging(q)
    return [_out(r) for r in ctx.conn.execute(sql + " LIMIT ? OFFSET ?", args + [limit, offset])]


@route("GET", "/api/einvoice/invoices/([0-9]{1,15})")
def h_get(ctx, m, q, b):
    return _detail(ctx.conn, ctx.tid, int(m.group(1)))


@route("POST", "/api/einvoice/invoices", role="accountant")
def h_create(ctx, m, q, b):
    b = need_body(b)
    c, tid = ctx.conn, ctx.tid
    kind = b.get("kind", "original")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ApiError(400, "Loại hóa đơn không hợp lệ")
    status = b.get("status", "draft")
    if not isinstance(status, str) or status not in ("draft", "issued"):
        raise ApiError(400, "Trạng thái khi tạo chỉ có thể là Nháp hoặc Đã phát hành")
    if kind == "original" and b.get("related_id") not in (None, ""):
        raise ApiError(400, "Hóa đơn gốc không có hóa đơn liên quan")
    quota(c, "einvoices", tid, "hóa đơn điện tử")
    with db.tx(c):
        related = _need_related(c, tid, b.get("related_id"), kind) if kind != "original" else None
        f, warns = _fields(c, tid, b, kind, status, None, related)
        _check_unique(c, tid, f, None)
        _check_one_original(c, tid, f, kind, None)
        if f["number"] is not None:
            warns += _number_gap_warning(c, tid, f["template_no"], f["symbol"], f["number"], None)
        ts = now()
        iid = c.execute(
            "INSERT INTO einvoices(tenant_id,voucher_id,voucher_no,kind,status,template_no,symbol,number,invoice_date,buyer_tax_code,"
            "buyer_name,buyer_address,total_amount,tax_amount,tax_authority_code,related_id,note,created_by,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, f["voucher_id"], f["voucher_no"], kind, status, f["template_no"], f["symbol"], f["number"], f["invoice_date"],
             f["buyer_tax_code"], f["buyer_name"], f["buyer_address"], f["total_amount"], f["tax_amount"], f["tax_authority_code"],
             related["id"] if related else None, f["note"], ctx.user["id"], ts, ts)).lastrowid
        if status == "issued":
            _after_issue(c, tid, kind, related["id"] if related else None)
        aud.audit(c, tid, ctx.user, "einvoice.create", "einvoice", iid,
                  f"{kind}; {status}; {f['template_no']}{f['symbol']}; số {f['number']}; {f['invoice_date']}; {f['total_amount']}")
    return _detail(c, tid, iid, warns)


@route("PUT", "/api/einvoice/invoices/([0-9]{1,15})", role="accountant")
def h_update(ctx, m, q, b):
    b = need_body(b)
    c, tid, iid = ctx.conn, ctx.tid, int(m.group(1))
    with db.tx(c):
        cur = _get(c, tid, iid)
        warns = []
        if cur["status"] == "draft":
            related = None
            if cur["related_id"]:
                related = c.execute(f"SELECT {COLS} FROM einvoices WHERE id=? AND tenant_id=?", (cur["related_id"], tid)).fetchone()
            f, warns = _fields(c, tid, b, cur["kind"], "draft", cur, related)
            _check_unique(c, tid, f, iid)
            _check_one_original(c, tid, f, cur["kind"], iid)
            if f["number"] is not None:
                warns += _number_gap_warning(c, tid, f["template_no"], f["symbol"], f["number"], iid)
            c.execute(
                "UPDATE einvoices SET voucher_id=?,voucher_no=?,template_no=?,symbol=?,number=?,invoice_date=?,buyer_tax_code=?,buyer_name=?,"
                "buyer_address=?,total_amount=?,tax_amount=?,tax_authority_code=?,note=?,updated_at=? WHERE id=? AND tenant_id=?",
                (f["voucher_id"], f["voucher_no"], f["template_no"], f["symbol"], f["number"], f["invoice_date"], f["buyer_tax_code"],
                 f["buyer_name"], f["buyer_address"], f["total_amount"], f["tax_amount"], f["tax_authority_code"], f["note"], now(),
                 iid, tid))
        else:
            extra = set(b) - {"note", "tax_authority_code", "voucher_id"}
            if extra:
                raise ApiError(409, "Hóa đơn đã phát hành hoặc đã đổi trạng thái: chỉ sửa được ghi chú, mã của cơ quan thuế và (nếu chưa gắn) chứng từ")
            note = clean_text(b.get("note", cur["note"]), "Ghi chú", 500)
            code = b.get("tax_authority_code", cur["tax_authority_code"])
            code = code.strip() if isinstance(code, str) else code
            if code not in (None, "") and (not isinstance(code, str) or not CODE_RE.fullmatch(code)):
                raise ApiError(400, "Mã của cơ quan thuế chỉ gồm chữ và số (tối đa 64 ký tự)")
            if code and cur["symbol"][:1] == "K":
                raise ApiError(400, "Ký hiệu K là hóa đơn không có mã của cơ quan thuế, không nhập mã")
            vid, vno = cur["voucher_id"], cur["voucher_no"]
            if b.get("voucher_id") not in (None, "", cur["voucher_id"]):
                if cur["voucher_id"] is not None:
                    raise ApiError(409, "Hóa đơn đã gắn chứng từ, không đổi được")
                if cur["kind"] != "original":
                    raise ApiError(409, "Chỉ gắn chứng từ cho hóa đơn gốc")
                vid, vno = _link_voucher(c, tid, b["voucher_id"])
                _check_one_original(c, tid, {"voucher_id": vid, "voucher_no": vno}, "original", iid)
            c.execute("UPDATE einvoices SET note=?, tax_authority_code=?, voucher_id=?, voucher_no=?, updated_at=? WHERE id=? AND tenant_id=?",
                      (note, code or "", vid, vno, now(), iid, tid))
        aud.audit(c, tid, ctx.user, "einvoice.update", "einvoice", iid, f"{cur['status']}")
    return _detail(c, tid, iid, warns)


@route("POST", "/api/einvoice/invoices/([0-9]{1,15})/(issue|cancel)", role="accountant")
def h_status(ctx, m, q, b):
    b = need_body(b if b is not None else {})
    c, tid, iid, act = ctx.conn, ctx.tid, int(m.group(1)), m.group(2)
    warns = []
    with db.tx(c):
        cur = _get(c, tid, iid)
        if act == "issue":
            if cur["status"] != "draft":
                raise ApiError(409, "Chỉ ghi nhận phát hành cho hóa đơn đang ở trạng thái Nháp")
            related = None
            if cur["related_id"]:
                related = _need_related(c, tid, cur["related_id"], cur["kind"])
            f, warns = _fields(c, tid, b, cur["kind"], "issued", cur, related)
            _check_unique(c, tid, f, iid)
            _check_one_original(c, tid, f, cur["kind"], iid)
            warns += _number_gap_warning(c, tid, f["template_no"], f["symbol"], f["number"], iid)
            c.execute(
                "UPDATE einvoices SET status='issued',template_no=?,symbol=?,number=?,invoice_date=?,buyer_tax_code=?,buyer_name=?,"
                "buyer_address=?,total_amount=?,tax_amount=?,tax_authority_code=?,note=?,voucher_id=?,voucher_no=?,updated_at=?"
                " WHERE id=? AND tenant_id=?",
                (f["template_no"], f["symbol"], f["number"], f["invoice_date"], f["buyer_tax_code"], f["buyer_name"], f["buyer_address"],
                 f["total_amount"], f["tax_amount"], f["tax_authority_code"], f["note"], f["voucher_id"], f["voucher_no"], now(), iid, tid))
            _after_issue(c, tid, cur["kind"], cur["related_id"])
            aud.audit(c, tid, ctx.user, "einvoice.issue", "einvoice", iid,
                      f"{f['template_no']}{f['symbol']}; số {f['number']}; {f['invoice_date']}; {f['total_amount']}")
        else:
            if cur["status"] != "issued":
                raise ApiError(409, "Chỉ hủy được hóa đơn ở trạng thái Đã phát hành")
            reason = clean_text(b.get("reason", ""), "Lý do hủy", 300, True)
            note = (cur["note"] + "; " if cur["note"] else "") + "Hủy: " + reason
            c.execute("UPDATE einvoices SET status='cancelled', note=?, updated_at=? WHERE id=? AND tenant_id=?",
                      (note[:500], now(), iid, tid))
            aud.audit(c, tid, ctx.user, "einvoice.cancel", "einvoice", iid, f"{cur['template_no']}{cur['symbol']}; số {cur['number']}")
    return _detail(c, tid, iid, warns)


@route("DELETE", "/api/einvoice/invoices/([0-9]{1,15})", role="accountant")
def h_delete(ctx, m, q, b):
    c, tid, iid = ctx.conn, ctx.tid, int(m.group(1))
    with db.tx(c):
        cur = _get(c, tid, iid)
        if cur["status"] != "draft":
            raise ApiError(409, "Chỉ xóa được hóa đơn nháp; hóa đơn đã phát hành phải hủy, thay thế hoặc điều chỉnh")
        c.execute("DELETE FROM einvoices WHERE id=? AND tenant_id=?", (iid, tid))
        aud.audit(c, tid, ctx.user, "einvoice.delete", "einvoice", iid, f"nháp; {cur['invoice_date']}; {cur['total_amount']}")
    return {"ok": True}


# ------------------------------------------------------------------ kiểm tra đánh số và đối chiếu
@route("GET", "/api/einvoice/numbering")
def h_numbering(ctx, m, q, b):
    y = q.get("year") or today()[:4]
    if not re.fullmatch(r"[0-9]{4}", y):
        raise ApiError(400, "Năm không hợp lệ")
    groups, cur = [], None
    for r in ctx.conn.execute(
            "SELECT template_no, symbol, number FROM einvoices WHERE tenant_id=? AND number IS NOT NULL AND substr(invoice_date,1,4)=?"
            " ORDER BY template_no, symbol, number", (ctx.tid, y)):
        key = (r["template_no"], r["symbol"])
        if cur is None or cur["key"] != key:
            cur = {"key": key, "template_no": key[0], "symbol": key[1], "count": 0, "first": r["number"], "last": r["number"],
                   "gaps": [], "gap_total": 0, "_prev": None}
            groups.append(cur)
        if cur["_prev"] is not None and r["number"] > cur["_prev"] + 1:
            cur["gap_total"] += r["number"] - cur["_prev"] - 1
            if len(cur["gaps"]) < 50:
                cur["gaps"].append([cur["_prev"] + 1, r["number"] - 1])
        cur["_prev"], cur["last"] = r["number"], r["number"]
        cur["count"] += 1
    for g in groups:
        g.pop("key"); g.pop("_prev")
        g["starts_at_1"] = g["first"] == 1
    return {"year": y, "groups": groups}


@route("GET", "/api/einvoice/reconcile")
def h_reconcile(ctx, m, q, b):
    frm, to = period(q)
    c, tid = ctx.conn, ctx.tid
    vouchers = c.execute(
        "SELECT v.id, v.no, v.date, v.total, v.status, v.meta, p.name AS partner_name FROM vouchers v"
        " LEFT JOIN partners p ON p.id=v.partner_id AND p.tenant_id=v.tenant_id"
        " WHERE v.tenant_id=? AND v.vtype='sale' AND v.date>=? AND v.date<=? ORDER BY v.date, v.id LIMIT ?",
        (tid, frm, to, MAX_RECON_VOUCHERS + 1)).fetchall()
    truncated = len(vouchers) > MAX_RECON_VOUCHERS
    vouchers = vouchers[:MAX_RECON_VOUCHERS]
    by_voucher = {}
    for r in c.execute(
            "SELECT e.id, e.voucher_id, e.status, e.total_amount, e.tax_amount, e.template_no, e.symbol, e.number FROM einvoices e"
            " JOIN vouchers v ON v.id=e.voucher_id AND v.tenant_id=e.tenant_id"
            " WHERE e.tenant_id=? AND v.vtype='sale' AND v.date>=? AND v.date<=?", (tid, frm, to)):
        by_voucher.setdefault(r["voucher_id"], []).append(r)
    missing_invoice, mismatch, matched = [], [], 0
    for v in vouchers:
        invs = by_voucher.get(v["id"], [])
        eff = [i for i in invs if i["status"] in ("issued", "adjusted")]
        if not eff:
            if v["status"] == "posted":
                has_draft = any(i["status"] == "draft" for i in invs)
                missing_invoice.append({"voucher_id": v["id"], "voucher_no": v["no"], "date": v["date"], "partner_name": v["partner_name"] or "",
                                        "total": v["total"], "reason": "only_draft" if has_draft else ("no_effective" if invs else "none")})
            continue
        et, ex = sum(i["total_amount"] for i in eff), sum(i["tax_amount"] for i in eff)
        vt = voucher_tax(json.loads(v["meta"]))
        if et != v["total"] or ex != vt:
            mismatch.append({"voucher_id": v["id"], "voucher_no": v["no"], "date": v["date"], "partner_name": v["partner_name"] or "",
                             "voucher_total": v["total"], "voucher_tax": vt, "invoice_total": et, "invoice_tax": ex,
                             "diff_total": et - v["total"], "diff_tax": ex - vt,
                             "invoices": [{"id": i["id"], "number": i["number"], "symbol": i["symbol"]} for i in eff][:10]})
        else:
            matched += 1
    where = " WHERE tenant_id=? AND voucher_id IS NULL AND status IN ('issued','adjusted') AND invoice_date>=? AND invoice_date<=?"
    n_orphan = c.execute("SELECT COUNT(*) AS n FROM einvoices" + where, (tid, frm, to)).fetchone()["n"]
    missing_voucher = [dict(r) for r in c.execute(
        "SELECT id, voucher_no, template_no, symbol, number, invoice_date AS date, buyer_name, total_amount, tax_amount, status"
        " FROM einvoices" + where + " ORDER BY invoice_date, id LIMIT ?", (tid, frm, to, LIST_CAP))]
    return {
        "from": frm, "to": to, "truncated": truncated,
        "summary": {"vouchers_checked": len(vouchers), "matched": matched, "missing_invoice": len(missing_invoice),
                    "mismatch": len(mismatch), "missing_voucher": n_orphan},
        "missing_invoice": missing_invoice[:LIST_CAP], "mismatch": mismatch[:LIST_CAP], "missing_voucher": missing_voucher[:LIST_CAP],
    }


# ------------------------------------------------------------------ xuất tệp nháp
def _qty_text(milli):
    s = f"{milli / 1000:.3f}".rstrip("0").rstrip(".")
    return s or "0"


def _draft_doc(c, tid, rows):
    from .mod_print import vnd_words   # nhập chậm để mô-đun không phụ thuộc thứ tự nạp
    t = c.execute("SELECT name, tax_code, address FROM tenants WHERE id=?", (tid,)).fetchone()
    out = []
    for r in rows:
        warns = []
        lines = []
        if r["kind"] != "adjustment" and r["voucher_id"]:
            v = c.execute("SELECT meta FROM vouchers WHERE id=? AND tenant_id=?", (r["voucher_id"], tid)).fetchone()
            meta = json.loads(v["meta"]) if v else {}
            net = tax_sum = 0
            for i, it in enumerate(meta.get("items") or [], 1):
                amt, rate = it.get("amount", 0), it.get("vat_rate")
                vt = ledger.vat_amount(amt, rate) if isinstance(rate, int) and rate else 0
                unit = ""
                if it.get("item_id"):
                    ir = c.execute("SELECT unit FROM items WHERE id=? AND tenant_id=?", (it["item_id"], tid)).fetchone()
                    unit = ir["unit"] if ir else ""
                lines.append({"stt": i, "ten_hang_hoa": it.get("description", ""), "don_vi_tinh": unit,
                              "so_luong": _qty_text(round(it["quantity"] * 1000)) if it.get("quantity") else None,
                              "thanh_tien": amt, "thue_suat_phan_tram": rate if isinstance(rate, int) else None, "tien_thue": vt})
                net += amt
                tax_sum += vt
            if net + tax_sum != r["total_amount"] or tax_sum != r["tax_amount"]:
                warns.append("Tổng các dòng hàng của chứng từ khác tổng tiền hoặc tiền thuế trên hóa đơn: đã bỏ dòng hàng, hãy nhập dòng hàng theo hóa đơn thật.")
                lines = []
        related = None
        if r["related_id"]:
            x = c.execute("SELECT template_no, symbol, number, invoice_date FROM einvoices WHERE id=? AND tenant_id=?",
                          (r["related_id"], tid)).fetchone()
            related = {"mau_so": x["template_no"], "ky_hieu": x["symbol"], "so": x["number"], "ngay_lap": x["invoice_date"]} if x else None
        out.append({
            "ma_noi_bo": r["id"],
            "loai": {"original": "goc", "replacement": "thay_the", "adjustment": "dieu_chinh"}[r["kind"]],
            "hoa_don_goc": related,
            "mau_so": r["template_no"], "ky_hieu": r["symbol"], "so": r["number"], "ngay_lap": r["invoice_date"],
            "chung_tu_ban_hang": r["voucher_no"],
            "nguoi_mua": {"ma_so_thue": r["buyer_tax_code"], "ten": r["buyer_name"], "dia_chi": r["buyer_address"]},
            "dong_hang": lines,
            "tong_tien_chua_thue": r["total_amount"] - r["tax_amount"], "tong_tien_thue": r["tax_amount"],
            "tong_thanh_toan": r["total_amount"], "tong_thanh_toan_bang_chu": vnd_words(r["total_amount"]), "dong_tien": "VND",
            "canh_bao": warns,
        })
    return {
        "dinh_dang": "pg-hoa-don-nhap", "phien_ban": 1,
        "luu_y": "Tệp nháp để nhập vào hệ thống của nhà cung cấp dịch vụ hóa đơn điện tử. Đây KHÔNG phải hóa đơn có giá trị pháp lý và không "
                 "theo cấu trúc XML của cơ quan thuế (chưa kiểm chứng phụ lục Quyết định 1233/QĐ-CT). Số, ký hiệu, mã của cơ quan thuế do nhà "
                 "cung cấp cấp khi phát hành.",
        "ngay_xuat": today(),
        "nguoi_ban": {"ten": t["name"], "ma_so_thue": t["tax_code"], "dia_chi": t["address"]},
        "hoa_don": out,
    }


@route("GET", "/api/einvoice/export")
def h_export(ctx, m, q, b):
    """Xuất JSON nháp: một hóa đơn (?id=) hoặc các hóa đơn nháp theo bộ lọc (?status=draft&from=&to=), tối đa 500."""
    c, tid = ctx.conn, ctx.tid
    prov = PROVIDERS.get(q.get("provider") or "file")
    if prov is None:
        raise ApiError(400, "Nhà cung cấp không hợp lệ")
    if q.get("id"):
        if not re.fullmatch(r"[0-9]{1,15}", q["id"]):
            raise ApiError(400, "Mã hóa đơn không hợp lệ")
        rows = [_get(c, tid, int(q["id"]))]
        tag = q["id"]
    else:
        qq = dict(q)
        qq.setdefault("status", "draft")
        qq.pop("q", None)
        sql, args = _list_sql(tid, qq)
        rows = c.execute(sql + " LIMIT ?", args + [LIST_CAP]).fetchall()
        tag = "Loc"
    if not rows:
        raise ApiError(404, "Không có hóa đơn nào để xuất")
    body, ctype, ext = prov.render(prov.build_draft(_draft_doc(c, tid, rows)))
    return Raw(body, ctype, f"{today().replace('-', '.')}-Hoa_Don_Nhap_{tag}.{ext}")
