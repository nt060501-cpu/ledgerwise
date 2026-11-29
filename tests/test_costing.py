"""Kiểm thử mô-đun tập hợp chi phí và tính giá thành (app/modules/mod_costing.py).

Chạy:  python -B -W ignore::ResourceWarning -m unittest tests.test_costing -v   (từ thư mục gốc dự án)

Số liệu chuẩn (tháng 03/2026), toàn bộ tính tay:
  Chi phí gắn đối tượng:  TK 621: SPA 6.000.000, SPB 4.000.000; TK 622: SPA 3.000.000, SPB 1.000.000, DV1 2.000.000;
                          TK 154 trực tiếp (gia công ngoài) SPB 200.000.
  Chi phí chưa gắn đối tượng: TK 621 1.000.001; TK 6271 1.000.000; TK 6274 500.001; TK 6277 100.
  Tiêu thức: TK 621 theo chi phí 622 (3:1:2), TK 627 theo sản lượng (100:100:100).
  TK 621: SPA 500.000, SPB 166.667, DV1 333.334 (SPA nhận phần thiếu 1 đ vì tiêu thức lớn nhất).
  TK 6271: 333.333 + 333.333 + 333.333 = 999.999, dư 1 đ dồn cho DV1 (ba đối tượng bằng nhau, lấy mã nhỏ nhất).
  TK 6274: 166.667 x 3. TK 6277: 33 x 3 = 99, dư 1 đ dồn cho DV1.
  Chi phí phát sinh: SPA 10.000.033; SPB 5.866.700; DV1 2.833.369 (cộng 18.700.102).
  Dở dang cuối kỳ SPA 1.000.033, SPB 866.700, DV1 0 -> giá thành SPA 9.000.000, SPB 5.000.000, DV1 2.833.369.
"""
import json
import sqlite3
import unittest
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from app import db, ledger
from app.modules import mod_costing as mc
from tests.test_app import PW, TEMP_PW, Base, Client, _seq

M3, M4 = "2026-03", "2026-04"
IN_MAR = {"basis": {"621": "cost622", "622": "output", "623": "output", "627": "output"},
          "objects": {"SPA": {"wip_close": 1_000_033, "output": 100}, "SPB": {"wip_close": 866_700, "output": 100},
                      "DV1": {"wip_close": 0, "output": 100}}}
IN_APR = {"basis": {"627": "output"},
          "objects": {"SPA": {"wip_close": 500_000, "output": 300}, "SPB": {"wip_close": 866_700, "output": 0}}}


class TestPureFunctions(unittest.TestCase):
    def test_allocate_half_up_and_remainder_to_largest(self):
        shares, big, diff = mc.allocate(1_000_001, {"SPA": 3_000_000, "SPB": 1_000_000, "DV1": 2_000_000})
        # nửa lên: SPA 500.001, SPB 166.667, DV1 333.334, cộng 1.000.002, thừa 1 đ trừ vào SPA (tiêu thức lớn nhất)
        self.assertEqual(shares, {"SPA": 500_000, "SPB": 166_667, "DV1": 333_334})
        self.assertEqual((big, diff), ("SPA", -1))
        self.assertEqual(sum(shares.values()), 1_000_001)

    def test_allocate_equal_weights_remainder_goes_to_smallest_code(self):
        shares, big, diff = mc.allocate(1_000_000, {"SPB": 100, "SPA": 100, "DV1": 100})
        self.assertEqual(shares, {"DV1": 333_334, "SPA": 333_333, "SPB": 333_333})
        self.assertEqual((big, diff), ("DV1", 1))
        shares, big, diff = mc.allocate(100, {"SPA": 100, "DV1": 100, "SPB": 100})
        self.assertEqual(shares, {"DV1": 34, "SPA": 33, "SPB": 33})

    def test_allocate_exact_half_rounds_up(self):
        # 2,5 và 2,5: cả hai làm tròn nửa lên thành 3 (cộng 6), thừa 1 đ trừ vào A (trọng số bằng nhau, mã nhỏ hơn)
        self.assertEqual(mc.allocate(5, {"A": 1, "B": 1}), ({"A": 2, "B": 3}, "A", -1))

    def test_allocate_negative_total_keeps_sign_and_sum(self):
        shares, big, diff = mc.allocate(-90, {"SPA": 100, "DV1": 100})
        self.assertEqual(shares, {"SPA": -45, "DV1": -45})
        shares, _, _ = mc.allocate(-100, {"A": 1, "B": 1, "C": 1})
        self.assertEqual(sum(shares.values()), -100)
        self.assertTrue(all(v <= 0 for v in shares.values()))

    def test_allocate_tiny_amount_never_negative_and_exact(self):
        shares, big, diff = mc.allocate(3, {c: 1 for c in "ABCDE"})
        self.assertEqual(sum(shares.values()), 3)
        self.assertTrue(all(v >= 0 for v in shares.values()), shares)
        for total in range(0, 40):
            for n in range(1, 9):
                s, _, _ = mc.allocate(total, {f"K{i}": 1 + i for i in range(n)})
                self.assertEqual(sum(s.values()), total, (total, n))
                self.assertTrue(all(v >= 0 for v in s.values()), (total, n, s))

    def test_allocate_zero_weight_gets_nothing_and_zero_total(self):
        shares, _, _ = mc.allocate(1000, {"A": 0, "B": 5, "C": 0})
        self.assertEqual(shares, {"A": 0, "B": 1000, "C": 0})
        self.assertEqual(mc.allocate(0, {"A": 0, "B": 0})[0], {"A": 0, "B": 0})
        with self.assertRaises(ValueError):
            mc.allocate(10, {"A": 0, "B": 0})

    def test_unit_cost_rounding_remainder(self):
        self.assertEqual(mc.unit_cost(9_000_000, 100_000), (90_000, 0))
        self.assertEqual(mc.unit_cost(2_833_369, 100_000), (28_334, -31))     # 28.333,69 làm tròn 28.334; 28.334 x 100 = 2.833.400
        self.assertEqual(mc.unit_cost(1_000_000, 300_000), (3_333, 100))      # 3.333,33; 3.333 x 300 = 999.900
        self.assertEqual(mc.unit_cost(2_500_033, 300_000), (8_333, 133))
        self.assertEqual(mc.unit_cost(1000, 2_500), (400, 0))                  # sản lượng thập phân 2,5
        self.assertEqual(mc.unit_cost(10, 3_000), (3, 1))
        self.assertEqual(mc.unit_cost(5, 2_000), (3, -1))                      # 2,5 làm tròn nửa lên 3
        self.assertEqual(mc.unit_cost(100, 0), (0, 0))
        self.assertEqual(mc.unit_cost(-5, 1000), (0, 0))

    def test_need_output_accepts_only_ascii_decimals(self):
        ok = lambda v: mc.need_output(v, "x")
        self.assertEqual([ok(v) for v in (None, "", 0, 100, "100", "100.5", 100.5, "0.001", 1_000_000_000)],
                         [0, 0, 0, 100_000, 100_000, 100_500, 100_500, 1, 10**12])
        for bad in (-1, "-1", "١٢٣", "1e3", "0.0001", 0.0001, True, float("nan"), float("inf"), 1e30, 10**9 + 1, [1], {}, "1,5", " 5", "5\n"):
            with self.assertRaises(mc.ApiError, msg=repr(bad)):
                ok(bad)

    def test_norm_inputs_rejects_bad_data(self):
        codes = {"SPA", "DV1"}
        good = mc.norm_inputs({"basis": {"627": "output"}, "objects": {"SPA": {"wip_close": 5, "output": "2.5"}, "DV1": {}},
                               "manual": {"6271": {"SPA": 3}}}, codes)
        self.assertEqual(good["objects"], {"SPA": {"wip_close": 5, "output_milli": 2500}})
        self.assertEqual(good["manual"], {"6271": {"SPA": 3}})
        bad = [[], "x", {"basis": []}, {"basis": {"627": "abc"}}, {"basis": {"999": "output"}}, {"basis": {"627": 1}},
               {"objects": []}, {"objects": {"SPA": 5}}, {"objects": {"KHAC": {}}}, {"objects": {"SPA": {"wip_close": -1}}},
               {"objects": {"SPA": {"wip_close": 1.5}}}, {"objects": {"SPA": {"wip_close": "5"}}}, {"objects": {"SPA": {"wip_close": True}}},
               {"objects": {"SPA": {"wip_close": 10**13 + 1}}}, {"manual": []},
               {"manual": {"154": {"SPA": 1}}}, {"manual": {"6271": {"KHAC": 1}}}, {"manual": {"6271": {"SPA": "5"}}},
               {"manual": {"6271": []}}, {"manual": {"٦٢٧١": {"SPA": 1}}}]
        for raw in bad:
            with self.assertRaises(mc.ApiError, msg=repr(raw)):
                mc.norm_inputs(raw, codes)
        lenient = mc.norm_inputs({"objects": {"KHAC": {"wip_close": 1}}, "basis": {"x": "y"}, "manual": {"1": {}}}, codes, strict=False)
        self.assertEqual(lenient, {"basis": {}, "objects": {}, "manual": {}})


class CostBase(Base):
    # ----- dựng dữ liệu -----
    def item(self, c, name="Sản phẩm", acct="155"):
        st, js, _, _ = c.req("POST", "/api/items", {"name": name, "unit": "cái", "inv_account": acct})
        self.assertEqual(st, 200, js)
        return js["id"]

    def obj(self, c, code, kind, item_id=None, name=None):
        st, js, _, _ = c.req("POST", "/api/costing/objects", {"code": code, "name": name or f"Đối tượng {code}", "kind": kind, "item_id": item_id})
        self.assertEqual(st, 200, js)
        return js["id"]

    def gen(self, c, date, lines, post=True):
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "general", "date": date, "post": post, "lines": lines})
        self.assertEqual(st, 200, js)
        return js

    @staticmethod
    def L(dr, cr, amount, obj=None, desc="Chi phí"):
        row = {"description": desc, "debit_account": dr, "credit_account": cr, "amount": amount}
        if obj:
            row["object"] = obj
        return row

    def preview(self, c, month, inputs, code=200):
        st, js, _, _ = c.req("POST", "/api/costing/preview", {"month": month, "inputs": inputs})
        self.assertEqual(st, code, js)
        return js

    def post(self, c, month, inputs=None, code=200):
        body = {"month": month} if inputs is None else {"month": month, "inputs": inputs}
        st, js, _, _ = c.req("POST", "/api/costing/post", body)
        self.assertEqual(st, code, js)
        return js

    def tid(self, c):
        _, me, _, _ = c.req("GET", "/api/me")
        con = db.connect(self.dbpath)
        try:
            return con.execute("SELECT tenant_id FROM users WHERE id=?", (me["user"]["id"],)).fetchone()["tenant_id"]
        finally:
            con.close()

    def sql(self, q, *args):
        con = db.connect(self.dbpath)
        try:
            return [dict(r) for r in con.execute(q, args)]
        finally:
            con.close()

    def wip_by_object(self, c):
        return {r["o"]: r["n"] for r in self.sql(
            "SELECT object_code AS o, SUM(debit-credit) AS n FROM voucher_lines WHERE tenant_id=? AND substr(account_code,1,3)='154'"
            " GROUP BY object_code", self.tid(c))}

    def trial(self, c):
        _, tb, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        return {r["code"]: r for r in tb["rows"]}

    def net(self, c, code):
        """Số dư ròng (Nợ - Có) cuối kỳ của tài khoản; 0 nếu tài khoản chưa có phát sinh."""
        r = self.trial(c).get(code)
        return r["close_d"] - r["close_c"] if r else 0

    def costing_vouchers(self, c):
        return c.req("GET", "/api/vouchers?vtype=costing&limit=500")[1]

    def march(self):
        """Doanh nghiệp có 3 đối tượng và chi phí tháng 03/2026 như mô tả ở đầu tệp."""
        c, _ = self.register()
        ia, ib = self.item(c, "Sản phẩm A"), self.item(c, "Sản phẩm B")
        self.obj(c, "SPA", "product", ia)
        self.obj(c, "SPB", "product", ib)
        self.obj(c, "DV1", "service")
        L = self.L
        self.gen(c, "2026-03-05", [
            L("621", "111", 6_000_000, "SPA"), L("621", "111", 4_000_000, "SPB"), L("621", "111", 1_000_001),
            L("622", "111", 3_000_000, "SPA"), L("622", "111", 1_000_000, "SPB"), L("622", "111", 2_000_000, "DV1"),
            L("6271", "111", 1_000_000), L("6274", "111", 500_001), L("6277", "111", 100),
            L("154", "111", 200_000, "SPB", "Thuê ngoài gia công")])
        return c, ia, ib

    def march_posted(self):
        c, ia, ib = self.march()
        self.post(c, M3, IN_MAR)
        return c, ia, ib

    def rows(self, js):
        return {r["code"]: r for r in js["calc"]["rows"]}


class TestCosting(CostBase):
    # ---------- danh mục đối tượng ----------
    def test_objects_crud_and_item_link_rules(self):
        c, _ = self.register()
        ia = self.item(c, "SP A")
        i156 = self.item(c, "Hàng hóa", "156")
        oid = self.obj(c, "SPA", "product", ia)
        rows = c.req("GET", "/api/costing/objects")[1]
        self.assertEqual([(r["code"], r["kind"], r["item_id"], r["item_code"], r["active"]) for r in rows], [("SPA", "product", ia, "HH0001", True)])
        self.assertEqual(c.req("POST", "/api/costing/objects", {"code": "SPA", "name": "x", "kind": "service"})[0], 409)
        self.assertEqual(c.req("POST", "/api/costing/objects", {"code": "SPB", "name": "x", "kind": "product", "item_id": i156})[0], 400)   # kho 156
        self.assertEqual(c.req("POST", "/api/costing/objects", {"code": "DV1", "name": "x", "kind": "service", "item_id": ia})[0], 400)
        self.assertEqual(c.req("POST", "/api/costing/objects", {"code": "SPC", "name": "x", "kind": "product", "item_id": 99999})[0], 400)
        self.assertEqual(c.req("PUT", f"/api/costing/objects/{oid}", {"name": "SP A mới", "kind": "product", "item_id": ia, "active": False})[0], 200)
        self.assertEqual(c.req("GET", "/api/costing/objects")[1][0]["active"], False)
        self.assertEqual(c.req("PUT", f"/api/costing/objects/{oid}", {"name": "x", "kind": "service", "item_id": ia})[0], 400)
        # xóa được khi chưa dùng; không xóa được khi đã có chứng từ gắn mã
        self.assertEqual(c.req("DELETE", f"/api/costing/objects/{oid}")[0], 200)
        oid2 = self.obj(c, "SPX", "service")
        self.gen(c, "2026-03-05", [self.L("621", "111", 1000, "SPX")])
        st, js, _, _ = c.req("DELETE", f"/api/costing/objects/{oid2}")
        self.assertEqual(st, 409, js)
        self.assertEqual(c.req("DELETE", "/api/costing/objects/999999")[0], 404)

    def test_object_bad_data(self):
        c, _ = self.register()
        ia = self.item(c)
        ok = {"code": "OK1", "name": "Tên", "kind": "service"}
        cases = [{"code": "SP٠١"}, {"code": "A" * 21}, {"code": "SP 01"}, {"code": "SP/01"}, {"code": "SP;DROP"}, {"code": ""}, {"code": None}, {"code": 5},
                 {"name": ""}, {"name": "x" * 201}, {"name": 5}, {"kind": "khac"}, {"kind": None}, {"kind": ["product"]},
                 {"kind": "product", "item_id": -1}, {"kind": "product", "item_id": True}, {"kind": "product", "item_id": "abc"},
                 {"kind": "product", "item_id": 0}, {"kind": "product", "item_id": 10**20}, {"kind": "product", "item_id": 1.5}]
        for patch in cases:
            st, js, _, _ = c.req("POST", "/api/costing/objects", {**ok, **patch})
            self.assertEqual(st, 400, patch)
        self.assertEqual(c.req("POST", "/api/costing/objects", [1])[0], 400)
        self.assertEqual(c.req("PUT", "/api/costing/objects/1", {"name": "x", "kind": "service", "active": "co"})[0], 400)
        self.assertEqual(c.req("GET", "/api/costing/objects")[1], [])
        self.assertEqual(c.req("PUT", "/api/costing/objects/%D9%A1", {"name": "x", "kind": "service"})[0], 404)   # chữ số Unicode không khớp đường dẫn
        self.assertEqual(c.req("POST", "/api/costing/objects", {**ok, "item_id": ia})[0], 400)

    # ---------- xem trước từng bước ----------
    def test_preview_steps_match_hand_numbers(self):
        c, _, _ = self.march()
        js = self.preview(c, M3, IN_MAR)
        calc = js["calc"]
        self.assertEqual(calc["issues"], [])
        self.assertTrue(calc["ok"])
        r = self.rows(js)
        # bước 1: tập hợp trực tiếp
        self.assertEqual(r["SPA"]["direct"], {"621": 6_000_000, "622": 3_000_000, "623": 0, "627": 0})
        self.assertEqual(r["SPB"]["direct"], {"621": 4_000_000, "622": 1_000_000, "623": 0, "627": 0})
        self.assertEqual((r["SPB"]["d154"], r["SPA"]["d154"]), (200_000, 0))
        # bước 2: phân bổ
        self.assertEqual({k: v["alloc"]["621"] for k, v in r.items()}, {"SPA": 500_000, "SPB": 166_667, "DV1": 333_334})
        self.assertEqual({k: v["alloc"]["627"] for k, v in r.items()}, {"SPA": 500_033, "SPB": 500_033, "DV1": 500_035})
        pools = {p["account"]: p for p in calc["pools"]}
        self.assertEqual(sorted(pools), ["621", "6271", "6274", "6277"])
        self.assertEqual(pools["6271"]["shares"], {"DV1": 333_334, "SPA": 333_333, "SPB": 333_333})
        self.assertEqual((pools["6271"]["remainder_to"], pools["6271"]["remainder"]), ("DV1", 1))
        self.assertEqual(pools["6274"]["shares"], {"DV1": 166_667, "SPA": 166_667, "SPB": 166_667})
        self.assertEqual(pools["6277"]["shares"], {"DV1": 34, "SPA": 33, "SPB": 33})
        self.assertEqual((pools["621"]["remainder_to"], pools["621"]["remainder"]), ("SPA", -1))
        # bước 3: dở dang, giá thành, giá thành đơn vị
        self.assertEqual([(k, r[k]["incurred"], r[k]["wip_close"], r[k]["cost"], r[k]["unit_cost"], r[k]["rounding_diff"]) for k in ("SPA", "SPB", "DV1")],
                         [("SPA", 10_000_033, 1_000_033, 9_000_000, 90_000, 0),
                          ("SPB", 5_866_700, 866_700, 5_000_000, 50_000, 0),
                          ("DV1", 2_833_369, 0, 2_833_369, 28_334, -31)])
        self.assertEqual(calc["totals"]["incurred"], 18_700_102)      # bằng tổng chi phí trên sổ cái
        self.assertEqual(calc["totals"]["cost"], 16_833_369)
        # bước 4: bút toán
        self.assertEqual(len(calc["lines_kc"]), 15)
        self.assertEqual(sum(x["amount"] for x in calc["lines_kc"]), 18_500_102)
        self.assertTrue(all(x["debit_account"] == "154" for x in calc["lines_kc"]))
        nk = {x["object"]: x for x in calc["lines_nk"]}
        self.assertEqual((nk["SPA"]["debit_account"], nk["SPA"]["amount"], nk["SPA"]["quantity"]), ("155", 9_000_000, "100"))
        self.assertEqual((nk["DV1"]["debit_account"], nk["DV1"]["amount"]), ("632", 2_833_369))
        self.assertEqual(self.costing_vouchers(c), [])     # xem trước không ghi gì
        # xem trước không lưu dữ liệu nhập; GET trả về dữ liệu đã lưu (chưa có)
        _, got, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertEqual(got["inputs"]["objects"], {})
        self.assertFalse(got["calc"]["ok"])      # chưa nhập sản lượng nên chưa ghi sổ được

    def test_save_inputs_and_get(self):
        c, _, _ = self.march()
        st, js, _, _ = c.req("PUT", "/api/costing/period", {"month": M3, "inputs": IN_MAR})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["inputs"]["objects"]["SPA"], {"wip_close": 1_000_033, "output": "100"})
        self.assertEqual(js["inputs"]["basis"]["621"], "cost622")
        self.assertTrue(js["calc"]["ok"])
        self.assertEqual(c.req("GET", f"/api/costing/period?month={M3}")[1]["calc"]["totals"]["cost"], 16_833_369)
        self.post(c, M3)     # không gửi inputs: dùng dữ liệu đã lưu
        self.assertEqual(len(self.costing_vouchers(c)), 2)
        self.assertEqual(c.req("PUT", "/api/costing/period", {"month": M3, "inputs": {"objects": {"SPA": {"output": "7.5"}}}})[1]["inputs"]["objects"]["SPA"]["output"], "7.5")

    # ---------- ghi sổ ----------
    def test_post_balanced_vouchers_stock_in_and_ledger(self):
        c, ia, ib = self.march()
        js = self.post(c, M3, IN_MAR)
        self.assertEqual((js["kc_total"], js["nk_total"], js["replaced"], js["objects"]), (18_500_102, 16_833_369, 0, 3))
        vs = self.costing_vouchers(c)
        self.assertEqual(sorted(v["total"] for v in vs), [16_833_369, 18_500_102])
        for v in vs:
            self.assertTrue(v["no"].startswith("GT26-"), v["no"])
            self.assertEqual((v["status"], v["date"]), ("posted", "2026-03-31"))
            d = c.req("GET", f"/api/vouchers/{v['id']}")[1]
            td, tc = sum(e["debit"] for e in d["entries"]), sum(e["credit"] for e in d["entries"])
            self.assertEqual((td, tc), (v["total"], v["total"]))
        tb = self.trial(c)
        for acct in ("621", "622", "6271", "6274", "6277"):
            self.assertEqual((tb[acct]["close_d"], tb[acct]["close_c"]), (0, 0), acct)    # chi phí đã kết chuyển hết
        self.assertEqual(self.wip_by_object(c), {"DV1": 0, "SPA": 1_000_033, "SPB": 866_700})     # 154 theo đối tượng = dở dang cuối kỳ nhập tay
        self.assertEqual(tb["154"]["close_d"], 1_866_733)
        self.assertEqual(tb["155"]["close_d"], 14_000_000)
        self.assertEqual(tb["632"]["close_d"], 2_833_369)     # giá thành dịch vụ vào giá vốn
        # nhập kho đúng số lượng và giá trị, kho khớp sổ cái
        _, inv, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-03&to_month=2026-03")
        rows = {r["code"]: r for r in inv["rows"]}
        self.assertEqual((rows["HH0001"]["in_q"], rows["HH0001"]["in_v"], rows["HH0001"]["close_v"]), (100, 9_000_000, 9_000_000))
        self.assertEqual((rows["HH0002"]["in_q"], rows["HH0002"]["in_v"]), (100, 5_000_000))
        self.assertEqual([(g["account"], g["stock_value"], g["gl_balance"], g["diff"]) for g in inv["gl_check"]], [("155", 14_000_000, 14_000_000, 0)])
        # dòng bút toán mang mã đối tượng ở cả hai bên
        kc = next(v for v in vs if v["total"] == 18_500_102)
        lines = self.sql("SELECT account_code AS a, object_code AS o, debit, credit FROM voucher_lines WHERE voucher_id=? ORDER BY seq", kc["id"])
        self.assertEqual(len(lines), 30)
        self.assertTrue(all(r["o"] in ("SPA", "SPB", "DV1") for r in lines))
        self.assertEqual(sum(r["debit"] for r in lines if r["a"] == "154" and r["o"] == "SPA"), 10_000_033)
        # kỳ đã ghi sổ: xem lại cho thấy có chứng từ, không cảnh báo lệch
        _, view, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertTrue(view["posted"]["valid"])
        self.assertEqual(view["calc"]["warnings"], [])
        self.assertTrue(view["calc"]["ok"])
        self.assertEqual(self.rows(view)["SPA"]["cost"], 9_000_000)
        actions = {a["action"] for a in c.req("GET", "/api/audit")[1]}
        self.assertTrue({"costing.post", "costing.object_create", "voucher.create"} <= actions)

    def test_wip_carries_forward_and_april_numbers(self):
        c, _, _ = self.march_posted()
        self.gen(c, "2026-04-10", [self.L("621", "111", 2_000_000, "SPA")])
        js = self.preview(c, M4, IN_APR)
        r = self.rows(js)
        self.assertEqual((r["SPA"]["wip_open"], r["SPB"]["wip_open"], r["DV1"]["wip_open"]), (1_000_033, 866_700, 0))
        self.assertEqual((r["SPA"]["incurred"], r["SPA"]["cost"], r["SPA"]["unit_cost"], r["SPA"]["rounding_diff"]), (2_000_000, 2_500_033, 8_333, 133))
        self.assertEqual((r["SPB"]["cost"], r["SPB"]["wip_close"]), (0, 866_700))
        self.assertEqual((js["calc"]["issues"], js["calc"]["warnings"], js["month"]), ([], [], M4))
        self.post(c, M4, IN_APR)
        self.assertEqual(self.wip_by_object(c)["SPA"], 500_000)     # 1.000.033 + 2.000.000 - 2.500.033 = dở dang cuối kỳ nhập tay
        self.assertEqual(self.trial(c)["154"]["close_d"], 500_000 + 866_700)
        _, inv, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-04&to_month=2026-04")
        a = next(x for x in inv["rows"] if x["code"] == "HH0001")
        self.assertEqual((a["open_q"], a["open_v"], a["in_q"], a["in_v"], a["close_q"], a["close_v"]), (100, 9_000_000, 300, 2_500_033, 400, 11_500_033))
        # quên nhập dở dang cuối kỳ của SPB (866.700) thì giá thành SPB > 0 mà sản lượng 0: bị chặn
        js = self.preview(c, M4, {"objects": {"SPA": {"wip_close": 500_000, "output": 300}}})
        self.assertTrue(any("SPB" in i and "sản lượng" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        self.post(c, M4, {"objects": {"SPA": {"wip_close": 500_000, "output": 300}}}, code=400)

    def test_repost_replaces_old_vouchers_without_duplicates(self):
        c, _, _ = self.march_posted()
        old = {v["id"] for v in self.costing_vouchers(c)}
        before = self.trial(c)
        js = self.post(c, M3, IN_MAR)
        self.assertEqual(js["replaced"], 2)
        new = {v["id"] for v in self.costing_vouchers(c)}
        self.assertEqual(len(new), 2)
        self.assertTrue(old.isdisjoint(new))
        for vid in old:
            self.assertEqual(c.req("GET", f"/api/vouchers/{vid}")[0], 404)
        after = self.trial(c)
        for acct in ("154", "155", "621", "622", "6271", "632"):
            self.assertEqual((after[acct]["close_d"], after[acct]["close_c"]), (before[acct]["close_d"], before[acct]["close_c"]), acct)
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM cost_results WHERE tenant_id=? AND month=?", self.tid(c), M3)[0]["n"], 3)
        # tính lại với dở dang khác: kết quả đổi theo, vẫn chỉ có đúng một cặp chứng từ
        inputs = json.loads(json.dumps(IN_MAR))
        inputs["objects"]["SPA"]["wip_close"] = 0
        self.post(c, M3, inputs)
        self.assertEqual(len(self.costing_vouchers(c)), 2)
        self.assertEqual(self.wip_by_object(c)["SPA"], 0)
        self.assertEqual(self.trial(c)["155"]["close_d"], 5_000_000 + 10_000_033)

    def test_failed_repost_rolls_back_and_keeps_old_vouchers(self):
        c, _, _ = self.march_posted()
        old = sorted(v["id"] for v in self.costing_vouchers(c))
        bad = json.loads(json.dumps(IN_MAR))
        bad["objects"]["SPA"]["output"] = 0          # giá thành 9.000.000 nhưng sản lượng 0 -> bị chặn sau khi đã xóa chứng từ cũ trong giao dịch
        self.post(c, M3, bad, code=400)
        self.assertEqual(sorted(v["id"] for v in self.costing_vouchers(c)), old)
        for vid in old:
            self.assertEqual(c.req("GET", f"/api/vouchers/{vid}")[0], 200)
        self.assertEqual(self.trial(c)["154"]["close_d"], 1_866_733)
        _, view, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertTrue(view["posted"]["valid"])
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM cost_results WHERE tenant_id=? AND month=?", self.tid(c), M3)[0]["n"], 3)

    def test_parallel_posts_are_atomic(self):
        c, _, _ = self.march()

        def run(_):
            cl = Client(self.port)
            cl.cookie = c.cookie
            return cl.req("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR})[0]

        with ThreadPoolExecutor(4) as ex:
            codes = list(ex.map(run, range(4)))
        self.assertEqual(codes, [200] * 4)
        self.assertEqual(len(self.costing_vouchers(c)), 2)
        self.assertEqual(self.trial(c)["154"]["close_d"], 1_866_733)
        self.assertEqual(self.trial(c)["155"]["close_d"], 14_000_000)

    def test_locked_period_is_rejected_and_other_months_still_work(self):
        c, _, _ = self.march_posted()
        ids = sorted(v["id"] for v in self.costing_vouchers(c))
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-03-31"}})[0], 200)
        st, js, _, _ = c.req("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR})
        self.assertEqual(st, 409, js)
        self.assertIn("khóa sổ", js["error"])
        self.assertEqual(c.req("POST", "/api/costing/unpost", {"month": M3})[0], 409)
        self.assertEqual(c.req("PUT", "/api/costing/period", {"month": M3, "inputs": IN_MAR})[0], 409)
        self.assertEqual(sorted(v["id"] for v in self.costing_vouchers(c)), ids)     # không mất chứng từ
        self.assertTrue(c.req("POST", "/api/costing/preview", {"month": M3, "inputs": IN_MAR})[1]["calc"]["locked"])
        self.assertTrue(c.req("GET", f"/api/costing/period?month={M3}")[1]["calc"]["locked"])
        # tháng sau khóa sổ vẫn tính được
        self.gen(c, "2026-04-10", [self.L("621", "111", 2_000_000, "SPA")])
        self.post(c, M4, IN_APR)
        self.assertEqual(len(self.costing_vouchers(c)), 4)     # hai chứng từ tháng 03 giữ nguyên, thêm hai chứng từ tháng 04
        self.assertEqual(self.wip_by_object(c)["SPA"], 500_000)

    def test_lock_date_inside_month_allows_until_month_end_is_locked(self):
        c, _, _ = self.march()
        for lock, code in (("2026-03-15", 200), ("2026-03-30", 200), ("2026-03-31", 409)):
            self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": lock}})[0], 200)
            st, js, _, _ = c.req("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR})
            self.assertEqual(st, code, (lock, js))
        self.assertEqual(len(self.costing_vouchers(c)), 2)

    def test_unpost_removes_vouchers_keeps_inputs(self):
        c, _, _ = self.march_posted()
        self.assertEqual(c.req("POST", "/api/costing/unpost", {"month": M3})[1]["deleted"], 2)
        self.assertEqual(self.costing_vouchers(c), [])
        tb = self.trial(c)
        self.assertEqual((tb["621"]["close_d"], tb["6271"]["close_d"]), (11_000_001, 1_000_000))     # chi phí trở lại các tài khoản gốc
        self.assertEqual((tb["154"]["close_d"], self.net(c, "155")), (200_000, 0))
        _, view, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertIsNone(view["posted"])
        self.assertEqual(view["inputs"]["objects"]["SPA"]["output"], "100")
        self.assertEqual(c.req("POST", "/api/costing/unpost", {"month": M3})[0], 404)
        self.assertEqual(c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}")[1]["rows"], [])
        self.post(c, M3)     # ghi sổ lại từ dữ liệu đã lưu
        self.assertEqual(len(self.costing_vouchers(c)), 2)

    # ---------- tiêu thức phân bổ ----------
    def small(self):
        c, _ = self.register()
        ia = self.item(c, "SP A")
        self.obj(c, "SPA", "product", ia)
        self.obj(c, "DV1", "service")
        return c

    def test_basis_cost621_and_manual_allocation(self):
        c = self.small()
        self.gen(c, "2026-03-05", [self.L("621", "111", 5_000, "SPA"), self.L("621", "111", 3_000, "DV1"), self.L("6271", "111", 1_000)])
        out = {"SPA": {"output": 10}, "DV1": {"output": 10}}
        r = self.rows(self.preview(c, M3, {"basis": {"627": "cost621"}, "objects": out}))
        self.assertEqual((r["SPA"]["alloc"]["627"], r["DV1"]["alloc"]["627"]), (625, 375))        # 1.000 x 5/8 và 3/8
        r = self.rows(self.preview(c, M3, {"basis": {"627": "output"}, "objects": out}))
        self.assertEqual((r["SPA"]["alloc"]["627"], r["DV1"]["alloc"]["627"]), (500, 500))
        js = self.preview(c, M3, {"basis": {"627": "manual"}, "objects": out, "manual": {"6271": {"SPA": 600, "DV1": 400}}})
        r = self.rows(js)
        self.assertEqual(js["calc"]["issues"], [])
        self.assertEqual((r["SPA"]["alloc"]["627"], r["DV1"]["alloc"]["627"]), (600, 400))
        # tổng nhập tay khác chi phí cần phân bổ: bị chặn
        js = self.preview(c, M3, {"basis": {"627": "manual"}, "objects": out, "manual": {"6271": {"SPA": 600, "DV1": 300}}})
        self.assertTrue(any("tổng số nhập tay 900" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        self.post(c, M3, {"basis": {"627": "manual"}, "objects": out, "manual": {"6271": {"SPA": 600, "DV1": 300}}}, code=400)
        # không nhập số nhập tay cũng bị chặn
        js = self.preview(c, M3, {"basis": {"627": "manual"}, "objects": out})
        self.assertFalse(js["calc"]["ok"])
        # chọn tiêu thức mà cơ sở bằng 0 (chưa nhập sản lượng): bị chặn, nêu rõ
        js = self.preview(c, M3, {"basis": {"627": "output"}})
        self.assertTrue(any("cơ sở phân bổ" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        self.assertEqual(self.costing_vouchers(c), [])
        self.post(c, M3, {"basis": {"627": "cost621"}, "objects": {"SPA": {"output": 10, "wip_close": 0}, "DV1": {"output": 10}}})
        self.assertEqual(self.trial(c)["6271"]["close_d"], 0)
        self.assertEqual(self.wip_by_object(c)["SPA"], 0)

    def test_negative_pool_reverses_line_direction(self):
        c = self.small()
        self.gen(c, "2026-03-05", [self.L("622", "111", 1_000, "SPA"), self.L("622", "111", 1_000, "DV1"), self.L("111", "6278", 90, None, "Giảm chi phí")])
        inputs = {"basis": {"627": "output"}, "objects": {"SPA": {"output": 10}, "DV1": {"output": 10}}}
        r = self.rows(self.preview(c, M3, inputs))
        self.assertEqual((r["SPA"]["alloc"]["627"], r["DV1"]["alloc"]["627"], r["SPA"]["cost"]), (-45, -45, 955))
        self.post(c, M3, inputs)
        kc = next(v for v in self.costing_vouchers(c) if v["total"] == 2_090)
        lines = self.sql("SELECT account_code AS a, debit, credit, object_code AS o FROM voucher_lines WHERE voucher_id=? AND account_code='6278' ORDER BY object_code", kc["id"])
        self.assertEqual([(x["a"], x["debit"], x["credit"], x["o"]) for x in lines], [("6278", 45, 0, "DV1"), ("6278", 45, 0, "SPA")])
        tb = self.trial(c)
        self.assertEqual((tb["6278"]["close_d"], tb["6278"]["close_c"], tb["154"]["close_d"], tb["155"]["close_d"]), (0, 0, 0, 955))

    def test_group_623_and_621_basis_chain(self):
        c = self.small()
        # TK 621 chưa gắn đối tượng phân bổ theo sản lượng; TK 627 theo chi phí 621 đã phân bổ (dùng số đã xác định đến lúc đó)
        self.gen(c, "2026-03-05", [self.L("621", "111", 900), self.L("6231", "111", 300, "SPA"), self.L("6277", "111", 600)])
        inputs = {"basis": {"621": "output", "627": "cost621"}, "objects": {"SPA": {"output": 10}, "DV1": {"output": 20}}}
        r = self.rows(self.preview(c, M3, inputs))
        self.assertEqual((r["SPA"]["alloc"]["621"], r["DV1"]["alloc"]["621"]), (300, 600))
        self.assertEqual((r["SPA"]["alloc"]["627"], r["DV1"]["alloc"]["627"]), (200, 400))     # 600 theo 300:600
        self.assertEqual((r["SPA"]["amount"]["623"], r["SPA"]["incurred"]), (300, 800))

    # ---------- dữ liệu sai, chặn ghi sổ ----------
    def test_unregistered_object_code_blocks_posting(self):
        c = self.small()
        self.gen(c, "2026-03-05", [self.L("621", "111", 1_000, "KHONGCO"), self.L("621", "111", 500, "SPA")])
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 5}}})
        self.assertTrue(any("KHONGCO" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        self.assertFalse(js["calc"]["ok"])
        self.post(c, M3, {"objects": {"SPA": {"output": 5}}}, code=400)
        self.assertEqual(self.costing_vouchers(c), [])
        self.assertEqual(self.trial(c)["621"]["close_d"], 1_500)

    def test_product_without_item_and_inactive_item_blocked(self):
        c, _ = self.register()
        self.obj(c, "SPA", "product")
        self.gen(c, "2026-03-05", [self.L("621", "111", 1_000, "SPA")])
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 5}}})
        self.assertTrue(any("SPA" in i and "TK 155" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        self.post(c, M3, {"objects": {"SPA": {"output": 5}}}, code=400)
        # dở dang cuối kỳ lớn hơn chi phí: giá thành âm
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 5, "wip_close": 5_000}}})
        self.assertTrue(any("giá thành âm" in i for i in js["calc"]["issues"]), js["calc"]["issues"])
        # giữ toàn bộ vào dở dang: không có giá thành, không có dòng nhập kho, ghi sổ chỉ có chứng từ kết chuyển
        js = self.post(c, M3, {"objects": {"SPA": {"wip_close": 1_000}}})
        self.assertEqual((js["kc_total"], js["nk_total"], js["nk_voucher_id"]), (1_000, 0, None))
        self.assertEqual(self.wip_by_object(c)["SPA"], 1_000)
        self.assertEqual(len(self.costing_vouchers(c)), 1)

    def test_draft_vouchers_and_direct_154_warnings(self):
        c = self.small()
        self.gen(c, "2026-03-05", [self.L("621", "111", 1_000, "SPA")])
        self.gen(c, "2026-03-06", [self.L("621", "111", 7_000, "SPA")], post=False)
        self.gen(c, "2026-03-07", [self.L("154", "111", 40)])
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 5}}})
        warn = " ".join(js["calc"]["warnings"])
        self.assertIn("1 chứng từ chưa ghi sổ", warn)
        self.assertIn("chưa gắn mã đối tượng", warn)
        self.assertEqual(self.rows(js)["SPA"]["incurred"], 1_000)      # nháp và 154 không gắn đối tượng không tính

    def test_opening_balance_without_object_is_reported(self):
        c = self.small()
        self.assertEqual(c.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2026-01-01", "post": True, "lines": [
            {"account": "154", "debit": 500_000}, {"account": "4118", "credit": 500_000}]})[0], 200)
        self.gen(c, "2026-03-05", [self.L("621", "111", 1_000, "SPA")])
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 5}}})
        self.assertEqual(self.rows(js)["SPA"]["wip_open"], 0)
        self.assertTrue(any("500.000" in w and "chưa gắn đối tượng" in w for w in js["calc"]["warnings"]), js["calc"]["warnings"])

    def test_later_period_posted_warns_and_stale_detected(self):
        c, _, _ = self.march_posted()
        self.gen(c, "2026-04-10", [self.L("621", "111", 2_000_000, "SPA")])
        self.post(c, M4, IN_APR)
        warn = " ".join(self.preview(c, M3, IN_MAR)["calc"]["warnings"])
        self.assertIn("Các tháng sau đã ghi sổ", warn)
        # sửa chứng từ nguồn của tháng 03 sau khi ghi sổ: xem lại báo lệch
        self.gen(c, "2026-03-20", [self.L("622", "111", 1_000, "SPA")])
        _, view, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertTrue(any("khác kết quả đã ghi sổ" in w for w in view["calc"]["warnings"]), view["calc"]["warnings"])
        # xóa chứng từ giá thành ngoài mô-đun: kỳ không còn tính là đã ghi sổ, báo cáo bỏ tháng đó
        vid = next(v["id"] for v in self.costing_vouchers(c) if v["date"] == "2026-03-31" and v["total"] == 18_500_102)
        self.assertEqual(c.req("DELETE", f"/api/vouchers/{vid}")[0], 200)
        _, view, _, _ = c.req("GET", f"/api/costing/period?month={M3}")
        self.assertFalse(view["posted"]["valid"])
        sheet = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}")[1]
        self.assertEqual((sheet["rows"], len(sheet["problems"]) >= 1), ([], True))

    # ---------- chuỗi đến báo cáo kết quả kinh doanh ----------
    def test_full_chain_to_income_statement(self):
        c, ia, _ = self.march()
        L = self.L
        self.assertEqual(c.req("POST", "/api/vouchers", {"vtype": "opening", "date": "2026-01-01", "post": True, "lines": [
            {"account": "111", "debit": 100_000_000}, {"account": "4118", "credit": 100_000_000}]})[0], 200)
        # bán 40 sản phẩm A giá 100.000 đ, thu tiền mặt; bán dịch vụ DV1 3.500.000 đ
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "sale", "date": "2026-03-20", "settlement": "cash", "post": True, "items": [
            {"description": "Bán SP A", "credit_account": "511", "amount": 4_000_000, "item_id": ia, "quantity": 40},
            {"description": "Dịch vụ DV1", "credit_account": "511", "amount": 3_500_000}]})
        self.assertEqual(st, 200, js)
        q = "from=2026-01-01&to=2026-03-31"
        # trước khi tính giá thành: chi phí sản xuất nằm ngoài báo cáo (bị báo), kết chuyển bỏ qua chúng
        _, b02, _, _ = c.req("GET", f"/api/statements/b02?{q}")
        self.assertIn("6271", [u["code"] for u in b02["unmapped"]])
        _, pv, _, _ = c.req("GET", f"/api/closing/preview?{q}")
        self.assertTrue(pv["skipped"])
        self.post(c, M3, IN_MAR)
        # tính giá vốn bình quân tháng: A nhập 100 sản phẩm 9.000.000 đ, xuất 40 -> 3.600.000 đ
        st, js, _, _ = c.req("POST", "/api/inventory/costing", {"from_month": M3, "to_month": M3})
        self.assertEqual((st, js["months"][0]["total"]), (200, 3_600_000))
        _, pv, _, _ = c.req("GET", f"/api/closing/preview?{q}")
        self.assertEqual(pv["skipped"], [])        # TK 621, 622, 623, 627 đã về 0
        self.assertEqual(c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-03-31"})[0], 200)
        tb = self.trial(c)
        for acct in ("621", "622", "6271", "6274", "6277", "632", "511", "911"):
            self.assertEqual((tb[acct]["close_d"], tb[acct]["close_c"]), (0, 0), acct)
        self.assertEqual(tb["4212"]["close_c"], 1_066_631)
        _, b02, _, _ = c.req("GET", f"/api/statements/b02?{q}")
        got = {r["code"]: r["cur"] for r in b02["rows"]}
        self.assertEqual((got["01"], got["10"]), (7_500_000, 7_500_000))
        self.assertEqual(got["11"], 6_433_369)         # 2.833.369 (dịch vụ DV1 qua TK 154) + 3.600.000 (sản phẩm A qua TK 155)
        self.assertEqual((got["20"], got["60"]), (1_066_631, 1_066_631))
        self.assertEqual(b02["unmapped"], [])
        _, b01, _, _ = c.req("GET", "/api/statements/b01?as_of=2026-03-31")
        row = {r["code"]: r for r in b01["rows"] if r["code"]}
        self.assertEqual(row["141"]["cur"], 12_266_733)     # TK 154: 1.866.733 + TK 155: 5.400.000 + 5.000.000
        self.assertTrue(b01["checks"][0]["ok"], b01["checks"])
        self.assertEqual(b01["unmapped"], [])
        _, inv, _, _ = c.req("GET", "/api/inventory/summary?from_month=2026-03&to_month=2026-03")
        self.assertEqual([(g["account"], g["diff"]) for g in inv["gl_check"]], [("155", 0)])
        self.assertEqual(inv["pending"], [])

    # ---------- báo cáo ----------
    def test_sheet_card_and_csv(self):
        c, _, _ = self.march_posted()
        self.gen(c, "2026-04-10", [self.L("621", "111", 2_000_000, "SPA")])
        self.post(c, M4, IN_APR)
        _, sh, _, _ = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}")
        self.assertEqual([(r["code"], r["cost"], r["unit_cost"], r["rounding_diff"], r["output"]) for r in sh["rows"]],
                         [("DV1", 2_833_369, 28_334, -31, "100"), ("SPA", 9_000_000, 90_000, 0, "100"), ("SPB", 5_000_000, 50_000, 0, "100")])
        t = sh["totals"]
        self.assertEqual((t["wip_open"], t["incurred"], t["wip_close"], t["cost"]), (0, 18_700_102, 1_866_733, 16_833_369))
        self.assertEqual((t["c621"], t["c622"], t["c623"], t["c627"], t["c154"]), (11_000_001, 6_000_000, 0, 1_500_101, 200_000))
        self.assertEqual(sh["months"], [M3])
        _, sh2, _, _ = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M4}")
        self.assertEqual(sh2["months"], [M3, M4])
        self.assertEqual([(r["month"], r["code"]) for r in sh2["rows"]], [(M3, "DV1"), (M3, "SPA"), (M3, "SPB"), (M4, "SPA"), (M4, "SPB")])
        self.assertEqual(sh2["totals"]["cost"], 16_833_369 + 2_500_033)
        one = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M4}&object=SPA")[1]
        self.assertEqual([r["code"] for r in one["rows"]], ["SPA", "SPA"])
        _, card, _, _ = c.req("GET", f"/api/costing/card?object=SPA&from_month={M3}&to_month={M4}")
        self.assertEqual(card["object"]["kind"], "product")
        self.assertEqual([(r["month"], r["wip_open"], r["c621"], r["c622"], r["c627"], r["wip_close"], r["cost"], r["output"], r["unit_cost"], r["rounding_diff"])
                          for r in card["rows"]],
                         [(M3, 0, 6_500_000, 3_000_000, 500_033, 1_000_033, 9_000_000, "100", 90_000, 0),
                          (M4, 1_000_033, 2_000_000, 0, 0, 500_000, 2_500_033, "300", 8_333, 133)])
        self.assertEqual(card["totals"]["cost"], 11_500_033)
        # CSV
        st, _, r, raw = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", r.getheader("Content-Type"))
        self.assertIn("bang-tinh-gia-thanh-2026-03-2026-03.csv", r.getheader("Content-Disposition"))
        text = raw.decode("utf-8-sig")
        self.assertIn("Giá thành đơn vị", text)
        self.assertIn("SPA,Đối tượng SPA,Sản phẩm nhập kho,0,6500000,3000000,0,500033,0,10000033,1000033,9000000,100,90000,0", text)
        st, _, r, raw = c.req("GET", f"/api/costing/card?object=SPA&from_month={M3}&to_month={M4}&format=csv")
        self.assertEqual(st, 200)
        self.assertIn("the-gia-thanh-SPA-2026-03-2026-04.csv", r.getheader("Content-Disposition"))
        # tên đối tượng bắt đầu bằng dấu công thức được chống chèn khi xuất CSV
        spa = next(o for o in c.req("GET", "/api/costing/objects")[1] if o["code"] == "SPA")
        self.assertEqual(c.req("PUT", f"/api/costing/objects/{spa['id']}", {"name": "=HYPERLINK(1)", "kind": "product", "item_id": spa["item_id"]})[0], 200)
        text = c.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}&format=csv")[3].decode("utf-8-sig")
        self.assertIn("'=HYPERLINK(1)", text)
        # sai tham số
        for path in (f"/api/costing/sheet?from_month={M4}&to_month={M3}", "/api/costing/sheet?from_month=0001-01&to_month=9999-12",
                     "/api/costing/sheet?from_month=2026-13", "/api/costing/sheet?object=SP%27%20OR%20%271%27=%271",
                     "/api/costing/card?object=&from_month=2026-01", "/api/costing/card", "/api/costing/card?object=SP%D9%A0%D9%A1"):
            self.assertEqual(c.req("GET", path)[0], 400, path)
        self.assertEqual(c.req("GET", "/api/costing/card?object=KHONGCO")[0], 404)

    # ---------- cô lập doanh nghiệp ----------
    def test_tenant_isolation(self):
        a, ia, _ = self.march_posted()
        b, _ = self.register("Công ty khác")
        self.assertEqual(b.req("GET", "/api/costing/objects")[1], [])
        oid_a = next(o["id"] for o in a.req("GET", "/api/costing/objects")[1] if o["code"] == "SPA")
        self.assertEqual(b.req("PUT", f"/api/costing/objects/{oid_a}", {"name": "chiếm", "kind": "service"})[0], 404)
        self.assertEqual(b.req("DELETE", f"/api/costing/objects/{oid_a}")[0], 404)
        self.assertEqual(b.req("POST", "/api/costing/objects", {"code": "X1", "name": "x", "kind": "product", "item_id": ia})[0], 400)   # mặt hàng của doanh nghiệp khác
        self.obj(b, "SPA", "service")        # cùng mã, doanh nghiệp khác: được phép
        self.assertEqual({o["code"]: o["kind"] for o in a.req("GET", "/api/costing/objects")[1]}, {"DV1": "service", "SPA": "product", "SPB": "product"})
        js = b.req("GET", f"/api/costing/period?month={M3}")[1]
        self.assertEqual(js["calc"]["totals"]["incurred"], 0)
        self.assertEqual(js["calc"]["rows"][0]["wip_open"], 0)
        self.assertIsNone(js["posted"])
        self.assertEqual(b.req("GET", f"/api/costing/sheet?from_month={M3}&to_month={M3}")[1]["rows"], [])
        self.assertEqual(b.req("GET", f"/api/costing/card?object=SPB&from_month={M3}&to_month={M3}")[0], 404)
        # mã đối tượng chỉ A có: B gửi vào dữ liệu nhập bị từ chối; B không có gì để ghi sổ
        self.assertEqual(b.req("POST", "/api/costing/preview", {"month": M3, "inputs": {"objects": {"SPB": {"output": 1}}}})[0], 400)
        self.assertEqual(b.req("POST", "/api/costing/post", {"month": M3, "inputs": {}})[0], 400)
        self.assertEqual(b.req("POST", "/api/costing/unpost", {"month": M3})[0], 404)
        self.assertEqual(b.req("GET", "/api/vouchers?vtype=costing")[1], [])
        self.assertEqual(len(self.costing_vouchers(a)), 2)      # dữ liệu của A nguyên vẹn
        _, audit_b, _, _ = b.req("GET", "/api/audit")
        self.assertNotIn("costing.post", {x["action"] for x in audit_b})

    # ---------- phân quyền ----------
    def _staff(self, owner, role):
        n = next(_seq)
        name = f"{role}{n}"
        st, js, _, _ = owner.req("POST", "/api/users", {"username": name, "full_name": role, "role": role, "password": TEMP_PW})
        self.assertEqual(st, 200, js)
        cl = Client(self.port)
        self.assertEqual(cl.req("POST", "/api/login", {"username": name, "password": TEMP_PW})[0], 200)
        self.assertEqual(cl.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})[0], 200)
        return cl

    def test_roles_and_authentication(self):
        owner, _, _ = self.march_posted()
        viewer, acc = self._staff(owner, "viewer"), self._staff(owner, "accountant")
        reads = ["/api/costing/objects", f"/api/costing/period?month={M3}", f"/api/costing/sheet?from_month={M3}&to_month={M3}",
                 f"/api/costing/card?object=SPA&from_month={M3}&to_month={M3}", f"/api/costing/sheet?from_month={M3}&to_month={M3}&format=csv"]
        for path in reads:
            self.assertEqual(viewer.req("GET", path)[0], 200, path)
            self.assertEqual(acc.req("GET", path)[0], 200, path)
            self.assertEqual(Client(self.port).req("GET", path)[0], 401, path)
        oid = owner.req("GET", "/api/costing/objects")[1][0]["id"]
        writes = [("POST", "/api/costing/objects", {"code": "N1", "name": "x", "kind": "service"}),
                  ("PUT", f"/api/costing/objects/{oid}", {"name": "x", "kind": "service"}),
                  ("DELETE", f"/api/costing/objects/{oid}", None),
                  ("POST", "/api/costing/preview", {"month": M3, "inputs": IN_MAR}),
                  ("PUT", "/api/costing/period", {"month": M3, "inputs": IN_MAR}),
                  ("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR}),
                  ("POST", "/api/costing/unpost", {"month": M3})]
        ids = sorted(v["id"] for v in self.costing_vouchers(owner))
        for method, path, body in writes:
            self.assertEqual(viewer.req(method, path, body)[0], 403, (method, path))
            self.assertEqual(Client(self.port).req(method, path, body)[0], 401, (method, path))
        self.assertEqual(sorted(v["id"] for v in self.costing_vouchers(owner)), ids)       # các lần bị từ chối không đổi gì
        self.assertEqual(len(owner.req("GET", "/api/costing/objects")[1]), 3)
        self.assertEqual(acc.req("POST", "/api/costing/objects", {"code": "N1", "name": "x", "kind": "service"})[0], 200)
        self.assertEqual(acc.req("POST", "/api/costing/preview", {"month": M3, "inputs": IN_MAR})[0], 200)
        self.assertEqual(acc.req("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR})[0], 200)
        # CSRF: ghi mà thiếu tiêu đề bị từ chối
        self.assertEqual(acc.req("POST", "/api/costing/post", {"month": M3, "inputs": IN_MAR}, csrf=False)[0], 403)

    # ---------- dữ liệu xấu ----------
    def test_bad_months(self):
        c, _, _ = self.march()
        months = ["2026-13", "2026-3", "2026-00", "٢٠٢٦-٠٣", "2026-03\n", " 2026-03", "1999-12", "2101-01", 202603, None, ["2026-03"], {"a": 1}, "", "2026-03-01"]
        for mo in months:
            for path in ("/api/costing/preview", "/api/costing/post", "/api/costing/unpost"):
                self.assertEqual(c.req("POST", path, {"month": mo, "inputs": {}})[0], 400, (path, mo))
            self.assertEqual(c.req("PUT", "/api/costing/period", {"month": mo, "inputs": {}})[0], 400, mo)
        for q in ("month=2026-13", "month=" + urllib.parse.quote("٢٠٢٦-٠٣"), "month=2026-03%0A", "month=2026-3"):
            self.assertEqual(c.req("GET", "/api/costing/period?" + q)[0], 400, q)
        self.assertEqual(c.req("POST", "/api/costing/preview", [1, 2])[0], 400)
        self.assertEqual(c.req("POST", "/api/costing/post", "abc")[0], 400)
        self.assertEqual(self.costing_vouchers(c), [])

    def test_bad_inputs_rejected_everywhere(self):
        c, _, _ = self.march()
        bad = [{"objects": {"SPA": {"wip_close": -1}}}, {"objects": {"SPA": {"wip_close": 10**14}}}, {"objects": {"SPA": {"wip_close": 1.5}}},
               {"objects": {"SPA": {"wip_close": "١٠٠"}}}, {"objects": {"SPA": {"wip_close": "100"}}}, {"objects": {"SPA": {"wip_close": True}}},
               {"objects": {"SPA": {"output": -1}}}, {"objects": {"SPA": {"output": "-1"}}}, {"objects": {"SPA": {"output": "١٢٣"}}},
               {"objects": {"SPA": {"output": 1e30}}}, {"objects": {"SPA": {"output": float("nan")}}}, {"objects": {"SPA": {"output": "0.0001"}}},
               {"objects": {"SPA": {"output": "1e3"}}}, {"objects": {"SPA": {"output": [1]}}}, {"objects": {"SPA": {"output": True}}},
               {"objects": {"KHONGCO": {"wip_close": 1}}}, {"objects": {"SP٠١": {}}}, {"objects": [1]}, {"objects": {"SPA": 5}},
               {"basis": {"627": "xyz"}}, {"basis": {"999": "output"}}, {"basis": {"627": 5}}, {"basis": []},
               {"manual": {"6271": {"SPA": "100"}}}, {"manual": {"154": {"SPA": 1}}}, {"manual": {"٦٢٧١": {"SPA": 1}}},
               {"manual": {"6271": {"KHONGCO": 1}}}, {"manual": {"6271": {"SPA": 10**14}}}, [], "x", 5]
        for inputs in bad:
            for method, path in (("POST", "/api/costing/preview"), ("POST", "/api/costing/post"), ("PUT", "/api/costing/period")):
                st, js, _, _ = c.req(method, path, {"month": M3, "inputs": inputs})
                self.assertEqual(st, 400, (path, inputs))
        self.assertEqual(self.costing_vouchers(c), [])
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM cost_periods WHERE tenant_id=?", self.tid(c))[0]["n"], 0)     # không lưu gì khi dữ liệu xấu
        self.assertEqual(c.req("GET", f"/api/costing/period?month={M3}")[1]["inputs"]["objects"], {})
        # số rất lớn nhưng hợp lệ về dạng: giá thành âm hoặc sản lượng quá lớn bị chặn bằng thông báo, không lỗi hệ thống
        js = self.preview(c, M3, {"objects": {"SPA": {"wip_close": 10**13, "output": 1}}})
        self.assertFalse(js["calc"]["ok"])
        js = self.preview(c, M3, {"objects": {"SPA": {"output": 1_000_000_000}}})
        self.assertIn("calc", js)

    def test_quota_on_objects(self):
        c, _ = self.register()
        tid = self.tid(c)
        con = db.connect(self.dbpath)
        try:
            con.executemany("INSERT INTO cost_objects(tenant_id,code,name,kind) VALUES(?,?,?,'service')", [(tid, f"Q{i}", "x") for i in range(2000)])
        finally:
            con.close()
        st, js, _, _ = c.req("POST", "/api/costing/objects", {"code": "QX", "name": "x", "kind": "service"})
        self.assertEqual(st, 409, js)
        self.assertIn("giới hạn", js["error"])
        self.assertEqual(c.req("POST", "/api/costing/preview", {"month": M3, "inputs": {}})[0], 200)   # danh sách lớn vẫn xem trước được

    def test_vtype_registered_and_voucher_numbers(self):
        self.assertEqual(ledger.VTYPES["costing"][0], "GT")
        c, _, _ = self.march_posted()
        nos = sorted(v["no"] for v in self.costing_vouchers(c))
        self.assertEqual(nos, ["GT26-00001", "GT26-00002"])


if __name__ == "__main__":
    unittest.main()
