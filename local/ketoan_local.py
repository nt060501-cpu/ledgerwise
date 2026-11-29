"""Bản local: chạy một tệp, mở trình duyệt, dùng ngay trên máy của người dùng.

Khác với `python -m app`:
  - chỉ nghe ở 127.0.0.1, không có cờ nào để mở ra mạng (muốn phục vụ nhiều máy hãy dùng bản tách riêng);
  - dữ liệu nằm trong thư mục riêng của người dùng (Windows: %LOCALAPPDATA%\\KeToan), không nằm cạnh tệp chạy,
    nên chép hay cập nhật tệp .exe không đụng tới dữ liệu;
  - mỗi thư mục dữ liệu chỉ chạy một bản (khóa tệp): chạy lần hai chỉ mở lại trình duyệt vào bản đang chạy;
  - tự chọn cổng trống và nhớ lại cổng đã dùng (để địa chỉ trình duyệt không đổi giữa các lần chạy);
  - tự mở trình duyệt.

  Ledgerwise.exe                chạy
  Ledgerwise.exe backup         sao lưu cơ sở dữ liệu
  Ledgerwise.exe create-tenant  cấp thêm một doanh nghiệp (cùng máy)
"""
import argparse
import http.client
import json
import os
import socket
import sys
import threading
import time
import webbrowser

from app import __main__ as cli
from app import version
from app.server import make_server

PREFERRED_PORT = 8080
PORT_RANGE = range(8080, 8100)
LOOPBACK = "127.0.0.1"
HOME_NAME = "KeToan"


def home_dir(override=None):
    """Thư mục dữ liệu của người dùng. Thứ tự: --home, biến KETOAN_HOME, thư mục chuẩn của hệ điều hành."""
    if override:
        return os.path.abspath(os.path.expanduser(override))
    env = os.environ.get("KETOAN_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, HOME_NAME)


def db_path(home):
    return os.path.join(home, "data", "ketoan.db")


def ensure_dirs(home):
    os.makedirs(os.path.join(home, "data"), mode=0o700, exist_ok=True)


class InstanceLock:
    """Khóa tệp theo tiến trình: tự nhả khi tiến trình thoát (kể cả khi bị tắt đột ngột), không để lại khóa mồ côi."""

    def __init__(self, path):
        self.path, self.fd = path, None

    def acquire(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def release(self):
        if self.fd is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(self.fd, 0, 0)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


def port_in_use(port):
    """Có tiến trình nào đang nghe ở cổng này không (kể cả của chương trình khác)."""
    s = socket.socket()
    s.settimeout(0.3)
    try:
        return s.connect_ex((LOOPBACK, port)) == 0
    finally:
        s.close()


def healthy_url(home):
    """Địa chỉ của bản đang chạy trên cùng thư mục dữ liệu, nếu nó trả lời kiểm tra sức khỏe."""
    try:
        with open(os.path.join(home, "instance.json"), encoding="utf-8") as f:
            port = int(json.load(f)["port"])
        c = http.client.HTTPConnection(LOOPBACK, port, timeout=2)
        c.request("GET", "/api/health")
        ok = c.getresponse().status == 200
        c.close()
        return f"http://{LOOPBACK}:{port}/" if ok else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None


def saved_port(home):
    try:
        with open(os.path.join(home, "port"), encoding="utf-8") as f:
            p = int(f.read().strip())
        return p if 1024 <= p <= 65535 else None
    except (OSError, ValueError):
        return None


def bind(home, preferred, enc):
    """Dựng máy chủ ở cổng ưu tiên (cổng đã dùng lần trước, hoặc 8080), nếu bận thì thử các cổng kế tiếp, cuối cùng nhờ hệ điều hành chọn."""
    if preferred is not None:        # cổng do người dùng chỉ định: bận thì báo lỗi, không tự đổi sang cổng khác
        candidates = [preferred]
    else:
        first = saved_port(home) or PREFERRED_PORT
        candidates = [first] + [p for p in PORT_RANGE if p != first] + [0]
    for p in candidates:
        if p and port_in_use(p):
            continue
        try:
            return make_server(db_path(home), LOOPBACK, p, open_registration=False, app_encryption=enc)
        except OSError:
            continue
    if preferred is not None:
        raise SystemExit(f"Cổng {preferred} đang bận hoặc không dùng được. Chọn cổng khác bằng --port, hoặc bỏ --port để tự chọn cổng trống.")
    raise SystemExit("Không tìm được cổng trống trên máy này. Hãy đóng bớt chương trình đang chiếm cổng 8080 đến 8099, "
                     "hoặc chạy lại với --port <số cổng>.")


def run(a):
    home = home_dir(a.home)
    ensure_dirs(home)
    lock = InstanceLock(os.path.join(home, "instance.lock"))
    if not lock.acquire():
        url = healthy_url(home)
        if url:
            print(f"Ledgerwise đang chạy sẵn tại {url} (dùng chung thư mục dữ liệu này). Mở lại trình duyệt.")
            if not a.no_browser:
                webbrowser.open(url)
            return 0
        print("Một bản khác đang dùng thư mục dữ liệu này nhưng chưa trả lời. Đợi vài giây rồi thử lại, "
              "hoặc đóng bản đó trước.", file=sys.stderr)
        return 1
    srv = None
    try:
        srv = bind(home, a.port, a.app_encryption)
        port = srv.server_address[1]
        url = f"http://{LOOPBACK}:{port}/"
        with open(os.path.join(home, "port"), "w", encoding="utf-8") as f:
            f.write(str(port))
        with open(os.path.join(home, "instance.json"), "w", encoding="utf-8") as f:
            json.dump({"port": port, "pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H:%M:%S")}, f)
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.SetConsoleTitleW(f"{version.NAME} {version.VERSION}")
            except Exception:
                pass
        print(f"{version.NAME} {version.VERSION}")
        print(f"Địa chỉ:   {url}")
        print(f"Dữ liệu:   {os.path.join(home, 'data')}")
        if srv.app_enc != "off":
            print(f"Mã hóa tầng ứng dụng: {srv.app_enc}")
        else:
            print("Mã hóa tầng ứng dụng: tắt.")
        print("Chỉ máy này truy cập được. Đóng cửa sổ này hoặc nhấn Ctrl+C để dừng.")
        if not a.no_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    finally:
        if srv is not None:
            srv.server_close()
        try:
            os.remove(os.path.join(home, "instance.json"))
        except OSError:
            pass
        lock.release()


def parser():
    ap = argparse.ArgumentParser(prog="Ledgerwise", description=f"{version.NAME} (bản local, chỉ chạy trên máy này)")
    ap.add_argument("command", nargs="?", choices=["run", "backup", "create-tenant"], default="run")
    ap.add_argument("--port", type=int, help="cổng cố định (mặc định: cổng đã dùng lần trước hoặc 8080, bận thì tự chọn cổng khác)")
    ap.add_argument("--home", help="thư mục dữ liệu (mặc định: thư mục chuẩn của người dùng; có thể đặt bằng biến KETOAN_HOME)")
    ap.add_argument("--no-browser", action="store_true", help="không tự mở trình duyệt")
    ap.add_argument("--app-encryption", choices=["off", "optional", "required"], default="optional",
                    help="mã hóa tầng ứng dụng giữa trình duyệt và máy chủ (mặc định optional)")
    ap.add_argument("--version", action="version", version=f"{version.NAME} {version.VERSION}")
    return ap


def main(argv=None):
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    a = parser().parse_args(argv)
    version.refuse_legacy_env()
    if a.command in ("backup", "create-tenant"):
        home = home_dir(a.home)
        ensure_dirs(home)
        return (cli.cmd_backup if a.command == "backup" else cli.cmd_create_tenant)(db_path(home))
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
