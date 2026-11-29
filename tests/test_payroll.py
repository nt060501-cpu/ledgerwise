"""Kiểm thử mô-đun lương, bảo hiểm, thuế TNCN. Số liệu mong đợi được tính tay từ tham số khởi tạo (tháng 11/2026:
lương cơ sở 2.530.000, lương tối thiểu vùng I 5.310.000, vùng IV 3.700.000, giảm trừ 15.500.000 và 6.200.000, biểu 5 bậc).

Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_payroll
"""
import csv
import io
import itertools
import sqlite3
import unittest
from urllib.parse import quote

from app import seed
from app.modules import mod_payroll as pr
from tests.test_app import PW, TEMP_PW, Base, Client

_tax = itertools.count(8000000001)

BRACKETS = [(10_000_000, 500), (30_000_000, 1000), (60_000_000, 2000), (100_000_000, 3000), (None, 3500)]


def tcode():
    return str(next(_tax))


class PayrollBase(Base):
    def emp(self, c, name, **kw):
        body = {"name": name, "tax_code": tcode(), "join_date": "2025-01-01", "contract_type": "indefinite", "region": 1,
                "dependents": 0, "salary": 0, "insured_salary": 0, "bhxh": False, "bhyt": False, "bhtn": False,
                "cost_account": "6421"}
        body.update(kw)
        st, js, _, _ = c.req("POST", "/api/payroll/employees", body)
        self.assertEqual(st, 200, js)
        return js["id"]

    def insured_emp(self, c, name, salary, insured=None, **kw):
        return self.emp(c, name, salary=salary, insured_salary=insured or salary, bhxh=True, bhyt=True, bhtn=True, **kw)

    def preview(self, c, month, lines, **kw):
        st, js, _, _ = c.req("POST", "/api/payroll/preview", {"month": month, "lines": lines, **kw})
        return st, js

    def one(self, c, eid, month="2026-11", **inp):
        st, js = self.preview(c, month, [{"employee_id": eid, **inp}])
        self.assertEqual(st, 200, js)
        return js["lines"][0]

    def user_client(self, owner, role):
        n = next(itertools.count(1000))
        name = f"{role}{id(owner) % 100000}{n}"
        st, js, _, _ = owner.req("POST", "/api/users", {"username": name, "full_name": role, "role": role, "password": TEMP_PW})
        self.assertEqual(st, 200, js)
        cl = Client(self.port)
        self.assertEqual(cl.req("POST", "/api/login", {"username": name, "password": TEMP_PW})[0], 200)
        self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
        return cl


class TestPureFunctions(unittest.TestCase):
    def test_progressive_tax_boundaries(self):
        cases = {0: 0, 1: 0, 5_000_000: 250_000, 10_000_000: 500_000, 20_000_000: 1_500_000, 30_000_000: 2_500_000,
                 45_000_000: 5_500_000, 60_000_000: 8_500_000, 80_000_000: 14_500_000, 100_000_000: 20_500_000,
                 150_000_000: 38_000_000}
        for base, tax in cases.items():
            self.assertEqual(pr.progressive_tax(base, BRACKETS), tax, base)
        # qua ranh giới một đồng: phần lẻ làm tròn nửa lên
        self.assertEqual(pr.progressive_tax(10_000_001, BRACKETS), 500_000)      # 0,1 đồng
        self.assertEqual(pr.progressive_tax(10_000_005, BRACKETS), 500_001)      # 0,5 đồng làm tròn lên
        self.assertEqual(pr.progressive_tax(30_000_005, BRACKETS), 2_500_001)    # 1,0 đồng
        self.assertEqual(pr.progressive_tax(100_000_010, BRACKETS), 20_500_004)  # 3,5 đồng làm tròn lên

    def test_rate_rounds_half_up_in_integers(self):
        self.assertEqual(pr.rate(1, 5000), 1)       # 0,5 lên 1
        self.assertEqual(pr.rate(1, 4999), 0)
        self.assertEqual(pr.rate(3, 1750), 1)       # 0,525
        self.assertEqual(pr.rate(2, 1750), 0)       # 0,35
        self.assertEqual(pr.rate(20_000_000, 800), 1_600_000)

    def test_month_helpers(self):
        self.assertEqual(pr.month_last("2026-02"), "2026-02-28")
        self.assertEqual(pr.month_last("2028-02"), "2028-02-29")
        self.assertEqual(pr.month_last("2026-12"), "2026-12-31")
        self.assertEqual(pr.month_shift("2026-11", 3), "2027-02")
        self.assertEqual(pr.day_before("2026-07-01"), "2026-06-30")

    def test_chart_accounts_match_circular_99(self):
        names = dict(seed.CHART_NAMES)
        expect = {"334": "Phải trả người lao động", "3382": "Kinh phí công đoàn", "3383": "Bảo hiểm xã hội", "3384": "Bảo hiểm y tế",
                  "3386": "Bảo hiểm thất nghiệp", "3335": "Thuế thu nhập cá nhân", "622": "Chi phí nhân công trực tiếp",
                  "6271": "Chi phí nhân viên phân xưởng", "6411": "Chi phí nhân viên", "6421": "Chi phí nhân viên quản lý"}
        postable = {c for c, _n, _p, _s, post, _t in seed.CHART if post}
        for code, name in expect.items():
            self.assertEqual(names.get(code), name, code)
            self.assertIn(code, postable, code)
        for code in (pr.ACC_PAYABLE, pr.ACC_KPCD, pr.ACC_BHXH, pr.ACC_BHYT, pr.ACC_BHTN, pr.ACC_TNCN):
            self.assertIn(code, postable)
        for code in ("627", "641", "642", "338", "333"):     # tài khoản tổng hợp: không được ghi trực tiếp
            self.assertNotIn(code, postable, code)
        self.assertIn("334", {c for c, *_r, t in seed.CHART if t})   # TK 334 theo dõi từng đối tượng

    def test_every_default_param_is_in_catalog_with_sources(self):
        for code, value, vf, vt, src, clause, status, note in pr.DEFAULT_PARAMS:
            self.assertIn(code, pr.CATALOG)
            self.assertIn(src, pr.SOURCES)
            self.assertIn(status, pr.STATUSES)
            self.assertTrue(pr.SOURCES[src][1].startswith("https://"), code)
            self.assertTrue(pr.URL_RE.fullmatch(pr.SOURCES[src][1]), code)
            self.assertTrue(vt is None or vt >= vf, code)
        # không chồng lấn hiệu lực trong cùng một mã
        by = {}
        for code, _v, vf, vt, *_ in pr.DEFAULT_PARAMS:
            by.setdefault(code, []).append((vf, vt))
        for code, spans in by.items():
            spans.sort()
            for (f1, t1), (f2, _t2) in zip(spans, spans[1:]):
                self.assertTrue(t1 is not None and t1 < f2, code)


class TestPayrollCalc(PayrollBase):
    def test_insurance_and_tax_hand_calculated(self):
        c, _ = self.register()
        a = self.insured_emp(c, "Nguyễn Văn An", 40_000_000, dependents=1)
        ln = self.one(c, a, salary=40_000_000)
        self.assertEqual((ln["base_si"], ln["base_ui"]), (40_000_000, 40_000_000))
        self.assertEqual((ln["bhxh_e"], ln["bhyt_e"], ln["bhtn_e"]), (3_200_000, 600_000, 400_000))
        self.assertEqual((ln["bhxh_er"], ln["bhyt_er"], ln["bhtn_er"], ln["kpcd"]), (7_000_000, 1_200_000, 400_000, 800_000))
        # 40.000.000 - 15.500.000 - 6.200.000 - 4.200.000 = 14.100.000: 10 triệu x 5 % + 4,1 triệu x 10 %
        self.assertEqual((ln["personal_ded"], ln["dependent_ded"], ln["tax_base"], ln["tax"]), (15_500_000, 6_200_000, 14_100_000, 910_000))
        self.assertEqual(ln["net"], 40_000_000 - 4_200_000 - 910_000)
        self.assertEqual(ln["tax_method"], "progressive")

    def test_insurance_ceilings_apply(self):
        c, _ = self.register()
        b = self.insured_emp(c, "Trần Thị Bình", 120_000_000)
        ln = self.one(c, b, salary=120_000_000)
        # BHXH, BHYT trần 20 x 2.530.000 = 50.600.000; BHTN trần 20 x 5.310.000 = 106.200.000
        self.assertEqual((ln["base_si"], ln["base_ui"]), (50_600_000, 106_200_000))
        self.assertEqual((ln["bhxh_e"], ln["bhyt_e"], ln["bhtn_e"]), (4_048_000, 759_000, 1_062_000))
        self.assertEqual((ln["bhxh_er"], ln["bhyt_er"], ln["bhtn_er"], ln["kpcd"]), (8_855_000, 1_518_000, 1_062_000, 1_012_000))
        # 120.000.000 - 15.500.000 - 5.869.000 = 98.631.000: 500.000 + 2.000.000 + 6.000.000 + 38.631.000 x 30 %
        self.assertEqual((ln["tax_base"], ln["tax"]), (98_631_000, 20_089_300))
        self.assertEqual(ln["net"], 120_000_000 - 5_869_000 - 20_089_300)

    def test_ceiling_before_july_2026_uses_old_base_salary(self):
        c, _ = self.register()
        e = self.insured_emp(c, "Lê Cường", 60_000_000)
        ln = self.one(c, e, "2026-06", salary=60_000_000)
        self.assertEqual((ln["base_si"], ln["base_ui"]), (46_800_000, 60_000_000))     # 20 x 2.340.000
        self.assertEqual((ln["bhxh_e"], ln["bhyt_e"], ln["bhtn_e"]), (3_744_000, 702_000, 600_000))
        self.assertEqual((ln["bhxh_er"], ln["bhyt_er"], ln["kpcd"]), (8_190_000, 1_404_000, 936_000))

    def test_floor_by_region_and_flags(self):
        c, _ = self.register()
        e = self.insured_emp(c, "Phạm Dũng", 3_000_000, region=4)
        ln = self.one(c, e, salary=3_000_000)
        self.assertEqual((ln["base_si"], ln["base_ui"]), (3_700_000, 3_700_000))       # sàn vùng IV
        self.assertEqual((ln["bhxh_e"], ln["bhyt_e"], ln["bhtn_e"]), (296_000, 55_500, 37_000))
        self.assertEqual((ln["bhxh_er"], ln["bhyt_er"], ln["bhtn_er"], ln["kpcd"]), (647_500, 111_000, 37_000, 74_000))
        # không tham gia BHTN và BHXH
        f = self.emp(c, "Hà Em", salary=10_000_000, insured_salary=10_000_000, bhxh=False, bhyt=True, bhtn=False)
        ln = self.one(c, f, salary=10_000_000)
        self.assertEqual((ln["bhxh_e"], ln["bhtn_e"], ln["bhxh_er"], ln["kpcd"], ln["bhtn_er"]), (0, 0, 0, 0, 0))
        self.assertEqual((ln["bhyt_e"], ln["bhyt_er"]), (150_000, 300_000))
        # vùng I năm 2027 theo Nghị định 399/2026/NĐ-CP: sàn 5.700.000
        g = self.insured_emp(c, "Ngô Giang", 4_000_000)
        ln = self.one(c, g, "2027-01", salary=4_000_000)
        self.assertEqual((ln["base_si"], ln["bhxh_e"]), (5_700_000, 456_000))

    def test_progressive_boundaries_through_api(self):
        c, _ = self.register()
        e = self.emp(c, "Không bảo hiểm")
        cases = [(10_000_000, 0), (15_500_000, 0), (25_500_000, 500_000), (25_500_010, 500_001), (45_500_000, 2_500_000),
                 (45_500_005, 2_500_001), (75_500_000, 8_500_000), (75_500_010, 8_500_003), (115_500_000, 20_500_000),
                 (115_500_010, 20_500_004), (125_500_000, 24_000_000)]
        for salary, tax in cases:
            self.assertEqual(self.one(c, e, salary=salary)["tax"], tax, salary)

    def test_dependents_and_other_deductions(self):
        c, _ = self.register()
        e = self.emp(c, "Có hai người phụ thuộc", dependents=2)
        ln = self.one(c, e, salary=37_900_000)            # 37,9 - 15,5 - 12,4 = 10 triệu
        self.assertEqual((ln["dependent_ded"], ln["tax_base"], ln["tax"]), (12_400_000, 10_000_000, 500_000))
        ln = self.one(c, e, salary=37_900_000, other_deduction=1_000_000)
        self.assertEqual((ln["other_ded"], ln["tax_base"], ln["tax"]), (1_000_000, 9_000_000, 450_000))
        # không đăng ký giảm trừ tại đơn vị này: không trừ bản thân và người phụ thuộc
        n = self.emp(c, "Hai nơi", dependents=2, claim_deduction=False)
        ln = self.one(c, n, salary=20_000_000)
        self.assertEqual((ln["personal_ded"], ln["dependent_ded"], ln["tax_base"], ln["tax"]), (0, 0, 20_000_000, 1_500_000))

    def test_flat_withholding_and_non_resident(self):
        c, _ = self.register()
        s = self.emp(c, "Hợp đồng ngắn", contract_type="short")
        self.assertEqual(self.one(c, s, salary=4_999_999)["tax"], 0)           # dưới ngưỡng 5 triệu mỗi lần
        ln = self.one(c, s, salary=5_000_000)
        self.assertEqual((ln["tax"], ln["tax_method"], ln["personal_ded"]), (500_000, "flat", 0))
        self.assertEqual(self.one(c, s, "2026-06", salary=2_000_000)["tax"], 200_000)   # trước 01/7/2026 ngưỡng 2 triệu (chưa kiểm chứng)
        n = self.emp(c, "Chuyên gia nước ngoài", resident=False, dependents=3)
        ln = self.one(c, n, salary=10_000_000)
        self.assertEqual((ln["tax"], ln["tax_method"], ln["personal_ded"], ln["dependent_ded"]), (2_000_000, "nonresident", 0, 0))

    def test_meal_allowance_cap_follows_effective_date(self):
        c, _ = self.register()
        e = self.emp(c, "Ăn trưa")
        ln = self.one(c, e, salary=20_000_000, allow_meal=1_500_000)
        self.assertEqual((ln["gross"], ln["meal_excess"], ln["exempt_income"], ln["taxable_income"]), (21_500_000, 300_000, 1_200_000, 20_300_000))
        self.assertEqual((ln["tax_base"], ln["tax"]), (4_800_000, 240_000))
        ln = self.one(c, e, "2026-06", salary=20_000_000, allow_meal=1_500_000)    # mức cũ 730.000
        self.assertEqual((ln["meal_excess"], ln["exempt_income"], ln["tax"]), (770_000, 730_000, 263_500))
        # phụ cấp không chịu thuế khác và thưởng
        ln = self.one(c, e, salary=20_000_000, allow_exempt=2_000_000, bonus=5_000_000, allow_taxable=1_000_000)
        self.assertEqual((ln["gross"], ln["exempt_income"], ln["taxable_income"]), (28_000_000, 2_000_000, 26_000_000))
        self.assertEqual(ln["tax"], 500_000 + 50_000)        # base 10.500.000

    def test_warnings_list_unverified_parameters(self):
        c, _ = self.register()
        e = self.insured_emp(c, "Cảnh báo", 20_000_000)
        st, js = self.preview(c, "2026-11", [{"employee_id": e, "salary": 20_000_000}])
        codes = {w["code"]: w["status"] for w in js["warnings"]}
        self.assertEqual(codes["tncn_meal_cap"], "partial")
        self.assertEqual(codes["kpcd_rate"], "partial")
        self.assertEqual(codes["si_floor_override"], "unverified")
        self.assertNotIn("tncn_b1_limit", codes)             # tham số đã kiểm chứng không bị cảnh báo
        self.assertIn("không phải tư vấn", js["disclaimer"])

    def test_params_outside_validity_block_calculation(self):
        c, _ = self.register()
        e = self.emp(c, "Trước kỳ")
        st, js = self.preview(c, "2025-12", [{"employee_id": e, "salary": 10_000_000}])
        self.assertEqual(st, 409, js)
        self.assertIn("Chưa có tham số", js["error"])

    def test_prefill_and_employee_period_check(self):
        c, _ = self.register()
        a = self.emp(c, "Đủ điều kiện", salary=10_000_000)
        self.emp(c, "Chưa có lương", salary=0)
        self.emp(c, "Vào sau", salary=9_000_000, join_date="2027-03-01")
        self.emp(c, "Đã nghỉ", salary=9_000_000, leave_date="2026-10-31")
        st, js = self.preview(c, "2026-11", None, prefill=True)
        self.assertEqual(st, 200, js)
        self.assertEqual([x["employee_id"] for x in js["lines"]], [a])
        st, js = self.preview(c, "2026-11", [{"employee_id": a, "salary": 1}])
        self.assertEqual(st, 200)
        _, emps, _, _ = c.req("GET", "/api/payroll/employees")
        late = next(x["id"] for x in emps if x["partner_name"] == "Vào sau")
        gone = next(x["id"] for x in emps if x["partner_name"] == "Đã nghỉ")
        for eid in (late, gone):
            st, js = self.preview(c, "2026-11", [{"employee_id": eid, "salary": 1_000_000}])
            self.assertEqual(st, 400, js)
            self.assertIn("chưa vào hoặc đã nghỉ", js["error"])


class TestPayrollPosting(PayrollBase):
    def setup_two(self):
        c, _ = self.register()
        a = self.insured_emp(c, "Nguyễn Văn An", 40_000_000, dependents=1)
        b = self.insured_emp(c, "Trần Thị Bình", 120_000_000, contract_type="fixed", cost_account="6271", object_code="PX01")
        return c, a, b

    def lines(self, a, b):
        return [{"employee_id": a, "salary": 40_000_000}, {"employee_id": b, "salary": 120_000_000}]

    def sums(self, vid, c):
        _, js, _, _ = c.req("GET", f"/api/vouchers/{vid}")
        d, k = {}, {}
        for e in js["entries"]:
            if e["debit"]:
                d[e["account_code"]] = d.get(e["account_code"], 0) + e["debit"]
            if e["credit"]:
                k[e["account_code"]] = k.get(e["account_code"], 0) + e["credit"]
        return js, d, k

    def test_post_creates_balanced_voucher_with_correct_accounts(self):
        c, a, b = self.setup_two()
        st, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        self.assertEqual(st, 200, js)
        sid = js["sheet"]["id"]
        self.assertEqual(js["sheet"]["state"], "draft")
        self.assertEqual((js["totals"]["gross"], js["totals"]["tax"]), (160_000_000, 20_999_300))
        st, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        self.assertEqual(st, 200, js)
        self.assertEqual(js["sheet"]["state"], "posted")
        self.assertTrue(js["sheet"]["voucher_no"].startswith("LG26-"))
        self.assertEqual(js["voucher_diff"], 0)
        vid = js["sheet"]["voucher_id"]
        v, debit, credit = self.sums(vid, c)
        self.assertEqual((v["voucher"]["vtype"], v["voucher"]["status"], v["voucher"]["date"]), ("payroll", "posted", "2026-11-30"))
        self.assertEqual(v["voucher"]["total"], 212_915_300)
        self.assertEqual(sum(debit.values()), sum(credit.values()))
        self.assertEqual(sum(credit.values()), 212_915_300)
        self.assertEqual(credit, {"334": 160_000_000, "3383": 23_103_000, "3384": 4_077_000, "3386": 2_924_000, "3382": 1_812_000,
                                  "3335": 20_999_300})
        self.assertEqual(debit, {"6421": 49_400_000, "6271": 132_447_000, "334": 31_068_300})
        # TK 334 theo từng người = thực lĩnh
        _, rep, _, _ = c.req("GET", "/api/reports/partners?account=334&from=2026-01-01&to=2026-12-31")
        bal = {r["name"]: r["close_c"] for r in rep["rows"]}
        self.assertEqual(bal, {"Nguyễn Văn An": 34_890_000, "Trần Thị Bình": 94_041_700})
        # mã đối tượng tập hợp chi phí nằm trên dòng chi phí và dòng trích của bộ phận
        con = sqlite3.connect(self.dbpath)
        objs = {r[0] for r in con.execute("SELECT DISTINCT object_code FROM voucher_lines WHERE voucher_id=? AND account_code IN ('6271','3383')", (vid,))}
        con.close()
        self.assertIn("PX01", objs)

    def test_unpost_removes_voucher_and_allows_edit_and_repost(self):
        c, a, b = self.setup_two()
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        sid = js["sheet"]["id"]
        _, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        vid = js["sheet"]["voucher_id"]
        # đã ghi sổ: không sửa, không xóa, không ghi sổ lần hai
        self.assertEqual(c.req("PUT", f"/api/payroll/sheets/{sid}", {"lines": self.lines(a, b)})[0], 409)
        self.assertEqual(c.req("DELETE", f"/api/payroll/sheets/{sid}")[0], 409)
        self.assertEqual(c.req("POST", f"/api/payroll/sheets/{sid}/post")[0], 409)
        st, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/unpost")
        self.assertEqual(st, 200, js)
        self.assertEqual((js["sheet"]["state"], js["sheet"]["voucher_id"]), ("draft", None))
        self.assertEqual(c.req("GET", f"/api/vouchers/{vid}")[0], 404)
        _, rep, _, _ = c.req("GET", "/api/reports/partners?account=334&from=2026-01-01&to=2026-12-31")
        self.assertEqual(rep["rows"], [])
        self.assertEqual(c.req("POST", f"/api/payroll/sheets/{sid}/unpost")[0], 409)     # chưa ghi sổ
        st, js, _, _ = c.req("PUT", f"/api/payroll/sheets/{sid}", {"lines": [{"employee_id": a, "salary": 41_000_000}]})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["totals"]["gross"], 41_000_000)
        st, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        self.assertEqual(st, 200, js)
        _, _, credit = self.sums(js["sheet"]["voucher_id"], c)
        self.assertEqual(credit["334"], 41_000_000)
        c.req("POST", f"/api/payroll/sheets/{sid}/unpost")
        self.assertEqual(c.req("DELETE", f"/api/payroll/sheets/{sid}")[0], 200)
        self.assertEqual(c.req("GET", f"/api/payroll/sheets/{sid}")[0], 404)

    def test_lock_date_blocks_post_and_unpost(self):
        c, a, b = self.setup_two()
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        sid = js["sheet"]["id"]
        # khóa sổ trước khi ghi sổ: bị chặn, bảng lương vẫn là bản nháp, không có chứng từ
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-11-30"}})[0], 200)
        st, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        self.assertEqual(st, 409, js)
        self.assertEqual(c.req("GET", f"/api/payroll/sheets/{sid}")[1]["sheet"]["state"], "draft")
        self.assertEqual(c.req("GET", "/api/vouchers?vtype=payroll")[1], [])
        # ghi sổ trước, khóa sổ sau (doanh nghiệp khác): hủy ghi sổ bị chặn, chứng từ còn nguyên
        c2, a2, b2 = self.setup_two()
        _, js, _, _ = c2.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a2, b2)})
        sid2 = js["sheet"]["id"]
        self.assertEqual(c2.req("POST", f"/api/payroll/sheets/{sid2}/post")[0], 200)
        self.assertEqual(c2.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-11-30"}})[0], 200)
        st, js, _, _ = c2.req("POST", f"/api/payroll/sheets/{sid2}/unpost")
        self.assertEqual(st, 409, js)
        self.assertEqual(c2.req("GET", f"/api/payroll/sheets/{sid2}")[1]["sheet"]["state"], "posted")
        self.assertEqual(len(c2.req("GET", "/api/vouchers?vtype=payroll")[1]), 1)

    def test_voucher_deleted_elsewhere_returns_sheet_to_draft(self):
        c, a, b = self.setup_two()
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        sid = js["sheet"]["id"]
        _, js, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{js['sheet']['voucher_id']}")[0], 200)
        self.assertEqual(c.req("GET", f"/api/payroll/sheets/{sid}")[1]["sheet"]["state"], "draft")
        self.assertEqual(c.req("POST", f"/api/payroll/sheets/{sid}/post")[0], 200)

    def test_post_recalculates_with_current_employee_data(self):
        c, a, b = self.setup_two()
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        sid = js["sheet"]["id"]
        _, emps, _, _ = c.req("GET", "/api/payroll/employees")
        an = next(x for x in emps if x["id"] == a)
        an["dependents"] = 2
        st, js, _, _ = c.req("PUT", f"/api/payroll/employees/{a}", {k: an[k] for k in ("dependents", "region", "salary", "insured_salary", "join_date",
                                                                                          "contract_type", "cost_account")})
        self.assertEqual(st, 200, js)
        # bản nháp được tính lại theo số người phụ thuộc mới: 2 người, giảm trừ 12.400.000
        _, d, _, _ = c.req("GET", f"/api/payroll/sheets/{sid}")
        la = next(x for x in d["lines"] if x["employee_id"] == a)
        self.assertEqual((la["dependent_ded"], la["tax_base"], la["tax"]), (12_400_000, 7_900_000, 395_000))
        _, d, _, _ = c.req("POST", f"/api/payroll/sheets/{sid}/post")
        la = next(x for x in d["lines"] if x["employee_id"] == a)
        self.assertEqual(la["tax"], 395_000)       # số liệu chốt khi ghi sổ
        # sau khi ghi sổ, đổi hồ sơ không làm đổi số liệu đã chốt
        c.req("PUT", f"/api/payroll/employees/{a}", {"dependents": 0})
        _, d, _, _ = c.req("GET", f"/api/payroll/sheets/{sid}")
        self.assertEqual(next(x for x in d["lines"] if x["employee_id"] == a)["tax"], 395_000)

    def test_sheet_validation(self):
        c, a, b = self.setup_two()
        ok = {"month": "2026-11", "lines": self.lines(a, b)}
        self.assertEqual(c.req("POST", "/api/payroll/sheets", ok)[0], 200)
        self.assertEqual(c.req("POST", "/api/payroll/sheets", ok)[0], 409)               # trùng tháng
        bad = [({"lines": []}, "ít nhất một"), ({"lines": "x"}, "ít nhất một"),
               ({"lines": [{"employee_id": a, "salary": 1}] * 2}, "hai lần"),
               ({"lines": [{"employee_id": 999999, "salary": 1}]}, "không tồn tại"),
               ({"lines": [{"employee_id": a, "salary": 0}]}, "lớn hơn 0"),
               ({"lines": [{"employee_id": a, "salary": 1}]}, "âm"),                      # lương 1 đồng không đủ trừ bảo hiểm
               ({"lines": [{"employee_id": a, "salary": 10_000_000, "expense_account": "111"}]}, "622, 627, 641, 642"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000, "expense_account": "627"}]}, "tổng hợp"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000, "expense_account": "9999"}]}, "622, 627, 641, 642"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000, "object_code": "a b"}]}, "mã đối tượng"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000}], "pay_date": "2026-01-01"}, "Ngày chi trả"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000}], "pay_date": "2027-04-01"}, "Ngày chi trả"),
               ({"lines": [{"employee_id": a, "salary": 10_000_000}] * 1001}, "quá nhiều")]
        for extra, expect in bad:
            st, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-10", **extra})
            self.assertEqual(st, 400, extra)
            self.assertIn(expect, js["error"], extra)
        self.assertEqual(c.req("GET", "/api/payroll/sheets?year=2026")[1]["sheets"][0]["month"], "2026-11")
        self.assertEqual(len(c.req("GET", "/api/payroll/sheets?year=2026")[1]["sheets"]), 1)    # các yêu cầu lỗi không để lại bản ghi
        self.assertEqual(c.req("GET", "/api/payroll/sheets?year=abc")[0], 400)

    def test_audit_trail(self):
        c, a, b = self.setup_two()
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": self.lines(a, b)})
        sid = js["sheet"]["id"]
        c.req("POST", f"/api/payroll/sheets/{sid}/post")
        c.req("POST", f"/api/payroll/sheets/{sid}/unpost")
        _, log, _, _ = c.req("GET", "/api/audit?limit=200")
        actions = {x["action"] for x in log}
        for act in ("payroll.params_seed", "payroll.employee_create", "payroll.sheet_create", "payroll.sheet_post", "payroll.sheet_unpost",
                    "voucher.create", "voucher.delete"):
            self.assertIn(act, actions)
        self.assertNotIn("40000000", " ".join(x["detail"] for x in log if x["action"] == "payroll.employee_create"))


class TestPayrollParams(PayrollBase):
    NEW = {"code": "tncn_meal_cap", "value": 2_000_000, "valid_from": "2026-12-01", "source_doc": "Văn bản thử nghiệm",
           "source_clause": "Điều 1", "source_url": "https://example.vn/van-ban", "status": "unverified", "note": "thử"}

    def test_seeded_with_sources_and_status(self):
        c, _ = self.register()
        st, js, _, _ = c.req("GET", "/api/payroll/params")
        self.assertEqual(st, 200)
        rows = js["rows"]
        self.assertGreater(len(rows), 40)
        for r in rows:
            self.assertTrue(r["source_doc"] and r["source_url"].startswith("https://"), r["code"])
            self.assertIn(r["status"], ("verified", "partial", "unverified"))
        pick = lambda code, d: next(r for r in rows if r["code"] == code and r["valid_from"] <= d and (r["valid_to"] is None or d <= r["valid_to"]))
        self.assertEqual(pick("si_luong_co_so", "2026-07-01")["value"], 2_530_000)
        self.assertEqual(pick("si_luong_co_so", "2026-06-30")["value"], 2_340_000)
        self.assertEqual([pick(f"min_wage_{i}", "2026-11-23")["value"] for i in (1, 2, 3, 4)], [5_310_000, 4_730_000, 4_140_000, 3_700_000])
        self.assertEqual([pick(f"min_wage_{i}", "2027-01-01")["value"] for i in (1, 2, 3, 4)], [5_700_000, 5_080_000, 4_450_000, 4_040_000])
        self.assertEqual((pick("tncn_personal_deduction", "2026-11-23")["value"], pick("tncn_dependent_deduction", "2026-11-23")["value"]),
                         (15_500_000, 6_200_000))
        self.assertEqual([pick(f"tncn_b{i}_rate", "2026-11-23")["value"] for i in range(1, 6)], [500, 1000, 2000, 3000, 3500])
        self.assertEqual(pick("bhxh_rate_emp", "2026-11-23")["value"], 800)
        self.assertEqual(pick("kpcd_rate", "2026-11-23")["status"], "partial")
        self.assertEqual(pick("si_floor_override", "2026-11-23")["status"], "unverified")
        self.assertEqual(pick("min_wage_1", "2026-11-23")["status"], "verified")
        self.assertEqual(c.req("GET", "/api/payroll/params")[1]["rows"], rows)           # nạp khởi tạo chỉ một lần
        self.assertIn("không phải tư vấn", js["disclaimer"])

    def test_new_version_closes_previous_and_applies_by_date(self):
        c, _ = self.register()
        e = self.emp(c, "Ăn trưa")
        st, js, _, _ = c.req("POST", "/api/payroll/params", self.NEW)
        self.assertEqual(st, 200, js)
        new_id = js["id"]
        rows = c.req("GET", "/api/payroll/params")[1]["rows"]
        caps = {r["valid_from"]: r for r in rows if r["code"] == "tncn_meal_cap"}
        self.assertEqual(caps["2026-07-01"]["valid_to"], "2026-11-30")
        self.assertIsNone(caps["2026-12-01"]["valid_to"])
        ln = self.one(c, e, "2026-12", salary=20_000_000, allow_meal=1_800_000)
        self.assertEqual((ln["meal_excess"], ln["exempt_income"]), (0, 1_800_000))
        self.assertEqual(self.one(c, e, "2026-11", salary=20_000_000, allow_meal=1_800_000)["meal_excess"], 600_000)
        self.assertEqual(c.req("POST", "/api/payroll/params", self.NEW)[0], 409)         # trùng ngày bắt đầu
        body = {**self.NEW, "value": 1_900_000, "status": "partial"}
        body.pop("code"), body.pop("valid_from")
        self.assertEqual(c.req("PUT", f"/api/payroll/params/{new_id}", body)[0], 200)
        self.assertEqual(self.one(c, e, "2026-12", salary=20_000_000, allow_meal=1_900_000)["meal_excess"], 0)
        # xóa phiên bản mới thì phiên bản trước mở lại
        self.assertEqual(c.req("DELETE", f"/api/payroll/params/{new_id}")[0], 200)
        rows = c.req("GET", "/api/payroll/params")[1]["rows"]
        self.assertIsNone(next(r for r in rows if r["code"] == "tncn_meal_cap" and r["valid_from"] == "2026-07-01")["valid_to"])
        only = next(r["id"] for r in rows if r["code"] == "si_floor_override")
        self.assertEqual(c.req("DELETE", f"/api/payroll/params/{only}")[0], 409)        # phải còn ít nhất một phiên bản

    def test_param_validation(self):
        c, _ = self.register()
        bad = [({"code": "khong_co"}, "Mã tham số"), ({"value": -1}, "giới hạn"), ({"value": 10**13}, "giới hạn"), ({"value": 1.5}, "số nguyên"),
               ({"value": "٢٠٠"}, "số nguyên"), ({"code": "bhxh_rate_emp", "value": 10001}, "giới hạn"), ({"valid_from": "2026-13-01"}, "không hợp lệ"),
               ({"valid_to": "2020-01-01"}, "sau hoặc bằng"), ({"status": "ok"}, "Trạng thái"), ({"source_doc": ""}, "không được để trống"),
               ({"source_url": "javascript:alert(1)"}, "http"), ({"source_url": "https://x.vn/<script>"}, "http"),
               ({"source_url": "https://x.vn/" + "a" * 600}, "quá dài"), ({"note": "n" * 700}, "quá dài")]
        for extra, expect in bad:
            st, js, _, _ = c.req("POST", "/api/payroll/params", {**self.NEW, **extra})
            self.assertEqual(st, 400, extra)
            self.assertIn(expect, js["error"], extra)
        self.assertEqual(c.req("PUT", "/api/payroll/params/99999999", {**self.NEW})[0], 404)

    def test_invalid_bracket_table_is_rejected_at_calculation(self):
        c, _ = self.register()
        e = self.emp(c, "Biểu thuế sai")
        _, js, _, _ = c.req("GET", "/api/payroll/params")
        b3 = next(r for r in js["rows"] if r["code"] == "tncn_b3_limit")
        body = {k: b3[k] for k in ("source_doc", "source_clause", "source_url", "status", "note")}
        self.assertEqual(c.req("PUT", f"/api/payroll/params/{b3['id']}", {**body, "value": 20_000_000})[0], 200)   # thấp hơn ngưỡng bậc 2
        st, js = self.preview(c, "2026-11", [{"employee_id": e, "salary": 30_000_000}])
        self.assertEqual(st, 409, js)
        self.assertIn("không hợp lệ", js["error"])


class TestPayrollSecurity(PayrollBase):
    def test_roles(self):
        owner, _ = self.register()
        e = self.emp(owner, "Người lao động", salary=10_000_000)
        view, acc = self.user_client(owner, "viewer"), self.user_client(owner, "accountant")
        self.assertEqual(view.req("GET", "/api/payroll/params")[0], 200)                  # tham số pháp luật: viewer được xem
        for method, path, body in [("GET", "/api/payroll/employees", None), ("GET", "/api/payroll/sheets", None),
                                   ("GET", "/api/payroll/tax/periodic?year=2026&month=11", None),
                                   ("GET", "/api/payroll/tax/annual?year=2026", None),
                                   ("POST", "/api/payroll/employees", {"name": "X", "join_date": "2026-01-01"}),
                                   ("PUT", f"/api/payroll/employees/{e}", {"dependents": 1}),
                                   ("POST", "/api/payroll/preview", {"month": "2026-11", "prefill": True}),
                                   ("POST", "/api/payroll/sheets", {"month": "2026-11", "prefill": True}),
                                   ("POST", "/api/payroll/sheets/1/post", None), ("POST", "/api/payroll/sheets/1/unpost", None),
                                   ("DELETE", "/api/payroll/sheets/1", None),
                                   ("POST", "/api/payroll/params", TestPayrollParams.NEW), ("PUT", "/api/payroll/params/1", TestPayrollParams.NEW),
                                   ("DELETE", "/api/payroll/params/1", None)]:
            self.assertEqual(view.req(method, path, body)[0], 403, (method, path))
        # kế toán ghi được hồ sơ và bảng lương, nhưng không sửa tham số pháp luật
        self.assertEqual(acc.req("POST", "/api/payroll/sheets", {"month": "2026-11", "prefill": True})[0], 200)
        for method, path, body in [("POST", "/api/payroll/params", TestPayrollParams.NEW), ("PUT", "/api/payroll/params/1", TestPayrollParams.NEW),
                                   ("DELETE", "/api/payroll/params/1", None)]:
            self.assertEqual(acc.req(method, path, body)[0], 403, (method, path))
        anon = Client(self.port)
        self.assertEqual(anon.req("GET", "/api/payroll/params")[0], 401)
        self.assertEqual(anon.req("GET", "/api/payroll/employees")[0], 401)

    def test_csrf_header_required_for_writes(self):
        c, _ = self.register()
        st, js, _, _ = c.req("POST", "/api/payroll/employees", {"name": "A", "join_date": "2026-01-01"}, csrf=False)
        self.assertEqual(st, 403)

    def test_tenant_isolation(self):
        a, _ = self.register("Công ty A")
        b, _ = self.register("Công ty B")
        ea = self.emp(a, "Người của A", salary=10_000_000)
        _, js, _, _ = a.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": [{"employee_id": ea, "salary": 10_000_000}]})
        sid = js["sheet"]["id"]
        pa = a.req("GET", "/api/payroll/employees")[1][0]["partner_id"]
        self.assertEqual(b.req("GET", "/api/payroll/employees")[1], [])
        self.assertEqual(b.req("GET", "/api/payroll/sheets?year=2026")[1]["sheets"], [])
        for method, path, body in [("GET", f"/api/payroll/sheets/{sid}", None), ("POST", f"/api/payroll/sheets/{sid}/post", None),
                                   ("POST", f"/api/payroll/sheets/{sid}/unpost", None), ("DELETE", f"/api/payroll/sheets/{sid}", None),
                                   ("PUT", f"/api/payroll/sheets/{sid}", {"lines": [{"employee_id": ea, "salary": 5}]}),
                                   ("PUT", f"/api/payroll/employees/{ea}", {"dependents": 5})]:
            self.assertEqual(b.req(method, path, body)[0], 404, (method, path))
        st, js = self.preview(b, "2026-11", [{"employee_id": ea, "salary": 10_000_000}])
        self.assertEqual(st, 400, js)                                                       # hồ sơ của doanh nghiệp khác không tồn tại
        st, js, _, _ = b.req("POST", "/api/payroll/employees", {"partner_id": pa, "join_date": "2026-01-01"})
        self.assertEqual(st, 400, js)                                                       # đối tượng của doanh nghiệp khác
        # tham số của hai doanh nghiệp độc lập
        pb = b.req("GET", "/api/payroll/params")[1]["rows"]
        pida = next(r["id"] for r in a.req("GET", "/api/payroll/params")[1]["rows"] if r["code"] == "kpcd_rate")
        body = {k: pb[0][k] for k in ("source_doc", "source_clause", "source_url", "status", "note")}
        self.assertEqual(b.req("PUT", f"/api/payroll/params/{pida}", {**body, "value": 1})[0], 404)
        self.assertEqual(b.req("DELETE", f"/api/payroll/params/{pida}")[0], 404)
        a.req("POST", "/api/payroll/params", {**TestPayrollParams.NEW, "code": "kpcd_rate", "value": 300, "valid_from": "2026-12-01"})
        self.assertEqual(len(b.req("GET", "/api/payroll/params")[1]["rows"]), len(pb))
        self.assertEqual([r["value"] for r in b.req("GET", "/api/payroll/params")[1]["rows"] if r["code"] == "kpcd_rate"], [200])
        # cùng tháng, cùng mã nhân viên ở hai doanh nghiệp không xung đột
        eb = self.emp(b, "Người của B", salary=10_000_000)
        self.assertEqual(b.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": [{"employee_id": eb, "salary": 10_000_000}]})[0], 200)

    def test_employee_validation(self):
        c, _ = self.register()
        base = {"name": "Người hợp lệ", "tax_code": tcode(), "join_date": "2025-01-01", "contract_type": "indefinite", "insured_salary": 10_000_000}
        bad = [({"name": ""}, "không được để trống"), ({"name": "n" * 300}, "quá dài"), ({"name": None}, "không được để trống"),
               ({"tax_code": "٨٠٠٠٠٠٠٠٠١"}, "không đúng định dạng"), ({"tax_code": "123"}, "không đúng định dạng"),
               ({"tax_code": "80000000x1"}, "không đúng định dạng"),
               ({"dependents": 21}, "giới hạn"), ({"dependents": -1}, "giới hạn"), ({"dependents": 1.5}, "số nguyên"), ({"dependents": True}, "không hợp lệ"),
               ({"region": 0}, "giới hạn"), ({"region": 5}, "giới hạn"), ({"region": "1"}, "số nguyên"),
               ({"contract_type": "x"}, "Loại hợp đồng"), ({"contract_type": ["fixed"]}, "Loại hợp đồng"),
               ({"salary": -1}, "giới hạn"), ({"salary": 10**12}, "giới hạn"), ({"salary": "١٠٠٠"}, "số nguyên"), ({"insured_salary": 2.5}, "số nguyên"),
               ({"insured_salary": 0, "bhxh": True}, "lớn hơn 0"), ({"bhxh": "yes"}, "không hợp lệ"), ({"resident": 2}, "không hợp lệ"),
               ({"join_date": "2026-02-30"}, "không hợp lệ"), ({"join_date": "２０２６-０１-０１"}, "không hợp lệ"), ({"join_date": None}, "không hợp lệ"),
               ({"leave_date": "2024-12-31"}, "sau hoặc bằng"), ({"cost_account": "111"}, "622, 627, 641, 642"),
               ({"cost_account": "627"}, "tổng hợp"), ({"cost_account": "6٢١"}, "622, 627, 641, 642"), ({"object_code": "a b"}, "mã đối tượng"),
               ({"object_code": "x" * 21}, "mã đối tượng"), ({"code": "a b"}, "Mã nhân viên"), ({"partner_id": "abc"}, "số nguyên"),
               ({"partner_id": 10**20}, "giới hạn")]
        for extra, expect in bad:
            st, js, _, _ = c.req("POST", "/api/payroll/employees", {**base, **extra})
            self.assertEqual(st, 400, extra)
            self.assertIn(expect, js["error"], extra)
        self.assertEqual(c.req("GET", "/api/payroll/employees")[1], [])                    # lỗi không để lại bản ghi hay đối tượng
        self.assertEqual(c.req("GET", "/api/partners?kind=employee")[1], [])
        st, js, _, _ = c.req("POST", "/api/payroll/employees", base)
        self.assertEqual(st, 200, js)
        self.assertEqual(js["code"], "NV0001")
        self.assertEqual(c.req("POST", "/api/payroll/employees", {**base, "name": "Trùng MST"})[0], 409)
        # liên kết đối tượng sẵn có: phải là nhân viên, mỗi người chỉ một hồ sơ
        cust = self.partner(c, "customer", "Khách hàng")
        emp_p = self.partner(c, "employee", "Nhân viên có sẵn")
        link = {"join_date": "2025-01-01", "contract_type": "fixed", "insured_salary": 8_000_000}
        st, js, _, _ = c.req("POST", "/api/payroll/employees", {**link, "partner_id": cust})
        self.assertEqual((st, js["error"]), (400, "Đối tượng phải thuộc loại Nhân viên"))
        st, js, _, _ = c.req("POST", "/api/payroll/employees", {**link, "partner_id": emp_p})
        self.assertEqual(st, 200, js)
        self.assertEqual(c.req("POST", "/api/payroll/employees", {**link, "partner_id": emp_p})[0], 409)
        self.assertEqual(c.req("PUT", "/api/payroll/employees/99999", link)[0], 404)
        st, js, _, _ = c.req("PUT", f"/api/payroll/employees/{js['id']}", {"leave_date": "2026-12-31", "dependents": 2})
        self.assertEqual(st, 200, js)
        rows = c.req("GET", "/api/payroll/employees?active=1")[1]
        self.assertEqual(len(rows), 2)

    def test_month_and_query_inputs(self):
        c, _ = self.register()
        e = self.emp(c, "Tháng sai", salary=10_000_000)
        for month in ("٢٠٢٦-١١", "2026-13", "2026-1", "2026-00", "1999-12", 202611, None, "2026-11-01", "２０２６-１１"):
            st, js = self.preview(c, month, [{"employee_id": e, "salary": 10_000_000}])
            self.assertEqual(st, 400, month)
        for path in ("/api/payroll/tax/periodic?year=" + quote("٢٠٢٦") + "&month=11", "/api/payroll/tax/periodic?year=2026&month=13",
                     "/api/payroll/tax/periodic?year=2026&quarter=5", "/api/payroll/tax/periodic?year=1999&month=1",
                     "/api/payroll/tax/annual?year=20x6", "/api/payroll/sheets?year=99999999"):
            self.assertEqual(c.req("GET", path)[0], 400, path)
        for bad in (-1, 10**15, 1.5, "١٢٣", True, [1], {"a": 1}):
            st, js = self.preview(c, "2026-11", [{"employee_id": e, "salary": bad}])
            self.assertEqual(st, 400, bad)
            st, js = self.preview(c, "2026-11", [{"employee_id": e, "salary": 10_000_000, "bonus": bad}])
            self.assertEqual(st, 400, bad)
        st, js = self.preview(c, "2026-11", [{"employee_id": "١", "salary": 1}])
        self.assertEqual(st, 400)
        st, js = self.preview(c, "2026-11", ["x"])
        self.assertEqual(st, 400)
        # số rất lớn nhưng trong giới hạn vẫn tính đúng, không tràn
        ln = self.one(c, e, salary=10**11)
        self.assertEqual(ln["gross"], 10**11)
        self.assertEqual(ln["tax"], progressive_expected(10**11 - 15_500_000))


def progressive_expected(base):
    return pr.progressive_tax(base, BRACKETS)


class TestPayrollTaxReports(PayrollBase):
    def setup_posted(self):
        c, _ = self.register()
        a = self.insured_emp(c, "Nguyễn Văn An", 40_000_000, dependents=1)
        b = self.insured_emp(c, "Trần Thị Bình", 120_000_000, contract_type="fixed", cost_account="6271", object_code="PX01")
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": [
            {"employee_id": a, "salary": 40_000_000}, {"employee_id": b, "salary": 120_000_000}]})
        self.assertEqual(c.req("POST", f"/api/payroll/sheets/{js['sheet']['id']}/post")[0], 200)
        return c, a, b

    def test_monthly_and_quarterly_summary(self):
        c, a, b = self.setup_posted()
        st, js, _, _ = c.req("GET", "/api/payroll/tax/periodic?year=2026&month=11")
        self.assertEqual(st, 200, js)
        g = js["groups"][0]
        self.assertEqual((g["group"], g["people"], g["taxable_income"], g["insurance"], g["family_deduction"], g["tax_base"], g["tax"]),
                         ("progressive", 2, 160_000_000, 10_069_000, 37_200_000, 112_731_000, 20_999_300))
        self.assertEqual((js["groups"][1]["people"], js["groups"][2]["people"]), (0, 0))
        self.assertEqual((js["people"], js["tax"]), (2, 20_999_300))
        # khớp số phát sinh Có TK 3335 trên sổ cái
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(next(r for r in trial["rows"] if r["code"] == "3335")["pc"], js["tax"])
        q4 = c.req("GET", "/api/payroll/tax/periodic?year=2026&quarter=4")[1]
        self.assertEqual((q4["label"], q4["tax"], [x["month"] for x in q4["by_month"]]), ("Quý 4/2026", 20_999_300, ["2026-11"]))
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2026&month=10")[1]["tax"], 0)
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2026&quarter=3")[1]["people"], 0)

    def test_summary_ignores_unposted_and_uses_pay_month(self):
        c, a, b = self.setup_posted()
        # bảng lương tháng 12 chưa ghi sổ: chưa vào số liệu kê khai
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-12", "pay_date": "2027-01-09",
                                                           "lines": [{"employee_id": a, "salary": 40_000_000}]})
        sid = js["sheet"]["id"]
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2027&month=1")[1]["tax"], 0)
        c.req("POST", f"/api/payroll/sheets/{sid}/post")
        # tính thuế theo tháng chi trả: lương tháng 12/2026 trả ngày 09/01/2027 thuộc kỳ khai tháng 01/2027
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2027&month=1")[1]["tax"], 910_000)
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2026&month=12")[1]["tax"], 0)
        c.req("POST", f"/api/payroll/sheets/{sid}/unpost")
        self.assertEqual(c.req("GET", "/api/payroll/tax/periodic?year=2027&month=1")[1]["tax"], 0)

    def test_annual_summary_and_csv(self):
        c, a, b = self.setup_posted()
        st, js, _, _ = c.req("GET", "/api/payroll/tax/annual?year=2026")
        self.assertEqual(st, 200, js)
        p = {x["emp_name"]: x for x in js["people"]}
        an, bi = p["Nguyễn Văn An"], p["Trần Thị Bình"]
        self.assertEqual((an["month_count"], an["taxable_income"], an["insurance"], an["tax_base"], an["tax_withheld"]),
                         (1, 40_000_000, 4_200_000, 14_100_000, 910_000))
        self.assertEqual((an["tax_recalc"], an["difference"]), (705_000, 705_000 - 910_000))       # biểu năm: 14,1 triệu x 5 %
        self.assertEqual((bi["tax_base"], bi["tax_withheld"], bi["tax_recalc"]), (98_631_000, 20_089_300, 4_931_550))
        self.assertEqual(js["tax_withheld"], 20_999_300)
        st, _, r, raw = c.req("GET", "/api/payroll/tax/annual?year=2026&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("quyet-toan-tncn-2026.csv", r.getheader("Content-Disposition"))
        self.assertTrue(raw.startswith("﻿".encode("utf-8")))
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1], "Nguyễn Văn An")
        self.assertEqual(rows[1][13], "910000")
        self.assertEqual(c.req("GET", "/api/payroll/tax/annual?year=2025")[1]["people"], [])
        # xuất bảng kê tháng và bảng tổng hợp
        _, _, _, raw = c.req("GET", "/api/payroll/tax/periodic?year=2026&month=11&format=csv")
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual((len(rows), rows[0][3], rows[1][15], rows[2][15]), (3, "Họ tên", "910000", "20089300"))
        _, _, _, raw = c.req("GET", "/api/payroll/tax/periodic?year=2026&quarter=4&format=csv&kind=summary")
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual((rows[1][1], rows[1][8]), ("2", "20999300"))

    def test_csv_blocks_formula_injection(self):
        c, _ = self.register()
        e = self.emp(c, "=HYPERLINK(\"http://x\")", salary=20_000_000)
        f = self.emp(c, "-2+3", salary=20_000_000)
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": [
            {"employee_id": e, "salary": 20_000_000}, {"employee_id": f, "salary": 20_000_000}]})
        c.req("POST", f"/api/payroll/sheets/{js['sheet']['id']}/post")
        _, _, _, raw = c.req("GET", "/api/payroll/tax/periodic?year=2026&month=11&format=csv")
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        names = {r[3] for r in rows[1:]}
        self.assertEqual(names, {"'=HYPERLINK(\"http://x\")", "'-2+3"})

    def test_non_resident_and_flat_groups(self):
        c, _ = self.register()
        n = self.emp(c, "Người nước ngoài", resident=False, salary=10_000_000)
        s = self.emp(c, "Hợp đồng ngắn", contract_type="short", salary=6_000_000)
        _, js, _, _ = c.req("POST", "/api/payroll/sheets", {"month": "2026-11", "lines": [
            {"employee_id": n, "salary": 10_000_000}, {"employee_id": s, "salary": 6_000_000}]})
        c.req("POST", f"/api/payroll/sheets/{js['sheet']['id']}/post")
        g = c.req("GET", "/api/payroll/tax/periodic?year=2026&month=11")[1]["groups"]
        self.assertEqual([(x["group"], x["people"], x["tax"]) for x in g], [("progressive", 0, 0), ("flat", 1, 600_000), ("nonresident", 1, 2_000_000)])
        # TK 3335 ghi nhận đủ cả hai khoản khấu trừ
        _, trial, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(next(r for r in trial["rows"] if r["code"] == "3335")["pc"], 2_600_000)


if __name__ == "__main__":
    unittest.main()
