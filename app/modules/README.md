# Quy ước viết mô-đun mở rộng

Mỗi mô-đun gồm ba phần, đặt trong các tệp riêng để nhiều người viết song song không đụng nhau.

**1. Phần máy chủ** `app/modules/mod_<ten>.py` (nạp tự động khi khởi động). Chỉ import từ `..web`, `..db`, `..ledger`, `..audit`, `..util`, `..auth`, không import `app.server`.

```python
from .. import audit as aud, db, ledger
from ..util import ApiError, need_date, need_int, need_str, now
from ..web import Raw, csv_response, need_body, paging, period, quota, register_quota, route

db.register_schema("CREATE TABLE IF NOT EXISTS ... (tenant_id INTEGER NOT NULL, ...);")
ledger.register_vtype("payroll", "LG", "Lương ...")      # nếu cần loại chứng từ riêng (đã có sẵn: payroll, costing, tax, reclass, rollover, revaluation)

@route("GET", "/api/payroll/sheets", role="viewer")      # role: viewer | accountant | owner
def h_sheets(ctx, m, q, b):                               # ctx.conn, ctx.user, ctx.tid; m = regex match; q = dict query; b = body JSON
    ...
    return {...}                                          # dict/list tự chuyển thành JSON
```

Quy tắc bắt buộc (đã được rà soát an ninh, không được bỏ):
- Mọi truy vấn có `tenant_id = ctx.tid`; không bao giờ tin `tenant_id` hay `id` từ phía khách hàng mà không kiểm tra thuộc `ctx.tid`.
- Mọi regex dùng `re.fullmatch` và lớp ký tự ASCII (`[0-9]`, `[A-Za-z0-9._-]`), không dùng `\d`, `\w` (chữ số Unicode làm vòng lặp vô hạn).
- Ghi nhiều bước phải nằm trong một `with db.tx(ctx.conn):` (BEGIN IMMEDIATE). Tạo hoặc sửa chứng từ trong giao dịch đang mở dùng `ledger.save_voucher_tx(conn, user, vid, payload, vtype=..., post=True)`; xóa dùng `ledger.delete_voucher_tx`.
- Mọi thao tác ghi gọi `aud.audit(conn, tid, user, "mô-đun.hành-động", "thực-thể", id, "chi tiết")`.
- Số tiền là số nguyên đồng (VND), làm tròn nửa lên; số lượng tính theo phần nghìn; không dùng số thực cho tiền.
- Giới hạn kích thước: chuỗi `need_str(..., tối-đa)`, số dòng tối đa, khoảng tháng tối đa 120; thêm `register_quota("bảng", giới-hạn)` + `quota(conn, "bảng", tid, "nhãn")` cho bảng có thể tăng không giới hạn.
- Không ghi lỗi hệ thống ra phản hồi; dùng `ApiError(mã, "thông báo tiếng Việt")` cho lỗi người dùng.
- Xuất CSV bằng `csv_response` (đã chống chèn công thức).

**2. Phần giao diện** `app/static/modules/<ten>.js` (tên tệp chỉ gồm a-z, 0-9, `_`). app.js là hàm bọc kín nên các hàm của nó không phải biến toàn cục; máy chủ gộp các tệp mô-đun thành `/modules.js`, bọc MỖI tệp trong một hàm riêng và khai báo sẵn các biến cục bộ `h, fill, sv, add, api, modal, confirmBox, field, errBox, showErr, tbl, setPage, toast, money, fmt, fd, pm, todayISO, yearStart, can, loadLookups, accName, partnerCode, itemCode, classOpts, downloadCsv, fxVnd`, cùng `S` (trạng thái: `S.me`, `S.partners`, `S.branches`...) và `nf` (`nf.format`). Vì vậy KHÔNG khai báo lại các tên đó trong tệp mô-đun. Tự đăng ký như ví dụ dưới (mẫu đầy đủ: `period.js`). Không dùng `innerHTML`, thuộc tính `on...=` dạng chuỗi, `eval`; không có script hay style nội tuyến (CSP chặt). Lớp CSS dùng của style.css hiện có.

```js
(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Nhân sự", [["#/payroll", "Bảng lương", "accountant"]]]],
  routes: [[/^#\/payroll$/, async function pagePayroll(m, live) { ... setPage("Bảng lương", null, ...); }]],
});
```

**3. Kiểm thử** `tests/test_<ten>.py` (unittest). Dùng lại khung ở `tests/test_app.py` (máy chủ trên cổng ngẫu nhiên, đăng ký doanh nghiệp, đăng nhập) và kiểm tra bằng số tính tay.
