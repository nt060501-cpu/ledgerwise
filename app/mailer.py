"""Gửi thư qua SMTP (thư viện chuẩn smtplib) cho tính năng đặt lại mật khẩu. Chỉ bật khi quản trị hệ thống cấu hình đủ biến môi trường:

  KETOAN_SMTP_HOST, KETOAN_SMTP_PORT (mặc định 587), KETOAN_SMTP_USER, KETOAN_SMTP_PASS, KETOAN_SMTP_FROM, KETOAN_SMTP_SECURITY (starttls hoặc ssl, mặc định starttls),
  KETOAN_BASE_URL (địa chỉ gốc của ứng dụng, ví dụ https://ketoan.congty.vn; dùng dựng liên kết, KHÔNG lấy từ tiêu đề Host của yêu cầu).

Thiếu một trong HOST, FROM, BASE_URL thì tính năng tắt. Chỉ cho phép địa chỉ gốc https, hoặc http với localhost khi thử nghiệm.
"""
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate


class Mailer:
    def __init__(self, host, port, user, password, sender, security, base_url):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender, self.security, self.base_url = sender, security, base_url.rstrip("/")

    def send(self, to, subject, body):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"], msg["Date"] = self.sender, to, subject, formatdate(localtime=True)
        msg.set_content(body)
        ctx = ssl.create_default_context()
        if self.security == "ssl":
            smtp = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=ctx)
        else:
            smtp = smtplib.SMTP(self.host, self.port, timeout=20)
        with smtp:
            if self.security != "ssl":
                smtp.starttls(context=ctx)
            if self.user:
                smtp.login(self.user, self.password)
            smtp.send_message(msg)


def from_env():
    host, sender, base = os.environ.get("KETOAN_SMTP_HOST"), os.environ.get("KETOAN_SMTP_FROM"), os.environ.get("KETOAN_BASE_URL")
    if not (host and sender and base):
        return None
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?|http://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?", base.rstrip("/")):
        raise RuntimeError("KETOAN_BASE_URL phải là địa chỉ https (hoặc http://localhost khi thử nghiệm), không có đường dẫn")
    security = os.environ.get("KETOAN_SMTP_SECURITY", "starttls")
    if security not in ("starttls", "ssl"):
        raise RuntimeError("KETOAN_SMTP_SECURITY phải là starttls hoặc ssl")
    port = int(os.environ.get("KETOAN_SMTP_PORT", "465" if security == "ssl" else "587"))
    return Mailer(host, port, os.environ.get("KETOAN_SMTP_USER", ""), os.environ.get("KETOAN_SMTP_PASS", ""), sender, security, base)
