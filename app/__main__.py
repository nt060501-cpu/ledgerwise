"""Chạy máy chủ, sao lưu, cấp tài khoản doanh nghiệp.

  python -m app                          chạy tại http://127.0.0.1:8080 (chỉ máy cục bộ)
  python -m app --host 0.0.0.0 --cert c.pem --key k.pem    chạy HTTPS cho mạng nội bộ/Internet
  python -m app backup                   sao lưu CSDL vào thư mục data/backups
  python -m app create-tenant            cấp doanh nghiệp mới (nhập mật khẩu không hiện trên màn hình)
"""
import argparse
import datetime
import getpass
import os
import sqlite3
import sys

from . import auth, db, seed, version
from .server import make_server
from .util import now

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def cmd_backup(path):
    out_dir = os.path.join(os.path.dirname(os.path.abspath(path)), "backups")
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, "ketoan-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + ".db")
    src = sqlite3.connect(path)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close(); dst.close()
    db._restrict_file(dest)
    print("Đã sao lưu:", dest)
    print("Lưu ý: khóa nhật ký audit.key nằm ngoài bản sao lưu CSDL. Hãy sao lưu riêng và KHÔNG để chung với bản sao lưu CSDL, "
          "nếu không việc chống sửa nhật ký mất tác dụng.")


def cmd_create_tenant(path):
    db.init(path)
    company = input("Tên doanh nghiệp: ").strip()
    username = input("Tên đăng nhập chủ sở hữu: ").strip()
    full_name = input("Họ tên chủ sở hữu: ").strip()
    pw = getpass.getpass("Mật khẩu (tối thiểu 12 ký tự): ")
    auth.check_password_policy(pw, username)
    salt, ph = auth.hash_password(pw)
    conn = db.connect(path)
    try:
        with db.tx(conn):
            tid = conn.execute("INSERT INTO tenants(name,created_at) VALUES(?,?)", (company, now())).lastrowid
            conn.execute(
                "INSERT INTO users(tenant_id,username,full_name,role,pw_salt,pw_hash,pw_changed_at,created_at)"
                " VALUES(?,?,?,?,?,?,?,?)", (tid, username, full_name, "owner", salt, ph, now(), now()))
            seed.seed_tenant(conn, tid)
    finally:
        conn.close()
    print("Đã tạo doanh nghiệp mã", tid)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m app")
    ap.add_argument("command", nargs="?", choices=["serve", "backup", "create-tenant"], default="serve")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--db", default=os.environ.get("KETOAN_DB", db.DEFAULT_DB))
    ap.add_argument("--cert")
    ap.add_argument("--key")
    ap.add_argument("--open-registration", action="store_true",
                    help="cho phép doanh nghiệp tự đăng ký (mặc định chỉ đăng ký doanh nghiệp đầu tiên)")
    ap.add_argument("--allow-insecure-http", action="store_true",
                    help="cho phép HTTP thuần trên địa chỉ không phải localhost (KHÔNG khuyến nghị)")
    ap.add_argument("--behind-tls-proxy", action="store_true",
                    help="chạy sau reverse proxy đã mã hoá TLS: bật cờ Secure cho cookie, HSTS và tin X-Forwarded-For "
                         "(chỉ dùng khi cổng của ứng dụng không mở trực tiếp ra ngoài)")
    ap.add_argument("--app-encryption", choices=["off", "optional", "required"],
                    help="mã hóa tầng ứng dụng (kênh ECDH + AES-GCM trên TLS). Mặc định: required khi chạy với --cert hoặc "
                         "--behind-tls-proxy, optional khi chạy cục bộ; cần thư viện cryptography")
    ap.add_argument("--trust-proxy", action="store_true",
                    help="tin X-Forwarded-For (giữ nguyên HTTP, không bật Secure/HSTS): dùng khi sau máy chủ giao diện/proxy "
                         "trong mạng tin cậy. Nên kèm --trusted-proxy để chỉ tin proxy đó")
    ap.add_argument("--trusted-proxy", action="append", default=[], metavar="IP",
                    help="chỉ tin X-Forwarded-For nếu kết nối TCP đến từ địa chỉ này (lặp lại được). Kết nối từ nơi khác "
                         "bị coi là máy khách thật và vẫn chịu trần số kết nối theo IP")
    ap.add_argument("--api-only", action="store_true",
                    help="chỉ phục vụ /api/ (bản tách riêng): không trả giao diện; giao diện do máy chủ giao diện riêng "
                         "(frontend/serve.py hoặc nginx) phục vụ và chuyển /api/ về đây")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=f"{version.NAME} {version.VERSION}")
    a = ap.parse_args()
    version.refuse_legacy_env()
    if a.command == "backup":
        return cmd_backup(a.db)
    if a.command == "create-tenant":
        return cmd_create_tenant(a.db)
    if bool(a.cert) != bool(a.key):
        ap.error("--cert và --key phải đi cùng nhau")
    if a.host not in LOOPBACK and not a.cert and not a.behind_tls_proxy and not a.allow_insecure_http:
        ap.error("Không chạy HTTP thuần trên địa chỉ ngoài localhost: mật khẩu và dữ liệu kế toán sẽ đi qua mạng "
                 "không mã hoá. Dùng --cert/--key, hoặc đặt sau reverse proxy TLS và thêm --behind-tls-proxy.")
    enc = a.app_encryption or ("required" if (a.cert or a.behind_tls_proxy) else "optional")
    srv = make_server(a.db, a.host, a.port, a.open_registration, a.cert, a.key, a.verbose,
                      behind_tls_proxy=a.behind_tls_proxy, app_encryption=enc, api_only=a.api_only,
                      trust_proxy=a.trust_proxy or bool(a.trusted_proxy), proxy_ips=a.trusted_proxy)
    if srv.channels is not None:
        print(f"Mã hóa tầng ứng dụng: {srv.app_enc}. Dấu vân tay khóa nhận diện máy chủ (đối chiếu với trình duyệt lần đầu): "
              f"{srv.channels.identity.pretty_fingerprint()}")
    elif enc != "off":
        print("Mã hóa tầng ứng dụng: TẮT (chưa cài thư viện cryptography).")
    near = [f"{n} (đặt biến {e} để lấy khóa từ kho bí mật)" for e, n in
            (("KETOAN_AUDIT_KEY", "audit.key"), ("KETOAN_FIELD_KEY", "field.key"), ("KETOAN_CHANNEL_KEY", "channel.key")) if not os.environ.get(e)]
    if near and (a.cert or a.behind_tls_proxy or a.host not in LOOPBACK):
        print("Lưu ý: các khóa sau đang nằm trong thư mục dữ liệu cạnh CSDL: " + "; ".join(near) + ".")
    scheme = "https" if a.cert else "http"
    if a.api_only:
        print("Chế độ chỉ API: không phục vụ giao diện. Cần máy chủ giao diện riêng chuyển /api/ về địa chỉ này.")
    print(f"Đang chạy tại {scheme}://{a.host}:{a.port}  (Ctrl+C để dừng)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
