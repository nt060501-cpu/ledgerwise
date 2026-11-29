"""Dựng bản tách riêng (backend và giao diện ở hai thư mục độc lập) để kiểm tra bảo mật.

  python tools/build_split.py                 → dist/split/
  python tools/build_split.py --out dist/xyz

Kết quả:
  backend/    mã Python của máy chủ, KHÔNG có giao diện (chạy bằng: python -m app --api-only)
  frontend/   serve.py (máy chủ giao diện + proxy /api/), web/ (bộ giao diện đã gộp), nginx.conf.example
  docs/       phạm vi kiểm thử, danh mục API tự sinh từ bảng định tuyến
  run_split.ps1, run_split.sh   chạy cả hai ở máy cục bộ để thử
  SHA256SUMS.txt                băm từng tệp, để đối chiếu bản giao với bản được kiểm thử
"""
import argparse
import datetime
import hashlib
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RUN_PS1 = r'''# Chạy bản tách riêng để thử nghiệm ở máy cục bộ: backend (chỉ API) và máy chủ giao diện, hai tiến trình riêng.
#   .\run_split.ps1                      backend 127.0.0.1:8080, giao diện http://127.0.0.1:8081
#   .\run_split.ps1 -OpenRegistration    cho phép tạo thêm doanh nghiệp (để thử cách ly giữa các doanh nghiệp)
param([int]$BackendPort = 8080, [int]$FrontPort = 8081, [string]$Data = (Join-Path $PSScriptRoot "data"), [switch]$OpenRegistration)
$ErrorActionPreference = "Stop"
$py = (Get-Command python -ErrorAction Stop).Source
New-Item -ItemType Directory -Force $Data | Out-Null
$beArgs = @("-m", "app", "--api-only", "--host", "127.0.0.1", "--port", $BackendPort, "--db", (Join-Path $Data "ketoan.db"),
            "--trust-proxy", "--trusted-proxy", "127.0.0.1")
if ($OpenRegistration) { $beArgs += "--open-registration" }
$be = Start-Process -FilePath $py -ArgumentList $beArgs -WorkingDirectory (Join-Path $PSScriptRoot "backend") -PassThru -NoNewWindow
try {
    Start-Sleep -Seconds 2
    & $py (Join-Path $PSScriptRoot "frontend\serve.py") --web (Join-Path $PSScriptRoot "frontend\web") `
        --backend "http://127.0.0.1:$BackendPort" --host 127.0.0.1 --port $FrontPort
} finally {
    if ($be -and -not $be.HasExited) { Stop-Process -Id $be.Id -Force }
}
'''

RUN_SH = r'''#!/bin/sh
# Chạy bản tách riêng để thử nghiệm ở máy cục bộ (xem run_split.ps1). Biến: BACKEND_PORT, FRONT_PORT, DATA, OPEN_REGISTRATION=1
cd "$(dirname "$0")" || exit 1
BACKEND_PORT=${BACKEND_PORT:-8080}; FRONT_PORT=${FRONT_PORT:-8081}; DATA=${DATA:-$PWD/data}
mkdir -p "$DATA"
EXTRA=""; [ "$OPEN_REGISTRATION" = "1" ] && EXTRA="--open-registration"
(cd backend && exec python3 -m app --api-only --host 127.0.0.1 --port "$BACKEND_PORT" --db "$DATA/ketoan.db" \
    --trust-proxy --trusted-proxy 127.0.0.1 $EXTRA) &
BE=$!
trap 'kill $BE 2>/dev/null' EXIT INT TERM
sleep 2
python3 frontend/serve.py --web frontend/web --backend "http://127.0.0.1:$BACKEND_PORT" --host 127.0.0.1 --port "$FRONT_PORT"
'''


def copy_backend(dst):
    shutil.copytree(os.path.join(ROOT, "app"), os.path.join(dst, "app"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "static"))
    with open(os.path.join(dst, "requirements.txt"), "w", encoding="utf-8") as f:
        f.write("# Chỉ cần thư viện này để bật mã hóa tầng ứng dụng và mã hóa khóa TOTP khi lưu; thiếu thì các tính năng đó tự tắt.\n"
                "cryptography>=42\n")


def api_inventory():
    import app.server as srv   # nạp luôn các mô-đun nghiệp vụ, nên bảng định tuyến đầy đủ
    rows = sorted(((r.pattern, m, role, pub, pwok, fn.__module__ + "." + fn.__name__)
                   for (m, r, fn, role, pub, pwok) in srv.ROUTES), key=lambda x: (x[0], x[1]))
    out = ["# Danh mục API", "",
           f"Sinh tự động từ bảng định tuyến lúc dựng ({datetime.date.today().isoformat()}). {len(rows)} tuyến. "
           "Cột Quyền là vai trò tối thiểu (viewer < accountant < owner). Công khai = không cần đăng nhập. "
           "ĐổiMK = gọi được khi tài khoản đang bị buộc đổi mật khẩu. Các tuyến /api/_ch/ (kênh mã hóa tầng ứng dụng) "
           "xử lý riêng trong máy chủ, không nằm trong bảng này.", "",
           "| Phương thức | Đường dẫn (biểu thức chính quy) | Quyền | Công khai | ĐổiMK | Hàm |", "|---|---|---|---|---|---|"]
    for pat, m, role, pub, pwok, fn in rows:
        pat = pat[1:] if pat.startswith("^") else pat
        pat = pat[:-1] if pat.endswith("$") else pat
        out.append(f"| {m} | `{pat}` | {role} | {'có' if pub else ''} | {'có' if pwok else ''} | `{fn}` |")
    return "\n".join(out) + "\n"


def sha_sums(base):
    lines = []
    for d, _, files in os.walk(base):
        for fn in sorted(files):
            if fn == "SHA256SUMS.txt":
                continue
            p = os.path.join(d, fn)
            with open(p, "rb") as f:
                h = hashlib.sha256(f.read()).hexdigest()
            lines.append(f"{h}  {os.path.relpath(p, base).replace(os.sep, '/')}")
    return "\n".join(sorted(lines, key=lambda s: s.split("  ", 1)[1])) + "\n"


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")      # bảng mã mặc định của Windows (cp1258) không in được hết tiếng Việt
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("dist", "split"))
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    dist = os.path.abspath(os.path.join(ROOT, "dist"))
    if os.path.commonpath([out, dist]) != dist or out == dist:
        sys.exit(f"Chỉ ghi vào thư mục con của {dist} để không xóa nhầm dữ liệu.")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)

    copy_backend(os.path.join(out, "backend"))

    fe = os.path.join(out, "frontend")
    os.makedirs(fe)
    for name in ("serve.py", "nginx.conf.example", "README.md"):
        shutil.copy2(os.path.join(ROOT, "frontend", name), os.path.join(fe, name))
    from app import bundle
    sizes = bundle.build_web(os.path.join(ROOT, "app", "static"), os.path.join(fe, "web"))

    docs = os.path.join(out, "docs")
    os.makedirs(docs)
    with open(os.path.join(docs, "API_INVENTORY.md"), "w", encoding="utf-8") as f:
        f.write(api_inventory())
    src_scope = os.path.join(ROOT, "docs", "2026.11.24-Pham_Vi_Kiem_Thu_Bao_Mat.md")
    if os.path.isfile(src_scope):
        shutil.copy2(src_scope, docs)

    for name, text in (("run_split.ps1", RUN_PS1), ("run_split.sh", RUN_SH)):
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n" if name.endswith(".sh") else None) as f:
            f.write(text)
    with open(os.path.join(out, "SHA256SUMS.txt"), "w", encoding="utf-8") as f:
        f.write(sha_sums(out))
    print(f"Đã dựng {out}")
    print("Giao diện:", ", ".join(f"{k} {v} B" for k, v in sizes.items()))


if __name__ == "__main__":
    main()
