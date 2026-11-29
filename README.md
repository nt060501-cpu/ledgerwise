# Ledgerwise

Phần mềm kế toán doanh nghiệp: nhiều doanh nghiệp dùng chung một hệ thống, dữ liệu tách biệt. Máy chủ Python (thư viện chuẩn) và SQLite, giao diện HTML/JavaScript thuần.

> **Đang kiểm thử, chưa đạt yêu cầu phát hành.**
> Còn lỗi đã biết làm sai số liệu kế toán, sai thuế và lỗi phân quyền.
> **Không dùng cho sổ sách thật, không đưa dữ liệu thật vào, không mở ra Internet.**
> Các tham số thuế, lương và mẫu biểu chưa được người có chuyên môn xác nhận.

Phần lớn mã do công cụ AI viết theo yêu cầu.

## Có gì
- Sổ cái bút toán kép, chứng từ tiền và mua bán, công nợ theo đối tượng.
- Kho và giá vốn bình quân, tài sản cố định và khấu hao, kết chuyển cuối kỳ.
- Một số báo cáo tài chính; mô-đun giá thành, lương, kê khai thuế, hóa đơn, nhập CSV, in chứng từ.

Chi tiết từng mô-đun trong thư mục `docs/`.

## Chạy thử trên máy
Cần Python 3.12 trở lên.

```
python -m app
```

Mở http://127.0.0.1:8080 và đăng ký một doanh nghiệp thử bằng dữ liệu giả.
Mã hóa tầng ứng dụng và mã hóa khóa xác thực hai lớp cần thêm gói `cryptography`.

## Kiểm thử
```
python -m unittest discover -s tests -t . -v
```
Một số test đang không đạt.

## Giấy phép
Chưa cấp giấy phép sử dụng. Giữ mọi quyền.
