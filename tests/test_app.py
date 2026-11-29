"""Kiểm thử tích hợp: máy chủ thật chạy trong tiến trình, gọi qua HTTP.

Chạy:  python -m unittest tests.test_app -v   (từ thư mục gốc dự án)
"""
import http.client
import itertools
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from app import auth, db
from app.server import Limiter, make_server

PW = "Xanh-Dau-Bien#7391"
TEMP_PW = "Hoa-Sen-Doi#4826"
_seq = itertools.count(1)


class Client:
    def __init__(self, port):
        self.port, self.cookie = port, None

    def req(self, method, path, body=None, headers=None, csrf=True, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {}
        if csrf:
            h["X-Requested-With"] = "ketoan-web"
        if self.cookie:
            h["Cookie"] = f"ketoan_session={self.cookie}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = ctype
        h.update(headers or {})
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        sc = r.getheader("Set-Cookie")
        if sc and sc.startswith("ketoan_session="):
            self.cookie = sc.split(";")[0].split("=", 1)[1] or None
        try:
            js = json.loads(raw)
        except ValueError:
            js = None
        conn.close()
        return r.status, js, r, raw


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.dbpath = os.path.join(cls.tmp.name, "t.db")
        cls.srv = make_server(cls.dbpath, "127.0.0.1", 0, open_registration=True)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        self.srv.limiter = Limiter()

    def register(self, company="Công ty thử nghiệm", username=None):
        username = username or f"chu{next(_seq)}"
        c = Client(self.port)
        st, js, _, _ = c.req("POST", "/api/register", {
            "company": company, "tax_code": "0101234567", "address": "Hà Nội",
            "full_name": "Chủ doanh nghiệp", "username": username, "password": PW})
        self.assertEqual(st, 200, js)
        return c, username

    def partner(self, c, kind="customer", name="Khách hàng A"):
        st, js, _, _ = c.req("POST", "/api/partners", {"name": name, "kind": kind})
        self.assertEqual(st, 200, js)
        return js["id"]

    def sale(self, c, pid, amount=10_000_000, rate=10, date="2026-03-10", post=True, desc="Bán hàng"):
        return c.req("POST", "/api/vouchers", {
            "vtype": "sale", "date": date, "partner_id": pid, "description": desc, "settlement": "payable",
            "items": [{"description": "Hàng A", "credit_account": "511", "amount": amount, "vat_rate": rate}],
            "post": post})


class TestAccounting(Base):
    def test_sale_posts_balanced_entries_and_reports(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = self.sale(c, pid)
        self.assertEqual(st, 200, js)
        self.assertEqual(js["voucher"]["total"], 11_000_000)
        self.assertEqual(js["voucher"]["status"], "posted")
        e = {(x["account_code"], x["debit"], x["credit"]) for x in js["entries"]}
        self.assertEqual(e, {("131", 10_000_000, 0), ("511", 0, 10_000_000), ("131", 1_000_000, 0), ("33311", 0, 1_000_000)})
        q = "from=2026-01-01&to=2026-12-31"
        _, tb, _, _ = c.req("GET", f"/api/reports/trial?{q}")
        t = tb["totals"]
        self.assertEqual(t["close_d"], 11_000_000)
        self.assertEqual(t["close_c"], 11_000_000)
        self.assertEqual(t["pd"], t["pc"])
        _, lg, _, _ = c.req("GET", f"/api/reports/ledger?{q}&account=131")
        self.assertEqual((lg["close_d"], lg["close_c"]), (11_000_000, 0))
        self.assertEqual(lg["rows"][0]["contra"], "511")
        _, pb, _, _ = c.req("GET", f"/api/reports/partners?{q}&account=131")
        self.assertEqual(pb["rows"][0]["close_d"], 11_000_000)
        # kỳ trước ngày chứng từ: số dư đầu kỳ bằng 0, kỳ sau: toàn bộ chuyển thành dư đầu kỳ
        _, tb2, _, _ = c.req("GET", "/api/reports/trial?from=2026-04-01&to=2026-04-30")
        self.assertEqual(tb2["totals"]["open_d"], 11_000_000)
        self.assertEqual(tb2["totals"]["pd"], 0)

    def test_draft_not_in_reports_until_posted(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = self.sale(c, pid, post=False)
        self.assertEqual(js["voucher"]["status"], "draft")
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(tb["rows"], [])
        c.req("POST", f"/api/vouchers/{js['voucher']['id']}/post")
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertTrue(tb["rows"])

    def test_vat_rounding_half_up_per_line(self):
        c, _ = self.register()
        pid = self.partner(c, "supplier", "NCC A")
        for amount, rate, expect in ((1005, 8, 80), (1010, 5, 51), (999, 10, 100), (1000, 0, 0)):
            st, js, _, _ = c.req("POST", "/api/vouchers", {
                "vtype": "purchase", "date": "2026-03-01", "partner_id": pid, "settlement": "payable",
                "items": [{"description": "Hàng", "debit_account": "156", "amount": amount, "vat_rate": rate}], "post": True})
            self.assertEqual(st, 200, js)
            vat = sum(x["debit"] for x in js["entries"] if x["account_code"] == "1331")
            self.assertEqual(vat, expect, (amount, rate))

    def test_validation_rules(self):
        c, _ = self.register()
        pid = self.partner(c)
        base = {"vtype": "general", "date": "2026-03-01", "description": "x"}
        cases = [
            ({**base, "lines": [{"debit_account": "133", "credit_account": "511", "amount": 100}]}, "tổng hợp"),
            ({**base, "lines": [{"debit_account": "131", "credit_account": "511", "amount": 100}]}, "đối tượng"),
            ({**base, "lines": [{"debit_account": "111", "credit_account": "111", "amount": 100}]}, "trùng"),
            ({**base, "lines": [{"debit_account": "111", "credit_account": "511", "amount": 1.5}]}, "số nguyên"),
            ({**base, "lines": [{"debit_account": "111", "credit_account": "511", "amount": -5}]}, "giới hạn"),
            ({**base, "lines": [{"debit_account": "9999", "credit_account": "511", "amount": 5}]}, "không tồn tại"),
            ({**base, "date": "2026-13-45", "lines": [{"debit_account": "111", "credit_account": "511", "amount": 5}]}, "không hợp lệ"),
            ({"vtype": "opening", "date": "2026-01-01", "lines": [{"account": "111", "debit": 100}, {"account": "4118", "credit": 90}]}, "không cân"),
            ({"vtype": "sale", "date": "2026-03-01", "partner_id": pid, "items": [{"credit_account": "511", "amount": 100, "vat_rate": 7}]}, "thuế suất"),
            ({"vtype": "nope", "date": "2026-03-01", "lines": []}, "không hợp lệ"),
        ]
        for body, expect in cases:
            st, js, _, _ = c.req("POST", "/api/vouchers", body)
            self.assertEqual(st, 400, (body, js))
            self.assertIn(expect, js["error"], body)
        ok = {**base, "lines": [{"debit_account": "131", "credit_account": "511", "amount": 100, "partner_id": pid}]}
        self.assertEqual(c.req("POST", "/api/vouchers", ok)[0], 200)

    def test_opening_balance_balanced(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "opening", "date": "2025-12-31", "post": True,
            "lines": [{"account": "111", "debit": 5_000_000}, {"account": "131", "debit": 2_000_000, "partner_id": pid},
                      {"account": "4118", "credit": 7_000_000}]})
        self.assertEqual(st, 200, js)
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(tb["totals"]["open_d"], 7_000_000)
        self.assertEqual(tb["totals"]["open_c"], 7_000_000)
        _, dash, _, _ = c.req("GET", "/api/reports/dashboard?year=2026")
        self.assertEqual(dash["cash"], 5_000_000)
        self.assertEqual(dash["receivable"], 2_000_000)

    def test_lock_date_blocks_changes(self):
        c, _ = self.register()
        pid = self.partner(c)
        _, js, _, _ = self.sale(c, pid, date="2026-01-15")
        vid = js["voucher"]["id"]
        st, js2, _, _ = c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-01-31"}})
        self.assertEqual(st, 200, js2)
        self.assertEqual(self.sale(c, pid, date="2026-01-20")[0], 409)
        self.assertEqual(c.req("POST", f"/api/vouchers/{vid}/unpost")[0], 409)
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{vid}")[0], 409)
        self.assertEqual(self.sale(c, pid, date="2026-02-01")[0], 200)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": ""}})[0], 409)     # mở khóa phải qua yêu cầu mở khóa
        st, js3, _, _ = c.req("POST", "/api/settings/unlock-request",
                              {"new_lock_date": "", "reason": "Kiểm thử mở khóa sổ để bỏ ghi sổ chứng từ", "password": PW})
        self.assertEqual((st, js3["status"]), (200, "approved"), js3)
        self.assertEqual(c.req("POST", f"/api/vouchers/{vid}/unpost")[0], 200)

    def test_voucher_numbering_and_edit(self):
        c, _ = self.register()
        pid = self.partner(c)
        _, a, _, _ = self.sale(c, pid)
        _, b, _, _ = self.sale(c, pid)
        self.assertEqual(a["voucher"]["no"], "BH26-00001")
        self.assertEqual(b["voucher"]["no"], "BH26-00002")
        body = {"vtype": "sale", "date": "2026-03-10", "partner_id": pid, "settlement": "payable",
                "items": [{"description": "Sửa", "credit_account": "511", "amount": 2_000_000, "vat_rate": 10}]}
        st, js, _, _ = c.req("PUT", f"/api/vouchers/{a['voucher']['id']}", body)
        self.assertEqual(st, 200, js)
        self.assertEqual(js["voucher"]["total"], 2_200_000)
        self.assertEqual(js["voucher"]["no"], "BH26-00001")
        self.assertEqual(js["voucher"]["status"], "posted")
        self.assertEqual(len(js["entries"]), 4)

    def test_csv_export_neutralises_formulas(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "sale", "date": "2026-03-10", "partner_id": pid, "settlement": "payable", "post": True,
            "items": [{"description": "=HYPERLINK(\"http://x\")", "credit_account": "511", "amount": 100, "vat_rate": 10}]})
        self.assertEqual(st, 200, js)
        st, _, r, raw = c.req("GET", "/api/reports/journal?from=2026-01-01&to=2026-12-31&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        text = raw.decode("utf-8-sig")
        self.assertNotIn(",=HYPERLINK", text)
        self.assertIn("'=HYPERLINK", text)


class TestClosing(Base):
    def _setup(self):
        c, _ = self.register()
        pid = self.partner(c)
        self.sale(c, pid, amount=30_000_000, rate=10, date="2026-03-05")
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-03-20", "post": True,
              "lines": [{"description": "Giá vốn", "debit_account": "632", "credit_account": "156", "amount": 12_000_000}]})
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-03-21", "post": True,
              "lines": [{"description": "Chi quản lý", "debit_account": "6428", "credit_account": "111", "amount": 3_000_000}]})
        return c

    def test_closing_moves_result_to_retained_earnings(self):
        c = self._setup()
        q = "from=2026-01-01&to=2026-12-31"
        _, pv, _, _ = c.req("GET", f"/api/closing/preview?{q}")
        self.assertEqual(pv["profit"], 15_000_000)  # 30 tr - 12 tr - 3 tr
        st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual(st, 200, js)
        _, tb, _, _ = c.req("GET", f"/api/reports/trial?{q}")
        by = {r["code"]: r for r in tb["rows"]}
        for code in ("511", "632", "642"):
            self.assertEqual((by[code]["close_d"], by[code]["close_c"]), (0, 0), code)
        self.assertEqual(by["421"]["close_c"], 15_000_000)
        self.assertEqual((by["911"]["close_d"], by["911"]["close_c"]), (0, 0))
        self.assertEqual(tb["totals"]["close_d"], tb["totals"]["close_c"])
        # lập lại cho cùng kỳ thì thay chứng từ cũ, không nhân đôi
        st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual((st, js["replaced"]), (200, 1))
        _, tb2, _, _ = c.req("GET", f"/api/reports/trial?{q}")
        self.assertEqual({r["code"]: r["close_c"] for r in tb2["rows"]}["421"], 15_000_000)
        _, dash, _, _ = c.req("GET", "/api/reports/dashboard?year=2026")
        self.assertEqual((dash["revenue"], dash["expense"]), (30_000_000, 15_000_000))  # số liệu không về 0 sau kết chuyển

    def test_closing_loss_and_empty_and_lock(self):
        c, _ = self.register()
        st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual(st, 400)
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-02-01", "post": True,
              "lines": [{"debit_account": "6428", "credit_account": "111", "amount": 500}]})
        _, pv, _, _ = c.req("GET", "/api/closing/preview?from=2026-01-01&to=2026-12-31")
        self.assertEqual(pv["profit"], -500)
        self.assertEqual(pv["lines"][-1]["debit_account"], "4212")
        c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-12-31"}})
        self.assertEqual(c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})[0], 409)


class TestInventory(Base):
    def _setup(self):
        c, _ = self.register()
        st, js, _, _ = c.req("POST", "/api/items", {"name": "Hàng A", "unit": "cái", "inv_account": "156"})
        self.assertEqual(st, 200, js)
        iid = js["id"]
        kh, ncc = self.partner(c), self.partner(c, "supplier", "NCC A")
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "opening", "date": "2026-01-01", "post": True,
            "lines": [{"account": "156", "debit": 1_000_000, "item_id": iid, "quantity": 100}, {"account": "4118", "credit": 1_000_000}]})
        self.assertEqual(st, 200, js)
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "purchase", "date": "2026-03-02", "partner_id": ncc, "settlement": "payable", "post": True,
            "items": [{"description": "Nhập", "debit_account": "156", "amount": 600_000, "vat_rate": 10, "item_id": iid, "quantity": 50}]})
        self.assertEqual(st, 200, js)
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "sale", "date": "2026-03-15", "partner_id": kh, "settlement": "payable", "post": True,
            "items": [{"description": "Bán", "credit_account": "511", "amount": 2_400_000, "vat_rate": 10, "item_id": iid, "quantity": 120}]})
        self.assertEqual(st, 200, js)
        return c, iid, kh

    def test_weighted_average_costing_and_cogs_voucher(self):
        c, iid, _ = self._setup()
        _, s, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-03&to_month=2026-03")
        r = s["rows"][0]
        self.assertEqual((r["open_q"], r["open_v"], r["in_q"], r["in_v"], r["out_q"], r["out_v"], r["close_q"], r["close_v"]),
                         (100, 1_000_000, 50, 600_000, 120, 1_280_000, 30, 320_000))
        self.assertEqual(s["pending"][0]["month"], "2026-03")      # giá vốn chưa được ghi sổ
        self.assertEqual(s["gl_check"][0]["diff"], 1_280_000)       # sổ cái 156 chưa giảm
        st, js, _, _ = c.req("POST", "/api/inventory/costing", {"from_month": "2026-03", "to_month": "2026-03"})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["months"][0]["total"], 1_280_000)
        _, s, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-03&to_month=2026-03")
        self.assertEqual(s["pending"], [])
        self.assertEqual(s["gl_check"][0]["diff"], 0)               # kho khớp sổ cái
        _, lg, _, _ = c.req("GET", "/api/reports/ledger?from=2026-01-01&to=2026-12-31&account=632")
        self.assertEqual((lg["close_d"], lg["rows"][0]["contra"]), (1_280_000, "156"))
        # tính lại cho cùng kỳ thì thay chứng từ cũ, không nhân đôi giá vốn
        st, js, _, _ = c.req("POST", "/api/inventory/costing", {"from_month": "2026-03", "to_month": "2026-03"})
        self.assertEqual((st, js["replaced"]), (200, 1))
        _, lg, _, _ = c.req("GET", "/api/reports/ledger?from=2026-01-01&to=2026-12-31&account=632")
        self.assertEqual(lg["close_d"], 1_280_000)
        _, card, _, _ = c.req("GET", f"/api/inventory/card?item={iid}&from_month=2026-03&to_month=2026-03")
        self.assertEqual([x["balance_q"] for x in card["rows"]], [150, 30])

    def test_rounding_half_up_and_issue_all(self):
        from app import inventory
        raw = lambda out: {"2026-01": {"in_q": 3000, "in_v": 100, "out_q": out}}
        self.assertEqual(inventory._series(raw(1000))["2026-01"]["out_v"], 33)
        self.assertEqual(inventory._series(raw(2000))["2026-01"]["out_v"], 67)
        s = inventory._series(raw(3000))["2026-01"]
        self.assertEqual((s["out_v"], s["close_v"]), (100, 0))     # xuất hết thì lấy trọn giá trị, không dư lẻ

    def test_negative_stock_blocks_costing(self):
        c, iid, kh = self._setup()
        c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-04-10", "partner_id": kh, "settlement": "payable", "post": True,
              "items": [{"credit_account": "511", "amount": 1_000_000, "vat_rate": 10, "item_id": iid, "quantity": 40}]})
        st, js, _, _ = c.req("POST", "/api/inventory/costing", {"from_month": "2026-03", "to_month": "2026-04"})
        self.assertEqual(st, 400)
        self.assertIn("HH0001", js["error"])
        _, s, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-04&to_month=2026-04")
        self.assertTrue(s["negative"])

    def test_item_validation_and_isolation(self):
        c, iid, kh = self._setup()
        base = {"vtype": "purchase", "date": "2026-03-03", "partner_id": self.partner(c, "supplier", "NCC B"), "settlement": "payable"}
        cases = [
            ({"debit_account": "152", "amount": 100, "item_id": iid, "quantity": 1}, "nhập vào TK 156"),
            ({"debit_account": "156", "amount": 100, "item_id": iid, "quantity": 0}, "lớn hơn 0"),
            ({"debit_account": "156", "amount": 100, "item_id": iid, "quantity": 0.0005}, "3 chữ số"),
            ({"debit_account": "156", "amount": 100, "item_id": iid}, "không được để trống"),
            ({"debit_account": "156", "amount": 100, "item_id": 99999, "quantity": 1}, "không tồn tại"),
        ]
        for row, expect in cases:
            st, js, _, _ = c.req("POST", "/api/vouchers", {**base, "items": [{"description": "x", "vat_rate": 10, **row}]})
            self.assertEqual(st, 400, row)
            self.assertIn(expect, js["error"], row)
        other, _ = self.register("Công ty khác")
        st, js, _, _ = other.req("POST", "/api/vouchers", {
            "vtype": "purchase", "date": "2026-03-03", "settlement": "cash",
            "items": [{"debit_account": "156", "amount": 100, "vat_rate": 10, "item_id": iid, "quantity": 1}]})
        self.assertEqual(st, 400)
        self.assertEqual(other.req("GET", "/api/items")[1], [])
        st, js, _, _ = c.req("POST", "/api/items", {"name": "Sai kho", "inv_account": "511"})
        self.assertEqual(st, 400)

    def test_edit_unpost_delete_update_stock(self):
        c, iid, _ = self._setup()
        q = "from_month=2026-03&to_month=2026-03"
        _, v, _, _ = c.req("GET", "/api/vouchers?vtype=purchase")
        pid = v[0]["id"]
        _, got, _, _ = c.req("GET", f"/api/vouchers/{pid}")
        body = {**got["meta"], "items": [{**got["meta"]["items"][0], "quantity": 60, "amount": 720_000}]}
        self.assertEqual(c.req("PUT", f"/api/vouchers/{pid}", body)[0], 200)
        self.assertEqual(c.req("GET", f"/api/inventory/summary?{q}")[1]["rows"][0]["in_q"], 60)
        c.req("POST", f"/api/vouchers/{pid}/unpost")
        self.assertEqual(c.req("GET", f"/api/inventory/summary?{q}")[1]["rows"][0]["in_q"], 0)
        c.req("POST", f"/api/vouchers/{pid}/post")
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{pid}")[0], 200)
        self.assertEqual(c.req("GET", f"/api/inventory/summary?{q}")[1]["rows"][0]["in_q"], 0)

    def test_month_range_is_capped(self):
        c, _, _ = self._setup()
        st, js, _, _ = c.req("POST", "/api/inventory/costing", {"from_month": "0001-01", "to_month": "9999-12"})
        self.assertEqual(st, 400)
        self.assertIn("120 tháng", js["error"])
        st, js, _, _ = c.req("POST", "/api/assets/depreciation", {"from_month": "2000-01", "to_month": "2100-12"})
        self.assertEqual(st, 400)

    def test_costing_respects_lock_date(self):
        c, _, _ = self._setup()
        c.req("POST", "/api/inventory/costing", {"from_month": "2026-03", "to_month": "2026-03"})
        c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-03-31"}})
        self.assertEqual(c.req("POST", "/api/inventory/costing", {"from_month": "2026-03", "to_month": "2026-03"})[0], 409)


class TestAssets(Base):
    ASSET = {"code": "TS001", "name": "Máy chủ", "cost": 120_000_000, "salvage": 0, "life_months": 36,
             "start_month": "2026-01", "asset_account": "211", "accum_account": "2141", "expense_account": "6424"}

    def _setup(self):
        c, _ = self.register()
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2025-12-31", "post": True,
                             "lines": [{"account": "211", "debit": 120_000_000}, {"account": "4118", "credit": 120_000_000}]})
        self.assertEqual(st, 200, js)
        st, js, _, _ = c.req("POST", "/api/assets", self.ASSET)
        self.assertEqual(st, 200, js)
        return c, js["id"]

    def test_straight_line_schedule_remainder_in_last_month(self):
        from app import assets
        a = {**self.ASSET, "cost": 120_000_000, "salvage": 0, "life_months": 36, "start_month": "2026-01", "disposed_month": None}
        months = [f"{2026 + i // 12}-{i % 12 + 1:02d}" for i in range(40)]
        amounts = [assets.monthly_amount(a, m) for m in months]
        self.assertEqual(amounts[0], 3_333_333)
        self.assertEqual(amounts[35], 3_333_345)          # tháng cuối bù phần dư làm tròn
        self.assertEqual(amounts[36], 0)
        self.assertEqual(sum(amounts), 120_000_000)        # tổng khấu hao đúng bằng nguyên giá
        self.assertEqual(assets.accumulated(a, "2026-03"), 9_999_999)
        self.assertEqual(assets.accumulated(a, "2030-01"), 120_000_000)
        self.assertEqual(assets.accumulated({**a, "salvage": 20_000_000}, "2030-01"), 100_000_000)

    def test_depreciation_vouchers_reconcile_with_ledger(self):
        c, _ = self._setup()
        st, js, _, _ = c.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-03"})
        self.assertEqual(st, 200, js)
        self.assertEqual([x["total"] for x in js["months"]], [3_333_333] * 3)
        _, sch, _, _ = c.req("GET", "/api/assets?month=2026-03")
        self.assertEqual((sch["totals"]["accumulated"], sch["totals"]["remaining"]), (9_999_999, 110_000_001))
        self.assertTrue(all(g["diff"] == 0 for g in sch["gl_check"]), sch["gl_check"])
        # lập lại cho cùng kỳ thì thay chứng từ cũ, chi phí không nhân đôi
        st, js, _, _ = c.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-03"})
        self.assertEqual((st, js["replaced"]), (200, 3))
        _, lg, _, _ = c.req("GET", "/api/reports/ledger?from=2026-01-01&to=2026-12-31&account=642")
        self.assertEqual(lg["close_d"], 9_999_999)
        _, sch, _, _ = c.req("GET", "/api/assets?month=2026-04")   # chưa lập khấu hao tháng 4: sổ tài sản lệch sổ cái
        self.assertEqual([g["diff"] for g in sch["gl_check"] if g["kind"] == "Hao mòn lũy kế"], [-3_333_333])

    def test_disposal_stops_depreciation(self):
        c, aid = self._setup()
        self.assertEqual(c.req("PUT", f"/api/assets/{aid}", {**self.ASSET, "disposed_month": "2026-03"})[0], 200)
        st, js, _, _ = c.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-05"})
        self.assertEqual([x["month"] for x in js["months"]], ["2026-01", "2026-02"])
        _, sch, _, _ = c.req("GET", "/api/assets?month=2026-05")
        self.assertEqual(sch["totals"]["cost"], 0)  # tài sản đã thanh lý không tính vào tổng

    def test_asset_validation_lock_and_roles(self):
        c, _ = self._setup()
        bad = [({**self.ASSET, "code": "TS2", "salvage": 120_000_000}, "nhỏ hơn nguyên giá"),
               ({**self.ASSET, "code": "TS2", "expense_account": "111"}, "chi phí khấu hao không hợp lệ"),
               ({**self.ASSET, "code": "TS2", "accum_account": "211"}, "hao mòn không hợp lệ"),
               ({**self.ASSET, "code": "TS2", "asset_account": "214"}, "nguyên giá không hợp lệ"),
               ({**self.ASSET, "code": "TS2", "life_months": 0}, "giới hạn"),
               ({**self.ASSET, "code": "TS2", "start_month": "2026-13"}, "không hợp lệ"),
               ({**self.ASSET, "code": "TS2", "cost": 1.5}, "số nguyên")]
        for body, expect in bad:
            st, js, _, _ = c.req("POST", "/api/assets", body)
            self.assertEqual(st, 400, body)
            self.assertIn(expect, js["error"], body)
        self.assertEqual(c.req("POST", "/api/assets", self.ASSET)[0], 409)  # trùng mã
        c.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-01"})
        c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-01-31"}})
        self.assertEqual(c.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-02"})[0], 409)
        other, _ = self.register("Công ty khác")
        self.assertEqual(other.req("GET", "/api/assets?month=2026-03")[1]["rows"], [])


class TestChartOfAccounts(Base):
    def test_chart_matches_appendix_ii_counts(self):
        c, _ = self.register()
        _, accts, _, _ = c.req("GET", "/api/accounts")
        by = {a["code"]: a for a in accts}

        def depth(code):
            n = 0
            while code:
                n += 1
                code = by[code]["parent_code"]
            return n
        counts = {}
        for a in accts:
            counts[depth(a["code"])] = counts.get(depth(a["code"]), 0) + 1
        self.assertEqual(counts, {1: 71, 2: 101, 3: 10, 4: 2})   # đúng số tài khoản đọc được từ Phụ lục II
        self.assertTrue(by["111"]["postable"] and not by["133"]["postable"] and not by["421"]["postable"])
        self.assertTrue(by["4212"]["postable"] and by["82111"]["postable"] and not by["8211"]["postable"])
        self.assertEqual(by["112"]["name"], "Tiền gửi không kỳ hạn")
        self.assertIn("131", {a["code"] for a in accts if a["tracks_partner"]})
        for gone in ("1111", "1121", "161", "441", "466", "611", "631"):   # không có trong danh mục Thông tư 99
            self.assertNotIn(gone, by)


class TestStatements(Base):
    Q = "from=2026-01-01&to=2026-12-31"

    def _scenario(self):
        c, _ = self.register()
        kh, ncc = self.partner(c), self.partner(c, "supplier", "NCC A")
        v = lambda body: self.assertEqual(c.req("POST", "/api/vouchers", {**body, "post": True})[0], 200, body)
        v({"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "111", "debit": 50_000_000}, {"account": "112", "debit": 100_000_000},
            {"account": "211", "debit": 120_000_000}, {"account": "4118", "credit": 270_000_000}]})
        v({"vtype": "purchase", "date": "2026-02-10", "partner_id": ncc, "settlement": "payable",
           "items": [{"description": "Hàng", "debit_account": "156", "amount": 20_000_000, "vat_rate": 8}]})
        v({"vtype": "sale", "date": "2026-03-05", "partner_id": kh, "settlement": "payable",
           "items": [{"description": "Bán", "credit_account": "511", "amount": 30_000_000, "vat_rate": 10}]})
        v({"vtype": "cash_receipt", "date": "2026-03-20", "lines": [{"description": "Thu nợ", "credit_account": "131", "amount": 10_000_000, "partner_id": kh}]})
        v({"vtype": "bank_payment", "date": "2026-03-25", "lines": [{"description": "Trả NCC", "debit_account": "331", "amount": 5_000_000, "partner_id": ncc}]})
        v({"vtype": "general", "date": "2026-03-31", "lines": [{"description": "Giá vốn", "debit_account": "632", "credit_account": "156", "amount": 15_000_000}]})
        v({"vtype": "general", "date": "2026-03-21", "lines": [{"description": "Chi quản lý", "debit_account": "6428", "credit_account": "111", "amount": 3_000_000}]})
        v({"vtype": "bank_receipt", "date": "2026-04-03", "lines": [{"description": "Lãi tiền gửi", "credit_account": "515", "amount": 300_000}]})
        v({"vtype": "general", "date": "2026-12-31", "lines": [{"description": "Thuế TNDN", "debit_account": "82111", "credit_account": "3334", "amount": 2_000_000}]})
        return c

    def _b01(self, c):
        st, d, _, _ = c.req("GET", "/api/statements/b01?as_of=2026-12-31")
        self.assertEqual(st, 200, d)
        return d, {r["code"]: r for r in d["rows"] if r["code"]}

    def test_b01_values_balance_and_warnings(self):
        c = self._scenario()
        d, r = self._b01(c)
        cur = {k: v["cur"] for k, v in r.items()}
        self.assertEqual(cur["111"], 152_300_000)     # 111: 57 tr + 112: 95,3 tr
        self.assertEqual(cur["131"], 23_000_000)      # 33 tr - 10 tr
        self.assertEqual(cur["141"], 5_000_000)       # 20 tr - 15 tr giá vốn
        self.assertEqual(cur["162"], 1_600_000)       # thuế GTGT đầu vào 8 %
        self.assertEqual(cur["222"], 120_000_000)
        self.assertEqual(cur["100"], 181_900_000)
        self.assertEqual(cur["280"], 301_900_000)
        self.assertEqual(cur["311"], 16_600_000)      # 21,6 tr - 5 tr
        self.assertEqual(cur["314"], 5_000_000)       # thuế GTGT đầu ra 3 tr + thuế TNDN 2 tr
        self.assertEqual(cur["300"], 21_600_000)
        self.assertEqual(cur["414"], 270_000_000)
        self.assertEqual(cur["420b"], 10_300_000)     # lãi chưa kết chuyển: 30 + 0,3 - 15 - 3 - 2
        self.assertEqual(cur["440"], 301_900_000)
        self.assertTrue(d["checks"][0]["ok"], d["checks"])
        self.assertEqual(d["unmapped"], [])
        self.assertTrue(any("chưa kết chuyển" in w for w in d["warnings"]))
        self.assertTrue(all(v["prev"] == 0 for k, v in r.items() if v["prev"] is not None))  # số đầu năm: chưa có số dư
        self.assertEqual(r["100"]["name"], "A - TÀI SẢN NGẮN HẠN")

    def test_b01_same_after_closing_and_no_unclosed_warning(self):
        c = self._scenario()
        before, _ = self._b01(c)
        st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual(st, 200, js)
        d, r = self._b01(c)
        self.assertEqual((r["420b"]["cur"], r["280"]["cur"], r["440"]["cur"]), (10_300_000, 301_900_000, 301_900_000))
        self.assertTrue(d["checks"][0]["ok"])
        self.assertFalse(any("chưa kết chuyển" in w for w in d["warnings"]))

    def test_b01_opening_column_uses_prior_year_end(self):
        c = self._scenario()
        _, d, _, _ = c.req("GET", "/api/statements/b01?as_of=2027-06-30")
        r = {x["code"]: x for x in d["rows"] if x["code"]}
        self.assertEqual(r["280"]["prev"], 301_900_000)   # số đầu năm 2027 = số cuối 31/12/2026
        self.assertEqual(r["280"]["cur"], 301_900_000)
        self.assertEqual(d["prev_as_of"], "2026-12-31")

    def test_b02_values_independent_of_closing(self):
        c = self._scenario()
        want = {"01": 30_000_000, "02": 0, "10": 30_000_000, "11": 15_000_000, "20": 15_000_000, "21": 0, "22": 300_000,
                "23": 0, "25": 0, "26": 3_000_000, "30": 12_300_000, "31": 0, "32": 0, "40": 0, "50": 12_300_000,
                "51": 2_000_000, "52": 0, "60": 10_300_000}
        for step in ("trước", "sau"):
            st, d, _, _ = c.req("GET", f"/api/statements/b02?{self.Q}")
            self.assertEqual(st, 200, d)
            got = {r["code"]: r["cur"] for r in d["rows"]}
            for k, v in want.items():
                self.assertEqual(got[k], v, (step, k))
            self.assertEqual(d["unmapped"], [])
            self.assertEqual({u["code"] for u in d["unsupported"]}, {"70", "71"})
            if step == "trước":
                c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})   # kết chuyển không đổi báo cáo

    def test_b02_discount_returns_and_prior_year(self):
        c, _ = self.register()
        kh = self.partner(c)
        c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2025-05-01", "partner_id": kh, "settlement": "payable", "post": True,
              "items": [{"credit_account": "511", "amount": 8_000_000, "vat_rate": 10}]})
        self.sale(c, kh, amount=20_000_000, rate=10, date="2026-05-01")
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-05-10", "post": True, "partner_id": kh,
              "lines": [{"description": "Chiết khấu", "debit_account": "521", "credit_account": "131", "amount": 1_500_000, "partner_id": kh}]})
        _, d, _, _ = c.req("GET", f"/api/statements/b02?{self.Q}")
        r = {x["code"]: x for x in d["rows"]}
        self.assertEqual((r["01"]["cur"], r["02"]["cur"], r["10"]["cur"]), (20_000_000, 1_500_000, 18_500_000))
        self.assertEqual((r["01"]["prev"], r["10"]["prev"]), (8_000_000, 8_000_000))   # cột kỳ trước: cùng kỳ năm 2025
        self.assertEqual((d["prev_from"], d["prev_to"]), ("2025-01-01", "2025-12-31"))
        # sau kết chuyển (521 kết chuyển thẳng sang 911) số liệu vẫn không đổi
        c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        _, d2, _, _ = c.req("GET", f"/api/statements/b02?{self.Q}")
        self.assertEqual({x["code"]: x["cur"] for x in d2["rows"]}["10"], 18_500_000)

    def test_unmapped_account_breaks_balance_check(self):
        c = self._scenario()
        self.assertEqual(c.req("POST", "/api/accounts", {"code": "190", "name": "Tài khoản thử", "normal_side": "D"})[0], 200)
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-06-01", "post": True,
              "lines": [{"debit_account": "190", "credit_account": "4118", "amount": 1_000_000}]})
        d, _ = self._b01(c)
        self.assertEqual([u["code"] for u in d["unmapped"]], ["190"])
        self.assertFalse(d["checks"][0]["ok"])

    def test_production_costs_not_closed_and_flagged(self):
        c, _ = self.register()
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-02-01", "post": True,
              "lines": [{"debit_account": "6271", "credit_account": "111", "amount": 700_000}]})
        _, pv, _, _ = c.req("GET", "/api/closing/preview?from=2026-01-01&to=2026-12-31")
        self.assertEqual((pv["lines"], pv["skipped"][0]["code"]), ([], "6271"))
        _, d, _, _ = c.req("GET", f"/api/statements/b02?{self.Q}")
        self.assertEqual([u["code"] for u in d["unmapped"]], ["6271"])   # chi phí sản xuất chưa vào giá thành bị báo rõ

    def test_statement_csv_validation_and_access(self):
        c = self._scenario()
        st, _, r, raw = c.req("GET", "/api/statements/b01?as_of=2026-12-31&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        text = raw.decode("utf-8-sig")
        self.assertIn("TỔNG CỘNG TÀI SẢN", text)
        self.assertIn("301900000", text)
        self.assertEqual(c.req("GET", "/api/statements/b01?as_of=2026-02-30")[0], 400)
        self.assertEqual(c.req("GET", "/api/statements/b02?from=2026-12-31&to=2026-01-01")[0], 400)
        self.assertEqual(c.req("GET", "/api/statements/b99")[0], 404)
        self.assertEqual(Client(self.port).req("GET", "/api/statements/b01")[0], 401)
        other, _ = self.register("Công ty khác")   # doanh nghiệp khác không thấy số liệu
        _, d, _, _ = other.req("GET", "/api/statements/b01?as_of=2026-12-31")
        self.assertEqual({x["code"]: x["cur"] for x in d["rows"] if x["code"]}["280"], 0)


class TestSecurity(Base):
    def test_cookie_flags_and_logout(self):
        c = Client(self.port)
        _, _, r, _ = c.req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "cookie1", "password": PW})
        sc = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        self.assertEqual(c.req("GET", "/api/me")[0], 200)
        self.assertEqual(c.req("POST", "/api/logout")[0], 200)
        self.assertEqual(c.req("GET", "/api/me")[0], 401)

    def test_requires_authentication(self):
        c = Client(self.port)
        for path in ("/api/me", "/api/vouchers", "/api/accounts", "/api/reports/trial", "/api/users", "/api/audit"):
            self.assertEqual(c.req("GET", path)[0], 401, path)
        c.cookie = "gia-mao-khong-hop-le"
        self.assertEqual(c.req("GET", "/api/me")[0], 401)

    def test_csrf_protection(self):
        c, _ = self.register()
        body = {"name": "X", "kind": "customer"}
        self.assertEqual(c.req("POST", "/api/partners", body, csrf=False)[0], 403)
        self.assertEqual(c.req("POST", "/api/partners", body, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(c.req("POST", "/api/partners", body, headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)

    def test_password_policy(self):
        for pw in ("ngan", "khongcochuhoa123", "KHONGCOCHUTHUONG123", "Abcdefghijkl", "Username#2026aa"):
            c = Client(self.port)
            st, js, _, _ = c.req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "username", "password": pw})
            self.assertEqual(st, 400, pw)
        self.assertEqual(Client(self.port).req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "pwok1", "password": PW})[0], 200)

    def test_login_lockout_and_generic_errors(self):
        _, user = self.register()
        c = Client(self.port)
        st, js, _, _ = c.req("POST", "/api/login", {"username": user, "password": "sai-mat-khau"})
        self.assertEqual(st, 401)
        st2, js2, _, _ = c.req("POST", "/api/login", {"username": "khong-ton-tai", "password": "sai-mat-khau"})
        self.assertEqual((st2, js2["error"]), (401, js["error"]))  # không lộ tài khoản có tồn tại hay không
        for _ in range(4):
            c.req("POST", "/api/login", {"username": user, "password": "sai-mat-khau"})
        st, _, _, _ = c.req("POST", "/api/login", {"username": user, "password": PW})
        self.assertEqual(st, 429)  # đã khoá, kể cả khi nhập đúng

    def test_tenant_isolation(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        pid_a = self.partner(a)
        _, js, _, _ = self.sale(a, pid_a)
        vid = js["voucher"]["id"]
        self.assertEqual(b.req("GET", f"/api/vouchers/{vid}")[0], 404)
        self.assertEqual(b.req("DELETE", f"/api/vouchers/{vid}")[0], 404)
        self.assertEqual(b.req("POST", f"/api/vouchers/{vid}/unpost")[0], 404)
        st, js2, _, _ = b.req("POST", "/api/vouchers", {
            "vtype": "sale", "date": "2026-03-10", "partner_id": pid_a, "settlement": "payable",
            "items": [{"credit_account": "511", "amount": 100, "vat_rate": 10}]})
        self.assertEqual(st, 400)  # đối tượng của doanh nghiệp khác không dùng được
        self.assertEqual(b.req("GET", "/api/vouchers?vtype=sale")[1], [])
        self.assertEqual(b.req("GET", "/api/partners")[1], [])
        _, tb, _, _ = b.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(tb["rows"], [])
        self.assertEqual(b.req("PUT", f"/api/partners/{pid_a}", {"name": "chiếm", "kind": "customer"})[0], 404)
        _, audit_b, _, _ = b.req("GET", "/api/audit")
        self.assertNotIn("voucher.create", {x["action"] for x in audit_b})

    def test_roles_and_forced_password_change(self):
        owner, _ = self.register()
        n = next(_seq)
        for role in ("accountant", "viewer"):
            st, js, _, _ = owner.req("POST", "/api/users", {"username": f"{role}{n}", "full_name": role, "role": role, "password": TEMP_PW})
            self.assertEqual(st, 200, js)
        acc, view = Client(self.port), Client(self.port)
        for cl, role in ((acc, "accountant"), (view, "viewer")):
            st, js, _, _ = cl.req("POST", "/api/login", {"username": f"{role}{n}", "password": TEMP_PW})
            self.assertEqual(st, 200, js)
            self.assertTrue(js["user"]["must_change_pw"])
            self.assertEqual(cl.req("GET", "/api/vouchers")[0], 403)  # phải đổi mật khẩu trước
            st, js, _, _ = cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})
            self.assertEqual(st, 200, js)
        self.assertEqual(view.req("GET", "/api/vouchers")[0], 200)
        self.assertEqual(view.req("POST", "/api/partners", {"name": "X", "kind": "customer"})[0], 403)
        self.assertEqual(view.req("GET", "/api/users")[0], 403)
        self.assertEqual(view.req("GET", "/api/audit")[0], 403)
        self.assertEqual(acc.req("POST", "/api/partners", {"name": "X", "kind": "customer"})[0], 200)
        self.assertEqual(acc.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-01-31"}})[0], 403)
        self.assertEqual(acc.req("POST", "/api/accounts", {"code": "1112", "name": "x", "normal_side": "D"})[0], 403)
        self.assertEqual(acc.req("GET", "/api/users")[0], 403)
        # chủ sở hữu khoá người dùng: phiên cũ bị thu hồi ngay
        _, users, _, _ = owner.req("GET", "/api/users")
        uid = next(u["id"] for u in users if u["username"] == f"accountant{n}")
        self.assertEqual(owner.req("PUT", f"/api/users/{uid}", {"active": False})[0], 200)
        self.assertEqual(acc.req("GET", "/api/me")[0], 401)

    def test_owner_cannot_edit_self(self):
        owner, name = self.register()
        _, me, _, _ = owner.req("GET", "/api/me")
        self.assertEqual(owner.req("PUT", f"/api/users/{me['user']['id']}", {"role": "viewer"})[0], 400)

    def test_totp_flow_and_replay_protection(self):
        owner, user = self.register()
        _, js, _, _ = owner.req("POST", "/api/me/totp/setup", {"password": PW})
        secret = js["secret"]
        self.assertEqual(owner.req("POST", "/api/me/totp/enable", {"code": "000000", "password": PW})[0], 400)
        self.assertEqual(owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})[0], 200)
        c = Client(self.port)
        st, js, _, _ = c.req("POST", "/api/login", {"username": user, "password": PW})
        self.assertEqual((st, js["error"]), (401, "otp_required"))
        self.assertEqual(c.req("POST", "/api/login", {"username": user, "password": PW, "otp": "000000"})[0], 401)
        nxt = auth.totp_now(secret, at=time.time() + 30)  # mã của bước kế tiếp (nằm trong dung sai ±1 bước)
        self.assertEqual(c.req("POST", "/api/login", {"username": user, "password": PW, "otp": nxt})[0], 200)
        c2 = Client(self.port)
        self.assertEqual(c2.req("POST", "/api/login", {"username": user, "password": PW, "otp": nxt})[0], 401)  # dùng lại mã

    def test_session_idle_timeout(self):
        c, _ = self.register()
        self.assertEqual(c.req("GET", "/api/me")[0], 200)
        conn = db.connect(self.dbpath)
        conn.execute("UPDATE sessions SET last_seen = last_seen - ?", (auth.SESSION_IDLE_SECS + 60,))
        conn.close()
        self.assertEqual(c.req("GET", "/api/me")[0], 401)

    def test_password_change_revokes_other_sessions(self):
        c1, user = self.register()
        c2 = Client(self.port)
        self.assertEqual(c2.req("POST", "/api/login", {"username": user, "password": PW})[0], 200)
        st, _, _, _ = c1.req("POST", "/api/me/password", {"old_password": PW, "new_password": PW + "y"})
        self.assertEqual(st, 200)
        self.assertEqual(c1.req("GET", "/api/me")[0], 200)
        self.assertEqual(c2.req("GET", "/api/me")[0], 401)

    def test_audit_log_append_only_and_hash_chain(self):
        c, _ = self.register()
        pid = self.partner(c)
        self.sale(c, pid)
        _, v, _, _ = c.req("GET", "/api/audit/verify")
        self.assertTrue(v["ok"])
        self.assertGreaterEqual(v["checked"], 3)
        conn = db.connect(self.dbpath)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("UPDATE audit_log SET detail='sua'")
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute("DELETE FROM audit_log")
            # kẻ có quyền ghi tệp gỡ trigger rồi sửa: chuỗi băm phải phát hiện
            conn.execute("DROP TRIGGER audit_no_update")
            conn.execute("UPDATE audit_log SET detail='da bi sua' WHERE id=(SELECT MIN(id) FROM audit_log WHERE action='voucher.create')")
        finally:
            conn.close()
        _, v, _, _ = c.req("GET", "/api/audit/verify")
        self.assertFalse(v["ok"])
        # khôi phục trigger cho các test khác dùng chung CSDL
        conn = db.connect(self.dbpath)
        conn.executescript(db.SCHEMA)
        conn.close()

    def test_audit_has_no_secrets(self):
        c, user = self.register()
        c.req("POST", "/api/me/password", {"old_password": PW, "new_password": PW + "z"})
        _, rows, _, _ = c.req("GET", "/api/audit")
        blob = json.dumps(rows, ensure_ascii=False)
        self.assertNotIn(PW, blob)

    def test_security_headers_and_static_traversal(self):
        c = Client(self.port)
        st, _, r, raw = c.req("GET", "/")
        self.assertEqual(st, 200)
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn(b"<script>", raw.lower().replace(b'<script src="/app.js">', b""))
        _, _, r, _ = c.req("GET", "/api/health")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        for bad in ("/../server.py", "/..%2fserver.py", "/%2e%2e/db.py", "/static/../db.py", "/..\\server.py"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", bad)
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 404, bad)
            self.assertNotIn(b"import", body)
            conn.close()

    def test_input_hardening(self):
        c, _ = self.register()
        # sai Content-Type
        self.assertEqual(c.req("POST", "/api/partners", {"name": "X", "kind": "customer"}, ctype="text/plain")[0], 415)
        # JSON hỏng
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/partners", body=b"{khong phai json", headers={
            "Content-Type": "application/json", "X-Requested-With": "ketoan-web", "Cookie": f"ketoan_session={c.cookie}"})
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()
        # thân yêu cầu quá lớn bị từ chối trước khi đọc
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/partners")
        for k, v in {"Content-Type": "application/json", "X-Requested-With": "ketoan-web", "Content-Length": str(3 * 1024 * 1024),
                     "Cookie": f"ketoan_session={c.cookie}"}.items():
            conn.putheader(k, v)
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()
        # SQL injection và XSS chỉ là chuỗi dữ liệu, không làm đổi hành vi
        st, js, _, _ = c.req("POST", "/api/partners", {"name": "'; DROP TABLE partners;--<script>alert(1)</script>", "kind": "customer"})
        self.assertEqual(st, 200)
        _, rows, _, _ = c.req("GET", "/api/partners?q=%27%3B%20DROP")
        self.assertEqual(len(rows), 1)
        self.assertEqual(c.req("GET", "/api/partners?q=%25")[0], 200)
        self.assertEqual(c.req("GET", "/api/vouchers?limit=abc")[0], 400)
        self.assertEqual(c.req("GET", "/api/reports/ledger?account=1%27%20OR%20%271%27=%271")[0], 400)
        self.assertEqual(c.req("GET", "/api/reports/ledger?account=1%27OR1")[0], 404)

    def test_registration_rate_limit_counts_only_successes(self):
        for i in range(8):  # nhập sai nhiều lần không làm cạn hạn mức
            Client(self.port).req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "rl", "password": "yeu"})
        results = [Client(self.port).req("POST", "/api/register", {"company": "A", "full_name": "A", "username": f"rl{i}x", "password": PW})[0]
                   for i in range(6)]
        self.assertEqual(results, [200] * 5 + [429])

    def test_behind_tls_proxy_sets_secure_cookie_hsts_and_uses_forwarded_ip(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        srv = make_server(os.path.join(tmp.name, "p.db"), "127.0.0.1", 0, open_registration=True, behind_tls_proxy=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = Client(srv.server_address[1])
            _, _, r, _ = c.req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "proxy1", "password": PW},
                               headers={"X-Forwarded-For": "203.0.113.7, 198.51.100.9"})
            self.assertIn("Secure", r.getheader("Set-Cookie"))
            self.assertTrue(r.getheader("Set-Cookie").startswith("__Host-ketoan_session="))   # tiền tố __Host- khi có TLS
            self.assertIn("max-age=", r.getheader("Strict-Transport-Security"))
            # khoá theo IP thật của máy khách (giá trị cuối do proxy thêm), không phải IP của proxy
            for _ in range(5):
                Client(srv.server_address[1]).req("POST", "/api/login", {"username": "khong-co", "password": "x"},
                                                  headers={"X-Forwarded-For": "198.51.100.9"})
            conn = db.connect(os.path.join(tmp.name, "p.db"))
            keys = {row["key"] for row in conn.execute("SELECT key FROM login_failures")}
            conn.close()
            self.assertIn("ip:198.51.100.9", keys)
            self.assertNotIn("ip:127.0.0.1", keys)
        finally:
            srv.shutdown(); srv.server_close(); tmp.cleanup()

    def test_registration_closed_after_first_tenant_by_default(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        srv = make_server(os.path.join(tmp.name, "r.db"), "127.0.0.1", 0, open_registration=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            port = srv.server_address[1]
            body = {"company": "A", "full_name": "A", "password": PW}
            self.assertEqual(Client(port).req("POST", "/api/register", {**body, "username": "dau-tien"})[0], 200)
            self.assertEqual(Client(port).req("POST", "/api/register", {**body, "username": "thu-hai"})[0], 403)
        finally:
            srv.shutdown(); srv.server_close(); tmp.cleanup()


class TestReviewFindings(Base):
    """Hồi quy cho các phát hiện của bản rà soát an ninh độc lập ngày 23/11/2026."""

    def raw(self, data, wait=1.0):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(data)
        s.settimeout(wait)
        chunks = []
        try:
            while True:
                b = s.recv(65536)
                if not b:
                    break
                chunks.append(b)
        except socket.timeout:
            pass
        s.close()
        return b"".join(chunks)

    def _revenue_setup(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.sale(c, kh, amount=30_000_000, rate=10, date="2026-03-05")
        c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-03-20", "post": True,
              "lines": [{"description": "Chi", "debit_account": "6428", "credit_account": "111", "amount": 3_000_000}]})
        return c

    def _stock_setup(self):
        c, _ = self.register()
        kh = self.partner(c)
        iid = c.req("POST", "/api/items", {"name": "Hàng A", "unit": "cái", "inv_account": "156"})[1]["id"]
        c.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2026-01-01", "post": True, "lines": [
            {"account": "156", "debit": 1_000_000, "item_id": iid, "quantity": 100}, {"account": "4118", "credit": 1_000_000}]})
        c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-15", "partner_id": kh, "settlement": "payable", "post": True,
              "items": [{"description": "Bán", "credit_account": "511", "amount": 1_000_000, "vat_rate": 10, "item_id": iid, "quantity": 50}]})
        return c

    # C1 và T4: chữ số Unicode và vòng lặp vô hạn
    def test_c1_unicode_digit_months_rejected_and_loops_terminate(self):
        from app import inventory
        c, _ = self.register()
        bad = {"from_month": "2024-01", "to_month": "٢٠٢٤-12"}   # chữ số Ả Rập
        self.assertEqual(c.req("POST", "/api/inventory/costing", bad)[0], 400)
        self.assertEqual(c.req("POST", "/api/assets/depreciation", bad)[0], 400)
        self.assertEqual(c.req("GET", "/api/inventory/summary?from_month=2024-01&to_month=%D9%A2%D9%A0%D9%A2%D9%A4-12")[0], 400)
        self.assertEqual(len(inventory.months_between("2024-01", "2024-12")), 12)
        self.assertEqual(inventory.months_between("2024-12", "2024-01"), [])

    def test_t4_identifiers_are_ascii_only(self):
        c, _ = self.register()
        for code in ("٥١١١", "５１１１", "²²²"):
            self.assertEqual(c.req("POST", "/api/accounts", {"code": code, "name": "x", "normal_side": "D"})[0], 400, code)
        st, _, _, _ = Client(self.port).req("POST", "/api/register", {
            "company": "A", "tax_code": "٠١٠١٢٣٤٥٦٧", "full_name": "A",
            "username": f"tx{next(_seq)}", "password": PW})
        self.assertEqual(st, 400)
        self.assertEqual(Client(self.port).req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "người",
                                                                        "password": PW})[0], 400)
        st, _, _, _ = c.req("POST", "/api/vouchers", {"vtype": "general", "date": "٢٠٢٦-01-01",
                            "lines": [{"debit_account": "6428", "credit_account": "111", "amount": 1}]})
        self.assertEqual(st, 400)

    # T3: đầu vào méo không làm sập luồng
    def test_t3_malformed_input_never_crashes(self):
        c, _ = self.register()
        for body in (b"[" * 200000, b'{"a":' * 100000):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("POST", "/api/partners", body=body, headers={
                "Content-Type": "application/json", "X-Requested-With": "ketoan-web", "Cookie": f"ketoan_session={c.cookie}"})
            self.assertEqual(conn.getresponse().status, 400)
            conn.close()
        for path in ("/index.html::$DATA", "/::$INDEX_ALLOCATION", "/app.js::$DATA", "/CON", "/index.html."):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", path)
            self.assertEqual(conn.getresponse().status, 404, path)
            conn.close()
        self.assertEqual(c.req("GET", "/api/vouchers/99999999999999999999")[0], 404)
        self.assertEqual(c.req("GET", "/api/vouchers?offset=99999999999999999999")[0], 200)
        self.assertEqual(c.req("GET", "/api/inventory/card?item=99999999999999999999")[0], 400)
        self.assertEqual(c.req("POST", "/api/partners", {"name": "X", "kind": ["customer"]})[0], 400)
        self.assertEqual(c.req("POST", "/api/users", {"username": "abcd", "full_name": "x", "role": {"a": 1}, "password": TEMP_PW})[0], 400)
        pid = self.partner(c)
        self.assertEqual(c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-01", "partner_id": pid, "settlement": {"a": 1},
                         "items": [{"credit_account": "511", "amount": 10, "vat_rate": 10}]})[0], 400)
        self.assertEqual(c.req("POST", "/api/vouchers", {"vtype": ["sale"], "date": "2026-03-01", "lines": []})[0], 400)
        self.assertEqual(c.req("GET", "/api/health")[0], 200)   # máy chủ vẫn sống

    # TB1: kết chuyển, giá vốn, khấu hao lập lại phải nguyên tử
    def test_tb1_parallel_regeneration_does_not_duplicate_or_lose(self):
        c = self._revenue_setup()
        body = {"from": "2026-01-01", "to": "2026-12-31"}
        with ThreadPoolExecutor(8) as ex:
            codes = list(ex.map(lambda _: c.req("POST", "/api/closing", body)[0], range(8)))
        self.assertEqual(set(codes), {200})
        self.assertEqual(len(c.req("GET", "/api/vouchers?vtype=closing&limit=100")[1]), 1)
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual({r["code"]: r["close_c"] for r in tb["rows"]}["4212"], 27_000_000)

        s = self._stock_setup()
        cost = {"from_month": "2026-03", "to_month": "2026-03"}
        with ThreadPoolExecutor(8) as ex:
            codes = list(ex.map(lambda _: s.req("POST", "/api/inventory/costing", cost)[0], range(8)))
        self.assertEqual(set(codes), {200})
        cogs = s.req("GET", "/api/vouchers?vtype=cogs&limit=100")[1]
        self.assertEqual([(v["total"]) for v in cogs], [500_000])

        a, _ = self.register()
        a.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2025-12-31", "post": True,
              "lines": [{"account": "211", "debit": 120_000_000}, {"account": "4118", "credit": 120_000_000}]})
        asset = {"code": "TS1", "name": "Máy", "cost": 120_000_000, "salvage": 0, "life_months": 36, "start_month": "2026-01",
                 "asset_account": "211", "accum_account": "2141", "expense_account": "6424"}
        self.assertEqual(a.req("POST", "/api/assets", asset)[0], 200)
        dep = {"from_month": "2026-01", "to_month": "2026-03"}
        with ThreadPoolExecutor(8) as ex:
            codes = list(ex.map(lambda _: a.req("POST", "/api/assets/depreciation", dep)[0], range(8)))
        self.assertEqual(set(codes), {200})
        self.assertEqual(len(a.req("GET", "/api/vouchers?vtype=depreciation&limit=100")[1]), 3)
        _, sch, _, _ = a.req("GET", "/api/assets?month=2026-03")
        self.assertTrue(all(g["diff"] == 0 for g in sch["gl_check"]), sch["gl_check"])

    def test_tb1_failed_regeneration_keeps_existing_vouchers_and_large_batches_work(self):
        c = self._stock_setup()
        cost = {"from_month": "2026-03", "to_month": "2026-03"}
        self.assertEqual(c.req("POST", "/api/inventory/costing", cost)[0], 200)
        self.assertEqual(c.req("PUT", "/api/accounts/156", {"active": False})[0], 200)   # TK kho ngừng dùng
        st, js, _, _ = c.req("POST", "/api/inventory/costing", cost)
        self.assertEqual(st, 400)
        cogs = c.req("GET", "/api/vouchers?vtype=cogs&limit=100")[1]
        self.assertEqual([v["total"] for v in cogs], [500_000])   # chứng từ cũ còn nguyên, không bị xóa nửa chừng

        d, _ = self.register()
        d.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2025-12-31", "post": True,
              "lines": [{"account": "211", "debit": 301 * 1_200_000}, {"account": "4118", "credit": 301 * 1_200_000}]})
        for i in range(301):   # hơn 300 tài sản: chứng từ khấu hao tự sinh vẫn lập được
            st, js, _, _ = d.req("POST", "/api/assets", {"code": f"TS{i}", "name": "Máy", "cost": 1_200_000, "salvage": 0,
                                 "life_months": 12, "start_month": "2026-01", "asset_account": "211",
                                 "accum_account": "2141", "expense_account": "6424"})
            self.assertEqual(st, 200, js)
        st, js, _, _ = d.req("POST", "/api/assets/depreciation", {"from_month": "2026-01", "to_month": "2026-01"})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["months"][0]["total"], 301 * 100_000)

    # TB2, T8: giới hạn số lần thử phải đúng cả khi gửi song song
    def test_tb2_parallel_wrong_passwords_are_limited(self):
        _, user = self.register()
        with ThreadPoolExecutor(30) as ex:
            codes = list(ex.map(lambda _: Client(self.port).req("POST", "/api/login", {"username": user, "password": "Sai-mat-khau#9"})[0], range(30)))
        self.assertLessEqual(codes.count(401), 5, codes)
        self.assertGreaterEqual(codes.count(429), 25, codes)
        self.assertEqual(Client(self.port).req("POST", "/api/login", {"username": user, "password": PW})[0], 429)

    def test_t8_password_reverification_is_rate_limited(self):
        c, _ = self.register()
        codes = [c.req("POST", "/api/me/password", {"old_password": "sai-mat-khau", "new_password": PW + "q"})[0] for _ in range(7)]
        self.assertEqual(codes[:5], [400] * 5)
        self.assertEqual(codes[5:], [429, 429])
        self.assertEqual(c.req("POST", "/api/me/password", {"old_password": PW, "new_password": PW + "q"})[0], 429)

    # TB4: bật xác thực hai lớp phải nhập lại mật khẩu
    def test_tb4_totp_setup_and_enable_require_password(self):
        c, _ = self.register()
        self.assertEqual(c.req("POST", "/api/me/totp/setup", {})[0], 400)
        self.assertEqual(c.req("POST", "/api/me/totp/setup", {"password": "sai-mat-khau"})[0], 400)
        st, js, _, _ = c.req("POST", "/api/me/totp/setup", {"password": PW})
        self.assertEqual(st, 200)
        code = auth.totp_now(js["secret"])
        self.assertEqual(c.req("POST", "/api/me/totp/enable", {"code": code})[0], 400)   # thiếu mật khẩu
        self.assertEqual(c.req("POST", "/api/me/totp/enable", {"code": code, "password": PW})[0], 200)

    # T7: danh sách mật khẩu phổ biến
    def test_t7_common_password_variants_rejected(self):
        for pw in ("Password1234!", "Ketoan@202600", "Matkhau12345", "Admin@123456", "Qwertyuiop12", "Welcome12345", "Iloveyou1234"):
            st, _, _, _ = Client(self.port).req("POST", "/api/register", {"company": "A", "full_name": "A",
                                                                          "username": f"w{next(_seq)}", "password": pw})
            self.assertEqual(st, 400, pw)

    # T9, T10: đua trên OTP và phiên
    def test_t9_t10_parallel_otp_reuse_and_parallel_logins(self):
        owner, user = self.register()
        secret = owner.req("POST", "/api/me/totp/setup", {"password": PW})[1]["secret"]
        self.assertEqual(owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})[0], 200)
        nxt = auth.totp_now(secret, at=time.time() + 30)
        with ThreadPoolExecutor(10) as ex:
            codes = list(ex.map(lambda _: Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": nxt})[0], range(10)))
        self.assertEqual(codes.count(200), 1, codes)          # cùng một mã OTP chỉ dùng được một lần
        self.assertNotIn(500, codes)
        _, user2 = self.register()
        with ThreadPoolExecutor(12) as ex:
            codes = list(ex.map(lambda _: Client(self.port).req("POST", "/api/login", {"username": user2, "password": PW})[0], range(12)))
        # Đếm lần thử trước khi kiểm tra nên một số yêu cầu song song có thể bị 429; quan trọng là không còn lỗi 500
        self.assertNotIn(500, codes, codes)
        self.assertGreaterEqual(codes.count(200), 1, codes)
        self.assertTrue(set(codes) <= {200, 429}, codes)
        _, user3 = self.register()
        clients = []
        for _ in range(7):                                    # tối đa 5 phiên: phiên MỚI NHẤT luôn được giữ, phiên cũ nhất bị thu hồi
            cl = Client(self.port)
            self.assertEqual(cl.req("POST", "/api/login", {"username": user3, "password": PW})[0], 200)
            clients.append(cl)
        self.assertEqual([cl.req("GET", "/api/me")[0] for cl in clients], [401, 401, 200, 200, 200, 200, 200])

    # T11: dọn bộ nhớ và bảng
    def test_t11_limiter_and_login_failures_are_pruned(self):
        lim = Limiter()
        for i in range(3000):
            lim.hit(f"k{i}", 5, 60)
        for d in lim.h.values():
            d.clear()
            d.append(time.time() - 7200)
        for _ in range(2000):
            lim.hit("x", 10**9, 60)
        self.assertLess(len(lim.h), 10)
        conn = db.connect(self.dbpath)
        conn.execute("INSERT INTO login_failures(key,fails,locked_until,updated_at) VALUES('stale',3,0,?)", (int(time.time()) - 86400,))
        auth.begin_attempt(conn, "fresh-key")
        self.assertIsNone(conn.execute("SELECT 1 FROM login_failures WHERE key='stale'").fetchone())
        conn.close()

    # T6: id không tái sử dụng
    def test_t6_ids_are_not_reused(self):
        c, _ = self.register()
        pid = self.partner(c)
        _, a, _, _ = self.sale(c, pid)
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{a['voucher']['id']}")[0], 200)
        _, b, _, _ = self.sale(c, pid)
        self.assertGreater(b["voucher"]["id"], a["voucher"]["id"])

    # T5: nhật ký HMAC có khóa ngoài CSDL và mốc đối chiếu
    def test_t5_audit_chain_is_keyed_and_detects_truncation(self):
        c, user = self.register()
        pid = self.partner(c)
        self.sale(c, pid)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "audit.key")))
        _, v, _, _ = c.req("GET", "/api/audit/verify")
        self.assertTrue(v["ok"])
        head = v["head"]
        conn = db.connect(self.dbpath)
        tid = conn.execute("SELECT tenant_id FROM users WHERE username=?", (user,)).fetchone()["tenant_id"]
        conn.execute("DROP TRIGGER audit_no_delete")
        conn.execute("DELETE FROM audit_log WHERE tenant_id=? AND seq=?", (tid, head["seq"]))   # xóa dòng cuối
        _, v2, _, _ = c.req("GET", "/api/audit/verify")
        self.assertTrue(v2["ok"])                      # chuỗi vẫn liền mạch, nhưng...
        _, v3, _, _ = c.req("GET", f"/api/audit/verify?expect_seq={head['seq']}&expect_hash={head['hash']}")
        self.assertFalse(v3["ok"])                     # ...mốc đã lưu bên ngoài phát hiện được việc bị xóa
        self.assertIn("xóa", v3["reason"])
        self.assertEqual(c.req("GET", "/api/audit/verify?expect_seq=abc&expect_hash=zz")[0], 400)
        conn.executescript(db.SCHEMA)                  # khôi phục trigger
        conn.close()

    def test_t5_attacker_without_key_cannot_recompute_chain(self):
        c, user = self.register()
        self.partner(c)
        conn = db.connect(self.dbpath)
        tid = conn.execute("SELECT tenant_id FROM users WHERE username=?", (user,)).fetchone()["tenant_id"]
        conn.execute("DROP TRIGGER audit_no_update")
        rows = conn.execute("SELECT * FROM audit_log WHERE tenant_id=? ORDER BY id", (tid,)).fetchall()
        prev = "0" * 64
        for r in rows:   # kẻ chỉ có tệp CSDL sửa một dòng rồi tính lại cả chuỗi bằng SHA-256 thuần (không có khóa HMAC)
            detail = "da bi sua" if r["seq"] == 1 else r["detail"]
            payload = json.dumps([prev, tid, r["seq"], r["user_id"], r["username"], r["action"], r["entity"], str(r["entity_id"]),
                                  detail, r["at"]], ensure_ascii=True, separators=(",", ":")).encode("ascii")
            import hashlib
            h = hashlib.sha256(payload).hexdigest()
            conn.execute("UPDATE audit_log SET detail=?, prev_hash=?, hash=? WHERE id=?", (detail, prev, h, r["id"]))
            prev = h
        _, v, _, _ = c.req("GET", "/api/audit/verify")
        self.assertFalse(v["ok"])
        conn.executescript(db.SCHEMA)
        conn.close()

    # T13/T14: sổ tài sản không đổi ở tháng đã khóa sổ
    def test_t14_asset_changes_cannot_alter_locked_months(self):
        c, _ = self.register()
        asset = {"code": "TS1", "name": "Máy", "cost": 120_000_000, "salvage": 0, "life_months": 36, "start_month": "2026-01",
                 "asset_account": "211", "accum_account": "2141", "expense_account": "6424"}
        st, js, _, _ = c.req("POST", "/api/assets", asset)
        self.assertEqual(st, 200, js)
        aid = js["id"]
        c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-03-31"}})
        self.assertEqual(c.req("POST", "/api/assets", {**asset, "code": "TS2"})[0], 409)                       # có khấu hao tháng đã khóa
        self.assertEqual(c.req("POST", "/api/assets", {**asset, "code": "TS3", "start_month": "2026-04"})[0], 200)
        self.assertEqual(c.req("PUT", f"/api/assets/{aid}", {**asset, "cost": 130_000_000})[0], 409)
        self.assertEqual(c.req("PUT", f"/api/assets/{aid}", {**asset, "disposed_month": "2026-02"})[0], 409)
        self.assertEqual(c.req("PUT", f"/api/assets/{aid}", {**asset, "name": "Máy chủ mới"})[0], 200)         # đổi tên: không đổi khấu hao
        self.assertEqual(c.req("PUT", f"/api/assets/{aid}", {**asset, "disposed_month": "2026-06"})[0], 200)   # chỉ ảnh hưởng tháng chưa khóa

    # T1: hạn mức bản ghi theo doanh nghiệp
    def test_t1_per_tenant_quota(self):
        from app import server as sm
        old = sm.QUOTAS["partners"]
        sm.QUOTAS["partners"] = 3
        try:
            c, _ = self.register()
            self.assertEqual([c.req("POST", "/api/partners", {"name": f"KH {i}", "kind": "customer"})[0] for i in range(4)],
                             [200, 200, 200, 409])
            other, _ = self.register()   # doanh nghiệp khác không bị ảnh hưởng
            self.assertEqual(other.req("POST", "/api/partners", {"name": "KH", "kind": "customer"})[0], 200)
        finally:
            sm.QUOTAS["partners"] = old

    # T2: trần số kết nối đồng thời
    def test_t2_connection_cap(self):
        from app import server as sm
        old = sm.Server.max_connections
        sm.Server.max_connections = 2
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        try:
            srv = make_server(os.path.join(tmp.name, "c.db"), "127.0.0.1", 0)
        finally:
            sm.Server.max_connections = old
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        try:
            s1 = socket.create_connection(("127.0.0.1", port), timeout=5)
            s2 = socket.create_connection(("127.0.0.1", port), timeout=5)
            time.sleep(0.4)
            s3 = socket.create_connection(("127.0.0.1", port), timeout=5)
            s3.settimeout(3)
            self.assertEqual(s3.recv(10), b"")   # kết nối thứ ba bị đóng ngay
            s3.close()
            s1.close()
            s2.close()
            for _ in range(20):                  # các khe được trả lại khi kết nối cũ đóng
                time.sleep(0.2)
                if Client(port).req("GET", "/api/health")[0] == 200:
                    break
            else:
                self.fail("máy chủ không phục hồi sau khi đóng kết nối")
        finally:
            srv.shutdown(); srv.server_close(); tmp.cleanup()

    # TB3: lệch đồng bộ khung HTTP
    def test_tb3_request_framing_is_strict(self):
        pipelined = b"GET /api/me HTTP/1.1\r\nHost: x\r\n\r\n"
        smuggle = (b"GET /api/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(pipelined)) + pipelined
        resp = self.raw(smuggle)
        self.assertEqual(resp.count(b"HTTP/1.1 "), 1, resp)         # thân GET bị đọc hết, không thành yêu cầu thứ hai
        resp = self.raw(b"POST /api/login HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n"
                        b"2d\r\n" + pipelined + b"\r\n0\r\n\r\n")
        self.assertTrue(resp.startswith(b"HTTP/1.1 400"), resp)
        self.assertEqual(resp.count(b"HTTP/1.1 "), 1, resp)
        for cl in (b"Content-Length: 5\r\nContent-Length: 6", b"Content-Length: +5", b"Content-Length: 5_0", b"Content-Length: -1"):
            resp = self.raw(b"POST /api/login HTTP/1.1\r\nHost: x\r\n" + cl + b"\r\nContent-Type: application/json\r\n\r\nhello")
            self.assertTrue(resp.startswith(b"HTTP/1.1 400"), (cl, resp))
        resp = self.raw(b"HEAD /api/health HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertTrue(resp.startswith(b"HTTP/1.1 405"))
        self.assertIn(b"Content-Length: 0", resp)
        self.assertTrue(resp.endswith(b"\r\n\r\n"))                  # HEAD không kèm thân phản hồi


if __name__ == "__main__":
    unittest.main()
