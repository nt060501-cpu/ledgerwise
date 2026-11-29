"""Kiểm thử mô-đun hóa đơn điện tử, chi nhánh, in chứng từ và quy ước giao diện mô-đun.

Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_einvoice
Số liệu mã số thuế mẫu là các mã công khai đã tra cứu (xem docs/2026.11.23-Mo_Dun_Hoa_Don_Nhap_Lieu_In.md).
"""
import csv
import http.client
import io
import json
import os
import re
import unittest
import urllib.parse

from app import db, web
from app.modules import mod_einvoice as ei
from app.modules import mod_print as pr
from tests.test_app import PW, TEMP_PW, Base, Client, _seq

# Mã số thuế thật (đã tra cứu trên thuvienphapluat.vn/ma-so-thue): chữ số kiểm tra đúng
REAL_MST = ["0100109106", "0101248141", "0101245486", "0300588569", "0111000615", "6300368081", "0111001023", "0301519977"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def flip_last(m):
    return m[:9] + str((int(m[9]) + 1) % 10)


class TestTaxCode(unittest.TestCase):
    def test_real_tax_codes_valid(self):
        for m in REAL_MST:
            r = ei.check_tax_code(m)
            self.assertTrue(r["ok"], m)
            self.assertEqual((r["kind"], r["normalized"]), ("org", m))

    def test_surrounding_whitespace_is_trimmed_like_need_str(self):
        self.assertEqual(ei.check_tax_code(" 0100109106\n")["normalized"], "0100109106")

    def test_wrong_check_digit_rejected(self):
        for m in REAL_MST:
            r = ei.check_tax_code(flip_last(m))
            self.assertFalse(r["ok"])
            self.assertEqual(r["reason"], "check")
            self.assertEqual(r["normalized"], flip_last(m))     # định dạng đúng nên vẫn có dạng chuẩn hóa

    def test_branch_13_digits(self):
        for form in ("0100109106-001", "0100109106001"):
            r = ei.check_tax_code(form)
            self.assertTrue(r["ok"], form)
            self.assertEqual((r["kind"], r["normalized"]), ("branch", "0100109106-001"))
        self.assertEqual(ei.check_tax_code("0100109106-000")["reason"], "suffix")
        self.assertEqual(ei.check_tax_code("0100109107-001")["reason"], "check")     # sai chữ số kiểm tra của 10 số đầu

    def test_person_12_digits(self):
        r = ei.check_tax_code("001234567890")
        self.assertTrue(r["ok"])
        self.assertEqual(r["kind"], "person")

    def test_bad_format(self):
        bad = ["", "   ", "010010910", "01001091060", "0100109106-1", "0100109106-0011", "01001091O6", "01001\n09106", "01001 09106",
               "٠١٠٠١٠٩١٠٦", "０１００１０９１０６", "0100109106-٠٠١", "123456789012345", "-0100109106", "0100109106-", None, 1001091060, ["0100109106"]]
        for s in bad:
            r = ei.check_tax_code(s)
            self.assertFalse(r["ok"], repr(s))
            self.assertEqual(r["reason"], "format", repr(s))

    def test_prefix_with_remainder_zero_has_no_valid_digit(self):
        self.assertIsNone(ei.mst_check_digit("100000008"))      # tổng 31*1 + ... chia 11 dư 0 nên 10 - 0 không phải một chữ số
        for d in "0123456789":
            self.assertFalse(ei.check_tax_code("100000008" + d)["ok"])

    def test_check_digit_formula_by_hand(self):
        # 0100109106: 0*31+1*29+0*23+0*19+1*17+0*13+9*7+1*5+0*3 = 114; 114 mod 11 = 4; 10 - 4 = 6
        self.assertEqual(ei.mst_check_digit("010010910"), 6)
        # dư 10 cho chữ số kiểm tra 0: tìm một tiền tố như vậy
        found = [p for p in (str(n).zfill(9) for n in range(100000000, 100000300)) if ei.mst_check_digit(p) == 0]
        self.assertTrue(found)
        self.assertTrue(ei.check_tax_code(found[0] + "0")["ok"])


class TestSymbol(unittest.TestCase):
    def test_valid_symbols(self):
        for s in ("C26TAA", "K26TYY", "C25MTT", "K26DYY", "c26taa"):
            tn, sy, warns = ei.check_symbol("1", s)
            self.assertEqual((tn, sy, warns), ("1", s.upper(), []), s)

    def test_invalid_symbols(self):
        for s in ("C26TA", "C26TAAA", "X26TAA", "C2TAAA", "C2AATAA", "C26ТAA", "C26T-A", "C26T A", "C26T\nAA", "C26ТАА", "С26TAA", "C26TA٣", "126TAA"):
            with self.assertRaises(Exception, msg=s):
                ei.check_symbol("1", s)

    def test_invalid_template(self):
        for t in ("0", "10", "a", "٣", "1\n2"):
            with self.assertRaises(Exception, msg=t):
                ei.check_symbol(t, "C26TAA")
        self.assertEqual(ei.check_symbol("", "")[:2], ("", ""))

    def test_unknown_type_letter_is_warning_not_error(self):
        _, sy, warns = ei.check_symbol("1", "C26ZAA")
        self.assertEqual(sy, "C26ZAA")
        self.assertTrue(warns)


class TestNumberWords(unittest.TestCase):
    CASES = {
        0: "không đồng chẵn", 1: "một đồng chẵn", 4: "bốn đồng chẵn", 5: "năm đồng chẵn", 10: "mười đồng chẵn", 11: "mười một đồng chẵn",
        14: "mười bốn đồng chẵn", 15: "mười lăm đồng chẵn", 20: "hai mươi đồng chẵn", 21: "hai mươi mốt đồng chẵn", 24: "hai mươi tư đồng chẵn",
        25: "hai mươi lăm đồng chẵn", 91: "chín mươi mốt đồng chẵn", 99: "chín mươi chín đồng chẵn", 100: "một trăm đồng chẵn",
        101: "một trăm linh một đồng chẵn", 104: "một trăm linh bốn đồng chẵn", 105: "một trăm linh năm đồng chẵn",
        110: "một trăm mười đồng chẵn", 115: "một trăm mười lăm đồng chẵn", 121: "một trăm hai mươi mốt đồng chẵn",
        1000: "một nghìn đồng chẵn", 1001: "một nghìn không trăm linh một đồng chẵn", 1010: "một nghìn không trăm mười đồng chẵn",
        1100: "một nghìn một trăm đồng chẵn", 10000: "mười nghìn đồng chẵn", 100000: "một trăm nghìn đồng chẵn",
        123456: "một trăm hai mươi ba nghìn bốn trăm năm mươi sáu đồng chẵn",
        1000000: "một triệu đồng chẵn", 2000015: "hai triệu không trăm mười lăm đồng chẵn",
        5025000: "năm triệu không trăm hai mươi lăm nghìn đồng chẵn", 1050000: "một triệu không trăm năm mươi nghìn đồng chẵn",
        1000000000: "một tỷ đồng chẵn", 1000000001: "một tỷ không trăm linh một đồng chẵn",
        1001000000: "một tỷ không trăm linh một triệu đồng chẵn", 1005000000: "một tỷ không trăm linh năm triệu đồng chẵn",
        1000000000000: "một nghìn tỷ đồng chẵn", 1001000000000: "một nghìn không trăm linh một tỷ đồng chẵn",
        11000000: "mười một triệu đồng chẵn", 9999999999999: "chín nghìn chín trăm chín mươi chín tỷ chín trăm chín mươi chín triệu "
                                                              "chín trăm chín mươi chín nghìn chín trăm chín mươi chín đồng chẵn",
    }

    def test_cases(self):
        for n, want in self.CASES.items():
            self.assertEqual(pr.vnd_words(n), want, n)

    def test_negative_and_limits(self):
        self.assertEqual(pr.vnd_words(-15), "âm mười lăm đồng chẵn")
        for bad in (True, 1.5, "10", None):
            with self.assertRaises(TypeError):
                pr.vnd_words(bad)
        with self.assertRaises(ValueError):
            pr.vnd_words(10 ** 18)
        self.assertTrue(pr.vnd_words(10 ** 18 - 1).endswith("đồng chẵn"))

    def test_capitalize(self):
        self.assertEqual(pr.capitalize_first(pr.vnd_words(123456))[:9], "Một trăm ")


class Env(Base):
    def make_role(self, owner, role):
        n = next(_seq)
        st, js, _, _ = owner.req("POST", "/api/users", {"username": f"{role}{n}", "full_name": role, "role": role, "password": TEMP_PW})
        self.assertEqual(st, 200, js)
        cl = Client(self.port)
        self.assertEqual(cl.req("POST", "/api/login", {"username": f"{role}{n}", "password": TEMP_PW})[0], 200)
        self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
        return cl

    def sale_voucher(self, c, amount=10_000_000, rate=10, date="2026-03-10", post=True):
        pid = self.partner(c)
        st, js, _, _ = self.sale(c, pid, amount=amount, rate=rate, date=date, post=post)
        self.assertEqual(st, 200, js)
        return js["voucher"]["id"], js["voucher"]["total"], js["voucher"]["no"]

    def body(self, vid=None, number=1, **kw):
        b = {"template_no": "1", "symbol": "C26TAA", "number": number, "invoice_date": "2026-03-10", "buyer_name": "Khách A",
             "buyer_tax_code": "0100109106", "total_amount": 11_000_000, "tax_amount": 1_000_000, "status": "issued"}
        if vid:
            b["voucher_id"] = vid
        b.update(kw)
        return b

    def post(self, c, body, code=200):
        st, js, _, _ = c.req("POST", "/api/einvoice/invoices", body)
        self.assertEqual(st, code, js)
        return js

    def db(self):
        return db.connect(self.dbpath)


class TestEinvoiceBook(Env):
    def test_create_issue_and_validation(self):
        c, _ = self.register()
        vid, total, no = self.sale_voucher(c)
        d = self.post(c, self.body(vid))
        self.assertEqual((d["status"], d["kind"], d["voucher_no"], d["number"]), ("issued", "original", no, 1))
        self.assertEqual(d["buyer_tax_code"], "0100109106")
        # nháp không cần số
        d2 = self.post(c, self.body(None, number=None, status="draft", buyer_tax_code="", symbol="", template_no=""))
        self.assertEqual((d2["status"], d2["number"]), ("draft", None))
        # phát hành thì phải có đủ mẫu số, ký hiệu, số
        self.post(c, self.body(None, number=None), 400)
        self.post(c, self.body(None, symbol=""), 400)
        # số có số 0 đứng đầu như hệ thống nhà cung cấp hay ghi
        self.assertEqual(self.post(c, self.body(None, number="00000007"))["number"], 7)

    def test_duplicate_number_blocked_per_template_and_symbol(self):
        c, _ = self.register()
        self.post(c, self.body(None, number=5))
        self.post(c, self.body(None, number=5), 409)
        self.post(c, self.body(None, number="00000005"), 409)
        self.post(c, self.body(None, number=5, symbol="C26TBB"))                 # ký hiệu khác: được
        self.post(c, self.body(None, number=5, template_no="2"))                 # mẫu số khác: được
        # bản nháp đổi sang số đã dùng cũng bị chặn
        d = self.post(c, self.body(None, number=None, status="draft"))
        st, js, _, _ = c.req("PUT", f"/api/einvoice/invoices/{d['id']}", {"number": 5})
        self.assertEqual(st, 409, js)
        st, js, _, _ = c.req("POST", f"/api/einvoice/invoices/{d['id']}/issue", {"number": 5})
        self.assertEqual(st, 409, js)
        st, js, _, _ = c.req("POST", f"/api/einvoice/invoices/{d['id']}/issue", {"number": 6})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["status"], "issued")
        rows = c.req("GET", "/api/einvoice/invoices?q=C26TAA&limit=100")[1]
        self.assertEqual(len([r for r in rows if r["template_no"] == "1" and r["symbol"] == "C26TAA" and r["number"] == 5]), 1)

    def test_number_range_and_gap_warning(self):
        c, _ = self.register()
        for bad in (0, -1, 100_000_000, 1.5, True, "abc", "٠١", "123456789"):
            self.post(c, self.body(None, number=bad), 400)
        self.assertEqual(self.post(c, self.body(None, number=99_999_999))["number"], 99_999_999)
        d = self.post(c, self.body(None, number=1, symbol="C26TCC"))
        self.assertFalse([w for w in d["warnings"] if "Bỏ cách" in w or "đầu tiên" in w])
        d = self.post(c, self.body(None, number=2, symbol="C26TCC"))
        self.assertFalse([w for w in d["warnings"] if "Bỏ cách" in w])
        d = self.post(c, self.body(None, number=5, symbol="C26TCC"))
        self.assertTrue([w for w in d["warnings"] if "3 đến 4" in w], d["warnings"])
        d = self.post(c, self.body(None, number=4, symbol="C26TCC"))                 # lấp số bị bỏ: không cảnh báo
        self.assertFalse([w for w in d["warnings"] if "Bỏ cách" in w])
        d = self.post(c, self.body(None, number=7, symbol="C26TDD"))
        self.assertTrue([w for w in d["warnings"] if "không phải 1" in w], d["warnings"])

    def test_numbering_report(self):
        c, _ = self.register()
        for n in (1, 2, 3, 6, 7, 10):
            self.post(c, self.body(None, number=n))
        self.post(c, self.body(None, number=1, symbol="C26TBB"))
        self.post(c, self.body(None, number=2, symbol="C26TBB"))
        st, js, _, _ = c.req("GET", "/api/einvoice/numbering?year=2026")
        self.assertEqual(st, 200)
        g = {x["symbol"]: x for x in js["groups"]}
        self.assertEqual(g["C26TAA"]["gaps"], [[4, 5], [8, 9]])
        self.assertEqual((g["C26TAA"]["gap_total"], g["C26TAA"]["count"], g["C26TAA"]["first"], g["C26TAA"]["last"]), (4, 6, 1, 10))
        self.assertEqual((g["C26TBB"]["gaps"], g["C26TBB"]["starts_at_1"]), ([], True))
        self.assertEqual(c.req("GET", "/api/einvoice/numbering?year=20x6")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/numbering?year=" + urllib.parse.quote("٢٠٢٦"))[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/numbering?year=2025")[1]["groups"], [])

    def test_date_rules(self):
        c, _ = self.register()
        from app.util import today
        import datetime
        t = today()
        tomorrow = (datetime.date.fromisoformat(t) + datetime.timedelta(days=1)).isoformat()
        sym = f"C{t[2:4]}TAA"
        self.post(c, self.body(None, invoice_date=tomorrow, symbol=f"C{tomorrow[2:4]}TAA"), 400)
        self.post(c, self.body(None, invoice_date=t, symbol=sym, number=1))
        self.post(c, self.body(None, invoice_date="2026-02-30"), 400)
        self.post(c, self.body(None, invoice_date="10/03/2026"), 400)
        self.post(c, self.body(None, invoice_date="٢٠٢٦-٠٣-١٠"), 400)
        self.post(c, self.body(None, invoice_date="2026-03-10\n"), 400)
        self.post(c, self.body(None, invoice_date=None), 400)
        # năm trong ký hiệu phải khớp năm ngày lập
        self.post(c, self.body(None, symbol="C25TAA", invoice_date="2026-03-10"), 400)

    def test_buyer_tax_code_rules(self):
        c, _ = self.register()
        self.post(c, self.body(None, number=1, buyer_tax_code=flip_last("0100109106")), 400)
        self.post(c, self.body(None, number=2, buyer_tax_code="٠١٠٠١٠٩١٠٦"), 400)
        self.post(c, self.body(None, number=3, buyer_tax_code="01001091"), 400)
        self.assertEqual(self.post(c, self.body(None, number=4, buyer_tax_code="0100109106001"))["buyer_tax_code"], "0100109106-001")
        self.assertEqual(self.post(c, self.body(None, number=5, buyer_tax_code=""))["buyer_tax_code"], "")
        self.assertEqual(self.post(c, self.body(None, number=6, buyer_tax_code="001234567890"))["buyer_tax_code"], "001234567890")
        st, js, _, _ = c.req("GET", "/api/einvoice/check-tax-code?mst=0100109106")
        self.assertEqual((st, js["ok"]), (200, True))
        self.assertFalse(c.req("GET", "/api/einvoice/check-tax-code?mst=0100109107")[1]["ok"])

    def test_tax_authority_code_rules(self):
        c, _ = self.register()
        d = self.post(c, self.body(None, number=1, tax_authority_code="ABC123def"))
        self.assertEqual(d["tax_authority_code"], "ABC123def")
        self.assertFalse(any("chưa nhập mã" in w for w in d["warnings"]))
        self.post(c, self.body(None, number=2, tax_authority_code="có dấu"), 400)
        self.post(c, self.body(None, number=3, tax_authority_code="a" * 65), 400)
        self.post(c, self.body(None, number=4, symbol="K26TAA", tax_authority_code="ABC"), 400)   # K: không có mã
        d = self.post(c, self.body(None, number=5))                                               # C nhưng chưa có mã: chỉ cảnh báo
        self.assertTrue([w for w in d["warnings"] if "chưa nhập mã" in w])

    def test_replacement_adjustment_chain(self):
        c, _ = self.register()
        vid, total, no = self.sale_voucher(c)
        o = self.post(c, self.body(vid, number=1))
        # thay thế bản nháp: gốc vẫn Đã phát hành
        r = self.post(c, self.body(None, number=None, status="draft", kind="replacement", related_id=o["id"], voucher_id=None))
        self.assertEqual((r["kind"], r["voucher_id"], r["related"]["id"]), ("replacement", vid, o["id"]))
        self.assertEqual(c.req("GET", f"/api/einvoice/invoices/{o['id']}")[1]["status"], "issued")
        # ghi nhận phát hành bản thay thế: gốc thành Bị thay thế
        st, js, _, _ = c.req("POST", f"/api/einvoice/invoices/{r['id']}/issue", {"number": 2})
        self.assertEqual((st, js["status"]), (200, "issued"), js)
        old = c.req("GET", f"/api/einvoice/invoices/{o['id']}")[1]
        self.assertEqual(old["status"], "replaced")
        self.assertEqual([x["id"] for x in old["children"]], [r["id"]])
        # không thay thế lần nữa hóa đơn đã bị thay thế, không hủy nó
        self.post(c, self.body(None, number=3, kind="replacement", related_id=o["id"]), 409)
        st, js, _, _ = c.req("POST", f"/api/einvoice/invoices/{o['id']}/cancel", {"reason": "x"})
        self.assertEqual(st, 409)
        # điều chỉnh bản thay thế (nhiều lần): gốc thành Bị điều chỉnh, vẫn điều chỉnh tiếp được
        a1 = self.post(c, self.body(None, number=3, kind="adjustment", related_id=r["id"], total_amount=-500_000, tax_amount=-45_455))
        self.assertEqual((a1["kind"], a1["total_amount"]), ("adjustment", -500_000))
        self.assertEqual(c.req("GET", f"/api/einvoice/invoices/{r['id']}")[1]["status"], "adjusted")
        a2 = self.post(c, self.body(None, number=4, kind="adjustment", related_id=r["id"], total_amount=100_000, tax_amount=9_091))
        self.assertEqual(a2["status"], "issued")
        # không điều chỉnh hóa đơn điều chỉnh
        self.post(c, self.body(None, number=5, kind="adjustment", related_id=a1["id"]), 400)
        # hóa đơn gốc không có hóa đơn liên quan; thay thế bắt buộc có
        self.post(c, self.body(None, number=6, related_id=o["id"]), 400)
        self.post(c, self.body(None, number=7, kind="replacement"), 400)
        self.post(c, self.body(None, number=8, kind="replacement", related_id=999999), 400)
        # tiền thuế quá tổng tiền hoặc trái dấu
        self.post(c, self.body(None, number=9, kind="adjustment", related_id=r["id"], total_amount=100, tax_amount=200), 400)
        self.post(c, self.body(None, number=9, kind="adjustment", related_id=r["id"], total_amount=100, tax_amount=-10), 400)
        # hóa đơn gốc không được âm
        self.post(c, self.body(None, number=10, total_amount=-1, tax_amount=0), 400)

    def test_cancel_keeps_number_and_blocks_second_original(self):
        c, _ = self.register()
        vid, total, no = self.sale_voucher(c)
        o = self.post(c, self.body(vid, number=1))
        # mỗi chứng từ chỉ có một hóa đơn gốc hiệu lực
        self.post(c, self.body(vid, number=2), 409)
        self.assertEqual(c.req("POST", f"/api/einvoice/invoices/{o['id']}/cancel", {})[0], 400)      # thiếu lý do
        st, js, _, _ = c.req("POST", f"/api/einvoice/invoices/{o['id']}/cancel", {"reason": "Lập sai người mua"})
        self.assertEqual((st, js["status"]), (200, "cancelled"), js)
        self.assertIn("Lập sai người mua", js["note"])
        self.post(c, self.body(vid, number=1), 409)                      # số đã hủy không dùng lại
        self.post(c, self.body(vid, number=2))                           # hủy rồi thì lập hóa đơn gốc mới được
        self.assertEqual(c.req("POST", f"/api/einvoice/invoices/{o['id']}/cancel", {"reason": "lần hai"})[0], 409)
        self.assertEqual(c.req("DELETE", f"/api/einvoice/invoices/{o['id']}")[0], 409)               # chỉ xóa nháp

    def test_locked_fields_after_issue_and_draft_edit(self):
        c, _ = self.register()
        d = self.post(c, self.body(None, number=None, status="draft"))
        st, js, _, _ = c.req("PUT", f"/api/einvoice/invoices/{d['id']}", {"buyer_name": "Sửa tên", "total_amount": 5_000_000, "tax_amount": 0})
        self.assertEqual((st, js["buyer_name"], js["total_amount"]), (200, "Sửa tên", 5_000_000), js)
        i = self.post(c, self.body(None, number=1))
        st, js, _, _ = c.req("PUT", f"/api/einvoice/invoices/{i['id']}", {"buyer_name": "Đổi tên"})
        self.assertEqual(st, 409)
        st, js, _, _ = c.req("PUT", f"/api/einvoice/invoices/{i['id']}", {"note": "ghi chú mới", "tax_authority_code": "XYZ99"})
        self.assertEqual((st, js["note"], js["tax_authority_code"]), (200, "ghi chú mới", "XYZ99"), js)
        self.assertEqual(c.req("PUT", f"/api/einvoice/invoices/{i['id']}", {"tax_authority_code": "sai!"})[0], 400)
        self.assertEqual(c.req("DELETE", f"/api/einvoice/invoices/{d['id']}")[0], 200)
        self.assertEqual(c.req("GET", f"/api/einvoice/invoices/{d['id']}")[0], 404)

    def test_link_voucher_rules(self):
        c, _ = self.register()
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "purchase", "date": "2026-03-10", "partner_id": self.partner(c, "supplier", "NCC"),
                             "items": [{"description": "x", "debit_account": "156", "amount": 1000, "vat_rate": 0}], "post": True})
        self.assertEqual(st, 200, js)
        self.post(c, self.body(js["voucher"]["id"], number=1), 400)        # không phải chứng từ bán hàng
        self.post(c, self.body(999999, number=1), 400)
        self.post(c, self.body(None, number=1, voucher_id="abc"), 400)
        self.post(c, self.body(None, number=1, voucher_id=True), 400)
        self.post(c, self.body(None, number=1, voucher_id=-5), 400)

    def test_text_fields_hardening(self):
        c, _ = self.register()
        d = self.post(c, self.body(None, number=1, buyer_name="  Công   ty\tA\nB  ", buyer_address="Số 1\r\nHà Nội"))
        self.assertEqual((d["buyer_name"], d["buyer_address"]), ("Công ty A B", "Số 1 Hà Nội"))
        d = self.post(c, self.body(None, number=2, buyer_name="Công ty"))
        self.assertEqual(d["buyer_name"], "Công ty")                       # chuẩn hóa NFC
        for bad in ("A\x00B", "A\x07B", "A‮B", "A​B", "", "   ", "x" * 201, "x" * 100_000, 5, None, ["a"], {"a": 1}):
            self.post(c, self.body(None, number=3, buyer_name=bad), 400)
        self.post(c, self.body(None, number=3, buyer_address="x" * 301), 400)
        self.post(c, self.body(None, number=3, note="x" * 501), 400)

    def test_bad_numbers_and_bodies(self):
        c, _ = self.register()
        for bad in ("100", 1.5, True, None, -1, 10 ** 13 + 1, [1], {"a": 1}, "٣٠٠"):
            self.post(c, self.body(None, number=1, total_amount=bad, tax_amount=0), 400)
        self.post(c, self.body(None, number=1, tax_amount=10 ** 14), 400)
        self.assertEqual(c.req("POST", "/api/einvoice/invoices", ["x"])[0], 400)
        self.assertEqual(c.req("POST", "/api/einvoice/invoices", "x")[0], 400)
        self.post(c, self.body(None, number=1, kind="khác"), 400)
        self.post(c, self.body(None, number=1, kind=["original"]), 400)
        self.post(c, self.body(None, number=1, status="cancelled"), 400)
        self.post(c, self.body(None, number=1, status=["issued"]), 400)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices?status=" + urllib.parse.quote("bậy"))[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices?from=2026-13-01")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices?voucher_id=1;DROP")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices?limit=abc")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices/99999999999999999999")[0], 404)
        self.assertEqual(c.req("GET", "/api/einvoice/export?id=1x")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/export?id=1&provider=http")[0], 400)
        self.assertEqual(c.req("GET", "/api/einvoice/export?id=12345")[0], 404)
        self.assertEqual(c.req("GET", "/api/einvoice/reconcile?from=2026-12-01&to=2026-01-01")[0], 400)
        for q in ("'; DROP TABLE einvoices;--", "%", "_", "\\"):
            st, js, _, _ = c.req("GET", "/api/einvoice/invoices?q=" + urllib.parse.quote(q))
            self.assertEqual(st, 200)
        self.assertEqual(c.req("GET", "/api/einvoice/invoices")[0], 200)

    def test_quota_respected(self):
        c, _ = self.register()
        old = web.QUOTAS["einvoices"]
        try:
            web.QUOTAS["einvoices"] = 2
            self.post(c, self.body(None, number=1))
            self.post(c, self.body(None, number=2))
            st, js, _, _ = c.req("POST", "/api/einvoice/invoices", self.body(None, number=3))
            self.assertEqual(st, 409, js)
        finally:
            web.QUOTAS["einvoices"] = old

    def test_list_filters_and_csv_injection(self):
        c, _ = self.register()
        self.post(c, self.body(None, number=1, buyer_name='=HYPERLINK("http://x.test","a")', note="+1+1"))
        self.post(c, self.body(None, number=2, buyer_name="@SUM(A1)", buyer_address="-2+3"))
        self.post(c, self.body(None, number=None, status="draft", symbol="", template_no="", buyer_name="Nháp"))
        self.assertEqual(len(c.req("GET", "/api/einvoice/invoices?status=draft")[1]), 1)
        self.assertEqual(len(c.req("GET", "/api/einvoice/invoices?q=SUM")[1]), 1)
        self.assertEqual(len(c.req("GET", "/api/einvoice/invoices?from=2026-01-01&to=2026-12-31")[1]), 3)
        st, _, r, raw = c.req("GET", "/api/einvoice/invoices?format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        self.assertRegex(r.getheader("Content-Disposition"), r'filename="[0-9]{4}\.[0-9]{2}\.[0-9]{2}-So_Hoa_Don_Dien_Tu\.csv"')
        text = raw.decode("utf-8-sig")
        cells = [x for row in csv.reader(io.StringIO(text)) for x in row]
        self.assertFalse([x for x in cells if x[:1] in ("=", "+", "-", "@")], cells)
        self.assertTrue([x for x in cells if x.startswith("'=HYPERLINK")])
        self.assertIn("'@SUM(A1)", cells)

    def test_export_json_draft_and_no_network(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = c.req("POST", "/api/items", {"name": "Bút", "code": "BUT", "unit": "Cái", "inv_account": "156"})
        iid = js["id"]
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "purchase", "date": "2026-03-01", "partner_id": self.partner(c, "supplier", "NCC"),
                             "items": [{"description": "Bút", "debit_account": "156", "amount": 100_000, "item_id": iid, "quantity": 10, "vat_rate": 10}], "post": True})
        self.assertEqual(st, 200, js)
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-10", "partner_id": pid, "settlement": "payable", "post": True,
                             "items": [{"description": "Bút bi", "credit_account": "511", "amount": 70_000, "item_id": iid, "quantity": 2.5, "vat_rate": 8},
                                       {"description": "Dịch vụ", "credit_account": "511", "amount": 30_000, "vat_rate": 10}]})
        self.assertEqual(st, 200, js)
        vid, total = js["voucher"]["id"], js["voucher"]["total"]
        self.assertEqual(total, 70_000 + 5_600 + 30_000 + 3_000)
        d = self.post(c, self.body(vid, number=None, status="draft", total_amount=total, tax_amount=8_600))
        st, _, r, raw = c.req("GET", f"/api/einvoice/export?id={d['id']}")
        self.assertEqual(st, 200)
        self.assertRegex(r.getheader("Content-Disposition"), r'\.json"')
        doc = json.loads(raw)
        self.assertEqual(doc["dinh_dang"], "pg-hoa-don-nhap")
        self.assertIn("KHÔNG phải hóa đơn có giá trị pháp lý", doc["luu_y"])
        self.assertEqual(doc["nguoi_ban"]["ma_so_thue"], "0101234567")
        h = doc["hoa_don"][0]
        self.assertEqual((h["tong_thanh_toan"], h["tong_tien_thue"], h["tong_tien_chua_thue"]), (total, 8_600, 100_000))
        self.assertEqual(h["tong_thanh_toan_bang_chu"], "một trăm linh tám nghìn sáu trăm đồng chẵn")
        self.assertEqual([(x["ten_hang_hoa"], x["don_vi_tinh"], x["so_luong"], x["thanh_tien"], x["thue_suat_phan_tram"], x["tien_thue"]) for x in h["dong_hang"]],
                         [("Bút bi", "Cái", "2.5", 70_000, 8, 5_600), ("Dịch vụ", "", None, 30_000, 10, 3_000)])
        self.assertEqual(h["canh_bao"], [])
        # tổng không khớp chứng từ: bỏ dòng hàng và cảnh báo
        d2 = self.post(c, self.body(vid, number=None, status="draft", kind="original", total_amount=total + 1, tax_amount=8_600), 409)
        d3 = self.post(c, self.body(None, number=None, status="draft", total_amount=total + 1, tax_amount=8_600))
        self.assertEqual(c.req("PUT", f"/api/einvoice/invoices/{d3['id']}", {"voucher_id": vid})[0], 409)       # gốc thứ hai cho cùng chứng từ
        # xuất theo bộ lọc (các bản nháp)
        st, _, _, raw = c.req("GET", "/api/einvoice/export?status=draft")
        self.assertEqual(len(json.loads(raw)["hoa_don"]), 2)
        self.assertEqual(c.req("GET", "/api/einvoice/export?status=cancelled")[0], 404)
        # điểm nối nhà cung cấp: chỉ có 'file', submit mặc định từ chối, không gọi mạng
        info = c.req("GET", "/api/einvoice/info")[1]
        self.assertEqual([p["id"] for p in info["providers"]], ["file"])
        self.assertIn("không phát hành", info["not_issuing"])
        with self.assertRaises(Exception):
            ei.InvoiceProvider().submit({})
        src = open(os.path.join(ROOT, "app", "modules", "mod_einvoice.py"), encoding="utf-8").read()
        self.assertFalse(re.search(r"^\s*(import|from)\s+(urllib|http|socket|ssl|requests|smtplib|ftplib|xmlrpc|asyncio)\b", src, re.M))

    def test_export_replacement_refers_to_original(self):
        c, _ = self.register()
        vid, total, _ = self.sale_voucher(c)
        o = self.post(c, self.body(vid, number=11))
        self.post(c, self.body(None, number=None, status="draft", kind="replacement", related_id=o["id"]))
        st, _, _, raw = c.req("GET", "/api/einvoice/export?status=draft")
        h = json.loads(raw)["hoa_don"][0]
        self.assertEqual((h["loai"], h["hoa_don_goc"]["so"], h["hoa_don_goc"]["ky_hieu"]), ("thay_the", 11, "C26TAA"))

    def test_tenant_isolation(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        vid_a, _, no_a = self.sale_voucher(a)
        ia = self.post(a, self.body(vid_a, number=1))
        self.assertEqual(b.req("GET", "/api/einvoice/invoices")[1], [])
        for method, path, body in (("GET", f"/api/einvoice/invoices/{ia['id']}", None), ("PUT", f"/api/einvoice/invoices/{ia['id']}", {"note": "x"}),
                                   ("DELETE", f"/api/einvoice/invoices/{ia['id']}", None), ("POST", f"/api/einvoice/invoices/{ia['id']}/cancel", {"reason": "x"}),
                                   ("POST", f"/api/einvoice/invoices/{ia['id']}/issue", {}), ("GET", f"/api/einvoice/export?id={ia['id']}", None),
                                   ("GET", f"/api/einvoice/prefill/{vid_a}", None), ("GET", f"/api/print/{vid_a}", None)):
            self.assertEqual(b.req(method, path, body)[0], 404, (method, path))
        self.post(b, self.body(vid_a, number=1), 400)                                 # gắn chứng từ của doanh nghiệp khác
        self.post(b, self.body(None, number=2, kind="replacement", related_id=ia["id"]), 400)
        self.post(b, self.body(None, number=2, kind="adjustment", related_id=ia["id"]), 400)
        self.assertEqual(b.req("GET", "/api/einvoice/vouchers")[1], [])
        self.assertEqual(len(a.req("GET", "/api/einvoice/vouchers")[1]), 1)
        self.post(b, self.body(None, number=1))                                       # cùng số, cùng ký hiệu: doanh nghiệp B độc lập
        self.assertEqual(b.req("GET", "/api/einvoice/reconcile?from=2026-01-01&to=2026-12-31")[1]["summary"]["vouchers_checked"], 0)
        self.assertEqual(a.req("GET", "/api/einvoice/reconcile?from=2026-01-01&to=2026-12-31")[1]["summary"]["matched"], 1)
        self.assertEqual(len(b.req("GET", "/api/einvoice/numbering?year=2026")[1]["groups"]), 1)
        self.assertEqual(len(a.req("GET", "/api/einvoice/invoices")[1]), 1)
        a_audit = [x["action"] for x in a.req("GET", "/api/audit")[1]]
        self.assertIn("einvoice.create", a_audit)

    def test_roles(self):
        owner, _ = self.register()
        acc, view = self.make_role(owner, "accountant"), self.make_role(owner, "viewer")
        i = self.post(acc, self.body(None, number=1))
        self.assertEqual(view.req("GET", "/api/einvoice/invoices")[0], 200)
        self.assertEqual(view.req("GET", f"/api/einvoice/invoices/{i['id']}")[0], 200)
        self.assertEqual(view.req("GET", "/api/einvoice/reconcile")[0], 200)
        self.assertEqual(view.req("GET", f"/api/einvoice/export?id={i['id']}")[0], 200)
        self.assertEqual(view.req("GET", "/api/einvoice/info")[0], 200)
        for method, path, body in (("POST", "/api/einvoice/invoices", self.body(None, number=2)), ("PUT", f"/api/einvoice/invoices/{i['id']}", {"note": "x"}),
                                   ("DELETE", f"/api/einvoice/invoices/{i['id']}", None), ("POST", f"/api/einvoice/invoices/{i['id']}/cancel", {"reason": "x"}),
                                   ("POST", f"/api/einvoice/invoices/{i['id']}/issue", {})):
            self.assertEqual(view.req(method, path, body)[0], 403, (method, path))
        anon = Client(self.port)
        self.assertEqual(anon.req("GET", "/api/einvoice/invoices")[0], 401)
        self.assertEqual(anon.req("GET", "/api/print/1")[0], 401)
        self.assertEqual(anon.req("GET", "/api/branches")[0], 401)
        self.assertEqual(owner.req("GET", "/api/einvoice/invoices/%d" % i["id"])[0], 200)

    def test_csrf_required_for_writes(self):
        c, _ = self.register()
        self.assertEqual(c.req("POST", "/api/einvoice/invoices", self.body(None, number=1), csrf=False)[0], 403)
        self.assertEqual(c.req("POST", "/api/branches", {"code": "A", "name": "B"}, csrf=False)[0], 403)


class TestReconcile(Env):
    def test_all_categories(self):
        c, _ = self.register()
        pid = self.partner(c)
        mk = lambda amount=10_000_000, rate=10, post=True: self.sale(c, pid, amount=amount, rate=rate, post=post)[1]["voucher"]
        v_match, v_none, v_draft, v_total, v_tax, v_orphan = [mk() for _ in range(6)]
        v_unposted, v_repl, v_adj = mk(post=False), mk(), mk()
        n = iter(range(1, 100))
        self.post(c, self.body(v_match["id"], number=next(n)))
        self.post(c, self.body(v_draft["id"], number=None, status="draft"))
        self.post(c, self.body(v_total["id"], number=next(n), total_amount=11_000_001))
        self.post(c, self.body(v_tax["id"], number=next(n), tax_amount=999_999))
        o = self.post(c, self.body(v_orphan["id"], number=next(n)))
        # thay thế: gốc bị thay thế không tính, bản thay thế khớp
        r1 = self.post(c, self.body(v_repl["id"], number=next(n)))
        self.post(c, self.body(None, number=next(n), kind="replacement", related_id=r1["id"]))
        # điều chỉnh cộng theo dấu: 10.000.000 + 1.000.000 = 11.000.000 (thuế 900.000 + 100.000)
        a1 = self.post(c, self.body(v_adj["id"], number=next(n), total_amount=10_000_000, tax_amount=900_000))
        self.post(c, self.body(None, number=next(n), kind="adjustment", related_id=a1["id"], total_amount=1_000_000, tax_amount=100_000))
        # xóa chứng từ có hóa đơn: hóa đơn còn lại, mất liên kết
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{v_orphan['id']}")[0], 200)
        st, js, _, _ = c.req("GET", "/api/einvoice/reconcile?from=2026-01-01&to=2026-12-31")
        self.assertEqual(st, 200)
        s = js["summary"]
        self.assertEqual((s["vouchers_checked"], s["matched"], s["missing_invoice"], s["mismatch"], s["missing_voucher"]), (8, 3, 2, 2, 1), js)
        miss = {x["voucher_no"]: x["reason"] for x in js["missing_invoice"]}
        self.assertEqual(miss, {v_none["no"]: "none", v_draft["no"]: "only_draft"})
        mm = {x["voucher_no"]: x for x in js["mismatch"]}
        self.assertEqual((mm[v_total["no"]]["diff_total"], mm[v_total["no"]]["diff_tax"]), (1, 0))
        self.assertEqual((mm[v_tax["no"]]["diff_total"], mm[v_tax["no"]]["diff_tax"]), (0, -1))
        self.assertEqual(js["missing_voucher"][0]["id"], o["id"])
        self.assertEqual(js["missing_voucher"][0]["voucher_no"], v_orphan["no"])        # còn số chứng từ cũ để truy vết
        self.assertNotIn(v_unposted["no"], miss)                                        # chứng từ chưa ghi sổ không bị coi là thiếu hóa đơn
        # gắn lại chứng từ cho hóa đơn mồ côi
        newv = mk()
        st, js, _, _ = c.req("PUT", f"/api/einvoice/invoices/{o['id']}", {"voucher_id": newv["id"]})
        self.assertEqual((st, js["voucher_no"]), (200, newv["no"]), js)
        self.assertEqual(c.req("PUT", f"/api/einvoice/invoices/{o['id']}", {"voucher_id": v_match["id"]})[0], 409)   # đã gắn, không đổi
        # khoảng ngày ngoài kỳ
        js = c.req("GET", "/api/einvoice/reconcile?from=2025-01-01&to=2025-12-31")[1]
        self.assertEqual(js["summary"]["vouchers_checked"], 0)

    def test_issued_invoice_cancelled_leaves_voucher_missing_invoice(self):
        c, _ = self.register()
        vid, total, no = self.sale_voucher(c)
        o = self.post(c, self.body(vid, number=1))
        c.req("POST", f"/api/einvoice/invoices/{o['id']}/cancel", {"reason": "sai"})
        js = c.req("GET", "/api/einvoice/reconcile?from=2026-01-01&to=2026-12-31")[1]
        self.assertEqual([(x["voucher_no"], x["reason"]) for x in js["missing_invoice"]], [(no, "no_effective")])

    def test_vat_computed_per_line_like_ledger(self):
        c, _ = self.register()
        pid = self.partner(c)
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-10", "partner_id": pid, "settlement": "payable", "post": True,
                             "items": [{"description": "a", "credit_account": "511", "amount": 1005, "vat_rate": 8},
                                       {"description": "b", "credit_account": "511", "amount": 1010, "vat_rate": 5}]})
        v = js["voucher"]
        self.assertEqual(v["total"], 1005 + 80 + 1010 + 51)
        self.post(c, self.body(v["id"], number=1, total_amount=v["total"], tax_amount=131))
        s = c.req("GET", "/api/einvoice/reconcile?from=2026-01-01&to=2026-12-31")[1]["summary"]
        self.assertEqual((s["matched"], s["mismatch"]), (1, 0))


class TestBranches(Env):
    def test_owner_only_crud(self):
        owner, _ = self.register()
        acc, view = self.make_role(owner, "accountant"), self.make_role(owner, "viewer")
        st, js, _, _ = owner.req("POST", "/api/branches", {"code": "HN", "name": "Chi nhánh Hà Nội"})
        self.assertEqual((st, js), (200, {"code": "HN", "name": "Chi nhánh Hà Nội", "active": 1}))
        self.assertEqual(owner.req("POST", "/api/branches", {"code": "HN", "name": "Trùng"})[0], 409)
        for cl in (acc, view):
            self.assertEqual(cl.req("POST", "/api/branches", {"code": "HCM", "name": "x"})[0], 403)
            self.assertEqual(cl.req("PUT", "/api/branches/HN", {"name": "x"})[0], 403)
            self.assertEqual(cl.req("DELETE", "/api/branches/HN")[0], 403)
            st, js, _, _ = cl.req("GET", "/api/branches")
            self.assertEqual((st, [b["code"] for b in js]), (200, ["HN"]))               # mảng, người xem được đọc
            self.assertEqual(cl.req("GET", "/api/branches/summary")[0], 200)
        st, js, _, _ = owner.req("PUT", "/api/branches/HN", {"name": "Hà Nội 2", "active": False})
        self.assertEqual((st, js["name"], js["active"]), (200, "Hà Nội 2", 0))
        self.assertEqual(owner.req("PUT", "/api/branches/HN", {"active": "yes"})[0], 400)
        self.assertEqual(owner.req("PUT", "/api/branches/HN", {"name": ""})[0], 400)
        self.assertEqual(owner.req("PUT", "/api/branches/KHONG", {"name": "x"})[0], 404)
        self.assertEqual(owner.req("DELETE", "/api/branches/KHONG")[0], 404)
        self.assertEqual(owner.req("PUT", "/api/branches/HN", {"active": True})[1]["active"], 1)
        acts = [x["action"] for x in owner.req("GET", "/api/audit")[1]]
        self.assertTrue({"branch.create", "branch.update"} <= set(acts))

    def test_invalid_codes_and_names(self):
        owner, _ = self.register()
        for code in ("", "A B", "a/b", "٣١", "H\nN", "x" * 21, "Hà", None, 5, ["A"], "../x", "A;B"):
            self.assertEqual(owner.req("POST", "/api/branches", {"code": code, "name": "x"})[0], 400, repr(code))
        for name in ("", "  ", "x" * 201, None, 5, "A\x00B"):
            self.assertEqual(owner.req("POST", "/api/branches", {"code": "OK", "name": name})[0], 400, repr(name))
        self.assertEqual(owner.req("POST", "/api/branches", [])[0], 400)
        self.assertEqual(owner.req("GET", "/api/branches/summary?from=2026-13-40")[0], 400)
        self.assertEqual(owner.req("GET", "/api/branches/summary?from=2026-12-01&to=2026-01-01")[0], 400)

    def test_vouchers_counts_and_delete_rule(self):
        owner, _ = self.register()
        for code, name in (("HN", "Hà Nội"), ("HCM", "TP.HCM"), ("TRONG", "Chưa dùng")):
            owner.req("POST", "/api/branches", {"code": code, "name": name})
        pid = self.partner(owner)

        def sale(branch, date="2026-03-10", post=True):
            return owner.req("POST", "/api/vouchers", {"vtype": "sale", "date": date, "partner_id": pid, "settlement": "payable", "post": post, "branch": branch,
                                                       "items": [{"description": "x", "credit_account": "511", "amount": 1000, "vat_rate": 0}]})
        self.assertEqual(sale("HN")[0], 200)
        self.assertEqual(sale("HN", post=False)[0], 200)
        self.assertEqual(sale("HCM", "2025-05-05")[0], 200)
        self.assertEqual(sale("")[0], 200)
        self.assertEqual(sale("KHONG")[0], 400)
        js = owner.req("GET", "/api/branches/summary?from=2026-01-01&to=2026-12-31")[1]
        rows = {r["code"]: r for r in js["rows"]}
        self.assertEqual((rows["HN"]["total"], rows["HN"]["posted"], rows["HN"]["draft"], rows["HN"]["total_all"]), (2, 1, 1, 2))
        self.assertEqual((rows["HCM"]["total"], rows["HCM"]["total_all"]), (0, 1))
        self.assertEqual((rows[""]["total"], rows[""]["total_all"]), (1, 1))
        self.assertEqual(rows["HN"]["last_date"], "2026-03-10")
        self.assertEqual({b["code"]: b["voucher_count"] for b in owner.req("GET", "/api/branches")[1]}, {"HCM": 1, "HN": 2, "TRONG": 0})
        # chi nhánh đã có chứng từ: không xóa được; chưa có: xóa được
        st, js, _, _ = owner.req("DELETE", "/api/branches/HN")
        self.assertEqual(st, 409, js)
        self.assertEqual(owner.req("DELETE", "/api/branches/TRONG")[0], 200)
        self.assertEqual(owner.req("GET", "/api/branches")[1][0]["code"], "HCM")
        # ngừng dùng: chứng từ mới bị chặn, chứng từ cũ vẫn mở được
        self.assertEqual(owner.req("PUT", "/api/branches/HCM", {"active": False})[0], 200)
        self.assertEqual(sale("HCM")[0], 400)
        self.assertEqual(owner.req("GET", "/api/vouchers?vtype=sale")[0], 200)

    def test_tenant_isolation_and_quota(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        a.req("POST", "/api/branches", {"code": "HN", "name": "A Hà Nội"})
        self.assertEqual(b.req("GET", "/api/branches")[1], [])
        self.assertEqual(b.req("PUT", "/api/branches/HN", {"name": "chiếm"})[0], 404)
        self.assertEqual(b.req("DELETE", "/api/branches/HN")[0], 404)
        pid = self.partner(b)
        st, js, _, _ = b.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-10", "partner_id": pid, "settlement": "payable", "branch": "HN",
                                                       "items": [{"description": "x", "credit_account": "511", "amount": 1000, "vat_rate": 0}]})
        self.assertEqual(st, 400, js)                                                    # chi nhánh của doanh nghiệp khác
        self.assertEqual(b.req("POST", "/api/branches", {"code": "HN", "name": "B Hà Nội"})[0], 200)        # cùng mã ở doanh nghiệp B
        self.assertEqual(a.req("GET", "/api/branches")[1][0]["name"], "A Hà Nội")
        old = web.QUOTAS["branches"]
        try:
            web.QUOTAS["branches"] = 2
            self.assertEqual(b.req("POST", "/api/branches", {"code": "B2", "name": "x"})[0], 200)
            self.assertEqual(b.req("POST", "/api/branches", {"code": "B3", "name": "x"})[0], 409)
        finally:
            web.QUOTAS["branches"] = old


class TestPrint(Env):
    def cash_receipt(self, c, amount=123_456, branch=""):
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "cash_receipt", "date": "2026-03-10", "description": "Thu tiền bán hàng", "post": True, "branch": branch,
                                                      "lines": [{"description": "Thu tiền", "credit_account": "511", "amount": amount}]})
        self.assertEqual(st, 200, js)
        return js["voucher"]["id"]

    def test_receipt_print_data(self):
        c, _ = self.register()
        c.req("POST", "/api/branches", {"code": "HN", "name": "Hà Nội"})
        vid = self.cash_receipt(c, branch="HN")
        st, d, _, _ = c.req("GET", f"/api/print/{vid}")
        self.assertEqual(st, 200)
        self.assertEqual((d["title"], d["partner_label"], d["total"]), ("PHIẾU THU", "Người nộp tiền", 123_456))
        self.assertEqual(d["amount_words"], "một trăm hai mươi ba nghìn bốn trăm năm mươi sáu đồng chẵn")
        self.assertEqual(d["signatures"], ["Giám đốc", "Kế toán trưởng", "Người nộp tiền", "Người lập phiếu", "Thủ quỹ"])
        self.assertEqual((d["total_debit"], d["total_credit"]), (123_456, 123_456))
        self.assertEqual((d["tenant"]["name"], d["tenant"]["tax_code"], d["tenant"]["address"]), ("Công ty thử nghiệm", "0101234567", "Hà Nội"))
        self.assertEqual({(e["account_code"], e["debit"], e["credit"]) for e in d["entries"]}, {("111", 123_456, 0), ("511", 0, 123_456)})
        self.assertEqual(d["branch"], {"code": "HN", "name": "Hà Nội"})

    def test_titles_by_type(self):
        c, _ = self.register()
        pid = self.partner(c)
        sup = self.partner(c, "supplier", "NCC")
        mk = {
            "cash_payment": {"vtype": "cash_payment", "lines": [{"debit_account": "6428", "amount": 1000}]},
            "bank_receipt": {"vtype": "bank_receipt", "lines": [{"credit_account": "511", "amount": 1000}]},
            "bank_payment": {"vtype": "bank_payment", "lines": [{"debit_account": "6428", "amount": 1000}]},
            "purchase": {"vtype": "purchase", "partner_id": sup, "items": [{"description": "x", "debit_account": "156", "amount": 1000, "vat_rate": 0}], "invoice_symbol": "C26TAA", "invoice_no": "12", "invoice_date": "2026-03-09"},
            "sale": {"vtype": "sale", "partner_id": pid, "items": [{"description": "x", "credit_account": "511", "amount": 1000, "vat_rate": 10}]},
            "general": {"vtype": "general", "lines": [{"debit_account": "6428", "credit_account": "111", "amount": 1000}]},
            "opening": {"vtype": "opening", "lines": [{"account": "111", "debit": 1000}, {"account": "4118", "credit": 1000}]},
        }
        want = {"cash_payment": "PHIẾU CHI", "bank_receipt": "GIẤY BÁO CÓ", "bank_payment": "GIẤY BÁO NỢ", "purchase": "CHỨNG TỪ MUA HÀNG",
                "sale": "CHỨNG TỪ BÁN HÀNG", "general": "CHỨNG TỪ KẾ TOÁN", "opening": "CHỨNG TỪ SỐ DƯ ĐẦU KỲ"}
        for vt, body in mk.items():
            body = dict(body, date="2026-03-10", post=True, description="Diễn giải " + vt, settlement="payable") if vt in ("purchase", "sale") else dict(body, date="2026-03-10", post=True, description="Diễn giải " + vt)
            st, js, _, _ = c.req("POST", "/api/vouchers", body)
            self.assertEqual(st, 200, (vt, js))
            d = c.req("GET", f"/api/print/{js['voucher']['id']}")[1]
            self.assertEqual(d["title"], want[vt], vt)
            self.assertTrue(d["signatures"] and d["amount_words"].endswith("đồng chẵn"), vt)
            if vt == "sale":
                self.assertEqual((d["total"], d["amount_words"], d["partner_label"]), (1100, "một nghìn một trăm đồng chẵn", "Khách hàng"))
                self.assertEqual(d["signatures"][-2:], ["Người nhận hàng", "Người lập phiếu"])
            if vt == "purchase":
                self.assertEqual(d["invoice"], {"symbol": "C26TAA", "no": "12", "date": "2026-03-09"})
                self.assertIn("Người giao hàng", d["signatures"])
            if vt in ("bank_receipt", "bank_payment", "general", "opening"):
                self.assertEqual(d["signatures"], ["Giám đốc", "Kế toán trưởng", "Người lập biểu"])

    def test_isolation_roles_and_errors(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        vid = self.cash_receipt(a)
        self.assertEqual(b.req("GET", f"/api/print/{vid}")[0], 404)
        self.assertEqual(a.req("GET", "/api/print/99999")[0], 404)
        self.assertEqual(a.req("GET", "/api/print/abc")[0], 404)
        self.assertEqual(a.req("GET", "/api/print/-1")[0], 404)
        self.assertEqual(a.req("GET", "/api/print/%d%%0A" % vid)[0], 404)
        view = self.make_role(a, "viewer")
        self.assertEqual(view.req("GET", f"/api/print/{vid}")[0], 200)                  # người xem được in
        self.assertEqual(a.req("POST", f"/api/print/{vid}", {})[0], 405)


class TestModuleUiConventions(unittest.TestCase):
    """Giao diện mô-đun được máy chủ bọc sẵn các tên tiện ích; không được khai báo lại, không dùng API nguy hiểm."""
    NAMES = ("h", "fill", "sv", "add", "api", "modal", "confirmBox", "field", "errBox", "showErr", "tbl", "setPage", "toast", "money", "fmt", "fd",
             "pm", "todayISO", "yearStart", "can", "loadLookups", "accName", "partnerCode", "itemCode", "classOpts", "downloadCsv", "fxVnd", "S", "nf")
    FILES = ("branches.js", "einvoice.js", "import.js", "print.js")

    def src(self, fn):
        with open(os.path.join(ROOT, "app", "static", "modules", fn), encoding="utf-8") as f:
            return f.read()

    def test_no_top_level_redeclaration(self):
        pat = re.compile(r"^(?:const|let|var|function|async function|class)\s+(%s)\b" % "|".join(self.NAMES), re.M)
        for fn in self.FILES:
            self.assertEqual(pat.findall(self.src(fn)), [], fn)

    def test_no_dangerous_apis(self):
        bad = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|new Function|\son[a-z]+\s*=\s*[\"']|<script|<style|javascript:|\.html\(")
        for fn in self.FILES:
            self.assertIsNone(bad.search(self.src(fn)), fn)

    def test_registration_and_routes(self):
        for fn, route in (("branches.js", "#\\/branches"), ("einvoice.js", "#\\/einvoice"), ("import.js", "#\\/import"), ("print.js", "#\\/print\\/")):
            s = self.src(fn)
            self.assertIn("window.KETOAN_MODULES", s, fn)
            self.assertIn(route, s, fn)


class TestModulesJsServed(Base):
    def test_modules_js_wraps_every_file(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/modules.js")
        r = conn.getresponse()
        text = r.read().decode("utf-8")
        self.assertEqual(r.status, 200)
        for name in ("pageBranches", "pageEinvoice", "pageImport", "pagePrint", "/* branches.js */", "/* einvoice.js */", "/* import.js */", "/* print.js */"):
            self.assertIn(name, text)
        self.assertEqual(text.count("(function () {"), text.count("})();"))


if __name__ == "__main__":
    unittest.main()
