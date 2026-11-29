"""Dữ liệu khởi tạo cho mỗi doanh nghiệp mới.

CHART là danh mục tài khoản Phần A Phụ lục II Thông tư 99/2025/TT-BTC (71 tài khoản cấp 1, 101 cấp 2, 10 cấp 3,
2 cấp 4), chép từ toàn văn trên luatvietnam.vn ngày 23/11/2026 và đối chiếu với 3 bản của bên thứ ba. Chưa đối chiếu
với bản PDF trên Công báo. Một số tên còn lệch chữ giữa các nguồn (ví dụ TK 2153 "một lần" hay "một làn"); đã chọn
cách ghi phổ biến hơn. Doanh nghiệp được tự mở thêm tài khoản chi tiết theo yêu cầu quản lý (ví dụ 1111 cho tiền mặt
VND) trong màn hình Hệ thống tài khoản.

Tài khoản cha tự suy ra theo tiền tố mã dài nhất có trong danh mục; tài khoản không có con là tài khoản hạch toán.
Bên dư thông thường chỉ mang tính hiển thị, báo cáo luôn tính theo số dư thực tế.
"""

CHART_NAMES = [
    ("111", "Tiền mặt"), ("112", "Tiền gửi không kỳ hạn"), ("113", "Tiền đang chuyển"),
    ("121", "Chứng khoán kinh doanh"), ("128", "Đầu tư nắm giữ đến ngày đáo hạn"),
    ("1281", "Tiền gửi có kỳ hạn"), ("1282", "Trái phiếu"), ("1283", "Cho vay"),
    ("1288", "Các khoản đầu tư khác nắm giữ đến ngày đáo hạn"),
    ("131", "Phải thu của khách hàng"), ("133", "Thuế GTGT được khấu trừ"),
    ("1331", "Thuế GTGT được khấu trừ của hàng hóa, dịch vụ"), ("1332", "Thuế GTGT được khấu trừ của TSCĐ"),
    ("136", "Phải thu nội bộ"), ("1361", "Vốn kinh doanh ở đơn vị trực thuộc"),
    ("1362", "Phải thu nội bộ về chênh lệch tỷ giá"),
    ("1363", "Phải thu nội bộ về chi phí đi vay đủ điều kiện được vốn hoá"), ("1368", "Phải thu nội bộ khác"),
    ("138", "Phải thu khác"), ("1381", "Tài sản thiếu chờ xử lý"), ("1383", "Thuế TTĐB của hàng nhập khẩu"),
    ("1388", "Phải thu khác"), ("141", "Tạm ứng"), ("151", "Hàng mua đang đi đường"),
    ("152", "Nguyên liệu, vật liệu"), ("153", "Công cụ, dụng cụ"), ("154", "Chi phí sản xuất, kinh doanh dở dang"),
    ("155", "Sản phẩm"), ("156", "Hàng hóa"), ("157", "Hàng gửi đi bán"),
    ("158", "Nguyên liệu, vật tư tại kho bảo thuế"), ("171", "Giao dịch mua, bán lại trái phiếu chính phủ"),
    ("211", "Tài sản cố định hữu hình"), ("212", "Tài sản cố định thuê tài chính"), ("213", "Tài sản cố định vô hình"),
    ("214", "Hao mòn tài sản cố định"), ("2141", "Hao mòn TSCĐ hữu hình"), ("2142", "Hao mòn TSCĐ thuê tài chính"),
    ("2143", "Hao mòn TSCĐ vô hình"), ("2147", "Hao mòn BĐSĐT"),
    ("215", "Tài sản sinh học"), ("2151", "Súc vật nuôi cho sản phẩm định kỳ"),
    ("21511", "Súc vật nuôi cho sản phẩm định kỳ chưa đạt đến giai đoạn trưởng thành"),
    ("21512", "Súc vật nuôi cho sản phẩm định kỳ đạt đến giai đoạn trưởng thành"),
    ("215121", "Nguyên giá"), ("215122", "Giá trị khấu hao lũy kế"),
    ("2152", "Súc vật nuôi lấy sản phẩm một lần"), ("2153", "Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần"),
    ("217", "Bất động sản đầu tư"), ("221", "Đầu tư vào công ty con"),
    ("222", "Đầu tư vào công ty liên doanh, liên kết"), ("228", "Đầu tư khác"),
    ("2281", "Đầu tư góp vốn vào đơn vị khác"), ("2288", "Đầu tư khác"), ("229", "Dự phòng tổn thất tài sản"),
    ("2291", "Dự phòng giảm giá chứng khoán kinh doanh"), ("2292", "Dự phòng tổn thất đầu tư vào đơn vị khác"),
    ("2293", "Dự phòng phải thu khó đòi"), ("2294", "Dự phòng giảm giá hàng tồn kho"),
    ("2295", "Dự phòng tổn thất tài sản sinh học"),
    ("241", "Xây dựng cơ bản dở dang"), ("2411", "Mua sắm TSCĐ"), ("2412", "Xây dựng cơ bản"),
    ("2413", "Sửa chữa, bảo dưỡng định kỳ TSCĐ"), ("2414", "Nâng cấp, cải tạo TSCĐ"),
    ("242", "Chi phí chờ phân bổ"), ("243", "Tài sản thuế thu nhập hoãn lại"), ("244", "Ký quỹ, ký cược"),
    ("331", "Phải trả cho người bán"), ("332", "Phải trả cổ tức, lợi nhuận"),
    ("333", "Thuế và các khoản phải nộp Nhà nước"), ("3331", "Thuế giá trị gia tăng phải nộp"),
    ("33311", "Thuế GTGT đầu ra"), ("33312", "Thuế GTGT hàng nhập khẩu"), ("3332", "Thuế tiêu thụ đặc biệt"),
    ("3333", "Thuế xuất, nhập khẩu"), ("3334", "Thuế thu nhập doanh nghiệp"), ("3335", "Thuế thu nhập cá nhân"),
    ("3336", "Thuế tài nguyên"), ("3337", "Thuế nhà đất, tiền thuê đất"),
    ("3338", "Thuế bảo vệ môi trường và các loại thuế khác"), ("33381", "Thuế bảo vệ môi trường"),
    ("33382", "Các loại thuế khác"), ("3339", "Phí, lệ phí và các khoản phải nộp khác"),
    ("334", "Phải trả người lao động"), ("335", "Chi phí phải trả"), ("336", "Phải trả nội bộ"),
    ("3361", "Phải trả nội bộ về vốn kinh doanh"), ("3362", "Phải trả nội bộ về chênh lệch tỷ giá"),
    ("3363", "Phải trả nội bộ về chi phí đi vay đủ điều kiện được vốn hoá"), ("3368", "Phải trả nội bộ khác"),
    ("337", "Thanh toán theo tiến độ hợp đồng xây dựng"), ("338", "Phải trả, phải nộp khác"),
    ("3381", "Tài sản thừa chờ giải quyết"), ("3382", "Kinh phí công đoàn"), ("3383", "Bảo hiểm xã hội"),
    ("3384", "Bảo hiểm y tế"), ("3386", "Bảo hiểm thất nghiệp"), ("3387", "Doanh thu chờ phân bổ"),
    ("3388", "Phải trả, phải nộp khác"), ("341", "Vay và nợ thuê tài chính"), ("3411", "Các khoản đi vay"),
    ("3412", "Nợ thuê tài chính"), ("343", "Trái phiếu phát hành"), ("3431", "Trái phiếu thường"),
    ("3432", "Trái phiếu chuyển đổi"), ("344", "Nhận ký quỹ, ký cược"), ("347", "Thuế thu nhập hoãn lại phải trả"),
    ("352", "Dự phòng phải trả"), ("3521", "Dự phòng bảo hành sản phẩm, hàng hóa"),
    ("3522", "Dự phòng bảo hành công trình xây dựng"), ("3523", "Dự phòng tái cơ cấu doanh nghiệp"),
    ("3525", "Dự phòng phải trả khác"), ("353", "Quỹ khen thưởng, phúc lợi"), ("3531", "Quỹ khen thưởng"),
    ("3532", "Quỹ phúc lợi"), ("3533", "Quỹ phúc lợi đã hình thành TSCĐ"),
    ("3534", "Quỹ thưởng ban quản lý điều hành công ty"), ("356", "Quỹ phát triển khoa học và công nghệ"),
    ("3561", "Quỹ phát triển khoa học và công nghệ"),
    ("3562", "Quỹ phát triển khoa học và công nghệ đã hình thành tài sản"), ("357", "Quỹ bình ổn giá"),
    ("411", "Vốn đầu tư của chủ sở hữu"), ("4111", "Vốn góp của chủ sở hữu"),
    ("41111", "Cổ phiếu phổ thông có quyền biểu quyết"), ("41112", "Cổ phiếu ưu đãi"), ("4112", "Thặng dư vốn"),
    ("4113", "Quyền chọn chuyển đổi trái phiếu"), ("4118", "Vốn khác"), ("412", "Chênh lệch đánh giá lại tài sản"),
    ("413", "Chênh lệch tỷ giá hối đoái"), ("414", "Quỹ đầu tư phát triển"), ("418", "Các quỹ khác thuộc vốn chủ sở hữu"),
    ("419", "Cổ phiếu mua lại của chính mình"), ("421", "Lợi nhuận sau thuế chưa phân phối"),
    ("4211", "Lợi nhuận sau thuế chưa phân phối lũy kế đến cuối năm trước"),
    ("4212", "Lợi nhuận sau thuế chưa phân phối năm nay"),
    ("511", "Doanh thu bán hàng và cung cấp dịch vụ"), ("515", "Doanh thu hoạt động tài chính"),
    ("521", "Các khoản giảm trừ doanh thu"),
    ("621", "Chi phí nguyên liệu, vật liệu trực tiếp"), ("622", "Chi phí nhân công trực tiếp"),
    ("623", "Chi phí sử dụng máy thi công"), ("6231", "Chi phí nhân công"), ("6232", "Chi phí vật liệu"),
    ("6233", "Chi phí dụng cụ sản xuất"), ("6234", "Chi phí khấu hao máy thi công"),
    ("6237", "Chi phí dịch vụ mua ngoài"), ("6238", "Chi phí bằng tiền khác"),
    ("627", "Chi phí sản xuất chung"), ("6271", "Chi phí nhân viên phân xưởng"), ("6272", "Chi phí vật liệu"),
    ("6273", "Chi phí dụng cụ sản xuất"), ("6274", "Chi phí khấu hao TSCĐ"), ("6275", "Thuế, phí, lệ phí"),
    ("6277", "Chi phí dịch vụ mua ngoài"), ("6278", "Chi phí bằng tiền khác"),
    ("632", "Giá vốn hàng bán"), ("635", "Chi phí tài chính"),
    ("641", "Chi phí bán hàng"), ("6411", "Chi phí nhân viên"), ("6412", "Chi phí vật liệu, bao bì"),
    ("6413", "Chi phí dụng cụ, đồ dùng"), ("6414", "Chi phí khấu hao TSCĐ"), ("6415", "Thuế, phí, lệ phí"),
    ("6417", "Chi phí dịch vụ mua ngoài"), ("6418", "Chi phí bằng tiền khác"),
    ("642", "Chi phí quản lý doanh nghiệp"), ("6421", "Chi phí nhân viên quản lý"), ("6422", "Chi phí vật liệu quản lý"),
    ("6423", "Chi phí đồ dùng văn phòng"), ("6424", "Chi phí khấu hao TSCĐ"), ("6425", "Thuế, phí và lệ phí"),
    ("6426", "Chi phí dự phòng"), ("6427", "Chi phí dịch vụ mua ngoài"), ("6428", "Chi phí bằng tiền khác"),
    ("711", "Thu nhập khác"), ("811", "Chi phí khác"), ("821", "Chi phí thuế thu nhập doanh nghiệp"),
    ("8211", "Chi phí thuế TNDN hiện hành"),
    ("82111", "Chi phí thuế thu nhập doanh nghiệp hiện hành theo quy định của Luật thuế thu nhập doanh nghiệp"),
    ("82112", "Chi phí thuế thu nhập doanh nghiệp bổ sung theo quy định về thuế tối thiểu toàn cầu"),
    ("8212", "Chi phí thuế TNDN hoãn lại"), ("911", "Xác định kết quả kinh doanh"),
]

TRACKS_PARTNER = {"131", "141", "331", "334"}


def _side(code):
    if code.startswith(("214", "229", "215122")):
        return "C"
    if code.startswith("419"):
        return "D"
    d = code[0]
    if d in "12":
        return "D"
    if d in "34":
        return "C"
    if d == "5":
        return "D" if code.startswith("521") else "C"
    return {"6": "D", "7": "C", "8": "D", "9": "C"}[d]


def build_chart():
    codes = {c for c, _ in CHART_NAMES}
    parents = {}
    for c in codes:
        p = next((c[:n] for n in range(len(c) - 1, 0, -1) if c[:n] in codes), None)
        parents[c] = p
    has_child = {p for p in parents.values() if p}
    return [(c, n, parents[c], _side(c), 0 if c in has_child else 1, 1 if c in TRACKS_PARTNER else 0)
            for c, n in sorted(CHART_NAMES)]


CHART = build_chart()

# Thuế suất GTGT cho phép chọn. Phải đối chiếu quy định hiện hành (Luật 48/2024/QH15 và
# các nghị quyết giảm thuế) rồi chỉnh trong màn hình Cài đặt; hệ thống không tự suy đoán.
DEFAULT_SETTINGS = {
    "cash_account": "111",
    "bank_account": "112",
    "receivable": "131",
    "payable": "331",
    "vat_in": "1331",
    "vat_out": "33311",
    "vat_rates": "0,5,8,10",
    "lock_date": "",
    "vat8_until": "2026-12-31",   # thuế suất GTGT 8 % áp dụng đến hết ngày này (Nghị quyết 204/2025/QH15); gia hạn thì quản trị sửa sau khi kiểm chứng văn bản
    "eps_weighted_shares": "0",   # số cổ phiếu phổ thông bình quân gia quyền (chỉ tiêu 70 B02-DN); 0 = không áp dụng
    "eps_dilutive_shares": "0",   # số cổ phiếu dự kiến phát hành thêm (chỉ tiêu 71)
    "eps_bonus_fund": "0",        # số ước tính trích quỹ khen thưởng, phúc lợi từ lợi nhuận sau thuế
}


def seed_tenant(conn, tid):
    conn.executemany(
        "INSERT INTO accounts(tenant_id,code,name,parent_code,normal_side,postable,tracks_partner)"
        " VALUES(?,?,?,?,?,?,?)",
        [(tid, c, n, p, s, post, tr) for (c, n, p, s, post, tr) in CHART],
    )
    conn.executemany(
        "INSERT INTO settings(tenant_id,key,value) VALUES(?,?,?)",
        [(tid, k, v) for k, v in DEFAULT_SETTINGS.items()],
    )
