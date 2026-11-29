"""Số phiên bản của phần mềm (hiển thị ở --version và ghi vào tệp .exe)."""
import os

VERSION = "1.0.0"
NAME = "Ledgerwise"

# Biến môi trường của bản trước khi đổi tên sản phẩm (24/11/2026), nay đổi tiền tố PG_ thành KETOAN_.
LEGACY_ENV = tuple("PG_" + s for s in ("DB", "HOME", "AUDIT_KEY", "FIELD_KEY", "CHANNEL_KEY", "BASE_URL", "SMTP_HOST", "SMTP_PORT",
                                       "SMTP_USER", "SMTP_PASS", "SMTP_FROM", "SMTP_SECURITY"))


def legacy_env_in_use(environ=None):
    """Các biến tên cũ còn đang được đặt. Phải dừng chương trình khi có: nếu lặng lẽ bỏ qua, khóa đặt bằng biến (nhật ký, TOTP,
    kênh mã hóa) sẽ bị thay bằng khóa mới tự sinh trong thư mục dữ liệu và làm sai dữ liệu đã lưu."""
    environ = os.environ if environ is None else environ
    return [(old, "KETOAN_" + old[3:]) for old in LEGACY_ENV if environ.get(old)]


def refuse_legacy_env(environ=None):
    """Dừng với thông báo rõ nếu còn biến tên cũ; trả về nếu không có."""
    found = legacy_env_in_use(environ)
    if found:
        raise SystemExit("Phát hiện biến môi trường tên cũ. Đổi tên rồi chạy lại (giữ nguyên giá trị): "
                         + "; ".join(f"{o} thành {n}" for o, n in found) + ".")
