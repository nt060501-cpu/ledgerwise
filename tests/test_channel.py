"""Kiểm thử mã hóa tầng ứng dụng (kênh ECDH + AES-GCM trên TLS). Bên kiểm thử đóng vai trình duyệt bằng thư viện cryptography.

Chạy:  python -m unittest tests.test_channel -v   (từ thư mục gốc dự án)
"""
import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app import channel
from app.server import Limiter, make_server
from tests.test_app import PW, Base

VERSION = b"ketoan-channel-v1"
b64e = lambda b: base64.b64encode(b).decode()
b64d = lambda s: base64.b64decode(s)


class Browser:
    """Giả lập trình duyệt: bắt tay, mã hóa yêu cầu, giải mã phản hồi, giữ cookie."""

    def __init__(self, port):
        self.port, self.cookie, self.last_outer = port, None, None
        self.id = None

    def http(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"X-Requested-With": "ketoan-web"}
        if self.cookie:
            h["Cookie"] = f"ketoan_session={self.cookie}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        sc = r.getheader("Set-Cookie")
        if sc and sc.startswith("ketoan_session="):
            self.cookie = sc.split(";")[0].split("=", 1)[1] or None
        conn.close()
        try:
            js = json.loads(raw)
        except ValueError:
            js = None
        return r.status, js, raw

    def open(self, tamper_sig=False):
        priv = ec.generate_private_key(ec.SECP256R1())
        cpub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        cn = os.urandom(16)
        st, js, _ = self.http("POST", "/api/_ch/open", {"cpub": b64e(cpub), "cn": b64e(cn)})
        assert st == 200, js
        spub, sn, sig, ipk, cid = b64d(js["spub"]), b64d(js["sn"]), b64d(js["sig"]), b64d(js["ipk"]), js["id"]
        cidb = cid.encode()
        if tamper_sig:
            sig = bytes([sig[0] ^ 1]) + sig[1:]
        idpub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ipk)
        r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
        idpub.verify(encode_dss_signature(r, s), VERSION + b"|" + cpub + cn + spub + sn + cidb, ec.ECDSA(hashes.SHA256()))
        shared = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), spub))
        okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=cn + sn, info=VERSION + b"|" + cidb).derive(shared)
        self.id, self.kc, self.ks, self.ipk = cid, AESGCM(okm[:32]), AESGCM(okm[32:]), ipk
        return js

    def seal(self, method, path, body=None, ts=None, iv=None):
        plain = json.dumps({"ts": int(time.time() * 1000) if ts is None else ts, "m": method, "p": path, "b": body}).encode()
        iv = iv or os.urandom(12)
        return iv, json.dumps({"iv": b64e(iv), "d": b64e(self.kc.encrypt(iv, plain, b"c2s|" + self.id.encode()))}).encode()

    def call(self, method, path, body=None, **kw):
        iv, outer = self.seal(method, path, body, **kw)
        self.last_outer = outer
        st, js, _ = self.http("POST", "/api/_ch/call", outer, {"X-Ketoan-Channel": self.id})
        if st != 200 or "d" not in js:
            return st, js
        plain = self.ks.decrypt(b64d(js["iv"]), b64d(js["d"]), b"s2c|" + self.id.encode() + iv)
        inner = json.loads(plain)
        if inner["k"] == "raw":
            return inner["s"], inner
        return inner["s"], inner["d"]


class ChBase(Base):
    mode = "optional"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.dbpath = os.path.join(cls.tmp.name, "t.db")
        cls.srv = make_server(cls.dbpath, "127.0.0.1", 0, open_registration=True, app_encryption=cls.mode)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    def setUp(self):
        self.srv.limiter = Limiter()

    def login(self, b, username=None):
        username = username or f"kenh{int(time.time() * 1000) % 10**9}"
        st, js = b.call("POST", "/api/register", {"company": "Công ty kênh", "tax_code": "0101234567", "address": "Hà Nội",
                                                   "full_name": "Chủ", "username": username, "password": PW})
        self.assertEqual(st, 200, js)
        return username


class TestChannel(ChBase):
    def test_info_and_handshake_signature(self):
        b = Browser(self.port)
        st, js, _ = b.http("GET", "/api/_ch/info")
        self.assertEqual((st, js["mode"], js["available"]), (200, "optional", True))
        open_ = b.open()
        self.assertEqual(len(b64d(open_["ipk"])), 65)
        self.assertEqual(js["fp"].replace(":", ""), __import__("hashlib").sha256(b64d(open_["ipk"])).hexdigest())
        with self.assertRaises(InvalidSignature):      # chữ ký nhận diện sai bị trình duyệt phát hiện
            Browser(self.port).open(tamper_sig=True)

    def test_register_login_through_channel_and_wire_is_encrypted(self):
        b = Browser(self.port)
        b.open()
        user = self.login(b)
        self.assertNotIn(PW.encode(), b.last_outer)           # mật khẩu không nằm trong thân gửi đi
        self.assertNotIn(b"register", b.last_outer)           # đường dẫn thật cũng được mã hóa
        self.assertIsNotNone(b.cookie)
        st, me = b.call("GET", "/api/me")
        self.assertEqual((st, me["user"]["username"]), (200, user))
        st, js = b.call("POST", "/api/partners", {"name": "Khách A", "kind": "customer"})
        self.assertEqual(st, 200, js)
        st, rows = b.call("GET", "/api/partners")
        self.assertEqual((st, [r["name"] for r in rows]), (200, ["Khách A"]))
        st, js = b.call("GET", "/api/khong-co")
        self.assertEqual((st, js["error"]), (404, "Không tìm thấy"))

    def test_session_is_bound_to_channel(self):
        b = Browser(self.port)
        b.open()
        self.login(b)
        self.assertEqual(b.call("GET", "/api/me")[0], 200)
        # cookie bị nghe lén dùng thẳng, không qua kênh: bị từ chối
        thief = Browser(self.port)
        thief.cookie = b.cookie
        self.assertEqual(thief.http("GET", "/api/me")[0], 401)
        # cookie dùng trong kênh khác (không có khóa kênh gốc): bị từ chối
        thief.open()
        self.assertEqual(thief.call("GET", "/api/me")[0], 401)
        # dùng đúng kênh mới ổn
        self.assertEqual(b.call("GET", "/api/me")[0], 200)

    def test_replay_tamper_expired_and_skew(self):
        b = Browser(self.port)
        b.open()
        self.login(b)
        iv, outer = b.seal("GET", "/api/me")
        st, js, _ = b.http("POST", "/api/_ch/call", outer, {"X-Ketoan-Channel": b.id})
        self.assertEqual(st, 200)
        st, js, _ = b.http("POST", "/api/_ch/call", outer, {"X-Ketoan-Channel": b.id})        # phát lại đúng gói cũ
        self.assertEqual((st, js.get("channel")), (400, "replay"))
        obj = json.loads(outer)
        ct = bytearray(b64d(obj["d"]))
        ct[3] ^= 1
        obj2 = {"iv": b64e(os.urandom(12)), "d": b64e(bytes(ct))}
        st, js, _ = b.http("POST", "/api/_ch/call", json.dumps(obj2).encode(), {"X-Ketoan-Channel": b.id})
        self.assertEqual((st, js.get("channel")), (400, "bad"))
        st, js, _ = b.http("POST", "/api/_ch/call", outer, {"X-Ketoan-Channel": "0" * 32})     # kênh không tồn tại
        self.assertEqual((st, js.get("channel")), (409, "expired"))
        st, js = b.call("GET", "/api/me", ts=int(time.time() * 1000) - 600_000)            # lệch 10 phút
        self.assertEqual((st, js.get("channel")), (400, "skew"))
        for bad_id in ("", "zz", "A" * 32, "0" * 31):
            st, js, _ = b.http("POST", "/api/_ch/call", outer, {"X-Ketoan-Channel": bad_id})
            self.assertEqual(st, 409)

    def test_huge_timestamp_is_400_and_logout_drops_channel(self):
        b = Browser(self.port)
        b.open()
        self.login(b)
        st, js = b.call("GET", "/api/me", ts=10**400)
        self.assertEqual((st, js.get("channel")), (400, "error"))
        self.assertEqual(b.call("GET", "/api/me")[0], 200)
        self.assertEqual(b.call("POST", "/api/logout")[0], 200)
        st, js = b.call("GET", "/api/me")                     # kênh đã bị hủy cùng phiên
        self.assertEqual((st, js.get("channel")), (409, "expired"))

    def test_response_binds_to_request_and_inner_path_rules(self):
        b = Browser(self.port)
        b.open()
        self.login(b)
        for method, path in (("GET", "/api/_ch/info"), ("GET", "/index.html"), ("GET", "/api/" + "x" * 5000), ("PATCH", "/api/me"),
                             ("GET", "api/me")):
            st, js = b.call(method, path)
            self.assertEqual(st, 400, (method, path[:30]))
        # phản hồi của yêu cầu này không giải mã được bằng IV của yêu cầu khác
        iv1, outer1 = b.seal("GET", "/api/me")
        st, js, _ = b.http("POST", "/api/_ch/call", outer1, {"X-Ketoan-Channel": b.id})
        with self.assertRaises(Exception):
            b.ks.decrypt(b64d(js["iv"]), b64d(js["d"]), b"s2c|" + b.id.encode() + os.urandom(12))

    def test_csv_download_and_errors_inside_channel(self):
        b = Browser(self.port)
        b.open()
        self.login(b)
        st, raw = b.call("GET", "/api/reports/trial?from=2026-01-01&to=2026-12-31&format=csv")
        self.assertEqual((st, raw["k"]), (200, "raw"))
        self.assertIn("Mã TK", base64.b64decode(raw["b64"]).decode("utf-8-sig"))
        self.assertTrue(raw["fn"].endswith(".csv"))
        st, js = b.call("POST", "/api/partners", {"name": "", "kind": "customer"})
        self.assertEqual(st, 400)
        st, js = b.call("POST", "/api/login", {"username": "khongco", "password": "Sai-Mat-Khau#1234"})
        self.assertIn(st, (401, 429))

    def test_plain_still_works_in_optional_mode_and_garbage_rejected(self):
        c, _ = self.register()
        self.assertEqual(c.req("GET", "/api/me")[0], 200)
        b = Browser(self.port)
        for body in (b"not json", b"[]", b'{"cpub": 1, "cn": 2}', b'{"cpub": "AAAA", "cn": "AAAA"}'):
            self.assertEqual(b.http("POST", "/api/_ch/open", body)[0], 400)
        self.assertEqual(b.http("GET", "/api/_ch/open")[0], 404)


class TestChannelRequired(ChBase):
    mode = "required"

    def test_plain_api_is_refused_but_channel_works(self):
        b = Browser(self.port)
        self.assertEqual(b.http("GET", "/api/health")[0], 200)
        self.assertEqual(b.http("GET", "/api/me")[0], 426)
        st, js, _ = b.http("POST", "/api/login", {"username": "a", "password": "b"})
        self.assertEqual(st, 426)
        self.assertEqual(b.http("GET", "/api/_ch/info")[1]["mode"], "required")
        b.open()
        self.login(b)
        self.assertEqual(b.call("GET", "/api/me")[0], 200)
        self.assertEqual(b.http("GET", "/api/me")[0], 426)


class TestChannelOff(Base):
    def test_off_by_default_in_tests(self):
        b = Browser(self.port)
        st, js, _ = b.http("GET", "/api/_ch/info")
        self.assertEqual((st, js["mode"]), (200, "off"))
        self.assertEqual(b.http("POST", "/api/_ch/open", {"cpub": "x", "cn": "y"})[0], 404)

    def test_unit_primitives(self):
        with self.assertRaises(channel.ChannelError):
            channel.b64d("@@@@", 1, 10)
        with self.assertRaises(channel.ChannelError):
            channel.b64d("AAAA", 5, 10)
        with self.assertRaises(ValueError):
            make_server(":memory:", app_encryption="bogus")


if __name__ == "__main__":
    unittest.main()
