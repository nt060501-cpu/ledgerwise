"""Bảng ánh xạ báo cáo tài chính theo Phụ lục IV Thông tư 99/2025/TT-BTC (B01-DN, B02-DN, B03-DN theo phương pháp trực tiếp).

TRẠNG THÁI KIỂM CHỨNG (ngày 23/11/2026): mã chỉ tiêu, tên chỉ tiêu và cách lập đã đối chiếu từng chỉ tiêu với bản
Thông tư trên Công báo số 1577 + 1578 (mẫu biểu) và số 1579 + 1580, 1581 + 1582 (hướng dẫn lập), ngày 16/11/2025,
trang congbao.chinhphu.vn. Hệ thống tài khoản (Phụ lục II) đối chiếu với Công báo số 1565 + 1566: đủ 184 tài khoản.
Chi tiết điểm đã chốt và điểm còn để BTC, BQC xác nhận: docs/2026.11.23-Doi_Chieu_Bao_Cao_Tai_Chinh.md.

Phân loại ngắn hạn, dài hạn dựa trên cột phân loại (fs_class) người dùng gắn trên từng dòng bút toán (CLASS_OPTIONS);
chưa có phần hợp nhất, bù trừ số dư nội bộ giữa trụ sở và đơn vị trực thuộc.

Số hạng công thức: xem app/statements.py. Chỉ tiêu có f = [] không có nguồn số liệu trong hệ thống và luôn bằng 0.
"""

NA_TERM = "Chưa lưu kỳ hạn còn lại nên chưa tách ngắn hạn, dài hạn; số dư xếp vào chỉ tiêu ngắn hạn tương ứng."

# Phân loại báo cáo trên từng dòng bút toán (cột fs_class). Mã rỗng "" là mặc định của từng tài khoản.
# Dòng phát sinh và dòng tất toán cùng một khoản phải mang cùng phân loại thì số dư theo phân loại mới đúng;
# cuối kỳ dùng chứng từ "Phân loại lại kỳ hạn" để chuyển số dư dài hạn đến hạn sang ngắn hạn.
TERM = [("", "Ngắn hạn (còn lại không quá 12 tháng hoặc một chu kỳ kinh doanh)"), ("L", "Dài hạn (trên 12 tháng)")]
CASH = [("", "Không bị hạn chế sử dụng"), ("RS", "Bị hạn chế sử dụng, ngắn hạn"), ("RL", "Bị hạn chế sử dụng, dài hạn")]
CASH_EQ = [("", "Ngắn hạn (kỳ hạn gốc trên 3 tháng, còn lại không quá 12 tháng)"),
           ("E", "Tương đương tiền (kỳ hạn gốc không quá 3 tháng)"), ("L", "Dài hạn (trên 12 tháng)"),
           ("RS", "Bị hạn chế sử dụng, ngắn hạn"), ("RL", "Bị hạn chế sử dụng, dài hạn")]
CLASS_OPTIONS = [
    ("111", CASH), ("112", CASH), ("113", CASH),
    ("1281", CASH_EQ), ("1288", CASH_EQ), ("1282", TERM), ("1283", TERM),
    ("131", TERM + [("TL", "Phải thu từ thanh lý, nhượng bán TSCĐ, BĐSĐT (ngắn hạn)")]),
    ("331", TERM + [("TS", "Phải trả mua sắm TSCĐ, xây dựng cơ bản (ngắn hạn)")]),
    ("1388", TERM), ("141", TERM), ("244", TERM), ("242", TERM),
    ("1362", TERM), ("1363", TERM), ("1368", TERM), ("3362", TERM), ("3363", TERM), ("3368", TERM),
    ("333", TERM), ("334", TERM), ("335", TERM), ("338", TERM), ("341", TERM), ("343", TERM), ("344", TERM),
    ("352", TERM), ("2293", TERM), ("2295", TERM), ("2152", TERM), ("2153", TERM), ("2288", TERM), ("3387", TERM),
    ("2281", [("", "Đầu tư góp vốn vào đơn vị khác (dài hạn, chỉ tiêu 263)"),
              ("S", "Hợp đồng hợp tác kinh doanh không đồng kiểm soát, còn không quá 12 tháng (chỉ tiêu 125)")]),
    ("154", [("", "Hàng tồn kho (sản xuất không quá 12 tháng)"), ("L", "Chi phí sản xuất, kinh doanh dở dang dài hạn (trên 12 tháng)")]),
    ("153", [("", "Công cụ, dụng cụ"), ("L", "Thiết bị, vật tư, phụ tùng thay thế dài hạn")]),
    ("2294", [("", "Hàng tồn kho (chỉ tiêu 142)"), ("DL", "Dự phòng cho chi phí sản xuất, kinh doanh dở dang dài hạn (chỉ tiêu 251)"),
              ("TL", "Dự phòng cho thiết bị, vật tư, phụ tùng thay thế dài hạn (chỉ tiêu 273)")]),
    ("2292", [("", "Đầu tư vào đơn vị khác (dài hạn, chỉ tiêu 264)"), ("HS", "Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn (chỉ tiêu 124)"),
              ("HL", "Đầu tư nắm giữ đến ngày đáo hạn dài hạn (chỉ tiêu 266)"),
              ("BS", "Hợp đồng hợp tác kinh doanh không đồng kiểm soát, ngắn hạn (chỉ tiêu 126)")]),
    ("515", [("", "Lãi tiền gửi không kỳ hạn và doanh thu tài chính khác"),
             ("I", "Lãi cho vay, tiền gửi có kỳ hạn, trái phiếu, cổ tức, lợi nhuận được chia")]),
    ("635", [("", "Chi phí tài chính khác"), ("B", "Chi phí đi vay")]),
    ("511", [("", "Doanh thu thông thường"), ("TL", "Bán, thanh lý bất động sản đầu tư")]),
    ("632", [("", "Giá vốn thông thường"), ("TL", "Giá trị còn lại và chi phí bán, thanh lý bất động sản đầu tư")]),
    ("711", [("", "Thu nhập khác"), ("TL", "Thanh lý, nhượng bán TSCĐ")]),
    ("811", [("", "Chi phí khác"), ("TL", "Thanh lý, nhượng bán TSCĐ (giá trị còn lại, chi phí)")]),
]


def L(code, name, level, f=None, bold=False, **kw):
    d = {"code": code, "name": name, "level": level, "bold": bold, "f": f if f is not None else []}
    d.update(kw)
    return d


def H(name, level=0):
    return {"code": "", "name": name, "level": level, "bold": True}


def S(*codes):
    return [(1, "L", c) for c in codes]


def _o(cls):
    return {"cls": list(cls)} if cls is not None else {}


def D(*accts, cls=None):
    return [(1, "D", a, _o(cls)) for a in accts]


def C(*accts, cls=None):
    return [(1, "C", a, _o(cls)) for a in accts]


def NEG_C(*accts, cls=None):
    return [(-1, "C", a, _o(cls)) for a in accts]


def NC(*accts):
    return [(1, "NC", a) for a in accts]


def DP(acct, cls=None):
    return [(1, "Dp", acct, _o(cls))]


def CP(acct, cls=None):
    return [(1, "Cp", acct, _o(cls))]


def DLEAF(acct, cls=None):
    return [(1, "DL", acct, _o(cls))]


def CLEAF(acct, cls=None):
    return [(1, "CL", acct, _o(cls))]


NS = [""]          # ngắn hạn, không hạn chế
LT = ["L"]         # dài hạn
CASH_ACCTS = ("111", "112", "113")

B01_LINES = [
    H("TÀI SẢN"),
    L("100", "A - TÀI SẢN NGẮN HẠN", 0, S("110", "120", "130", "140", "150", "160"), True),
    L("110", "I. Tiền và các khoản tương đương tiền", 1, S("111", "112"), True),
    L("111", "1. Tiền", 2, D(*CASH_ACCTS, cls=NS)),
    L("112", "2. Các khoản tương đương tiền", 2, D("1281", "1288", cls=["E"])),
    L("120", "II. Đầu tư tài chính ngắn hạn", 1, S("121", "122", "123", "124", "125", "126"), True),
    L("121", "1. Chứng khoán kinh doanh", 2, D("121")),
    L("122", "2. Dự phòng giảm giá chứng khoán kinh doanh (*)", 2, NEG_C("2291")),
    L("123", "3. Đầu tư nắm giữ đến ngày đáo hạn ngắn hạn", 2, D("1281", "1288", cls=NS) + D("1282", "1283", cls=NS)),
    L("124", "4. Dự phòng đầu tư nắm giữ đến ngày đáo hạn ngắn hạn (*)", 2, NEG_C("2292", cls=["HS"])),
    L("125", "5. Đầu tư ngắn hạn khác", 2, D("2281", cls=["S"])),
    L("126", "6. Dự phòng tổn thất các khoản đầu tư ngắn hạn khác (*)", 2, NEG_C("2292", cls=["BS"])),
    L("130", "III. Các khoản phải thu ngắn hạn", 1, S("131", "132", "133", "134", "135", "136", "137"), True),
    L("131", "1. Phải thu ngắn hạn của khách hàng", 2, DP("131", ["", "TL"])),
    L("132", "2. Trả trước cho người bán ngắn hạn", 2, DP("331", ["", "TS"])),
    L("133", "3. Phải thu nội bộ ngắn hạn", 2, D("1362", "1363", "1368", cls=NS)),
    L("134", "4. Phải thu theo tiến độ hợp đồng xây dựng", 2, D("337")),
    L("135", "5. Phải thu ngắn hạn khác", 2,
      D("1388", "244", cls=NS) + DP("334", NS) + DLEAF("338", NS) + DP("141", NS)),
    L("136", "6. Dự phòng phải thu ngắn hạn khó đòi (*)", 2, NEG_C("2293", cls=NS)),
    L("137", "7. Tài sản thiếu chờ xử lý", 2, D("1381")),
    L("140", "IV. Hàng tồn kho", 1, S("141", "142"), True),
    L("141", "1. Hàng tồn kho", 2, D("151", "152", "155", "156", "157", "158") + D("153", "154", cls=NS)),
    L("142", "2. Dự phòng giảm giá hàng tồn kho (*)", 2, NEG_C("2294", cls=NS)),
    L("150", "V. Tài sản sinh học ngắn hạn", 1, S("151", "152", "153"), True),
    L("151", "1. Súc vật nuôi lấy sản phẩm một lần ngắn hạn", 2, D("2152", cls=NS)),
    L("152", "2. Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần ngắn hạn", 2, D("2153", cls=NS)),
    L("153", "3. Dự phòng tổn thất tài sản sinh học ngắn hạn (*)", 2, NEG_C("2295", cls=NS)),
    L("160", "VI. Tài sản ngắn hạn khác", 1, S("161", "162", "163", "164", "165"), True),
    L("161", "1. Chi phí chờ phân bổ ngắn hạn", 2, DLEAF("242", NS)),
    L("162", "2. Thuế GTGT được khấu trừ", 2, D("133")),
    L("163", "3. Thuế và các khoản khác phải thu Nhà nước", 2, D("1383") + DLEAF("333", NS)),
    L("164", "4. Giao dịch mua bán lại trái phiếu Chính phủ", 2, D("171")),
    L("165", "5. Tài sản ngắn hạn khác", 2, D("2288", cls=NS) + D(*CASH_ACCTS, "1281", "1288", cls=["RS"])),
    L("200", "B - TÀI SẢN DÀI HẠN", 0, S("210", "220", "230", "240", "250", "260", "270"), True),
    L("210", "I. Các khoản phải thu dài hạn", 1, S("211", "212", "213", "214", "215", "216"), True),
    L("211", "1. Phải thu dài hạn của khách hàng", 2, DP("131", LT)),
    L("212", "2. Trả trước cho người bán dài hạn", 2, DP("331", LT)),
    L("213", "3. Vốn kinh doanh ở đơn vị trực thuộc", 2, D("1361")),
    L("214", "4. Phải thu nội bộ dài hạn", 2, D("1362", "1363", "1368", cls=LT)),
    L("215", "5. Phải thu dài hạn khác", 2, D("1388", "244", cls=LT) + DP("334", LT) + DLEAF("338", LT) + DP("141", LT)),
    L("216", "6. Dự phòng phải thu dài hạn khó đòi (*)", 2, NEG_C("2293", cls=LT)),
    L("220", "II. Tài sản cố định", 1, S("221", "224", "227"), True),
    L("221", "1. Tài sản cố định hữu hình", 2, S("222", "223")),
    L("222", "- Nguyên giá", 3, D("211")),
    L("223", "- Giá trị hao mòn lũy kế (*)", 3, NEG_C("2141")),
    L("224", "2. Tài sản cố định thuê tài chính", 2, S("225", "226")),
    L("225", "- Nguyên giá", 3, D("212")),
    L("226", "- Giá trị hao mòn lũy kế (*)", 3, NEG_C("2142")),
    L("227", "3. Tài sản cố định vô hình", 2, S("228", "229")),
    L("228", "- Nguyên giá", 3, D("213")),
    L("229", "- Giá trị hao mòn lũy kế (*)", 3, NEG_C("2143")),
    L("230", "III. Tài sản sinh học dài hạn", 1, S("231", "236", "237", "238"), True),
    L("231", "1. Súc vật nuôi cho sản phẩm định kỳ", 2, S("232", "233")),
    L("232", "a) Súc vật nuôi cho sản phẩm định kỳ chưa đến giai đoạn trưởng thành", 3, D("21511")),
    L("233", "b) Súc vật nuôi cho sản phẩm định kỳ đến giai đoạn trưởng thành", 3, S("234", "235")),
    L("234", "- Nguyên giá", 4, D("215121")),
    L("235", "- Giá trị khấu hao lũy kế (*)", 4, NEG_C("215122")),
    L("236", "2. Súc vật nuôi lấy sản phẩm một lần dài hạn", 2, D("2152", cls=LT)),
    L("237", "3. Cây trồng theo mùa vụ hoặc lấy sản phẩm một lần dài hạn", 2, D("2153", cls=LT)),
    L("238", "4. Dự phòng tổn thất tài sản sinh học dài hạn (*)", 2, NEG_C("2295", cls=LT)),
    L("240", "IV. Bất động sản đầu tư", 1, S("241", "242"), True),
    L("241", "- Nguyên giá", 3, D("217")),
    L("242", "- Giá trị hao mòn lũy kế (*)", 3, NEG_C("2147")),
    L("250", "V. Tài sản dở dang dài hạn", 1, S("251", "252"), True),
    L("251", "1. Chi phí sản xuất, kinh doanh dở dang dài hạn", 2, D("154", cls=LT) + NEG_C("2294", cls=["DL"])),
    L("252", "2. Chi phí xây dựng cơ bản dở dang", 2, D("241")),
    L("260", "VI. Đầu tư tài chính dài hạn", 1, S("261", "262", "263", "264", "265", "266"), True),
    L("261", "1. Đầu tư vào công ty con", 2, D("221")),
    L("262", "2. Đầu tư vào công ty liên doanh, liên kết", 2, D("222")),
    L("263", "3. Đầu tư góp vốn vào đơn vị khác", 2, D("2281", cls=NS)),
    L("264", "4. Dự phòng tổn thất đầu tư vào đơn vị khác dài hạn (*)", 2, NEG_C("2292", cls=NS)),
    L("265", "5. Đầu tư nắm giữ đến ngày đáo hạn dài hạn", 2, D("1281", "1282", "1283", "1288", cls=LT)),
    L("266", "6. Dự phòng đầu tư nắm giữ đến ngày đáo hạn dài hạn (*)", 2, NEG_C("2292", cls=["HL"])),
    L("270", "VII. Tài sản dài hạn khác", 1, S("271", "272", "273", "274"), True),
    L("271", "1. Chi phí chờ phân bổ dài hạn", 2, DLEAF("242", LT)),
    L("272", "2. Tài sản thuế thu nhập hoãn lại", 2, D("243")),
    L("273", "3. Thiết bị, vật tư, phụ tùng thay thế dài hạn", 2, D("153", cls=LT) + NEG_C("2294", cls=["TL"])),
    L("274", "4. Tài sản dài hạn khác", 2, D("2288", cls=LT) + D(*CASH_ACCTS, "1281", "1288", cls=["RL"])),
    L("280", "TỔNG CỘNG TÀI SẢN", 0, S("100", "200"), True),

    H("NGUỒN VỐN"),
    L("300", "C - NỢ PHẢI TRẢ", 0, S("310", "330"), True),
    L("310", "I. Nợ ngắn hạn", 1, S(*[str(i) for i in range(311, 326)]), True),
    L("311", "1. Phải trả người bán ngắn hạn", 2, CP("331", ["", "TS"])),
    L("312", "2. Người mua trả tiền trước ngắn hạn", 2, CP("131", ["", "TL"])),
    L("313", "3. Phải trả cổ tức, lợi nhuận", 2, C("332")),
    L("314", "4. Thuế và các khoản phải nộp Nhà nước ngắn hạn", 2, CLEAF("333", NS)),
    L("315", "5. Phải trả người lao động", 2, CP("334", NS)),
    L("316", "6. Chi phí phải trả ngắn hạn", 2, C("335", cls=NS)),
    L("317", "7. Phải trả nội bộ ngắn hạn", 2, C("3362", "3363", "3368", cls=NS)),
    L("318", "8. Phải trả theo tiến độ hợp đồng xây dựng ngắn hạn", 2, C("337")),
    L("319", "9. Doanh thu chờ phân bổ ngắn hạn", 2, C("3387", cls=NS)),
    L("320", "10. Phải trả ngắn hạn khác", 2,
      C("3381", "3382", "3383", "3384", "3386", "3388", "344", cls=NS) + CLEAF("138", NS)),
    L("321", "11. Vay và nợ thuê tài chính ngắn hạn", 2, C("341", "343", cls=NS)),
    L("322", "12. Dự phòng phải trả ngắn hạn", 2, CLEAF("352", NS)),
    L("323", "13. Quỹ khen thưởng, phúc lợi", 2, CLEAF("353")),
    L("324", "14. Quỹ bình ổn giá", 2, C("357")),
    L("325", "15. Giao dịch mua bán lại trái phiếu Chính phủ", 2, C("171")),
    L("330", "II. Nợ dài hạn", 1, S(*[str(i) for i in range(331, 345)]), True),
    L("331", "1. Phải trả người bán dài hạn", 2, CP("331", LT)),
    L("332", "2. Người mua trả tiền trước dài hạn", 2, CP("131", LT)),
    L("333", "3. Thuế và các khoản phải nộp Nhà nước dài hạn", 2, CLEAF("333", LT)),
    L("334", "4. Chi phí phải trả dài hạn", 2, C("335", cls=LT)),
    L("335", "5. Phải trả nội bộ về vốn kinh doanh", 2, C("3361")),
    L("336", "6. Phải trả nội bộ dài hạn", 2, C("3362", "3363", "3368", cls=LT)),
    L("337", "7. Doanh thu chờ phân bổ dài hạn", 2, C("3387", cls=LT)),
    L("338", "8. Phải trả dài hạn khác", 2, C("3381", "3382", "3383", "3384", "3386", "3388", "344", cls=LT)),
    L("339", "9. Vay và nợ thuê tài chính dài hạn", 2, C("341", "3431", cls=LT)),
    L("340", "10. Trái phiếu chuyển đổi", 2, C("3432", cls=LT)),
    L("341", "11. Cổ phiếu ưu đãi", 2,
      na="Phần cổ phiếu ưu đãi phân loại là nợ phải trả dùng cùng TK 41112 với chỉ tiêu 411b (đúng theo hướng dẫn của Thông tư); "
         "hệ thống xếp toàn bộ TK 41112 vào 411b, doanh nghiệp có loại này cần điều chỉnh thủ công."),
    L("342", "12. Thuế thu nhập hoãn lại phải trả", 2, C("347")),
    L("343", "13. Dự phòng phải trả dài hạn", 2, CLEAF("352", LT)),
    L("344", "14. Quỹ phát triển khoa học và công nghệ", 2, CLEAF("356")),
    L("400", "D - VỐN CHỦ SỞ HỮU", 0, S("411", "412", "413", "414", "415", "416", "417", "418", "419", "420"), True),
    L("411", "1. Vốn góp của chủ sở hữu", 2, C("4111")),
    L("411a", "- Cổ phiếu phổ thông có quyền biểu quyết", 3, C("41111")),
    L("411b", "- Cổ phiếu ưu đãi", 3, C("41112")),
    L("412", "2. Thặng dư vốn", 2, NC("4112")),
    L("413", "3. Quyền chọn chuyển đổi trái phiếu", 2, C("4113")),
    L("414", "4. Vốn khác của chủ sở hữu", 2, C("4118")),
    L("415", "5. Cổ phiếu mua lại của chính mình (*)", 2, [(-1, "D", "419")]),
    L("416", "6. Chênh lệch đánh giá lại tài sản", 2, NC("412")),
    L("417", "7. Chênh lệch tỷ giá hối đoái", 2, NC("413")),
    L("418", "8. Quỹ đầu tư phát triển", 2, C("414")),
    L("419", "9. Quỹ khác thuộc vốn chủ sở hữu", 2, C("418")),
    L("420", "10. Lợi nhuận sau thuế chưa phân phối", 2, S("420a", "420b")),
    L("420a", "- Lợi nhuận sau thuế chưa phân phối lũy kế đến cuối kỳ trước", 3, NC("4211")),
    L("420b", "- Lợi nhuận sau thuế chưa phân phối kỳ này", 3, NC("4212") + [(1, "U", "profit")]),
    L("440", "TỔNG CỘNG NGUỒN VỐN", 0, S("300", "400"), True),
]

B01 = {
    "form": "B01-DN",
    "title": "BÁO CÁO TÌNH HÌNH TÀI CHÍNH",
    "kind": "balance",
    "lines": B01_LINES,
    "checks": [("280", "440", "Tổng cộng tài sản bằng tổng cộng nguồn vốn")],
    "basis": ("Mẫu B01-DN theo Phụ lục IV Thông tư 99/2025/TT-BTC, đã đối chiếu từng chỉ tiêu với bản trên Công báo "
              "(số 1577 + 1578 và 1579 + 1580, ngày 16/11/2025). Ngắn hạn, dài hạn, tiền bị hạn chế sử dụng theo phân loại "
              "gắn trên từng dòng bút toán; cuối kỳ cần chứng từ \"Phân loại lại kỳ hạn\" cho khoản dài hạn đến hạn. Chưa có "
              "cột Thuyết minh, chưa bù trừ số dư nội bộ khi tổng hợp với đơn vị trực thuộc. Số liệu tại ngày bất kỳ "
              "trình bày theo cách lập báo cáo năm."),
}


def F(sign, kind, acct, **opts):
    return (sign, kind, acct, opts)


NOT911 = {"not_contra": ["911"]}


def pos_c(acct, cls=None):
    """Số phát sinh Có trừ số phát sinh Nợ trong kỳ, bỏ các dòng kết chuyển sang TK 911."""
    o = {**NOT911, **_o(cls)}
    return [(1, "PC", acct, o), (-1, "PD", acct, o)]


def pos_d(acct, cls=None):
    o = {**NOT911, **_o(cls)}
    return [(1, "PD", acct, o), (-1, "PC", acct, o)]


B02_LINES = [
    L("01", "1. Doanh thu bán hàng và cung cấp dịch vụ", 1, [(1, "PC", "511", {**NOT911, "cls": [""]})]),
    L("02", "2. Các khoản giảm trừ doanh thu", 1, [(1, "PD", "521", {"not_contra": ["911", "511"]})]),
    L("10", "3. Doanh thu thuần về bán hàng và cung cấp dịch vụ (10 = 01 - 02)", 1, [(1, "L", "01"), (-1, "L", "02")], True),
    L("11", "4. Giá vốn hàng bán", 1, pos_d("632", [""])),
    L("20", "5. Lợi nhuận gộp về bán hàng và cung cấp dịch vụ (20 = 10 - 11)", 1, [(1, "L", "10"), (-1, "L", "11")], True),
    L("21", "6. Lãi/lỗ của hoạt động bán, thanh lý bất động sản đầu tư", 1,
      [(1, "PC", "511", {**NOT911, "cls": ["TL"]}), (-1, "PD", "632", {**NOT911, "cls": ["TL"]})],
      warn="Chỉ tiêu 21 lấy doanh thu (TK 511) trừ giá trị còn lại và chi phí (TK 632) của dòng bút toán đã gắn phân loại "
           "\"bán, thanh lý bất động sản đầu tư\"; các dòng này không tính vào chỉ tiêu 01, 11."),
    L("22", "7. Doanh thu hoạt động tài chính", 1, pos_c("515")),
    L("23", "8. Chi phí tài chính", 1, pos_d("635")),
    L("24", "- Trong đó: Chi phí đi vay", 2, pos_d("635", ["B"])),
    L("25", "9. Chi phí bán hàng", 1, pos_d("641")),
    L("26", "10. Chi phí quản lý doanh nghiệp", 1, pos_d("642")),
    L("30", "11. Lợi nhuận thuần từ hoạt động kinh doanh {30 = 20 + 21 + 22 - (23 + 25 + 26)}", 1,
      [(1, "L", "20"), (1, "L", "21"), (1, "L", "22"), (-1, "L", "23"), (-1, "L", "25"), (-1, "L", "26")], True),
    L("31", "12. Thu nhập khác", 1, pos_c("711")),
    L("32", "13. Chi phí khác", 1, pos_d("811")),
    L("40", "14. Lợi nhuận khác (40 = 31 - 32)", 1, [(1, "L", "31"), (-1, "L", "32")], True),
    L("50", "15. Tổng lợi nhuận kế toán trước thuế (50 = 30 + 40)", 1, [(1, "L", "30"), (1, "L", "40")], True),
    L("51", "16. Chi phí thuế TNDN hiện hành", 1, pos_d("8211")),
    L("52", "17. Chi phí thuế TNDN hoãn lại", 1, pos_d("8212")),
    L("60", "18. Lợi nhuận sau thuế thu nhập doanh nghiệp (60 = 50 - 51 - 52)", 1,
      [(1, "L", "50"), (-1, "L", "51"), (-1, "L", "52")], True),
    L("70", "19. Lãi cơ bản trên cổ phiếu (*)", 1,
      na="Chỉ áp dụng cho công ty cổ phần là doanh nghiệp độc lập. Nhập \"số cổ phiếu phổ thông bình quân gia quyền\" trong Cài đặt để tính; "
         "cách xác định lợi nhuận phân bổ cho cổ đông và số bình quân gia quyền theo Thông tư 21/2006/TT-BTC mà Thông tư 99 dẫn "
         "(chưa kiểm tra hiệu lực)."),
    L("71", "20. Lãi suy giảm trên cổ phiếu (*)", 1,
      na="Chỉ áp dụng cho công ty cổ phần là doanh nghiệp độc lập. Nhập \"số cổ phiếu dự kiến phát hành thêm\" trong Cài đặt để tính."),
]

B02 = {
    "form": "B02-DN",
    "title": "BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH",
    "kind": "flow",
    "lines": B02_LINES,
    "checks": [],
    "basis": ("Mẫu B02-DN theo Phụ lục IV Thông tư 99/2025/TT-BTC, đã đối chiếu từng chỉ tiêu với bản trên Công báo "
              "(số 1577 + 1578 và 1579 + 1580, 1581 + 1582). Số liệu là số phát sinh trong kỳ, loại trừ các bút toán kết chuyển "
              "sang TK 911 nên không phụ thuộc kỳ đã kết chuyển hay chưa. Chỉ tiêu 51 lấy TK 8211 (gồm 82111 và 82112). "
              "Chưa có cột Thuyết minh."),
}

# ---- Báo cáo lưu chuyển tiền tệ B03-DN theo phương pháp trực tiếp (cách phân loại dòng tiền: app/cashflow.py) ----
B03_LINES = [
    H("I. Lưu chuyển tiền từ hoạt động kinh doanh"),
    L("01", "1. Tiền thu từ bán hàng, cung cấp dịch vụ và doanh thu khác", 1),
    L("02", "2. Tiền chi trả cho người cung cấp hàng hóa, dịch vụ", 1),
    L("03", "3. Tiền chi trả cho người lao động", 1),
    L("04", "4. Chi phí đi vay đã trả", 1),
    L("05", "5. Thuế thu nhập doanh nghiệp đã nộp", 1),
    L("06", "6. Tiền thu khác từ hoạt động kinh doanh", 1),
    L("07", "7. Tiền chi khác cho hoạt động kinh doanh", 1),
    L("20", "Lưu chuyển tiền thuần từ hoạt động kinh doanh", 0, S("01", "02", "03", "04", "05", "06", "07"), True),
    H("II. Lưu chuyển tiền từ hoạt động đầu tư"),
    L("21", "1. Tiền chi để mua sắm, xây dựng TSCĐ và các tài sản dài hạn khác", 1),
    L("22", "2. Tiền thu từ thanh lý, nhượng bán TSCĐ và các tài sản dài hạn khác", 1),
    L("23", "3. Tiền chi cho vay, mua các công cụ nợ của đơn vị khác", 1),
    L("24", "4. Tiền thu hồi cho vay, bán lại các công cụ nợ của đơn vị khác", 1),
    L("25", "5. Tiền chi đầu tư góp vốn vào đơn vị khác", 1),
    L("26", "6. Tiền thu hồi đầu tư góp vốn vào đơn vị khác", 1),
    L("27", "7. Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia", 1),
    L("30", "Lưu chuyển tiền thuần từ hoạt động đầu tư", 0, S("21", "22", "23", "24", "25", "26", "27"), True),
    H("III. Lưu chuyển tiền từ hoạt động tài chính"),
    L("31", "1. Tiền thu từ phát hành cổ phiếu, nhận vốn góp của chủ sở hữu", 1),
    L("32", "2. Tiền trả lại vốn góp cho các chủ sở hữu, mua lại cổ phiếu đã phát hành", 1),
    L("33", "3. Tiền thu từ đi vay", 1),
    L("34", "4. Tiền trả nợ gốc vay", 1),
    L("35", "5. Tiền trả nợ gốc thuê tài chính", 1),
    L("36", "6. Cổ tức, lợi nhuận đã trả cho chủ sở hữu", 1),
    L("40", "Lưu chuyển tiền thuần từ hoạt động tài chính", 0, S("31", "32", "33", "34", "35", "36"), True),
    L("50", "Lưu chuyển tiền thuần trong kỳ (50 = 20 + 30 + 40)", 0, S("20", "30", "40"), True),
    L("60", "Tiền và tương đương tiền đầu kỳ", 0),
    L("61", "Ảnh hưởng của thay đổi tỷ giá hối đoái quy đổi ngoại tệ", 0),
    L("70", "Tiền và tương đương tiền cuối kỳ (70 = 50 + 60 + 61)", 0, S("50", "60", "61"), True),
]

FORMS = {"B01-DN": B01, "B02-DN": B02}
