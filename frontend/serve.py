"""Máy chủ giao diện của bản tách riêng (chỉ dùng thư viện chuẩn, không import mã của backend).

Việc của nó chỉ có hai:
  1. phục vụ bộ tệp giao diện tĩnh trong thư mục --web (nạp vào bộ nhớ lúc khởi động, danh sách trắng tên tệp phẳng);
  2. chuyển mọi yêu cầu /api/ về backend (python -m app --api-only) và trả phản hồi về, để trình duyệt chỉ thấy MỘT nguồn gốc
     (giữ được cookie SameSite=Strict, CSP 'self', không cần CORS).

Ranh giới tin cậy: máy chủ này là cạnh ngoài. Backend chỉ nên nghe ở địa chỉ nội bộ và chỉ cho máy chủ này kết nối tới.
Máy chủ này luôn đặt lại X-Forwarded-For bằng địa chỉ máy khách thật (hoặc nối thêm khi --behind-lb), không chuyển tiếp giá trị
do máy khách gửi, và chỉ chuyển một danh sách trắng tiêu đề.

  python frontend/serve.py --web dist/split/frontend/web --backend http://127.0.0.1:8080 --port 8081
  python frontend/serve.py --host 0.0.0.0 --cert server.pem --key server.key --port 443 ...
"""
import argparse
import http.client
import json
import os
import re
import socket
import ssl
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

MAX_BODY = 2 * 1024 * 1024          # bằng trần của backend
MAX_RESPONSE = 64 * 1024 * 1024     # trần phản hồi đọc từ backend (xuất báo cáo lớn vẫn nằm trong mức này)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

SEC_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}")
HOST_RE = re.compile(r"[A-Za-z0-9.\-]{1,253}(:[0-9]{1,5})?|\[[0-9A-Fa-f:.]{2,45}\](:[0-9]{1,5})?")
FWD_HEADERS = ("Content-Type", "Cookie", "X-Requested-With", "X-Ketoan-Channel", "Origin", "Accept", "User-Agent")
BACK_HEADERS = ("Cache-Control", "Content-Disposition", "Set-Cookie")


class Reject(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def load_web(web_dir):
    """Đọc toàn bộ tệp giao diện vào bộ nhớ: sửa tệp trên đĩa sau khi chạy không ảnh hưởng đến máy chủ đang chạy."""
    files = {}
    for name in sorted(os.listdir(web_dir)):
        full = os.path.join(web_dir, name)
        ext = os.path.splitext(name)[1].lower()
        if NAME_RE.fullmatch(name) and not name.endswith(".") and ext in TYPES and os.path.isfile(full):
            with open(full, "rb") as f:
                files[name] = (f.read(), TYPES[ext])
    if "index.html" not in files:
        raise SystemExit(f"Không thấy index.html trong {web_dir}. Dựng bộ giao diện trước: python tools/build_split.py")
    return files


class Handler(BaseHTTPRequestHandler):
    server_version = "KeToanFrontend"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 20
    READ_DEADLINE = 30   # giây để nhận đủ tiêu đề và thân (chống giữ kết nối bằng cách gửi chậm từng byte)

    def handle_one_request(self):
        t = threading.Timer(self.READ_DEADLINE, self._deadline_abort)
        t.daemon = True
        self._deadline = t
        t.start()
        try:
            super().handle_one_request()
        finally:
            t.cancel()

    def _deadline_abort(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def log_message(self, fmt, *args):
        if self.server.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), (fmt % args).split("?")[0]))

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_PUT(self): self._dispatch("PUT")
    def do_DELETE(self): self._dispatch("DELETE")
    def do_HEAD(self): self._dispatch("HEAD")
    def do_OPTIONS(self): self._dispatch("OPTIONS")

    # ---- phản hồi ----
    def _send(self, status, body, ctype, extra=None, cookies=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SEC_HEADERS.items():
            self.send_header(k, v)
        if self.server.tls:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status, obj, extra=None):
        h = {"Cache-Control": "no-store"}
        h.update(extra or {})
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", h)

    # ---- đọc yêu cầu ----
    def _bad_framing(self, status, message):
        self.close_connection = True   # không tin được ranh giới yêu cầu kế tiếp trên kết nối này
        raise Reject(status, message)

    def _read_raw(self):
        """Đọc trọn thân yêu cầu của mọi phương thức để kết nối keep-alive không lệch đồng bộ (request smuggling)."""
        if self.headers.get("Transfer-Encoding") is not None:
            self._bad_framing(400, "Không hỗ trợ Transfer-Encoding")
        values = self.headers.get_all("Content-Length") or []
        if len({v.strip() for v in values}) > 1:
            self._bad_framing(400, "Content-Length không nhất quán")
        if not values:
            return b""
        v = values[0].strip()
        if not re.fullmatch(r"[0-9]{1,10}", v):
            self._bad_framing(400, "Content-Length không hợp lệ")
        length = int(v)
        if length > MAX_BODY:
            self._bad_framing(413, "Dữ liệu gửi lên quá lớn")
        return self.rfile.read(length) if length else b""

    def _dispatch(self, method):
        try:
            raw = self._read_raw()
            self._deadline.cancel()
            if len(self.path) > 4096:
                raise Reject(414, "Địa chỉ quá dài")
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/"):
                if method in ("HEAD", "OPTIONS"):
                    return self._send(405, b"", "text/plain")
                return self._proxy(method, raw)
            if method == "GET":
                return self._static(path)
            self._send(405, b"", "text/plain")
        except Reject as e:
            self._json(e.status, {"error": e.message})
        except (ConnectionError, TimeoutError, ssl.SSLError):
            self.close_connection = True
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            try:
                self._json(500, {"error": "Lỗi hệ thống. Vui lòng thử lại hoặc liên hệ quản trị."})
            except Exception:
                pass

    # ---- giao diện tĩnh ----
    def _static(self, path):
        name = "index.html" if path in ("/", "") else path[1:]
        item = self.server.files.get(name) if NAME_RE.fullmatch(name) else None
        if item is None:
            return self._send(404, "Không tìm thấy".encode("utf-8"), "text/plain; charset=utf-8")
        self._send(200, item[0], item[1], {"Cache-Control": "no-cache"})

    # ---- chuyển tiếp /api/ ----
    def _client_ip(self):
        return self.client_address[0]

    def _proxy(self, method, raw):
        if not (self.path.isascii() and self.path.isprintable()):
            raise Reject(400, "Địa chỉ không hợp lệ")
        host = self.headers.get("Host") or ""
        if not HOST_RE.fullmatch(host):
            raise Reject(400, "Tiêu đề Host không hợp lệ")
        headers = {}
        for k in FWD_HEADERS:
            v = self.headers.get(k)
            if v is not None:
                headers[k] = v
        headers["Host"] = host                     # giữ nguyên Host của trình duyệt: backend so Origin với Host để chống CSRF
        ip = self._client_ip()
        if self.server.behind_lb:
            prev = ", ".join(self.headers.get_all("X-Forwarded-For") or [])
            headers["X-Forwarded-For"] = (prev + ", " if prev else "") + ip
        else:
            headers["X-Forwarded-For"] = ip        # bỏ giá trị do máy khách gửi
        headers["Content-Length"] = str(len(raw))
        headers["Connection"] = "close"
        bhost, bport = self.server.backend
        conn = http.client.HTTPConnection(bhost, bport, timeout=self.server.backend_timeout)
        try:
            conn.request(method, self.path, body=raw or None, headers=headers)
            resp = conn.getresponse()
            body = resp.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise Reject(502, "Phản hồi của backend quá lớn")
            status = resp.status
            ctype = resp.getheader("Content-Type") or "application/octet-stream"
            extra = {k: resp.getheader(k) for k in BACK_HEADERS if k != "Set-Cookie" and resp.getheader(k)}
            cookies = resp.msg.get_all("Set-Cookie") or []
        except Reject:
            raise
        except (socket.timeout, TimeoutError):
            raise Reject(504, "Backend phản hồi quá chậm")
        except (OSError, http.client.HTTPException, ValueError):
            raise Reject(502, "Không kết nối được backend")
        finally:
            conn.close()
        self._send(status, body, ctype, extra, cookies)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"   # Windows: SO_REUSEADDR cho phép tiến trình khác bind trùng cổng đang nghe
    request_queue_size = 64
    max_connections = 256
    max_per_ip = 64

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_connections)
        self._ip_lock, self._ip_count = threading.Lock(), {}
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        ip = client_address[0]
        with self._ip_lock:
            per_ip = self._ip_count.get(ip, 0)
            over = per_ip >= self.max_per_ip
            if not over:
                self._ip_count[ip] = per_ip + 1
        if over or not self._slots.acquire(blocking=False):
            if not over:
                with self._ip_lock:
                    self._ip_count[ip] -= 1
            try:
                self.shutdown_request(request)
            except Exception:
                pass
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()
            with self._ip_lock:
                n = self._ip_count.get(client_address[0], 1) - 1
                if n <= 0:
                    self._ip_count.pop(client_address[0], None)
                else:
                    self._ip_count[client_address[0]] = n

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        super().handle_error(request, client_address)


def parse_backend(url):
    u = urlparse(url)
    if u.scheme != "http" or not u.hostname or u.path not in ("", "/") or u.query or u.username:
        raise SystemExit("--backend phải có dạng http://địa-chỉ:cổng (backend nằm ở mạng nội bộ, không đi qua Internet)")
    return u.hostname, u.port or 80


def make_server(web_dir, backend, host="127.0.0.1", port=8081, certfile=None, keyfile=None,
                verbose=False, behind_lb=False, backend_timeout=120):
    srv = Server((host, port), Handler)
    srv.files = load_web(web_dir)
    srv.backend = parse_backend(backend) if isinstance(backend, str) else backend
    srv.verbose = verbose
    srv.behind_lb = bool(behind_lb)
    srv.backend_timeout = backend_timeout
    srv.tls = bool(certfile and keyfile) or bool(behind_lb)
    if certfile and keyfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    return srv


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(prog="serve.py", description="Máy chủ giao diện + chuyển tiếp /api/ về backend")
    ap.add_argument("--web", default=os.path.join(here, "web"), help="thư mục bộ giao diện (do tools/build_split.py dựng)")
    ap.add_argument("--backend", default="http://127.0.0.1:8080", help="địa chỉ backend (chạy với --api-only)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument("--cert")
    ap.add_argument("--key")
    ap.add_argument("--behind-lb", action="store_true",
                    help="đứng sau bộ cân bằng tải/proxy TLS khác: nối thêm vào X-Forwarded-For thay vì đặt lại, bật HSTS")
    ap.add_argument("--allow-insecure-http", action="store_true", help="cho phép HTTP thuần trên địa chỉ ngoài localhost (KHÔNG khuyến nghị)")
    ap.add_argument("--timeout", type=int, default=120, help="giây chờ backend phản hồi")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    if bool(a.cert) != bool(a.key):
        ap.error("--cert và --key phải đi cùng nhau")
    if a.host not in LOOPBACK and not a.cert and not a.behind_lb and not a.allow_insecure_http:
        ap.error("Không chạy HTTP thuần trên địa chỉ ngoài localhost: dùng --cert/--key, hoặc đặt sau proxy TLS với --behind-lb.")
    srv = make_server(a.web, a.backend, a.host, a.port, a.cert, a.key, a.verbose, a.behind_lb, a.timeout)
    scheme = "https" if a.cert else "http"
    print(f"Máy chủ giao diện: {scheme}://{a.host}:{a.port}  →  backend http://{srv.backend[0]}:{srv.backend[1]}  (Ctrl+C để dừng)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
