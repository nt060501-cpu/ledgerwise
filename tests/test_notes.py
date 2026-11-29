"""Kiểm thử mô-đun Bản thuyết minh báo cáo tài chính (Mẫu B09-DN) bản nháp: app/notes.py, app/modules/mod_notes.py.

Kịch bản chính (năm 2026, số liệu tính tay) dựng một doanh nghiệp có số dư đầu năm ngày 31/12/2025 và các nghiệp vụ trong năm:
tiền, hàng tồn kho, TSCĐ có tăng và giảm, vay ngắn hạn và dài hạn, thuế theo từng loại, vốn chủ sở hữu có kết chuyển lãi lỗ.
Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_notes -v   (từ thư mục gốc dự án)
"""
import json
import sqlite3
import unittest

from tests.test_app import Base, Client
from tests.test_foundation import Mixin

M = 1_000_000


def sec(d, no):
    return next(s for s in d["sections"] if s["no"] == no)


def row(s, label, nth=0, contains=False):
    hit = [r for r in s["rows"] if (label in r["label"] if contains else r["label"].startswith(label))]
    return hit[nth]


def vals(s, label, nth=0, contains=False):
    return row(s, label, nth, contains)["values"]


class Scenario(Mixin, Base):
    """Doanh nghiệp mẫu: số dư đầu năm 405 triệu, các nghiệp vụ năm 2026 như ghi chú từng dòng."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()

    def build(self, close=False):
        c, _ = self.register()
        a = self.partner(c, "customer", "Khách hàng A")
        b = self.partner(c, "customer", "Khách hàng B")
        k = self.partner(c, "customer", "Khách hàng C")
        n1 = self.partner(c, "supplier", "Nhà cung cấp 1")
        n2 = self.partner(c, "supplier", "Nhà cung cấp 2")
        v = lambda body: self.v(c, body)
        v({"vtype": "opening", "date": "2025-12-31", "lines": [
            {"account": "111", "debit": 5 * M}, {"account": "112", "debit": 100 * M}, {"account": "1281", "debit": 20 * M, "class": "E"},
            {"account": "156", "debit": 40 * M}, {"account": "152", "debit": 10 * M}, {"account": "211", "debit": 200 * M},
            {"account": "2141", "credit": 50 * M}, {"account": "131", "debit": 30 * M, "partner_id": a},
            {"account": "331", "credit": 20 * M, "partner_id": n1}, {"account": "3411", "credit": 60 * M, "class": "L"},
            {"account": "3334", "credit": 2 * M}, {"account": "41111", "credit": 250 * M}, {"account": "4211", "credit": 23 * M}]})
        g = lambda date, *lines: v({"vtype": "general", "date": date, "lines": [
            {"debit_account": d, "credit_account": cr, "amount": amt, **ex} for d, cr, amt, ex in lines]})
        v({"vtype": "purchase", "date": "2026-02-01", "partner_id": n1, "settlement": "payable",
           "items": [{"debit_account": "156", "amount": 50 * M, "vat_rate": 10}]})
        v({"vtype": "purchase", "date": "2026-02-02", "partner_id": n2, "settlement": "payable",
           "items": [{"debit_account": "156", "amount": 3 * M, "vat_rate": 0}]})
        v({"vtype": "bank_payment", "date": "2026-02-10", "lines": [{"debit_account": "2412", "amount": 30 * M}]})
        v({"vtype": "bank_receipt", "date": "2026-02-20", "lines": [{"credit_account": "41111", "amount": 50 * M}]})
        v({"vtype": "bank_receipt", "date": "2026-02-25", "lines": [{"credit_account": "4112", "amount": 5 * M}]})
        v({"vtype": "sale", "date": "2026-03-10", "partner_id": a, "settlement": "payable", "items": [{"credit_account": "511", "amount": 100 * M, "vat_rate": 10}]})
        g("2026-03-11", ("632", "156", 60 * M, {}))
        v({"vtype": "sale", "date": "2026-04-01", "partner_id": b, "settlement": "payable", "items": [{"credit_account": "511", "amount": 20 * M, "vat_rate": 10}]})
        v({"vtype": "sale", "date": "2026-04-02", "partner_id": k, "settlement": "payable", "items": [{"credit_account": "511", "amount": 5 * M, "vat_rate": 0}]})
        v({"vtype": "bank_payment", "date": "2026-04-15", "lines": [{"debit_account": "211", "amount": 50 * M}]})
        v({"vtype": "cash_receipt", "date": "2026-05-01", "lines": [{"credit_account": "131", "amount": 50 * M, "partner_id": a}]})
        v({"vtype": "bank_receipt", "date": "2026-05-15", "lines": [{"credit_account": "3411", "amount": 40 * M}]})
        v({"vtype": "bank_payment", "date": "2026-06-01", "lines": [{"debit_account": "331", "amount": 30 * M, "partner_id": n1}]})
        g("2026-06-30", ("4211", "332", 5 * M, {}), ("4211", "414", 3 * M, {}))
        v({"vtype": "bank_payment", "date": "2026-07-01", "lines": [{"debit_account": "3334", "amount": 2 * M}]})
        g("2026-07-01", ("211", "2412", 30 * M, {}))
        v({"vtype": "bank_payment", "date": "2026-08-01", "lines": [{"debit_account": "2411", "amount": 7 * M}]})
        g("2026-09-30", ("2141", "211", 10 * M, {}), ("811", "211", 5 * M, {"dr_class": "TL"}))
        g("2026-09-30", ("112", "711", 8 * M, {"cr_class": "TL"}))
        v({"vtype": "bank_payment", "date": "2026-10-01", "lines": [{"debit_account": "3411", "amount": 15 * M}]})
        g("2026-11-01", ("211", "4118", 10 * M, {}))
        g("2026-11-05", ("156", "412", 2 * M, {}))
        v({"vtype": "bank_receipt", "date": "2026-11-10", "lines": [{"credit_account": "3387", "amount": 12 * M, "cr_class": "L"},
                                                                    {"credit_account": "3387", "amount": 3 * M}]})
        g("2026-12-05", ("6421", "3382", 600_000, {}), ("6421", "3383", 2_500_000, {}), ("6427", "335", 1_800_000, {}), ("6428", "3521", 4 * M, {}))
        v({"vtype": "bank_payment", "date": "2026-12-20", "lines": [{"debit_account": "635", "amount": 1_200_000, "dr_class": "B"}]})
        v({"vtype": "bank_payment", "date": "2026-12-25", "lines": [{"debit_account": "33311", "amount": 3 * M}, {"debit_account": "3337", "amount": 1_500_000}]})
        g("2026-12-31", ("33311", "1331", 5 * M, {}), ("6424", "2141", 20 * M, {}), ("82111", "3334", 10 * M, {}))
        v({"vtype": "reclass", "date": "2026-12-31", "lines": [{"account": "3411", "side": "liability", "from_class": "L", "to_class": "", "amount": 20 * M}]})
        if close:
            st, js, _, _ = c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})
            self.assertEqual(st, 200, js)
        return c

    def b09(self, c, q="from=2026-01-01&to=2026-12-31"):
        st, d, _, _ = c.req("GET", f"/api/statements/b09?{q}")
        self.assertEqual(st, 200, d)
        return d

    def scn(self, close=False):
        cls = type(self)
        key = "_closed" if close else "_open"
        if getattr(cls, key, None) is None:
            c = self.build(close)
            setattr(cls, key, (c, self.b09(c)))
        return getattr(cls, key)

    # ------------------------------------------------------------ bảng số dư
    def test_cash_table(self):
        _, d = self.scn()
        s = sec(d, "V.1")
        self.assertEqual(s["kind"], "table")
        self.assertEqual(s["columns"][1:], [{"label": "Cuối năm", "group": ""}, {"label": "Đầu năm", "group": ""}])
        self.assertEqual(vals(s, "- Tiền mặt"), [55 * M, 5 * M])
        self.assertEqual(vals(s, "- Tiền gửi không kỳ hạn"), [78_300_000, 100 * M])
        self.assertEqual(vals(s, "- Tiền đang chuyển"), [0, 0])
        self.assertEqual(vals(s, "- Tương đương tiền"), [20 * M, 20 * M])
        self.assertEqual(vals(s, "Cộng"), [153_300_000, 125 * M])

    def test_inventory_table(self):
        _, d = self.scn()
        s = sec(d, "V.7")
        self.assertEqual([c["label"] for c in s["columns"][1:]], ["Giá gốc", "Dự phòng", "Giá gốc", "Dự phòng"])
        self.assertEqual([c["group"] for c in s["columns"][1:]], ["Cuối năm", "Cuối năm", "Đầu năm", "Đầu năm"])
        self.assertEqual(vals(s, "- Nguyên liệu, vật liệu"), [10 * M, None, 10 * M, None])
        self.assertEqual(vals(s, "- Hàng hóa"), [35 * M, None, 40 * M, None])         # 40 + 50 + 3 - 60 + 2 = 35 triệu
        self.assertEqual(vals(s, "Cộng"), [45 * M, 0, 50 * M, 0])

    def test_fixed_asset_movement_with_increase_and_decrease(self):
        _, d = self.scn()
        s = sec(d, "V.9")
        self.assertEqual([c["label"] for c in s["columns"]], ["Khoản mục", "Tổng cộng"])
        v = lambda label, nth=0: vals(s, label, nth)[0]
        self.assertEqual(v("Số dư đầu năm"), 200 * M)
        self.assertEqual(v("- Mua trong năm"), 50 * M)
        self.assertEqual(v("- Đầu tư XDCB hoàn thành"), 30 * M)
        self.assertEqual(v("- Tăng khác"), 10 * M)
        self.assertEqual(v("- Chuyển sang bất động sản đầu tư"), 0)
        self.assertEqual(v("- Thanh lý, nhượng bán"), -15 * M)
        self.assertEqual(v("- Giảm khác"), 0)
        self.assertEqual(v("Số dư cuối năm"), 275 * M)                                   # 200 + 50 + 30 + 10 - 15
        self.assertEqual(v("Số dư đầu năm", 1), 50 * M)
        self.assertEqual(v("- Khấu hao trong năm"), 20 * M)
        self.assertEqual(v("- Thanh lý, nhượng bán", 1), -10 * M)
        self.assertEqual(v("Số dư cuối năm", 1), 60 * M)                                # 50 + 20 - 10
        self.assertEqual(v("- Tại ngày đầu năm"), 150 * M)
        self.assertEqual(v("- Tại ngày cuối năm"), 215 * M)
        # các bảng chưa có dữ liệu loại tài sản vẫn có khung và giá trị 0
        self.assertEqual(vals(sec(d, "V.10"), "Số dư cuối năm"), [0])
        # dòng hệ thống không phân biệt được để trống (cần bổ sung)
        self.assertEqual(vals(sec(d, "V.10"), "- Tạo ra từ nội bộ doanh nghiệp"), [None])

    def test_construction_in_progress(self):
        _, d = self.scn()
        s = sec(d, "V.8b")
        self.assertEqual(vals(s, "- Mua sắm"), [7 * M, None, 0, None])
        self.assertEqual(vals(s, "- XDCB"), [0, None, 0, None])
        self.assertEqual(vals(s, "Cộng"), [7 * M, None, 0, None])

    def test_receivable_and_payable_detail_by_partner(self):
        _, d = self.scn()
        s = sec(d, "V.3")
        self.assertEqual(vals(s, "a) Phải thu của khách hàng ngắn hạn"), [117 * M, 0, 30 * M, 0])
        self.assertEqual(vals(s, "Khách hàng A", contains=True), [90 * M, None, 30 * M, None])
        self.assertEqual(vals(s, "Khách hàng B", contains=True), [22 * M, None, 0, None])
        names = [r["label"] for r in s["rows"]]
        self.assertFalse(any("Khách hàng C" in n for n in names))                        # 5 triệu dưới 10 % tổng
        self.assertEqual(vals(s, "- Các khoản phải thu khách hàng khác"), [5 * M, None, 0, None])
        self.assertEqual(vals(s, "Cộng"), [117 * M, 0, 30 * M, 0])
        p = sec(d, "V.17")
        self.assertEqual(vals(p, "a) Phải trả người bán ngắn hạn"), [48 * M, 20 * M])
        self.assertEqual(vals(p, "Nhà cung cấp 1", contains=True), [45 * M, 20 * M])
        self.assertFalse(any("Nhà cung cấp 2" in r["label"] for r in p["rows"]))        # 3 triệu trên 48 triệu dưới 10 %
        self.assertEqual(vals(p, "- Phải trả cho các đối tượng khác"), [3 * M, 0])

    def test_taxes_by_type(self):
        _, d = self.scn()
        s = sec(d, "V.19")
        self.assertEqual([c["label"] for c in s["columns"][1:]], ["Đầu năm", "Số phải nộp trong năm", "Số đã thực nộp trong năm", "Cuối năm"])
        self.assertEqual(vals(s, "(TK 33311)", contains=True), [0, 7 * M, 3 * M, 4 * M])             # 10 + 2 đầu ra, khấu trừ 5, nộp 3
        self.assertEqual(vals(s, "(TK 3334)", contains=True), [2 * M, 10 * M, 2 * M, 10 * M])
        self.assertEqual(vals(s, "(TK 3337)", contains=True), [0, 0, 1_500_000, 1_500_000])          # nộp thừa: phải thu
        self.assertEqual(vals(s, "Cộng", 0), [2 * M, 17 * M, 5 * M, 14 * M])
        self.assertEqual(vals(s, "Cộng", 1), [0, 0, 1_500_000, 1_500_000])
        self.assertEqual(vals(s, "- Ngắn hạn", 0), [2 * M, None, None, 14 * M])
        self.assertEqual(vals(s, "- Dài hạn", 0), [0, None, None, 0])

    def test_short_and_long_term_loans(self):
        _, d = self.scn()
        s = sec(d, "V.16")
        self.assertEqual([c["label"] for c in s["columns"][1:]], ["Cuối năm", "Tăng", "Giảm", "Đầu năm"])
        self.assertEqual(vals(s, "a) Vay ngắn hạn"), [45 * M, 60 * M, 15 * M, 0])        # 40 vay mới + 20 chuyển từ dài hạn, trả 15
        self.assertEqual(vals(s, "b) Vay dài hạn"), [40 * M, 0, 20 * M, 60 * M])
        self.assertEqual(vals(s, "Cộng (a + b)"), [85 * M, 60 * M, 35 * M, 60 * M])
        self.assertEqual(vals(s, "Cộng vay và nợ thuê tài chính"), [85 * M, 60 * M, 35 * M, 60 * M])
        self.assertEqual(vals(s, "c) Các khoản vay từ các bên liên quan"), [None] * 4)
        # dòng tiền vay, trả gốc khớp B03-DN
        self.assertEqual(vals(sec(d, "VIII.3"), "- Tiền thu từ đi vay theo khế ước thông thường"), [40 * M, 0])
        self.assertEqual(vals(sec(d, "VIII.4"), "- Tiền trả nợ gốc vay theo khế ước thông thường"), [15 * M, 0])
        self.assertEqual(vals(sec(d, "VIII.3"), "- Tiền thu từ giao dịch mua bán lại"), [None, None])

    def test_other_balance_tables(self):
        _, d = self.scn()
        self.assertEqual(vals(sec(d, "V.20"), "a) Ngắn hạn"), [1_800_000, 0])
        self.assertEqual(vals(sec(d, "V.21"), "a) Ngắn hạn"), [3_100_000, 0])
        self.assertEqual(vals(sec(d, "V.21"), "- Kinh phí công đoàn"), [600_000, 0])
        self.assertEqual(vals(sec(d, "V.22"), "a) Ngắn hạn"), [3 * M, 0])
        self.assertEqual(vals(sec(d, "V.22"), "b) Dài hạn"), [12 * M, 0])
        self.assertEqual(vals(sec(d, "V.18"), "Phải trả về cổ tức"), [5 * M, 0])
        self.assertEqual(vals(sec(d, "V.25"), "Cộng", 0), [0, 4 * M, 0, 4 * M])
        self.assertEqual(vals(sec(d, "V.25"), "Dự phòng bảo hành sản phẩm", contains=True), [0, 4 * M, 0, 4 * M])
        self.assertEqual(vals(sec(d, "V.15"), "- Thuế và các khoản khác phải thu Nhà nước"), [1_500_000, 0])
        self.assertEqual(vals(sec(d, "V.28"), "Chênh lệch đánh giá lại tài sản"), [2 * M, 0, None])

    # ------------------------------------------------------------ vốn chủ sở hữu
    EQ_OPEN = [250 * M, 0, 0, 0, 0, 0, 23 * M, 0, 273 * M]
    EQ_CLOSE = [300 * M, 5 * M, 0, 10 * M, 2 * M, 0, 45_900_000, 0, 362_900_000]

    def check_equity(self, d):
        s = sec(d, "V.27a")
        self.assertEqual([c["group"] for c in s["columns"][1:]], ["Các khoản mục thuộc vốn chủ sở hữu"] * 8 + [""])
        self.assertEqual(s["columns"][1]["label"], "Vốn góp của chủ sở hữu")
        self.assertEqual(s["columns"][9]["label"], "Cộng")
        self.assertEqual(vals(s, "Số dư đầu năm trước"), [0] * 9)
        self.assertEqual(vals(s, "- Tăng vốn trong năm trước"), [250 * M, 0, 0, 0, 0, 0, 0, 0, 250 * M])      # chứng từ số dư đầu kỳ ngày 31/12/2025
        self.assertEqual(vals(s, "- Tăng khác", 0), [0, 0, 0, 0, 0, 0, 23 * M, 0, 23 * M])
        self.assertEqual(vals(s, "Số dư đầu năm nay"), self.EQ_OPEN)
        self.assertEqual(vals(s, "- Tăng vốn trong năm nay"), [50 * M, 5 * M, 0, 10 * M, 0, 0, 0, 0, 65 * M])
        self.assertEqual(vals(s, "- Lãi trong năm nay"), [0, 0, 0, 0, 0, 0, 27_900_000, 0, 27_900_000])
        self.assertEqual(vals(s, "- Tăng khác", 1), [0, 0, 0, 0, 2 * M, 0, 0, 0, 2 * M])
        self.assertEqual(vals(s, "- Giảm vốn trong năm nay"), [0] * 9)
        self.assertEqual(vals(s, "- Lỗ trong năm nay"), [0] * 9)
        self.assertEqual(vals(s, "- Giảm khác", 1), [0, 0, 0, 0, 0, 0, -5 * M, 0, -5 * M])                   # chia cổ tức; trích quỹ 3 triệu không tính vì cùng cột
        self.assertEqual(vals(s, "Số dư cuối năm"), self.EQ_CLOSE)
        c = sec(d, "V.27c")
        self.assertEqual(vals(c, "+ Vốn góp đầu năm"), [250 * M, 0])
        self.assertEqual(vals(c, "+ Vốn góp tăng trong năm"), [50 * M, 250 * M])
        self.assertEqual(vals(c, "+ Vốn góp giảm trong năm"), [0, 0])
        self.assertEqual(vals(c, "+ Vốn góp cuối năm"), [300 * M, 250 * M])
        self.assertEqual(vals(c, "- Cổ tức, lợi nhuận đã chia"), [5 * M, 0])
        self.assertEqual(vals(sec(d, "V.27b"), "Cộng"), [300 * M, 250 * M])

    def test_equity_movement_before_closing(self):
        _, d = self.scn()
        self.check_equity(d)
        _, b01 = self.b01(self.scn()[0])
        self.assertEqual((b01["420a"], b01["420b"]), (15 * M, 27_900_000))        # lãi chưa kết chuyển vẫn vào cột LNST

    def test_equity_movement_after_closing_is_same(self):
        c, d = self.scn(close=True)
        self.check_equity(d)
        _, b01 = self.b01(c)
        self.assertEqual((b01["420a"], b01["420b"]), (15 * M, 27_900_000))        # TK 4212 sau kết chuyển
        # kết chuyển không làm đổi lãi, lỗ trong năm của bảng
        self.assertEqual(vals(sec(d, "V.27a"), "- Lãi trong năm nay")[6], 27_900_000)

    def test_equity_loss_year(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2025-12-31", "lines": [{"account": "112", "debit": 10 * M}, {"account": "41111", "credit": 10 * M}]})
        self.v(c, {"vtype": "general", "date": "2026-05-05", "lines": [{"debit_account": "6428", "credit_account": "112", "amount": 3 * M}]})
        d = self.b09(c)
        s = sec(d, "V.27a")
        self.assertEqual(vals(s, "- Lãi trong năm nay"), [0] * 9)
        self.assertEqual(vals(s, "- Lỗ trong năm nay"), [0, 0, 0, 0, 0, 0, -3 * M, 0, -3 * M])
        self.assertEqual(vals(s, "Số dư cuối năm"), [10 * M, 0, 0, 0, 0, 0, -3 * M, 0, 7 * M])
        self.assertEqual([x for x in d["checks"] if not x["ok"]], [])

    # ------------------------------------------------------------ kết quả kinh doanh
    def test_income_tables(self):
        _, d = self.scn()
        self.assertEqual(vals(sec(d, "VII.1"), "Cộng"), [125 * M, 0])
        self.assertEqual(vals(sec(d, "VII.2"), "Cộng"), [0, 0])
        self.assertEqual(vals(sec(d, "VII.3"), "Cộng"), [60 * M, 0])
        self.assertEqual(vals(sec(d, "VII.4"), "Lãi/lỗ"), [0, 0])
        self.assertEqual(vals(sec(d, "VII.6"), "- Chi phí đi vay"), [1_200_000, 0])
        self.assertEqual(vals(sec(d, "VII.6"), "Cộng"), [1_200_000, 0])
        self.assertEqual(vals(sec(d, "VII.7"), "- Thanh lý, nhượng bán TSCĐ"), [8 * M, 0])
        self.assertEqual(vals(sec(d, "VII.8"), "- Giá trị còn lại TSCĐ"), [5 * M, 0])
        s9 = sec(d, "VII.9")
        self.assertEqual(vals(s9, "a) Các khoản chi phí quản lý doanh nghiệp"), [28_900_000, 0])
        listed = [r["label"] for r in s9["rows"] if r["level"] == 3]
        self.assertEqual(len(listed), 3)                                                # 6421, 6424, 6428 chiếm từ 10 %; 6427 dưới 10 %
        self.assertEqual(vals(s9, "- Các khoản chi phí QLDN khác"), [1_800_000, 0])
        s10 = sec(d, "VII.10")
        self.assertEqual(vals(s10, "- Chi phí khấu hao tài sản cố định"), [20 * M, 0])
        self.assertEqual(vals(s10, "- Chi phí nhân công"), [3_100_000, 0])
        self.assertEqual(vals(s10, "- Chi phí dịch vụ mua ngoài"), [1_800_000, 0])
        self.assertEqual(vals(s10, "- Chi phí khác bằng tiền"), [4 * M, 0])
        self.assertEqual(vals(s10, "Cộng"), [28_900_000, 0])
        self.assertTrue(any("VII.10" in w for w in d["warnings"]))                      # khác giá vốn 60 triệu + 28,9 triệu
        s11 = sec(d, "VII.11")
        self.assertEqual(vals(s11, "- Lợi nhuận kế toán trước thuế"), [37_900_000, 0])
        self.assertEqual(vals(s11, "Chi phí thuế TNDN hiện hành"), [10 * M, 0])
        self.assertEqual(vals(s11, "Chi phí thuế TNDN (*)"), [10 * M, 0])

    # ------------------------------------------------------------ kiểm tra chéo với B01, B02
    def test_all_cross_checks_pass_and_match_statements(self):
        c, d = self.scn()
        bad = [x["message"] for x in d["checks"] if not x["ok"]]
        self.assertEqual(bad, [])
        self.assertGreater(len(d["checks"]), 80)
        _, r1 = self.b01(c)
        _, r2 = self.b02(c)
        pairs = [("V.1", "Cộng", 0, "110"), ("V.3", "a) Phải thu của khách hàng ngắn hạn", 0, "131"), ("V.4", "a) Ngắn hạn", 0, "135"),
                 ("V.8b", "Cộng", 0, "252"), ("V.14", "a) Ngắn hạn", 0, "161"), ("V.17", "a) Phải trả người bán ngắn hạn", 0, "311"),
                 ("V.18", "Phải trả về cổ tức", 0, "313"), ("V.20", "a) Ngắn hạn", 0, "316"), ("V.21", "a) Ngắn hạn", 0, "320"),
                 ("V.22", "b) Dài hạn", 0, "337"), ("V.26", "Tài sản thuế thu nhập hoãn lại", 0, "272"), ("V.28", "Chênh lệch đánh giá lại tài sản", 0, "416")]
        for no, label, j, code in pairs:
            self.assertEqual(vals(sec(d, no), label)[j], r1[code], (no, code))
        self.assertEqual(vals(sec(d, "V.7"), "Cộng")[0], r1["141"])
        self.assertEqual(vals(sec(d, "V.9"), "Số dư cuối năm")[0], r1["222"])
        self.assertEqual(vals(sec(d, "V.9"), "- Tại ngày cuối năm")[0], r1["221"])
        self.assertEqual(vals(sec(d, "V.19"), "Cộng", 0)[3], r1["314"])
        self.assertEqual(vals(sec(d, "V.19"), "Cộng", 1)[3], r1["163"])
        self.assertEqual(vals(sec(d, "V.16"), "Cộng vay và nợ thuê tài chính")[0], r1["321"] + r1["339"])
        self.assertEqual(vals(sec(d, "V.27a"), "Số dư cuối năm")[8], r1["400"])
        for no, label, code in (("VII.1", "Cộng", "01"), ("VII.2", "Cộng", "02"), ("VII.3", "Cộng", "11"), ("VII.4", "Lãi/lỗ", "21"), ("VII.5", "Cộng", "22"),
                                ("VII.6", "Cộng", "23"), ("VII.6", "- Chi phí đi vay", "24"), ("VII.7", "Cộng", "31"), ("VII.8", "Cộng", "32"),
                                ("VII.11", "- Lợi nhuận kế toán trước thuế", "50"), ("VII.11", "Chi phí thuế TNDN (*)", "51")):
            self.assertEqual(vals(sec(d, no), label)[0], r2[code], (no, code))
        _, r3 = self.b03(c)
        self.assertEqual(vals(sec(d, "VIII.3"), "Cộng")[0], r3["33"])
        self.assertEqual(vals(sec(d, "VIII.4"), "Cộng")[0], -r3["34"])

    def test_cross_check_detects_mismatch(self):
        """Số dư TK 1388 treo ở phân loại chưa ánh xạ làm bảng lệch báo cáo: kiểm tra phải báo không đạt, không im lặng."""
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2025-12-31", "lines": [{"account": "112", "debit": 10 * M}, {"account": "41111", "credit": 10 * M}]})
        d = self.b09(c)
        self.assertEqual([x for x in d["checks"] if not x["ok"]], [])
        # thêm số hạng ngoài: V.9 lập từ TK 211, nếu có dư Có (bất thường) thì chỉ tiêu 222 của B01 làm tròn về 0 còn bảng thì âm
        self.v(c, {"vtype": "general", "date": "2026-03-01", "lines": [{"debit_account": "112", "credit_account": "211", "amount": 1 * M}]})
        d = self.b09(c)
        bad = [x for x in d["checks"] if not x["ok"]]
        self.assertTrue(any(x["no"] == "V.9" and "222" in x["message"] for x in bad), bad)
        self.assertTrue(any("không đạt" in w for w in d["warnings"]))

    # ------------------------------------------------------------ mục cần bổ sung
    def test_manual_and_missing_items_are_marked(self):
        _, d = self.scn()
        by = {s["no"]: s for s in d["sections"]}
        for no in ("I", "II", "III", "IV", "V.6", "V.16d", "V.16đ", "V.24", "V.27d", "V.30", "V.31", "V.32", "VIII.5",
                   "IX.1", "IX.2", "IX.3", "IX.4", "IX.5", "IX.6", "IX.7", "IX.8", "X"):
            self.assertEqual(by[no]["kind"], "manual", no)
            self.assertTrue(by[no]["requires"], no)
            self.assertTrue(all(v is None for r in by[no]["rows"] for v in r["values"]), no)     # khung không có số
        for no in ("V.1", "V.2a", "V.3", "V.9", "V.19", "V.27a", "VII.1", "VIII.3"):
            self.assertEqual(by[no]["kind"], "table", no)
            self.assertTrue(by[no]["columns"] and by[no]["rows"], no)
        # ô cần dữ liệu hệ thống chưa lưu để trống, không điền 0
        v2a = by["V.2a"]
        self.assertEqual(vals(v2a, "- Tổng giá trị cổ phiếu"), [None] * 6)
        self.assertEqual(vals(v2a, "Cộng"), [0, None, 0, 0, None, 0])
        self.assertEqual(vals(by["V.3"], "c) Phải thu của khách hàng là các bên liên quan"), [None] * 4)
        self.assertEqual(vals(by["V.5"], "a) Tiền"), [None] * 4)
        self.assertEqual(vals(by["V.5"], "Cộng"), [None, 0, None, 0])
        self.assertEqual(vals(by["V.4"], "- Phải thu về cổ tức và lợi nhuận được chia"), [None] * 4)
        self.assertEqual(vals(by["VII.1"], "- Doanh thu bán sản phẩm, hàng hóa"), [None, None])
        self.assertTrue(any("nhóm tài sản" in r for r in by["V.9"]["requires"]))
        self.assertTrue(any("bên liên quan" in r for r in by["V.3"]["requires"]))
        self.assertIn("không có mục VI", d["basis"])
        # danh sách việc cần làm ở phần mở đầu: tỷ giá hối đoái, chính sách kế toán
        tasks = [t for t in d["todo"] if t["no"] == "IV"]
        self.assertEqual(len(tasks), 29)
        self.assertTrue(any("tỷ giá" in t["task"] and t["task"].startswith("IV.2") for t in tasks))
        self.assertTrue(any(t["no"] == "II" for t in d["todo"]) and any(t["no"] == "III" for t in d["todo"]))
        self.assertTrue(any(t["no"] == "V.6" for t in d["todo"]))
        # số mục: đủ V.1 đến V.32, VII.1 đến VII.11, VIII.1 đến VIII.5, IX.1 đến IX.8
        nos = set(by)
        for i in range(1, 33):
            self.assertTrue(any(n == f"V.{i}" or (n.startswith(f"V.{i}") and not n[len(f"V.{i}"):][:1].isdigit()) for n in nos), i)
        for i in range(1, 12):
            self.assertIn(f"VII.{i}", nos)
        for i in range(1, 6):
            self.assertIn(f"VIII.{i}", nos)
        for i in range(1, 9):
            self.assertIn(f"IX.{i}", nos)
        self.assertEqual(d["form"], "B09-DN")
        self.assertEqual((d["from"], d["to"], d["open_date"]), ("2026-01-01", "2026-12-31", "2025-12-31"))
        self.assertEqual(d["entity"]["name"], "Công ty thử nghiệm")

    def test_foreign_currency_cash_table(self):
        c, _ = self.register()
        self.v(c, {"vtype": "general", "date": "2026-01-05", "lines": [
            {"debit_account": "112", "credit_account": "4118", "currency": "USD", "fx_amount": "1000.00", "rate": "25000"}]})
        d = self.b09(c)
        s = sec(d, "V.30đ")
        self.assertEqual(s["kind"], "table")
        self.assertEqual(vals(s, "USD"), ["1000.00", 25 * M, "0.00", 0])
        _, d2 = self.scn()
        self.assertEqual(sec(d2, "V.30đ")["kind"], "manual")

    def test_restricted_cash_and_branches(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2025-12-31", "lines": [
            {"account": "112", "debit": 7 * M, "class": "RS"}, {"account": "111", "debit": 3 * M, "class": "RL"}, {"account": "4118", "credit": 10 * M}]})
        con = sqlite3.connect(self.dbpath)
        tid = con.execute("SELECT id FROM tenants ORDER BY id DESC LIMIT 1").fetchone()[0]
        con.executemany("INSERT INTO branches(tenant_id,code,name) VALUES(?,?,?)", [(tid, "HN", "Hà Nội"), (tid, "SG", "Sài Gòn")])
        con.commit()
        con.close()
        kh = self.partner(c)
        for br, amt in (("HN", 10 * M), ("SG", 4 * M)):
            self.v(c, {"vtype": "sale", "date": "2026-02-01", "partner_id": kh, "settlement": "payable", "branch": br,
                       "items": [{"credit_account": "511", "amount": amt}]})
        d = self.b09(c)
        s = sec(d, "VIII.1")
        self.assertEqual(vals(s, "- Tiền và tương đương tiền bị hạn chế sử dụng, ngắn hạn"), [7 * M, 7 * M])
        self.assertEqual(vals(s, "- Tiền và tương đương tiền bị hạn chế sử dụng, dài hạn"), [3 * M, 3 * M])
        self.assertEqual(vals(s, "Cộng"), [10 * M, 10 * M])
        self.assertEqual(vals(sec(d, "V.1"), "Cộng"), [0, 0])                            # tiền bị hạn chế không vào tiền và tương đương tiền
        b = sec(d, "I.6")
        self.assertEqual([r["label"] for r in b["rows"]], ["HN - Hà Nội", "SG - Sài Gòn"])
        self.assertEqual(vals(sec(d, "VII.1"), "Cộng"), [14 * M, 0])
        self.assertEqual(vals(sec(self.b09(c, "from=2026-01-01&to=2026-12-31&branch=HN"), "VII.1"), "Cộng"), [10 * M, 0])
        self.assertEqual([x for x in d["checks"] if not x["ok"]], [])

    def test_warnings(self):
        c, _ = self.register()
        self.v(c, {"vtype": "opening", "date": "2026-01-01", "lines": [{"account": "112", "debit": 5 * M}, {"account": "4118", "credit": 5 * M}]})
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "general", "date": "2026-03-01", "post": False,
                                                        "lines": [{"debit_account": "112", "credit_account": "711", "amount": 1000}]})
        self.assertEqual(st, 200, js)
        d = self.b09(c, "from=2026-01-01&to=2026-06-30")
        text = " ".join(d["warnings"])
        self.assertIn("không phải cả năm dương lịch", text)
        self.assertIn("số dư đầu kỳ", text)
        self.assertIn("chưa ghi sổ", text)
        d = self.b09(c, "from=2026-03-01&to=2026-06-30")
        self.assertIn("không phải 01/01", " ".join(d["warnings"]))
        d = self.b09(c, "from=2025-07-01&to=2026-06-30")
        self.assertIn("hai năm dương lịch", " ".join(d["warnings"]))

    # ------------------------------------------------------------ CSV, phân quyền, cô lập doanh nghiệp, đầu vào sai
    def test_csv_export(self):
        c, d = self.scn()
        st, _, r, raw = c.req("GET", "/api/statements/b09?from=2026-01-01&to=2026-12-31&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        self.assertIn("b09-dn-2026-01-01-2026-12-31.csv", r.getheader("Content-Disposition"))
        text = raw.decode("utf-8-sig")
        lines = text.splitlines()
        self.assertEqual(lines[0], "Mục,Tiêu đề mục,Loại,Chỉ tiêu hoặc nội dung,Cột,Giá trị")
        self.assertTrue(any(l.startswith("V.1,") and "Cộng" in l and l.endswith(",153300000") for l in lines))
        self.assertTrue(any(",Cần bổ sung," in l for l in lines))
        self.assertTrue(any(l.startswith("IV.") or l.startswith("IV,") for l in lines))
        self.assertTrue(any("Đối chiếu chéo" in l and "Đạt" in l for l in lines))
        self.assertGreater(len(lines), 600)
        for l in lines[1:]:                    # không ô nào bắt đầu bằng ký tự công thức
            self.assertNotRegex(l.split(",")[0], r"^[=+@-]")
        self.assertEqual(c.req("GET", "/api/statements/b09?from=2026-02-30&format=csv")[0], 400)

    def test_permissions(self):
        c, _ = self.scn()
        view = self.viewer(c)                                                          # người chỉ xem xem được
        st, js, _, _ = view.req("GET", "/api/statements/b09?from=2026-01-01&to=2026-12-31")
        self.assertEqual(st, 200)
        self.assertEqual(vals(sec(js, "V.1"), "Cộng"), [153_300_000, 125 * M])
        self.assertEqual(view.req("GET", "/api/statements/b09?from=2026-01-01&to=2026-12-31&format=csv")[0], 200)
        self.assertEqual(Client(self.port).req("GET", "/api/statements/b09")[0], 401)   # chưa đăng nhập
        self.assertIn(view.req("POST", "/api/statements/b09", {})[0], (404, 405))       # chỉ có phương thức GET

    def test_tenant_isolation(self):
        c, d = self.scn()
        other, _ = self.register("Công ty khác")
        self.v(other, {"vtype": "opening", "date": "2025-12-31", "lines": [{"account": "112", "debit": 1 * M}, {"account": "41111", "credit": 1 * M}]})
        d2 = self.b09(other)
        self.assertEqual(vals(sec(d2, "V.1"), "Cộng"), [1 * M, 1 * M])
        self.assertEqual(vals(sec(d2, "V.3"), "Cộng"), [0, 0, 0, 0])
        self.assertEqual(vals(sec(d2, "VII.1"), "Cộng"), [0, 0])
        self.assertEqual(d2["entity"]["name"], "Công ty khác")
        blob = json.dumps(d2, ensure_ascii=False)
        for secret in ("Khách hàng A", "Nhà cung cấp 1", "Công ty thử nghiệm"):
            self.assertNotIn(secret, blob)
        self.assertEqual(vals(sec(self.b09(c), "V.1"), "Cộng"), [153_300_000, 125 * M])   # doanh nghiệp đầu không đổi
        # chi nhánh của doanh nghiệp khác không làm lộ dữ liệu
        self.assertEqual(vals(sec(self.b09(other, "from=2026-01-01&to=2026-12-31&branch=HN"), "VII.1"), "Cộng"), [0, 0])

    def test_bad_input(self):
        c, _ = self.scn()
        for q in ("from=2026-13-01&to=2026-12-31", "from=2026-01-01&to=abc", "from=2026-12-31&to=2026-01-01", "from=2026-02-30",
                  "from=2026-01-01&to=2026-12-31&branch=%E0%B9%91", "from=2026-01-01&to=2026-12-31&branch=a/b", "from=1999-01-01&to=2026-12-31",
                  "from=2003-01-01&to=2026-12-31", "from=2026-01-01&to=2101-01-01", "from=%D9%A2%D9%A0%D9%A2%D9%A6-01-01"):
            st, js, _, _ = c.req("GET", f"/api/statements/b09?{q}")
            self.assertEqual(st, 400, q)
            self.assertIn("error", js)
        self.assertEqual(c.req("GET", "/api/statements/b09?from=2026-01-01&to=2026-12-31&branch=" + "x" * 21)[0], 400)
        self.assertEqual(c.req("GET", "/api/statements/b09?from=2026-01-01&to=2026-12-31&branch=KHONGCO")[0], 200)  # chi nhánh chưa có số liệu: bảng trống

    def test_default_period_and_other_year(self):
        c, _ = self.scn()
        self.assertEqual(c.req("GET", "/api/statements/b09")[0], 200)                  # mặc định: từ 01/01 năm nay đến hôm nay
        d = self.b09(c, "from=2027-01-01&to=2027-12-31")                               # sang năm sau: số cuối 2026 thành đầu năm
        self.assertEqual(d["open_date"], "2026-12-31")
        self.assertEqual(vals(sec(d, "V.1"), "Cộng"), [153_300_000, 153_300_000])
        self.assertEqual(vals(sec(d, "V.9"), "Số dư đầu năm")[0], 275 * M)
        self.assertEqual(vals(sec(d, "VII.1"), "Cộng"), [0, 125 * M])                   # cột Năm trước là cả năm 2026
        self.assertEqual([x for x in d["checks"] if not x["ok"]], [])


if __name__ == "__main__":
    unittest.main()
