"""Mô-đun nghiệp vụ mở rộng. Mỗi tệp mod_*.py trong thư mục này được nạp tự động khi máy chủ khởi động.

Quy ước cho một mô-đun (xem app/modules/README.md):
  - đăng ký API bằng @route của app.web (không import app.server);
  - khai báo bảng riêng bằng db.register_schema(sql), loại chứng từ riêng bằng ledger.register_vtype(...);
  - giao diện nằm ở app/static/modules/<tên>.js và tự đăng ký vào window.KETOAN_MODULES.
"""
import importlib
import pkgutil

_loaded = False


def load_all():
    global _loaded
    if _loaded:
        return
    _loaded = True
    for m in sorted(pkgutil.iter_modules(__path__), key=lambda x: x.name):
        if m.name.startswith("mod_"):
            importlib.import_module(f"{__name__}.{m.name}")
