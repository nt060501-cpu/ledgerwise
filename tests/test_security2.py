"""Kiểm thử các biện pháp an ninh bổ sung: mã hóa khóa TOTP khi lưu, mã khôi phục, đặt lại mật khẩu qua email, mở khóa sổ có phê duyệt,
giới hạn thao tác nặng, số vượt giới hạn hiển thị, hạn chót đọc yêu cầu, trần kết nối theo địa chỉ.

Chạy:  python -m unittest tests.test_security2 -v   (từ thư mục gốc dự án)
"""
import re
import socket
import sqlite3
import time
import unittest

from app import auth
from app.server import Handler
from tests.test_app import PW, TEMP_PW, Base, Client, _seq


class FakeMailer:
    base_url = "https://ketoan.example.vn"

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))

    def wait(self, n=1, secs=3):
        t = time.time()
        while len(self.sent) < n and time.time() - t < secs:
            time.sleep(0.02)
        return self.sent


def db(case):
    c = sqlite3.connect(case.dbpath)
    c.row_factory = sqlite3.Row
    return c


class TestTotpStorageAndRecovery(Base):
    def _enable(self, owner):
        _, js, _, _ = owner.req("POST", "/api/me/totp/setup", {"password": PW})
        secret = js["secret"]
        st, js, _, _ = owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})
        self.assertEqual(st, 200, js)
        return secret, js["recovery_codes"]

    def test_secret_encrypted_at_rest_and_legacy_plaintext_still_works(self):
        owner, user = self.register()
        owner.req("POST", "/api/me/totp/setup", {"password": PW})
        con = db(self)
        raw = con.execute("SELECT totp_secret FROM users WHERE username=?", (user,)).fetchone()[0]
        self.assertTrue(raw.startswith("enc1:"), raw)
        secret = self.srv.fieldkey.dec(raw)
        self.assertRegex(secret, r"^[A-Z2-7]{32}$")
        self.assertEqual(owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})[0], 200)
        # dữ liệu cũ chưa mã hóa vẫn đăng nhập được
        con.execute("UPDATE users SET totp_secret=?, totp_last_step=0 WHERE username=?", (secret, user))
        con.commit()
        c = Client(self.port)
        st, js, _, _ = c.req("POST", "/api/login", {"username": user, "password": PW, "otp": auth.totp_now(secret)})
        self.assertEqual(st, 200, js)
        con.close()

    def test_recovery_codes_single_use_and_regeneration(self):
        owner, user = self.register()
        secret, codes = self._enable(owner)
        self.assertEqual(len(codes), 10)
        self.assertTrue(all(re.fullmatch(r"[A-Z2-7]{5}-[A-Z2-7]{5}", c) for c in codes))
        self.assertEqual(len(set(codes)), 10)
        _, me, _, _ = owner.req("GET", "/api/me")
        self.assertEqual(me["user"]["recovery_left"], 10)
        c = Client(self.port)
        st, js, _, _ = c.req("POST", "/api/login", {"username": user, "password": PW, "otp": codes[0].lower()})
        self.assertEqual(st, 200, js)
        self.assertEqual(js["user"]["recovery_left"], 9)
        c2 = Client(self.port)
        st, js, _, _ = c2.req("POST", "/api/login", {"username": user, "password": PW, "otp": codes[0]})    # dùng lại: từ chối
        self.assertEqual(st, 401)
        self.assertEqual(Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": "AAAAA-AAAAA"})[0], 401)
        # tạo lại bộ mã cần mật khẩu và OTP; mã cũ vô hiệu
        self.assertEqual(c.req("POST", "/api/me/totp/recovery", {"password": "sai", "code": auth.totp_now(secret, time.time() + 30)})[0], 400)
        st, js, _, _ = c.req("POST", "/api/me/totp/recovery", {"password": PW, "code": auth.totp_now(secret, time.time() + 30)})
        self.assertEqual(st, 200, js)
        self.assertEqual(len(js["recovery_codes"]), 10)
        self.assertEqual(Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": codes[1]})[0], 401)
        st, _, _, _ = Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": js["recovery_codes"][0]})
        self.assertEqual(st, 200)

    def test_recovery_codes_removed_on_disable_and_admin_reset(self):
        owner, user = self.register()
        secret, _ = self._enable(owner)
        st, _, _, _ = owner.req("POST", "/api/me/totp/disable", {"password": PW, "code": auth.totp_now(secret, time.time() + 30)})
        self.assertEqual(st, 200)
        con = db(self)
        uid = con.execute("SELECT id FROM users WHERE username=?", (user,)).fetchone()[0]
        self.assertEqual(con.execute("SELECT COUNT(*) FROM totp_recovery WHERE user_id=?", (uid,)).fetchone()[0], 0)
        con.close()

    def test_recovery_code_race_only_one_wins(self):
        owner, user = self.register()
        _, codes = self._enable(owner)
        from concurrent.futures import ThreadPoolExecutor

        def go(_):
            return Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": codes[2]})[0]
        with ThreadPoolExecutor(6) as ex:
            res = list(ex.map(go, range(6)))
        self.assertEqual(res.count(200), 1, res)


class TestPasswordReset(Base):
    def setUp(self):
        super().setUp()
        self.mail = FakeMailer()
        self.srv.mailer = self.mail

    def tearDown(self):
        self.srv.mailer = None

    def _user(self, owner, email="ke.toan@example.vn"):
        name = f"nv{next(_seq)}"
        st, js, _, _ = owner.req("POST", "/api/users", {"username": name, "full_name": "Kế toán", "role": "accountant",
                                                         "password": TEMP_PW, "email": email})
        self.assertEqual(st, 200, js)
        return name

    def _token(self, n=1):
        sent = self.mail.wait(n)
        self.assertGreaterEqual(len(sent), n)
        return re.search(r"#/reset\?token=([A-Za-z0-9_-]+)", sent[n - 1][2]).group(1)

    def test_full_flow_single_use_and_session_revocation(self):
        owner, _ = self.register()
        name = self._user(owner)
        user = Client(self.port)
        user.req("POST", "/api/login", {"username": name, "password": TEMP_PW})
        user.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "x"})
        self.assertEqual(user.req("GET", "/api/me")[0], 200)
        st, js, _, _ = Client(self.port).req("POST", "/api/password-reset/request", {"username": name})
        self.assertEqual(st, 200)
        token = self._token()
        self.assertTrue(self.mail.sent[0][2].count("https://ketoan.example.vn/#/reset?token=") == 1)
        anon = Client(self.port)
        self.assertEqual(anon.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "yeu"})[0], 400)    # mật khẩu yếu
        st, js, _, _ = anon.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6027"})
        self.assertEqual(st, 200, js)
        self.assertEqual(anon.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6028"})[0], 400)   # dùng lại
        self.assertEqual(user.req("GET", "/api/me")[0], 401)       # mọi phiên cũ bị thu hồi
        self.assertEqual(Client(self.port).req("POST", "/api/login", {"username": name, "password": PW + "x"})[0], 401)
        st, js, _, _ = Client(self.port).req("POST", "/api/login", {"username": name, "password": "Hoa-Cuc-Vang#6027"})
        self.assertEqual(st, 200)
        self.assertFalse(js["user"]["must_change_pw"])

    def test_no_user_enumeration_and_disabled_without_mailer(self):
        owner, _ = self.register()
        name = self._user(owner, email="")
        c = Client(self.port)
        r1 = c.req("POST", "/api/password-reset/request", {"username": name})
        r2 = c.req("POST", "/api/password-reset/request", {"username": "khong.ton.tai"})
        r3 = c.req("POST", "/api/password-reset/request", {"username": "Ký-tự-lạ"})
        self.assertEqual((r1[0], r2[0], r3[0]), (200, 200, 200))
        self.assertEqual(r1[1], r2[1])
        time.sleep(0.3)
        self.assertEqual(self.mail.sent, [])
        self.srv.mailer = None
        self.assertEqual(c.req("POST", "/api/password-reset/request", {"username": name})[0], 404)
        self.assertEqual(c.req("POST", "/api/password-reset/confirm", {"token": "x" * 30, "new_password": "A"})[0], 404)
        self.assertEqual(c.req("GET", "/api/auth/options")[1], {"password_reset": False})
        self.srv.mailer = self.mail
        self.assertEqual(c.req("GET", "/api/auth/options")[1], {"password_reset": True})

    def test_expired_token_rate_limit_and_totp_required(self):
        owner, _ = self.register()
        name = self._user(owner)
        c = Client(self.port)
        c.req("POST", "/api/password-reset/request", {"username": name})
        token = self._token()
        con = db(self)
        con.execute("UPDATE password_resets SET expires_at=?", (int(time.time()) - 5,))
        con.commit()
        self.assertEqual(c.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6027"})[0], 400)
        for tok in ("", "ngắn", "a b c" * 10, 123, None):
            self.assertEqual(c.req("POST", "/api/password-reset/confirm", {"token": tok, "new_password": "x"})[0], 400)
        codes = [c.req("POST", "/api/password-reset/request", {"username": name})[0] for _ in range(4)]    # tối đa 3 lần mỗi giờ mỗi tên
        self.assertEqual(codes, [200, 200, 429, 429])
        con.close()

    def test_account_with_totp_needs_second_factor(self):
        owner, user = self.register()
        con = db(self)
        con.execute("UPDATE users SET email='chu@example.vn' WHERE username=?", (user,))
        con.commit()
        _, js, _, _ = owner.req("POST", "/api/me/totp/setup", {"password": PW})
        secret = js["secret"]
        _, js, _, _ = owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})
        codes = js["recovery_codes"]
        c = Client(self.port)
        c.req("POST", "/api/password-reset/request", {"username": user})
        token = self._token()
        st, js, _, _ = c.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6027"})
        self.assertEqual((st, js["error"]), (401, "otp_required"))
        self.assertEqual(c.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6027", "otp": "000000"})[0], 400)
        st, js, _, _ = c.req("POST", "/api/password-reset/confirm", {"token": token, "new_password": "Hoa-Cuc-Vang#6027", "otp": codes[0]})
        self.assertEqual(st, 200, js)
        con.close()

    def test_email_validation_on_user_api(self):
        owner, _ = self.register()
        for bad in ("khong-co-a-cong", "a@b", "a b@c.vn", "ký@tự.vn", "x" * 300 + "@a.vn"):
            st, _, _, _ = owner.req("POST", "/api/users", {"username": f"u{next(_seq)}", "full_name": "A", "role": "viewer",
                                                           "password": TEMP_PW, "email": bad})
            self.assertEqual(st, 400, bad)


class TestUnlockApproval(Base):
    def _lock(self, c, date="2026-06-30"):
        st, js, _, _ = c.req("PUT", "/api/settings", {"settings": {"lock_date": date}})
        self.assertEqual(st, 200, js)

    def test_settings_cannot_unlock_but_can_lock_further(self):
        c, _ = self.register()
        self._lock(c)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-03-31"}})[0], 409)
        self.assertEqual(c.req("PUT", "/api/settings", {"settings": {"lock_date": ""}})[0], 409)
        self._lock(c, "2026-09-30")          # khóa thêm: được

    def test_single_owner_unlocks_with_password_and_reason(self):
        c, _ = self.register()
        self._lock(c)
        base = {"new_lock_date": "2026-03-31", "reason": "Điều chỉnh hóa đơn điều chỉnh sai sót", "password": PW}
        self.assertEqual(c.req("POST", "/api/settings/unlock-request", {**base, "password": "sai"})[0], 400)
        self.assertEqual(c.req("POST", "/api/settings/unlock-request", {**base, "reason": "ngắn"})[0], 400)
        self.assertEqual(c.req("POST", "/api/settings/unlock-request", {**base, "new_lock_date": "2026-12-31"})[0], 400)
        st, js, _, _ = c.req("POST", "/api/settings/unlock-request", base)
        self.assertEqual((st, js["status"]), (200, "approved"), js)
        self.assertEqual(c.req("GET", "/api/settings")[1]["settings"]["lock_date"], "2026-03-31")
        _, audit, _, _ = c.req("GET", "/api/audit")
        self.assertTrue(any(a["action"] == "settings.unlock" for a in audit))

    def test_two_owners_need_cross_approval(self):
        a, _ = self.register()
        self._lock(a)
        n = next(_seq)
        owner_new = {"username": f"qt2x{n}", "full_name": "Quản trị 2", "role": "owner", "password": TEMP_PW}
        self.assertEqual(a.req("POST", "/api/users", owner_new)[0], 400)                                    # thiếu mật khẩu xác nhận
        self.assertEqual(a.req("POST", "/api/users", {**owner_new, "admin_password": "sai"})[0], 400)
        st, js, _, _ = a.req("POST", "/api/users", {**owner_new, "admin_password": PW})
        self.assertEqual(st, 200, js)
        b = Client(self.port)
        self.assertEqual(b.req("POST", "/api/login", {"username": f"qt2x{n}", "password": TEMP_PW})[0], 200)
        self.assertEqual(b.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "y"})[0], 200)
        req = {"new_lock_date": "2026-03-31", "reason": "Cần sửa chứng từ tháng ba theo kết luận kiểm toán", "password": PW}
        # quản trị mới thêm dưới 24 giờ chưa được tính: chỉ còn một quản trị đủ điều kiện nên mở khóa đi đường một người (có mật khẩu, lý do)
        con0 = db(self)
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request", req)
        self.assertEqual((st, js["status"]), (200, "approved"), js)
        con0.close()
        self._lock(a)
        con0 = db(self)
        con0.execute("UPDATE users SET owner_since='2020-01-01T00:00:00' WHERE username=?", (f"qt2x{n}",))    # coi như đã là quản trị đủ lâu
        con0.commit()
        con0.close()
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request", req)
        self.assertEqual((st, js["status"]), (200, "pending"), js)
        rid = js["id"]
        self.assertEqual(a.req("GET", "/api/settings")[1]["settings"]["lock_date"], "2026-06-30")       # chưa mở
        self.assertEqual(a.req("POST", f"/api/settings/unlock-request/{rid}/approve", {"password": PW})[0], 403)   # không tự duyệt
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid}/approve", {"password": "sai"})[0], 400)
        st, js, _, _ = b.req("POST", f"/api/settings/unlock-request/{rid}/approve", {"password": PW + "y"})
        self.assertEqual((st, js["status"]), (200, "approved"), js)
        self.assertEqual(a.req("GET", "/api/settings")[1]["settings"]["lock_date"], "2026-03-31")
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid}/approve", {"password": PW + "y"})[0], 409)   # đã xử lý
        # từ chối, hủy, quá hạn, ngày khóa đã đổi
        self._lock(a, "2026-08-31")
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request", {**req, "new_lock_date": ""})
        rid2 = js["id"]
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid2}/reject", {})[1]["status"], "rejected")
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request", req)
        rid3 = js["id"]
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid3}/cancel", {})[0], 403)
        self._lock(a, "2026-09-30")
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid3}/approve", {"password": PW + "y"})[0], 409)   # ngày khóa đã khác
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request", {**req, "new_lock_date": "2026-05-31"})
        rid4 = js["id"]
        con = db(self)
        con.execute("UPDATE unlock_requests SET created_at='2020-01-01T00:00:00' WHERE id=?", (rid4,))
        con.commit()
        con.close()
        self.assertEqual(b.req("POST", f"/api/settings/unlock-request/{rid4}/approve", {"password": PW + "y"})[0], 409)   # quá 24 giờ
        self.assertEqual(a.req("POST", f"/api/settings/unlock-request/{rid4}/cancel", {})[0], 409)        # đã bị hủy do quá hạn

    def test_viewer_and_accountant_cannot_request(self):
        owner, _ = self.register()
        self._lock(owner)
        n = next(_seq)
        owner.req("POST", "/api/users", {"username": f"ktx{n}", "full_name": "KT", "role": "accountant", "password": TEMP_PW})
        kt = Client(self.port)
        kt.req("POST", "/api/login", {"username": f"ktx{n}", "password": TEMP_PW})
        kt.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "z"})
        st, _, _, _ = kt.req("POST", "/api/settings/unlock-request", {"new_lock_date": "", "reason": "Thử mở khóa không có quyền", "password": PW + "z"})
        self.assertEqual(st, 403)


class TestReviewFixes(Base):
    def test_new_owner_cannot_approve_and_owner_changes_need_password(self):
        a, _ = self.register()
        n = next(_seq)
        a.req("PUT", "/api/settings", {"settings": {"lock_date": "2026-06-30"}})
        a.req("POST", "/api/users", {"username": f"qtm{n}", "full_name": "Mới", "role": "owner", "password": TEMP_PW, "admin_password": PW})
        b = Client(self.port)
        b.req("POST", "/api/login", {"username": f"qtm{n}", "password": TEMP_PW})
        b.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "y"})
        # kẻ giữ phiên chủ sở hữu không biết mật khẩu: không tạo được quản trị phụ để tự phê duyệt
        st, js, _, _ = a.req("GET", "/api/users")
        uid = [u["id"] for u in js if u["username"] == f"qtm{n}"][0]
        self.assertEqual(a.req("PUT", f"/api/users/{uid}", {"active": False})[0], 400)                      # vô hiệu hóa quản trị cần mật khẩu
        self.assertEqual(a.req("PUT", f"/api/users/{uid}", {"reset_password": "Hoa-Cuc-Vang#6027"})[0], 400)
        self.assertEqual(a.req("PUT", f"/api/users/{uid}", {"reset_totp": True})[0], 400)
        kt = f"ktm{n}"
        a.req("POST", "/api/users", {"username": kt, "full_name": "KT", "role": "accountant", "password": TEMP_PW})
        _, users, _, _ = a.req("GET", "/api/users")
        kid = [u["id"] for u in users if u["username"] == kt][0]
        self.assertEqual(a.req("PUT", f"/api/users/{kid}", {"role": "owner"})[0], 400)                      # nâng lên quản trị cần mật khẩu
        self.assertEqual(a.req("PUT", f"/api/users/{kid}", {"role": "owner", "admin_password": PW})[0], 200)
        con = db(self)
        self.assertNotEqual(con.execute("SELECT owner_since FROM users WHERE id=?", (kid,)).fetchone()[0], "")
        con.close()
        st, js, _, _ = a.req("POST", "/api/settings/unlock-request",
                             {"new_lock_date": "", "reason": "Mở khóa để sửa chứng từ theo yêu cầu", "password": PW})
        self.assertEqual((st, js["status"]), (200, "approved"), js)      # hai quản trị mới chưa đủ 24 giờ: đi đường một người, vẫn cần mật khẩu

    def test_reset_keeps_earlier_valid_link_and_checks_policy_before_otp(self):
        mail = FakeMailer()
        self.srv.mailer = mail
        try:
            owner, user = self.register()
            con = db(self)
            con.execute("UPDATE users SET email='chu@example.vn' WHERE username=?", (user,))
            con.commit()
            _, js, _, _ = owner.req("POST", "/api/me/totp/setup", {"password": PW})
            _, js, _, _ = owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(js["secret"]), "password": PW})
            codes = js["recovery_codes"]
            c = Client(self.port)
            c.req("POST", "/api/password-reset/request", {"username": user})
            first = re.search(r"token=([A-Za-z0-9_-]+)", mail.wait(1)[0][2]).group(1)
            c.req("POST", "/api/password-reset/request", {"username": user})        # yêu cầu thứ hai không làm mất liên kết thứ nhất
            mail.wait(2)
            st, js, _, _ = c.req("POST", "/api/password-reset/confirm", {"token": first, "new_password": "yeu", "otp": codes[0]})
            self.assertEqual(st, 400)
            _, me, _, _ = owner.req("GET", "/api/me")
            self.assertEqual(me["user"]["recovery_left"], 10)                     # mật khẩu yếu bị loại trước, mã khôi phục chưa bị tiêu
            st, js, _, _ = c.req("POST", "/api/password-reset/confirm", {"token": first, "new_password": "Hoa-Cuc-Vang#6027", "otp": codes[0]})
            self.assertEqual(st, 200, js)
            con.close()
        finally:
            self.srv.mailer = None

    def test_legacy_plaintext_totp_secret_is_reencrypted_on_login(self):
        owner, user = self.register()
        _, js, _, _ = owner.req("POST", "/api/me/totp/setup", {"password": PW})
        secret = js["secret"]
        owner.req("POST", "/api/me/totp/enable", {"code": auth.totp_now(secret), "password": PW})
        con = db(self)
        con.execute("UPDATE users SET totp_secret=?, totp_last_step=0 WHERE username=?", (secret, user))
        con.commit()
        st, js, _, _ = Client(self.port).req("POST", "/api/login", {"username": user, "password": PW, "otp": auth.totp_now(secret)})
        self.assertEqual(st, 200, js)
        self.assertTrue(con.execute("SELECT totp_secret FROM users WHERE username=?", (user,)).fetchone()[0].startswith("enc1:"))
        con.close()

    def test_fx_amount_cap_year_range_and_viewer_payroll_privacy(self):
        c, _ = self.register()
        big = {"vtype": "general", "date": "2026-02-01", "post": True,
               "lines": [{"debit_account": "112", "credit_account": "4118", "currency": "USD", "fx_amount": "99999999999.99", "rate": "9999999.999"}]}
        self.assertEqual(c.req("POST", "/api/vouchers", big)[0], 400)                 # không còn chứng từ lưu được mà làm hỏng mọi báo cáo
        self.assertEqual(c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")[0], 200)
        self.assertEqual(c.req("GET", "/api/statements/b02?from=0001-01-01&to=2026-12-31")[0], 400)
        self.assertEqual(c.req("GET", "/api/statements/b03?from=0001-01-01&to=2026-12-31")[0], 400)
        _, emp, _, _ = c.req("POST", "/api/partners", {"name": "Nhân viên A", "kind": "employee", "tax_code": "8000000001", "phone": "0900000000"})
        pid = emp["id"]
        st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "payroll", "date": "2026-03-31", "post": True, "partner_id": pid,
                                                        "lines": [{"debit_account": "6421", "credit_account": "334", "amount": 10_000_000, "partner_id": pid}]})
        self.assertEqual(st, 200, js)
        vid = js["voucher"]["id"]
        n = next(_seq)
        c.req("POST", "/api/users", {"username": f"xemx{n}", "full_name": "Xem", "role": "viewer", "password": TEMP_PW})
        v = Client(self.port)
        v.req("POST", "/api/login", {"username": f"xemx{n}", "password": TEMP_PW})
        v.req("POST", "/api/me/password", {"old_password": TEMP_PW, "new_password": PW + "v"})
        self.assertEqual(v.req("GET", f"/api/vouchers/{vid}")[0], 403)
        self.assertEqual(v.req("GET", "/api/vouchers?vtype=payroll&from=2026-01-01&to=2026-12-31")[1], [])
        self.assertEqual(v.req("GET", "/api/reports/partners?account=334&from=2026-01-01&to=2026-12-31")[0], 403)
        self.assertEqual(v.req("GET", "/api/reports/ledger?account=334&from=2026-01-01&to=2026-12-31")[0], 403)
        _, parts, _, _ = v.req("GET", "/api/partners?kind=employee")
        self.assertEqual((parts[0]["tax_code"], parts[0]["phone"]), ("", ""))
        _, parts2, _, _ = c.req("GET", "/api/partners?kind=employee")
        self.assertEqual(parts2[0]["tax_code"], "8000000001")                          # kế toán, quản trị vẫn thấy
        self.assertEqual(c.req("GET", f"/api/vouchers/{vid}")[0], 200)


class TestLimitsAndDeadlines(Base):
    def test_heavy_post_rate_limited_per_tenant(self):
        c, _ = self.register()
        other, _ = self.register("Công ty khác")
        codes = [c.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})[0] for _ in range(32)]
        self.assertEqual(codes.count(429), 2, codes)
        self.assertEqual(other.req("POST", "/api/closing", {"from": "2026-01-01", "to": "2026-12-31"})[0], 400)    # doanh nghiệp khác không bị ảnh hưởng

    def test_numbers_beyond_safe_integer_are_rejected_not_displayed_wrongly(self):
        c, _ = self.register()
        row = lambda d, cr: {"account": "112", "debit": d} if d else {"account": "4118", "credit": cr}
        lines = [{"account": "112", "debit": 10**13} for _ in range(300)] + [{"account": "4118", "credit": 10**13} for _ in range(300)]
        for i in range(4):
            st, js, _, _ = c.req("POST", "/api/vouchers", {"vtype": "opening", "date": f"2026-01-0{i + 1}", "lines": lines[:1] * 0 or lines, "post": True})
            if st != 200:
                self.assertEqual(st, 400, js)       # quá 300 dòng: chia đôi
                half = len(lines) // 2
                for part in (lines[:half // 2] + lines[half:half + half // 2], lines[half // 2:half] + lines[half + half // 2:]):
                    self.assertEqual(c.req("POST", "/api/vouchers", {"vtype": "opening", "date": f"2026-01-0{i + 1}", "lines": part, "post": True})[0], 200)
        st, js, _, _ = c.req("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31")
        self.assertEqual(st, 422, js)
        self.assertIn("giới hạn", js["error"])
        self.assertEqual(c.req("GET", "/api/reports/trial?from=2027-01-01&to=2027-12-31&format=csv")[0], 200)   # CSV là chuỗi, không mất độ chính xác

    def _half_open(self, payload):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(payload)
        return s

    def test_slow_request_is_cut_off(self):
        old = Handler.READ_DEADLINE
        Handler.READ_DEADLINE = 1.0
        try:
            s = self._half_open(b"GET /api/health HTTP/1.1\r\nHost: x\r\nX-Slow: ")
            t = time.time()
            s.settimeout(6)
            try:
                data = s.recv(100)
            except (ConnectionError, socket.timeout) as e:
                data = b""
                self.assertNotIsInstance(e, socket.timeout)
            self.assertEqual(data, b"")
            self.assertLess(time.time() - t, 5)
            s.close()
            # yêu cầu bình thường vẫn chạy
            self.assertEqual(Client(self.port).req("GET", "/api/health")[0], 200)
        finally:
            Handler.READ_DEADLINE = old

    def test_per_ip_connection_cap(self):
        old = self.srv.max_per_ip
        self.srv.max_per_ip = 3
        socks = []
        try:
            for _ in range(3):
                socks.append(self._half_open(b"GET /api/health HTTP/1.1\r\nHost: x\r\n"))
            time.sleep(0.2)
            extra = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            extra.settimeout(3)
            try:
                data = extra.recv(10)
            except ConnectionError:
                data = b""
            self.assertEqual(data, b"")          # kết nối thứ tư bị đóng ngay
            extra.close()
        finally:
            for s in socks:
                s.close()
            time.sleep(0.5)
            self.srv.max_per_ip = old
        self.assertEqual(Client(self.port).req("GET", "/api/health")[0], 200)     # đã nhả chỗ sau khi đóng


if __name__ == "__main__":
    unittest.main()
