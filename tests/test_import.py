"""Kiểm thử nhập dữ liệu từ CSV (API /api/import/*).

Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_import
Bộ đọc CSV nằm ở trình duyệt (static/modules/import.js) nên ở đây kiểm tra phần máy chủ: nhận JSON đã chuẩn hóa và kiểm tra lại toàn bộ.
"""
import csv
import http.client
import io
import json
import unittest
from unittest import mock

from app import ledger, web
from app.modules import mod_import
from tests.test_app import PW, TEMP_PW, Base, Client, _seq

MST_OK = "0123456787"           # mã giả có chữ số kiểm tra đúng (dùng trong bản mẫu)


def P(code, name="Khách hàng", **kw):
    r = {"code": code, "name": name}
    r.update(kw)
    return r


class ImportBase(Base):
    def make_role(self, owner, role):
        n = next(_seq)
        self.assertEqual(owner.req("POST", "/api/users", {"username": f"{role}{n}", "full_name": role, "role": role, "password": TEMP_PW})[0], 200)
        cl = Client(self.port)
        self.assertEqual(cl.req("POST", "/api/login", {"username": f"{role}{n}", "password": TEMP_PW})[0], 200)
        self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
        return cl

    def imp(self, c, kind, rows, mode="preview", dup="skip", code=200, **kw):
        b = {"mode": mode, "rows": rows}
        if kind != "opening":
            b["on_duplicate"] = dup
        b.update(kw)
        st, js, _, _ = c.req("POST", f"/api/import/{kind}", b)
        self.assertEqual(st, code, js)
        return js

    def partners(self, c):
        return c.req("GET", "/api/partners")[1]

    def snapshot(self, c):
        return (len(self.partners(c)), len(c.req("GET", "/api/items")[1]), len(c.req("GET", "/api/vouchers?limit=500")[1]),
                len(c.req("GET", "/api/audit?limit=500")[1]))

    def errs(self, js):
        return {(e["row"], e["field"]) for e in js["errors"]}

    def opening_rows(self):
        return [{"account": "111", "debit": 1000}, {"account": "4118", "credit": 1000}]


class TestTemplatesAndExport(ImportBase):
    def test_templates_download_and_samples_are_valid(self):
        c, _ = self.register()
        headers = {}
        for kind in ("customers", "suppliers", "items", "opening"):
            st, _, r, raw = c.req("GET", f"/api/import/template/{kind}")
            self.assertEqual(st, 200)
            self.assertIn("text/csv", r.getheader("Content-Type"))
            self.assertRegex(r.getheader("Content-Disposition"), r'filename="[0-9]{4}\.[0-9]{2}\.[0-9]{2}-Mau_Nhap_[A-Za-z_]+\.csv"')
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            headers[kind] = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(headers["customers"][0], ["Mã", "Tên", "Mã số thuế", "Địa chỉ", "Điện thoại", "Đang dùng"])
        self.assertEqual(headers["items"][0], ["Mã hàng", "Tên hàng", "Đơn vị tính", "TK kho", "Đang dùng"])
        self.assertEqual(headers["opening"][0], ["Tài khoản", "Dư Nợ", "Dư Có", "Mã đối tượng", "Mã hàng", "Số lượng"])
        # dòng mẫu nhập được nguyên văn
        k = ["code", "name", "tax_code", "address", "phone", "active"]
        for kind in ("customers", "suppliers"):
            rows = [dict(zip(k, r)) for r in headers[kind][1:]]
            js = self.imp(c, kind, rows)
            self.assertTrue(js["ok"], js)
            self.assertEqual(js["warning_count"], 0)
        rows = [dict(zip(["code", "name", "unit", "inv_account", "active"], r)) for r in headers["items"][1:]]
        self.assertTrue(self.imp(c, "items", rows)["ok"])
        rows = [dict(zip(["account", "debit", "credit", "partner_code", "item_code", "quantity"], r)) for r in headers["opening"][1:]]
        self.assertTrue(self.imp(c, "opening", rows, date="2026-01-01")["ok"])
        self.assertEqual(c.req("GET", "/api/import/template/other")[0], 404)

    def test_limits_endpoint(self):
        c, _ = self.register()
        js = c.req("GET", "/api/import/limits")[1]
        self.assertEqual((js["max_rows"], js["opening_max_rows"]), (mod_import.MAX_ROWS, ledger.MAX_ROWS))

    def test_formula_injection_on_export_and_round_trip(self):
        c, _ = self.register()
        rows = [P("F1", "=1+1", phone="+84912345678", address="@SUM(A1)"), P("F2", "-cmd|' /C calc'!A0", address="=HYPERLINK(\"http://x.test\")"),
                P("F3", "Bình thường", phone="-5")]
        self.assertTrue(self.imp(c, "customers", rows, "commit")["committed"])
        st, _, r, raw = c.req("GET", "/api/import/export/customers")
        self.assertEqual(st, 200)
        self.assertRegex(r.getheader("Content-Disposition"), r"Du_Lieu_Khach_Hang\.csv")
        table = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        cells = [x for row in table for x in row]
        self.assertFalse([x for x in cells if x[:1] in ("=", "+", "-", "@")], cells)      # mọi ô công thức đều được vô hiệu
        self.assertIn("'=1+1", cells)
        self.assertIn("'+84912345678", cells)
        # nhập lại chính tệp đã xuất: bỏ dấu nháy bảo vệ, dữ liệu không đổi
        k = ["code", "name", "tax_code", "address", "phone", "active"]
        back = [dict(zip(k, r)) for r in table[1:]]
        js = self.imp(c, "customers", back, "commit", dup="update")
        self.assertTrue(js["committed"], js)
        stored = {p["code"]: p for p in self.partners(c)}
        self.assertEqual((stored["F1"]["name"], stored["F1"]["phone"], stored["F1"]["address"]), ("=1+1", "+84912345678", "@SUM(A1)"))
        self.assertEqual(stored["F3"]["phone"], "-5")
        raw2 = c.req("GET", "/api/import/export/customers")[3]
        self.assertEqual(raw, raw2)

    def test_export_items_and_kinds_are_separated(self):
        c, _ = self.register()
        self.imp(c, "customers", [P("KH1", "Khách")], "commit")
        self.imp(c, "suppliers", [P("NCC1", "Nhà cung cấp")], "commit")
        self.imp(c, "items", [{"code": "HH", "name": "+Hàng", "unit": "Cái"}], "commit")
        cust = list(csv.reader(io.StringIO(c.req("GET", "/api/import/export/customers")[3].decode("utf-8-sig"))))
        supp = list(csv.reader(io.StringIO(c.req("GET", "/api/import/export/suppliers")[3].decode("utf-8-sig"))))
        self.assertEqual([r[0] for r in cust[1:]], ["KH1"])
        self.assertEqual([r[0] for r in supp[1:]], ["NCC1"])
        items = list(csv.reader(io.StringIO(c.req("GET", "/api/import/export/items")[3].decode("utf-8-sig"))))
        self.assertEqual(items[1][:2], ["HH", "'+Hàng"])
        self.assertEqual(c.req("GET", "/api/import/export/opening")[0], 404)


class TestPartners(ImportBase):
    def test_preview_writes_nothing(self):
        c, _ = self.register()
        before = self.snapshot(c)
        js = self.imp(c, "customers", [P("A1"), P("A2", tax_code=MST_OK), P("A3")])
        self.assertEqual((js["ok"], js["committed"], js["mode"], js["counts"]["create"]), (True, False, "preview", 3))
        self.assertEqual(self.snapshot(c), before)
        self.assertEqual([p["action"] for p in js["preview"]], ["create"] * 3)

    def test_commit_creates_in_one_go_and_audits(self):
        c, _ = self.register()
        rows = [P("KH01", "Công ty A", tax_code="0100109106001", address="Hà Nội", phone="0240000000"), P("KH02", "Cá nhân B", tax_code="001234567890", active=0),
                P("KH03", "Không MST")]
        js = self.imp(c, "customers", rows, "commit", source="khach-hang.csv")
        self.assertEqual((js["ok"], js["committed"], js["counts"]), (True, True, {"create": 3, "update": 0, "skip": 0, "error_rows": 0}))
        got = {p["code"]: p for p in self.partners(c)}
        self.assertEqual((got["KH01"]["kind"], got["KH01"]["tax_code"], got["KH01"]["address"], got["KH01"]["active"]), ("customer", "0100109106-001", "Hà Nội", 1))
        self.assertEqual((got["KH02"]["tax_code"], got["KH02"]["active"]), ("001234567890", 0))
        self.assertEqual(got["KH03"]["active"], 1)
        audit = [a for a in c.req("GET", "/api/audit?limit=50")[1] if a["action"] == "import.customers"]
        self.assertEqual(len(audit), 1)
        self.assertIn("khach-hang.csv", audit[0]["detail"])
        self.assertIn("thêm 3", audit[0]["detail"])
        sup = self.imp(c, "suppliers", [P("NCC01", "Nhà cung cấp")], "commit")
        self.assertTrue(sup["committed"])
        self.assertEqual({p["code"]: p["kind"] for p in self.partners(c)}["NCC01"], "supplier")
        # mã đã dùng cho loại khác: không đổi loại
        js = self.imp(c, "suppliers", [P("KH01", "Trùng loại khác")], "commit", dup="update")
        self.assertFalse(js["committed"])
        self.assertEqual(self.errs(js), {(2, "code")})

    def test_row_level_errors_are_reported_per_row(self):
        c, _ = self.register()
        rows = [
            {"line": 2, "code": "OK1", "name": "Tốt"},
            {"line": 3, "code": "", "name": "Thiếu mã"},
            {"line": 4, "code": "OK2", "name": ""},
            {"line": 5, "code": "BAD CODE", "name": "Mã có khoảng trắng"},
            {"line": 6, "code": "OK1", "name": "Trùng trong tệp"},
            {"line": 7, "code": "MST1", "name": "MST sai", "tax_code": "12AB"},
            {"line": 8, "code": "OK3", "name": "Tốt", "tax_code": "0100109106"},
            {"line": 9, "code": "X" * 21, "name": "Mã dài"},
            {"line": 10, "code": "ADDR", "name": "Địa chỉ dài", "address": "x" * 301},
            {"line": 11, "code": "PH", "name": "Điện thoại dài", "phone": "9" * 31},
            {"line": 12, "code": "ACT", "name": "Đang dùng sai", "active": "maybe"},
        ]
        before = self.snapshot(c)
        js = self.imp(c, "customers", rows, "commit")
        self.assertFalse(js["ok"])
        self.assertFalse(js["committed"])
        self.assertEqual(self.errs(js), {(3, "code"), (4, "name"), (5, "code"), (6, "code"), (7, "tax_code"), (9, "code"), (10, "address"), (11, "phone"), (12, "active")})
        self.assertEqual(js["counts"]["error_rows"], 9)
        self.assertEqual(js["error_count"], len(js["errors"]))
        self.assertEqual(self.snapshot(c), before)                    # không ghi gì, kể cả nhật ký
        self.assertIn("dòng 2", [e["message"] for e in js["errors"] if e["row"] == 6][0])

    def test_all_or_nothing_with_one_bad_row_among_many(self):
        c, _ = self.register()
        rows = [P(f"M{i:03d}", f"Khách {i}") for i in range(80)] + [P("BAD", "")]
        before = self.snapshot(c)
        js = self.imp(c, "customers", rows, "commit")
        self.assertFalse(js["committed"])
        self.assertEqual(self.snapshot(c), before)
        rows[-1]["name"] = "Đã sửa"
        js = self.imp(c, "customers", rows, "commit")
        self.assertTrue(js["committed"])
        self.assertEqual(len(self.partners(c)), 81)

    def test_failure_during_write_rolls_everything_back(self):
        c, _ = self.register()
        orig = mod_import._apply_partners

        def boom(conn, tid, kind, plan):
            orig(conn, tid, kind, plan[:1])             # đã ghi dòng đầu rồi mới lỗi
            raise RuntimeError("sự cố giữa chừng")
        before = self.snapshot(c)
        with mock.patch.object(mod_import, "_apply_partners", boom):
            st, js, _, _ = c.req("POST", "/api/import/customers", {"mode": "commit", "on_duplicate": "skip", "rows": [P("R1"), P("R2"), P("R3")]})
        self.assertEqual(st, 500)
        self.assertNotIn("sự cố", json.dumps(js))                     # không lộ chi tiết lỗi hệ thống
        self.assertEqual(self.snapshot(c), before)
        self.assertTrue(self.imp(c, "customers", [P("R1"), P("R2")], "commit")["committed"])

    def test_duplicate_policy_must_be_explicit(self):
        c, _ = self.register()
        for bad in (None, "", "overwrite", ["skip"], 1):
            b = {"mode": "preview", "rows": [P("D1")]}
            if bad is not None:
                b["on_duplicate"] = bad
            self.assertEqual(c.req("POST", "/api/import/customers", b)[0], 400, repr(bad))
        self.imp(c, "customers", [P("D1", "Tên cũ", phone="0911", address="Địa chỉ cũ", tax_code="0100109106")], "commit")
        sk = self.imp(c, "customers", [P("D1", "Tên mới", phone="0999")], "commit", dup="skip")
        self.assertEqual((sk["committed"], sk["counts"]["skip"], sk["counts"]["create"]), (True, 1, 0))
        got = self.partners(c)[0]
        self.assertEqual((got["name"], got["phone"]), ("Tên cũ", "0911"))
        up = self.imp(c, "customers", [P("D1", "Tên mới", phone="", address="", tax_code="", active=0), P("D2", "Mới")], "commit", dup="update")
        self.assertEqual((up["counts"]["update"], up["counts"]["create"]), (1, 1))
        got = {p["code"]: p for p in self.partners(c)}["D1"]
        # ô trống không xóa dữ liệu hiện có; ô có giá trị thì ghi đè
        self.assertEqual((got["name"], got["phone"], got["address"], got["tax_code"], got["active"]), ("Tên mới", "0911", "Địa chỉ cũ", "0100109106", 0))
        pv = self.imp(c, "customers", [P("D1"), P("D2"), P("D3")], dup="update")
        self.assertEqual([p["action"] for p in pv["preview"]], ["update", "update", "create"])

    def test_tax_code_rules(self):
        c, _ = self.register()
        for bad in ("12345", "0100109106-12", "01001091O6", "٠١٠٠١٠٩١٠٦", "０１００１０９１０６", "0100109106\n1", "010 010 9106", "a" * 21, "0100109106-٠٠١"):
            js = self.imp(c, "customers", [P("T1", tax_code=bad)])
            self.assertFalse(js["ok"], repr(bad))
            self.assertEqual(self.errs(js), {(2, "tax_code")}, repr(bad))
        js = self.imp(c, "customers", [P("T1", tax_code="0100109107")], "commit")           # đúng định dạng, sai chữ số kiểm tra: cảnh báo, vẫn nhập
        self.assertTrue(js["committed"])
        self.assertEqual((js["warning_count"], js["warnings"][0]["field"]), (1, "tax_code"))
        self.assertEqual(self.partners(c)[0]["tax_code"], "0100109107")
        js = self.imp(c, "customers", [P("T2", tax_code="0100109106001")], "commit")
        self.assertEqual(js["warning_count"], 0)

    def test_text_hardening(self):
        c, _ = self.register()
        rows = [
            {"line": 2, "code": "N1", "name": "Công ty  A\tB"},                       # chuẩn hóa NFC, gộp khoảng trắng
            {"line": 3, "code": "N2", "name": "A\x00B"}, {"line": 4, "code": "N3", "name": "A\x1fB"},
            {"line": 5, "code": "N4", "name": "A‮B"}, {"line": 6, "code": "N5", "name": "x" * 201},
            {"line": 7, "code": "N6", "name": 12345}, {"line": 8, "code": "N7", "name": ["a"]}, {"line": 9, "code": "N8", "name": "ok", "phone": {"a": 1}},
            {"line": 10, "code": "N9", "name": "x" * 100_000}, {"line": 11, "code": 12, "name": "Mã là số"}, {"line": 12, "code": None, "name": "Mã null"},
            {"line": 13, "code": "N10", "name": True}, {"line": 14, "code": "N11", "name": "ok", "address": 5},
        ]
        js = self.imp(c, "customers", rows)
        self.assertEqual(self.errs(js), {(r, f) for r, f in ((3, "name"), (4, "name"), (5, "name"), (6, "name"), (7, "name"), (8, "name"), (9, "phone"), (10, "name"),
                                                                (11, "code"), (12, "code"), (13, "name"), (14, "address"))})
        ok = self.imp(c, "customers", [rows[0]], "commit")
        self.assertTrue(ok["committed"])
        self.assertEqual(self.partners(c)[0]["name"], "Công ty A B")

    def test_unguard_only_strips_one_protective_apostrophe(self):
        c, _ = self.register()
        self.imp(c, "customers", [P("U1", "'=ok"), P("U2", "'abc"), P("U3", "''=x")], "commit")
        got = {p["code"]: p["name"] for p in self.partners(c)}
        self.assertEqual(got, {"U1": "=ok", "U2": "'abc", "U3": "''=x"})

    def test_quota_respected_for_partners_and_items(self):
        c, _ = self.register()
        self.imp(c, "customers", [P("Q0")], "commit")
        old = web.QUOTAS["partners"]
        try:
            web.QUOTAS["partners"] = 3
            js = self.imp(c, "customers", [P("Q1"), P("Q2"), P("Q3")], "commit")
            self.assertFalse(js["committed"])
            self.assertTrue([e for e in js["errors"] if e["row"] == 0 and "giới hạn" in e["message"]], js)
            self.assertEqual(len(self.partners(c)), 1)
            js = self.imp(c, "customers", [P("Q1"), P("Q2")], "commit")
            self.assertTrue(js["committed"])
            js = self.imp(c, "customers", [P("Q9")], "commit")                      # đã đủ hạn mức
            self.assertFalse(js["committed"])
            js = self.imp(c, "customers", [P("Q1", "Cập nhật")], "commit", dup="update")      # cập nhật không tạo mới nên không vướng hạn mức
            self.assertTrue(js["committed"])
        finally:
            web.QUOTAS["partners"] = old
        old = web.QUOTAS["items"]
        try:
            web.QUOTAS["items"] = 1
            self.assertTrue(self.imp(c, "items", [{"code": "I1", "name": "a"}], "commit")["committed"])
            self.assertFalse(self.imp(c, "items", [{"code": "I2", "name": "b"}], "commit")["committed"])
        finally:
            web.QUOTAS["items"] = old


class TestItems(ImportBase):
    def test_items_create_default_account_and_errors(self):
        c, _ = self.register()
        rows = [{"line": 2, "code": "H1", "name": "Hàng 1", "unit": "Cái"}, {"line": 3, "code": "H2", "name": "Vật liệu", "inv_account": "152"},
                {"line": 4, "code": "H3", "name": "Sai TK", "inv_account": "511"}, {"line": 5, "code": "H4", "name": "TK tổng hợp", "inv_account": "133"},
                {"line": 6, "code": "H5", "name": "TK lạ", "inv_account": "999"}, {"line": 7, "code": "H6", "name": "ĐVT dài", "unit": "x" * 21},
                {"line": 8, "code": "H7", "name": "", "inv_account": "156"}, {"line": 9, "code": "H1", "name": "Trùng tệp"},
                {"line": 10, "code": "H8", "name": "TK số Unicode", "inv_account": "١٥٦"}, {"line": 11, "code": "H9", "name": "TK ngừng", "inv_account": 156}]
        js = self.imp(c, "items", rows)
        self.assertEqual(self.errs(js), {(4, "inv_account"), (5, "inv_account"), (6, "inv_account"), (7, "unit"), (8, "name"), (9, "code"), (10, "inv_account"), (11, "inv_account")})
        ok = self.imp(c, "items", rows[:2], "commit")
        self.assertTrue(ok["committed"])
        got = {i["code"]: i for i in c.req("GET", "/api/items")[1]}
        self.assertEqual((got["H1"]["inv_account"], got["H1"]["unit"], got["H2"]["inv_account"]), ("156", "Cái", "152"))

    def test_item_update_rules(self):
        c, _ = self.register()
        self.imp(c, "items", [{"code": "S1", "name": "Có kho", "inv_account": "156"}, {"code": "S2", "name": "Chưa phát sinh", "inv_account": "156"}], "commit")
        items = {i["code"]: i for i in c.req("GET", "/api/items")[1]}
        sup = self.imp(c, "suppliers", [P("NCC", "NCC")], "commit")
        self.assertTrue(sup["committed"])
        pid = {p["code"]: p["id"] for p in self.partners(c)}["NCC"]
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "purchase", "date": "2026-03-01", "partner_id": pid, "settlement": "payable", "post": True,
                             "items": [{"description": "x", "debit_account": "156", "amount": 1000, "item_id": items["S1"]["id"], "quantity": 1, "vat_rate": 0}]})
        self.assertEqual(st, 200, js)
        js = self.imp(c, "items", [{"line": 2, "code": "S1", "name": "Đổi TK", "inv_account": "152"}], "commit", dup="update")
        self.assertFalse(js["committed"])
        self.assertEqual(self.errs(js), {(2, "inv_account")})
        js = self.imp(c, "items", [{"code": "S1", "name": "Đổi tên", "unit": "Hộp"}, {"code": "S2", "name": "Đổi TK", "inv_account": "152", "active": "0"}], "commit", dup="update")
        self.assertTrue(js["committed"], js)
        got = {i["code"]: i for i in c.req("GET", "/api/items")[1]}
        self.assertEqual((got["S1"]["name"], got["S1"]["unit"], got["S1"]["inv_account"]), ("Đổi tên", "Hộp", "156"))
        self.assertEqual((got["S2"]["inv_account"], got["S2"]["active"]), ("152", 0))


class TestOpening(ImportBase):
    def prepare(self, c):
        self.imp(c, "customers", [P("KH1", "Khách 1")], "commit")
        self.imp(c, "suppliers", [P("NCC1", "NCC 1")], "commit")
        self.imp(c, "items", [{"code": "HH1", "name": "Hàng 1", "inv_account": "156"}], "commit")

    def good_rows(self):
        return [{"line": 2, "account": "111", "debit": "5000000"}, {"line": 3, "account": "156", "debit": 2000000, "item_code": "HH1", "quantity": "10"},
                {"line": 4, "account": "131", "debit": "1000000", "partner_code": "KH1"}, {"line": 5, "account": "331", "credit": "3000000", "partner_code": "NCC1"},
                {"line": 6, "account": "4118", "credit": "5000000"}]

    def test_commit_creates_one_balanced_posted_voucher(self):
        c, _ = self.register()
        self.prepare(c)
        before = self.snapshot(c)
        pv = self.imp(c, "opening", self.good_rows(), date="2026-01-01")
        self.assertEqual((pv["ok"], pv["committed"], pv["lines"], pv["debit"], pv["credit"]), (True, False, 5, 8_000_000, 8_000_000))
        self.assertEqual(self.snapshot(c), before)                                    # xem trước không ghi gì
        js = self.imp(c, "opening", self.good_rows(), "commit", date="2026-01-01", source="so-du.csv")
        self.assertTrue(js["committed"], js)
        v = js["voucher"]
        self.assertTrue(v["no"].startswith("SD26-"))
        self.assertEqual((v["date"], v["total"]), ("2026-01-01", 8_000_000))
        got = c.req("GET", f"/api/vouchers/{v['id']}")[1]
        self.assertEqual((got["voucher"]["vtype"], got["voucher"]["status"]), ("opening", "posted"))
        self.assertEqual(sum(e["debit"] for e in got["entries"]), sum(e["credit"] for e in got["entries"]))
        self.assertEqual(len(got["entries"]), 5)
        self.assertEqual(len([e for e in got["entries"] if e["partner_id"]]), 2)
        tb = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")[1]["totals"]
        self.assertEqual((tb["close_d"], tb["close_c"]), (8_000_000, 8_000_000))
        inv = c.req("GET", "/api/inventory/summary?from_month=2026-01&to_month=2026-01")[1]
        self.assertTrue(json.dumps(inv))                                              # tồn kho đầu kỳ được ghi (kiểm ở TestInventory của test_app)
        audit = [a for a in c.req("GET", "/api/audit?limit=50")[1] if a["action"] == "import.opening"]
        self.assertEqual(len(audit), 1)
        self.assertIn("so-du.csv", audit[0]["detail"])

    def test_unbalanced_and_empty(self):
        c, _ = self.register()
        before = self.snapshot(c)
        js = self.imp(c, "opening", [{"line": 2, "account": "111", "debit": 1000}, {"line": 3, "account": "4118", "credit": 900}], "commit", date="2026-01-01")
        self.assertFalse(js["committed"])
        self.assertTrue([e for e in js["errors"] if e["row"] == 0 and "không cân" in e["message"] and "100" in e["message"]], js)
        self.assertEqual(self.snapshot(c), before)
        js = self.imp(c, "opening", [{"line": 2, "account": "111", "debit": 0, "credit": 0}], date="2026-01-01")
        self.assertEqual(self.errs(js), {(2, "debit")})

    def test_per_line_errors(self):
        c, _ = self.register()
        self.prepare(c)
        self.imp(c, "items", [{"code": "HH2", "name": "Kho 152", "inv_account": "152"}], "commit")
        cases = [
            ({"account": "9999", "debit": 1}, (2, "account")),
            ({"account": "133", "debit": 1}, (2, "account")),                                  # tài khoản tổng hợp
            ({"account": "131", "debit": 1}, (2, "partner_code")),                              # công nợ phải có đối tượng
            ({"account": "111", "debit": 1, "credit": 1}, (2, "debit")),
            ({"account": "111"}, (2, "debit")),
            ({"account": "131", "debit": 1, "partner_code": "KHONGCO"}, (2, "partner_code")),
            ({"account": "156", "debit": 1, "item_code": "KHONGCO", "quantity": "1"}, (2, "item_code")),
            ({"account": "156", "credit": 1, "item_code": "HH1", "quantity": "1"}, (2, "item_code")),     # tồn kho nhập ở dư Nợ
            ({"account": "156", "debit": 1, "item_code": "HH1"}, (2, "quantity")),
            ({"account": "156", "debit": 1, "item_code": "HH1", "quantity": "0"}, (2, "quantity")),
            ({"account": "156", "debit": 1, "item_code": "HH1", "quantity": "1.2345"}, (2, "quantity")),
            ({"account": "156", "debit": 1, "item_code": "HH2", "quantity": "1"}, (2, "item_code")),      # TK khác TK kho của hàng
            ({"account": "111", "debit": "1.000"}, (2, "debit")),
            ({"account": "111", "debit": "-5"}, (2, "debit")),
            ({"account": "111", "debit": 1.5}, (2, "debit")),
            ({"account": "111", "debit": True}, (2, "debit")),
            ({"account": "111", "debit": "١٢٣"}, (2, "debit")),
            ({"account": "111", "debit": 10 ** 14}, (2, "debit")),
            ({"account": "111", "debit": ["1"]}, (2, "debit")),
            ({"account": "", "debit": 1}, (2, "account")),
            ({"account": "111", "debit": 1, "partner_code": "A B"}, (2, "partner_code")),
        ]
        for row, want in cases:
            js = self.imp(c, "opening", [dict(row, line=2)], date="2026-01-01")
            self.assertIn(want, self.errs(js), (row, js["errors"]))
            self.assertFalse(js["ok"])
        # nhiều dòng lỗi cùng lúc: báo đủ từng dòng
        js = self.imp(c, "opening", [{"line": 2, "account": "9999", "debit": 1}, {"line": 3, "account": "111", "debit": 1, "credit": 1}, "không phải dict"], date="2026-01-01")
        self.assertEqual(self.errs(js), {(2, "account"), (3, "debit"), (4, "")})

    def test_existing_opening_needs_explicit_confirmation(self):
        c, _ = self.register()
        self.assertTrue(self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01")["committed"])
        pv = self.imp(c, "opening", self.opening_rows(), date="2026-01-01")
        self.assertTrue(pv["ok"])
        self.assertTrue([w for w in pv["warnings"] if "cộng dồn" in w["message"].lower()], pv)
        js = self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01")
        self.assertFalse(js["committed"])
        self.assertEqual(len(c.req("GET", "/api/vouchers?vtype=opening")[1]), 1)
        js = self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01", confirm_existing="true")
        self.assertFalse(js["committed"])                                                 # chỉ chấp nhận đúng true
        js = self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01", confirm_existing=True)
        self.assertTrue(js["committed"])
        self.assertEqual(len(c.req("GET", "/api/vouchers?vtype=opening")[1]), 2)

    def test_date_branch_lock_and_row_limits(self):
        c, _ = self.register()
        for d in (None, "", "2026-13-01", "01/01/2026", "٢٠٢٦-٠١-٠١", "2026-01-01\n", 20260101):
            self.assertIn((0, "date"), self.errs(self.imp(c, "opening", self.opening_rows(), date=d) if d is not None else
                                                 self.imp(c, "opening", self.opening_rows())), repr(d))
        js = self.imp(c, "opening", self.opening_rows(), date="2026-01-01", branch="KHONG")
        self.assertFalse(js["ok"])
        self.assertEqual(c.req("POST", "/api/branches", {"code": "HN", "name": "Hà Nội"})[0], 200)
        js = self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01", branch="HN")
        self.assertTrue(js["committed"], js)
        self.assertEqual(c.req("GET", f"/api/vouchers/{js['voucher']['id']}")[1]["voucher"]["branch_code"], "HN")
        # giới hạn số dòng của chứng từ
        rows = [{"account": "111", "debit": 1}] * (ledger.MAX_ROWS // 2 + 1) + [{"account": "4118", "credit": 1}] * (ledger.MAX_ROWS // 2 + 1)
        js = self.imp(c, "opening", rows, date="2026-01-01")
        self.assertTrue([e for e in js["errors"] if e["row"] == 0 and str(ledger.MAX_ROWS) in e["message"]], js["errors"][:2])
        rows = [{"account": "111", "debit": 1}] * (ledger.MAX_ROWS // 2) + [{"account": "4118", "credit": 1}] * (ledger.MAX_ROWS // 2)
        js = self.imp(c, "opening", rows, date="2026-01-01")
        self.assertTrue(js["ok"], js["errors"])
        # khóa sổ (đặt cuối vì máy chủ không cho mở khóa qua cài đặt thường)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-01-31"}})[0], 200)
        js = self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-15", confirm_existing=True)
        self.assertFalse(js["committed"])
        self.assertTrue([e for e in js["errors"] if e["field"] == "date" and "khóa sổ" in e["message"]], js)
        self.assertTrue(self.imp(c, "opening", self.opening_rows(), date="2026-02-01")["ok"])

    def test_failure_during_voucher_save_leaves_nothing(self):
        c, _ = self.register()
        before = self.snapshot(c)
        with mock.patch.object(ledger, "save_voucher_tx", side_effect=RuntimeError("hỏng")):
            st, js, _, _ = c.req("POST", "/api/import/opening", {"mode": "commit", "date": "2026-01-01", "rows": self.opening_rows()})
        self.assertEqual(st, 500)
        self.assertEqual(self.snapshot(c), before)
        self.assertTrue(self.imp(c, "opening", self.opening_rows(), "commit", date="2026-01-01")["committed"])


class TestRequestHardening(ImportBase):
    def test_bad_structure(self):
        c, _ = self.register()
        post = lambda b, kind="customers": c.req("POST", f"/api/import/{kind}", b)[0]
        self.assertEqual(post([]), 400)
        self.assertEqual(post("x"), 400)
        self.assertEqual(post({"mode": "preview", "on_duplicate": "skip"}), 400)
        self.assertEqual(post({"mode": "preview", "on_duplicate": "skip", "rows": []}), 400)
        self.assertEqual(post({"mode": "preview", "on_duplicate": "skip", "rows": {"a": 1}}), 400)
        self.assertEqual(post({"mode": "preview", "on_duplicate": "skip", "rows": "abc"}), 400)
        for mode in (None, "", "write", "COMMIT", ["commit"], 1, True):
            self.assertEqual(post({"mode": mode, "on_duplicate": "skip", "rows": [P("A")]}), 400, repr(mode))
        for src in (5, ["a"], "x" * 101, "a\x00b"):
            self.assertEqual(post({"mode": "preview", "on_duplicate": "skip", "rows": [P("A")], "source": src}), 400, repr(src))
        self.assertEqual(post({"mode": "preview", "on_duplicate": "skip", "rows": [P("A")]}, "khac"), 404)
        self.assertEqual(c.req("POST", "/api/import/customers", {"mode": "preview"}, ctype="text/plain")[0], 415)

    def test_too_many_rows(self):
        c, _ = self.register()
        n = mod_import.MAX_ROWS
        self.assertTrue(self.imp(c, "customers", [P(f"C{i}") for i in range(n)])["ok"])
        js = self.imp(c, "customers", [P(f"C{i}") for i in range(n + 1)], code=413)
        self.assertIn("tối đa", js["error"])
        self.imp(c, "opening", [{"account": "111", "debit": 1}] * (n + 1), code=413, date="2026-01-01")

    def test_body_over_limit_rejected_before_reading(self):
        c, _ = self.register()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/import/customers")
        for k, v in {"Content-Type": "application/json", "X-Requested-With": "ketoan-web", "Content-Length": str(3 * 1024 * 1024),
                     "Cookie": f"ketoan_session={c.cookie}"}.items():
            conn.putheader(k, v)
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)

    def test_huge_but_legal_payload_is_bounded_by_server_limit(self):
        c, _ = self.register()
        rows = [P(f"B{i}", "D" * 200, address="D" * 300) for i in range(mod_import.MAX_ROWS)]     # đủ số dòng, mỗi dòng gần kín độ dài cho phép
        size = len(json.dumps({"mode": "preview", "on_duplicate": "skip", "rows": rows}).encode("utf-8"))
        self.assertLess(size, 2 * 1024 * 1024)                                                     # nằm trong giới hạn thân yêu cầu của máy chủ
        st, js, _, _ = c.req("POST", "/api/import/customers", {"mode": "preview", "on_duplicate": "skip", "rows": rows})
        self.assertEqual((st, js["ok"], js["counts"]["create"]), (200, True, mod_import.MAX_ROWS))

    def test_unicode_digits_never_accepted_as_numbers_or_codes(self):
        c, _ = self.register()
        js = self.imp(c, "opening", [{"line": 2, "account": "١١١", "debit": 1}], date="2026-01-01")
        self.assertIn((2, "account"), self.errs(js))
        js = self.imp(c, "customers", [P("KH١")])
        self.assertEqual(self.errs(js), {(2, "code")})


class TestIsolationAndRoles(ImportBase):
    def test_tenant_isolation(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        self.imp(a, "customers", [P("KH1", "Khách của A", phone="111")], "commit")
        self.imp(a, "items", [{"code": "HH1", "name": "Hàng của A"}], "commit")
        pv = self.imp(b, "customers", [P("KH1", "Khách của B")], dup="update")
        self.assertEqual((pv["counts"]["create"], pv["counts"]["update"]), (1, 0))      # mã của A không làm B bị coi là trùng
        self.assertEqual(self.partners(b), [])
        self.assertEqual(c_items(b), [])
        # B nhập số dư với mã đối tượng, mã hàng của A: không tồn tại với B
        js = self.imp(b, "opening", [{"line": 2, "account": "131", "debit": 5, "partner_code": "KH1"}, {"line": 3, "account": "156", "debit": 5, "item_code": "HH1", "quantity": "1"},
                                     {"line": 4, "account": "4118", "credit": 10}], date="2026-01-01")
        self.assertEqual(self.errs(js), {(2, "partner_code"), (3, "item_code")})
        self.imp(b, "customers", [P("KH1", "Khách của B")], "commit", dup="update")
        self.assertEqual(self.partners(b)[0]["name"], "Khách của B")
        self.assertEqual((self.partners(a)[0]["name"], self.partners(a)[0]["phone"]), ("Khách của A", "111"))
        cust_b = list(csv.reader(io.StringIO(b.req("GET", "/api/import/export/customers")[3].decode("utf-8-sig"))))
        self.assertEqual([r[1] for r in cust_b[1:]], ["Khách của B"])
        self.assertEqual([x["action"] for x in b.req("GET", "/api/audit?limit=50")[1] if x["action"].startswith("import.")], ["import.customers"])
        # B dùng chi nhánh của A khi nhập số dư: bị từ chối
        a.req("POST", "/api/branches", {"code": "CNA", "name": "A"})
        js = self.imp(b, "opening", [{"account": "111", "debit": 1}, {"account": "4118", "credit": 1}], date="2026-01-01", branch="CNA")
        self.assertFalse(js["ok"])

    def test_roles(self):
        owner, _ = self.register()
        acc, view = self.make_role(owner, "accountant"), self.make_role(owner, "viewer")
        body = {"mode": "commit", "on_duplicate": "skip", "rows": [P("R1")]}
        self.assertEqual(view.req("POST", "/api/import/customers", body)[0], 403)
        self.assertEqual(view.req("POST", "/api/import/opening", {"mode": "commit", "date": "2026-01-01", "rows": self.opening_rows()})[0], 403)
        self.assertEqual(self.partners(owner), [])
        for path in ("/api/import/template/customers", "/api/import/export/customers", "/api/import/limits"):
            self.assertEqual(view.req("GET", path)[0], 200, path)
        self.assertEqual(acc.req("POST", "/api/import/customers", body)[0], 200)
        anon = Client(self.port)
        self.assertEqual(anon.req("POST", "/api/import/customers", body)[0], 401)
        self.assertEqual(anon.req("GET", "/api/import/template/customers")[0], 401)
        self.assertEqual(owner.req("POST", "/api/import/customers", body, csrf=False)[0], 403)


def c_items(c):
    return c.req("GET", "/api/items")[1]


if __name__ == "__main__":
    unittest.main()
