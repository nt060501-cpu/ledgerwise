"""Kiểm thử bản tách riêng: backend chỉ API (python -m app --api-only) và máy chủ giao diện + proxy (frontend/serve.py).

Chạy:  python -m unittest tests.test_split -v   (từ thư mục gốc dự án)
"""
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app import bundle, db
from app.server import STATIC, Limiter, make_server
from frontend import serve as fe
from tests.test_app import PW, Client


def start(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def stop(srv):
    srv.shutdown()
    srv.server_close()


def raw_http(port, data, wait=3.0):
    """Gửi nguyên văn byte, đọc đến khi máy chủ đóng kết nối (hoặc hết giờ)."""
    s = socket.create_connection(("127.0.0.1", port), timeout=wait)
    s.sendall(data)
    out = []
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            out.append(c)
    except (socket.timeout, ConnectionError):
        pass
    s.close()
    return b"".join(out)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Fake(BaseHTTPRequestHandler):
    """Backend giả: ghi lại điều nó nhận được và trả thêm những tiêu đề không được phép lọt ra ngoài."""
    protocol_version = "HTTP/1.1"

    def _h(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        self.server.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if self.path.startswith("/api/slow"):
            time.sleep(3)
        out = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Set-Cookie", "a=1; HttpOnly")
        self.send_header("Set-Cookie", "b=2; HttpOnly")
        self.send_header("X-Backend-Secret", "s3cr3t")
        self.send_header("Content-Disposition", 'attachment; filename="x.csv"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(out)
        except OSError:      # máy khách (proxy) đã hết kiên nhẫn ở ca kiểm thử backend chậm
            pass

    do_GET = do_POST = do_PUT = do_DELETE = _h

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.web = os.path.join(cls.tmp.name, "web")
        bundle.build_web(STATIC, cls.web)
        cls.dbpath = os.path.join(cls.tmp.name, "t.db")
        cls.be = make_server(cls.dbpath, "127.0.0.1", 0, open_registration=True, api_only=True,
                             trust_proxy=True, proxy_ips=["127.0.0.1"])
        cls.bport = start(cls.be)
        cls.fe = fe.make_server(cls.web, f"http://127.0.0.1:{cls.bport}", "127.0.0.1", 0)
        cls.fport = start(cls.fe)
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        cls.fake.daemon_threads = True
        cls.fake.seen = []
        cls.kport = start(cls.fake)
        cls.fe_fake = fe.make_server(cls.web, f"http://127.0.0.1:{cls.kport}", "127.0.0.1", 0)
        cls.ffport = start(cls.fe_fake)

    @classmethod
    def tearDownClass(cls):
        for s in (cls.fe_fake, cls.fake, cls.fe, cls.be):
            stop(s)
        cls.tmp.cleanup()

    def setUp(self):
        self.be.limiter = Limiter()
        self.fake.seen.clear()


class TestApiOnlyBackend(Base):
    def test_backend_serves_no_interface(self):
        c = Client(self.bport)
        for p in ("/", "/index.html", "/app.js", "/modules.js", "/style.css"):
            self.assertEqual(c.req("GET", p)[0], 404, p)
        self.assertEqual(c.req("GET", "/api/health")[0], 200)

    def test_all_in_one_server_still_serves_interface_and_bundle_is_byte_identical(self):
        srv = make_server(os.path.join(self.tmp.name, "all.db"), "127.0.0.1", 0)
        port = start(srv)
        try:
            c = Client(port)
            for name in ("index.html", "app.js", "channel.js", "style.css", "modules.js"):
                _, _, _, raw = c.req("GET", "/" if name == "index.html" else "/" + name)
                with open(os.path.join(self.web, name), "rb") as f:
                    self.assertEqual(raw, f.read(), name)       # bộ giao diện tách riêng giống hệt máy chủ một khối
        finally:
            stop(srv)

    def test_forwarded_ip_trusted_only_from_allowlisted_peer(self):
        for proxy_ips, key in ((["127.0.0.1"], "ip:198.51.100.9"), (["10.255.255.1"], "ip:127.0.0.1")):
            path = os.path.join(self.tmp.name, f"x{len(proxy_ips[0])}{proxy_ips[0][-1]}.db")
            srv = make_server(path, "127.0.0.1", 0, api_only=True, trust_proxy=True, proxy_ips=proxy_ips)
            port = start(srv)
            try:
                Client(port).req("POST", "/api/login", {"username": "khong-co", "password": "x"},
                                 headers={"X-Forwarded-For": "198.51.100.9"})
                conn = db.connect(path)
                keys = {r["key"] for r in conn.execute("SELECT key FROM login_failures")}
                conn.close()
                self.assertIn(key, keys)
                if key == "ip:127.0.0.1":
                    self.assertNotIn("ip:198.51.100.9", keys)       # kẻ gọi thẳng vào backend không giả được IP
            finally:
                stop(srv)

    def test_trust_proxy_without_tls_keeps_plain_cookie_and_no_hsts(self):
        c = Client(self.bport)
        _, _, r, _ = c.req("POST", "/api/register", {"company": "A", "full_name": "A", "username": "tp1", "password": PW})
        sc = r.getheader("Set-Cookie")
        self.assertTrue(sc.startswith("ketoan_session="))
        self.assertNotIn("Secure", sc)
        self.assertIsNone(r.getheader("Strict-Transport-Security"))


class TestFrontendStatic(Base):
    def test_whitelist_and_headers(self):
        c = Client(self.fport)
        for p in ("/", "/app.js", "/modules.js", "/channel.js", "/style.css", "/favicon.svg"):
            st, _, r, raw = c.req("GET", p)
            self.assertEqual(st, 200, p)
            self.assertTrue(raw)
            self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
            self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r.getheader("Cache-Control"), "no-cache")
            self.assertTrue(r.getheader("Server").startswith("KeToanFrontend"))
        for p in ("/nope.js", "/../app/server.py", "/%2e%2e/app/server.py", "/modules/period.js", "/app.js%00", "/.env",
                  "/app.js::$DATA", "/app.js.", "//etc/passwd", "/index.html/"):
            self.assertEqual(c.req("GET", p)[0], 404, p)
        for m in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
            self.assertEqual(c.req(m, "/", csrf=False)[0], 405, m)

    def test_files_are_served_from_memory_not_disk(self):
        with open(os.path.join(self.web, "app.js"), "ab") as f:
            f.write(b"\n// chen them sau khi chay\n")
        try:
            _, _, _, raw = Client(self.fport).req("GET", "/app.js")
            self.assertNotIn(b"chen them sau khi chay", raw)
        finally:
            with open(os.path.join(self.web, "app.js"), "rb") as f:
                data = f.read()
            with open(os.path.join(self.web, "app.js"), "wb") as f:
                f.write(data.replace(b"\n// chen them sau khi chay\n", b""))


class TestFrontendProxy(Base):
    def test_full_session_flow_through_proxy(self):
        c = Client(self.fport)
        st, js, r, _ = c.req("POST", "/api/register", {"company": "Cty", "full_name": "Chủ", "username": "qua-proxy", "password": PW})
        self.assertEqual(st, 200, js)
        sc = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Strict", sc)
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(c.req("GET", "/api/me")[0], 200)
        # chống CSRF vẫn hiệu lực qua proxy
        self.assertEqual(c.req("POST", "/api/logout", {}, csrf=False)[0], 403)
        self.assertEqual(c.req("POST", "/api/logout", {}, headers={"Origin": "http://evil.example"})[0], 403)
        # cùng nguồn gốc (Host giữ nguyên, gồm cả cổng) thì được
        self.assertEqual(c.req("POST", "/api/logout", {}, headers={"Origin": f"http://127.0.0.1:{self.fport}"})[0], 200)
        self.assertEqual(c.req("GET", "/api/me")[0], 401)

    def test_real_client_ip_reaches_backend_and_spoof_is_ignored(self):
        Client(self.fport).req("POST", "/api/login", {"username": "khong-co", "password": "x"},
                               headers={"X-Forwarded-For": "6.6.6.6"})
        conn = db.connect(self.dbpath)
        keys = {r["key"] for r in conn.execute("SELECT key FROM login_failures")}
        conn.close()
        self.assertIn("ip:127.0.0.1", keys)
        self.assertNotIn("ip:6.6.6.6", keys)

    def test_header_allowlist_both_directions(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.ffport, timeout=10)
        body = b'{"a": 1}'
        conn.request("POST", "/api/x?y=1", body=body, headers={
            "X-Forwarded-For": "6.6.6.6", "X-Evil": "1", "Authorization": "Bearer z", "Cookie": "ketoan_session=abc",
            "X-Requested-With": "ketoan-web", "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.ffport}"})
        r = conn.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        method, path, h, got = self.fake.seen[-1]
        self.assertEqual((method, path, got), ("POST", "/api/x?y=1", body))
        self.assertEqual(h["x-forwarded-for"], "127.0.0.1")
        self.assertEqual(h["host"], f"127.0.0.1:{self.ffport}")
        self.assertEqual(h["cookie"], "ketoan_session=abc")
        self.assertEqual(h["content-length"], str(len(body)))
        self.assertEqual(h["connection"], "close")
        for bad in ("x-evil", "authorization"):
            self.assertNotIn(bad, h)
        # chiều về: chỉ các tiêu đề trong danh sách trắng, mọi Set-Cookie giữ nguyên, tiêu đề an ninh do máy chủ giao diện đặt
        self.assertEqual(r.msg.get_all("Set-Cookie"), ["a=1; HttpOnly", "b=2; HttpOnly"])
        self.assertIsNone(r.getheader("X-Backend-Secret"))
        self.assertEqual(r.getheader("Content-Disposition"), 'attachment; filename="x.csv"')
        self.assertTrue(r.getheader("Server").startswith("KeToanFrontend"))
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))
        conn.close()

    def test_behind_lb_appends_forwarded_for_and_sets_hsts(self):
        srv = fe.make_server(self.web, f"http://127.0.0.1:{self.kport}", "127.0.0.1", 0, behind_lb=True)
        port = start(srv)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/api/x", headers={"X-Forwarded-For": "203.0.113.5"})
            r = conn.getresponse()
            r.read()
            self.assertEqual(self.fake.seen[-1][2]["x-forwarded-for"], "203.0.113.5, 127.0.0.1")
            self.assertIn("max-age=", r.getheader("Strict-Transport-Security"))
            conn.close()
        finally:
            stop(srv)

    def test_framing_and_host_attacks_are_rejected_before_backend(self):
        p = self.ffport
        head = b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        cases = {
            "chunked": head + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            "dup-length": head + b"Content-Length: 5\r\nContent-Length: 6\r\n\r\nabcde",
            "bad-length": head + b"Content-Length: 5x\r\n\r\nabcde",
            "huge-length": head + b"Content-Length: 3145728\r\n\r\n",
            "bad-host": b"GET /api/x HTTP/1.1\r\nHost: evil.example/..\r\nConnection: close\r\n\r\n",
        }
        want = {"huge-length": b" 413 "}
        for name, data in cases.items():
            resp = raw_http(p, data)
            self.assertIn(want.get(name, b" 400 "), resp.split(b"\r\n", 1)[0] + b" ", name)
        # dạng địa chỉ tuyệt đối không bị coi là /api/ nên không được chuyển tiếp
        resp = raw_http(p, b"GET http://evil.example/api/x HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 404 ", resp.split(b"\r\n", 1)[0] + b" ")
        resp = raw_http(p, b"GET /api/\xc3\xa9 HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 400 ", resp.split(b"\r\n", 1)[0] + b" ")
        self.assertEqual(self.fake.seen, [])        # không yêu cầu độc hại nào tới được backend

    def test_pipelined_request_inside_body_is_not_a_smuggled_request(self):
        inner = b"GET /api/secret HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        data = (b"POST /api/x HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                b"Connection: close\r\n\r\n" % len(inner)) + inner
        raw_http(self.ffport, data)
        self.assertEqual(len(self.fake.seen), 1)
        self.assertEqual((self.fake.seen[0][1], self.fake.seen[0][3]), ("/api/x", inner))

    def test_backend_down_and_slow_backend_give_generic_errors(self):
        dead = fe.make_server(self.web, f"http://127.0.0.1:{free_port()}", "127.0.0.1", 0)
        port = start(dead)
        try:
            st, js, _, raw = Client(port).req("GET", "/api/health")
            self.assertEqual(st, 502)
            self.assertEqual(js, {"error": "Không kết nối được backend"})
            self.assertNotIn(b"refused", raw.lower())
        finally:
            stop(dead)
        slow = fe.make_server(self.web, f"http://127.0.0.1:{self.kport}", "127.0.0.1", 0, backend_timeout=1)
        port = start(slow)
        try:
            self.assertEqual(Client(port).req("GET", "/api/slow")[0], 504)
        finally:
            stop(slow)

    def test_per_ip_connection_cap(self):
        srv = fe.make_server(self.web, f"http://127.0.0.1:{self.kport}", "127.0.0.1", 0)
        srv.max_per_ip = 3
        port = start(srv)
        socks = []
        try:
            for _ in range(3):
                socks.append(socket.create_connection(("127.0.0.1", port), timeout=3))
            time.sleep(0.3)
            extra = socket.create_connection(("127.0.0.1", port), timeout=3)
            extra.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            try:
                got = extra.recv(1024)
            except ConnectionError:      # Windows báo kết nối bị hủy thay vì trả về rỗng
                got = b""
            self.assertEqual(got, b"")   # kết nối thứ tư bị đóng ngay
            extra.close()
        finally:
            for s in socks:
                s.close()
            stop(srv)

    def test_backend_url_must_be_plain_http_without_path_or_credentials(self):
        for bad in ("https://127.0.0.1:8080", "http://u:p@127.0.0.1:8080", "http://127.0.0.1:8080/api", "ftp://x", "127.0.0.1:8080"):
            with self.assertRaises(SystemExit, msg=bad):
                fe.parse_backend(bad)
        self.assertEqual(fe.parse_backend("http://127.0.0.1:8080"), ("127.0.0.1", 8080))


if __name__ == "__main__":
    unittest.main()
