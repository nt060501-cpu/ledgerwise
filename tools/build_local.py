"""Dựng bản local thành MỘT tệp Ledgerwise.exe bằng PyInstaller.

  python tools/build_local.py            dựng vào dist/local/ rồi chạy thử tệp vừa dựng
  python tools/build_local.py --no-smoke chỉ dựng

Yêu cầu: PyInstaller (và cryptography nếu muốn bản có mã hóa tầng ứng dụng) đã cài trong Python đang chạy lệnh này.
Tệp .exe chỉ chạy trên hệ điều hành và kiến trúc của máy dựng (Windows 64 bit nếu dựng trên Windows 64 bit), và chưa ký số.
PyInstaller không tái lập được từng byte: hai lần dựng cho hai giá trị băm khác nhau. Hãy ghi lại SHA256 của bản giao.
"""
import argparse
import hashlib
import http.client
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "Ledgerwise"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(out):
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        sys.exit("Chưa cài PyInstaller (pip install pyinstaller).")
    work = os.path.join(ROOT, "build", "pyinstaller")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console", "--name", NAME,
           "--distpath", out, "--workpath", work, "--specpath", work,
           "--add-data", os.path.join(ROOT, "app", "static") + os.pathsep + os.path.join("app", "static"),
           "--collect-submodules", "app", "--collect-submodules", "cryptography",
           # kiểm thử và tài liệu không đóng gói
           "--exclude-module", "tests", "--exclude-module", "unittest", "--exclude-module", "tkinter",
           os.path.join(ROOT, "local", "ketoan_local.py")]
    print(" ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe = os.path.join(out, NAME + (".exe" if os.name == "nt" else ""))
    if not os.path.isfile(exe):
        sys.exit("Không thấy tệp đầu ra: " + exe)
    return exe


def stop_tree(p):
    """Tắt cả cây tiến trình. Tệp onefile gồm tiến trình khởi động và một tiến trình con thật sự phục vụ; kill() chỉ tắt tiến trình
    khởi động, để con mồ côi tiếp tục nghe cổng và giữ khóa thư mục tạm."""
    if p.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            p.kill()
    p.wait()


def smoke(exe):
    """Chạy chính tệp vừa dựng với thư mục dữ liệu tạm: phải phục vụ giao diện, API, đủ mô-đun, và chỉ nghe ở 127.0.0.1."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        s = __import__("socket").socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        p = subprocess.Popen([exe, "--home", home, "--port", str(port), "--no-browser"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            ok = False
            for _ in range(120):
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                    c.request("GET", "/api/health")
                    if c.getresponse().status == 200:
                        ok = True
                        break
                except OSError:
                    time.sleep(0.5)
                if p.poll() is not None:
                    break
            if not ok:
                stop_tree(p)
                print((p.stdout.read() or b"").decode("utf-8", "replace"))
                sys.exit("Chạy thử thất bại: tệp .exe không phục vụ được /api/health")
            res = {}
            for path in ("/", "/app.js", "/modules.js", "/channel.js", "/style.css", "/api/_ch/info"):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", path)
                r = c.getresponse()
                res[path] = (r.status, len(r.read()))
            print("Chạy thử:", res)
            bad = [k for k, v in res.items() if v[0] != 200 or v[1] == 0]
            if bad:
                sys.exit("Chạy thử thất bại ở: " + ", ".join(bad))
            mods = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            mods.request("GET", "/modules.js")
            body = mods.getresponse().read().decode("utf-8")
            n = body.count("(function () {")
            if n < 9:
                sys.exit(f"Chỉ thấy {n} mô-đun giao diện (cần ít nhất 9)")
            files = sorted(os.listdir(os.path.join(home, "data")))
            print("Dữ liệu tạo ra:", files)
            if "ketoan.db" not in files:
                sys.exit("Không tạo cơ sở dữ liệu trong thư mục dữ liệu")
        finally:
            stop_tree(p)


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")      # bảng mã mặc định của Windows (cp1258) không in được hết tiếng Việt
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("dist", "local"))
    ap.add_argument("--no-smoke", action="store_true")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    dist = os.path.abspath(os.path.join(ROOT, "dist"))
    if os.path.commonpath([out, dist]) != dist or out == dist:
        sys.exit(f"Chỉ ghi vào thư mục con của {dist}.")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    exe = build(out)
    if not a.no_smoke:
        smoke(exe)
    guide = os.path.join(ROOT, "docs", "2026.11.24-Huong_Dan_Ban_Local.md")
    if os.path.isfile(guide):
        shutil.copy2(guide, os.path.join(out, "HUONG_DAN.md"))
    with open(os.path.join(out, "SHA256SUMS.txt"), "w", encoding="utf-8") as f:
        for fn in sorted(os.listdir(out)):
            if fn != "SHA256SUMS.txt":
                f.write(f"{sha256(os.path.join(out, fn))}  {fn}\n")
    print(f"Đã dựng {exe} ({os.path.getsize(exe) / 1048576:.1f} MB)")


if __name__ == "__main__":
    main()
