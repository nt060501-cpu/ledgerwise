"""Kiểm thử nền tảng mở rộng: phân loại kỳ hạn trên báo cáo tài chính, phân loại lại, ngoại tệ, chi nhánh,
kết chuyển lợi nhuận đầu năm, báo cáo lưu chuyển tiền tệ.

Chạy:  python -m unittest tests.test_foundation -v   (từ thư mục gốc dự án)
"""
import itertools
import sqlite3
import unittest

from tests.test_app import PW, TEMP_PW, Base, Client

_seq = itertools.count(1)


class Mixin:
    def viewer(self, owner, role="viewer"):
        """Tạo người dùng role chỉ xem (hoặc kế toán), đăng nhập, đổi mật khẩu tạm; trả về client."""
        n = next(_seq)
        st, js, _, _ = owner.req("POST", "/api/users", {"username": f"{role}x{n}", "full_name": role, "role": role, "password": TEMP_PW})
        self.assertEqual(st, 200, js)
        cl = Client(self.port)
        self.assertEqual(cl.req("POST", "/api/login", {"username": f"{role}x{n}", "password": TEMP_PW})[0], 200)
        self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
        return cl

    def v(self, c, body, ok=True):
        st, js, _, _ = c.req("POST", "/api/vouchers", {**body, "post": True})
        if ok:
            self.assertEqual(st, 200, (body, js))
        return st, js

    def b01(self, c, as_of="2026-12-31", branch=None):
        st, d, _, _ = c.req("GET", f"/api/statements/b01?as_of={as_of}" + (f"&branch={branch}" if branch else ""))
        self.assertEqual(st, 200, d)
        return d, {r["code"]: r["cur"] for r in d["rows"] if r["code"]}

    def b02(self, c, q="from=2026-01-01&to=2026-12-31"):
        st, d, _, _ = c.req("GET", f"/api/statements/b02?{q}")
        self.assertEqual(st, 200, d)
        return d, {r["code"]: r["cur"] for r in d["rows"] if r["code"]}

    def b03(self, c, q="from=2026-01-01&to=2026-12-31"):
        st, d, _, _ = c.req("GET", f"/api/statements/b03?{q}")
        self.assertEqual(st, 200, d)
        return d, {r["code"]: r["cur"] for r in d["rows"] if r["code"]}


class TestTermClasses(Mixin, Base):
    def test_long_term_receivable_and_reclass(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "112", "debit": 100_000_000},
            {"account": "131", "debit": 30_000_000, "partner_id": kh, "class": "L"},
            {"account": "4118", "credit": 130_000_000}]})
        d, r = self.b01(c)
        self.assertEqual((r["131"], r["211"], r["100"], r["200"], r["280"], r["440"]),
                         (0, 30_000_000, 100_000_000, 30_000_000, 130_000_000, 130_000_000))
        self.assertTrue(d["checks"][0]["ok"])
        self.assertEqual(d["unmapped"], [])
        # đến hạn: chuyển 10 triệu sang ngắn hạn
        st, js = self.v(c, {"vtype": "reclass", "date": "2026-12-31", "lines": [
            {"account": "131", "side": "asset", "from_class": "L", "to_class": "", "amount": 10_000_000, "partner_id": kh}]})
        _, r = self.b01(c)
        self.assertEqual((r["131"], r["211"], r["280"]), (10_000_000, 20_000_000, 130_000_000))
        # số dư tài khoản 131 không đổi trên bảng cân đối số phát sinh
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual({x["code"]: x["close_d"] for x in trial["rows"]}["131"], 30_000_000)

    def test_long_term_loan_reclass(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "112", "debit": 100_000_000}, {"account": "3411", "credit": 60_000_000, "class": "L"},
            {"account": "4118", "credit": 40_000_000}]})
        _, r = self.b01(c)
        self.assertEqual((r["339"], r["321"], r["330"], r["310"], r["440"]), (60_000_000, 0, 60_000_000, 0, 100_000_000))
        self.v(c, {"vtype": "reclass", "date": "2026-12-31", "lines": [
            {"account": "3411", "side": "liability", "from_class": "L", "to_class": "", "amount": 20_000_000}]})
        _, r = self.b01(c)
        self.assertEqual((r["339"], r["321"], r["310"], r["300"], r["440"]), (40_000_000, 20_000_000, 20_000_000, 60_000_000, 100_000_000))

    def test_restricted_cash_and_equivalents(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "112", "debit": 10_000_000},
            {"account": "112", "debit": 5_000_000, "class": "RS"},
            {"account": "1281", "debit": 20_000_000, "class": "E"},
            {"account": "1281", "debit": 7_000_000},
            {"account": "1281", "debit": 3_000_000, "class": "L"},
            {"account": "4118", "credit": 45_000_000}]})
        d, r = self.b01(c)
        self.assertEqual((r["111"], r["112"], r["110"]), (10_000_000, 20_000_000, 30_000_000))
        self.assertEqual((r["123"], r["165"], r["265"], r["280"], r["440"]), (7_000_000, 5_000_000, 3_000_000, 45_000_000, 45_000_000))
        self.assertEqual(d["unmapped"], [])

    def test_class_validation(self):
        c, _ = self.register()
        bad = {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "112", "debit": 1_000_000, "class": "XX"}, {"account": "4118", "credit": 1_000_000}]}
        self.assertEqual(self.v(c, bad, ok=False)[0], 400)
        bad["lines"][0]["class"] = "L"            # TK 112 không có phân loại dài hạn kiểu này
        self.assertEqual(self.v(c, bad, ok=False)[0], 400)
        bad2 = {"vtype": "reclass", "date": "2026-12-31", "lines": [
            {"account": "131", "side": "asset", "from_class": "L", "to_class": "L", "amount": 1}]}
        self.assertEqual(self.v(c, bad2, ok=False)[0], 400)

    def test_unclassified_class_balance_reported_as_unmapped(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "2294", "credit": 1_000_000, "class": "DL"}, {"account": "152", "debit": 1_000_000}]})
        d, r = self.b01(c)
        self.assertEqual(d["unmapped"], [])      # 2294 phân loại DL được chỉ tiêu 251 tham chiếu
        self.assertEqual((r["141"], r["251"], r["280"]), (1_000_000, -1_000_000, 0))


class TestIncomeClasses(Mixin, Base):
    def test_b02_investment_property_and_borrowing_cost(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.v(c, {"vtype": "sale", "date": "2026-03-01", "partner_id": kh, "settlement": "payable",
                   "items": [{"description": "Bán hàng", "credit_account": "511", "amount": 40_000_000, "vat_rate": 10},
                             {"description": "Bán BĐSĐT", "credit_account": "511", "amount": 9_000_000, "vat_rate": 10, "class": "TL"}]})
        self.v(c, {"vtype": "general", "date": "2026-03-02", "lines": [
            {"description": "Giá vốn", "debit_account": "632", "credit_account": "156", "amount": 25_000_000},
            {"description": "Giá trị còn lại BĐSĐT", "debit_account": "632", "credit_account": "217", "amount": 6_000_000, "dr_class": "TL"},
            {"description": "Lãi vay", "debit_account": "635", "credit_account": "111", "amount": 700_000, "dr_class": "B"},
            {"description": "Phí khác", "debit_account": "635", "credit_account": "111", "amount": 100_000}]})
        d, r = self.b02(c)
        self.assertEqual((r["01"], r["11"], r["20"]), (40_000_000, 25_000_000, 15_000_000))
        self.assertEqual(r["21"], 3_000_000)                  # 9 tr doanh thu - 6 tr giá trị còn lại
        self.assertEqual((r["23"], r["24"]), (800_000, 700_000))
        self.assertEqual(r["30"], 15_000_000 + 3_000_000 - 800_000)
        self.assertEqual(d["unmapped"], [])
        self.assertEqual({u["code"] for u in d["unsupported"]}, {"70", "71"})

    def test_eps_when_configured(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.v(c, {"vtype": "sale", "date": "2026-03-01", "partner_id": kh, "settlement": "payable",
                   "items": [{"credit_account": "511", "amount": 10_000_000}]})
        st, _, _, _ = c.req("PUT", "/api/settings", {"settings": {"eps_weighted_shares": "3000", "eps_bonus_fund": "1000000"}})
        self.assertEqual(st, 200)
        d, r = self.b02(c)
        self.assertEqual(r["70"], 3_000)      # (10.000.000 - 1.000.000) / 3.000
        self.assertEqual({u["code"] for u in d["unsupported"]}, {"71"})


class TestRolloverAndBranch(Mixin, Base):
    def _profit_year(self, c):
        kh = self.partner(c)
        self.v(c, {"vtype": "sale", "date": "2026-05-01", "partner_id": kh, "settlement": "payable",
                   "items": [{"credit_account": "511", "amount": 30_000_000}]})
        self.v(c, {"vtype": "general", "date": "2026-06-01", "lines": [
            {"debit_account": "6428", "credit_account": "131", "amount": 5_000_000, "partner_id": kh}]})
        st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual(st, 200, js)

    def test_rollover_moves_4212_to_4211(self):
        c, _ = self.register()
        self._profit_year(c)
        d, r = self.b01(c, "2027-03-31")
        self.assertTrue(any("4212" in w for w in d["warnings"]), d["warnings"])
        self.assertEqual((r["420a"], r["420b"]), (0, 25_000_000))
        st, pv, _, _ = c.req("GET", "/api/period/rollover?year=2027")
        self.assertEqual((st, pv["net"]), (200, -25_000_000))
        st, js, _, _ = c.req("POST", "/api/period/rollover", {"year": 2027})
        self.assertEqual((st, js["replaced"]), (200, 0), js)
        d, r = self.b01(c, "2027-03-31")
        self.assertEqual((r["420a"], r["420b"], r["440"], r["280"]), (25_000_000, 0, r["280"], r["440"]))
        self.assertFalse(any("4212" in w for w in d["warnings"]))
        self.assertTrue(d["checks"][0]["ok"])
        st, js, _, _ = c.req("POST", "/api/period/rollover", {"year": 2027})     # chạy lại: thay chứng từ cũ, không nhân đôi
        self.assertEqual((st, js["replaced"]), (200, 1), js)
        _, r2 = self.b01(c, "2027-03-31")
        self.assertEqual(r2["420a"], 25_000_000)
        self.assertEqual(c.req("POST", "/api/period/rollover", {"year": "20x7"})[0], 400)

    def test_branch_filter(self):
        c, _ = self.register()
        kh = self.partner(c)
        con = sqlite3.connect(self.dbpath)
        tid = con.execute("SELECT id FROM tenants ORDER BY id DESC LIMIT 1").fetchone()[0]
        con.execute("INSERT INTO branches(tenant_id,code,name) VALUES(?,?,?)", (tid, "HN", "Hà Nội"))
        con.execute("INSERT INTO branches(tenant_id,code,name) VALUES(?,?,?)", (tid, "SG", "Sài Gòn"))
        con.commit()
        con.close()
        for br, amt in (("HN", 10_000_000), ("SG", 4_000_000)):
            self.v(c, {"vtype": "sale", "date": "2026-02-01", "partner_id": kh, "settlement": "payable", "branch": br,
                       "items": [{"credit_account": "511", "amount": amt}]})
        _, all_ = self.b02(c)
        self.assertEqual(all_["01"], 14_000_000)
        _, hn = self.b02(c, "from=2026-01-01&to=2026-12-31&branch=HN")
        self.assertEqual(hn["01"], 10_000_000)
        st, _ = self.v(c, {"vtype": "general", "date": "2026-02-02", "branch": "XX",
                           "lines": [{"debit_account": "111", "credit_account": "711", "amount": 1}]}, ok=False)
        self.assertEqual(st, 400)
        self.assertEqual(c.req("GET", "/api/statements/b02?branch=%E0%B9%91")[0], 400)


class TestForeignCurrency(Mixin, Base):
    def _setup(self, c):
        ncc = self.partner(c, "supplier", "NCC nước ngoài")
        self.v(c, {"vtype": "general", "date": "2026-01-05", "lines": [
            {"debit_account": "112", "credit_account": "4118", "currency": "USD", "fx_amount": "1000.00", "rate": "25000"}]})
        self.v(c, {"vtype": "general", "date": "2026-01-10", "partner_id": ncc, "lines": [
            {"debit_account": "156", "credit_account": "331", "currency": "USD", "fx_amount": "100", "rate": "25000", "partner_id": ncc}]})
        return ncc

    def test_vnd_conversion_and_validation(self):
        c, _ = self.register()
        self._setup(c)
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        t = {x["code"]: x for x in trial["rows"]}
        self.assertEqual((t["112"]["close_d"], t["331"]["close_c"], t["4118"]["close_c"]), (25_000_000, 2_500_000, 25_000_000))
        for bad in ({"currency": "usd", "fx_amount": "1", "rate": "1"}, {"currency": "VND", "fx_amount": "1", "rate": "1"},
                    {"currency": "USD", "fx_amount": "1.234", "rate": "25000"}, {"currency": "USD", "fx_amount": "1", "rate": "1.2345"},
                    {"currency": "USD", "fx_amount": "-1", "rate": "25000"}, {"currency": "USD", "fx_amount": "1"},
                    {"currency": "USD", "fx_amount": "١٠", "rate": "25000"}, {"fx_amount": "5", "rate": "25000"}):
            st, _ = self.v(c, {"vtype": "general", "date": "2026-02-01", "lines": [
                {"debit_account": "112", "credit_account": "4118", **bad}]}, ok=False)
            self.assertEqual(st, 400, bad)
        st, _ = self.v(c, {"vtype": "general", "date": "2026-02-01", "lines": [   # không có tài khoản tiền tệ
            {"debit_account": "156", "credit_account": "4118", "currency": "USD", "fx_amount": "1", "rate": "25000"}]}, ok=False)
        self.assertEqual(st, 400)

    def test_revaluation_nets_gain_and_loss_and_is_repeatable(self):
        c, _ = self.register()
        self._setup(c)
        st, pv, _, _ = c.req("GET", "/api/fx/preview?as_of=2026-06-30&rates=USD:25500")
        self.assertEqual(st, 200, pv)
        self.assertEqual(pv["net"], 450_000)          # +500.000 tiền, -50.000 phải trả
        self.assertEqual(c.req("GET", "/api/fx/preview?as_of=2026-06-30")[0], 400)
        st, js, _, _ = c.req("POST", "/api/fx/revalue", {"date": "2026-06-30", "rates": {"USD": "25500"}})
        self.assertEqual((st, js["lines"], js["net"]), (200, 3, 450_000), js)
        st, js, _, _ = c.req("POST", "/api/fx/revalue", {"date": "2026-06-30", "rates": {"USD": "25500"}})   # lập lại, không nhân đôi
        self.assertEqual((st, js["replaced"], js["net"]), (200, 1, 450_000), js)
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-06-30")
        t = {x["code"]: x for x in trial["rows"]}
        self.assertEqual((t["112"]["close_d"], t["331"]["close_c"], t["515"]["pc"]), (25_500_000, 2_550_000, 450_000))
        d, r = self.b02(c, "from=2026-01-01&to=2026-06-30")
        self.assertEqual(r["22"], 450_000)
        # đánh giá lại lần hai tại tỷ giá thấp hơn: tiền 25.300.000, phải trả 2.530.000
        st, js, _, _ = c.req("POST", "/api/fx/revalue", {"date": "2026-12-31", "rates": {"USD": "25300"}})
        self.assertEqual((st, js["net"]), (200, -180_000), js)      # -200.000 tiền, +20.000 phải trả
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        t = {x["code"]: x for x in trial["rows"]}
        self.assertEqual((t["112"]["close_d"], t["331"]["close_c"]), (25_300_000, 2_530_000))
        # không còn chênh lệch nữa
        self.assertEqual(c.req("POST", "/api/fx/revalue", {"date": "2027-01-31", "rates": {"USD": "25300"}})[0], 400)
        self.assertEqual(c.req("POST", "/api/fx/revalue", {"date": "2026-06-30", "rates": {"usd": "1"}})[0], 400)
        view = self.viewer(c)       # người chỉ xem không được đánh giá lại ngoại tệ
        self.assertEqual(view.req("POST", "/api/fx/revalue", {"date": "2026-06-30", "rates": {"USD": "25500"}})[0], 403)
        self.assertEqual(view.req("GET", "/api/fx/preview?as_of=2026-06-30&rates=USD:25500")[0], 403)


class TestVatRateDate(Mixin, Base):
    def test_rate_8_percent_expires_after_configured_date(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.assertEqual(self.sale(c, kh, rate=8, date="2026-12-31")[0], 200)
        st, js, _, _ = self.sale(c, kh, rate=8, date="2027-01-05")
        self.assertEqual(st, 400, js)
        self.assertIn("8 %", js["error"])
        self.assertEqual(self.sale(c, kh, rate=10, date="2027-01-05")[0], 200)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"vat8_until": "2027-12-31"}})[0], 200)
        self.assertEqual(self.sale(c, kh, rate=8, date="2027-01-05")[0], 200)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"vat8_until": "31/12/2027"}})[0], 400)


class TestFxSettlement(Mixin, Base):
    def test_receipt_at_book_rate_posts_realized_gain(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.v(c, {"vtype": "general", "date": "2026-01-10", "lines": [
            {"debit_account": "131", "credit_account": "511", "partner_id": kh, "currency": "USD", "fx_amount": "100", "rate": "25000"}]})
        self.v(c, {"vtype": "bank_receipt", "date": "2026-02-10", "lines": [
            {"credit_account": "131", "partner_id": kh, "currency": "USD", "fx_amount": "100", "rate": "25400", "book_rate": "25000"}]})
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        t = {x["code"]: x for x in trial["rows"]}
        self.assertEqual((t["112"]["close_d"], t["131"]["close_d"], t["131"]["close_c"], t["515"]["pc"]), (2_540_000, 0, 0, 40_000))
        _, r = self.b02(c)[0], self.b02(c)[1]
        self.assertEqual(r["22"], 40_000)
        # khoản phải thu đã tất toán (không còn số dư ngoại tệ); chỉ còn 100 USD tiền gửi, đánh giá lại ở 26.000
        st, js, _, _ = c.req("POST", "/api/fx/revalue", {"date": "2026-12-31", "rates": {"USD": "26000"}})
        self.assertEqual((st, js["net"]), (200, 100 * 26_000 - 2_540_000), js)
        self.assertEqual(self.b02(c)[1]["22"], 40_000 + 60_000)

    def test_payment_at_book_rate_posts_realized_loss_and_validation(self):
        c, _ = self.register()
        ncc = self.partner(c, "supplier", "NCC")
        self.v(c, {"vtype": "general", "date": "2026-01-10", "partner_id": ncc, "lines": [
            {"debit_account": "156", "credit_account": "331", "partner_id": ncc, "currency": "USD", "fx_amount": "100", "rate": "25000"}]})
        self.v(c, {"vtype": "bank_payment", "date": "2026-02-10", "lines": [
            {"debit_account": "331", "partner_id": ncc, "currency": "USD", "fx_amount": "100", "rate": "25500", "book_rate": "25000"}]})
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        t = {x["code"]: x for x in trial["rows"]}
        self.assertEqual((t["112"]["close_c"], t["331"]["close_c"], t["331"]["close_d"], t["635"]["pd"]), (2_550_000, 0, 0, 50_000))
        bad = {"vtype": "general", "date": "2026-03-01", "lines": [
            {"debit_account": "131", "credit_account": "331", "partner_id": ncc, "currency": "USD", "fx_amount": "1", "rate": "25000", "book_rate": "24000"}]}
        self.assertEqual(self.v(c, bad, ok=False)[0], 400)       # không có tài khoản tiền: không dùng được tỷ giá ghi sổ

    def test_advances_not_revalued_and_rate_override(self):
        c, _ = self.register()
        kh, ncc = self.partner(c), self.partner(c, "supplier", "NCC")
        self.v(c, {"vtype": "bank_receipt", "date": "2026-01-05", "lines": [          # khách hàng ứng trước bằng USD: không phải khoản mục tiền tệ
            {"credit_account": "131", "partner_id": kh, "currency": "USD", "fx_amount": "100", "rate": "25000"}]})
        self.v(c, {"vtype": "bank_payment", "date": "2026-01-06", "lines": [          # trả trước cho người bán bằng USD: không đánh giá lại
            {"debit_account": "331", "partner_id": ncc, "currency": "USD", "fx_amount": "50", "rate": "25000"}]})
        st, pv, _, _ = c.req("GET", "/api/fx/preview?as_of=2026-12-31&rates=USD:26000")
        self.assertEqual(st, 200, pv)
        self.assertEqual({g["account"] for g in pv["groups"]}, {"112"})       # chỉ tiền gửi: +100 - 50 = 50 USD
        self.assertEqual(pv["net"], 50 * 26_000 - 50 * 25_000)
        # tiền gửi không kỳ hạn dùng tỷ giá của ngân hàng nơi mở tài khoản
        st, pv, _, _ = c.req("GET", "/api/fx/preview?as_of=2026-12-31&rates=USD:26000,USD@112:25800")
        self.assertEqual((st, pv["net"]), (200, 50 * 25_800 - 50 * 25_000))
        self.assertEqual(c.req("GET", "/api/fx/preview?as_of=2026-12-31&rates=USD@1:26000")[0], 400)


class TestCashFlow(Mixin, Base):
    def test_direct_cash_flow_matches_hand_calculation(self):
        c, _ = self.register()
        kh = self.partner(c)
        nv = self.partner(c, "employee", "Nhân viên A")
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "112", "debit": 100_000_000}, {"account": "4118", "credit": 100_000_000}]})
        self.v(c, {"vtype": "sale", "date": "2026-03-10", "partner_id": kh, "settlement": "payable",
                   "items": [{"credit_account": "511", "amount": 10_000_000, "vat_rate": 10}]})
        self.v(c, {"vtype": "cash_receipt", "date": "2026-03-20", "lines": [
            {"credit_account": "131", "amount": 11_000_000, "partner_id": kh}]})
        self.v(c, {"vtype": "purchase", "date": "2026-04-01", "settlement": "bank", "partner_id": self.partner(c, "supplier", "NCC"),
                   "items": [{"debit_account": "156", "amount": 5_000_000, "vat_rate": 8}]})
        self.v(c, {"vtype": "bank_receipt", "date": "2026-05-01", "lines": [{"credit_account": "3411", "amount": 30_000_000}]})
        self.v(c, {"vtype": "bank_payment", "date": "2026-06-01", "lines": [{"debit_account": "211", "amount": 20_000_000}]})
        self.v(c, {"vtype": "cash_payment", "date": "2026-07-01", "lines": [
            {"debit_account": "334", "amount": 3_000_000, "partner_id": nv}]})
        self.v(c, {"vtype": "bank_payment", "date": "2026-08-01", "lines": [
            {"debit_account": "635", "amount": 600_000, "dr_class": "B"}]})
        d, r = self.b03(c)
        self.assertEqual((r["01"], r["02"], r["03"], r["04"], r["05"], r["06"], r["07"], r["20"]),
                         (11_000_000, -5_400_000, -3_000_000, -600_000, 0, 0, 0, 2_000_000))
        self.assertEqual((r["21"], r["30"], r["33"], r["40"]), (-20_000_000, -20_000_000, 30_000_000, 30_000_000))
        self.assertEqual((r["50"], r["60"], r["61"], r["70"]), (12_000_000, 100_000_000, 0, 112_000_000))
        self.assertTrue(d["checks"][0]["ok"], d["checks"])
        self.assertEqual(d["warnings"], [])
        _, b01 = self.b01(c)
        self.assertEqual(b01["110"], r["70"])                       # khớp chỉ tiêu 110 của B01
        # cột kỳ trước (năm 2025) không có số liệu
        prev = {x["code"]: x["prev"] for x in d["rows"] if x["code"]}
        self.assertEqual((prev["50"], prev["70"]), (0, 0))

    def test_internal_transfer_and_disposal_and_fx_effect(self):
        c, _ = self.register()
        kh = self.partner(c)
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [
            {"account": "111", "debit": 5_000_000}, {"account": "211", "debit": 20_000_000}, {"account": "4118", "credit": 25_000_000}]})
        # thu thanh lý TSCĐ (thu nhập khác gắn phân loại TL) và chi phí thanh lý
        self.v(c, {"vtype": "general", "date": "2026-02-02", "lines": [
            {"debit_account": "111", "credit_account": "711", "amount": 4_000_000, "cr_class": "TL"}]})
        self.v(c, {"vtype": "general", "date": "2026-02-03", "lines": [
            {"debit_account": "811", "credit_account": "111", "amount": 500_000, "dr_class": "TL"}]})
        d, r = self.b03(c)
        self.assertEqual((r["22"], r["30"], r["06"], r["07"]), (3_500_000, 3_500_000, 0, 0))
        self.assertEqual((r["60"], r["70"]), (5_000_000, 8_500_000))
        self.assertTrue(d["checks"][0]["ok"])

    def test_fx_effect_line_61(self):
        c, _ = self.register()
        self.v(c, {"vtype": "general", "date": "2026-01-05", "lines": [
            {"debit_account": "112", "credit_account": "4118", "currency": "USD", "fx_amount": "1000", "rate": "25000"}]})
        c.req("POST", "/api/fx/revalue", {"date": "2026-12-31", "rates": {"USD": "25500"}})
        d, r = self.b03(c)
        self.assertEqual((r["61"], r["60"], r["31"], r["70"]), (500_000, 0, 25_000_000, 25_500_000))
        self.assertTrue(d["checks"][0]["ok"], d["checks"])

    def test_b03_csv_and_validation(self):
        c, _ = self.register()
        st, _, r, raw = c.req("GET", "/api/statements/b03?from=2026-01-01&to=2026-12-31&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("Tiền và tương đương tiền cuối kỳ", raw.decode("utf-8-sig"))
        self.assertEqual(c.req("GET", "/api/statements/b03?from=2026-12-31&to=2026-01-01")[0], 400)


if __name__ == "__main__":
    unittest.main()
