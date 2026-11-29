"""Gộp giao diện (tĩnh) thành bộ tệp để máy chủ nào cũng phục vụ được.

Dùng chung cho ba nơi, để đầu ra giống hệt nhau từng byte:
  - máy chủ một khối (python -m app, bản local): phục vụ /modules.js trực tiếp;
  - bản tách riêng: tools/build_split.py ghi bộ tệp giao diện ra thư mục riêng cho máy chủ giao diện (hoặc nginx, IIS...);
  - kiểm thử đối chiếu.
"""
import os
import re

# Các hàm tiện ích của app.js (window.KETOAN, nạp sau modules.js) mà mỗi mô-đun giao diện dùng như biến cục bộ.
KETOAN_FUNCS = ("h", "fill", "sv", "add", "api", "modal", "confirmBox", "field", "errBox", "showErr", "tbl", "setPage", "toast", "money",
            "fmt", "fd", "pm", "todayISO", "yearStart", "can", "loadLookups", "accName", "partnerCode", "itemCode", "classOpts",
            "downloadCsv", "fxVnd")
# Đoạn mở đầu bọc mỗi mô-đun giao diện: chuyển tiếp lười tới window.KETOAN
MODULE_PRELUDE = ("".join(f"const {n} = (...a) => window.KETOAN.{n}(...a);\n" for n in KETOAN_FUNCS)
                  + "const S = new Proxy({}, { get: (_, k) => window.KETOAN.S[k], set: (_, k, v) => { window.KETOAN.S[k] = v; return true; } });\n"
                  + "const nf = { format: (x) => window.KETOAN.nf.format(x) };\n").encode("utf-8")

# Danh sách trắng tệp giao diện của bản tách riêng (modules.js được dựng riêng từ static/modules/*.js)
STATIC_FILES = ("index.html", "app.js", "channel.js", "style.css", "favicon.svg")
MODULE_NAME = re.compile(r"[a-z0-9_]{1,40}\.js")


def modules_js(static_dir):
    """Nội dung /modules.js: mỗi mô-đun bọc trong hàm riêng, theo thứ tự tên tệp."""
    d = os.path.join(static_dir, "modules")
    parts = []
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if MODULE_NAME.fullmatch(fn):
                with open(os.path.join(d, fn), "rb") as f:
                    code = f.read()
                parts.append(f"/* {fn} */\n(function () {{\n\"use strict\";\n".encode("utf-8") + MODULE_PRELUDE
                             + b"\n" + code + b"\n})();\n")
    return b"\n".join(parts) or b"/* khong co mo-dun */"


def build_web(static_dir, out_dir):
    """Ghi bộ giao diện độc lập (không cần mã Python) vào out_dir. Trả về {tên tệp: số byte}."""
    os.makedirs(out_dir, exist_ok=True)
    sizes = {}
    for name in STATIC_FILES:
        with open(os.path.join(static_dir, name), "rb") as f:
            data = f.read()
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(data)
        sizes[name] = len(data)
    data = modules_js(static_dir)
    with open(os.path.join(out_dir, "modules.js"), "wb") as f:
        f.write(data)
    sizes["modules.js"] = len(data)
    return sizes
