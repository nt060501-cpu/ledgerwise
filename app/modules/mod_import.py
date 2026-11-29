"""Nhập dữ liệu từ CSV: khách hàng, nhà cung cấp (bảng partners), hàng hóa (bảng items), số dư đầu kỳ (chứng từ 'opening').

Trình duyệt đọc tệp CSV (import.js, FileReader + bộ đọc CSV riêng, có giới hạn) rồi gửi JSON đã chuẩn hóa. Máy chủ KHÔNG tin bước
chuẩn hóa đó: kiểm tra lại toàn bộ từng dòng.
  - mode "preview": chỉ kiểm tra và báo kết quả, không ghi gì (kể cả nhật ký);
  - mode "commit": kiểm tra rồi ghi trong MỘT giao dịch; còn bất kỳ lỗi nào thì không ghi gì.
Kết quả kiểm tra luôn trả HTTP 200 kèm danh sách lỗi theo từng dòng (errors[].row là số dòng trong tệp, dòng tiêu đề là dòng 1).
Chỉ lỗi yêu cầu sai cấu trúc (chế độ, quá nhiều dòng, không phải danh sách) mới trả 4xx.
Trùng mã (khách hàng, nhà cung cấp, hàng hóa): bắt buộc chọn on_duplicate = "skip" (bỏ qua) hoặc "update" (cập nhật). Khi cập nhật,
ô trống trong tệp KHÔNG xóa dữ liệu hiện có.
"""
import re

from .. import audit as aud, db, ledger
from ..util import ApiError, need_date, today
from ..web import QUOTAS, csv_response, need_body, quota, route
from .mod_einvoice import check_tax_code, clean_text

MAX_ROWS = 2000
MAX_CLIENT_FILE_BYTES = 1_000_000
CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")
DIGITS_RE = re.compile(r"[0-9]{1,15}")
MAX_MONEY = 10 ** 13
ERROR_CAP, WARN_CAP, PREVIEW_CAP = 200, 100, 50
PARTNER_KINDS = {"customers": "customer", "suppliers": "supplier"}
KINDS = ("customers", "suppliers", "items", "opening")

TEMPLATES = {
    "customers": (["Mã", "Tên", "Mã số thuế", "Địa chỉ", "Điện thoại", "Đang dùng"],
                  [["KH0001", "Công ty TNHH Ví dụ", "0123456787", "Số 1 phố Ví Dụ, Hà Nội", "0240000000", "1"]], "Mau_Nhap_Khach_Hang"),
    "suppliers": (["Mã", "Tên", "Mã số thuế", "Địa chỉ", "Điện thoại", "Đang dùng"],
                  [["NCC0001", "Công ty Cổ phần Ví dụ", "0123456787", "Số 2 phố Ví Dụ, TP.HCM", "0280000000", "1"]], "Mau_Nhap_Nha_Cung_Cap"),
    "items": (["Mã hàng", "Tên hàng", "Đơn vị tính", "TK kho", "Đang dùng"],
              [["HH0001", "Hàng hóa ví dụ", "Cái", "156", "1"]], "Mau_Nhap_Hang_Hoa"),
    "opening": (["Tài khoản", "Dư Nợ", "Dư Có", "Mã đối tượng", "Mã hàng", "Số lượng"],
                [["111", "50000000", "", "", "", ""], ["4118", "", "50000000", "", "", ""]], "Mau_Nhap_So_Du_Dau_Ky"),
}


@route("GET", "/api/import/limits")
def h_limits(ctx, m, q, b):
    return {"max_rows": MAX_ROWS, "max_file_bytes": MAX_CLIENT_FILE_BYTES, "opening_max_rows": ledger.MAX_ROWS}


@route("GET", "/api/import/template/(customers|suppliers|items|opening)")
def h_template(ctx, m, q, b):
    header, rows, name = TEMPLATES[m.group(1)]
    return csv_response(header, rows, f"{today().replace('-', '.')}-{name}.csv")


@route("GET", "/api/import/export/(customers|suppliers|items)")
def h_export(ctx, m, q, b):
    """Xuất dữ liệu hiện có theo đúng cột của bản mẫu (nhập lại được). csv_response vô hiệu giá trị bắt đầu bằng = + - @."""
    kind, c, tid = m.group(1), ctx.conn, ctx.tid
    header, _, name = TEMPLATES[kind]
    if kind == "items":
        rows = [[r["code"], r["name"], r["unit"], r["inv_account"], r["active"]] for r in c.execute(
            "SELECT code, name, unit, inv_account, active FROM items WHERE tenant_id=? ORDER BY code LIMIT 50000", (tid,))]
    else:
        rows = [[r["code"], r["name"], r["tax_code"], r["address"], r["phone"], r["active"]] for r in c.execute(
            "SELECT code, name, tax_code, address, phone, active FROM partners WHERE tenant_id=? AND kind=? ORDER BY code LIMIT 50000",
            (tid, PARTNER_KINDS[kind]))]
    return csv_response(header, rows, f"{today().replace('-', '.')}-Du_Lieu_{name[9:]}.csv")


# ------------------------------------------------------------------ kiểm tra từng dòng
class Report:
    def __init__(self):
        self.errors, self.warnings, self.bad = [], [], set()

    def err(self, line, field, msg):
        self.errors.append({"row": line, "field": field, "message": msg})
        if line:
            self.bad.add(line)

    def warn(self, line, field, msg):
        self.warnings.append({"row": line, "field": field, "message": msg})


def _unguard(s):
    """Bản xuất CSV thêm dấu nháy đơn trước giá trị bắt đầu bằng = + - @ để vô hiệu công thức; khi nhập lại thì bỏ dấu nháy đó."""
    return s[1:] if len(s) > 1 and s[0] == "'" and s[1] in "=+-@\t\r" else s


def _text(row, key, label, maxlen, required=False):
    v = row.get(key)
    if v is not None and not isinstance(v, str):
        raise ApiError(400, f"{label} phải là chuỗi ký tự")
    return clean_text(_unguard(v) if v else v, label, maxlen, required)


def _code(row, key, label):
    v = row.get(key)
    if not isinstance(v, str) or not CODE_RE.fullmatch(v.strip()):
        raise ApiError(400, f"{label} chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang (tối đa 20 ký tự), không được để trống")
    return v.strip()


def _optcode(row, key, label):
    v = row.get(key)
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or not CODE_RE.fullmatch(v.strip()):
        raise ApiError(400, f"{label} chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang (tối đa 20 ký tự)")
    return v.strip()


def _active(row):
    v = row.get("active")
    if v in (None, ""):
        return None
    if v is True or v == 1 or v == "1":
        return 1
    if v is False or v == 0 or v == "0":
        return 0
    raise ApiError(400, "Cột Đang dùng chỉ nhận 1 hoặc 0")


def _money(row, key, label):
    v = row.get(key)
    if v in (None, ""):
        return 0
    if isinstance(v, bool):
        raise ApiError(400, f"{label} không hợp lệ")
    if isinstance(v, int):
        n = v
    elif isinstance(v, str) and DIGITS_RE.fullmatch(v):
        n = int(v)
    else:
        raise ApiError(400, f"{label} phải là số nguyên đồng (chỉ chữ số, không dấu phân cách, không số âm)")
    if n < 0 or n > MAX_MONEY:
        raise ApiError(400, f"{label} nằm ngoài giới hạn cho phép")
    return n


def _try(rep, line, field, fn, *args):
    try:
        return fn(*args)
    except ApiError as e:
        rep.err(line, field, e.message)
        return None


def _lines(rows):
    out = []
    for i, r in enumerate(rows):
        ln = r.get("line") if isinstance(r, dict) else None
        out.append(ln if isinstance(ln, int) and not isinstance(ln, bool) and 1 <= ln <= 10_000_000 else i + 2)
    return out


def _fetch_by_code(c, tid, table, cols, codes):
    found, codes = {}, sorted(codes)
    for i in range(0, len(codes), 400):
        part = codes[i:i + 400]
        for r in c.execute(f"SELECT {cols} FROM {table} WHERE tenant_id=? AND code IN ({','.join('?' * len(part))})", [tid] + part):
            found[r["code"]] = r
    return found


def _plan_partners(c, tid, kind, rows, on_dup, rep):
    kdb = PARTNER_KINDS[kind]
    lines = _lines(rows)
    parsed, seen = [], {}
    for r, ln in zip(rows, lines):
        if not isinstance(r, dict):
            rep.err(ln, "", "Dòng dữ liệu không hợp lệ")
            continue
        code = _try(rep, ln, "code", _code, r, "code", "Mã")
        name = _try(rep, ln, "name", _text, r, "name", "Tên", 200, True)
        tax = _try(rep, ln, "tax_code", _text, r, "tax_code", "Mã số thuế", 20)
        addr = _try(rep, ln, "address", _text, r, "address", "Địa chỉ", 300)
        phone = _try(rep, ln, "phone", _text, r, "phone", "Điện thoại", 30)
        active = _try(rep, ln, "active", _active, r)
        if tax:
            res = check_tax_code(tax)
            if res["reason"] == "format":
                rep.err(ln, "tax_code", "Mã số thuế không đúng định dạng (10 chữ số, 13 chữ số hoặc 12 chữ số số định danh cá nhân)")
            else:
                tax = res["normalized"]
                if not res["ok"]:
                    rep.warn(ln, "tax_code", res["message"] + " (vẫn nhập, hãy rà lại)")
        if code is not None:
            if code in seen:
                rep.err(ln, "code", f"Mã {code} trùng với dòng {seen[code]} trong tệp")
            else:
                seen[code] = ln
        if ln not in rep.bad:
            parsed.append((ln, code, name, tax or "", addr or "", phone or "", active))
    existing = _fetch_by_code(c, tid, "partners", "id, code, kind, name", [p[1] for p in parsed])
    plan = []
    for ln, code, name, tax, addr, phone, active in parsed:
        ex = existing.get(code)
        if ex is None:
            plan.append({"line": ln, "action": "create", "code": code, "name": name, "tax": tax, "addr": addr, "phone": phone,
                         "active": 1 if active is None else active})
        elif ex["kind"] != kdb:
            rep.err(ln, "code", f"Mã {code} đã dùng cho đối tượng loại khác ({ex['kind']}); không đổi loại khi nhập")
        else:
            plan.append({"line": ln, "action": on_dup, "code": code, "name": name, "tax": tax, "addr": addr, "phone": phone,
                         "active": active, "id": ex["id"]})
    n_new = sum(1 for p in plan if p["action"] == "create")
    if n_new:
        _quota_bulk(c, tid, "partners", "đối tượng", n_new, rep)
    return plan


def _quota_bulk(c, tid, table, label, n_new, rep):
    try:
        quota(c, table, tid, label)
    except ApiError as e:
        rep.err(0, "", e.message)
        return
    n = c.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE tenant_id=?", (tid,)).fetchone()["n"]
    if n + n_new > QUOTAS[table]:
        rep.err(0, "", f"Vượt giới hạn {QUOTAS[table]} {label} mỗi doanh nghiệp: hiện có {n}, tệp thêm mới {n_new}")


def _inventory_accounts(c, tid):
    return {r["code"]: r for r in c.execute("SELECT code, postable, active, tracks_partner FROM accounts WHERE tenant_id=?", (tid,))}


def _plan_items(c, tid, rows, on_dup, rep):
    lines = _lines(rows)
    accts = _inventory_accounts(c, tid)
    parsed, seen = [], {}
    for r, ln in zip(rows, lines):
        if not isinstance(r, dict):
            rep.err(ln, "", "Dòng dữ liệu không hợp lệ")
            continue
        code = _try(rep, ln, "code", _code, r, "code", "Mã hàng")
        name = _try(rep, ln, "name", _text, r, "name", "Tên hàng", 200, True)
        unit = _try(rep, ln, "unit", _text, r, "unit", "Đơn vị tính", 20)
        acc = _try(rep, ln, "inv_account", _text, r, "inv_account", "Tài khoản kho", 10)
        active = _try(rep, ln, "active", _active, r)
        if acc:
            a = accts.get(acc)
            if not a or not a["postable"] or not a["active"] or not acc.startswith(ledger.INVENTORY_PREFIXES):
                rep.err(ln, "inv_account", "Tài khoản kho phải là tài khoản chi tiết thuộc nhóm 152, 153, 155 hoặc 156")
        if code is not None:
            if code in seen:
                rep.err(ln, "code", f"Mã {code} trùng với dòng {seen[code]} trong tệp")
            else:
                seen[code] = ln
        if ln not in rep.bad:
            parsed.append((ln, code, name, unit or "", acc or "", active))
    existing = _fetch_by_code(c, tid, "items", "id, code, inv_account", [p[1] for p in parsed])
    plan = []
    for ln, code, name, unit, acc, active in parsed:
        ex = existing.get(code)
        if ex is None:
            a = accts.get(acc or "156")
            if not acc and (not a or not a["postable"] or not a["active"]):
                rep.err(ln, "inv_account", "Ô TK kho trống nên dùng mặc định 156, nhưng TK 156 không dùng được; hãy nhập TK kho")
                continue
            plan.append({"line": ln, "action": "create", "code": code, "name": name, "unit": unit, "acc": acc or "156",
                         "active": 1 if active is None else active})
            continue
        if on_dup == "update" and acc and acc != ex["inv_account"] and c.execute(
                "SELECT 1 FROM stock_moves WHERE item_id=? AND tenant_id=? LIMIT 1", (ex["id"], tid)).fetchone():
            rep.err(ln, "inv_account", "Hàng đã phát sinh nhập xuất kho, không đổi được tài khoản kho")
            continue
        plan.append({"line": ln, "action": on_dup, "code": code, "name": name, "unit": unit, "acc": acc, "active": active, "id": ex["id"]})
    n_new = sum(1 for p in plan if p["action"] == "create")
    if n_new:
        _quota_bulk(c, tid, "items", "mã hàng", n_new, rep)
    return plan


def _plan_opening(c, tid, b, rows, rep):
    lines = _lines(rows)
    settings = ledger.get_settings(c, tid)
    date = None
    try:
        date = need_date(b.get("date"), "Ngày số dư đầu kỳ")
        ledger.assert_unlocked(settings, date)
    except ApiError as e:
        rep.err(0, "date", e.message)
    if len(rows) > ledger.MAX_ROWS:
        rep.err(0, "", f"Chứng từ số dư đầu kỳ chỉ nhận tối đa {ledger.MAX_ROWS} dòng (giới hạn của sổ cái); tệp có {len(rows)} dòng")
        return None, {}
    accts = _inventory_accounts(c, tid)
    partner_codes = {r.get("partner_code") for r in rows if isinstance(r, dict) and isinstance(r.get("partner_code"), str)}
    item_codes = {r.get("item_code") for r in rows if isinstance(r, dict) and isinstance(r.get("item_code"), str)}
    partners = _fetch_by_code(c, tid, "partners", "id, code", [x.strip() for x in partner_codes if CODE_RE.fullmatch(x.strip())])
    items = _fetch_by_code(c, tid, "items", "id, code, inv_account, active", [x.strip() for x in item_codes if CODE_RE.fullmatch(x.strip())])
    out, td, tc = [], 0, 0
    for r, ln in zip(rows, lines):
        if not isinstance(r, dict):
            rep.err(ln, "", "Dòng dữ liệu không hợp lệ")
            continue
        acc = _try(rep, ln, "account", _text, r, "account", "Tài khoản", 10, True)
        debit = _try(rep, ln, "debit", _money, r, "debit", "Dư Nợ")
        credit = _try(rep, ln, "credit", _money, r, "credit", "Dư Có")
        pc = _try(rep, ln, "partner_code", _optcode, r, "partner_code", "Mã đối tượng")
        ic = _try(rep, ln, "item_code", _optcode, r, "item_code", "Mã hàng")
        a = accts.get(acc) if acc else None
        if acc and (not a or not a["postable"] or not a["active"]):
            rep.err(ln, "account", f"Tài khoản {acc} không tồn tại, đã ngừng dùng hoặc là tài khoản tổng hợp")
            a = None
        if debit is not None and credit is not None and (debit > 0) == (credit > 0):
            rep.err(ln, "debit", "Nhập số dư Nợ hoặc số dư Có (chỉ một trong hai, lớn hơn 0)")
        pid = item_id = qty = None
        if pc:
            p = partners.get(pc)
            if p is None:
                rep.err(ln, "partner_code", f"Mã đối tượng {pc} không tồn tại")
            else:
                pid = p["id"]
                if a is not None and not a["tracks_partner"]:
                    rep.warn(ln, "partner_code", f"Tài khoản {acc} không theo dõi đối tượng, mã đối tượng bị bỏ qua")
        elif a is not None and a["tracks_partner"]:
            rep.err(ln, "partner_code", f"Tài khoản {acc} theo dõi công nợ theo đối tượng, cần mã đối tượng")
        if ic:
            it = items.get(ic)
            if it is None:
                rep.err(ln, "item_code", f"Mã hàng {ic} không tồn tại")
            else:
                item_id = it["id"]
                if not it["active"]:
                    rep.err(ln, "item_code", f"Mã hàng {ic} đã ngừng sử dụng")
                if acc and acc != it["inv_account"]:
                    rep.err(ln, "item_code", f"Hàng {ic} nhập vào TK {it['inv_account']}, không phải TK {acc}")
                if debit is not None and debit <= 0:
                    rep.err(ln, "item_code", "Tồn kho đầu kỳ phải nhập ở cột dư Nợ")
                try:
                    ledger.need_qty(r.get("quantity"), "Số lượng")
                    qty = r.get("quantity")
                except ApiError as e:
                    rep.err(ln, "quantity", e.message)
        elif r.get("quantity") not in (None, ""):
            rep.warn(ln, "quantity", "Có số lượng nhưng không có mã hàng: số lượng bị bỏ qua")
        if ln not in rep.bad:
            td += debit
            tc += credit
            row = {"account": acc, "debit": debit, "credit": credit, "partner_id": pid}
            if item_id:
                row.update(item_id=item_id, quantity=qty if isinstance(qty, (int, str)) and not isinstance(qty, bool) else str(qty))
            out.append(row)
    if not rep.bad and not any(e["row"] == 0 for e in rep.errors):
        if td != tc:
            rep.err(0, "", f"Số dư đầu kỳ không cân: tổng Nợ {td} khác tổng Có {tc} (chênh lệch {td - tc})")
        elif td <= 0:
            rep.err(0, "", "Chứng từ số dư đầu kỳ phải có số tiền lớn hơn 0")
    n_old = c.execute("SELECT COUNT(*) AS n FROM vouchers WHERE tenant_id=? AND vtype='opening'", (tid,)).fetchone()["n"]
    if n_old:
        msg = f"Đã có {n_old} chứng từ số dư đầu kỳ; nhập thêm sẽ CỘNG DỒN số dư."
        if b.get("mode") == "commit" and b.get("confirm_existing") is not True:
            rep.err(0, "confirm_existing", msg + " Hãy xác nhận rõ (confirm_existing) nếu thật sự muốn nhập thêm.")
        else:
            rep.warn(0, "confirm_existing", msg)
    payload = None
    if date and not rep.errors:
        payload = {"date": date, "description": "Số dư đầu kỳ (nhập từ CSV)", "lines": out}
        if b.get("branch") not in (None, ""):
            payload["branch"] = b.get("branch")
        try:
            ledger.build(c, tid, "opening", payload, settings)      # kiểm tra toàn bộ như khi ghi thật, không ghi gì
        except ApiError as e:
            rep.err(0, "", e.message)
    return payload, {"lines": len(out), "debit": td, "credit": tc}


# ------------------------------------------------------------------ thực thi
def _apply_partners(c, tid, kind, plan):
    kdb = PARTNER_KINDS[kind]
    for p in plan:
        if p["action"] == "create":
            c.execute("INSERT INTO partners(tenant_id,code,name,kind,tax_code,address,phone,active) VALUES(?,?,?,?,?,?,?,?)",
                      (tid, p["code"], p["name"], kdb, p["tax"], p["addr"], p["phone"], p["active"]))
        elif p["action"] == "update":
            c.execute("UPDATE partners SET name=?, tax_code=COALESCE(NULLIF(?,''),tax_code), address=COALESCE(NULLIF(?,''),address),"
                      " phone=COALESCE(NULLIF(?,''),phone), active=COALESCE(?,active) WHERE id=? AND tenant_id=?",
                      (p["name"], p["tax"], p["addr"], p["phone"], p["active"], p["id"], tid))


def _apply_items(c, tid, plan):
    for p in plan:
        if p["action"] == "create":
            c.execute("INSERT INTO items(tenant_id,code,name,unit,inv_account,active) VALUES(?,?,?,?,?,?)",
                      (tid, p["code"], p["name"], p["unit"], p["acc"], p["active"]))
        elif p["action"] == "update":
            c.execute("UPDATE items SET name=?, unit=COALESCE(NULLIF(?,''),unit), inv_account=COALESCE(NULLIF(?,''),inv_account),"
                      " active=COALESCE(?,active) WHERE id=? AND tenant_id=?",
                      (p["name"], p["unit"], p["acc"], p["active"], p["id"], tid))


def _summary(kind, mode, n_rows, rep, plan, extra, committed, voucher=None):
    counts = {"create": 0, "update": 0, "skip": 0}
    for p in plan or []:
        counts[p["action"]] += 1
    counts["error_rows"] = len(rep.bad)
    errs = rep.errors
    out = {"mode": mode, "kind": kind, "committed": committed, "ok": not errs, "total": n_rows, "counts": counts,
           "error_count": len(errs), "errors": errs[:ERROR_CAP], "warning_count": len(rep.warnings),
           "warnings": rep.warnings[:WARN_CAP],
           "preview": [{"row": p["line"], "action": p["action"], "code": p["code"], "name": p["name"]} for p in (plan or [])[:PREVIEW_CAP]]}
    out.update(extra or {})
    if voucher:
        out["voucher"] = voucher
    return out


@route("POST", "/api/import/(customers|suppliers|items|opening)", role="accountant")
def h_import(ctx, m, q, b):
    b = need_body(b)
    kind, c, tid = m.group(1), ctx.conn, ctx.tid
    mode = b.get("mode")
    if mode not in ("preview", "commit"):
        raise ApiError(400, "Chế độ phải là preview (xem trước, không ghi) hoặc commit (ghi)")
    rows = b.get("rows")
    if not isinstance(rows, list):
        raise ApiError(400, "Dữ liệu phải là danh sách dòng")
    if not rows:
        raise ApiError(400, "Tệp không có dòng dữ liệu nào")
    if len(rows) > MAX_ROWS:
        raise ApiError(413, f"Tệp có quá nhiều dòng (tối đa {MAX_ROWS} dòng mỗi lần nhập); hãy tách tệp")
    on_dup = b.get("on_duplicate")
    if kind != "opening" and on_dup not in ("skip", "update"):
        raise ApiError(400, "Phải chọn cách xử lý mã trùng: skip (bỏ qua) hoặc update (cập nhật)")
    source = clean_text(b.get("source", ""), "Tên tệp", 100)

    def run():
        rep = Report()
        if kind == "opening":
            payload, extra = _plan_opening(c, tid, dict(b, mode=mode), rows, rep)
            return rep, [], extra, payload
        plan = _plan_partners(c, tid, kind, rows, on_dup, rep) if kind in PARTNER_KINDS else _plan_items(c, tid, rows, on_dup, rep)
        return rep, plan, {}, None

    if mode == "preview":
        rep, plan, extra, _ = run()
        return _summary(kind, mode, len(rows), rep, plan, extra, False)
    with db.tx(c):                                   # kiểm tra và ghi trong cùng một giao dịch: không ghi nếu còn lỗi
        rep, plan, extra, payload = run()
        if rep.errors:
            return _summary(kind, mode, len(rows), rep, plan, extra, False)
        voucher = None
        if kind == "opening":
            vid = ledger.save_voucher_tx(c, ctx.user, None, payload, vtype="opening", post=True)
            v = c.execute("SELECT id, no, date, total FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
            voucher = dict(v)
            detail = f"{source}; {extra['lines']} dòng; Nợ {extra['debit']}; Có {extra['credit']}; {v['no']}"
        else:
            (_apply_partners(c, tid, kind, plan) if kind in PARTNER_KINDS else _apply_items(c, tid, plan))
            n = {a: sum(1 for p in plan if p["action"] == a) for a in ("create", "update", "skip")}
            detail = f"{source}; thêm {n['create']}; cập nhật {n['update']}; bỏ qua {n['skip']}"
        aud.audit(c, tid, ctx.user, "import." + kind, "import", "", detail[:300])
    return _summary(kind, mode, len(rows), rep, plan, extra, True, voucher)
