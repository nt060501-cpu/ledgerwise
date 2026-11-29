# Máy chủ giao diện (bản tách riêng)

Thư mục này chứa phần giao diện của bản tách riêng. Backend (`python -m app --api-only`) không còn trả giao diện nữa. Máy chủ giao diện phục vụ bộ tệp tĩnh và chuyển mọi yêu cầu `/api/` về backend, nên trình duyệt chỉ thấy một nguồn gốc duy nhất.

## Chạy thử ở máy cục bộ

Từ thư mục gốc của bản dựng (`dist/split`):

```powershell
.\run_split.ps1
```

Giao diện ở `http://127.0.0.1:8081`, backend ở `127.0.0.1:8080`. Thêm `-OpenRegistration` để tạo được nhiều doanh nghiệp khi thử cách ly giữa các doanh nghiệp.

Chạy tay từng phần:

```powershell
cd backend
python -m app --api-only --host 127.0.0.1 --port 8080 --db ..\data\ketoan.db --trust-proxy --trusted-proxy 127.0.0.1
```

```powershell
python frontend\serve.py --web frontend\web --backend http://127.0.0.1:8080 --port 8081
```

## Chạy cho người khác dùng

Máy chủ giao diện là cạnh ngoài, nên đặt TLS ở đây: `--host 0.0.0.0 --cert server.pem --key server.key --port 443`. Backend chạy ở địa chỉ nội bộ với `--behind-tls-proxy --trusted-proxy <địa chỉ máy chủ giao diện>` và tường lửa chỉ cho máy chủ giao diện kết nối tới cổng backend.

Có thể thay `serve.py` bằng nginx, xem `nginx.conf.example`. Mẫu này chưa được kiểm thử trên nginx thật.

## Việc nó làm và không làm

Nó làm: phục vụ tệp phẳng nằm trong danh sách trắng (nạp vào bộ nhớ lúc khởi động); đặt tiêu đề an ninh (CSP, nosniff, DENY frame, HSTS khi có TLS); chuyển `/api/` về backend với danh sách trắng tiêu đề, giữ nguyên `Host`, đặt lại `X-Forwarded-For` bằng địa chỉ máy khách thật; từ chối `Transfer-Encoding`, `Content-Length` mâu thuẫn hoặc quá 2 MiB trước khi chạm tới backend; giới hạn kết nối đồng thời (256 tổng, 64 mỗi địa chỉ) và thời gian nhận yêu cầu (30 giây).

Nó không làm: không xác thực, không phân quyền, không ghi nhật ký nghiệp vụ. Mọi kiểm soát đó nằm ở backend.

## Lưu ý

`serve.py` chỉ dùng thư viện chuẩn của Python 3.12 và không import mã của backend, để bên kiểm thử rà từng phần riêng.
