"""Bản thuyết minh báo cáo tài chính (Mẫu B09-DN) bản nháp theo Phụ lục IV Thông tư 99/2025/TT-BTC.

Tên cột, tên dòng của từng bảng lấy từ mẫu B09-DN trên Công báo số 1577 + 1578 (ngày 16/11/2025), hướng dẫn lập ở Công báo
số 1581 + 1582 (mục E). Mẫu gốc đi từ mục V sang mục VII (không có mục VI); mô-đun giữ đúng đánh số của văn bản gốc.

Nguyên tắc: bảng nào lấy được số từ sổ cái thì điền; ô nào cần dữ liệu hệ thống chưa lưu (tuổi nợ, bên liên quan, bộ phận, giá trị
hợp lý, giá trị có thể thu hồi, nhóm tài sản...) để trống (None) và liệt kê ở "requires"; mục tường thuật là mục "manual" kèm danh
sách việc doanh nghiệp tự khai. Không suy đoán số liệu.

Kỳ báo cáo [from, to]: cột "Đầu năm" lấy số dư tại 31/12 năm trước ngày from; bảng biến động (tăng, giảm) tính từ 01/01 của năm
chứa ngày from đến ngày to để đầu kỳ cộng biến động luôn bằng cuối kỳ. Mục VII (kết quả kinh doanh) tính đúng khoảng [from, to]
và cột "Năm trước" là cùng kỳ năm trước, giống B02-DN. Dùng lại Snapshot, Flows của statements.py và các phân loại kỳ hạn của
fs_mapping.py nên số liệu tính theo cùng một cách với B01-DN, B02-DN, B03-DN; mỗi bảng tự đối chiếu với chỉ tiêu tương ứng
(danh sách "checks" trong kết quả).
"""
import datetime
import itertools

from . import cashflow, fs_mapping as fm, statements
from .statements import Flows, Snapshot

CASH_CONTRA = ("111", "112", "113")
NS, LT = [""], ["L"]
CUR, OPEN = "Cuối năm", "Đầu năm"
THIS, LAST = "Năm nay", "Năm trước"
MAX_KIDS = 50          # số tài khoản con tối đa khi bung chi tiết một dòng
MAX_PARTNER_ROWS = 20  # số đối tượng tối đa trong bảng chi tiết phải thu, phải trả (mốc 10% nên thực tế không quá 10 mỗi kỳ)


# ---------------------------------------------------------------- bảng tổng quát
class Sum:
    """Ô là tổng của các dòng khác: ids=None là tổng mọi dòng đã đếm (cnt) đứng trước; ids=[...] là tổng các dòng theo mã dòng."""

    def __init__(self, ids=None):
        self.ids = ids


SUM = Sum()


def sum_of(*ids):
    return Sum(list(ids))


def cols(stub, groups):
    """Cột bảng: cột đầu là tên dòng; groups = [(tên nhóm cột, [nhãn cột...])]."""
    out = [{"label": stub, "group": ""}]
    for g, labels in groups:
        out += [{"label": lb, "group": g} for lb in labels]
    return out


class Tbl:
    def __init__(self, columns):
        self.columns = columns
        self.n = len(columns) - 1
        self.rows = []
        self.ids = {}
        self.ready = False

    def add(self, label, vals=None, level=1, bold=False, head=False, id=None, cnt=None):
        vals = [None] * self.n if vals is None else list(vals)
        if len(vals) != self.n:
            raise ValueError(f"Số ô ({len(vals)}) khác số cột ({self.n}) ở dòng {label!r}")
        if cnt is None:
            cnt = not head and not any(isinstance(v, Sum) for v in vals)
        row = {"label": label, "level": level, "bold": bold, "head": head, "vals": vals, "cnt": cnt}
        self.rows.append(row)
        if id:
            self.ids[id] = row
        return row

    def done(self):
        if self.ready:
            return self
        memo = {}

        def val(row, j):
            key = (id(row), j)
            if key in memo:
                return memo[key]
            v = row["vals"][j]
            if isinstance(v, Sum):
                if v.ids is None:
                    parts = []
                    for r in self.rows:
                        if r is row:
                            break
                        if r["cnt"]:
                            parts.append(val(r, j))
                else:
                    parts = [val(self.ids[i], j) for i in v.ids]
                real = [p for p in parts if p is not None]
                v = sum(real) if real else (0 if v.ids is not None and not v.ids else None)
            memo[key] = v
            return v
        for r in self.rows:
            r["values"] = [val(r, j) for j in range(self.n)]
        self.ready = True
        return self

    def v(self, id, j=0):
        return self.done().ids[id]["values"][j]

    def out_rows(self):
        self.done()
        return [{"label": r["label"], "level": r["level"], "bold": r["bold"], "head": r["head"], "values": r["values"]}
                for r in self.rows]


def section(no, title, tbl=None, note="", requires=(), kind=None):
    d = {"no": no, "title": title, "note": note, "requires": list(requires)}
    if tbl is None:
        d.update(kind=kind or "manual", columns=[], rows=[])
    else:
        rows = tbl.out_rows()
        has = any(v is not None for r in rows for v in r["values"])
        d.update(kind=kind or ("table" if has else "manual"), columns=tbl.columns, rows=rows)
    return d


def _ev(snap, m):
    """Giá trị của một thước đo số dư: danh sách số hạng (statements.py) hoặc hàm của Snapshot."""
    if callable(m):
        return m(snap)
    return sum(t[0] * snap.term(t[1], t[2], t[3] if len(t) > 3 else {}) for t in m)


def _subst(terms, old, new):
    return [(t[0], t[1], new if t[2] == old else t[2]) + tuple(t[3:]) for t in terms]


def fl_total(f, accts, kind, contra=(), skip=(), cls=None):
    """Tổng số phát sinh Nợ (kind=PD) hoặc Có (PC) của các tài khoản, lọc theo tài khoản đối ứng, phân loại."""
    opts = {"contra": list(contra), "not_contra": list(skip)}
    if cls is not None:
        opts["cls"] = list(cls)
    if isinstance(accts, str):
        accts = (accts,)
    return sum(f.term(kind, a, opts) for a in accts)


def pd(f, a, contra=(), skip=(), cls=None):
    return fl_total(f, a, "PD", contra, skip, cls)


def pc(f, a, contra=(), skip=(), cls=None):
    return fl_total(f, a, "PC", contra, skip, cls)


N911 = ("911",)


# ---------------------------------------------------------------- bối cảnh tính
class Ctx:
    def __init__(self, conn, tid, frm, to, branch):
        self.conn, self.tid, self.branch = conn, tid, branch
        self.frm, self.to = frm, to
        f = datetime.date.fromisoformat(frm)
        t = datetime.date.fromisoformat(to)
        self.year = f.year
        self.open = f"{f.year - 1}-12-31"            # cuối năm trước ngày from
        self.open_prev = f"{f.year - 2}-12-31"
        self.year_start = f"{f.year}-01-01"
        self.prev_start, self.prev_end = f"{f.year - 1}-01-01", self.open
        self.pf = statements._same_day_prev_year(f).isoformat()
        self.pt = statements._same_day_prev_year(t).isoformat()
        self.accts = statements._accounts(conn, tid)
        self.kids = {}
        for code, a in self.accts.items():
            self.kids.setdefault(a["parent_code"], []).append(code)
        for v in self.kids.values():
            v.sort()
        self._snaps, self._flows, self._b01, self._b02 = {}, {}, {}, {}
        self.checks, self.warnings = [], []
        self.keep = {}
        self._cf = None

    def snap(self, d):
        if d not in self._snaps:
            self._snaps[d] = Snapshot(self.conn, self.tid, self.accts, d, self.branch)
        return self._snaps[d]

    def flows(self, a, b):
        if (a, b) not in self._flows:
            self._flows[(a, b)] = Flows(self.conn, self.tid, self.accts, a, b, self.branch)
        return self._flows[(a, b)]

    def b01(self, d):
        if d not in self._b01:
            self._b01[d] = statements.evaluate(fm.B01_LINES, self.snap(d).term)
        return self._b01[d]

    def b02(self, a, b):
        if (a, b) not in self._b02:
            self._b02[(a, b)] = statements.evaluate(fm.B02_LINES, self.flows(a, b).term)
        return self._b02[(a, b)]

    def b03(self):
        if self._cf is None:
            d = cashflow.build(self.conn, self.tid, self.frm, self.to, self.branch)
            self._cf = {r["code"]: (r["cur"], r["prev"]) for r in d["rows"] if r["code"]}
        return self._cf

    def name(self, code):
        a = self.accts.get(code)
        return a["name"] if a else code

    def children(self, code):
        return self.kids.get(code, [])[:MAX_KIDS]

    # ---- đối chiếu chéo
    def ck(self, no, message, got, want):
        ok = got == want
        self.checks.append({"no": no, "ok": ok, "message": message + ("" if ok else f" (lệch {got - want} đ: bảng {got}, báo cáo {want})")})

    def ck_ok(self, no, ok, message):
        self.checks.append({"no": no, "ok": bool(ok), "message": message})

    def ck_b03(self, no, message, code, cur, prev, sign=1):
        want = self.b03()[code]
        self.ck(no, f"{message}: năm nay khớp chỉ tiêu {code} của B03-DN", cur, sign * want[0])
        self.ck(no, f"{message}: năm trước khớp chỉ tiêu {code} của B03-DN", prev, sign * want[1])

    def ck_b01(self, no, message, codes, cur, prev, sign=1):
        """So (cuối năm, đầu năm) của bảng với tổng các chỉ tiêu codes của B01-DN."""
        codes = [codes] if isinstance(codes, str) else codes
        c0, c1 = self.b01(self.to), self.b01(self.open)
        self.ck(no, f"{message}: cuối năm khớp chỉ tiêu {'+'.join(codes)} của B01-DN", cur, sign * sum(c0[c] for c in codes))
        self.ck(no, f"{message}: đầu năm khớp chỉ tiêu {'+'.join(codes)} của B01-DN", prev, sign * sum(c1[c] for c in codes))

    def ck_b02(self, no, message, codes, cur, prev, sign=1):
        codes = [codes] if isinstance(codes, str) else codes
        c0, c1 = self.b02(self.frm, self.to), self.b02(self.pf, self.pt)
        self.ck(no, f"{message}: năm nay khớp chỉ tiêu {'+'.join(codes)} của B02-DN", cur, sign * sum(c0[c] for c in codes))
        self.ck(no, f"{message}: năm trước khớp chỉ tiêu {'+'.join(codes)} của B02-DN", prev, sign * sum(c1[c] for c in codes))


# ---------------------------------------------------------------- bảng số dư cuối năm, đầu năm
def bcols(measures, stub="Chỉ tiêu"):
    return cols(stub, [(CUR, list(measures)), (OPEN, list(measures))])


def bv(ctx, ms):
    """Giá trị của các thước đo ms tại cuối kỳ rồi tại đầu kỳ; None và Sum giữ nguyên."""
    out = []
    for d in (ctx.to, ctx.open):
        s = ctx.snap(d)
        for m in ms:
            out.append(m if (m is None or isinstance(m, Sum)) else _ev(s, m))
    return out


def brow(ctx, t, label, ms, level=1, expand=None, **kw):
    """Một dòng bảng số dư; expand=TK: thêm dòng chi tiết cho từng tài khoản con đang có số liệu (doanh nghiệp tự mở thêm)."""
    row = t.add(label, bv(ctx, ms), level=level, **kw)
    if expand:
        for c in ctx.children(expand):
            cms = [None if (m is None or isinstance(m, Sum) or callable(m)) else _subst(m, expand, c) for m in ms]
            vals = bv(ctx, cms)
            if any(isinstance(v, int) and v for v in vals):
                t.add(f"{ctx.name(c)} (TK {c})", vals, level=level + 1, cnt=False)
    return row


def rest_of(total, parts):
    """Thước đo = tổng trừ các phần đã tách (để tổng luôn khớp báo cáo)."""
    def fn(s):
        return _ev(s, total) - sum(_ev(s, p) for p in parts)
    return fn


# ---------------------------------------------------------------- bảng biến động theo tài khoản
ORD_DIC = ("open", "inc", "dec", "close")      # Đầu năm, Tăng, Giảm, Cuối năm
ORD_CTDG = ("close", "inc", "dec", "open")     # mẫu V.16: Cuối năm, Tăng, Giảm, Đầu năm


def mvals(ctx, accts, side, cls=None, order=ORD_DIC, contra_inc=None):
    """Đầu năm, tăng, giảm, cuối năm của một nhóm tài khoản theo số dư ròng (side D: dư Nợ, C: dư Có), trong khoảng 01/01 đến cuối kỳ."""
    s0, s1, f = ctx.snap(ctx.open), ctx.snap(ctx.to), ctx.flows(ctx.year_start, ctx.to)
    opts = {"cls": list(cls)} if cls is not None else {}
    kind = "ND" if side == "D" else "NC"
    bal0 = sum(s0.term(kind, a, opts) for a in accts)
    bal1 = sum(s1.term(kind, a, opts) for a in accts)
    d, c = pd(f, accts, cls=cls), pc(f, accts, cls=cls)
    inc, dec = (d, c) if side == "D" else (c, d)
    res = {"open": bal0, "inc": inc, "dec": dec, "close": bal1}
    return [res[k] for k in order]


def mrow(ctx, t, label, accts, side, cls=None, order=ORD_DIC, level=1, expand=False, **kw):
    row = t.add(label, mvals(ctx, accts, side, cls, order), level=level, **kw)
    if expand and len(accts) == 1:
        for c in ctx.children(accts[0]):
            vals = mvals(ctx, [c], side, cls, order)
            if any(vals):
                t.add(f"{ctx.name(c)} (TK {c})", vals, level=level + 1, cnt=False)
    return row


def mv_foot(ctx, no, message, vals, order):
    """Kiểm tra đầu năm cộng tăng trừ giảm bằng cuối năm."""
    d = dict(zip(order, vals))
    ctx.ck(no, message + ": đầu năm cộng tăng trừ giảm bằng cuối năm", d["open"] + d["inc"] - d["dec"], d["close"])


# ---------------------------------------------------------------- chi tiết theo đối tượng (phải thu, phải trả)
def partner_detail(ctx, acct, groups, side):
    """Đối tượng chiếm từ 10% trở lên tổng số dư (phải thu: side D, phải trả: side C) ở cuối hoặc đầu kỳ.
    Trả về (danh sách (mã - tên, số cuối, số đầu), phần còn lại cuối, phần còn lại đầu, tổng cuối, tổng đầu)."""
    per = []
    for d in (ctx.to, ctx.open):
        agg = {}
        for (pid, cls), n in ctx.snap(d).pcnet.get(acct, {}).items():
            if cls in groups:
                agg[pid] = agg.get(pid, 0) + n
        vals = {}
        for pid, n in agg.items():
            v = n if side == "D" else -n
            if v > 0:
                vals[pid] = v
        per.append(vals)
    totals = [sum(p.values()) for p in per]
    chosen = set()
    for vals, tot in zip(per, totals):
        chosen |= {pid for pid, v in vals.items() if tot > 0 and v * 10 >= tot}
    chosen = sorted(chosen, key=lambda p: (-per[0].get(p, 0), -per[1].get(p, 0), p))[:MAX_PARTNER_ROWS]
    names = {}
    if chosen:
        marks = ",".join("?" * len(chosen))
        for r in ctx.conn.execute(f"SELECT id, code, name FROM partners WHERE tenant_id=? AND id IN ({marks})", (ctx.tid, *chosen)):
            names[r["id"]] = f"{r['code']} - {r['name']}"[:120]
    rows = [(names.get(p, f"Đối tượng {p}"), per[0].get(p, 0), per[1].get(p, 0)) for p in chosen]
    rest = [totals[i] - sum(per[i].get(p, 0) for p in chosen) for i in (0, 1)]
    return rows, rest[0], rest[1], totals[0], totals[1]


# ---------------------------------------------------------------- bảng tăng giảm tài sản (gộp theo tài khoản)
class Mx:
    """Số liệu theo tài khoản trong năm (01/01 đến cuối kỳ) cho các bảng tăng giảm tài sản cố định, bất động sản đầu tư."""

    def __init__(self, ctx):
        self.s0, self.s1 = ctx.snap(ctx.open), ctx.snap(ctx.to)
        self.f = ctx.flows(ctx.year_start, ctx.to)

    def o(self, a, sign=1):
        return sign * self.s0.net.get(a, 0)

    def c(self, a, sign=1):
        return sign * self.s1.net.get(a, 0)

    def pd(self, a, contra=(), skip=()):
        return pd(self.f, a, contra, skip)

    def pc(self, a, contra=(), skip=()):
        return pc(self.f, a, contra, skip)


def block(ctx, t, no, name, rows):
    """Thêm một khối dòng vào bảng một cột: dòng đầu là số đầu năm, dòng cuối là số cuối năm (đếm vào kiểm tra đầu + biến động = cuối).
    rows: [(nhãn, giá trị hoặc None)]."""
    last = len(rows) - 1
    for i, (label, v) in enumerate(rows):
        t.add(label, [v], level=1, bold=i in (0, last), cnt=False)
    first, final = rows[0][1], rows[-1][1]
    moves = sum(v for _, v in rows[1:-1] if v is not None)
    ctx.ck(no, f"{name}: đầu năm cộng biến động bằng cuối năm", first + moves, final)
    return first, final


def ccols(stub, labels=(CUR, OPEN)):
    return cols(stub, [("", list(labels))])


def _dmy(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"


# ================================================================ I đến IV: mục tường thuật
def sec_intro(ctx):
    ent = ctx.conn.execute("SELECT name, tax_code, address FROM tenants WHERE id=?", (ctx.tid,)).fetchone()
    out = [section("I", "Đặc điểm hoạt động của doanh nghiệp", requires=[
        "I.1. Hình thức sở hữu vốn (doanh nghiệp nhà nước, công ty cổ phần, công ty trách nhiệm hữu hạn, công ty hợp danh, doanh nghiệp tư nhân); "
        "doanh nghiệp có vốn đầu tư nước ngoài nêu tên quốc gia, vùng lãnh thổ của từng nhà đầu tư và tỷ lệ góp vốn tại ngày kết thúc năm tài chính.",
        "I.2. Lĩnh vực kinh doanh (sản xuất công nghiệp, thương mại, dịch vụ, xây lắp hoặc tổng hợp).",
        "I.3. Ngành nghề kinh doanh chính (dẫn chiếu hệ thống ngành kinh tế Việt Nam) và đặc điểm sản phẩm, dịch vụ.",
        "I.4. Chu kỳ sản xuất, kinh doanh thông thường; nếu dài hơn 12 tháng thì nêu thêm chu kỳ bình quân của ngành, lĩnh vực.",
        "I.5. Đặc điểm hoạt động trong năm tài chính có ảnh hưởng đến báo cáo tài chính (môi trường pháp lý, thị trường, sáp nhập, chia tách, thay đổi quy mô...).",
        "I.6. Cấu trúc doanh nghiệp: danh sách công ty con, công ty liên doanh, liên kết (tên, địa chỉ, tỷ lệ quyền biểu quyết, tỷ lệ vốn góp, tỷ lệ lợi ích); "
        "danh sách đơn vị trực thuộc kèm địa chỉ. Hệ thống chưa lưu danh mục công ty con, liên kết, địa chỉ đơn vị trực thuộc.",
        "I.7. Số lượng người lao động tại thời điểm cuối niên độ hoặc số lượng bình quân trong niên độ.",
        "I.8. Tuyên bố về khả năng so sánh thông tin trên báo cáo tài chính; nếu không so sánh được phải giải trình lý do.",
        "I.9. Thuyết minh thông tin khác theo pháp luật doanh nghiệp, pháp luật chứng khoán và pháp luật liên quan.",
    ], note=f"Đơn vị báo cáo: {ent['name']}; mã số thuế: {ent['tax_code'] or '(chưa khai)'}; địa chỉ: {ent['address'] or '(chưa khai)'} (lấy từ hồ sơ doanh nghiệp trong hệ thống).")]
    t = Tbl(ccols("Đơn vị trực thuộc (chi nhánh đã khai báo trong hệ thống)", ["Tình trạng"]))
    for r in ctx.conn.execute("SELECT code, name, active FROM branches WHERE tenant_id=? ORDER BY code LIMIT 500", (ctx.tid,)):
        t.add(f"{r['code']} - {r['name']}"[:160], ["Đang sử dụng" if r["active"] else "Đã ngừng sử dụng"], cnt=False)
    out.append(section("I.6", "Cấu trúc doanh nghiệp: danh sách đơn vị trực thuộc", t if t.rows else None, kind="table" if t.rows else "manual",
                       note="" if t.rows else "Doanh nghiệp chưa khai báo chi nhánh nào trong hệ thống.",
                       requires=["Địa chỉ từng đơn vị trực thuộc; danh sách công ty con, công ty liên doanh, liên kết."]))
    out.append(section("II", "Kỳ kế toán, đơn vị tiền tệ sử dụng trong kế toán", requires=[
        f"II.1. Kỳ kế toán năm (bắt đầu từ ngày 01/01/{ctx.year}, kết thúc ngày 31/12/{ctx.year}; nếu năm tài chính khác năm dương lịch thì ghi rõ ngày bắt đầu, kết thúc).",
        "II.2. Đơn vị tiền tệ sử dụng trong kế toán; nếu thay đổi so với năm trước thì giải trình rõ lý do và ảnh hưởng của sự thay đổi.",
    ], note=f"Kỳ báo cáo đang chọn: từ {_dmy(ctx.frm)} đến {_dmy(ctx.to)}. Hệ thống ghi sổ bằng Đồng Việt Nam, số ngoại tệ được lưu kèm nguyên tệ trên từng dòng bút toán."))
    out.append(section("III", "Chuẩn mực và Chế độ kế toán áp dụng", requires=[
        "III.1. Chế độ kế toán áp dụng (nêu rõ các văn bản ban hành chế độ kế toán doanh nghiệp đang áp dụng).",
        "III.2. Tuyên bố về việc tuân thủ Chuẩn mực kế toán Việt Nam và Chế độ kế toán; nếu không áp dụng chuẩn mực nào thì ghi rõ.",
    ]))
    out.append(section("IV", "Các chính sách kế toán, ước tính kế toán và các quy định pháp luật có liên quan áp dụng", requires=IV_ITEMS,
                       note="Mẫu B09-DN của văn bản gốc dành cho doanh nghiệp đáp ứng giả định hoạt động liên tục. Nếu doanh nghiệp không đáp ứng giả định này "
                            "thì áp dụng thêm mục 4.5 phần E hướng dẫn lập (tái phân loại tài sản và nợ phải trả dài hạn thành ngắn hạn, nguyên tắc xác định giá trị)."))
    return out


IV_ITEMS = [
    "IV.1. Nguyên tắc chuyển đổi báo cáo tài chính lập bằng ngoại tệ sang Đồng Việt Nam (nếu đồng tiền ghi sổ khác Đồng Việt Nam) và ảnh hưởng của việc chuyển đổi; "
    "việc áp dụng tỷ giá khi chuyển đổi có đúng điểm a khoản 3 Điều 6 Thông tư 99/2025/TT-BTC hay không.",
    "IV.2. Các loại tỷ giá hối đoái áp dụng trong kế toán: (a) tỷ giá lựa chọn khi kế toán chênh lệch tỷ giá phát sinh trong kỳ và khi đánh giá lại các khoản mục tiền tệ có "
    "gốc ngoại tệ; (b) tỷ giá giao dịch tính chéo khi ngân hàng không công bố tỷ giá của đồng ngoại tệ; (c) giá mua vàng do Ngân hàng Nhà nước công bố hoặc giá mua tham chiếu "
    "của đơn vị được phép kinh doanh vàng, dùng khi đánh giá lại vàng tiền tệ cuối kỳ kế toán.",
    "IV.3. Nguyên tắc xác định lãi suất thực tế (lãi suất hiệu lực) dùng để chiết khấu dòng tiền (chỉ khi đã áp dụng): căn cứ xác định và lý do lựa chọn.",
    "IV.4. Nguyên tắc ghi nhận tiền và tương đương tiền: tiền gửi có kỳ hạn hay không kỳ hạn; vàng tiền tệ gồm loại nào; cơ sở xác định tương đương tiền theo Chuẩn mực số 24.",
    "IV.5. Nguyên tắc kế toán các khoản đầu tư tài chính: (a) chứng khoán kinh doanh; (b) đầu tư nắm giữ đến ngày đáo hạn; (c) đầu tư vào công ty con, công ty liên doanh, "
    "liên kết; (d) đầu tư vào đơn vị khác; (đ) các giao dịch khác liên quan đến đầu tư tài chính (hoán đổi cổ phiếu, góp vốn, mua lại phần vốn góp, cổ tức bằng cổ phiếu).",
    "IV.6. Nguyên tắc kế toán nợ phải thu: tiêu chí phân loại, theo dõi theo kỳ hạn, nguyên tệ, đối tượng; đánh giá lại phải thu có gốc ngoại tệ; cơ sở và phương pháp "
    "trích lập dự phòng phải thu khó đòi.",
    "IV.7. Nguyên tắc kế toán hàng tồn kho: nguyên tắc ghi nhận, phương pháp tính giá, phương pháp hạch toán, phương pháp lập dự phòng giảm giá, tiêu thức phân bổ nguyên liệu, "
    "vật liệu, chính sách đối với hợp đồng có rủi ro lớn.",
    "IV.8. Nguyên tắc kế toán và khấu hao TSCĐ hữu hình (kể cả cây lâu năm cho sản phẩm định kỳ, súc vật làm việc), TSCĐ vô hình, TSCĐ thuê tài chính, bất động sản đầu tư: "
    "giá trị ghi sổ, chi phí phát sinh sau ghi nhận ban đầu, phương pháp khấu hao.",
    "IV.9. Nguyên tắc kế toán tài sản sinh học (súc vật nuôi cho sản phẩm định kỳ, súc vật nuôi lấy sản phẩm một lần, cây trồng theo mùa vụ hoặc lấy sản phẩm một lần).",
    "IV.10. Nguyên tắc kế toán các loại hợp đồng hợp tác kinh doanh (đồng kiểm soát hay không, bên góp vốn, bên nhận vốn góp).",
    "IV.11. Nguyên tắc kế toán chi phí chờ phân bổ: các khoản được phân bổ, phương pháp và thời gian phân bổ, theo dõi theo kỳ hạn.",
    "IV.12. Nguyên tắc kế toán phải trả người bán.",
    "IV.13. Nguyên tắc kế toán phải trả cổ tức, lợi nhuận.",
    "IV.14. Nguyên tắc ghi nhận chi phí phải trả.",
    "IV.15. Nguyên tắc ghi nhận doanh thu chờ phân bổ.",
    "IV.16. Nguyên tắc kế toán các khoản dự phòng phải trả.",
    "IV.17. Nguyên tắc kế toán thuế thu nhập doanh nghiệp hoãn lại (tài sản thuế hoãn lại, thuế hoãn lại phải trả, thuế suất, bù trừ).",
    "IV.18. Nguyên tắc ghi nhận vay và nợ thuê tài chính.",
    "IV.19. Nguyên tắc ghi nhận và vốn hóa chi phí đi vay, tỷ lệ vốn hóa trong kỳ.",
    "IV.20. Nguyên tắc ghi nhận trái phiếu chuyển đổi (cấu phần nợ, cấu phần vốn, lãi suất chiết khấu).",
    "IV.21. Nguyên tắc ghi nhận vốn chủ sở hữu: vốn góp, thặng dư vốn, quyền chọn trái phiếu chuyển đổi, vốn khác; chênh lệch đánh giá lại tài sản; chênh lệch tỷ giá; lợi nhuận chưa phân phối.",
    "IV.22. Nguyên tắc và phương pháp ghi nhận doanh thu, thu nhập khác: doanh thu bán hàng, cung cấp dịch vụ, hợp đồng xây dựng, bán bất động sản là căn hộ du lịch hoặc tương tự, "
    "bán bất động sản đầu tư; doanh thu hoạt động tài chính; thu nhập khác.",
    "IV.23. Nguyên tắc kế toán các khoản giảm trừ doanh thu.",
    "IV.24. Nguyên tắc kế toán giá vốn hàng bán.",
    "IV.25. Nguyên tắc kế toán chi phí tài chính (nội dung, chi phí lãi vay, xử lý lỗ chênh lệch tỷ giá khi phát sinh và khi đánh giá lại).",
    "IV.26. Nguyên tắc kế toán chi phí bán hàng, chi phí quản lý doanh nghiệp.",
    "IV.27. Nguyên tắc kế toán bán, thanh lý TSCĐ, bất động sản đầu tư.",
    "IV.28. Nguyên tắc và phương pháp ghi nhận chi phí thuế thu nhập doanh nghiệp hiện hành (kể cả thuế bổ sung theo quy định về thuế tối thiểu toàn cầu) và hoãn lại.",
    "IV.29. Các nguyên tắc và phương pháp kế toán khác.",
]


# ================================================================ V.1 đến V.8
def sec_v1(ctx):
    t = Tbl(ccols("Các khoản tiền và tương đương tiền doanh nghiệp đang nắm giữ nhưng không bị hạn chế sử dụng"))
    brow(ctx, t, "- Tiền mặt", [fm.D("111", cls=NS)], expand="111")
    brow(ctx, t, "- Tiền gửi không kỳ hạn", [fm.D("112", cls=NS)], expand="112")
    brow(ctx, t, "- Tiền đang chuyển", [fm.D("113", cls=NS)])
    brow(ctx, t, "- Tương đương tiền", [fm.D("1281", "1288", cls=["E"])])
    brow(ctx, t, "Cộng", [SUM], level=0, bold=True, id="tot")
    ctx.ck_b01("V.1", "Cộng tiền và các khoản tương đương tiền", "110", t.v("tot", 0), t.v("tot", 1))
    return section("V.1", "Tiền và các khoản tương đương tiền", t, requires=[
        "Chi tiết số dư tiền gửi không kỳ hạn theo từng ngân hàng chiếm từ 10 % tổng số dư tiền gửi không kỳ hạn (hệ thống không lưu ngân hàng trên TK 112; "
        "nếu doanh nghiệp mở tài khoản chi tiết theo ngân hàng thì bảng tự bung chi tiết).",
        "Chi tiết nội dung, kỳ hạn, số dư từng khoản tương đương tiền chiếm từ 10 % tổng giá trị tương đương tiền.",
    ], note="Tiền và tương đương tiền không bị hạn chế sử dụng (phân loại mặc định của TK 111, 112, 113; tương đương tiền là TK 1281, 1288 gắn phân loại E). "
            "Khoản bị hạn chế sử dụng xem mục VIII.1.")


def sec_v2a(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị hợp lý", "Giá trị dự phòng"]))
    t.add("- Tổng giá trị cổ phiếu (chi tiết từng loại cổ phiếu chiếm từ 10 % trên tổng giá trị cổ phiếu trở lên)", id="cp")
    t.add("- Tổng giá trị trái phiếu (tương tự cổ phiếu)", id="tp")
    t.add("- Các khoản đầu tư khác", id="kh")
    brow(ctx, t, "Cộng", [fm.D("121"), None, fm.C("2291")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.2a", "Giá gốc chứng khoán kinh doanh", "121", t.v("tot", 0), t.v("tot", 3))
    ctx.ck_b01("V.2a", "Dự phòng giảm giá chứng khoán kinh doanh", "122", t.v("tot", 2), t.v("tot", 5), sign=-1)
    return section("V.2a", "Các khoản đầu tư tài chính: a) Chứng khoán kinh doanh", t, requires=[
        "Giá trị hợp lý của chứng khoán kinh doanh và cơ sở xác định (hệ thống chỉ lưu giá gốc TK 121 và dự phòng TK 2291).",
        "Tách tổng giá trị cổ phiếu, trái phiếu, đầu tư khác, chi tiết từng loại chiếm từ 10 % trở lên (TK 121 chưa có tài khoản chi tiết theo loại).",
        "Lý do thay đổi với từng khoản đầu tư, loại cổ phiếu, trái phiếu (về số lượng, về giá trị).",
    ], note="Dòng Cộng lấy từ TK 121 (giá gốc) và TK 2291 (dự phòng).")


def sec_v2b(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị có thể thu hồi", "Giá trị dự phòng"]))

    def grp(label, cls, prov_cls, key):
        ids = [f"{key}{i}" for i in range(4)]
        brow(ctx, t, label, [sum_of(*ids), None, fm.C("2292", cls=[prov_cls])], level=1, bold=True, id=key)
        for i, (lb, acc) in enumerate((("+ Tiền gửi có kỳ hạn (chi tiết từng khoản chiếm từ 10 % trở lên)", "1281"), ("+ Trái phiếu (chi tiết từng khoản chiếm từ 10 % trở lên)", "1282"),
                                       ("+ Cho vay (chi tiết từng khoản chiếm từ 10 % trở lên)", "1283"), ("+ Các khoản đầu tư khác", "1288"))):
            brow(ctx, t, lb, [fm.D(acc, cls=cls), None, None], level=2, id=ids[i], cnt=False)
    grp("- Ngắn hạn", NS, "HS", "st")
    grp("- Dài hạn (tương tự ngắn hạn)", LT, "HL", "lt")
    brow(ctx, t, "Cộng", [sum_of("st", "lt"), None, sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.2b", "Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn (giá gốc)", "123", t.v("st", 0), t.v("st", 3))
    ctx.ck_b01("V.2b", "Đầu tư nắm giữ đến ngày đáo hạn dài hạn (giá gốc)", "265", t.v("lt", 0), t.v("lt", 3))
    ctx.ck_b01("V.2b", "Dự phòng đầu tư nắm giữ đến ngày đáo hạn ngắn hạn", "124", t.v("st", 2), t.v("st", 5), sign=-1)
    ctx.ck_b01("V.2b", "Dự phòng đầu tư nắm giữ đến ngày đáo hạn dài hạn", "266", t.v("lt", 2), t.v("lt", 5), sign=-1)
    return section("V.2b", "Các khoản đầu tư tài chính: b) Đầu tư nắm giữ đến ngày đáo hạn", t, requires=[
        "Giá trị có thể thu hồi (hệ thống không lưu).",
        "Dự phòng chia theo loại khoản đầu tư (TK 2292 chỉ phân loại ngắn hạn, dài hạn, chưa theo loại).",
        "Chi tiết từng khoản chiếm từ 10 % trở lên trong mỗi loại (hệ thống không lưu từng khoản đầu tư).",
        "Thuyết minh lãi của khoản đầu tư không có khả năng thu hồi nên không ghi nhận doanh thu; lý do trích lập thêm hoặc hoàn nhập dự phòng.",
    ], note="Tiền gửi có kỳ hạn gắn phân loại E (kỳ hạn gốc không quá 3 tháng) thuộc tương đương tiền ở mục V.1, không nằm trong bảng này.")


def sec_v2c(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị có thể thu hồi", "Giá trị dự phòng"]))
    brow(ctx, t, "- Đầu tư vào công ty con", [fm.D("221"), None, None], id="con")
    brow(ctx, t, "- Đầu tư vào công ty liên doanh, liên kết", [fm.D("222"), None, None], id="lk")
    brow(ctx, t, "- Đầu tư vào đơn vị khác", [fm.D("2281"), None, None], id="dvk")
    brow(ctx, t, "+ Trong đó: Đầu tư vào hợp đồng BCC mà doanh nghiệp không có quyền đồng kiểm soát nhưng được hưởng lợi ích phụ thuộc vào lợi nhuận sau thuế của hợp đồng BCC",
         [fm.D("2281", cls=["S"]), None, fm.C("2292", cls=["BS"])], level=2, id="bcc", cnt=False)
    brow(ctx, t, "Cộng", [sum_of("con", "lk", "dvk"), None, fm.C("2292", cls=[""]) + fm.C("2292", cls=["BS"])], level=0, bold=True, id="tot")
    ctx.ck_b01("V.2c", "Giá gốc đầu tư góp vốn (công ty con, liên doanh liên kết, đơn vị khác)", ["261", "262", "263", "125"], t.v("tot", 0), t.v("tot", 3))
    return section("V.2c", "Các khoản đầu tư tài chính: c) Đầu tư góp vốn vào đơn vị khác", t, requires=[
        "Chi tiết từng khoản đầu tư theo tỷ lệ vốn nắm giữ và tỷ lệ quyền biểu quyết (hệ thống không lưu tỷ lệ).",
        "Giá trị có thể thu hồi và dự phòng theo từng khoản (TK 2292 chỉ có tổng, nên dự phòng chỉ hiện ở dòng Cộng và dòng hợp đồng BCC).",
        "Tóm tắt tình hình hoạt động của công ty con, liên doanh, liên kết, tình trạng hợp đồng BCC; các giao dịch trọng yếu trong kỳ.",
        "Giải trình nếu không xác định được giá trị hợp lý hoặc giá trị có thể thu hồi; căn cứ xác định giá trị TSCĐ vô hình khi góp vốn.",
    ], note="Dòng Cộng gồm công ty con (TK 221), liên doanh, liên kết (TK 222), đơn vị khác (TK 2281, cả phần hợp đồng BCC ngắn hạn phân loại S). Dự phòng ở dòng Cộng là TK 2292 phân loại mặc định và BS.")


def sec_v3(ctx):
    t = Tbl(bcols(["Giá trị ghi sổ", "Giá trị dự phòng"]))
    brow(ctx, t, "a) Phải thu của khách hàng ngắn hạn", [fm.DP("131", ["", "TL"]), fm.C("2293", cls=NS)], bold=True, id="a")
    rows, r0, r1, _, _ = partner_detail(ctx, "131", ("", "TL"), "D")
    t.add("- Chi tiết các khoản phải thu ngắn hạn của khách hàng chiếm từ 10 % trở lên trên tổng phải thu ngắn hạn của khách hàng", head=True, level=2)
    for label, v0, v1 in rows:
        t.add(label, [v0, None, v1, None], level=3, cnt=False)
    t.add("- Các khoản phải thu khách hàng khác", [r0, None, r1, None], level=2, cnt=False)
    brow(ctx, t, "b) Phải thu của khách hàng dài hạn (tương tự ngắn hạn)", [fm.DP("131", LT), fm.C("2293", cls=LT)], bold=True, id="b")
    rows, r0, r1, _, _ = partner_detail(ctx, "131", ("L",), "D")
    for label, v0, v1 in rows:
        t.add(label, [v0, None, v1, None], level=3, cnt=False)
    if rows:
        t.add("- Các khoản phải thu khách hàng khác", [r0, None, r1, None], level=2, cnt=False)
    t.add("c) Phải thu của khách hàng là các bên liên quan (chi tiết từng đối tượng)", id="c", cnt=False)
    brow(ctx, t, "Cộng", [sum_of("a", "b"), sum_of("a", "b")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.3", "Phải thu ngắn hạn của khách hàng", "131", t.v("a", 0), t.v("a", 2))
    ctx.ck_b01("V.3", "Phải thu dài hạn của khách hàng", "211", t.v("b", 0), t.v("b", 2))
    ctx.ck_b01("V.3", "Dự phòng phải thu ngắn hạn khó đòi", "136", t.v("a", 1), t.v("a", 3), sign=-1)
    ctx.ck_b01("V.3", "Dự phòng phải thu dài hạn khó đòi", "216", t.v("b", 1), t.v("b", 3), sign=-1)
    return section("V.3", "Phải thu của khách hàng", t, requires=[
        "Phải thu của khách hàng là các bên liên quan (hệ thống không đánh dấu đối tượng là bên liên quan).",
        "Giá trị dự phòng theo từng đối tượng (TK 2293 không theo dõi theo đối tượng).",
        "Lý do trích lập thêm hoặc hoàn nhập dự phòng nợ phải thu khó đòi.",
    ], note="Giá trị ghi sổ là tổng số dư Nợ chi tiết theo từng khách hàng (TK 131, kể cả phải thu thanh lý TSCĐ). Giá trị dự phòng là toàn bộ số dư TK 2293 theo kỳ hạn, "
            "gồm cả dự phòng phải thu khác vì TK 2293 dùng chung. Chỉ liệt kê khách hàng chiếm từ 10 % trở lên tổng phải thu cùng kỳ hạn.")


def sec_v4(ctx):
    t = Tbl(bcols(["Giá trị ghi sổ", "Giá trị dự phòng"]))

    def grp(label, cls, key):
        ids = [f"{key}{i}" for i in range(6)]
        brow(ctx, t, label, [sum_of(*ids), None], bold=True, id=key)
        brow(ctx, t, "- Phải thu về cổ tức và lợi nhuận được chia", [None, None], level=2, id=ids[0], cnt=False)
        brow(ctx, t, "- Phải thu của người lao động", [fm.DP("334", cls) + fm.DP("141", cls), None], level=2, id=ids[1], cnt=False)
        brow(ctx, t, "- Ký cược, ký quỹ", [fm.D("244", cls=cls), None], level=2, id=ids[2], cnt=False)
        brow(ctx, t, "- Cho mượn tài sản phi tiền tệ", [None, None], level=2, id=ids[3], cnt=False)
        brow(ctx, t, "- Các khoản chi hộ", [None, None], level=2, id=ids[4], cnt=False)
        brow(ctx, t, "- Phải thu khác", [fm.D("1388", cls=cls) + fm.DLEAF("338", cls), None], level=2, id=ids[5], cnt=False)
    grp("a) Ngắn hạn", NS, "st")
    grp("b) Dài hạn (tương tự ngắn hạn)", LT, "lt")
    t.add("c) Phải thu từ hợp đồng BCC mà doanh nghiệp đồng kiểm soát", id="bcc", cnt=False)
    brow(ctx, t, "Cộng", [sum_of("st", "lt"), None], level=0, bold=True, id="tot")
    ctx.ck_b01("V.4", "Phải thu ngắn hạn khác", "135", t.v("st", 0), t.v("st", 2))
    ctx.ck_b01("V.4", "Phải thu dài hạn khác", "215", t.v("lt", 0), t.v("lt", 2))
    return section("V.4", "Phải thu khác", t, requires=[
        "Tách riêng phải thu về cổ tức, lợi nhuận được chia, cho mượn tài sản phi tiền tệ, chi hộ (hệ thống gộp vào dòng Phải thu khác, TK 1388).",
        "Phải thu từ hợp đồng BCC mà doanh nghiệp đồng kiểm soát.",
        "Thuyết minh chi tiết bản chất, giá trị, thời gian tạm ứng, hoàn ứng, thu hồi, quá hạn của các khoản tạm ứng, ký cược, ký quỹ chiếm từ 10 % trở lên; lãi suất nếu có thỏa thuận trả lãi.",
        "Thông tin hợp đồng BCC chiếm từ 10 % trở lên tổng giá trị các hợp đồng BCC (số hiệu, bản chất, tiến độ, căn cứ đánh giá lại tài sản).",
    ], note="Phải thu của người lao động gồm số dư Nợ của TK 141 (tạm ứng) và TK 334 theo từng đối tượng; phải thu khác gồm TK 1388 và số dư Nợ các tài khoản con của TK 338. "
            "Dự phòng dùng chung TK 2293 đã trình bày ở mục V.3.")


def sec_v5(ctx):
    t = Tbl(bcols(["Số lượng", "Giá trị"], "Chỉ tiêu (chi tiết từng loại tài sản thiếu)"))
    for lb in ("a) Tiền;", "b) Hàng tồn kho;", "c) TSCĐ;", "d) Tài sản khác."):
        t.add(lb, cnt=False)
    brow(ctx, t, "Cộng", [None, fm.D("1381")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.5", "Tài sản thiếu chờ xử lý", "137", t.v("tot", 1), t.v("tot", 3))
    return section("V.5", "Tài sản thiếu chờ xử lý", t, requires=[
        "Tách tài sản thiếu theo loại (tiền, hàng tồn kho, TSCĐ, tài sản khác) và số lượng (hệ thống chỉ có tổng số dư TK 1381).",
        "Thời hạn xác định nguyên nhân, kết quả xử lý tài sản thiếu của kỳ trước, lý do chưa xử lý trong kỳ này.",
    ], note="Dòng Cộng là số dư Nợ TK 1381.")


def sec_v6(ctx):
    t = Tbl(bcols(["Giá trị gốc nợ", "Giá trị có thể thu hồi", "Đối tượng nợ"]))
    t.add("- Tổng giá trị các khoản phải thu, cho vay quá hạn thanh toán hoặc chưa quá hạn nhưng khó có khả năng thu hồi (chi tiết thời gian quá hạn và giá trị theo từng đối tượng chiếm từ 10 % trở lên trên tổng số nợ quá hạn)")
    t.add("- Khả năng thu hồi nợ phải thu quá hạn")
    t.add("Cộng", level=0, bold=True)
    return section("V.6", "Nợ xấu", t, requires=[
        "Hạn thanh toán và tuổi nợ của từng khoản phải thu, cho vay (hệ thống chỉ lưu số dư theo đối tượng và kỳ hạn ngắn hạn, dài hạn, không lưu hạn thanh toán, ngày quá hạn).",
        "Đánh giá khả năng thu hồi (giá trị có thể thu hồi), đối tượng nợ.",
        "Thuyết minh tiền phạt, lãi trả chậm phát sinh từ nợ phải thu không có khả năng thu hồi nên không ghi nhận doanh thu.",
    ], note="Cần doanh nghiệp tự lập từ biên bản đối chiếu công nợ, hợp đồng và hồ sơ khó đòi. Số dự phòng đã lập trên sổ nằm ở mục V.3 (TK 2293).")


def sec_v7(ctx):
    t = Tbl(bcols(["Giá gốc", "Dự phòng"]))
    for lb, terms in (("- Hàng mua đang đi đường", fm.D("151")), ("- Nguyên liệu, vật liệu", fm.D("152")), ("- Công cụ, dụng cụ", fm.D("153", cls=NS)),
                      ("- Chi phí sản xuất kinh doanh dở dang", fm.D("154", cls=NS)), ("- Sản phẩm", fm.D("155")), ("- Hàng hóa", fm.D("156")),
                      ("- Hàng gửi đi bán", fm.D("157")), ("- Nguyên liệu, vật tư tại kho bảo thuế", fm.D("158"))):
        brow(ctx, t, lb, [terms, None], id=lb)
    brow(ctx, t, "Cộng", [SUM, fm.C("2294", cls=NS)], level=0, bold=True, id="tot")
    ctx.ck_b01("V.7", "Hàng tồn kho (giá gốc)", "141", t.v("tot", 0), t.v("tot", 2))
    ctx.ck_b01("V.7", "Dự phòng giảm giá hàng tồn kho", "142", t.v("tot", 1), t.v("tot", 3), sign=-1)
    return section("V.7", "Hàng tồn kho", t, requires=[
        "Dự phòng giảm giá theo từng nhóm hàng tồn kho (TK 2294 chỉ có tổng, nên chỉ hiện ở dòng Cộng).",
        "Tiêu thức phân bổ nguyên liệu, vật liệu.",
        "Giá trị hàng tồn kho ứ đọng, kém, mất phẩm chất, lạc hậu kỹ thuật, không có khả năng tiêu thụ cuối kỳ; nguyên nhân và hướng xử lý.",
        "Giá trị hàng tồn kho dùng để thế chấp, cầm cố bảo đảm các khoản nợ phải trả cuối kỳ.",
        "Lý do trích lập thêm hoặc hoàn nhập dự phòng giảm giá hàng tồn kho.",
    ], note="Công cụ, dụng cụ và chi phí sản xuất kinh doanh dở dang chỉ tính phần ngắn hạn (phân loại mặc định); phần dài hạn nằm ở mục V.8 và chỉ tiêu 273 của B01-DN.")


def sec_v8a(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị có thể thu hồi"]))
    brow(ctx, t, "a) Chi phí sản xuất, kinh doanh dở dang dài hạn (chi tiết cho từng loại, nêu lý do quá trình sản xuất bị gián đoạn bất thường)",
         [fm.D("154", cls=LT), None], id="a")
    brow(ctx, t, "Cộng", [sum_of("a"), None], level=0, bold=True, id="tot")
    prov = [fm.C("2294", cls=["DL"])]
    c0, c1 = ctx.b01(ctx.to), ctx.b01(ctx.open)
    got = (t.v("tot", 0) - _ev(ctx.snap(ctx.to), prov[0]), t.v("tot", 2) - _ev(ctx.snap(ctx.open), prov[0]))
    ctx.ck("V.8a", "Giá gốc trừ dự phòng (TK 2294 phân loại DL) khớp chỉ tiêu 251 của B01-DN (cuối năm)", got[0], c0["251"])
    ctx.ck("V.8a", "Giá gốc trừ dự phòng (TK 2294 phân loại DL) khớp chỉ tiêu 251 của B01-DN (đầu năm)", got[1], c1["251"])
    return section("V.8a", "Tài sản dở dang dài hạn: a) Chi phí sản xuất, kinh doanh dở dang dài hạn", t, requires=[
        "Giá trị có thể thu hồi (hệ thống chỉ lưu số dự phòng TK 2294 phân loại DL, nằm trong chỉ tiêu 251 của B01-DN).",
        "Chi tiết từng loại và lý do quá trình sản xuất tài sản dở dang bị gián đoạn bất thường.",
    ], note="Giá gốc là số dư Nợ TK 154 gắn phân loại dài hạn (L).")


def sec_v8b(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị có thể thu hồi"]))
    parts = [("- Mua sắm", "2411"), ("- XDCB", "2412"), ("- Sửa chữa, bảo dưỡng định kỳ", "2413"), ("- Nâng cấp cải tạo TSCĐ", "2414")]
    for lb, acc in parts:
        brow(ctx, t, lb, [fm.D(acc), None], id=acc)
    brow(ctx, t, "- Các tài khoản chi tiết khác của TK 241", [rest_of(fm.D("241"), [fm.D(a) for _, a in parts]), None], id="khac")
    brow(ctx, t, "Cộng", [SUM, None], level=0, bold=True, id="tot")
    ctx.ck_b01("V.8b", "Xây dựng cơ bản dở dang", "252", t.v("tot", 0), t.v("tot", 2))
    return section("V.8b", "Tài sản dở dang dài hạn: b) Xây dựng cơ bản dở dang", t, requires=[
        "Giá trị có thể thu hồi (hệ thống không lưu).",
        "Chi tiết các công trình chiếm từ 10 % trên tổng giá trị XDCB (hệ thống không theo dõi theo công trình; có thể dùng đối tượng tập hợp chi phí trên bút toán).",
    ], note="Các dòng lấy theo tài khoản con TK 2411, 2412, 2413, 2414.")


# ================================================================ V.9 đến V.15
BUY = ("111", "112", "113", "331", "341", "343", "141", "338")     # tài khoản đối ứng của khoản mua tài sản
STOCK_NOTE = ("Hệ thống chưa theo dõi nhóm tài sản trong từng tài khoản nên bảng gộp theo tài khoản, chỉ có cột Tổng cộng; các dòng tăng, giảm "
              "phân loại theo tài khoản đối ứng của bút toán, phần không nhận diện được xếp vào dòng khác. Giảm trình bày số âm.")


def sec_v9(ctx):
    m = Mx(ctx)
    t = Tbl(cols("Khoản mục", [("", ["Tổng cộng"])]))
    ng, hm = "211", "2141"
    mua, xd, bds, tl = m.pd(ng, BUY), m.pd(ng, ("241",)), m.pc(ng, ("217",)), m.pc(ng, ("214", "811"))
    t.add("Nguyên giá", head=True, level=0)
    n0, n1 = block(ctx, t, "V.9", "Nguyên giá TSCĐ hữu hình", [
        ("Số dư đầu năm", m.o(ng)), ("- Mua trong năm", mua), ("- Đầu tư XDCB hoàn thành", xd), ("- Tăng khác", m.pd(ng) - mua - xd),
        ("- Chuyển sang bất động sản đầu tư", -bds), ("- Thanh lý, nhượng bán", -tl), ("- Giảm khác", -(m.pc(ng) - bds - tl)), ("Số dư cuối năm", m.c(ng))])
    kh, bd2, tl2 = m.pc(hm, ("154", "6")), m.pd(hm, ("2147",)), m.pd(hm, ("211", "811"))
    t.add("Giá trị hao mòn lũy kế", head=True, level=0)
    h0, h1 = block(ctx, t, "V.9", "Hao mòn TSCĐ hữu hình", [
        ("Số dư đầu năm", m.o(hm, -1)), ("- Khấu hao trong năm", kh), ("- Tăng khác", m.pc(hm) - kh), ("- Chuyển sang bất động sản đầu tư", -bd2),
        ("- Thanh lý, nhượng bán", -tl2), ("- Giảm khác", -(m.pd(hm) - bd2 - tl2)), ("Số dư cuối năm", m.c(hm, -1))])
    t.add("Giá trị còn lại", head=True, level=0)
    t.add("- Tại ngày đầu năm", [n0 - h0], cnt=False)
    t.add("- Tại ngày cuối năm", [n1 - h1], cnt=False)
    ctx.ck_b01("V.9", "Nguyên giá TSCĐ hữu hình", "222", n1, n0)
    ctx.ck_b01("V.9", "Hao mòn TSCĐ hữu hình", "223", h1, h0, sign=-1)
    ctx.ck_b01("V.9", "Giá trị còn lại TSCĐ hữu hình", "221", n1 - h1, n0 - h0)
    return section("V.9", "Tăng, giảm tài sản cố định hữu hình", t, requires=[
        "Tách theo nhóm tài sản (nhà cửa, vật kiến trúc; máy móc, thiết bị; phương tiện vận tải, truyền dẫn; cây lâu năm cho sản phẩm định kỳ; nhóm khác).",
        "Giá trị còn lại cuối kỳ của TSCĐ hữu hình dùng để thế chấp, cầm cố đảm bảo khoản vay.",
        "Thuyết minh về cây lâu năm cho sản phẩm định kỳ và súc vật làm việc (nếu có).",
        "Danh mục TSCĐ hữu hình đang hiện hữu và đã thanh lý, nhượng bán, chuyển nhượng trong kỳ có giá trị từ 10 % tổng giá trị TSCĐ hữu hình trở lên.",
        "TSCĐ cuối năm đã khấu hao hết nhưng vẫn còn sử dụng; TSCĐ chờ thanh lý; các cam kết mua, bán TSCĐ hữu hình có giá trị lớn; các thay đổi khác.",
    ], note=STOCK_NOTE + " Nguyên giá lấy TK 211, hao mòn TK 2141.")


def sec_v10(ctx):
    m = Mx(ctx)
    t = Tbl(cols("Khoản mục", [("", ["Tổng cộng"])]))
    ng, hm = "213", "2143"
    mua, tl = m.pd(ng, BUY), m.pc(ng, ("214", "811"))
    t.add("Nguyên giá", head=True, level=0)
    n0, n1 = block(ctx, t, "V.10", "Nguyên giá TSCĐ vô hình", [
        ("Số dư đầu năm", m.o(ng)), ("- Mua trong năm", mua), ("- Tạo ra từ nội bộ doanh nghiệp", None), ("- Tăng do hợp nhất kinh doanh", None),
        ("- Tăng khác", m.pd(ng) - mua), ("- Thanh lý, nhượng bán", -tl), ("- Giảm khác", -(m.pc(ng) - tl)), ("Số dư cuối năm", m.c(ng))])
    kh, tl2 = m.pc(hm, ("154", "6")), m.pd(hm, ("213", "811"))
    t.add("Giá trị hao mòn lũy kế", head=True, level=0)
    h0, h1 = block(ctx, t, "V.10", "Hao mòn TSCĐ vô hình", [
        ("Số dư đầu năm", m.o(hm, -1)), ("- Khấu hao trong năm", kh), ("- Tăng khác", m.pc(hm) - kh), ("- Thanh lý, nhượng bán", -tl2),
        ("- Giảm khác", -(m.pd(hm) - tl2)), ("Số dư cuối năm", m.c(hm, -1))])
    t.add("Giá trị còn lại", head=True, level=0)
    t.add("- Tại ngày đầu năm", [n0 - h0], cnt=False)
    t.add("- Tại ngày cuối năm", [n1 - h1], cnt=False)
    ctx.ck_b01("V.10", "Nguyên giá TSCĐ vô hình", "228", n1, n0)
    ctx.ck_b01("V.10", "Hao mòn TSCĐ vô hình", "229", h1, h0, sign=-1)
    ctx.ck_b01("V.10", "Giá trị còn lại TSCĐ vô hình", "227", n1 - h1, n0 - h0)
    return section("V.10", "Tăng, giảm tài sản cố định vô hình", t, requires=[
        "Tách theo nhóm tài sản (quyền sử dụng đất, quyền tác giả, quyền sở hữu công nghiệp, phần mềm...).",
        "Dòng Tạo ra từ nội bộ doanh nghiệp và Tăng do hợp nhất kinh doanh: hệ thống không phân biệt, số liệu nằm ở dòng Tăng khác.",
        "Danh mục TSCĐ vô hình đang hiện hữu và đã thanh lý, nhượng bán, chuyển nhượng trong kỳ có giá trị từ 10 % trở lên; giá trị còn lại dùng để thế chấp, cầm cố.",
        "TSCĐ vô hình đã khấu hao hết nhưng vẫn sử dụng; thay đổi phương pháp khấu hao; số liệu và giải trình khác.",
    ], note=STOCK_NOTE + " Nguyên giá lấy TK 213, hao mòn TK 2143.")


def sec_v11(ctx):
    m = Mx(ctx)
    t = Tbl(cols("Khoản mục", [("", ["Tổng cộng"])]))
    ng, hm = "212", "2142"
    thue, tra = m.pd(ng, ("3412", "341")), m.pc(ng, ("2142", "3412", "341", "811"))
    t.add("Nguyên giá", head=True, level=0)
    n0, n1 = block(ctx, t, "V.11", "Nguyên giá TSCĐ thuê tài chính", [
        ("Số dư đầu năm", m.o(ng)), ("- Thuê tài chính trong năm", thue), ("- Mua lại TSCĐ thuê tài chính", None), ("- Tăng khác", m.pd(ng) - thue),
        ("- Trả lại TSCĐ thuê tài chính", -tra), ("- Giảm khác", -(m.pc(ng) - tra)), ("Số dư cuối năm", m.c(ng))])
    kh, tra2 = m.pc(hm, ("154", "6")), m.pd(hm, ("212", "811"))
    t.add("Giá trị hao mòn lũy kế", head=True, level=0)
    h0, h1 = block(ctx, t, "V.11", "Hao mòn TSCĐ thuê tài chính", [
        ("Số dư đầu năm", m.o(hm, -1)), ("- Khấu hao trong năm", kh), ("- Mua lại TSCĐ thuê tài chính", None), ("- Tăng khác", m.pc(hm) - kh),
        ("- Trả lại TSCĐ thuê tài chính", -tra2), ("- Giảm khác", -(m.pd(hm) - tra2)), ("Số dư cuối năm", m.c(hm, -1))])
    t.add("Giá trị còn lại", head=True, level=0)
    t.add("- Tại ngày đầu năm", [n0 - h0], cnt=False)
    t.add("- Tại ngày cuối năm", [n1 - h1], cnt=False)
    ctx.ck_b01("V.11", "Nguyên giá TSCĐ thuê tài chính", "225", n1, n0)
    ctx.ck_b01("V.11", "Hao mòn TSCĐ thuê tài chính", "226", h1, h0, sign=-1)
    ctx.ck_b01("V.11", "Giá trị còn lại TSCĐ thuê tài chính", "224", n1 - h1, n0 - h0)
    return section("V.11", "Tăng, giảm tài sản cố định thuê tài chính", t, requires=[
        "Tách theo nhóm tài sản (nhà cửa, vật kiến trúc; máy móc, thiết bị; phương tiện vận tải, truyền dẫn...).",
        "Dòng Mua lại TSCĐ thuê tài chính: hệ thống không phân biệt (chuyển TK 212 sang TK 211 nằm ở dòng Giảm khác).",
        "Tiền thuê phát sinh thêm ghi nhận là chi phí trong năm, căn cứ xác định; điều khoản gia hạn thuê hoặc quyền mua tài sản.",
        "Danh mục TSCĐ thuê tài chính đang hiện hữu có giá trị từ 10 % tổng giá trị TSCĐ thuê tài chính trở lên.",
    ], note=STOCK_NOTE + " Nguyên giá lấy TK 212, hao mòn TK 2142. Trả lại tài sản gồm bút toán đối ứng TK 3412, 2142, 811.")


def sec_v12a(ctx):
    t = Tbl(bcols(["Giá gốc", "Giá trị có thể thu hồi"]))
    t.add("1. Súc vật nuôi lấy sản phẩm một lần", head=True)
    brow(ctx, t, "a) Súc vật nuôi lấy sản phẩm một lần ngắn hạn", [fm.D("2152", cls=NS), None], level=2, id="s1")
    brow(ctx, t, "b) Súc vật nuôi lấy sản phẩm một lần dài hạn", [fm.D("2152", cls=LT), None], level=2, id="s2")
    t.add("2. Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần", head=True)
    brow(ctx, t, "a) Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần ngắn hạn", [fm.D("2153", cls=NS), None], level=2, id="c1")
    brow(ctx, t, "b) Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần dài hạn", [fm.D("2153", cls=LT), None], level=2, id="c2")
    brow(ctx, t, "3. Súc vật cho sản phẩm định kỳ chưa đạt đến giai đoạn trưởng thành", [fm.D("21511"), None], id="d")
    for key, code, msg in (("s1", "151", "Súc vật nuôi lấy sản phẩm một lần ngắn hạn"), ("s2", "236", "Súc vật nuôi lấy sản phẩm một lần dài hạn"),
                           ("c1", "152", "Cây trồng theo mùa vụ ngắn hạn"), ("c2", "237", "Cây trồng theo mùa vụ dài hạn"),
                           ("d", "232", "Súc vật cho sản phẩm định kỳ chưa trưởng thành")):
        ctx.ck_b01("V.12a", msg, code, t.v(key, 0), t.v(key, 2))
    return section("V.12a", "Tài sản sinh học: 12.1. Tài sản sinh học khác, trừ súc vật cho sản phẩm định kỳ đạt đến giai đoạn trưởng thành", t, requires=[
        "Giá trị có thể thu hồi (hệ thống chỉ lưu dự phòng TK 2295 theo kỳ hạn, chưa theo từng loại, nằm trong các chỉ tiêu 153, 238 của B01-DN).",
        "Miêu tả loại tài sản sinh học chiếm từ 10 % trở lên; phương pháp phân bổ chi phí chăm sóc, nuôi trồng; phương pháp, thời gian, tỷ lệ khấu hao.",
        "Tổng giá trị ghi sổ và khấu hao lũy kế đầu kỳ, cuối kỳ; dự phòng tổn thất; giá trị dùng để thế chấp, cầm cố; cam kết đầu tư hoặc mua; giá trị hợp lý trừ chi phí bán (nếu có).",
    ])


def sec_v12b(ctx):
    m = Mx(ctx)
    t = Tbl(cols("Khoản mục", [("", ["Tổng cộng"])]))
    ng, hm = "215121", "215122"
    tl = m.pc(ng, ("214", "811"))
    t.add("Nguyên giá", head=True, level=0)
    n0, n1 = block(ctx, t, "V.12b", "Nguyên giá súc vật cho sản phẩm định kỳ", [
        ("Số dư đầu năm", m.o(ng)), ("- Mua trong năm (gồm cả tăng khác)", m.pd(ng)), ("- Thanh lý, nhượng bán", -tl), ("- Giảm khác", -(m.pc(ng) - tl)),
        ("Số dư cuối năm", m.c(ng))])
    kh, tl2 = m.pc(hm, ("154", "6")), m.pd(hm, ("215", "811"))
    t.add("Giá trị hao mòn lũy kế", head=True, level=0)
    h0, h1 = block(ctx, t, "V.12b", "Khấu hao súc vật cho sản phẩm định kỳ", [
        ("Số dư đầu năm", m.o(hm, -1)), ("- Khấu hao trong năm", kh), ("- Tăng khác", m.pc(hm) - kh), ("- Thanh lý, nhượng bán", -tl2),
        ("- Giảm khác", -(m.pd(hm) - tl2)), ("Số dư cuối năm", m.c(hm, -1))])
    t.add("Giá trị còn lại", head=True, level=0)
    t.add("- Tại ngày đầu năm", [n0 - h0], cnt=False)
    t.add("- Tại ngày cuối năm", [n1 - h1], cnt=False)
    ctx.ck_b01("V.12b", "Nguyên giá súc vật cho sản phẩm định kỳ trưởng thành", "234", n1, n0)
    ctx.ck_b01("V.12b", "Khấu hao lũy kế súc vật cho sản phẩm định kỳ trưởng thành", "235", h1, h0, sign=-1)
    return section("V.12b", "Tài sản sinh học: 12.2. Súc vật cho sản phẩm định kỳ đạt đến giai đoạn trưởng thành", t, requires=[
        "Tách theo nhóm súc vật cho sản phẩm định kỳ (Nhóm 1, Nhóm 2... theo phân loại của doanh nghiệp).",
    ], note=STOCK_NOTE + " Nguyên giá lấy TK 215121, khấu hao TK 215122; dòng Mua trong năm gồm mọi phát sinh Nợ của TK 215121.")


def sec_v13(ctx):
    t = Tbl(cols("Khoản mục", [("", ["Số đầu năm", "Tăng trong năm", "Giảm trong năm", "Số cuối năm"])]))
    a = mrow(ctx, t, "Nguyên giá (TK 217)", ["217"], "D", id="ng", bold=True)
    b = mrow(ctx, t, "Giá trị hao mòn lũy kế (TK 2147)", ["2147"], "C", id="hm", bold=True)
    t.add("Giá trị còn lại", [x - y for x, y in zip(a["vals"], b["vals"])], bold=True, cnt=False)
    mv_foot(ctx, "V.13", "Nguyên giá bất động sản đầu tư", a["vals"], ORD_DIC)
    mv_foot(ctx, "V.13", "Hao mòn bất động sản đầu tư", b["vals"], ORD_DIC)
    ctx.ck_b01("V.13", "Nguyên giá bất động sản đầu tư", "241", a["vals"][3], a["vals"][0])
    ctx.ck_b01("V.13", "Hao mòn bất động sản đầu tư", "242", b["vals"][3], b["vals"][0], sign=-1)
    return section("V.13", "Tăng, giảm bất động sản đầu tư", t, requires=[
        "Tách bất động sản đầu tư cho thuê và bất động sản đầu tư nắm giữ chờ tăng giá; tách theo loại (quyền sử dụng đất, nhà, nhà và quyền sử dụng đất, cơ sở hạ tầng).",
        "Tổn thất do suy giảm giá trị của bất động sản đầu tư nắm giữ chờ tăng giá (hệ thống chưa có tài khoản riêng).",
        "Giá trị còn lại cuối kỳ dùng để thế chấp, cầm cố; nguyên giá đã khấu hao hết nhưng vẫn cho thuê hoặc nắm giữ chờ tăng giá; danh mục có giá trị từ 10 % trở lên.",
    ], note="Bảng gộp theo tài khoản: nguyên giá TK 217, hao mòn TK 2147; giảm do thanh lý, nhượng bán, chuyển mục đích nằm trong cột Giảm.")


def sec_v14(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "a) Ngắn hạn (chi tiết theo từng nội dung chi)", [fm.DLEAF("242", NS)], id="st", expand="242")
    brow(ctx, t, "b) Dài hạn (chi tiết theo từng nội dung chi)", [fm.DLEAF("242", LT)], id="lt", expand="242")
    brow(ctx, t, "Cộng", [sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.14", "Chi phí chờ phân bổ ngắn hạn", "161", t.v("st", 0), t.v("st", 1))
    ctx.ck_b01("V.14", "Chi phí chờ phân bổ dài hạn", "271", t.v("lt", 0), t.v("lt", 1))
    return section("V.14", "Chi phí chờ phân bổ", t, requires=[
        "Chi tiết theo từng nội dung chi: hệ thống chỉ bung được khi doanh nghiệp mở tài khoản chi tiết dưới TK 242.",
    ], note="Chi phí chờ phân bổ dài hạn không tái phân loại sang ngắn hạn (hướng dẫn chỉ tiêu 271).")


def sec_v15(ctx):
    t = Tbl(ccols("Khoản mục"))
    ids_s = ["s1", "s2", "s3", "s4"]
    brow(ctx, t, "a) Ngắn hạn (chi tiết theo từng khoản mục)", [sum_of(*ids_s)], bold=True, id="st")
    brow(ctx, t, "- Thuế GTGT được khấu trừ", [fm.D("133")], level=2, id="s1", cnt=False)
    brow(ctx, t, "- Thuế và các khoản khác phải thu Nhà nước", [fm.D("1383") + fm.DLEAF("333", NS)], level=2, id="s2", cnt=False)
    brow(ctx, t, "- Giao dịch mua bán lại trái phiếu Chính phủ", [fm.D("171")], level=2, id="s3", cnt=False)
    brow(ctx, t, "- Tài sản ngắn hạn khác", [fm.D("2288", cls=NS) + fm.D(*CASH_CONTRA, "1281", "1288", cls=["RS"])], level=2, id="s4", cnt=False)
    ids_l = ["l1", "l2"]
    brow(ctx, t, "b) Dài hạn (chi tiết theo từng khoản mục)", [sum_of(*ids_l)], bold=True, id="lt")
    brow(ctx, t, "- Thiết bị, vật tư, phụ tùng thay thế dài hạn", [fm.D("153", cls=LT) + fm.NEG_C("2294", cls=["TL"])], level=2, id="l1", cnt=False)
    brow(ctx, t, "- Tài sản dài hạn khác", [fm.D("2288", cls=LT) + fm.D(*CASH_CONTRA, "1281", "1288", cls=["RL"])], level=2, id="l2", cnt=False)
    brow(ctx, t, "Cộng", [sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.15", "Tài sản ngắn hạn khác (trừ chi phí chờ phân bổ)", ["162", "163", "164", "165"], t.v("st", 0), t.v("st", 1))
    ctx.ck_b01("V.15", "Tài sản dài hạn khác (trừ chi phí chờ phân bổ, tài sản thuế hoãn lại)", ["273", "274"], t.v("lt", 0), t.v("lt", 1))
    return section("V.15", "Tài sản khác", t, requires=[
        "Chi tiết thêm theo bản chất từng khoản nếu doanh nghiệp cần (bảng này chia theo các chỉ tiêu của B01-DN).",
    ], note="Chi phí chờ phân bổ trình bày ở V.14, tài sản thuế thu nhập hoãn lại ở V.26 nên không lặp lại ở đây; tiền và tương đương tiền bị hạn chế sử dụng nằm trong dòng Tài sản khác (xem thêm VIII.1).")


# ================================================================ V.16 đến V.26
def _sum4(*ids):
    return [sum_of(*ids)] * 4


def sec_v16(ctx):
    order = ORD_CTDG
    t = Tbl(cols("Khoản mục", [("", ["Cuối năm"]), ("Trong năm", ["Tăng", "Giảm"]), ("", ["Đầu năm"])]))
    rows = {}
    rows["a"] = mrow(ctx, t, "a) Vay ngắn hạn (thuyết minh chi tiết theo đối tượng nếu có số dư chiếm từ 10 % trở lên trên tổng số dư các khoản vay ngắn hạn)",
                     ["3411"], "C", NS, order, expand=True, id="a", bold=True)
    rows["b"] = mrow(ctx, t, "b) Vay dài hạn (tương tự ngắn hạn)", ["3411"], "C", LT, order, expand=True, id="b", bold=True)
    t.add("c) Các khoản vay từ các bên liên quan", id="c", cnt=False)
    t.add("Cộng (a + b)", _sum4("a", "b"), level=0, bold=True, id="vay", cnt=False)
    t.add("d) Các khoản nợ thuê tài chính (TK 3412; chi tiết theo kỳ hạn thanh toán ở mục V.16d)", head=True)
    rows["d1"] = mrow(ctx, t, "- Nợ thuê tài chính ngắn hạn", ["3412"], "C", NS, order, level=2, id="d1")
    rows["d2"] = mrow(ctx, t, "- Nợ thuê tài chính dài hạn", ["3412"], "C", LT, order, level=2, id="d2")
    t.add("Cộng vay và nợ thuê tài chính", _sum4("a", "b", "d1", "d2"), level=0, bold=True, id="tot", cnt=False)
    for k, nm in (("a", "Vay ngắn hạn"), ("b", "Vay dài hạn"), ("d1", "Nợ thuê tài chính ngắn hạn"), ("d2", "Nợ thuê tài chính dài hạn")):
        mv_foot(ctx, "V.16", nm, rows[k]["vals"], order)
    ctx.keep["v16"] = (t.v("tot", 0), t.v("tot", 3))
    return section("V.16", "Vay và nợ thuê tài chính", t, requires=[
        "Vay từ các bên liên quan (hệ thống không đánh dấu bên liên quan).",
        "Chi tiết theo từng chủ nợ chiếm từ 10 % trở lên (TK 341 không theo dõi đối tượng; bảng chỉ bung theo tài khoản chi tiết do doanh nghiệp tự mở dưới TK 3411).",
    ], note="Vay lấy TK 3411, nợ thuê tài chính TK 3412, chia ngắn hạn, dài hạn theo phân loại kỳ hạn của dòng bút toán. Cột Tăng là số phát sinh Có, cột Giảm là số phát sinh Nợ "
            "(kể cả chuyển kỳ hạn bằng chứng từ Phân loại lại kỳ hạn: tăng ở ngắn hạn, giảm ở dài hạn). Trái phiếu trình bày ở mục V.23.")


def sec_v16d(ctx):
    t = Tbl(cols("Thời hạn", [(THIS, ["Tổng khoản thanh toán tiền thuê tài chính", "Trả tiền lãi thuê", "Trả nợ gốc"]),
                              (LAST, ["Tổng khoản thanh toán tiền thuê tài chính", "Trả tiền lãi thuê", "Trả nợ gốc"])]))
    for lb in ("Từ 1 năm trở xuống", "Trên 1 năm đến 5 năm", "Trên 5 năm", "Nợ thuê tài chính từ các bên liên quan"):
        t.add(lb)
    t.add("Cộng", level=0, bold=True)
    return section("V.16d", "Vay và nợ thuê tài chính: d) Các khoản nợ thuê tài chính (theo thời hạn thanh toán)", t, requires=[
        "Lịch thanh toán tiền thuê tài chính theo thời hạn (đến 1 năm, trên 1 đến 5 năm, trên 5 năm), phần lãi thuê và nợ gốc: lấy từ hợp đồng thuê tài chính (hệ thống không lưu lịch trả nợ).",
        "Nợ thuê tài chính từ các bên liên quan; chi tiết theo đối tượng nếu có số dư chiếm từ 10 % trở lên.",
    ])


def sec_v16e(ctx):
    t = Tbl(cols("Khoản mục", [(CUR, ["Gốc", "Lãi"]), (OPEN, ["Gốc", "Lãi"])]))
    for lb in ("- Vay", "- Nợ thuê tài chính", "- Lý do quá hạn chưa thanh toán"):
        t.add(lb)
    t.add("Cộng", level=0, bold=True)
    return section("V.16đ", "Vay và nợ thuê tài chính: đ) Số vay và nợ thuê tài chính quá hạn chưa thanh toán; e) từ các bên liên quan đã quá hạn", t, requires=[
        "Số vay, nợ thuê tài chính quá hạn chưa thanh toán (gốc, lãi) và lý do: hệ thống không lưu ngày đến hạn của từng khoản vay.",
        "Phần quá hạn của các khoản vay, nợ thuê tài chính từ các bên liên quan (mục e).",
    ])


def sec_v17(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "a) Phải trả người bán ngắn hạn", [fm.CP("331", ["", "TS"])], bold=True, id="a")
    rows, r0, r1, _, _ = partner_detail(ctx, "331", ("", "TS"), "C")
    t.add("- Chi tiết cho từng đối tượng chiếm từ 10 % trở lên trên tổng số phải trả", head=True, level=2)
    for label, v0, v1 in rows:
        t.add(label, [v0, v1], level=3, cnt=False)
    t.add("- Phải trả cho các đối tượng khác", [r0, r1], level=2, cnt=False)
    brow(ctx, t, "b) Phải trả người bán dài hạn (chi tiết tương tự ngắn hạn)", [fm.CP("331", LT)], bold=True, id="b")
    rows, r0, r1, _, _ = partner_detail(ctx, "331", ("L",), "C")
    for label, v0, v1 in rows:
        t.add(label, [v0, v1], level=3, cnt=False)
    if rows:
        t.add("- Phải trả cho các đối tượng khác", [r0, r1], level=2, cnt=False)
    brow(ctx, t, "Cộng", [sum_of("a", "b")], level=0, bold=True, id="tot")
    t.add("c) Số nợ quá hạn chưa thanh toán", head=True)
    t.add("- Chi tiết từng đối tượng chiếm 10 % trở lên trên tổng số quá hạn", level=2)
    t.add("- Các đối tượng khác", level=2)
    t.add("Cộng", level=0, bold=True)
    t.add("d) Phải trả người bán là các bên liên quan (chi tiết cho từng đối tượng)")
    ctx.ck_b01("V.17", "Phải trả người bán ngắn hạn", "311", t.v("a", 0), t.v("a", 1))
    ctx.ck_b01("V.17", "Phải trả người bán dài hạn", "331", t.v("b", 0), t.v("b", 1))
    return section("V.17", "Phải trả người bán", t, requires=[
        "Số nợ quá hạn chưa thanh toán và chi tiết từng đối tượng (hệ thống không lưu hạn thanh toán, ngày quá hạn).",
        "Phải trả người bán là các bên liên quan (hệ thống không đánh dấu bên liên quan).",
    ], note="Phải trả ngắn hạn gồm cả phải trả mua sắm TSCĐ, xây dựng cơ bản (phân loại TS). Chỉ liệt kê nhà cung cấp chiếm từ 10 % trở lên tổng số phải trả cùng kỳ hạn.")


def sec_v18(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "Phải trả về cổ tức, lợi nhuận", [fm.C("332")], id="a", bold=True)
    ctx.ck_b01("V.18", "Phải trả cổ tức, lợi nhuận", "313", t.v("a", 0), t.v("a", 1))
    return section("V.18", "Phải trả về cổ tức, lợi nhuận", t, requires=[
        "Thời hạn trả cổ tức hoặc lợi nhuận bằng tiền, tài sản phi tiền tệ cho cổ đông, chủ sở hữu.",
        "Các khoản cổ tức, lợi nhuận đã cam kết trả nhưng quá thời hạn mà doanh nghiệp chưa thanh toán.",
    ], note="Số dư Có TK 332.")


def sec_v19(ctx):
    t = Tbl(cols("Khoản mục", [("", [OPEN, "Số phải nộp trong năm", "Số đã thực nộp trong năm", CUR])]))
    s0, s1 = ctx.snap(ctx.open), ctx.snap(ctx.to)
    f = ctx.flows(ctx.year_start, ctx.to)
    codes = sorted(c for c, a in ctx.accts.items() if c.startswith("333") and a["postable"])
    if "1383" in ctx.accts:
        codes.append("1383")
    pay, rec = [], []
    for c in codes:
        n0, n1 = s0.net.get(c, 0), s1.net.get(c, 0)
        paid = pd(f, c, CASH_CONTRA) - pc(f, c, CASH_CONTRA)
        if not (n0 or n1 or paid or pd(f, c) or pc(f, c)):
            continue
        label = f"{ctx.name(c)} (TK {c})"
        if n1 <= 0:       # dư Có hoặc bằng 0: phải nộp (số hiển thị theo chiều phải nộp)
            pay.append((label, [-n0, -n1 + n0 + paid, paid, -n1]))
        else:             # dư Nợ cuối năm: phải thu Nhà nước (số hiển thị theo chiều phải thu)
            rec.append((label, [n0, n0 - n1 + paid, paid, n1]))

    def group(key, title, items, st_terms, lt_terms):
        t.add(title, head=True)
        ids = []
        for i, (label, vals) in enumerate(items):
            t.add(label, vals, level=2, id=f"{key}{i}", cnt=False)
            ids.append(f"{key}{i}")
        t.add("- Ngắn hạn", [_ev(s0, st_terms), None, None, _ev(s1, st_terms)], level=2, id=f"{key}st", cnt=False)
        t.add("- Dài hạn", [_ev(s0, lt_terms), None, None, _ev(s1, lt_terms)], level=2, id=f"{key}lt", cnt=False)
        tot = [sum_of(f"{key}st", f"{key}lt"), sum_of(*ids), sum_of(*ids), sum_of(f"{key}st", f"{key}lt")]
        t.add("Cộng", tot, level=0, bold=True, id=f"{key}tot", cnt=False)
    group("a", "a) Phải nộp (chi tiết từng loại thuế)", pay, fm.CLEAF("333", NS), fm.CLEAF("333", LT))
    group("b", "b) Phải thu (chi tiết từng loại thuế)", rec, fm.D("1383") + fm.DLEAF("333", NS), fm.DLEAF("333", LT))
    ctx.ck_b01("V.19", "Thuế và các khoản phải nộp Nhà nước ngắn hạn", "314", t.v("ast", 3), t.v("ast", 0))
    ctx.ck_b01("V.19", "Thuế và các khoản phải nộp Nhà nước dài hạn", "333", t.v("alt", 3), t.v("alt", 0))
    ctx.ck_b01("V.19", "Thuế và các khoản khác phải thu Nhà nước ngắn hạn", "163", t.v("bst", 3), t.v("bst", 0))
    for key, nm in (("a", "phải nộp"), ("b", "phải thu")):
        r = t.ids[f"{key}tot"]["values"]
        sgn = 1 if key == "a" else -1
        ctx.ck("V.19", f"Nhóm {nm}: đầu năm cộng số phải nộp trừ số đã nộp bằng cuối năm",
               r[0] + sgn * (r[1] - r[2]), r[3])
    return section("V.19", "Thuế và các khoản phải nộp nhà nước", t, requires=[
        "Nếu thuộc đối tượng nộp thuế thu nhập doanh nghiệp bổ sung theo quy định về thuế tối thiểu toàn cầu: thuyết minh tiêu thức hoặc căn cứ ghi nhận số thuế phải nộp bổ sung "
        "trong năm và số điều chỉnh nghĩa vụ thuế do chênh lệch giữa năm kê khai thuế và năm ghi nhận chi phí thuế.",
    ], note="Mỗi loại thuế là một tài khoản chi tiết của TK 333 (và TK 1383). Số đã thực nộp là phát sinh Nợ trừ phát sinh Có đối ứng tiền (TK 111, 112, 113). "
            "Số phải nộp trong năm tính bằng cuối năm trừ đầu năm cộng số đã nộp, nên đã gồm khấu trừ, bù trừ, hoàn thuế không bằng tiền. "
            "Loại thuế có số dư Nợ cuối năm (nộp thừa) xếp ở nhóm b) Phải thu, nhóm này số phải nộp là đầu năm trừ cuối năm cộng số đã nộp. "
            "Dòng Ngắn hạn, Dài hạn lấy theo cách của chỉ tiêu 314, 333, 163 của B01-DN nên chỉ có số đầu năm và cuối năm.")


def sec_v20(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "a) Ngắn hạn (chi tiết theo từng nội dung chi)", [fm.C("335", cls=NS)], id="st", expand="335")
    brow(ctx, t, "b) Dài hạn (chi tiết theo từng nội dung chi)", [fm.C("335", cls=LT)], id="lt", expand="335")
    brow(ctx, t, "Cộng", [sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.20", "Chi phí phải trả ngắn hạn", "316", t.v("st", 0), t.v("st", 1))
    ctx.ck_b01("V.20", "Chi phí phải trả dài hạn", "334", t.v("lt", 0), t.v("lt", 1))
    return section("V.20", "Chi phí phải trả", t, requires=[
        "Chi tiết theo từng nội dung chi (lãi vay phải trả, chi phí trích trước...): hệ thống chỉ bung được khi doanh nghiệp mở tài khoản chi tiết dưới TK 335.",
    ])


def sec_v21(ctx):
    t = Tbl(ccols("Khoản mục"))
    ids = ["s1", "s2", "s3", "s4", "s5", "s6", "s7"]
    brow(ctx, t, "a) Ngắn hạn", [sum_of(*ids)], bold=True, id="st")
    for i, (lb, acc) in enumerate((("- Tài sản thừa chờ giải quyết", "3381"), ("- Kinh phí công đoàn", "3382"), ("- Bảo hiểm xã hội", "3383"),
                                   ("- Bảo hiểm y tế", "3384"), ("- Bảo hiểm thất nghiệp", "3386"), ("- Nhận ký quỹ, ký cược ngắn hạn", "344"))):
        brow(ctx, t, lb, [fm.C(acc, cls=NS)], level=2, id=ids[i], cnt=False)
    brow(ctx, t, "- Các khoản phải trả, phải nộp khác", [fm.C("3388", cls=NS) + fm.CLEAF("138", NS)], level=2, id=ids[6], cnt=False)
    brow(ctx, t, "b) Dài hạn (chi tiết từng khoản mục)", [sum_of("l1", "l2")], bold=True, id="lt")
    brow(ctx, t, "- Nhận ký quỹ, ký cược dài hạn", [fm.C("344", cls=LT)], level=2, id="l1", cnt=False)
    brow(ctx, t, "- Các khoản phải trả, phải nộp khác", [fm.C("3381", "3382", "3383", "3384", "3386", "3388", cls=LT)], level=2, id="l2", cnt=False)
    t.add("c) Số nợ quá hạn chưa thanh toán (chi tiết từng khoản mục trong đó nêu rõ lý do chưa thanh toán nợ quá hạn)", id="c", cnt=False)
    brow(ctx, t, "Cộng (a + b)", [sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.21", "Phải trả ngắn hạn khác", "320", t.v("st", 0), t.v("st", 1))
    ctx.ck_b01("V.21", "Phải trả dài hạn khác", "338", t.v("lt", 0), t.v("lt", 1))
    return section("V.21", "Phải trả khác", t, requires=[
        "Số nợ quá hạn chưa thanh toán và lý do (hệ thống không lưu hạn thanh toán).",
    ], note="Dòng các khoản phải trả, phải nộp khác ngắn hạn gồm TK 3388 và số dư Có của các tài khoản con TK 138; doanh thu chờ phân bổ (TK 3387) ở mục V.22.")


def sec_v22(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "a) Ngắn hạn (chi tiết từng nội dung)", [fm.C("3387", cls=NS)], id="st", expand="3387")
    brow(ctx, t, "b) Dài hạn (chi tiết từng nội dung)", [fm.C("3387", cls=LT)], id="lt", expand="3387")
    t.add("c) Khả năng không thực hiện được hợp đồng với khách hàng (chi tiết từng nội dung, lý do không có khả năng thực hiện được hợp đồng với khách hàng)", id="c", cnt=False)
    brow(ctx, t, "Cộng", [sum_of("st", "lt")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.22", "Doanh thu chờ phân bổ ngắn hạn", "319", t.v("st", 0), t.v("st", 1))
    ctx.ck_b01("V.22", "Doanh thu chờ phân bổ dài hạn", "337", t.v("lt", 0), t.v("lt", 1))
    return section("V.22", "Doanh thu chờ phân bổ", t, requires=[
        "Chi tiết từng nội dung (bung theo tài khoản chi tiết dưới TK 3387 nếu doanh nghiệp đã mở).",
        "Khả năng không thực hiện được hợp đồng với khách hàng và lý do.",
    ])


def sec_v23a(ctx):
    t = Tbl(ccols("Khoản mục (chi tiết theo từng loại)"))
    brow(ctx, t, "a) Trái phiếu phát hành", [sum_of("st", "lt")], bold=True, id="a")
    brow(ctx, t, "- Ngắn hạn (TK 3431)", [fm.C("3431", cls=NS)], level=2, id="st", cnt=False)
    brow(ctx, t, "- Dài hạn (TK 3431)", [fm.C("3431", cls=LT)], level=2, id="lt", cnt=False)
    for lb in ("- Loại phát hành theo mệnh giá", "- Loại phát hành có chiết khấu", "- Loại phát hành có phụ trội"):
        t.add(lb, level=2, cnt=False)
    brow(ctx, t, "Cộng", [sum_of("a")], level=0, bold=True, id="tot")
    t.add("b) Thuyết minh chi tiết về trái phiếu các bên liên quan nắm giữ (theo từng loại trái phiếu)", cnt=False)
    t.add("c) Chi phí phát hành trái phiếu", cnt=False)
    t.add("Cộng", level=0, bold=True, cnt=False)
    ctx.keep["v23a"] = (t.v("tot", 0), t.v("tot", 1))
    return section("V.23a", "Trái phiếu phát hành: 23.1. Trái phiếu thường", t, requires=[
        "Tách theo loại phát hành (theo mệnh giá, có chiết khấu, có phụ trội) và chi phí phát hành trái phiếu (TK 3431 chưa có tài khoản chi tiết theo loại).",
        "Trái phiếu các bên liên quan nắm giữ theo từng loại.",
        "Thời điểm phát hành, số lượng từng loại, lãi suất, kỳ hạn gốc theo từng nhóm; phương pháp phân bổ chiết khấu, phụ trội, chi phí phát hành.",
    ], note="Dòng Cộng là tổng dư Có TK 3431 (trái phiếu thường).")


def sec_v23b(ctx):
    t = Tbl(ccols("Khoản mục"))
    brow(ctx, t, "- Giá trị phần nợ gốc trái phiếu chuyển đổi ngắn hạn (TK 3432)", [fm.C("3432", cls=NS)], id="st")
    brow(ctx, t, "- Giá trị phần nợ gốc trái phiếu chuyển đổi dài hạn (TK 3432)", [fm.C("3432", cls=LT)], id="lt")
    brow(ctx, t, "- Giá trị phần quyền chọn cổ phiếu (TK 4113)", [fm.C("4113")], id="opt")
    ctx.ck_b01("V.23b", "Trái phiếu chuyển đổi dài hạn", "340", t.v("lt", 0), t.v("lt", 1))
    ctx.ck_b01("V.23b", "Quyền chọn chuyển đổi trái phiếu", "413", t.v("opt", 0), t.v("opt", 1))
    v16, v23a = ctx.keep["v16"], ctx.keep["v23a"]
    ctx.ck_b01("V.16", "Vay, nợ thuê tài chính (V.16) cộng trái phiếu thường (V.23a) và trái phiếu chuyển đổi ngắn hạn (V.23b) bằng chỉ tiêu 321 + 339",
               ["321", "339"], v16[0] + v23a[0] + t.v("st", 0), v16[1] + v23a[1] + t.v("st", 1))
    return section("V.23b", "Trái phiếu phát hành: 23.2. Trái phiếu chuyển đổi", t, requires=[
        "Tại thời điểm đầu kỳ, phát hành thêm, chuyển thành cổ phiếu, đáo hạn không chuyển đổi, cuối kỳ: thời điểm phát hành, kỳ hạn gốc và còn lại, số lượng, mệnh giá, lãi suất, "
        "tỷ lệ chuyển đổi, lãi suất chiết khấu, giá trị phần nợ gốc và phần quyền chọn từng loại (mục a đến đ).",
        "Số lượng trái phiếu đã chuyển đổi, số cổ phiếu phát hành thêm, giá trị nợ gốc ghi tăng vốn chủ sở hữu; số lượng và giá trị đáo hạn không chuyển đổi.",
        "Thuyết minh chi tiết về trái phiếu chuyển đổi các bên liên quan nắm giữ (mục e).",
    ], note="Phần nợ gốc trái phiếu chuyển đổi ngắn hạn nằm trong chỉ tiêu 321 của B01-DN (TK 343), phần dài hạn ở chỉ tiêu 340.")


def sec_v24(ctx):
    return section("V.24", "Cổ phiếu ưu đãi phân loại là nợ phải trả", requires=[
        "Mệnh giá.",
        "Đối tượng được phát hành (ban lãnh đạo, cán bộ, nhân viên, đối tượng khác).",
        "Điều khoản bắt buộc mua lại hoặc bên phát hành phải trả cổ tức ở mức cố định không phụ thuộc kết quả kinh doanh (thời gian, giá mua lại, các điều khoản cơ bản khác).",
        "Giá trị đã mua lại trong kỳ; các thuyết minh khác.",
    ], note="Hệ thống xếp toàn bộ TK 41112 vào vốn chủ sở hữu (chỉ tiêu 411b của B01-DN); phần cổ phiếu ưu đãi phân loại là nợ phải trả (chỉ tiêu 341) cần doanh nghiệp điều chỉnh thủ công, nên không tự lập số liệu.")


def sec_v25(ctx):
    order = ORD_DIC
    t = Tbl(cols("Khoản mục", [("", ["Đầu năm", "Số dự phòng tăng trong năm", "Số dự phòng giảm trong năm", "Cuối năm"])]))
    leaves = [c for c, a in sorted(ctx.accts.items()) if c.startswith("352") and a["postable"]] or ["352"]

    def group(key, title, cls):
        t.add(title, head=True)
        ids = []
        for c in leaves:
            vals = mvals(ctx, [c], "C", cls, order)
            if any(vals):
                t.add(f"{ctx.name(c)} (TK {c})", vals, level=2, id=f"{key}{c}", cnt=False)
                ids.append(f"{key}{c}")
                mv_foot(ctx, "V.25", f"{ctx.name(c)} ({'ngắn hạn' if cls == NS else 'dài hạn'})", vals, order)
        t.add("Cộng", _sum4(*ids), level=0, bold=True, id=f"{key}tot", cnt=False)
    group("a", "a) Ngắn hạn (chi tiết theo từng loại dự phòng phải trả)", NS)
    group("b", "b) Dài hạn (tương tự ngắn hạn)", LT)
    ctx.ck_b01("V.25", "Dự phòng phải trả ngắn hạn", "322", t.v("atot", 3), t.v("atot", 0))
    ctx.ck_b01("V.25", "Dự phòng phải trả dài hạn", "343", t.v("btot", 3), t.v("btot", 0))
    return section("V.25", "Dự phòng phải trả", t, requires=[
        "Nghĩa vụ pháp lý hoặc nghĩa vụ liên đới, căn cứ ước tính giá trị của nghĩa vụ hoàn nguyên môi trường, thu dọn, khôi phục, hoàn trả mặt bằng (nếu có).",
        "Tổng chi phí ước tính phải chi trợ cấp thôi việc cho người lao động theo pháp luật lao động.",
    ], note="Mỗi dòng là một tài khoản chi tiết của TK 352 (bảo hành sản phẩm, hàng hóa; bảo hành công trình xây dựng; tái cơ cấu doanh nghiệp; phải trả khác). Cột tăng là phát sinh Có, cột giảm là phát sinh Nợ.")


def sec_v26(ctx):
    t = Tbl(ccols("Khoản mục"))
    t.add("a) Tài sản thuế thu nhập hoãn lại", head=True)
    for lb in ("- Thuế suất thuế TNDN sử dụng để xác định giá trị tài sản thuế thu nhập hoãn lại",
               "- Tài sản thuế thu nhập hoãn lại liên quan đến khoản chênh lệch tạm thời được khấu trừ",
               "- Tài sản thuế thu nhập hoãn lại liên quan đến khoản lỗ tính thuế chưa sử dụng",
               "- Tài sản thuế thu nhập hoãn lại liên quan đến khoản ưu đãi tính thuế chưa sử dụng",
               "- Số bù trừ với thuế thu nhập hoãn lại phải trả"):
        t.add(lb, level=2, cnt=False)
    brow(ctx, t, "Tài sản thuế thu nhập hoãn lại", [fm.D("243")], bold=True, id="ts")
    t.add("b) Thuế thu nhập hoãn lại phải trả", head=True)
    for lb in ("- Thuế suất thuế TNDN sử dụng để xác định giá trị thuế thu nhập hoãn lại phải trả",
               "- Thuế thu nhập hoãn lại phải trả phát sinh từ các khoản chênh lệch tạm thời chịu thuế",
               "- Số bù trừ với tài sản thuế thu nhập hoãn lại"):
        t.add(lb, level=2, cnt=False)
    brow(ctx, t, "Thuế thu nhập hoãn lại phải trả", [fm.C("347")], bold=True, id="tp")
    ctx.ck_b01("V.26", "Tài sản thuế thu nhập hoãn lại", "272", t.v("ts", 0), t.v("ts", 1))
    ctx.ck_b01("V.26", "Thuế thu nhập hoãn lại phải trả", "342", t.v("tp", 0), t.v("tp", 1))
    return section("V.26", "Tài sản thuế thu nhập hoãn lại và thuế thu nhập hoãn lại phải trả", t, requires=[
        "Thuế suất thuế TNDN dùng để xác định giá trị (hệ thống không lưu thuế suất).",
        "Phân tích tài sản thuế hoãn lại theo chênh lệch tạm thời được khấu trừ, lỗ tính thuế, ưu đãi thuế chưa sử dụng; số bù trừ với thuế hoãn lại phải trả; "
        "thuế hoãn lại phải trả theo chênh lệch tạm thời chịu thuế (TK 243, 347 chỉ có tổng số dư).",
    ], note="Chỉ lập được dòng tổng từ số dư TK 243 và TK 347.")


# ================================================================ V.27 đến V.32
EQ_COLS = [   # (nhãn cột mẫu B09-DN, tài khoản, nhóm biến động)
    ("Vốn góp của chủ sở hữu", ("4111",), "cap"),
    ("Thặng dư vốn", ("4112",), "cap"),
    ("Quyền chọn chuyển đổi trái phiếu", ("4113",), "cap"),
    ("Vốn khác của chủ sở hữu", ("4118",), "cap"),
    ("Chênh lệch đánh giá lại tài sản", ("412",), "oth"),
    ("Chênh lệch tỷ giá hối đoái", ("413",), "oth"),
    ("LNST chưa phân phối và các quỹ", ("421", "414", "418"), "ret"),
    ("Các khoản mục khác", ("419",), "cap"),
]


def _eq_bal(snap):
    """Số dư (chiều Có dương) của từng cột vốn chủ sở hữu; cột LNST và các quỹ cộng cả lãi lỗ chưa kết chuyển của TK loại 5 đến 9 như B01-DN."""
    out = []
    for _lb, accts, kind in EQ_COLS:
        v = -sum(snap.net.get(a, 0) for a in accts)
        if kind == "ret":
            v += snap.term("U", "profit", {})
        out.append(v)
    return out


def _profit(ctx, f):
    """Lãi (lỗ) trong khoảng của f: số phát sinh Có trừ Nợ của TK loại 5 đến 8, bỏ bút toán kết chuyển sang TK 911."""
    p = 0
    for (a, contra, _c), (d, c) in f.agg.items():
        if ctx.accts[a]["postable"] and a[:1] in "5678" and not contra.startswith("911"):
            p += c - d
    return p


def _eq_moves(ctx, f):
    profit = _profit(ctx, f)
    res = []
    for _lb, accts, kind in EQ_COLS:
        d = {"tang_von": 0, "lai": 0, "tang_khac": 0, "giam_von": 0, "lo": 0, "giam_khac": 0}
        if kind == "cap":
            d["tang_von"] = sum(pc(f, a) for a in accts)
            d["giam_von"] = -sum(pd(f, a) for a in accts)
        elif kind == "oth":
            d["tang_khac"] = sum(pc(f, a) for a in accts)
            d["giam_khac"] = -sum(pd(f, a) for a in accts)
        else:
            skip = N911 + tuple(accts)        # bỏ kết chuyển lãi lỗ và chuyển giữa các quỹ trong cùng cột
            d["tang_khac"] = sum(pc(f, a, skip=skip) for a in accts)
            d["giam_khac"] = -sum(pd(f, a, skip=skip) for a in accts)
            d["lai"], d["lo"] = max(profit, 0), min(profit, 0)
        res.append(d)
    return res


def sec_v27a(ctx):
    groups = [("Các khoản mục thuộc vốn chủ sở hữu", [lb for lb, _a, _k in EQ_COLS]), ("", ["Cộng"])]
    t = Tbl(cols("Khoản mục", groups))

    def cells(vals):
        return list(vals) + [sum(vals)]
    s_pp, s0, s1 = ctx.snap(ctx.open_prev), ctx.snap(ctx.open), ctx.snap(ctx.to)
    spans = ((s_pp, ctx.flows(ctx.prev_start, ctx.prev_end), s0, "trước", "Số dư đầu năm trước"),
             (s0, ctx.flows(ctx.year_start, ctx.to), s1, "nay", "Số dư đầu năm nay"))
    foot_bad = []
    for snap_open, f, snap_close, tag, open_label in spans:
        o = _eq_bal(snap_open)
        mv = _eq_moves(ctx, f)
        t.add(open_label, cells(o), level=0, bold=True, cnt=False, id=f"o_{tag}")
        rows = [("tang_von", f"- Tăng vốn trong năm {tag}"), ("lai", f"- Lãi trong năm {tag}"), ("tang_khac", "- Tăng khác"),
                ("giam_von", f"- Giảm vốn trong năm {tag}"), ("lo", f"- Lỗ trong năm {tag}"), ("giam_khac", "- Giảm khác")]
        for key, lb in rows:
            t.add(lb, cells([m[key] for m in mv]), level=1, cnt=False)
        c = _eq_bal(snap_close)
        for i, (lb, _a, _k) in enumerate(EQ_COLS):
            if o[i] + sum(mv[i][k] for k, _ in rows) != c[i]:
                foot_bad.append(f"{lb} ({tag})")
    t.add("Số dư cuối năm", cells(_eq_bal(s1)), level=0, bold=True, cnt=False, id="close")
    t.done()
    ctx.ck_ok("V.27a", not foot_bad, "Số dư đầu năm cộng biến động bằng số dư cuối năm ở từng cột, cả năm trước và năm nay" +
              ("" if not foot_bad else ": cột lệch " + "; ".join(foot_bad)))

    def want(b):
        return [b["411"], b["412"], b["413"], b["414"], b["416"], b["417"], b["418"] + b["419"] + b["420"], b["415"]]
    for snap, tag, key in ((s1, "cuối năm", "close"), (s0, "đầu năm nay", "o_nay"), (s_pp, "đầu năm trước", "o_trước")):
        got = t.ids[key]["values"]
        b = ctx.b01(ctx.to if key == "close" else (ctx.open if key == "o_nay" else ctx.open_prev))
        bad = [lb for i, (lb, _a, _k) in enumerate(EQ_COLS) if got[i] != want(b)[i]]
        if got[8] != b["400"]:
            bad.append("Cộng")
        ctx.ck_ok("V.27a", not bad, f"Số dư {tag} từng cột và cột Cộng khớp các chỉ tiêu 411 đến 420, chỉ tiêu 400 của B01-DN" +
                  ("" if not bad else ": cột lệch " + "; ".join(bad)))
    b2 = ctx.b02(ctx.year_start, ctx.to)["60"]
    ctx.ck("V.27a", "Lãi (lỗ) năm nay khớp chỉ tiêu 60 của B02-DN tính trên khoảng 01/01 đến cuối kỳ",
           sum(m["lai"] + m["lo"] for m in _eq_moves(ctx, ctx.flows(ctx.year_start, ctx.to))), b2)
    return section("V.27a", "Vốn chủ sở hữu: a) Bảng đối chiếu biến động của vốn chủ sở hữu", t, requires=[
        "Cột Các khoản mục khác (mẫu để mở): hệ thống chỉ đưa cổ phiếu mua lại của chính mình (TK 419) vào cột này; thêm cột nếu doanh nghiệp có khoản mục khác.",
        "Tách tăng, giảm của từng quỹ (quỹ đầu tư phát triển, quỹ khác thuộc vốn chủ sở hữu): các quỹ đang gộp vào cột LNST chưa phân phối và các quỹ đúng như mẫu.",
    ], note="Gộp theo tài khoản. Cột 7 gồm TK 421, 414, 418 và lãi lỗ chưa kết chuyển; cột 8 là TK 419 (số âm). Lãi, lỗ trong năm là chênh lệch Có trừ Nợ của TK loại 5 đến 8 (bỏ bút toán kết chuyển TK 911), "
            "nên đúng cả khi chưa kết chuyển cuối kỳ. Tăng vốn, giảm vốn là phát sinh Có, Nợ của TK 4111, 4112, 4113, 4118, 419; tăng khác, giảm khác là phát sinh Có, Nợ của TK 412, 413, "
            "và của TK 421, 414, 418 đối ứng khác TK 911 và khác chuyển giữa các quỹ (chia cổ tức, lợi nhuận, trích quỹ nằm ở Giảm khác). Giảm trình bày số âm. "
            "Năm nay tính từ 01/01 của năm chứa ngày bắt đầu kỳ báo cáo đến ngày kết thúc kỳ.")


def sec_v27b(ctx):
    t = Tbl(ccols("Khoản mục"))
    t.add("- Vốn góp của công ty mẹ (nếu là công ty con)", cnt=False)
    t.add("- Vốn góp của các đối tượng khác", cnt=False)
    brow(ctx, t, "Cộng", [fm.C("4111")], level=0, bold=True, id="tot")
    ctx.ck_b01("V.27b", "Vốn góp của chủ sở hữu", "411", t.v("tot", 0), t.v("tot", 1))
    return section("V.27b", "Vốn chủ sở hữu: b) Chi tiết vốn góp của chủ sở hữu", t, requires=[
        "Tách vốn góp của công ty mẹ và của các đối tượng khác (hệ thống chưa lưu cơ cấu chủ sở hữu).",
    ], note="Dòng Cộng là số dư Có TK 4111.")


def sec_v27c(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    f0, f1 = ctx.flows(ctx.year_start, ctx.to), ctx.flows(ctx.prev_start, ctx.prev_end)
    s_pp, s0, s1 = ctx.snap(ctx.open_prev), ctx.snap(ctx.open), ctx.snap(ctx.to)
    cap = lambda s: -s.net.get("4111", 0)
    t.add("- Vốn đầu tư của chủ sở hữu", head=True)
    a = [cap(s0), cap(s_pp)]
    inc, dec = [pc(f0, "4111"), pc(f1, "4111")], [pd(f0, "4111"), pd(f1, "4111")]
    z = [cap(s1), cap(s0)]
    t.add("+ Vốn góp đầu năm", a, level=2, cnt=False)
    t.add("+ Vốn góp tăng trong năm", inc, level=2, cnt=False)
    t.add("+ Vốn góp giảm trong năm", dec, level=2, cnt=False)
    t.add("+ Vốn góp cuối năm", z, level=2, cnt=False)
    t.add("- Cổ tức, lợi nhuận đã chia", [pd(f0, "421", ("332",)), pd(f1, "421", ("332",))], cnt=False)
    ctx.ck("V.27c", "Vốn góp đầu năm cộng tăng trừ giảm bằng cuối năm (năm nay)", a[0] + inc[0] - dec[0], z[0])
    ctx.ck("V.27c", "Vốn góp đầu năm cộng tăng trừ giảm bằng cuối năm (năm trước)", a[1] + inc[1] - dec[1], z[1])
    return section("V.27c", "Vốn chủ sở hữu: c) Các giao dịch về vốn với các chủ sở hữu và phân phối cổ tức, chia lợi nhuận", t, requires=[
        "Cổ tức, lợi nhuận đã trả bằng tiền hoặc tài sản: dòng này chỉ lấy số công bố chia (Nợ TK 421 đối ứng TK 332); số thực trả nằm ở chỉ tiêu 36 của B03-DN.",
    ], note="Vốn góp là TK 4111. Cột Năm nay tính từ 01/01 của năm chứa ngày bắt đầu kỳ báo cáo, cột Năm trước là cả năm liền trước.")


def sec_v27d(ctx):
    t = Tbl(ccols("Khoản mục"))
    for lb, lv in (("- Số lượng cổ phiếu đăng ký phát hành", 1), ("- Số lượng cổ phiếu đã bán ra công chúng", 1), ("+ Cổ phiếu phổ thông", 2),
                   ("+ Cổ phiếu ưu đãi (loại được phân loại là vốn chủ sở hữu)", 2), ("- Số lượng cổ phiếu được mua lại (cổ phiếu quỹ, cổ phiếu mua lại của chính mình)", 1),
                   ("+ Cổ phiếu phổ thông", 2), ("+ Cổ phiếu ưu đãi (loại được phân loại là vốn chủ sở hữu)", 2), ("- Số lượng cổ phiếu đang lưu hành", 1),
                   ("+ Cổ phiếu phổ thông", 2), ("+ Cổ phiếu ưu đãi (loại được phân loại là vốn chủ sở hữu)", 2)):
        t.add(lb, level=lv)
    return section("V.27d", "Vốn chủ sở hữu: d) Cổ phiếu; đ) Cổ tức, lợi nhuận; e) Lý do tăng, giảm; g) Thu nhập và chi phí ghi nhận trực tiếp vào vốn chủ sở hữu", t, requires=[
        "V.27d. Số lượng cổ phiếu đăng ký phát hành, đã bán ra công chúng, được mua lại, đang lưu hành (phổ thông, ưu đãi); mệnh giá cổ phiếu đang lưu hành. Hệ thống chưa lưu số cổ phiếu.",
        "V.27đ. Cổ tức, lợi nhuận đã công bố sau ngày kết thúc kỳ kế toán năm (trên cổ phiếu phổ thông, cổ phiếu ưu đãi, bằng cổ phiếu, phần lợi nhuận bổ sung vốn điều lệ); "
        "cổ tức cổ phiếu ưu đãi lũy kế chưa ghi nhận; số tiền thu từ chào bán, phát hành cổ phiếu ra công chúng bị phong tỏa không được sử dụng.",
        "V.27e. Lý do tăng, giảm các khoản mục vốn chủ sở hữu: thặng dư vốn; quyền chọn chuyển đổi trái phiếu; quỹ đầu tư phát triển; cổ phiếu mua lại của chính mình; quỹ khác thuộc vốn chủ sở hữu.",
        "V.27g. Thu nhập và chi phí, lãi hoặc lỗ được ghi nhận trực tiếp vào vốn chủ sở hữu theo các Chuẩn mực kế toán Việt Nam cụ thể.",
    ])


def sec_v28(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST, "Lý do thay đổi giữa số đầu năm và cuối năm (đánh giá lại trong trường hợp nào, tài sản nào được đánh giá lại, theo quyết định nào?...)"]))
    vals = bv(ctx, [fm.NC("412")])
    t.add("Chênh lệch đánh giá lại tài sản (TK 412)", vals + [None], bold=True, id="a")
    ctx.ck_b01("V.28", "Chênh lệch đánh giá lại tài sản", "416", vals[0], vals[1])
    return section("V.28", "Chênh lệch đánh giá lại tài sản", t, requires=[
        "Lý do thay đổi giữa số đầu năm và cuối năm: đánh giá lại trong trường hợp nào, tài sản nào, theo quyết định nào.",
    ], note="Cột Năm nay là số dư Có TK 412 tại ngày kết thúc kỳ, cột Năm trước là số dư tại 31/12 năm trước (ròng, số âm là chênh lệch giảm).")


def sec_v29(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    t.add("- Chênh lệch tỷ giá do chuyển đổi BCTC lập bằng ngoại tệ sang VND")
    t.add("- Chênh lệch tỷ giá phát sinh vì các nguyên nhân khác (nêu rõ nguyên nhân)")
    brow(ctx, t, "Số dư TK 413 - Chênh lệch tỷ giá hối đoái (chưa tách theo nguyên nhân)", [fm.NC("413")], bold=True, id="a")
    ctx.ck_b01("V.29", "Chênh lệch tỷ giá hối đoái", "417", t.v("a", 0), t.v("a", 1))
    return section("V.29", "Chênh lệch tỷ giá", t, requires=[
        "Tách số dư TK 413 theo nguyên nhân: do chuyển đổi báo cáo tài chính lập bằng ngoại tệ sang Đồng Việt Nam, hoặc nguyên nhân khác (nêu rõ).",
    ], note="Số dư ròng bên Có của TK 413 tại ngày kết thúc kỳ (Năm nay) và tại 31/12 năm trước (Năm trước). Chênh lệch tỷ giá phát sinh trong kỳ do thanh toán và đánh giá lại được hệ thống ghi vào TK 515, 635.")


def sec_v30(ctx):
    t = Tbl(ccols("Khoản mục"))
    t.add("a) Tài sản thuê ngoài: Tổng số tiền thuê tối thiểu trong tương lai của hợp đồng thuê hoạt động tài sản không hủy ngang theo các thời hạn", head=True)
    for lb in ("- Từ 1 năm trở xuống", "- Trên 1 năm đến 5 năm", "- Trên 5 năm"):
        t.add(lb, level=2)
    return section("V.30", "Các khoản mục ngoài Báo cáo tình hình tài chính", t, requires=[
        "V.30a. Tổng số tiền thuê tối thiểu trong tương lai của hợp đồng thuê hoạt động không hủy ngang theo thời hạn; số lượng, chủng loại, đặc điểm, thời hạn thuê từng loại tài sản thuê ngoài.",
        "V.30b. Tài sản nhận giữ hộ, nhận ký gửi, nhận gia công, nhận ủy thác xuất nhập khẩu: giá trị và lý do tiền, tương đương tiền lớn không được sử dụng; bản chất, số lượng, chủng loại, quy cách "
        "từng loại hàng hóa nhận giữ hộ, nhận gia công (doanh nghiệp logistics, kho bãi nêu nhóm mặt hàng, quyền, nghĩa vụ, rủi ro); hàng nhận bán hộ, ký gửi, đại lý; tài sản nhận cầm cố, thế chấp; tài sản của đơn vị khác phát hiện thừa khi kiểm kê.",
        "V.30c. Tài sản kết cấu hạ tầng không tính thành phần vốn nhà nước tại doanh nghiệp: nguyên giá, hao mòn lũy kế.",
        "V.30d. Tài sản của doanh nghiệp dùng để cầm cố, thế chấp: từng loại, kỳ hạn, đối tượng nhận.",
        "V.30đ. Ngoại tệ các loại theo nguyên tệ (hệ thống tự lập phần tiền ngoại tệ ở bảng V.30đ); vàng tiền tệ (khối lượng theo đơn vị tính trong nước); kim khí quý, đá quý (giá gốc, số lượng, chủng loại).",
        "V.30e. Nợ khó đòi đã xử lý trong vòng 10 năm kể từ ngày xử lý: giá trị (nguyên tệ và Đồng Việt Nam) theo từng đối tượng, nguyên nhân xóa sổ. Hệ thống chưa có tài khoản ngoài bảng.",
        "V.30g. Lãi trả chậm, trả góp khi mua tài sản: số kỳ, tổng lãi phải trả, đã trả, còn phải trả.",
        "V.30h. Lãi trả chậm, trả góp khi bán tài sản: số kỳ, tổng lãi phải thu, đã thu, còn phải thu.",
        "V.30i. Các thông tin khác về khoản mục ngoài báo cáo tình hình tài chính.",
    ], note="Hệ thống không có tài khoản ngoài bảng (loại 0) nên các nội dung này doanh nghiệp tự lập từ sổ theo dõi riêng.")


def _fx_cash(ctx, d):
    """Số dư ngoại tệ của tiền (TK 111, 112, 113) theo từng loại ngoại tệ tại ngày d: {loại: (nguyên tệ tính theo 1/100, quy đổi đồng)}."""
    q = ("SELECT l.fx_currency AS cur, SUM(CASE WHEN l.debit > 0 THEN l.fx_amount WHEN l.credit > 0 THEN -l.fx_amount ELSE 0 END) AS fx,"
         " SUM(l.debit - l.credit) AS book FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
         " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.fx_currency <> ''"
         " AND (l.account_code LIKE '111%' OR l.account_code LIKE '112%' OR l.account_code LIKE '113%')"
         + (" AND v.branch_code = ?" if ctx.branch else "") + " GROUP BY l.fx_currency HAVING fx <> 0 OR book <> 0 ORDER BY l.fx_currency LIMIT 100")
    args = (ctx.tid, d) + ((ctx.branch,) if ctx.branch else ())
    return {r["cur"]: (r["fx"], r["book"]) for r in ctx.conn.execute(q, args)}


def _cents(n):
    return f"{'-' if n < 0 else ''}{abs(n) // 100}.{abs(n) % 100:02d}"


def sec_v30dd(ctx):
    a, b = _fx_cash(ctx, ctx.to), _fx_cash(ctx, ctx.open)
    t = Tbl(cols("Loại ngoại tệ", [(CUR, ["Nguyên tệ", "Quy đổi (đ)"]), (OPEN, ["Nguyên tệ", "Quy đổi (đ)"])]))
    for cur in sorted(set(a) | set(b)):
        x, y = a.get(cur, (0, 0)), b.get(cur, (0, 0))
        t.add(cur, [_cents(x[0]), x[1], _cents(y[0]), y[1]], cnt=False)
    return section("V.30đ", "Ngoại tệ các loại (tiền mặt, tiền gửi, tiền đang chuyển) theo nguyên tệ", t if t.rows else None, kind="table" if t.rows else "manual",
                   note="Số dư của các dòng bút toán tiền có ghi ngoại tệ (TK 111, 112, 113), không gồm tiền gửi có kỳ hạn; số quy đổi theo giá ghi sổ sau đánh giá lại. " if t.rows
                   else "Tại các ngày này không có số dư tiền ngoại tệ trên sổ.",
                   requires=["Vàng tiền tệ, kim khí quý, đá quý (hệ thống chưa lưu khối lượng, số lượng)."])


def sec_v31(ctx):
    t = Tbl(ccols("Khoản mục (tùy thuộc nội dung khoản mục để thuyết minh cho phù hợp với thực tế của doanh nghiệp)", [THIS, LAST]))
    t.add("Tài sản", head=True)
    for lb in ("- Tiền và tương đương tiền", "- Nợ phải thu", "- Hàng tồn kho", "- TSCĐ", "- BĐSĐT", "- Các tài sản khác"):
        t.add(lb, level=2)
    t.add("Cộng", level=0, bold=True)
    t.add("Nợ phải trả", head=True)
    for lb in ("- Phải trả cho người bán", "- Phải trả nợ vay", "- Chi phí phải trả", "- Các khoản phải trả khác"):
        t.add(lb, level=2)
    t.add("Cộng", level=0, bold=True)
    return section("V.31", "Giá trị tài sản doanh nghiệp nắm giữ của các bên khác nhưng bị giới hạn sử dụng, hoặc nợ phải trả phải thanh toán theo thỏa thuận hợp đồng hoặc quy định pháp luật", t, requires=[
        "Giá trị các tài sản doanh nghiệp đang nắm giữ của các bên khác nhưng bị giới hạn sử dụng do pháp luật hạn chế (ví dụ tài sản theo hợp đồng BCC, tiền bị phong tỏa khi công ty đại chúng chào bán cổ phiếu) "
        "và các khoản nợ phải trả phải thanh toán theo thỏa thuận hợp đồng hoặc pháp luật. Hệ thống chưa đánh dấu các khoản này.",
    ], note="Tiền của chính doanh nghiệp bị hạn chế sử dụng (phân loại RS, RL) trình bày ở mục VIII.1.")


def sec_v32(ctx):
    return section("V.32", "Các thông tin khác doanh nghiệp thấy cần thuyết minh, giải trình thêm để cung cấp thông tin hữu ích cho người sử dụng", requires=[
        "Căn cứ xác định giá trị tài sản phi tiền tệ được tài trợ, biếu tặng.",
        "Các thông tin khác doanh nghiệp thấy cần thuyết minh thêm.",
    ])


# ================================================================ VII: kết quả hoạt động kinh doanh
def fv(ctx, fn):
    """Giá trị [năm nay, năm trước] của một thước đo số phát sinh; fn(Flows, từ ngày, đến ngày)."""
    return [fn(ctx.flows(ctx.frm, ctx.to), ctx.frm, ctx.to), fn(ctx.flows(ctx.pf, ctx.pt), ctx.pf, ctx.pt)]


def netc(f, a, cls=None, contra=()):
    """Phát sinh Có trừ Nợ, bỏ bút toán kết chuyển sang TK 911."""
    return pc(f, a, contra, N911, cls) - pd(f, a, contra, N911, cls)


def netd(f, a, cls=None, contra=()):
    return -netc(f, a, cls, contra)


def _fx_net(ctx, a, b):
    """(lãi chênh lệch tỷ giá trên TK 515, lỗ chênh lệch tỷ giá trên TK 635) do chứng từ đánh giá lại và bút toán tất toán ngoại tệ của hệ thống sinh ra."""
    key = ("fx", a, b)
    if key not in ctx.keep:
        q = ("SELECT substr(l.account_code,1,3) AS a, SUM(l.credit - l.debit) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
             " WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?"
             " AND (l.account_code LIKE '515%' OR l.account_code LIKE '635%')"
             " AND (v.vtype='revaluation' OR l.description LIKE ? OR l.description LIKE ?)"
             + (" AND v.branch_code = ?" if ctx.branch else "") + " GROUP BY substr(l.account_code,1,3)")
        args = (ctx.tid, a, b, "Lãi chênh lệch tỷ giá%", "Lỗ chênh lệch tỷ giá%") + ((ctx.branch,) if ctx.branch else ())
        res = {r["a"]: r["n"] for r in ctx.conn.execute(q, args)}
        ctx.keep[key] = (res.get("515", 0), -res.get("635", 0))
    return ctx.keep[key]


def _kids_rows(ctx, t, root, fn):
    """Dòng chi tiết cho từng tài khoản con của root nếu doanh nghiệp đã mở (fn(Flows, tài khoản) -> số)."""
    for c in ctx.children(root):
        vals = fv(ctx, lambda f, a, b, c=c: fn(f, c))
        if any(vals):
            t.add(f"- {ctx.name(c)} (TK {c})", vals, level=2, cnt=False)


def sec_vii1(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    t.add("a) Doanh thu", head=True)
    for lb, lv in (("- Doanh thu bán sản phẩm, hàng hóa (trừ doanh thu bán, thanh lý bất động sản đầu tư)", 2), ("- Doanh thu cung cấp dịch vụ (trừ dịch vụ xây dựng)", 2),
                   ("- Doanh thu dịch vụ xây dựng", 2), ("+ Doanh thu dịch vụ xây dựng phát sinh trong kỳ", 3),
                   ("+ Tổng doanh thu lũy kế của dịch vụ xây dựng được ghi nhận đến thời điểm kết thúc kỳ kế toán", 3),
                   ("- Doanh thu trợ cấp, trợ giá", 2), ("- Doanh thu khác", 2)):
        t.add(lb, level=lv, cnt=False)
    _kids_rows(ctx, t, "511", lambda f, c: pc(f, c, skip=N911, cls=[""]))
    t.add("Cộng", fv(ctx, lambda f, a, b: pc(f, "511", skip=N911, cls=[""])), level=0, bold=True, id="tot")
    t.add("b) Doanh thu từ các bên liên quan (chi tiết từng đối tượng)", cnt=False)
    ctx.ck_b02("VII.1", "Cộng doanh thu bán hàng và cung cấp dịch vụ", "01", t.v("tot", 0), t.v("tot", 1))
    return section("VII.1", "Tổng doanh thu bán hàng và cung cấp dịch vụ", t, requires=[
        "Tách doanh thu bán sản phẩm, hàng hóa; cung cấp dịch vụ; dịch vụ xây dựng (phát sinh trong kỳ, lũy kế); trợ cấp, trợ giá; khác. TK 511 trong hệ thống chưa chia theo loại; "
        "doanh nghiệp mở tài khoản chi tiết dưới TK 511 thì bảng bung theo từng tài khoản.",
        "Doanh thu từ các bên liên quan (hệ thống không đánh dấu bên liên quan).",
        "Nếu có bán căn hộ du lịch, căn hộ văn phòng kết hợp lưu trú hoặc sản phẩm tương tự: chính sách kế toán, bản chất hợp đồng, cách ghi nhận.",
    ], note="Dòng Cộng là phát sinh Có TK 511 (phân loại mặc định, bỏ kết chuyển TK 911); doanh thu bán, thanh lý bất động sản đầu tư nằm ở mục VII.4.")


def sec_vii2(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    for lb in ("- Khoản chiết khấu thương mại", "- Khoản giảm giá hàng bán", "- Khoản doanh thu hàng bán bị trả lại"):
        t.add(lb, cnt=False)
    _kids_rows(ctx, t, "521", lambda f, c: pd(f, c, skip=("911", "511")))
    t.add("Cộng", fv(ctx, lambda f, a, b: pd(f, "521", skip=("911", "511"))), level=0, bold=True, id="tot")
    ctx.ck_b02("VII.2", "Cộng các khoản giảm trừ doanh thu", "02", t.v("tot", 0), t.v("tot", 1))
    return section("VII.2", "Các khoản giảm trừ doanh thu", t, requires=[
        "Tách chiết khấu thương mại, giảm giá hàng bán, hàng bán bị trả lại (TK 521 chưa chia theo loại; bảng bung theo tài khoản chi tiết nếu doanh nghiệp đã mở).",
    ], note="Dòng Cộng là phát sinh Nợ TK 521 (bỏ kết chuyển sang TK 511, 911).")


def sec_vii3(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    cls = [""]
    for lb in ("- Giá vốn của sản phẩm, hàng hóa đã bán (trừ giá trị còn lại và chi phí bán, thanh lý bất động sản đầu tư)", "- Giá vốn của dịch vụ đã cung cấp (bao gồm cả dịch vụ xây dựng)",
               "- Giá trị hàng tồn kho mất mát trong kỳ", "- Giá trị từng loại hàng tồn kho hao hụt ngoài định mức trong kỳ",
               "- Các khoản chi phí sản xuất vượt mức bình thường được tính trực tiếp vào giá vốn"):
        t.add(lb, cnt=False)
    prov = lambda f, a, b: pd(f, "632", ("2294", "2295"), N911, cls)
    t.add("- Dự phòng giảm giá hàng tồn kho, dự phòng giảm giá tài sản sinh học", fv(ctx, prov), id="prov")
    t.add("- Các khoản ghi giảm giá vốn hàng bán", fv(ctx, lambda f, a, b: -pc(f, "632", (), N911, cls)), id="giam")
    t.add("- Giá vốn chưa phân tách (còn lại trên TK 632: sản phẩm, hàng hóa, dịch vụ, hao hụt, mất mát, chi phí vượt mức)",
          fv(ctx, lambda f, a, b: pd(f, "632", (), N911, cls) - prov(f, a, b)), id="rest")
    t.add("Cộng", [sum_of("prov", "giam", "rest")] * 2, level=0, bold=True, id="tot")
    ctx.ck_b02("VII.3", "Cộng giá vốn hàng bán", "11", t.v("tot", 0), t.v("tot", 1))
    return section("VII.3", "Giá vốn hàng bán", t, requires=[
        "Tách giá vốn sản phẩm, hàng hóa với giá vốn dịch vụ; giá trị hàng tồn kho mất mát, hao hụt ngoài định mức, chi phí sản xuất vượt mức bình thường "
        "(các khoản này đang nằm trong dòng giá vốn chưa phân tách của TK 632).",
    ], note="Dự phòng là phát sinh Nợ TK 632 đối ứng TK 2294, 2295; khoản ghi giảm là phát sinh Có TK 632 (số âm); phần còn lại là giá vốn chưa phân tách. "
            "Giá trị còn lại và chi phí bán, thanh lý bất động sản đầu tư (phân loại TL) nằm ở mục VII.4.")


def sec_vii4(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    tl = ["TL"]
    rev = lambda f, a, b: pc(f, "511", (), N911, tl)
    gt = lambda f, a, b: pd(f, "632", ("217",), N911, tl)
    allc = lambda f, a, b: pd(f, "632", (), N911, tl)
    t.add("- Doanh thu bán, thanh lý BĐSĐT", fv(ctx, rev), id="rev")
    t.add("- Giá trị còn lại của BĐSĐT", fv(ctx, gt), id="gt")
    t.add("- Chi phí nhượng bán, thanh lý BĐSĐT", fv(ctx, lambda f, a, b: allc(f, a, b) - gt(f, a, b)), id="cp")
    t.add("Lãi/lỗ của hoạt động bán, thanh lý BĐSĐT", fv(ctx, lambda f, a, b: rev(f, a, b) - allc(f, a, b)), level=0, bold=True, id="tot")
    ctx.ck_b02("VII.4", "Lãi/lỗ bán, thanh lý bất động sản đầu tư", "21", t.v("tot", 0), t.v("tot", 1))
    return section("VII.4", "Lãi/lỗ của hoạt động bán, thanh lý BĐSĐT", t, requires=[],
                   note="Doanh thu là phát sinh Có TK 511 phân loại TL; giá trị còn lại là phát sinh Nợ TK 632 phân loại TL đối ứng TK 217; chi phí là phần còn lại của TK 632 phân loại TL.")


def sec_vii5(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    cat_i = lambda f, a, b: netc(f, "515", ["I"])
    fx = lambda f, a, b: _fx_net(ctx, a, b)[0]
    for lb in ("- Lãi tiền gửi, tiền cho vay", "- Lãi do bán, thanh lý các khoản đầu tư tài chính", "- Cổ tức, lợi nhuận được chia bằng tiền hoặc tài sản phi tiền tệ"):
        t.add(lb, cnt=False)
    t.add("- Lãi cho vay, tiền gửi có kỳ hạn, trái phiếu, cổ tức, lợi nhuận được chia (phân loại I, chưa tách thành ba dòng trên)", fv(ctx, cat_i), id="i")
    t.add("- Lãi chênh lệch tỷ giá", fv(ctx, fx), id="fx")
    t.add("- Lãi bán hàng trả chậm, trả góp", cnt=False)
    t.add("- Chiết khấu thanh toán được hưởng", cnt=False)
    t.add("- Doanh thu hoạt động tài chính khác (gồm lãi tiền gửi không kỳ hạn)", fv(ctx, lambda f, a, b: netc(f, "515") - cat_i(f, a, b) - fx(f, a, b)), id="oth")
    t.add("Cộng", [sum_of("i", "fx", "oth")] * 2, level=0, bold=True, id="tot")
    ctx.ck_b02("VII.5", "Cộng doanh thu hoạt động tài chính", "22", t.v("tot", 0), t.v("tot", 1))
    return section("VII.5", "Doanh thu hoạt động tài chính", t, requires=[
        "Tách lãi tiền gửi và cho vay, lãi do bán thanh lý đầu tư tài chính, cổ tức được chia, lãi bán hàng trả chậm, chiết khấu thanh toán được hưởng "
        "(TK 515 chỉ phân loại mặc định và loại I; phân loại I gộp lãi cho vay, tiền gửi có kỳ hạn, trái phiếu, cổ tức).",
    ], note="Lãi chênh lệch tỷ giá lấy các dòng TK 515 của chứng từ đánh giá lại ngoại tệ và bút toán tất toán ngoại tệ do hệ thống lập (nhận biết theo loại chứng từ, diễn giải).")


def sec_vii6(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    cat_b = lambda f, a, b: netd(f, "635", ["B"])
    fx = lambda f, a, b: _fx_net(ctx, a, b)[1]
    prov = lambda f, a, b: netd(f, "635", None, ("2291", "2292"))
    t.add("- Chi phí đi vay", fv(ctx, cat_b), id="b")
    t.add("- Lỗ do bán, thanh lý các khoản đầu tư tài chính", cnt=False)
    t.add("- Lỗ chênh lệch tỷ giá", fv(ctx, fx), id="fx")
    t.add("- Lãi mua hàng trả chậm, trả góp", cnt=False)
    t.add("- Chiết khấu thanh toán phải trả", cnt=False)
    t.add("- Dự phòng giảm giá chứng khoán kinh doanh và dự phòng tổn thất đầu tư vào đơn vị khác", fv(ctx, prov), id="prov")
    t.add("- Chi phí phát hành trái phiếu, cổ phiếu không thành công", cnt=False)
    t.add("- Chi phí tài chính khác (đã trừ các khoản ghi giảm chi phí tài chính)", fv(ctx, lambda f, a, b: netd(f, "635") - cat_b(f, a, b) - fx(f, a, b) - prov(f, a, b)), id="oth")
    t.add("- Các khoản ghi giảm chi phí tài chính", cnt=False)
    t.add("Cộng", [sum_of("b", "fx", "prov", "oth")] * 2, level=0, bold=True, id="tot")
    ctx.ck_b02("VII.6", "Cộng chi phí tài chính", "23", t.v("tot", 0), t.v("tot", 1))
    ctx.ck_b02("VII.6", "Chi phí đi vay", "24", t.v("b", 0), t.v("b", 1))
    return section("VII.6", "Chi phí tài chính", t, requires=[
        "Tách lỗ do bán, thanh lý đầu tư tài chính, lãi mua hàng trả chậm, chiết khấu thanh toán phải trả, chi phí phát hành trái phiếu, cổ phiếu không thành công "
        "(TK 635 chỉ phân loại mặc định và loại B chi phí đi vay).",
        "Các khoản ghi giảm chi phí tài chính (đang được trừ vào dòng chi phí tài chính khác).",
    ], note="Chi phí đi vay là TK 635 phân loại B; dự phòng là TK 635 đối ứng TK 2291, 2292; lỗ chênh lệch tỷ giá lấy các dòng TK 635 do hệ thống lập khi đánh giá lại và tất toán ngoại tệ.")


def sec_vii7(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    t.add("- Thanh lý, nhượng bán TSCĐ", fv(ctx, lambda f, a, b: netc(f, "711", ["TL"])), id="tl")
    for lb in ("- Lãi do đánh giá lại tài sản khi đi góp vốn", "- Tiền phạt thu được", "- Thuế được giảm",
               "- Các khoản được hỗ trợ, tài trợ, biếu, tặng được ghi nhận vào thu nhập khác"):
        t.add(lb, cnt=False)
    t.add("- Các khoản khác (gồm các khoản chưa tách ở trên)", fv(ctx, lambda f, a, b: netc(f, "711", [""])), id="oth")
    t.add("Cộng", [sum_of("tl", "oth")] * 2, level=0, bold=True, id="tot")
    ctx.ck_b02("VII.7", "Cộng thu nhập khác", "31", t.v("tot", 0), t.v("tot", 1))
    return section("VII.7", "Thu nhập khác", t, requires=[
        "Tách lãi đánh giá lại tài sản khi góp vốn, tiền phạt thu được, thuế được giảm, khoản được hỗ trợ, tài trợ, biếu, tặng (TK 711 chỉ phân loại mặc định và loại TL thanh lý TSCĐ).",
    ])


def sec_vii8(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    t.add("- Giá trị còn lại TSCĐ và chi phí thanh lý, nhượng bán TSCĐ", fv(ctx, lambda f, a, b: netd(f, "811", ["TL"])), id="tl")
    t.add("- Lỗ do đánh giá lại tài sản khi đi góp vốn", cnt=False)
    t.add("- Các khoản bị phạt", cnt=False)
    t.add("- Các khoản chi phí khác (gồm các khoản chưa tách ở trên)", fv(ctx, lambda f, a, b: netd(f, "811", [""])), id="oth")
    t.add("Cộng", [sum_of("tl", "oth")] * 2, level=0, bold=True, id="tot")
    ctx.ck_b02("VII.8", "Cộng chi phí khác", "32", t.v("tot", 0), t.v("tot", 1))
    return section("VII.8", "Chi phí khác", t, requires=[
        "Tách lỗ đánh giá lại tài sản khi góp vốn, các khoản bị phạt (TK 811 chỉ phân loại mặc định và loại TL thanh lý TSCĐ).",
    ])


def sec_vii9(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    f0, f1 = ctx.flows(ctx.frm, ctx.to), ctx.flows(ctx.pf, ctx.pt)

    def gross(root, key, label_total, label_detail, label_other):
        kids = ctx.children(root) or [root]
        per = [{c: pd(f, c, skip=N911) for c in kids} for f in (f0, f1)]
        tot = [pd(f, root, skip=N911) for f in (f0, f1)]
        chosen = [c for c in kids if any(tot[i] > 0 and per[i][c] * 10 >= tot[i] for i in (0, 1))]
        t.add(label_total, tot, bold=True, id=key)
        t.add(label_detail, head=True, level=2)
        for c in chosen:
            t.add(f"{ctx.name(c)} (TK {c})", [per[0][c], per[1][c]], level=3, cnt=False)
        t.add(label_other, [tot[i] - sum(per[i][c] for c in chosen) for i in (0, 1)], level=2, cnt=False)
        return tot
    qd = gross("642", "qd", "a) Các khoản chi phí quản lý doanh nghiệp phát sinh trong kỳ", "- Chi tiết các khoản mục chiếm từ 10 % trở lên trên tổng chi phí QLDN",
               "- Các khoản chi phí QLDN khác")
    bh = gross("641", "bh", "b) Các khoản chi phí bán hàng phát sinh trong kỳ", "- Chi tiết các khoản mục chiếm từ 10 % trở lên trên tổng chi phí bán hàng",
               "- Các khoản chi phí bán hàng khác")
    both = ("641", "642")
    gi = fv(ctx, lambda f, a, b: pc(f, both, (), N911))
    bao = fv(ctx, lambda f, a, b: pc(f, both, ("3521", "3522"), N911))
    cc = fv(ctx, lambda f, a, b: pc(f, both, ("3523", "3525"), N911))
    t.add("c) Các khoản ghi giảm chi phí bán hàng và chi phí quản lý doanh nghiệp", gi, bold=True, id="gi")
    t.add("- Hoàn nhập dự phòng bảo hành sản phẩm, hàng hóa, công trình xây dựng", bao, level=2, cnt=False)
    t.add("- Hoàn nhập dự phòng tái cơ cấu, dự phòng khác", cc, level=2, cnt=False)
    t.add("- Các khoản ghi giảm khác", [gi[i] - bao[i] - cc[i] for i in (0, 1)], level=2, cnt=False)
    ctx.ck_b02("VII.9", "Chi phí QLDN và chi phí bán hàng phát sinh trừ các khoản ghi giảm", ["25", "26"],
               qd[0] + bh[0] - gi[0], qd[1] + bh[1] - gi[1])
    return section("VII.9", "Chi phí bán hàng và chi phí quản lý doanh nghiệp", t, requires=[],
                   note="Chi phí phát sinh là phát sinh Nợ các tài khoản con của TK 642, 641 (bỏ kết chuyển TK 911); khoản ghi giảm là phát sinh Có (hoàn nhập dự phòng đối ứng TK 352...). "
                        "Chỉ liệt kê tài khoản con chiếm từ 10 % trở lên tổng chi phí cùng nhóm.")


ELEM_MAP = (("621", "vl"), ("622", "nc"), ("6231", "nc"), ("6232", "vl"), ("6233", "vl"), ("6234", "kh"), ("6237", "dv"), ("6238", "khac"),
            ("6271", "nc"), ("6272", "vl"), ("6273", "vl"), ("6274", "kh"), ("6275", "khac"), ("6277", "dv"), ("6278", "khac"),
            ("6411", "nc"), ("6412", "vl"), ("6413", "vl"), ("6414", "kh"), ("6415", "khac"), ("6417", "dv"), ("6418", "khac"),
            ("6421", "nc"), ("6422", "vl"), ("6423", "vl"), ("6424", "kh"), ("6425", "khac"), ("6426", "khac"), ("6427", "dv"), ("6428", "khac"))


def _elem(code):
    best = None
    for p, k in ELEM_MAP:
        if code.startswith(p) and (best is None or len(p) > len(best[0])):
            best = (p, k)
    return best[1] if best else "khac"


def sec_vii10(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    codes = [c for c, a in sorted(ctx.accts.items()) if a["postable"] and c.startswith(("621", "622", "623", "627", "641", "642"))]

    def elem(f, a, b, key):
        return sum(pd(f, c, (), N911) - pc(f, c, (), ("911", "154", "631", "632")) for c in codes if _elem(c) == key)
    for lb, key in (("- Chi phí nguyên liệu, vật liệu", "vl"), ("- Chi phí nhân công", "nc"), ("- Chi phí khấu hao tài sản cố định", "kh"),
                    ("- Chi phí dịch vụ mua ngoài", "dv"), ("- Chi phí khác bằng tiền", "khac")):
        t.add(lb, fv(ctx, lambda f, a, b, key=key: elem(f, a, b, key)))
    t.add("Cộng", [SUM, SUM], level=0, bold=True, id="tot")
    b0, b1 = ctx.b02(ctx.frm, ctx.to), ctx.b02(ctx.pf, ctx.pt)
    want = b0["11"] + b0["25"] + b0["26"]
    if t.v("tot", 0) != want:
        ctx.warnings.append(f"VII.10: tổng chi phí sản xuất, kinh doanh theo yếu tố ({_vnd(t.v('tot', 0))} đ) khác tổng giá vốn hàng bán, chi phí bán hàng, chi phí quản lý doanh nghiệp "
                            f"của B02-DN ({_vnd(want)} đ), chênh lệch {_vnd(t.v('tot', 0) - want)} đ. Thường do thay đổi hàng tồn kho, chi phí sản xuất dở dang, giá vốn hàng mua để bán lại "
                            "hoặc chi phí chưa qua các TK 621 đến 642; mẫu yêu cầu tổng này bằng tổng chi phí ghi vào báo cáo kết quả hoạt động kinh doanh, doanh nghiệp cần giải trình hoặc điều chỉnh.")
    return section("VII.10", "Chi phí sản xuất, kinh doanh theo yếu tố", t, requires=[
        "Đối chiếu, giải trình chênh lệch giữa tổng chi phí theo yếu tố và tổng chi phí ghi vào báo cáo kết quả hoạt động kinh doanh (hàng tồn kho, dở dang, giá vốn hàng mua bán lại).",
        "Doanh nghiệp được chọn căn cứ khác nhưng phải thuyết minh đầy đủ chi phí theo yếu tố.",
    ], note="Số liệu từ phát sinh Nợ các tài khoản chi phí TK 621, 622, 623, 627, 641, 642 (bỏ kết chuyển sang TK 154, 631, 632, 911), xếp theo tài khoản con: "
            "nhân công (622, 6231, 6271, 6411, 6421), nguyên liệu, vật liệu và dụng cụ (621, 6232, 6233, 6272, 6273, 6412, 6413, 6422, 6423), khấu hao (6234, 6274, 6414, 6424), "
            "dịch vụ mua ngoài (6237, 6277, 6417, 6427), còn lại gồm thuế phí, dự phòng và chi phí bằng tiền khác. Giá vốn hàng hóa mua vào để bán không đi qua các tài khoản này nên không có trong bảng.")


def _vnd(n):
    return statements._vnd(n)


def sec_vii11(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    b0, b1 = ctx.b02(ctx.frm, ctx.to), ctx.b02(ctx.pf, ctx.pt)
    t.add("- Lợi nhuận kế toán trước thuế", [b0["50"], b1["50"]], id="lnkt")
    t.add("- Thuế tính theo thuế suất thuế TNDN hiện hành", cnt=False)
    t.add("Điều chỉnh (tùy theo đặc điểm của doanh nghiệp để thuyết minh các mục điều chỉnh cho phù hợp):", head=True)
    for lb in ("- Thu nhập không chịu thuế", "- Chi phí không được khấu trừ", "- Dự phòng thiếu/(thừa) của các năm trước"):
        t.add(lb, level=2, cnt=False)
    t.add("Chi phí thuế TNDN", head=True, level=0)
    t.add("Chi phí thuế TNDN hiện hành", [b0["51"], b1["51"]], level=2, id="hh")
    t.add("Chi phí thuế TNDN hoãn lại (**)", [b0["52"], b1["52"]], level=2, id="hl")
    t.add("Chi phí thuế TNDN (*)", [sum_of("hh", "hl")] * 2, level=0, bold=True, id="tot")
    t.add("(**) Chi phí thuế thu nhập doanh nghiệp hoãn lại", head=True)
    for lb in ("- Chi phí thuế thu nhập doanh nghiệp hoãn lại phát sinh từ các khoản chênh lệch tạm thời phải chịu thuế",
               "- Chi phí thuế thu nhập doanh nghiệp hoãn lại phát sinh từ việc hoàn nhập tài sản thuế thu nhập hoãn lại",
               "- Thu nhập thuế thu nhập doanh nghiệp hoãn lại phát sinh từ các khoản chênh lệch tạm thời được khấu trừ",
               "- Thu nhập thuế thu nhập doanh nghiệp hoãn lại phát sinh từ các khoản lỗ tính thuế và ưu đãi thuế chưa sử dụng",
               "- Thu nhập thuế thu nhập doanh nghiệp hoãn lại phát sinh từ việc hoàn nhập thuế thu nhập hoãn lại phải trả"):
        t.add(lb, level=2, cnt=False)
    t.add("- Tổng chi phí thuế thu nhập doanh nghiệp hoãn lại", [b0["52"], b1["52"]], id="tong_hl")
    ctx.ck_b02("VII.11", "Lợi nhuận kế toán trước thuế", "50", t.v("lnkt", 0), t.v("lnkt", 1))
    ctx.ck_b02("VII.11", "Chi phí thuế TNDN (hiện hành cộng hoãn lại)", ["51", "52"], t.v("tot", 0), t.v("tot", 1))
    return section("VII.11", "Chi phí thuế thu nhập doanh nghiệp", t, requires=[
        "Thuế tính theo thuế suất thuế TNDN hiện hành (hệ thống không lưu thuế suất) và các khoản điều chỉnh: thu nhập không chịu thuế, chi phí không được khấu trừ, dự phòng thiếu hoặc thừa của các năm trước.",
        "Phân tích chi phí thuế TNDN hoãn lại theo chênh lệch tạm thời, hoàn nhập tài sản thuế hoãn lại, lỗ tính thuế và ưu đãi thuế chưa sử dụng (TK 8212 chỉ có tổng).",
        "Chi phí thuế TNDN năm tài chính ước tính dựa trên thu nhập chịu thuế và có thể điều chỉnh theo kiểm tra của cơ quan thuế.",
    ], note="Lợi nhuận kế toán trước thuế và chi phí thuế hiện hành, hoãn lại lấy theo chỉ tiêu 50, 51, 52 của B02-DN (chi phí thuế hiện hành gồm cả thuế bổ sung theo thuế tối thiểu toàn cầu nếu ghi TK 82112).")


# ================================================================ VIII: báo cáo lưu chuyển tiền tệ
def sec_viii1(ctx):
    t = Tbl(ccols("Khoản mục"))
    accts = (*CASH_CONTRA, "1281", "1288")
    brow(ctx, t, "- Tiền và tương đương tiền bị hạn chế sử dụng, ngắn hạn (phân loại RS)", [fm.D(*accts, cls=["RS"])], id="rs")
    brow(ctx, t, "- Tiền và tương đương tiền bị hạn chế sử dụng, dài hạn (phân loại RL)", [fm.D(*accts, cls=["RL"])], id="rl")
    brow(ctx, t, "Cộng", [SUM], level=0, bold=True, id="tot")
    return section("VIII.1", "Các khoản tiền do doanh nghiệp nắm giữ nhưng không được sử dụng", t, requires=[
        "Lý do và giá trị từng khoản tiền, tương đương tiền lớn bị hạn chế sử dụng do pháp luật hoặc ràng buộc khác (hệ thống chỉ lưu phân loại bị hạn chế, không lưu lý do).",
    ], note="Số dư các TK 111, 112, 113, 1281, 1288 gắn phân loại bị hạn chế sử dụng (RS ngắn hạn, RL dài hạn); đã nằm ngoài tiền và tương đương tiền của B01-DN (chỉ tiêu 165, 274).")


def sec_viii2(ctx):
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    assets = ("211", "212", "213", "215", "217", "241")
    t.add("- Mua tài sản bằng cách nhận các khoản nợ liên quan trực tiếp hoặc thông qua nghiệp vụ cho thuê tài chính",
          fv(ctx, lambda f, a, b: pd(f, assets, ("341", "343"))))
    t.add("- Mua doanh nghiệp thông qua phát hành cổ phiếu")
    t.add("- Chuyển nợ thành vốn chủ sở hữu", fv(ctx, lambda f, a, b: pc(f, ("4111", "4112", "4113", "4118"), ("331", "332", "334", "336", "338", "341", "343"))))
    t.add("- Các giao dịch phi tiền tệ khác")
    return section("VIII.2", "Các giao dịch không bằng tiền ảnh hưởng đến Báo cáo lưu chuyển tiền tệ trong tương lai", t, requires=[
        "Mua doanh nghiệp thông qua phát hành cổ phiếu và các giao dịch phi tiền tệ khác (hệ thống không nhận diện).",
        "Rà soát dòng đã lập: chỉ gồm bút toán ghi tăng tài sản đối ứng vay, trái phiếu, nợ thuê tài chính (TK 341, 343) và bút toán ghi tăng vốn góp đối ứng nợ phải trả, cổ tức phải trả.",
    ], note="Mua tài sản bằng nợ: phát sinh Nợ TK 211, 212, 213, 215, 217, 241 đối ứng TK 341, 343. Chuyển nợ thành vốn: phát sinh Có TK 4111, 4112, 4113, 4118 đối ứng các khoản phải trả, vay, trái phiếu, cổ tức.")


DEBT_GROUPS = (("3411", "khe_uoc"), ("3431", "tp_thuong"), ("3432", "tp_cd"), ("41112", "cp_ud"))


def _debt_flows(ctx, a, b):
    """Dòng tiền vay thực thu (chỉ tiêu 33) và thực trả gốc (chỉ tiêu 34) của B03-DN, tách theo nhóm tài khoản đối ứng; cùng cách phân loại với app/cashflow.py."""
    q = ("SELECT v.id AS vid, v.vtype AS vt, l.account_code AS a, l.fs_class AS c, l.debit AS d, l.credit AS cr FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
         " WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?" + (" AND v.branch_code = ?" if ctx.branch else "") + " ORDER BY v.id, l.seq")
    res = {"33": {}, "34": {}}
    for _vid, grp in itertools.groupby(ctx.conn.execute(q, (ctx.tid, a, b) + ((ctx.branch,) if ctx.branch else ())), key=lambda r: r["vid"]):
        lines = list(grp)
        if lines[0]["vt"] in cashflow.EXCLUDED_VTYPES:
            continue
        if sum(r["d"] - r["cr"] for r in lines if cashflow.is_cash_line(r["a"], r["c"])) == 0:
            continue
        for r in lines:
            if cashflow.is_cash_line(r["a"], r["c"]):
                continue
            contrib = r["cr"] - r["d"]
            if contrib == 0:
                continue
            code = cashflow.bucket(r["a"], r["c"], contrib > 0)
            if code in res:
                grp = next((g for p, g in DEBT_GROUPS if r["a"].startswith(p)), "khac")
                res[code][grp] = res[code].get(grp, 0) + contrib
    return res


def _sec_debt(ctx, no, title, code, sign, items, note, requires):
    cur, prev = _debt_flows(ctx, ctx.frm, ctx.to)[code], _debt_flows(ctx, ctx.pf, ctx.pt)[code]
    t = Tbl(ccols("Khoản mục", [THIS, LAST]))
    for lb, grp in items:
        t.add(lb, None if grp is None else [sign * cur.get(grp, 0), sign * prev.get(grp, 0)])
    t.add("Cộng", [SUM, SUM], level=0, bold=True, id="tot")
    ctx.ck_b03(no, "Cộng", code, sign * t.v("tot", 0), sign * t.v("tot", 1), 1)
    return section(no, title, t, requires=requires, note=note)


def sec_viii3(ctx):
    return _sec_debt(ctx, "VIII.3", "Số tiền đi vay thực thu trong kỳ", "33", 1, [
        ("- Tiền thu từ đi vay theo khế ước thông thường", "khe_uoc"), ("- Tiền thu từ phát hành trái phiếu thường", "tp_thuong"),
        ("- Tiền thu từ phát hành trái phiếu chuyển đổi", "tp_cd"), ("- Tiền thu từ phát hành cổ phiếu ưu đãi phân loại là nợ phải trả", "cp_ud"),
        ("- Tiền thu từ giao dịch mua bán lại trái phiếu Chính phủ và REPO chứng khoán", None), ("- Tiền thu từ đi vay dưới hình thức khác", "khac")],
        "Phân tích dòng tiền chỉ tiêu 33 của B03-DN theo tài khoản đối ứng (TK 3411, 3431, 3432, 41112; còn lại gồm nợ thuê tài chính và khoản vay khác).",
        ["Tiền thu từ giao dịch mua bán lại trái phiếu Chính phủ và REPO chứng khoán: B03-DN của hệ thống xếp TK 171 vào chỉ tiêu 23, 24 nên dòng này để trống."])


def sec_viii4(ctx):
    return _sec_debt(ctx, "VIII.4", "Số tiền đã thực trả gốc vay trong kỳ", "34", -1, [
        ("- Tiền trả nợ gốc vay theo khế ước thông thường", "khe_uoc"), ("- Tiền trả nợ gốc trái phiếu thường", "tp_thuong"),
        ("- Tiền trả nợ gốc trái phiếu chuyển đổi", "tp_cd"), ("- Tiền trả nợ gốc cổ phiếu ưu đãi phân loại là nợ phải trả", "cp_ud"),
        ("- Tiền chi trả cho giao dịch mua bán lại trái phiếu Chính phủ và REPO chứng khoán", None), ("- Tiền trả nợ vay dưới hình thức khác", "khac")],
        "Phân tích dòng tiền chỉ tiêu 34 của B03-DN theo tài khoản đối ứng; số trình bày dương. Tiền trả nợ gốc thuê tài chính (chỉ tiêu 35) không gồm trong bảng này.",
        ["Tiền chi trả cho giao dịch mua bán lại trái phiếu Chính phủ và REPO chứng khoán: để trống như mục VIII.3."])


def sec_viii5(ctx):
    return section("VIII.5", "Mua và thanh lý công ty con trong kỳ báo cáo", requires=[
        "Tổng giá trị mua hoặc thanh lý công ty con trong kỳ.",
        "Phần giá trị mua hoặc thanh lý được thanh toán bằng tiền và các khoản tương đương tiền.",
        "Số tiền và các khoản tương đương tiền thực có trong công ty con hoặc đơn vị kinh doanh khác được mua hoặc thanh lý.",
        "Phần giá trị tài sản (tổng hợp theo từng loại) không phải tiền và tương đương tiền và nợ phải trả trong công ty con được mua hoặc thanh lý trong kỳ.",
    ], note="Hệ thống chưa lập báo cáo hợp nhất và chưa ghi nhận việc mua, thanh lý công ty con; nội dung này doanh nghiệp tự lập từ hồ sơ giao dịch.")


# ================================================================ IX, X
def sec_ix_x(ctx):
    items = [
        ("IX.1", "Những khoản nợ tiềm tàng, khoản cam kết và những thông tin tài chính khác",
         ["Nợ tiềm tàng, các khoản cam kết (mua, bán tài sản, bảo lãnh, cam kết vay...) và thông tin tài chính khác. Hệ thống chưa lưu."]),
        ("IX.2", "Những sự kiện phát sinh sau ngày kết thúc kỳ kế toán năm", ["Các sự kiện phát sinh sau ngày kết thúc kỳ kế toán năm."]),
        ("IX.3", "Thông tin về các bên liên quan (ngoài các thông tin đã được thuyết minh ở các phần trên)",
         ["Danh sách bên liên quan, mối quan hệ, giao dịch và số dư trong kỳ. Hệ thống không đánh dấu đối tượng là bên liên quan nên các bảng ở mục V, VII đều chưa tách số liệu bên liên quan."]),
        ("IX.4", "Trình bày tài sản, doanh thu, kết quả kinh doanh theo bộ phận (theo lĩnh vực kinh doanh hoặc khu vực địa lý) theo Chuẩn mực kế toán Việt Nam số 28 - Báo cáo bộ phận",
         ["Tài sản, doanh thu, kết quả kinh doanh theo bộ phận. Hệ thống chưa lưu bộ phận (có thể dùng chi nhánh hoặc đối tượng tập hợp chi phí làm căn cứ nếu phù hợp với cách xác định bộ phận của doanh nghiệp)."]),
        ("IX.5", "Thông tin so sánh (những thay đổi về thông tin trong báo cáo tài chính của các niên độ kế toán trước)",
         ["Thay đổi thông tin so với báo cáo năm trước; nếu áp dụng hồi tố thay đổi chính sách kế toán hoặc điều chỉnh sai sót trọng yếu thì điều chỉnh số liệu cột Đầu năm, Năm trước và giải trình."]),
        ("IX.6", "Thông tin về việc đáp ứng giả định hoạt động liên tục (khi có sự kiện hoặc điều kiện gây nghi ngờ đáng kể)",
         ["Mô tả các sự kiện, điều kiện chính gây nghi ngờ đáng kể về khả năng hoạt động liên tục và kế hoạch của Ban Giám đốc.",
          "Nêu các yếu tố không chắc chắn Ban Giám đốc biết được liên quan đến các sự kiện, điều kiện đó.",
          "Kết luận của Ban Giám đốc về việc có hay không có yếu tố không chắc chắn trọng yếu, khả năng thu hồi tài sản và thanh toán nợ phải trả trong kinh doanh thông thường."]),
        ("IX.7", "Thuyết minh về các giả định và ước tính quan trọng",
         ["Bản chất của giả định hoặc sự không chắc chắn của ước tính; lý do và số tiền có thể bị ảnh hưởng; đánh giá khả năng xảy ra các trường hợp khác nhau; biện pháp dự kiến để hạn chế ảnh hưởng trong năm tài chính tiếp theo."]),
        ("IX.8", "Các biện pháp, giải pháp khác", ["Các biện pháp, giải pháp khác (nếu có)."]),
        ("X", "Những nội dung sửa đổi, bổ sung biểu mẫu, tên và nội dung các chỉ tiêu của Báo cáo tài chính so với biểu mẫu do Bộ Tài chính quy định (nếu có)",
         ["Tên các chỉ tiêu có sửa đổi, bổ sung, thay đổi; nội dung các chỉ tiêu đó; lý do thay đổi (để trống nếu không có)."]),
    ]
    return [section(no, title, requires=req) for no, title, req in items]


SECTIONS_V = (sec_v1, sec_v2a, sec_v2b, sec_v2c, sec_v3, sec_v4, sec_v5, sec_v6, sec_v7, sec_v8a, sec_v8b, sec_v9, sec_v10, sec_v11, sec_v12a, sec_v12b,
              sec_v13, sec_v14, sec_v15, sec_v16, sec_v16d, sec_v16e, sec_v17, sec_v18, sec_v19, sec_v20, sec_v21, sec_v22, sec_v23a, sec_v23b, sec_v24,
              sec_v25, sec_v26, sec_v27a, sec_v27b, sec_v27c, sec_v27d, sec_v28, sec_v29, sec_v30, sec_v30dd, sec_v31, sec_v32)
SECTIONS_VII = (sec_vii1, sec_vii2, sec_vii3, sec_vii4, sec_vii5, sec_vii6, sec_vii7, sec_vii8, sec_vii9, sec_vii10, sec_vii11)
SECTIONS_VIII = (sec_viii1, sec_viii2, sec_viii3, sec_viii4, sec_viii5)

BASIS = ("Bản thuyết minh báo cáo tài chính (Mẫu B09-DN) bản nháp theo Phụ lục IV Thông tư 99/2025/TT-BTC, tên cột, tên dòng theo mẫu trên Công báo số 1577 + 1578 "
         "(ngày 16/11/2025), hướng dẫn lập ở Công báo số 1581 + 1582. Số liệu lập từ sổ cái (chứng từ đã ghi sổ) theo cùng cách tính của B01-DN, B02-DN, B03-DN; "
         "ô để trống và mục tường thuật là nội dung hệ thống chưa lưu, doanh nghiệp tự bổ sung. Mẫu gốc đi từ mục V sang mục VII (không có mục VI). "
         "Đây là bản nháp phục vụ quản trị nội bộ, chưa kiểm toán, chưa thay thế bản thuyết minh nộp cơ quan nhà nước; người ký chịu trách nhiệm về nội dung.")


def build(conn, tid, frm, to, branch=None):
    ctx = Ctx(conn, tid, frm, to, branch)
    secs = list(sec_intro(ctx))
    for fn in SECTIONS_V + SECTIONS_VII + SECTIONS_VIII:
        secs.append(fn(ctx))
    secs += sec_ix_x(ctx)
    f, t_ = datetime.date.fromisoformat(frm), datetime.date.fromisoformat(to)
    warnings = ["Đây là bản nháp: chỉ gồm chứng từ đã ghi sổ; các bảng có ô trống là nội dung hệ thống chưa lưu và phải được doanh nghiệp bổ sung trước khi ký, nộp."]
    if not (f == datetime.date(f.year, 1, 1) and t_ == datetime.date(f.year, 12, 31)):
        warnings.append("Kỳ báo cáo không phải cả năm dương lịch: bản thuyết minh năm lập cho cả năm tài chính; số liệu kỳ khác chỉ để tham khảo.")
    if t_.year != f.year:
        warnings.append(f"Kỳ báo cáo vắt qua hai năm dương lịch: cột Đầu năm lấy tại 31/12/{f.year - 1} (cuối năm trước ngày bắt đầu), nên có thể không khớp cột Số đầu năm của B01-DN tại ngày kết thúc kỳ.")
    elif f != datetime.date(f.year, 1, 1):
        warnings.append(f"Ngày bắt đầu kỳ không phải 01/01: các bảng biến động (tăng, giảm) tính từ 01/01/{f.year} để đầu năm cộng biến động bằng cuối kỳ; mục VII tính đúng khoảng đã chọn.")
    bq, bargs = (" AND branch_code = ?", (branch,)) if branch else ("", ())
    op = conn.execute("SELECT COUNT(*) AS n, MIN(date) AS d FROM vouchers WHERE tenant_id=? AND vtype='opening' AND status='posted' AND date > ? AND date <= ?" + bq,
                      (tid, ctx.open, to) + bargs).fetchone()
    if op["n"]:
        warnings.append(f"Có {op['n']} chứng từ số dư đầu kỳ ghi sổ trong kỳ báo cáo (sớm nhất ngày {_dmy(op['d'])}): số liệu này nằm ở cột Tăng của các bảng biến động chứ không phải cột Đầu năm; "
                        f"nên lập số dư đầu kỳ vào ngày 31/12/{f.year - 1}.")
    dr = conn.execute("SELECT COUNT(*) AS n FROM vouchers WHERE tenant_id=? AND status='draft' AND date >= ? AND date <= ?" + bq, (tid, frm, to) + bargs).fetchone()["n"]
    if dr:
        warnings.append(f"Có {dr} chứng từ chưa ghi sổ trong kỳ báo cáo, không được tính vào số liệu.")
    bad = [c for c in ctx.checks if not c["ok"]]
    if bad:
        warnings.append(f"Có {len(bad)} phép đối chiếu chéo với B01-DN, B02-DN, B03-DN không đạt (xem danh sách đối chiếu); cần rà số dư chưa ánh xạ, phân loại kỳ hạn hoặc bút toán đối ứng trước khi dùng bảng tương ứng.")
    warnings += ctx.warnings
    todo = [{"no": s["no"], "task": r} for s in secs if s["kind"] == "manual" for r in s["requires"]]
    ent = conn.execute("SELECT name, tax_code, address FROM tenants WHERE id=?", (tid,)).fetchone()
    return {"form": "B09-DN", "title": "BẢN THUYẾT MINH BÁO CÁO TÀI CHÍNH (bản nháp)", "from": frm, "to": to, "open_date": ctx.open,
            "branch": branch or "", "entity": {"name": ent["name"], "tax_code": ent["tax_code"], "address": ent["address"]},
            "sections": secs, "todo": todo, "checks": ctx.checks, "warnings": warnings, "basis": BASIS}
