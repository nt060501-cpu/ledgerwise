"""Mã hóa trường dữ liệu nhạy cảm khi lưu (hiện dùng cho khóa bí mật TOTP): AES-256-GCM với khóa tách khỏi cơ sở dữ liệu.

Khóa lấy từ biến môi trường KETOAN_FIELD_KEY (64 ký tự hex) hoặc tệp data/field.key (tạo tự động, quyền 0600). Rò rỉ riêng tệp CSDL hoặc bản sao
lưu không lộ khóa TOTP; nếu kẻ tấn công lấy được cả thư mục dữ liệu thì khóa nằm cạnh, nên môi trường thật phải đặt khóa qua biến môi trường
hoặc kho khóa của hệ điều hành và sao lưu riêng. Không có thư viện cryptography thì giữ nguyên dạng cũ (không mã hóa) và báo rõ.
Giá trị đã mã hóa có tiền tố "enc1:"; giá trị không có tiền tố là dữ liệu cũ chưa mã hóa và vẫn đọc được.
"""
import base64
import os
import re
import secrets
import sys

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    AVAILABLE = True
except ImportError:      # pragma: no cover
    AVAILABLE = False

PREFIX = "enc1:"
# Dữ liệu xác thực kèm (AAD) của AES-GCM, nằm trong định dạng đã lưu: KHÔNG đổi (kể cả khi đổi tên sản phẩm),
# nếu không mọi khóa TOTP đã mã hóa trong CSDL sẽ không giải mã được. Chuỗi "pg-" là tên gốc của định dạng, không phải tên sản phẩm.
AAD = b"pg-field-v1"
_warned = False


class FieldKey:
    """Khóa mã hóa trường dữ liệu của một máy chủ. path=None: chỉ dùng biến môi trường, không có thì khóa tạm trong bộ nhớ."""

    def __init__(self, path=None):
        self.key = None
        if not AVAILABLE:
            return
        env = os.environ.get("KETOAN_FIELD_KEY")
        if env:
            if not re.fullmatch(r"[0-9a-fA-F]{64}", env):
                raise RuntimeError("KETOAN_FIELD_KEY phải gồm 64 ký tự hex (32 byte)")
            self.key = bytes.fromhex(env)
        elif path and os.path.exists(path):
            with open(path, "r", encoding="ascii") as f:
                self.key = bytes.fromhex(f.read().strip())
        else:
            self.key = secrets.token_bytes(32)
            if path:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="ascii") as f:
                    f.write(self.key.hex())

    def enc(self, value):
        """Mã hóa chuỗi; không có khóa hoặc thư viện thì trả nguyên."""
        global _warned
        if value is None or self.key is None:
            if value is not None and not _warned and not AVAILABLE:
                _warned = True
                sys.stderr.write("CẢNH BÁO: chưa cài thư viện cryptography nên khóa TOTP lưu không mã hóa.\n")
            return value
        nonce = secrets.token_bytes(12)
        ct = AESGCM(self.key).encrypt(nonce, value.encode("utf-8"), AAD)
        return PREFIX + base64.b64encode(nonce + ct).decode("ascii")

    def dec(self, value):
        if not isinstance(value, str) or not value.startswith(PREFIX):
            return value
        if self.key is None:
            raise RuntimeError("Dữ liệu đã mã hóa nhưng không có khóa (KETOAN_FIELD_KEY hoặc data/field.key)")
        raw = base64.b64decode(value[len(PREFIX):])
        return AESGCM(self.key).decrypt(raw[:12], raw[12:], AAD).decode("utf-8")
