"""Kiểm thử mô-đun kê khai thuế GTGT và thuế TNDN (app/modules/mod_tax.py) bằng số tính tay.

Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_tax
"""
import unittest
from urllib.parse import quote

from app.server import Limiter
from tests.test_app import PW, TEMP_PW, Base, Client, _seq


class TaxBase(Base):
    def new(self, name="Công ty thuế thử nghiệm"):
        self.srv.limiter = Limiter()        # giới hạn 5 lần đăng ký mỗi giờ theo địa chỉ IP: cài lại để một ca thử tạo được nhiều doanh nghiệp
        c, _ = self.register(name)
        return c

    def party(self, c, kind="supplier", name="NCC A", tax="0101234567"):
        body = {"name": name, "kind": kind}
        if tax:
            body["tax_code"] = tax
        st, js, _, _ = c.req("POST", "/api/partners", body)
        self.assertEqual(st, 200, js)
        return js["id"]

    def buy(self, c, pid, items, date, symbol="C26TAA", no="0000101", inv_date=None, settlement="payable", post=True):
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "purchase", "date": date, "partner_id": pid, "settlement": settlement, "invoice_symbol": symbol,
            "invoice_no": no, "invoice_date": inv_date or date, "post": post,
            "items": [{"description": "Hàng", "debit_account": "156", "amount": a, "vat_rate": r} for a, r in items]})
        self.assertEqual(st, 200, js)
        return js["voucher"]["id"]

    def sell(self, c, pid, items, date, symbol="C26TBB", no="0000201", inv_date=None, post=True, expect=200):
        st, js, _, _ = c.req("POST", "/api/vouchers", {
            "vtype": "sale", "date": date, "partner_id": pid, "settlement": "payable", "invoice_symbol": symbol,
            "invoice_no": no, "invoice_date": inv_date or date, "post": post,
            "items": [{"description": "Hàng", "credit_account": "511", "amount": a, "vat_rate": r} for a, r in items]})
        self.assertEqual(st, expect, js)
        return js["voucher"]["id"] if st == 200 else None

    def general(self, c, date, dr, cr, amount):
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "general", "date": date, "description": "Điều chỉnh", "post": True,
                                                       "lines": [{"debit_account": dr, "credit_account": cr, "amount": amount}]})
        self.assertEqual(st, 200, js)

    def vat(self, c, kind, year, no, expect=200):
        st, js, _, _ = c.req("GET", f"/api/tax/vat/return?kind={kind}&year={year}&no={no}")
        self.assertEqual(st, expect, js)
        return js

    def offset(self, c, kind, year, no, expect=200):
        st, js, _, _ = c.req("POST", "/api/tax/vat/offset", {"kind": kind, "year": year, "no": no})
        self.assertEqual(st, expect, js)
        return js

    def tax_vouchers(self, c):
        _, js, _, _ = c.req("GET", "/api/vouchers?vtype=tax")
        return js

    def balance(self, c, account, frm="2026-01-01", to="2027-12-31"):
        _, js, _, _ = c.req("GET", f"/api/reports/ledger?from={frm}&to={to}&account={account}")
        return js["close_d"] - js["close_c"]

    def codes(self, d):
        return {w["code"] for w in d["warnings"]}

    def cit(self, c, year, scope, expect=200):
        st, js, _, _ = c.req("GET", f"/api/tax/cit/calc?year={year}&scope={scope}")
        self.assertEqual(st, expect, js)
        return js

    def cit_adj(self, c, year, scope, values, expect=200):
        st, js, _, _ = c.req("PUT", "/api/tax/cit/adjustments", {"year": year, "scope": scope, "values": values})
        self.assertEqual(st, expect, js)
        return js

    def cit_book(self, c, year, scope, expect=200):
        st, js, _, _ = c.req("POST", "/api/tax/cit/book", {"year": year, "scope": scope})
        self.assertEqual(st, expect, js)
        return js

    def entries(self, c, vid):
        _, js, _, _ = c.req("GET", f"/api/vouchers/{vid}")
        return {(e["account_code"], e["debit"], e["credit"]) for e in js["entries"]}, js


class Scenario(TaxBase):
    """Quý 3/2026: nhiều thuế suất, làm tròn nửa lên, khấu trừ kỳ trước, chuyển kỳ sau."""

    def build(self):
        c = self.new()
        ncc = self.party(c, "supplier", "Nhà cung cấp A", "0101234567")
        kh = self.party(c, "customer", "Khách hàng B", "0309876543")
        # số dư thuế đầu vào chuyển từ quý 2: 20.000.000 x 10 % = 2.000.000
        self.buy(c, ncc, [(20_000_000, 10)], "2026-06-15", no="0000090")
        # mua vào quý 3
        self.buy(c, ncc, [(12_345_675, 10), (5_000_000, 5), (1_005, 8)], "2026-07-10", no="0000101")
        self.buy(c, ncc, [(3_000_000, 0)], "2026-08-05", no="0000102")
        self.buy(c, ncc, [(700_000, None)], "2026-08-20", no="0000103")
        # bán ra quý 3
        self.sell(c, kh, [(10_000_000, 10), (4_000_000, 8), (2_000_000, 5), (1_500_000, 0), (800_000, None)], "2026-07-20", no="0000201")
        self.sell(c, kh, [(12_345_675, 10), (999, 8)], "2026-09-15", no="0000202")
        return c, ncc, kh


class TestVatReturn(Scenario):
    def test_quarter_multi_rate_rounding_carry_forward(self):
        c, _, _ = self.build()
        d = self.vat(c, "quarter", 2026, 3)
        v = d["values"]
        # mua vào: 12.345.675 x 10 % = 1.234.568 (làm tròn nửa lên), 5.000.000 x 5 % = 250.000, 1.005 x 8 % = 80
        self.assertEqual((v["22"], v["23"], v["24"], v["25"]), (2_000_000, 20_346_680, 1_484_648, 1_484_648))
        # bán ra
        self.assertEqual(v["26"], 800_000)
        self.assertEqual(v["29"], 1_500_000)
        self.assertEqual((v["30"], v["31"]), (2_000_000, 100_000))
        self.assertEqual((v["32"], v["33"]), (26_346_674, 2_554_648))   # 8 % gộp vào nhóm 10 %: 1.000.000+320.000+1.234.568+80
        self.assertEqual((v["27"], v["28"]), (29_846_674, 2_654_648))
        self.assertEqual((v["34"], v["35"]), (30_646_674, 2_654_648))
        self.assertEqual(v["36"], 1_170_000)
        # [36]-[22] = -830.000: không phải nộp, còn được khấu trừ chuyển kỳ sau
        self.assertEqual((v["40a"], v["40b"], v["40"], v["41"], v["42"], v["43"]), (0, 0, 0, 830_000, 0, 830_000))
        memo = next(r for r in d["rows"] if r["label"].startswith("Trong đó: hàng hóa, dịch vụ đang giảm"))
        self.assertEqual((memo["value"], memo["tax"]), (4_000_999, 320_080))
        self.assertIn("80.020", memo["note"])
        self.assertEqual(d["period"]["form"], "TT89")
        self.assertEqual(d["period"]["from"], "2026-07-01")
        self.assertEqual(d["period"]["to"], "2026-09-30")
        self.assertEqual(d["period"]["deadline"], "2026-11-02")        # 31/10/2026 là thứ Bảy
        self.assertFalse([r for r in d["rows"] if r["code_value"] == "21"][0]["flag"])
        # chứng từ bù trừ
        self.assertEqual(d["offset"]["amount"], 2_654_648)
        self.assertEqual(d["offset"]["lines"][0]["credit_account"], "1331")
        self.assertEqual(d["blockers"], [])

    def test_offset_balanced_and_carry_to_next_quarter(self):
        c, _, _ = self.build()
        r = self.offset(c, "quarter", 2026, 3)
        self.assertEqual(r["amount"], 2_654_648)
        self.assertTrue(r["voucher_no"].startswith("TX26-"))
        ent, js = self.entries(c, r["voucher_id"])
        self.assertEqual(ent, {("33311", 2_654_648, 0), ("1331", 0, 2_654_648)})
        self.assertEqual(js["voucher"]["vtype"], "tax")
        self.assertEqual(js["voucher"]["status"], "posted")
        self.assertEqual(js["voucher"]["date"], "2026-09-30")
        # sổ cái: TK 33311 về 0, TK 133 còn 830.000 = [43]
        self.assertEqual(self.balance(c, "33311"), 0)
        self.assertEqual(self.balance(c, "133"), 830_000)
        # tính lại sau khi đã có chứng từ bù trừ: số liệu không đổi (chứng từ bù trừ không bị tính vào phát sinh)
        d = self.vat(c, "quarter", 2026, 3)
        self.assertEqual((d["values"]["22"], d["values"]["24"], d["values"]["35"], d["values"]["43"]), (2_000_000, 1_484_648, 2_654_648, 830_000))
        self.assertEqual(d["offset"]["voucher"]["voucher_id"], r["voucher_id"])
        self.assertFalse([w for w in d["warnings"] if w["code"] in ("ledger_in_diff", "ledger_out_diff")])
        # quý 4: [22] = số còn được khấu trừ chuyển sang
        d4 = self.vat(c, "quarter", 2026, 4)
        self.assertEqual(d4["values"]["22"], 830_000)
        self.assertTrue([r for r in d4["rows"] if r["code_value"] == "21"][0]["flag"])
        self.assertEqual(d4["period"]["deadline"], "2027-02-01")        # 31/01/2027 là Chủ nhật

    def test_recreate_does_not_duplicate_and_follows_new_data(self):
        c = self.new()
        ncc = self.party(c)
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(10_000_000, 10)], "2026-08-10")
        self.buy(c, ncc, [(4_000_000, 10)], "2026-08-12")
        d = self.vat(c, "month", 2026, 8)
        v = d["values"]
        self.assertEqual((v["35"], v["25"], v["36"], v["40a"], v["40"], v["41"]), (1_000_000, 400_000, 600_000, 600_000, 600_000, 0))
        self.assertEqual(d["period"]["deadline"], "2026-09-21")          # 20/09/2026 là Chủ nhật
        r1 = self.offset(c, "month", 2026, 8)
        self.assertEqual(r1["amount"], 400_000)
        self.assertEqual(self.balance(c, "33311") * -1, 600_000)         # còn phải nộp = [40]
        self.assertEqual(self.balance(c, "133"), 0)
        # mua thêm rồi lập lại: thuế đầu vào 600.000, bù trừ 600.000, chỉ còn đúng một chứng từ
        self.buy(c, ncc, [(2_000_000, 10)], "2026-08-25", no="0000104")
        r2 = self.offset(c, "month", 2026, 8)
        self.assertTrue(r2["replaced"])
        self.assertEqual(r2["amount"], 600_000)
        vs = self.tax_vouchers(c)
        self.assertEqual(len(vs), 1)
        self.assertEqual(vs[0]["id"], r2["voucher_id"])
        self.assertNotEqual(r1["voucher_id"], r2["voucher_id"])
        self.assertEqual(self.balance(c, "33311") * -1, 400_000)
        self.assertEqual(self.balance(c, "133"), 0)
        # lập lại lần nữa không đổi số liệu
        r3 = self.offset(c, "month", 2026, 8)
        self.assertEqual(r3["amount"], 600_000)
        self.assertEqual(len(self.tax_vouchers(c)), 1)
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(tb["totals"]["pd"], tb["totals"]["pc"])
        # xóa chứng từ bù trừ
        self.assertEqual(c.req("DELETE", "/api/tax/vat/offset?kind=month&year=2026&no=8")[0], 200)
        self.assertEqual(self.tax_vouchers(c), [])
        self.assertEqual(c.req("DELETE", "/api/tax/vat/offset?kind=month&year=2026&no=8")[0], 404)

    def test_payable_case_adjustments_and_refund_inputs(self):
        c = self.new()
        ncc = self.party(c)
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(10_000_000, 10)], "2026-08-10")
        self.buy(c, ncc, [(4_000_000, 10)], "2026-08-12")
        st, js, _, _ = c.req("PUT", "/api/tax/vat/adjustments", {"kind": "month", "year": 2026, "no": 8,
                                                                 "values": {"c37": 50_000, "c38": 20_000, "c40b": 9_999_999, "nd25": 100_000}})
        self.assertEqual(st, 200, js)
        v = js["values"]
        # [25] = 400.000 - 100.000; [36] = 1.000.000 - 300.000 = 700.000; X = 700.000 + 50.000 - 20.000 = 730.000
        self.assertEqual((v["25"], v["36"], v["37"], v["38"]), (300_000, 700_000, 50_000, 20_000))
        self.assertEqual((v["40a"], v["40b"], v["40"]), (730_000, 730_000, 0))      # [40b] bị giới hạn bằng [40a]
        self.assertIn("adj_capped", self.codes(js))
        # điều chỉnh làm [41] dương: nhập [42]
        st, js, _, _ = c.req("PUT", "/api/tax/vat/adjustments", {"kind": "month", "year": 2026, "no": 8,
                                                                 "values": {"c37": None, "c38": None, "c40b": None, "nd25": None, "c39a": 2_000_000, "c42": 1_000_000}})
        self.assertEqual(st, 200, js)
        v = js["values"]
        # X = 600.000 - 0 - 2.000.000 = -1.400.000 -> [41] = 1.400.000, [42] = 1.000.000, [43] = 400.000
        self.assertEqual((v["40a"], v["41"], v["42"], v["43"]), (0, 1_400_000, 1_000_000, 400_000))
        # bù trừ bị giới hạn theo số dư sổ cái (không có số dư kỳ trước, tờ khai có [39a] nhưng sổ cái chưa có): 400.000
        self.assertEqual(js["offset"]["amount"], 400_000)

    def test_listing_sales_and_purchases_and_csv(self):
        c, _, kh = self.build()
        st, js, _, _ = c.req("GET", "/api/tax/vat/listing?kind=quarter&year=2026&no=3&side=sales")
        self.assertEqual(st, 200, js)
        groups = {g["key"]: g for g in js["groups"]}
        self.assertEqual(set(groups), {"none", "r0", "r5", "r8", "r10"})
        self.assertEqual((groups["r10"]["total_value"], groups["r10"]["total_tax"]), (22_345_675, 2_234_568))
        self.assertEqual((groups["r8"]["total_value"], groups["r8"]["total_tax"]), (4_000_999, 320_080))
        row = groups["r10"]["rows"][0]
        self.assertEqual((row["invoice_symbol"], row["invoice_no"], row["invoice_date"], row["partner_tax_code"], row["partner_name"]),
                         ("C26TBB", "0000201", "2026-07-20", "0309876543", "Khách hàng B"))
        self.assertEqual(js["groups"][0]["key"], "none")
        _, js2, _, _ = c.req("GET", "/api/tax/vat/listing?kind=quarter&year=2026&no=3&side=purchases")
        pg = {g["key"]: g for g in js2["groups"]}
        self.assertEqual((pg["r10"]["total_value"], pg["r10"]["total_tax"]), (12_345_675, 1_234_568))
        self.assertEqual(pg["none"]["total_value"], 700_000)
        self.assertEqual(sum(g["total_tax"] for g in js2["groups"]), 1_484_648)
        # CSV có BOM, tiêu đề tiếng Việt, tệp đặt tên theo quy định
        st, _, r, raw = c.req("GET", "/api/tax/vat/listing?kind=quarter&year=2026&no=3&side=sales&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        self.assertIn("Bang_Ke_Ban_Ra_q2026-03.csv", r.getheader("Content-Disposition"))
        text = raw.decode("utf-8-sig")
        self.assertIn("Ký hiệu hóa đơn", text)
        self.assertIn("C26TBB", text)
        st, _, r, raw = c.req("GET", "/api/tax/vat/return?kind=quarter&year=2026&no=3&format=csv")
        self.assertEqual(st, 200)
        text = raw.decode("utf-8-sig")
        self.assertIn("30646674", text)
        self.assertIn("To_Khai_GTGT_q2026-03.csv", r.getheader("Content-Disposition"))

    def test_csv_neutralises_formula_in_partner_name(self):
        c = self.new()
        kh = self.party(c, "customer", "=HYPERLINK(\"http://x\")", "0309876543")
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-10")
        _, _, _, raw = c.req("GET", "/api/tax/vat/listing?kind=month&year=2026&no=8&side=sales&format=csv")
        text = raw.decode("utf-8-sig")
        self.assertNotIn(",=HYPERLINK", text)
        self.assertIn("'=HYPERLINK", text)

    def test_empty_period_and_old_form_and_unsupported_period(self):
        c = self.new()
        d = self.vat(c, "quarter", 2026, 4)
        self.assertTrue([r for r in d["rows"] if r["code_value"] == "21"][0]["flag"])
        self.assertEqual(d["values"]["35"], 0)
        self.assertEqual(d["offset"]["amount"], 0)
        old = self.vat(c, "quarter", 2026, 2)             # trước 01/07/2026: mẫu theo Thông tư 80/2021
        self.assertEqual(old["period"]["form"], "TT80")
        self.assertNotIn("32b", {r["code_value"] for r in old["rows"]})
        self.assertIn("39", {r["code_tax"] for r in old["rows"]})
        new = self.vat(c, "month", 2026, 7)
        self.assertIn("32b", {r["code_value"] for r in new["rows"]})
        self.assertIn("34a", {r["code_value"] for r in new["rows"]})
        # trước 01/07/2025 (trước Luật 48/2024/QH15) không hỗ trợ
        self.vat(c, "quarter", 2025, 2, expect=400)

    def test_deadlines_follow_parameters(self):
        c = self.new()
        self.assertEqual(self.vat(c, "month", 2026, 10)["period"]["deadline"], "2026-11-20")
        self.assertEqual(self.vat(c, "month", 2026, 9)["period"]["deadline"], "2026-10-20")
        self.assertEqual(self.vat(c, "quarter", 2026, 2)["period"]["deadline"], "2026-07-31")
        self.assertEqual(self.vat(c, "month", 2026, 12)["period"]["deadline"], "2027-01-20")


class TestVatWarningsAndBlocks(TaxBase):
    def test_data_quality_warnings(self):
        c = self.new()
        ncc = self.party(c, "supplier", "NCC không MST", None)
        ncc2 = self.party(c, "supplier", "NCC có MST", "0101234567")
        kh = self.party(c, "customer", "KH không MST", None)
        self.buy(c, ncc2, [(1_000_000, 10)], "2026-08-01", symbol="", no="")                      # thiếu ký hiệu, số
        self.buy(c, ncc, [(2_000_000, 10)], "2026-08-02", symbol="C26TAA", no="0000005")          # đối tượng thiếu MST
        self.buy(c, ncc2, [(2_000_000, 10)], "2026-08-03", symbol="C26TAA", no="0000006")
        self.buy(c, ncc2, [(2_000_000, 10)], "2026-08-04", symbol="C26TAA", no="0000006")         # trùng hóa đơn
        self.buy(c, ncc2, [(6_000_000, 10)], "2026-08-05", symbol="C26TAA", no="0000007", settlement="cash")   # tiền mặt 6,6 triệu
        self.buy(c, ncc2, [(1_000_000, 10)], "2026-08-06", symbol="C26TAA", no="0000008", inv_date="2026-05-01")  # ngày hóa đơn ngoài kỳ
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-07")
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-08", no="0000202", post=False)               # nháp
        d = self.vat(c, "month", 2026, 8)
        w = {x["code"]: x for x in d["warnings"]}
        for code in ("invoice_missing", "partner_no_tax_code", "invoice_duplicate", "cash_threshold", "invoice_date_outside", "drafts"):
            self.assertIn(code, w, code)
        self.assertEqual(d["blockers"], [])
        self.assertEqual(w["invoice_missing"]["count"], 1)
        self.assertIn("MH26-00001", w["invoice_missing"]["items"][0])
        self.assertIn("NCC không MST", w["partner_no_tax_code"]["items"][0])
        self.assertEqual(w["drafts"]["count"], 1)
        # chứng từ nháp không vào tờ khai
        self.assertEqual(d["values"]["35"], 100_000)

    def test_unknown_and_expired_rate_block_offset(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        st, js, _, _ = c.req("PUT", "/api/settings", {"settings": {"vat_rates": "0,5,7,8,10"}})
        self.assertEqual(st, 200, js)
        self.sell(c, kh, [(1_000_000, 7), (1_000_000, 10)], "2026-08-10")
        d = self.vat(c, "month", 2026, 8)
        self.assertTrue(d["blockers"])
        self.assertIn("rate_unknown", self.codes(d))
        self.assertEqual(d["other_sales"], {"value": 1_000_000, "tax": 70_000})
        r = self.offset(c, "month", 2026, 8, expect=409)
        self.assertIn("thuế suất", r["error"])
        self.assertEqual(self.tax_vouchers(c), [])
        # thuế suất 8 % hết hiệu lực sau 31/12/2026 (Nghị quyết 204/2025/QH15). Sổ cái từ chối nhập 8 % sau ngày đó, nên giả lập
        # dữ liệu cũ bằng cách tạm nới ngày hết hiệu lực trong Cài đặt: mô-đun thuế vẫn phải chặn kê khai theo bảng tham số thuế.
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"vat8_until": "2099-12-31"}})[0], 200)
        self.sell(c, kh, [(1_000_000, 8)], "2027-02-01", no="0000300")
        d2 = self.vat(c, "month", 2027, 2)
        self.assertTrue(d2["blockers"])
        self.assertIn("rate_unknown", self.codes(d2))
        # trong thời hạn hiệu lực thì hợp lệ
        self.sell(c, kh, [(1_000_000, 8)], "2026-12-31", no="0000301")
        self.assertEqual(self.vat(c, "month", 2026, 12)["blockers"], [])

    def test_period_overlap_between_month_and_quarter(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        ncc = self.party(c)
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-10")
        self.buy(c, ncc, [(500_000, 10)], "2026-08-11")
        self.offset(c, "month", 2026, 8)
        r = self.offset(c, "quarter", 2026, 3, expect=409)
        self.assertIn("trùng", r["error"])
        self.assertEqual(len(self.tax_vouchers(c)), 1)

    def test_lock_date_blocks_offset(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        ncc = self.party(c)
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-10")
        self.buy(c, ncc, [(500_000, 10)], "2026-08-11")
        self.offset(c, "month", 2026, 8)
        vid = self.tax_vouchers(c)[0]["id"]
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-08-31"}})[0], 200)
        # kỳ đã khóa: không lập lại, không xóa, không sửa điều chỉnh; chứng từ cũ còn nguyên
        self.offset(c, "month", 2026, 8, expect=409)
        self.assertEqual(c.req("DELETE", "/api/tax/vat/offset?kind=month&year=2026&no=8")[0], 409)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {"kind": "month", "year": 2026, "no": 8, "values": {"c37": 1}})[0], 409)
        self.assertEqual([v["id"] for v in self.tax_vouchers(c)], [vid])
        # kỳ chưa có chứng từ bù trừ nằm trong thời gian khóa: không lập được, không để lại gì
        self.sell(c, kh, [(1_000_000, 10)], "2026-09-10", no="0000203")
        self.buy(c, ncc, [(500_000, 10)], "2026-09-11", no="0000105")
        c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-10-31"}})
        self.offset(c, "month", 2026, 9, expect=409)
        self.assertEqual([v["id"] for v in self.tax_vouchers(c)], [vid])

    def test_recreate_is_atomic_when_creation_fails(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        ncc = self.party(c)
        self.sell(c, kh, [(1_000_000, 10)], "2026-08-10")
        self.buy(c, ncc, [(500_000, 10)], "2026-08-11")
        r1 = self.offset(c, "month", 2026, 8)
        # ngừng dùng TK 33311 làm bước tạo chứng từ mới thất bại sau khi xóa chứng từ cũ: toàn bộ phải hoàn tác
        self.assertEqual(c.req("PUT", "/api/accounts/33311", {"active": False})[0], 200)
        self.offset(c, "month", 2026, 8, expect=400)
        vs = self.tax_vouchers(c)
        self.assertEqual([v["id"] for v in vs], [r1["voucher_id"]])
        self.assertEqual(self.balance(c, "133"), 0)
        self.assertEqual(self.balance(c, "33311") * -1, 50_000)

    def test_input_vat_on_1332_is_allocated_after_1331(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        ncc = self.party(c)
        # thuế đầu vào TSCĐ ghi trực tiếp vào TK 1332: Nợ 1332 Có 331
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-08-02", "post": True, "description": "Thuế TSCĐ",
                                                       "lines": [{"debit_account": "1332", "credit_account": "331", "amount": 300_000, "partner_id": ncc}]})
        self.assertEqual(st, 200, js)
        self.buy(c, ncc, [(1_000_000, 10)], "2026-08-03")     # 1331: 100.000
        self.sell(c, kh, [(3_000_000, 10)], "2026-08-10")      # đầu ra 300.000
        d = self.vat(c, "month", 2026, 8)
        self.assertIn("ledger_in_diff", self.codes(d))         # 300.000 ghi trực tiếp không có trong chứng từ Mua hàng
        # tờ khai chỉ lấy theo chứng từ Mua hàng: [25] = 100.000; bù trừ 100.000
        self.assertEqual(d["values"]["25"], 100_000)
        r = self.offset(c, "month", 2026, 8)
        ent, _ = self.entries(c, r["voucher_id"])
        self.assertEqual(ent, {("33311", 100_000, 0), ("1331", 0, 100_000)})
        self.assertEqual(self.balance(c, "1332"), 300_000)


class TestVatBadInputPermissionsIsolation(TaxBase):
    def test_bad_query_values(self):
        c = self.new()
        for qs in ("kind=quarter&year=２０２６&no=3",            # chữ số toàn chiều rộng
                   "kind=quarter&year=2026&no=５",
                   "kind=week&year=2026&no=1", "kind=quarter&year=2026&no=0", "kind=quarter&year=2026&no=5",
                   "kind=month&year=2026&no=13", "kind=month&year=2026&no=-1", "kind=month&year=99999999999999999999&no=1",
                   "kind=month&year=1999&no=1", "kind=month&year=2101&no=1", "kind=month&year=2026", "year=2026&no=1",
                   "kind=month&year=2026&no=1.5", "kind=month&year=%202026&no=1"):
            self.assertEqual(c.req("GET", "/api/tax/vat/return?" + quote(qs, safe="=&%"))[0], 400, qs)
        self.assertEqual(c.req("GET", "/api/tax/vat/listing?kind=month&year=2026&no=8&side=other")[0], 400)
        self.assertEqual(c.req("GET", "/api/tax/cit/calc?year=" + quote("２０２６") + "&scope=Q1")[0], 400)
        self.assertEqual(c.req("GET", "/api/tax/cit/calc?year=2026&scope=Q5")[0], 400)
        self.assertEqual(c.req("GET", "/api/tax/cit/calc?year=2026&scope=q1")[0], 400)
        self.assertEqual(c.req("GET", "/api/tax/cit/calc?year=2024&scope=Q1")[0], 400)     # trước kỳ tính thuế 2025
        self.assertEqual(c.req("GET", "/api/tax/cit/losses?year=-5")[0], 400)

    def test_bad_adjustment_bodies(self):
        c = self.new()
        base = {"kind": "month", "year": 2026, "no": 8}
        bad = [{"c37": -1}, {"c37": 10**13 + 1}, {"c37": 10**40}, {"c37": True}, {"c37": "１２"}, {"c37": "12"}, {"c37": 1.5}, {"c37": [1]},
               {"c37": float("nan")}, {"zz": 1}, {"c37": {"a": 1}}]
        for values in bad:
            st = c.req("PUT", "/api/tax/vat/adjustments", {**base, "values": values})[0]
            self.assertEqual(st, 400, values)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "values": []})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "values": None})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", [1, 2])[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "no": "８", "values": {"c37": 1}})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "kind": "x", "values": {"c37": 1}})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "year": True, "values": {"c37": 1}})[0], 400)
        self.assertEqual(c.req("POST", "/api/tax/vat/offset", {"kind": "month", "year": 2026})[0], 400)
        self.assertEqual(c.req("POST", "/api/tax/vat/offset", [1])[0], 400)
        # giá trị hợp lệ lớn nhất được chấp nhận
        self.assertEqual(c.req("PUT", "/api/tax/vat/adjustments", {**base, "values": {"c37": 10**13}})[0], 200)

    def test_bad_cit_bodies(self):
        c = self.new()
        for values in ({"b4": -1}, {"b4": 10**13 + 1}, {"b4": True}, {"b4": "１"}, {"b4": 2.5}, {"zz": 1}, {"linked": "yes"}, {"rate_override": 16},
                       {"rate_override": 101}, {"prev_months": 0}, {"prev_months": 13}, {"g2": -5}):
            self.assertEqual(c.req("PUT", "/api/tax/cit/adjustments", {"year": 2026, "scope": "Q1", "values": values})[0], 400, values)
        self.assertEqual(c.req("PUT", "/api/tax/cit/adjustments", {"year": 2026, "scope": "Q9", "values": {"b4": 1}})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/adjustments", {"year": 2024, "scope": "Q1", "values": {"b4": 1}})[0], 400)
        self.assertEqual(c.req("POST", "/api/tax/cit/book", {"year": "２０２６", "scope": "Q1"})[0], 400)
        self.assertEqual(c.req("POST", "/api/tax/cit/book", {"year": 2026, "scope": "Z"})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": 2024, "amount": 0})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": 2024, "amount": 100, "used_prior": 101})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": "２０２４", "amount": 100})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": 2024, "amount": -100})[0], 400)
        self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": 2024, "amount": 10**14})[0], 400)
        self.assertEqual(c.req("DELETE", "/api/tax/cit/losses?loss_year=" + quote("２０２４"))[0], 400)
        self.assertEqual(c.req("DELETE", "/api/tax/cit/losses?loss_year=2024")[0], 404)
        self.assertEqual(c.req("DELETE", "/api/tax/cit/book?year=2026&scope=Q1")[0], 404)

    def test_roles(self):
        owner, _ = self.register()
        kh = self.party(owner, "customer", "KH", "0309876543")
        self.sell(owner, kh, [(1_000_000, 10)], "2026-08-10")
        n = next(_seq)
        users = {}
        for role in ("accountant", "viewer"):
            self.assertEqual(owner.req("POST", "/api/users", {"username": f"{role}{n}", "full_name": role, "role": role, "password": TEMP_PW})[0], 200)
            cl = Client(self.port)
            self.assertEqual(cl.req("POST", "/api/login", {"username": f"{role}{n}", "password": TEMP_PW})[0], 200)
            self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
            users[role] = cl
        view, acc = users["viewer"], users["accountant"]
        anon = Client(self.port)
        for path in ("/api/tax/vat/return?kind=month&year=2026&no=8", "/api/tax/params", "/api/tax/cit/calc?year=2026&scope=Y",
                     "/api/tax/vat/listing?kind=month&year=2026&no=8&side=sales", "/api/tax/cit/losses?year=2026"):
            self.assertEqual(anon.req("GET", path)[0], 401, path)
            self.assertEqual(view.req("GET", path)[0], 200, path)       # người chỉ xem được đọc
        body = {"kind": "month", "year": 2026, "no": 8}
        self.assertEqual(view.req("PUT", "/api/tax/vat/adjustments", {**body, "values": {"c37": 1}})[0], 403)
        self.assertEqual(view.req("POST", "/api/tax/vat/offset", body)[0], 403)
        self.assertEqual(view.req("DELETE", "/api/tax/vat/offset?kind=month&year=2026&no=8")[0], 403)
        self.assertEqual(view.req("PUT", "/api/tax/cit/adjustments", {"year": 2026, "scope": "Y", "values": {"b4": 1}})[0], 403)
        self.assertEqual(view.req("POST", "/api/tax/cit/book", {"year": 2026, "scope": "Y"})[0], 403)
        self.assertEqual(view.req("PUT", "/api/tax/cit/losses", {"loss_year": 2024, "amount": 5})[0], 403)
        self.assertEqual(anon.req("POST", "/api/tax/vat/offset", body)[0], 401)
        self.assertEqual(acc.req("PUT", "/api/tax/params", {"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": "14"})[0], 403)
        self.assertEqual(acc.req("PUT", "/api/tax/vat/adjustments", {**body, "values": {"c37": 1}})[0], 200)
        self.assertEqual(acc.req("POST", "/api/tax/vat/offset", body)[0], 200)
        # không có tiêu đề chống CSRF thì ghi bị từ chối
        self.assertEqual(owner.req("POST", "/api/tax/vat/offset", body, csrf=False)[0], 403)

    def test_tenant_isolation(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        kh = self.party(a, "customer", "KH của A", "0309876543")
        ncc = self.party(a)
        self.sell(a, kh, [(10_000_000, 10)], "2026-08-10")
        self.buy(a, ncc, [(2_000_000, 10)], "2026-08-11")
        ra = self.offset(a, "month", 2026, 8)
        self.assertEqual(ra["amount"], 200_000)
        self.assertEqual(a.req("PUT", "/api/tax/vat/adjustments", {"kind": "month", "year": 2026, "no": 8, "values": {"c32a": 777}})[0], 200)
        db_ = self.vat(b, "month", 2026, 8)
        self.assertEqual(db_["counts"], {"sales": 0, "purchases": 0})
        self.assertEqual((db_["values"]["35"], db_["values"]["25"], db_["values"]["32a"]), (0, 0, 0))
        self.assertIsNone(db_["offset"]["voucher"])
        self.assertEqual(db_["adjustments"], {})
        # B lập bù trừ cho cùng kỳ: không đụng chứng từ của A
        rb = self.offset(b, "month", 2026, 8)
        self.assertEqual((rb["amount"], rb["voucher_id"]), (0, None))
        self.assertEqual(len(self.tax_vouchers(a)), 1)
        self.assertEqual(self.tax_vouchers(b), [])
        # B không xóa được chứng từ bù trừ của A
        self.assertEqual(b.req("DELETE", "/api/tax/vat/offset?kind=month&year=2026&no=8")[0], 404)
        self.assertEqual(b.req("DELETE", f"/api/vouchers/{ra['voucher_id']}")[0], 404)
        self.assertEqual(len(self.tax_vouchers(a)), 1)
        # thuế TNDN: dữ liệu, điều chỉnh, lỗ, ghi sổ tách biệt
        self.general(a, "2026-02-10", "111", "711", 1_000_000_000)
        self.assertEqual(a.req("PUT", "/api/tax/cit/losses", {"loss_year": 2025, "amount": 400_000_000})[0], 200)
        self.assertEqual(self.cit_adj(a, 2026, "Q1", {"b4": 5})["adjustments"]["b4"], 5)
        self.cit_book(a, 2026, "Q1")
        cb = self.cit(b, 2026, "Q1")
        self.assertEqual((cb["summary"]["a1"], cb["adjustments"]["b4"], cb["losses"], cb["booked"]), (0, 0, [], None))
        self.assertEqual(b.req("DELETE", "/api/tax/cit/book?year=2026&scope=Q1")[0], 404)
        self.assertEqual(b.req("DELETE", "/api/tax/cit/losses?loss_year=2025")[0], 404)


class TestParams(TaxBase):
    def test_parameter_table_has_validity_source_and_status(self):
        c = self.new()
        st, js, _, _ = c.req("GET", "/api/tax/params")
        self.assertEqual(st, 200)
        rows = js["rows"]
        for r in rows:
            for k in ("code", "value", "valid_from", "valid_to", "source_doc", "source_clause", "source_url", "verify_status", "verified_note"):
                self.assertIn(k, r)
            self.assertIn(r["verify_status"], ("verified", "secondary", "unverified"))
            self.assertTrue(r["source_doc"])
        by = {(r["code"], r["valid_from"]): r for r in rows}
        r8 = by[("vat_rate_8", "2025-07-01")]
        self.assertEqual((r8["value"], r8["valid_to"], r8["verify_status"]), ("8", "2026-12-31", "verified"))
        self.assertTrue(r8["source_url"].startswith("https://"))
        self.assertEqual(by[("cit_tier1_rate", "2025-01-01")]["value"], "15")
        self.assertEqual(by[("cit_tier2_rate", "2025-01-01")]["value"], "17")
        self.assertEqual(by[("cit_rate_standard", "2025-01-01")]["value"], "20")
        self.assertEqual(by[("cit_loss_carry_years", "2025-01-01")]["value"], "5")
        self.assertFalse(js["customized"])
        self.assertTrue({r["verify_status"] for r in rows} >= {"verified", "secondary", "unverified"})

    def test_owner_edit_changes_computation_and_stays_in_tenant(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        for c in (a, b):
            kh = self.party(c, "customer", "KH", "0309876543")
            self.sell_cit_year(c, 2025, 1_000_000_000)
            self.general(c, "2026-02-10", "111", "711", 1_000_000_000)
        base = self.cit(a, 2026, "Q1")
        self.assertEqual((base["rate"], base["summary"]["tax_ytd"]), (15, 150_000_000))
        st, js, _, _ = a.req("PUT", "/api/tax/params", {"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": 14,
                                                        "verify_status": "verified", "verified_note": "Đã đối chiếu Công báo"})
        self.assertEqual(st, 200, js)
        self.assertTrue(js["customized"])
        row = next(r for r in js["rows"] if r["code"] == "cit_tier1_rate")
        self.assertEqual((row["value"], row["verify_status"]), ("14", "verified"))
        self.assertEqual(self.cit(a, 2026, "Q1")["summary"]["tax_ytd"], 140_000_000)
        self.assertEqual(self.cit(b, 2026, "Q1")["summary"]["tax_ytd"], 150_000_000)       # doanh nghiệp khác không đổi
        # hạn hiệu lực: đóng thuế suất 8 % từ 01/12/2026 thì chứng từ tháng 12 bị chặn
        kh = self.party(a, "customer", "KH2", "0309876544")
        self.sell(a, kh, [(1_000_000, 8)], "2026-12-15")
        self.assertEqual(self.vat(a, "month", 2026, 12)["blockers"], [])
        self.assertEqual(a.req("PUT", "/api/tax/params", {"code": "vat_rate_8", "valid_from": "2025-07-01", "valid_to": "2026-11-30"})[0], 200)
        self.assertTrue(self.vat(a, "month", 2026, 12)["blockers"])

    def sell_cit_year(self, c, year, amount):
        kh = self.party(c, "customer", f"KH{year}-{amount}", "0309876543")
        self.sell(c, kh, [(amount, None)], f"{year}-03-10", symbol="C25TBB", no=f"{amount % 100000:07d}")

    def test_param_edit_validation(self):
        owner, _ = self.register()
        put = lambda body: owner.req("PUT", "/api/tax/params", body)[0]
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": "-5"}), 400)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": "１５"}), 400)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": True}), 400)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "value": "1" * 20}), 400)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "verify_status": "ok"}), 400)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-01-01", "valid_to": "2024-01-01"}), 400)
        self.assertEqual(put({"code": "khong_co", "valid_from": "2025-01-01", "value": "1"}), 404)
        self.assertEqual(put({"code": "cit_tier1_rate", "valid_from": "2025-1-1", "value": "1"}), 400)
        self.assertEqual(put({"code": "../x", "valid_from": "2025-01-01"}), 400)
        self.assertEqual(put({"code": "cit_turnover_basis", "valid_from": "2025-01-01", "value": "abc"}), 400)
        self.assertEqual(put({"code": "cit_turnover_basis", "valid_from": "2025-01-01", "value": "gross"}), 200)


class TestCitRates(TaxBase):
    def prior_rate(self, sale, extra=None, expense=None):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(sale, None)], "2025-03-10", symbol="C25TBB", no="0000001")
        for dr, cr, amount, date in extra or []:
            self.general(c, date, dr, cr, amount)
        return c, self.cit(c, 2026, "Q1")

    def test_tier_boundaries(self):
        cases = [(3_000_000_000, 15), (3_000_000_001, 17), (50_000_000_000, 17), (50_000_000_001, 20), (1, 15)]
        for sale, rate in cases:
            _, d = self.prior_rate(sale)
            self.assertEqual(d["rate"], rate, sale)
            self.assertEqual(d["prev_turnover"]["value"], sale)
        # doanh thu tài chính và thu nhập khác cộng vào: 2.999.999.999 + 2 = 3.000.000.001 -> 17 %
        _, d = self.prior_rate(2_999_999_999, [("111", "711", 2, "2025-04-01")])
        self.assertEqual((d["rate"], d["prev_turnover"]["value"]), (17, 3_000_000_001))
        # theo cách tính 'net', các khoản giảm trừ doanh thu được trừ: 3,1 tỷ - 0,1 tỷ = 3 tỷ -> 15 %
        _, d = self.prior_rate(3_100_000_000, [("521", "111", 100_000_000, "2025-04-01")])
        self.assertEqual((d["rate"], d["prev_turnover"]["value"], d["prev_turnover"]["basis"]), (15, 3_000_000_000, "net"))

    def test_basis_parameter_switches_to_gross(self):
        c, d = self.prior_rate(3_100_000_000, [("521", "111", 100_000_000, "2025-04-01")])
        self.assertEqual(d["rate"], 15)
        self.assertEqual(c.req("PUT", "/api/tax/params", {"code": "cit_turnover_basis", "valid_from": "2025-01-01", "value": "gross"})[0], 200)
        d = self.cit(c, 2026, "Q1")
        self.assertEqual((d["rate"], d["prev_turnover"]["value"]), (17, 3_100_000_000))

    def test_no_prior_data_override_linked_and_partial_year(self):
        c = self.new()
        d = self.cit(c, 2026, "Q1")
        self.assertEqual((d["rate"], d["prev_turnover"]["known"]), (20, False))
        self.assertIn("rate_unknown", self.codes(d))
        # doanh nghiệp mới thành lập tự chọn thuế suất theo doanh thu dự kiến
        self.assertEqual(self.cit_adj(c, 2026, "Q1", {"rate_override": 15})["rate"], 15)
        self.assertEqual(self.cit_adj(c, 2026, "Q1", {"rate_override": 17})["rate"], 17)
        # diện loại trừ (công ty con, liên kết) áp dụng thuế suất phổ thông dù đã chọn
        self.assertEqual(self.cit_adj(c, 2026, "Q1", {"linked": True})["rate"], 20)
        self.assertEqual(self.cit_adj(c, 2026, "Q1", {"linked": False, "rate_override": None})["rate"], 20)
        # năm trước hoạt động 4 tháng: 1 tỷ x 12 / 4 = 3 tỷ -> 15 %; hoạt động 3 tháng: 4 tỷ -> 17 %
        c2 = self.new()
        kh = self.party(c2, "customer", "KH", "0309876543")
        self.sell(c2, kh, [(1_000_000_000, None)], "2025-09-10", symbol="C25TBB", no="0000001")
        self.assertEqual(self.cit_adj(c2, 2026, "Q1", {"prev_months": 4})["rate"], 15)
        self.assertEqual(self.cit_adj(c2, 2026, "Q1", {"prev_months": 3})["rate"], 17)
        self.assertEqual(self.cit_adj(c2, 2026, "Q1", {"prev_months": 12})["rate"], 15)


class TestCitScenario(TaxBase):
    def test_quarterly_and_annual_with_loss_carry_forward(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        # năm 2025: doanh thu 5 tỷ, chi phí 6 tỷ -> lỗ 1 tỷ; doanh thu 5 tỷ là căn cứ thuế suất 17 % của năm 2026
        self.sell(c, kh, [(5_000_000_000, None)], "2025-06-10", symbol="C25TBB", no="0000001")
        self.general(c, "2025-07-10", "6428", "111", 6_000_000_000)
        y25 = self.cit(c, 2025, "Y")
        self.assertEqual((y25["summary"]["a1"], y25["summary"]["tax_ytd"], y25["summary"]["loss_created"]), (-1_000_000_000, 0, 1_000_000_000))
        r = self.cit_book(c, 2025, "Y")
        self.assertEqual((r["delta"], r["voucher_id"]), (0, None))       # lỗ thì không có chi phí thuế, không lập chứng từ
        _, ls, _, _ = c.req("GET", "/api/tax/cit/losses?year=2026")
        self.assertEqual((ls["available"], ls["carry_years"], ls["rows"][0]["last_year"]), (1_000_000_000, 5, 2030))
        # quý 1/2026: lợi nhuận 3 tỷ - 1 tỷ = 2 tỷ; cộng chi phí không được trừ 100 triệu; trừ lỗ 1 tỷ -> 1,1 tỷ x 17 %
        self.sell(c, kh, [(3_000_000_000, None)], "2026-02-10", symbol="C26TBB", no="0000001")
        self.general(c, "2026-02-20", "6428", "111", 1_000_000_000)
        self.cit_adj(c, 2026, "Q1", {"b4": 100_000_000})
        q1 = self.cit(c, 2026, "Q1")
        s = q1["summary"]
        self.assertEqual((s["a1"], s["b13"], s["c3"], s["c4"], q1["rate"], s["tax_ytd"], s["delta"]),
                         (2_000_000_000, 2_100_000_000, 1_000_000_000, 1_100_000_000, 17, 187_000_000, 187_000_000))
        self.assertEqual(q1["deadline"], None)                          # hạn quý 1 nằm ở tháng 4/2026, trước khi quy tắc mới có hiệu lực
        self.assertEqual(q1["expense_account"], "82111")               # TK 8211 có tài khoản con nên không hạch toán trực tiếp được
        b1 = self.cit_book(c, 2026, "Q1")
        ent, js = self.entries(c, b1["voucher_id"])
        self.assertEqual(ent, {("82111", 187_000_000, 0), ("3334", 0, 187_000_000)})
        self.assertEqual((js["voucher"]["vtype"], js["voucher"]["date"], js["voucher"]["status"]), ("tax", "2026-03-31", "posted"))
        # quý 2/2026 (lũy kế): thêm lợi nhuận 1 tỷ - 0,4 tỷ; chi phí không được trừ lũy kế 150 triệu; thu nhập miễn thuế 50 triệu
        self.sell(c, kh, [(1_000_000_000, None)], "2026-05-10", symbol="C26TBB", no="0000002")
        self.general(c, "2026-05-20", "6428", "111", 400_000_000)
        self.cit_adj(c, 2026, "Q2", {"b4": 150_000_000, "c2": 50_000_000})
        q2 = self.cit(c, 2026, "Q2")
        s = q2["summary"]
        self.assertEqual((s["a1"], s["b13"], s["c3"], s["c4"], s["tax_ytd"], s["booked_before"], s["delta"]),
                         (2_600_000_000, 2_750_000_000, 1_000_000_000, 1_700_000_000, 289_000_000, 187_000_000, 102_000_000))
        self.assertEqual(q2["deadline"], "2026-07-31")
        b2 = self.cit_book(c, 2026, "Q2")
        self.assertEqual(self.entries(c, b2["voucher_id"])[0], {("82111", 102_000_000, 0), ("3334", 0, 102_000_000)})
        # ghi lại quý 1 khi quý 2 đã ghi: bị chặn; xóa quý 1 cũng bị chặn
        self.cit_book(c, 2026, "Q1", expect=409)
        self.assertEqual(c.req("DELETE", "/api/tax/cit/book?year=2026&scope=Q1")[0], 409)
        # quyết toán năm 2026
        self.cit_adj(c, 2026, "Y", {"b4": 150_000_000, "b7": 20_000_000, "b12": 10_000_000, "c2": 50_000_000})
        y = self.cit(c, 2026, "Y")
        s = y["summary"]
        by = {r["code"]: r["value"] for r in y["rows"]}
        self.assertEqual((by["A1"], by["B1"], by["B8"], by["B13"], by["C1"], by["C2"], by["C3"], by["C4"], by["C7"], by["C7a"], by["C9"], by["C17"], by["E1"]),
                         (2_600_000_000, 170_000_000, 10_000_000, 2_760_000_000, 2_760_000_000, 50_000_000, 1_000_000_000, 1_710_000_000,
                          1_710_000_000, 17, 290_700_000, 290_700_000, 290_700_000))
        self.assertEqual((s["booked_before"], s["delta"], s["g2"]), (289_000_000, 1_700_000, 0))
        self.assertEqual(y["deadline"], "2027-03-31")
        self.assertIn("provisional_low", self.codes(y))                  # chưa tạm nộp đồng nào
        self.assertEqual(by["H1"], 290_700_000)
        by_ = self.cit_book(c, 2026, "Y")
        self.assertEqual(self.entries(c, by_["voucher_id"])[0], {("82111", 1_700_000, 0), ("3334", 0, 1_700_000)})
        # ghi sổ không đổi chỉ tiêu 50 (lợi nhuận trước thuế) và tổng chi phí thuế đã ghi bằng thuế quyết toán
        self.assertEqual(self.cit(c, 2026, "Y")["summary"]["a1"], 2_600_000_000)
        self.assertEqual(self.balance(c, "3334") * -1, 290_700_000)
        self.assertEqual(self.balance(c, "82111"), 290_700_000)
        # ghi lại quyết toán: thay chứng từ, không nhân đôi; số lỗ đã dùng không bị ghi hai lần
        again = self.cit_book(c, 2026, "Y")
        self.assertTrue(again["replaced"])
        self.assertEqual(self.balance(c, "3334") * -1, 290_700_000)
        self.assertEqual(len(self.tax_vouchers(c)), 3)
        # năm 2027: lỗ 2025 đã dùng hết trong quyết toán 2026
        _, ls27, _, _ = c.req("GET", "/api/tax/cit/losses?year=2027")
        self.assertEqual((ls27["available"], ls27["rows"][0]["used_in_system"], ls27["rows"][0]["remaining"]), (0, 1_000_000_000, 0))
        # xóa ghi sổ quyết toán 2026: hoàn lại lỗ, bỏ chứng từ
        self.assertEqual(c.req("DELETE", "/api/tax/cit/book?year=2026&scope=Y")[0], 200)
        _, ls27, _, _ = c.req("GET", "/api/tax/cit/losses?year=2027")
        self.assertEqual(ls27["available"], 1_000_000_000)
        self.assertEqual(len(self.tax_vouchers(c)), 2)
        self.assertEqual(self.balance(c, "3334") * -1, 289_000_000)

    def test_provisional_decrease_posts_reversal(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(1_000_000_000, None)], "2026-02-10", symbol="C26TBB", no="0000001")
        q1 = self.cit(c, 2026, "Q1")
        self.assertEqual((q1["rate"], q1["summary"]["tax_ytd"]), (20, 200_000_000))     # không có số liệu năm trước: thuế suất phổ thông
        self.cit_book(c, 2026, "Q1")
        self.general(c, "2026-05-10", "6428", "111", 500_000_000)
        q2 = self.cit(c, 2026, "Q2")
        self.assertEqual((q2["summary"]["tax_ytd"], q2["summary"]["delta"]), (100_000_000, -100_000_000))
        r = self.cit_book(c, 2026, "Q2")
        self.assertEqual(self.entries(c, r["voucher_id"])[0], {("3334", 100_000_000, 0), ("82111", 0, 100_000_000)})
        self.assertEqual(self.balance(c, "3334") * -1, 100_000_000)
        # ghi lại quý 2 không đổi số dư
        self.cit_book(c, 2026, "Q2")
        self.assertEqual(self.balance(c, "3334") * -1, 100_000_000)
        self.assertEqual(len(self.tax_vouchers(c)), 2)
        # lập sổ ngày 30/06 bị chặn khi kỳ đã khóa; quý 3 chưa khóa vẫn ghi được
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-06-30"}})[0], 200)
        self.cit_book(c, 2026, "Q2", expect=409)
        self.assertEqual(self.cit_adj(c, 2026, "Q3", {"b4": 1})["adjustments"]["b4"], 1)
        self.assertEqual(c.req("PUT", "/api/tax/cit/adjustments", {"year": 2026, "scope": "Q2", "values": {"b4": 9}})[0], 409)
        r3 = self.cit_book(c, 2026, "Q3")
        self.assertEqual((r3["delta"], r3["voucher_id"]), (0, None))     # 500.000.001 x 20 % làm tròn = 100.000.000, bằng số đã ghi

    def test_zero_tax_and_loss_year_has_no_voucher(self):
        c = self.new()
        self.general(c, "2026-02-10", "6428", "111", 100_000_000)
        d = self.cit(c, 2026, "Q1")
        self.assertEqual((d["summary"]["a1"], d["summary"]["tax_ytd"], d["summary"]["delta"]), (-100_000_000, 0, 0))
        r = self.cit_book(c, 2026, "Q1")
        self.assertEqual((r["voucher_id"], r["delta"]), (None, 0))
        self.assertEqual(self.tax_vouchers(c), [])

    def test_manual_losses_expiry_and_fifo(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        for ly, amount, prior in ((2020, 500_000_000, 0), (2021, 300_000_000, 100_000_000), (2022, 50_000_000, 0)):
            self.assertEqual(c.req("PUT", "/api/tax/cit/losses", {"loss_year": ly, "amount": amount, "used_prior": prior, "note": "Nhập tay"})[0], 200)
        self.sell(c, kh, [(1_000_000_000, None)], "2026-02-10", symbol="C26TBB", no="0000001")
        self.general(c, "2026-02-20", "6428", "111", 900_000_000)
        # lợi nhuận 100 triệu: lỗ 2020 hết hạn (chuyển 2021-2025); lỗ 2021 còn 200 triệu dùng trước (2021 + 5 = 2026), lỗ 2022 sau đó
        d = self.cit(c, 2026, "Q1")
        rows = {x["loss_year"]: x for x in d["losses"]}
        self.assertTrue(rows[2020]["expired"] and not rows[2020]["eligible"])
        self.assertTrue(rows[2021]["eligible"] and rows[2021]["remaining"] == 200_000_000)
        self.assertIn("loss_expired", self.codes(d))
        s = d["summary"]
        self.assertEqual((s["a1"], s["c3"], s["c4"], s["tax_ytd"]), (100_000_000, 100_000_000, 0, 0))
        self.assertEqual(d["loss_uses"], [{"loss_year": 2021, "amount": 100_000_000}])
        # lợi nhuận 600 triệu: dùng hết lỗ 2021 (200 triệu) rồi lỗ 2022 (50 triệu) -> 350 triệu x 20 % = 70 triệu
        self.general(c, "2026-03-01", "111", "711", 500_000_000)
        d = self.cit(c, 2026, "Q1")
        s = d["summary"]
        self.assertEqual((s["a1"], s["c3"], s["c4"], s["tax_ytd"]), (600_000_000, 250_000_000, 350_000_000, 70_000_000))
        self.assertEqual(d["loss_uses"], [{"loss_year": 2021, "amount": 200_000_000}, {"loss_year": 2022, "amount": 50_000_000}])
        # sang năm 2027: lỗ 2021 hết hạn, lỗ 2022 còn dùng được đến 2027
        _, ls, _, _ = c.req("GET", "/api/tax/cit/losses?year=2027")
        by = {x["loss_year"]: x for x in ls["rows"]}
        self.assertTrue(by[2021]["expired"])
        self.assertEqual(ls["available"], 50_000_000)
        # xóa khoản lỗ nhập tay
        self.assertEqual(c.req("DELETE", "/api/tax/cit/losses?loss_year=2022")[0], 200)
        _, ls, _, _ = c.req("GET", "/api/tax/cit/losses?year=2027")
        self.assertEqual(ls["available"], 0)

    def test_provisional_payment_suggestion_excludes_booking_vouchers(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(1_000_000_000, None)], "2026-02-10", symbol="C26TBB", no="0000001")
        self.cit_book(c, 2026, "Q1")                               # Có 3334 200 triệu
        self.general(c, "2026-04-30", "3334", "111", 150_000_000)  # đã tạm nộp 150 triệu
        y = self.cit(c, 2026, "Y")
        self.assertEqual((y["summary"]["g2_suggested"], y["summary"]["g2"]), (150_000_000, 150_000_000))
        by = {r["code"]: r["value"] for r in y["rows"]}
        self.assertEqual((by["E1"], by["G2"], by["H1"], by["I1"]), (200_000_000, 150_000_000, 50_000_000, 50_000_000))
        self.assertIn("provisional_low", self.codes(y))           # 150/200 = 75 %: thấp hơn 80 %
        # ghi đè số tạm nộp
        y2 = self.cit_adj(c, 2026, "Y", {"g2": 160_000_000})
        self.assertEqual({r["code"]: r["value"] for r in y2["rows"]}["G2"], 160_000_000)
        self.assertNotIn("provisional_low", self.codes(y2))

    def test_csv_exports(self):
        c = self.new()
        kh = self.party(c, "customer", "KH", "0309876543")
        self.sell(c, kh, [(1_000_000_000, None)], "2026-02-10", symbol="C26TBB", no="0000001")
        st, _, r, raw = c.req("GET", "/api/tax/cit/calc?year=2026&scope=Q1&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        self.assertIn("Thue_TNDN_2026_Q1.csv", r.getheader("Content-Disposition"))
        text = raw.decode("utf-8-sig")
        self.assertIn("A1", text)
        self.assertIn("200000000", text)


if __name__ == "__main__":
    unittest.main()
