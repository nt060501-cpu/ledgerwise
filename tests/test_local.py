"""Kiểm thử bản local (local/ketoan_local.py): thư mục dữ liệu, cổng, khóa một bản, chỉ nghe ở 127.0.0.1.

Chạy:  python -m unittest tests.test_local -v   (từ thư mục gốc dự án)
"""
import contextlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

from app import version
from local import ketoan_local as L


def get(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path)
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body, r


try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    AVAILABLE_CRYPTO = True
except ImportError:      # pragma: no cover
    AVAILABLE_CRYPTO = False


def start(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


class TestHome(unittest.TestCase):
    def test_home_resolution_order(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(L.home_dir(t), os.path.abspath(t))                               # --home
            with mock.patch.dict(os.environ, {"KETOAN_HOME": t}):
                self.assertEqual(L.home_dir(), os.path.abspath(t))                            # KETOAN_HOME
                self.assertEqual(L.home_dir(os.path.join(t, "x")), os.path.abspath(os.path.join(t, "x")))
        with mock.patch.dict(os.environ, {"KETOAN_HOME": "", "LOCALAPPDATA": r"C:\Users\x\AppData\Local", "XDG_DATA_HOME": "/home/x/.local/share"}):
            h = L.home_dir()
            self.assertTrue(h.endswith("KeToan"))
            self.assertNotIn(os.path.abspath(os.path.dirname(L.__file__)), h)                # không nằm cạnh mã chạy

    def test_data_goes_to_home_not_beside_code(self):
        with tempfile.TemporaryDirectory() as t:
            L.ensure_dirs(t)
            self.assertTrue(os.path.isdir(os.path.join(t, "data")))
            self.assertEqual(L.db_path(t), os.path.join(t, "data", "ketoan.db"))


class TestRename(unittest.TestCase):
    """Đổi tên sản phẩm (24/11/2026): dữ liệu và khóa của bản trước không được mất hay lặng lẽ bị thay."""

    def test_legacy_env_names_stop_the_program(self):
        self.assertEqual(version.legacy_env_in_use({}), [])
        self.assertEqual(version.legacy_env_in_use({"KETOAN_FIELD_KEY": "a"}), [])           # tên mới: không sao
        self.assertEqual(version.legacy_env_in_use({"PG_FIELD_KEY": "a", "PG_HOME": "b", "PG_KHAC": "c"}),
                         [("PG_HOME", "KETOAN_HOME"), ("PG_FIELD_KEY", "KETOAN_FIELD_KEY")])   # chỉ các biến đã biết của bản cũ
        for name in version.LEGACY_ENV:
            with self.assertRaises(SystemExit) as cm:
                version.refuse_legacy_env({name: "gia-tri"})
            self.assertIn("KETOAN_" + name[3:], str(cm.exception))
        with mock.patch.dict(os.environ, {"PG_AUDIT_KEY": "00" * 16}):
            with self.assertRaises(SystemExit):
                L.main(["--no-browser", "backup"])                                   # bản local cũng dừng, chưa đụng tới dữ liệu

    @unittest.skipUnless(AVAILABLE_CRYPTO, "cần cryptography")
    def test_stored_totp_format_still_decrypts(self):
        """Khóa TOTP mã hóa từ bản trước phải giải mã được: AAD là một phần định dạng đã lưu, không đổi theo tên sản phẩm."""
        import base64
        from app import fieldcrypt
        key = bytes(range(32))
        nonce = bytes(12)
        ct = fieldcrypt.AESGCM(key).encrypt(nonce, "JBSWY3DPEHPK3PXP".encode(), b"pg-field-v1")      # đúng như bản cũ đã lưu
        stored = "enc1:" + base64.b64encode(nonce + ct).decode("ascii")
        fk = fieldcrypt.FieldKey()
        fk.key = key
        self.assertEqual(fk.dec(stored), "JBSWY3DPEHPK3PXP")


class TestBind(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.home = self.tmp.name
        L.ensure_dirs(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_listens_on_loopback_only_and_serves_interface(self):
        srv = L.bind(self.home, 0, "off")
        try:
            self.assertEqual(srv.server_address[0], "127.0.0.1")
            port = start(srv)
            st, body, _ = get(port, "/")
            self.assertEqual(st, 200)
            self.assertIn(b"<html", body.lower())
            self.assertEqual(get(port, "/api/health")[0], 200)
            self.assertTrue(os.path.isfile(L.db_path(self.home)))
            self.assertTrue(os.path.isfile(os.path.join(self.home, "data", "field.key")))   # khóa nằm trong thư mục dữ liệu
        finally:
            srv.shutdown()
            srv.server_close()

    def test_no_option_to_expose_to_network(self):
        for flag in (["--host", "0.0.0.0"], ["--cert", "x.pem"], ["--open-registration"], ["--behind-tls-proxy"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                L.parser().parse_args(flag)
            self.assertEqual(cm.exception.code, 2, flag)

    def test_busy_port_falls_back_but_explicit_port_does_not(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        bport = busy.getsockname()[1]
        try:
            with open(os.path.join(self.home, "port"), "w") as f:
                f.write(str(bport))                              # lần trước dùng cổng này, nay bị chương trình khác chiếm
            srv = L.bind(self.home, None, "off")
            try:
                self.assertNotEqual(srv.server_address[1], bport)
            finally:
                srv.server_close()
            with self.assertRaises(SystemExit):                  # chỉ định đúng cổng bận thì báo lỗi, không tự đổi
                L.bind(self.home, bport, "off")
        finally:
            busy.close()

    def test_port_is_rebindable_right_after_close_and_not_shareable(self):
        srv = L.bind(self.home, 0, "off")
        port = srv.server_address[1]
        start(srv)
        get(port, "/api/health")
        srv.shutdown()
        srv.server_close()
        again = L.bind(self.home, port, "off")                   # mở lại ngay sau khi đóng: không vướng TIME_WAIT
        try:
            self.assertEqual(again.server_address[1], port)
            with self.assertRaises(OSError):                     # tiến trình khác không bind trùng được cổng đang nghe
                s = socket.socket()
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind(("127.0.0.1", port))
                finally:
                    s.close()
        finally:
            again.server_close()


class TestSingleInstance(unittest.TestCase):
    def test_second_lock_fails_until_released(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            p = os.path.join(t, "instance.lock")
            a, b = L.InstanceLock(p), L.InstanceLock(p)
            self.assertTrue(a.acquire())
            self.assertFalse(b.acquire())
            a.release()
            self.assertTrue(b.acquire())
            b.release()

    def test_second_launch_reopens_browser_on_running_instance(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            L.ensure_dirs(t)
            srv = L.bind(t, 0, "off")
            port = start(srv)
            with open(os.path.join(t, "instance.json"), "w") as f:
                json.dump({"port": port}, f)
            first = L.InstanceLock(os.path.join(t, "instance.lock"))
            self.assertTrue(first.acquire())
            try:
                a = L.parser().parse_args(["--home", t])
                with mock.patch.object(L.webbrowser, "open") as op, contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(L.run(a), 0)
                op.assert_called_once_with(f"http://127.0.0.1:{port}/")
            finally:
                first.release()
                srv.shutdown()
                srv.server_close()

    def test_stale_instance_info_is_not_trusted(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
            with open(os.path.join(t, "instance.json"), "w") as f:
                json.dump({"port": 9}, f)                         # không có gì nghe ở cổng này
            self.assertIsNone(L.healthy_url(t))
            with open(os.path.join(t, "instance.json"), "w", encoding="utf-8") as f:
                f.write("không phải json")
            self.assertIsNone(L.healthy_url(t))


if __name__ == "__main__":
    unittest.main()
