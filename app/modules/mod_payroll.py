"""Lương, bảo hiểm và thuế thu nhập cá nhân (TNCN): danh mục người lao động, bảng lương tháng, ghi sổ, hồ sơ khai thuế.

Công cụ hỗ trợ tính toán và hạch toán, KHÔNG phải tư vấn pháp lý hay thuế. Mọi tham số pháp luật nằm trong bảng
payroll_params (có hiệu lực từ ngày, đến ngày, nguồn, trạng thái kiểm chứng); mã tính toán chỉ đọc bảng này.
Khối DEFAULT_PARAMS bên dưới là DỮ LIỆU KHỞI TẠO (nạp một lần cho mỗi doanh nghiệp, sau đó doanh nghiệp tự quản lý),
được kiểm chứng ngày 23/11/2026; số nào chưa đối chiếu được nguồn chính thống thì ghi trạng thái partial hoặc unverified.

Quy ước tính (số nguyên đồng, làm tròn nửa lên):
- Tỷ lệ lưu theo phần vạn (bps): 8 % = 800, 17,5 % = 1750. Số tiền = (cơ sở x bps + 5000) // 10000.
- Cơ sở đóng BHXH, BHYT = lương đóng bảo hiểm, kẹp giữa sàn và trần; BHTN kẹp theo trần riêng (lần lương tối thiểu vùng).
- Thuế biểu lũy tiến cộng dồn tử số của các bậc rồi làm tròn một lần.
- Tham số thuế tra theo ngày chi trả thu nhập; tham số bảo hiểm tra theo ngày đầu tháng của kỳ lương.
Tài khoản hạch toán theo Thông tư 99/2025/TT-BTC (TK 334; 3382, 3383, 3384, 3386; 3335).
"""
import datetime
import re
import sqlite3

from .. import audit as aud, db, ledger
from ..util import ApiError, need_date, need_int, need_str, now, today
from ..web import csv_response, need_body, quota, register_quota, route

ledger.register_vtype("payroll", "LG", "Lương và các khoản trích theo lương")

db.register_schema("""
CREATE TABLE IF NOT EXISTS payroll_params(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL,
  value INTEGER NOT NULL CHECK(value >= 0),
  valid_from TEXT NOT NULL, valid_to TEXT,
  source_doc TEXT NOT NULL, source_clause TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK(status IN ('verified','partial','unverified')),
  note TEXT NOT NULL DEFAULT '', checked_on TEXT NOT NULL DEFAULT '',
  UNIQUE(tenant_id, code, valid_from)
);
CREATE TABLE IF NOT EXISTS payroll_employees(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  partner_id INTEGER NOT NULL REFERENCES partners(id),
  tax_code TEXT NOT NULL DEFAULT '',
  dependents INTEGER NOT NULL DEFAULT 0 CHECK(dependents BETWEEN 0 AND 20),
  region INTEGER NOT NULL DEFAULT 1 CHECK(region BETWEEN 1 AND 4),
  salary INTEGER NOT NULL DEFAULT 0 CHECK(salary >= 0),
  insured_salary INTEGER NOT NULL DEFAULT 0 CHECK(insured_salary >= 0),
  join_date TEXT NOT NULL, leave_date TEXT,
  bhxh INTEGER NOT NULL DEFAULT 1, bhyt INTEGER NOT NULL DEFAULT 1, bhtn INTEGER NOT NULL DEFAULT 1,
  contract_type TEXT NOT NULL,
  resident INTEGER NOT NULL DEFAULT 1,
  claim_deduction INTEGER NOT NULL DEFAULT 1,
  cost_account TEXT NOT NULL DEFAULT '6421',
  object_code TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(tenant_id, partner_id)
);
CREATE TABLE IF NOT EXISTS payroll_sheets(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  month TEXT NOT NULL, pay_date TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  voucher_id INTEGER REFERENCES vouchers(id) ON DELETE SET NULL,
  posted_at TEXT,
  created_by INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(tenant_id, month)
);
CREATE TABLE IF NOT EXISTS payroll_lines(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  sheet_id INTEGER NOT NULL REFERENCES payroll_sheets(id) ON DELETE CASCADE,
  employee_id INTEGER NOT NULL REFERENCES payroll_employees(id),
  partner_id INTEGER NOT NULL,
  emp_code TEXT NOT NULL, emp_name TEXT NOT NULL, tax_code TEXT NOT NULL DEFAULT '',
  contract_type TEXT NOT NULL, resident INTEGER NOT NULL, tax_method TEXT NOT NULL,
  dependents INTEGER NOT NULL DEFAULT 0,
  salary INTEGER NOT NULL DEFAULT 0, allow_taxable INTEGER NOT NULL DEFAULT 0, allow_meal INTEGER NOT NULL DEFAULT 0,
  allow_exempt INTEGER NOT NULL DEFAULT 0, bonus INTEGER NOT NULL DEFAULT 0, other_deduction INTEGER NOT NULL DEFAULT 0,
  expense_account TEXT NOT NULL, object_code TEXT NOT NULL DEFAULT '',
  gross INTEGER NOT NULL DEFAULT 0, meal_excess INTEGER NOT NULL DEFAULT 0,
  taxable_income INTEGER NOT NULL DEFAULT 0, exempt_income INTEGER NOT NULL DEFAULT 0,
  base_si INTEGER NOT NULL DEFAULT 0, base_ui INTEGER NOT NULL DEFAULT 0,
  bhxh_e INTEGER NOT NULL DEFAULT 0, bhyt_e INTEGER NOT NULL DEFAULT 0, bhtn_e INTEGER NOT NULL DEFAULT 0,
  bhxh_er INTEGER NOT NULL DEFAULT 0, bhyt_er INTEGER NOT NULL DEFAULT 0, bhtn_er INTEGER NOT NULL DEFAULT 0,
  kpcd INTEGER NOT NULL DEFAULT 0,
  personal_ded INTEGER NOT NULL DEFAULT 0, dependent_ded INTEGER NOT NULL DEFAULT 0, other_ded INTEGER NOT NULL DEFAULT 0,
  tax_base INTEGER NOT NULL DEFAULT 0, tax INTEGER NOT NULL DEFAULT 0, net INTEGER NOT NULL DEFAULT 0,
  UNIQUE(sheet_id, employee_id)
);
CREATE INDEX IF NOT EXISTS ix_pr_lines_sheet ON payroll_lines(tenant_id, sheet_id);
CREATE INDEX IF NOT EXISTS ix_pr_sheets_pay ON payroll_sheets(tenant_id, pay_date);
""")
register_quota("payroll_employees", 20000)
register_quota("payroll_sheets", 1200)
register_quota("payroll_lines", 600000)
register_quota("payroll_params", 3000)

# ------------------------------------------------------------------ hằng số nghiệp vụ (không phải số pháp luật)
DISCLAIMER = ("Công cụ hỗ trợ tính toán và hạch toán, không phải tư vấn pháp lý hay thuế. Kế toán trưởng cần đối chiếu "
              "tham số với văn bản hiện hành trước khi ghi sổ, khấu trừ và kê khai.")
ACC_PAYABLE = "334"                                   # Phải trả người lao động
ACC_KPCD, ACC_BHXH, ACC_BHYT, ACC_BHTN = "3382", "3383", "3384", "3386"
ACC_TNCN = "3335"                                     # Thuế thu nhập cá nhân
COST_PREFIXES = ("622", "627", "641", "642")          # chi phí nhân công theo hướng dẫn TK 334, 338 của Thông tư 99/2025/TT-BTC
MAX_SHEET_LINES = 1000
MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}")
CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")
TAX_RE = re.compile(r"[0-9]{10}(-[0-9]{3})?|[0-9]{12}|[0-9]{13}")
URL_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#@!$&'()*+,;=%\[\]-]{3,500}")
STATUSES = {"verified": "Đã kiểm chứng", "partial": "Kiểm chứng một phần", "unverified": "Chưa kiểm chứng"}
CONTRACTS = {   # loại hợp đồng: (nhãn, phương pháp khấu trừ thuế của cá nhân cư trú)
    "indefinite": ("Hợp đồng lao động không xác định thời hạn", "progressive"),
    "fixed": ("Hợp đồng lao động xác định thời hạn từ 3 tháng trở lên", "progressive"),
    "short": ("Hợp đồng lao động dưới 3 tháng", "flat"),
    "probation": ("Hợp đồng thử việc", "flat"),
    "service": ("Hợp đồng dịch vụ, không ký hợp đồng lao động", "flat"),
}
METHOD_LABEL = {"progressive": "Biểu lũy tiến từng phần", "flat": "Khấu trừ theo thuế suất toàn phần",
                "nonresident": "Cá nhân không cư trú"}

# nhóm ngày áp dụng: tax = ngày chi trả thu nhập; si = ngày đầu tháng của kỳ lương; info = chỉ để tham khảo
CATALOG = {
    "tncn_personal_deduction": ("Giảm trừ gia cảnh cho bản thân (đồng/tháng)", "vnd", "tax"),
    "tncn_dependent_deduction": ("Giảm trừ cho mỗi người phụ thuộc (đồng/tháng)", "vnd", "tax"),
    "tncn_b1_limit": ("Biểu lũy tiến: bậc 1 đến (đồng/tháng)", "vnd", "tax"),
    "tncn_b2_limit": ("Biểu lũy tiến: bậc 2 đến (đồng/tháng)", "vnd", "tax"),
    "tncn_b3_limit": ("Biểu lũy tiến: bậc 3 đến (đồng/tháng)", "vnd", "tax"),
    "tncn_b4_limit": ("Biểu lũy tiến: bậc 4 đến (đồng/tháng)", "vnd", "tax"),
    "tncn_b1_rate": ("Biểu lũy tiến: thuế suất bậc 1 (phần vạn)", "bps", "tax"),
    "tncn_b2_rate": ("Biểu lũy tiến: thuế suất bậc 2 (phần vạn)", "bps", "tax"),
    "tncn_b3_rate": ("Biểu lũy tiến: thuế suất bậc 3 (phần vạn)", "bps", "tax"),
    "tncn_b4_rate": ("Biểu lũy tiến: thuế suất bậc 4 (phần vạn)", "bps", "tax"),
    "tncn_b5_rate": ("Biểu lũy tiến: thuế suất bậc 5, phần còn lại (phần vạn)", "bps", "tax"),
    "tncn_flat_rate": ("Khấu trừ toàn phần: cá nhân cư trú không ký HĐLĐ, HĐLĐ dưới 3 tháng (phần vạn)", "bps", "tax"),
    "tncn_flat_threshold": ("Khấu trừ toàn phần: mức chi trả mỗi lần từ (đồng)", "vnd", "tax"),
    "tncn_nonresident_rate": ("Thuế suất tiền lương, tiền công của cá nhân không cư trú (phần vạn)", "bps", "tax"),
    "tncn_meal_cap": ("Tiền ăn giữa ca, ăn trưa chi bằng tiền không tính thuế đến (đồng/người/tháng)", "vnd", "tax"),
    "tncn_resident_days": ("Ngưỡng cư trú: số ngày có mặt tại Việt Nam (chỉ tham khảo)", "days", "info"),
    "tncn_dependent_income_limit": ("Thu nhập bình quân tối đa của người phụ thuộc (đồng/tháng, chỉ tham khảo)", "vnd", "info"),
    "tncn_pension_cap": ("Giảm trừ hưu trí, bảo hiểm nhân thọ tối đa (đồng/tháng, chỉ tham khảo)", "vnd", "info"),
    "si_luong_co_so": ("Mức lương cơ sở (đồng/tháng)", "vnd", "si"),
    "si_ceiling_times_base": ("Trần lương đóng BHXH, BHYT (số lần lương cơ sở)", "times", "si"),
    "ui_ceiling_times_minwage": ("Trần lương đóng BHTN (số lần lương tối thiểu vùng)", "times", "si"),
    "si_floor_override": ("Sàn lương đóng BHXH, BHYT thay cho lương tối thiểu vùng (đồng; 0 = dùng lương tối thiểu vùng)", "vnd", "si"),
    "min_wage_1": ("Lương tối thiểu tháng vùng I (đồng)", "vnd", "si"),
    "min_wage_2": ("Lương tối thiểu tháng vùng II (đồng)", "vnd", "si"),
    "min_wage_3": ("Lương tối thiểu tháng vùng III (đồng)", "vnd", "si"),
    "min_wage_4": ("Lương tối thiểu tháng vùng IV (đồng)", "vnd", "si"),
    "bhxh_rate_emp": ("BHXH: tỷ lệ người lao động đóng (phần vạn)", "bps", "si"),
    "bhxh_rate_er_retire": ("BHXH: doanh nghiệp đóng quỹ hưu trí, tử tuất (phần vạn)", "bps", "si"),
    "bhxh_rate_er_sick": ("BHXH: doanh nghiệp đóng quỹ ốm đau, thai sản (phần vạn)", "bps", "si"),
    "bhxh_rate_er_tnld": ("BHXH: doanh nghiệp đóng quỹ tai nạn lao động, bệnh nghề nghiệp (phần vạn)", "bps", "si"),
    "bhyt_rate_emp": ("BHYT: tỷ lệ người lao động đóng (phần vạn)", "bps", "si"),
    "bhyt_rate_er": ("BHYT: tỷ lệ doanh nghiệp đóng (phần vạn)", "bps", "si"),
    "bhtn_rate_emp": ("BHTN: tỷ lệ người lao động đóng (phần vạn)", "bps", "si"),
    "bhtn_rate_er": ("BHTN: tỷ lệ doanh nghiệp đóng (phần vạn)", "bps", "si"),
    "kpcd_rate": ("Kinh phí công đoàn: tỷ lệ doanh nghiệp đóng trên quỹ lương đóng BHXH (phần vạn)", "bps", "si"),
}

# ------------------------------------------------------------------ DỮ LIỆU KHỞI TẠO tham số pháp luật (kiểm chứng ngày 23/11/2026)
CHECKED = "2026-11-23"
_CP = "https://xaydungchinhsach.chinhphu.vn/"
SOURCES = {
    "luat109": ("Luật Thuế thu nhập cá nhân số 109/2025/QH15 (biểu thuế)", _CP + "chi-tiet-bieu-thue-thu-nhap-ca-nhan-luy-tien-tung-phan-119260327091407544.htm"),
    "nq110": ("Nghị quyết 110/2025/UBTVQH15; Điều 10 Luật 109/2025/QH15 (giảm trừ gia cảnh)", _CP + "quy-dinh-giam-tru-gia-canh-119260703144038062.htm"),
    "nd253_kt": ("Nghị định 253/2026/NĐ-CP, Điều 50 (khấu trừ thuế)", _CP + "quy-dinh-moi-ve-khau-tru-thue-thu-nhap-ca-nhan-119260703150410707.htm"),
    "nd253_meta": ("Nghị định 253/2026/NĐ-CP (ban hành 30/06/2026, hiệu lực 01/07/2026)", "https://chinhphu.vn/?pageid=27160&docid=218684"),
    "meal": ("Nghị định 253/2026/NĐ-CP, Điều 8 khoản 2 (tiền ăn giữa ca); Công văn 2231/CST-TN", "https://luatvietnam.vn/tin-van-ban-moi/tu-01-7-2026-tien-an-giua-ca-khong-qua-12-trieu-dong-thang-khong-tinh-thue-tncn-186-111212-article.html"),
    "nonres": ("Luật 109/2025/QH15 và Nghị định 253/2026/NĐ-CP, Điều 64 (cá nhân không cư trú)", "https://luatvietnam.vn/thue-phi-le-phi/tu-01-7-2026-thue-tncn-tu-tien-luong-cua-ca-nhan-cu-tru-duoc-tinh-the-nao-565-110325-article.html"),
    "tt87": ("Thông tư 87/2026/TT-BTC, Điều 3 (người phụ thuộc)", "https://hatinh.gov.vn/vi/bai-viet/quy-dinh-moi-ve-thue-thu-nhap-ca-nhan"),
    "kpmg": ("Bản tin KPMG về Nghị định 253/2026/NĐ-CP và Thông tư 87/2026/TT-BTC", "https://kpmg.com/vn/vi/insights/2026/07/vietnam-issue-the-new-personal-income-tax-regulations.html"),
    "cs161": ("Nghị định 161/2026/NĐ-CP, Điều 3 (lương cơ sở, ban hành 15/5/2026)", "https://baochinhphu.vn/chinh-thuc-tang-luong-co-so-len-2530000-dong-thang-tu-01-7-2026-102260516214238878.htm"),
    "cs_bhxh": ("Cổng thông tin BHXH Việt Nam: mức lương cơ sở, mức trần đóng BHXH từ 01/7/2026", "https://baohiemxahoi.gov.vn/tintuc/Pages/hoat-dong-he-thong-bao-hiem-xa-hoi.aspx?ItemID=26780&CateID=52"),
    "mw293": ("Nghị định 293/2025/NĐ-CP (lương tối thiểu vùng từ 01/01/2026)", "https://baochinhphu.vn/tang-luong-toi-thieu-vung-tu-1-1-2026-102251110175033018.htm"),
    "mw399": ("Nghị định 399/2026/NĐ-CP (lương tối thiểu vùng từ 01/01/2027)", _CP + "nghi-dinh-so-399-2026-nd-cp-quy-dinh-muc-luong-toi-thieu-tu-01-01-2027-11926110315241276.htm"),
    "bhxh_rate": ("Luật BHXH 41/2024/QH15; Nghị định 158/2025/NĐ-CP (tỷ lệ đóng, theo Cổng BHXH Việt Nam)", "https://baohiemxahoi.gov.vn/tintuc/Pages/linh-vuc-bao-hiem-xa-hoi.aspx?ItemID=25677&CateID=168"),
    "bhyt_rate": ("Tỷ lệ đóng BHXH, BHYT, BHTN theo BHXH thành phố Hà Nội (bài ngày 08/9/2025)", "https://hanoi.baohiemxahoi.gov.vn/tintuc/Pages/chinh-sach-moi.aspx?CateID=0&ItemID=35560"),
    "bhtn": ("Luật Việc làm 74/2025/QH15 (Điều 33); Nghị định 374/2025/NĐ-CP", "https://hatinh.gov.vn/vi/bai-viet/quy-dinh-moi-ve-muc-dong-va-huong-bao-hiem-that-nghiep"),
    "bhtn_cap": ("Trần lương đóng BHTN 20 lần lương tối thiểu vùng (VnEconomy dẫn BHXH Hà Nội, 14/4/2026)", "https://vneconomy.vn/muc-dong-bao-hiem-that-nghiep-cao-nhat-nam-2026-len-den-hon-106-trieu-dong.htm"),
    "kpcd": ("Luật Công đoàn 50/2024/QH15, Điều 29 khoản 1 điểm b (theo bài của LuatVietnam)", "https://luatvietnam.vn/lao-dong-tien-luong/diem-moi-ve-luat-cong-doan-2024-562-100263-article.html"),
}
V, P_, U = "verified", "partial", "unverified"
# (mã, giá trị, từ ngày, đến ngày, nguồn, điều khoản, trạng thái, ghi chú)
DEFAULT_PARAMS = [
    ("tncn_personal_deduction", 15_500_000, "2026-01-01", None, "nq110", "Điều 1 Nghị quyết 110/2025/UBTVQH15", V,
     "186 triệu đồng/năm, áp dụng từ kỳ tính thuế 2026. Theo bài tổng hợp, lương tháng 12/2025 trả vào tháng 01/2026 có thể vẫn theo mức cũ (chưa kiểm chứng); mô-đun tra theo ngày chi trả."),
    ("tncn_dependent_deduction", 6_200_000, "2026-01-01", None, "nq110", "Điều 1 Nghị quyết 110/2025/UBTVQH15", V, "Mỗi người phụ thuộc đủ điều kiện."),
    ("tncn_b1_limit", 10_000_000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "Ngưỡng theo tháng bằng 1/12 ngưỡng năm (120, 360, 720, 1.200 triệu đồng/năm)."),
    ("tncn_b2_limit", 30_000_000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, ""),
    ("tncn_b3_limit", 60_000_000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, ""),
    ("tncn_b4_limit", 100_000_000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, ""),
    ("tncn_b1_rate", 500, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "5 %"),
    ("tncn_b2_rate", 1000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "10 %"),
    ("tncn_b3_rate", 2000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "20 %"),
    ("tncn_b4_rate", 3000, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "30 %"),
    ("tncn_b5_rate", 3500, "2026-01-01", None, "luat109", "Điều 9 Luật 109/2025/QH15", V, "35 %"),
    ("tncn_flat_rate", 1000, "2026-01-01", None, "nd253_kt", "Điều 50 khoản 2 Nghị định 253/2026/NĐ-CP", V,
     "10 %. Giai đoạn trước 01/7/2026 (Thông tư 111/2013/TT-BTC, đã được thay thế) chưa tra lại văn bản gốc."),
    ("tncn_flat_threshold", 2_000_000, "2026-01-01", "2026-06-30", "nd253_kt", "Mức cũ trước Nghị định 253/2026/NĐ-CP", P_,
     "Dẫn lại từ bài báo nêu ngưỡng trước đây là 2 triệu đồng mỗi lần; chưa đối chiếu văn bản cũ."),
    ("tncn_flat_threshold", 5_000_000, "2026-07-01", None, "nd253_kt", "Điều 50 khoản 2 Nghị định 253/2026/NĐ-CP", V,
     "Dưới ngưỡng chỉ khấu trừ khi cá nhân yêu cầu hoặc không có cam kết. Mô-đun chưa xử lý bản cam kết."),
    ("tncn_nonresident_rate", 2000, "2026-01-01", None, "nonres", "Luật 109/2025/QH15; Điều 64 Nghị định 253/2026/NĐ-CP", P_,
     "20 % trên tổng thu nhập phát sinh tại Việt Nam, không giảm trừ gia cảnh. Chỉ có nguồn thứ cấp; cần đối chiếu điều khoản gốc (Công báo)."),
    ("tncn_meal_cap", 730_000, "2026-01-01", "2026-06-30", "meal", "Mức cũ trước Nghị định 253/2026/NĐ-CP", P_,
     "Dẫn lại từ bài so sánh với mức mới (trước đây 730.000 đồng); chưa đối chiếu văn bản cũ."),
    ("tncn_meal_cap", 1_200_000, "2026-07-01", None, "meal", "Điều 8 khoản 2 điểm g Nghị định 253/2026/NĐ-CP (một nguồn ghi điểm k)", P_,
     "Phần chi bằng tiền vượt mức tính vào thu nhập chịu thuế; tổ chức bữa ăn trực tiếp, mua suất ăn hoặc cấp phiếu ăn thì không tính thuế (không nhập vào ô tiền ăn). Nhiều nguồn thứ cấp thống nhất, chưa có bản gốc dạng HTML."),
    ("tncn_resident_days", 183, "2026-01-01", None, "nd253_kt", "Luật 109/2025/QH15 (cá nhân cư trú); Điều 50 khoản 3 điểm c Nghị định 253/2026/NĐ-CP", P_,
     "Chỉ để tham khảo: mô-đun không tự xác định cư trú, người dùng đánh dấu từng người lao động."),
    ("tncn_dependent_income_limit", 1_000_000, "2026-01-01", "2026-06-30", "tt87", "Mức cũ trước Thông tư 87/2026/TT-BTC", P_, "Chỉ tham khảo."),
    ("tncn_dependent_income_limit", 3_000_000, "2026-07-01", None, "tt87", "Điều 3 Thông tư 87/2026/TT-BTC", V, "Chỉ tham khảo, người dùng tự chịu trách nhiệm hồ sơ người phụ thuộc."),
    ("tncn_pension_cap", 3_000_000, "2026-07-01", None, "kpmg", "Nghị định 253/2026/NĐ-CP (hưu trí bổ sung, hưu trí tự nguyện, bảo hiểm nhân thọ)", P_,
     "Chỉ tham khảo cho ô Khoản giảm trừ khác: mô-đun không tự kiểm tra trần."),
    ("si_luong_co_so", 2_340_000, "2026-01-01", "2026-06-30", "cs_bhxh", "Mức lương cơ sở trước 01/7/2026", P_, "Số liệu mức cũ lấy từ bài của Cổng BHXH Việt Nam; chưa đối chiếu số hiệu nghị định cũ."),
    ("si_luong_co_so", 2_530_000, "2026-07-01", None, "cs161", "Điều 3 Nghị định 161/2026/NĐ-CP", V, "Ban hành 15/5/2026, hiệu lực 01/7/2026."),
    ("si_ceiling_times_base", 20, "2026-01-01", None, "cs_bhxh", "Luật BHXH 41/2024/QH15 (20 lần mức tham chiếu, hiện bằng lương cơ sở)", V,
     "Trần 46,8 triệu đồng (trước 01/7/2026) và 50,6 triệu đồng (từ 01/7/2026); cùng căn cứ đóng BHYT bắt buộc."),
    ("ui_ceiling_times_minwage", 20, "2026-01-01", None, "bhtn_cap", "Luật Việc làm 74/2025/QH15 (tiền lương đóng BHTN cao nhất)", P_,
     "Chỉ có nguồn thứ cấp dẫn lời cơ quan BHXH; chưa đối chiếu điều khoản gốc."),
    ("si_floor_override", 0, "2026-01-01", None, "bhxh_rate", "Tùy chọn của doanh nghiệp", U,
     "0 = sàn là lương tối thiểu vùng (Cổng BHXH nêu mức không thấp hơn lương tối thiểu vùng đối với công việc giản đơn nhất). Một bài khác của Cổng BHXH nêu mức thấp nhất 2.530.000 đồng (bằng lương cơ sở) nhưng chưa nêu rõ đối tượng; cần xác nhận với cơ quan BHXH rồi nhập giá trị nếu khác."),
    ("min_wage_1", 5_310_000, "2026-01-01", "2026-12-31", "mw293", "Nghị định 293/2025/NĐ-CP", V, "Ban hành 10/11/2025, hiệu lực 01/01/2026."),
    ("min_wage_2", 4_730_000, "2026-01-01", "2026-12-31", "mw293", "Nghị định 293/2025/NĐ-CP", V, ""),
    ("min_wage_3", 4_140_000, "2026-01-01", "2026-12-31", "mw293", "Nghị định 293/2025/NĐ-CP", V, ""),
    ("min_wage_4", 3_700_000, "2026-01-01", "2026-12-31", "mw293", "Nghị định 293/2025/NĐ-CP", V, ""),
    ("min_wage_1", 5_700_000, "2027-01-01", None, "mw399", "Nghị định 399/2026/NĐ-CP", V, "Hiệu lực 01/01/2027, thay Nghị định 293/2025/NĐ-CP. Ngày ký chưa xác nhận từ bản gốc."),
    ("min_wage_2", 5_080_000, "2027-01-01", None, "mw399", "Nghị định 399/2026/NĐ-CP", V, ""),
    ("min_wage_3", 4_450_000, "2027-01-01", None, "mw399", "Nghị định 399/2026/NĐ-CP", V, ""),
    ("min_wage_4", 4_040_000, "2027-01-01", None, "mw399", "Nghị định 399/2026/NĐ-CP", V, ""),
    ("bhxh_rate_emp", 800, "2026-01-01", None, "bhxh_rate", "Luật BHXH 41/2024/QH15; Nghị định 158/2025/NĐ-CP", V, "8 % vào quỹ hưu trí và tử tuất."),
    ("bhxh_rate_er_retire", 1400, "2026-01-01", None, "bhxh_rate", "Luật BHXH 41/2024/QH15; Nghị định 158/2025/NĐ-CP", V, "14 %"),
    ("bhxh_rate_er_sick", 300, "2026-01-01", None, "bhxh_rate", "Luật BHXH 41/2024/QH15; Nghị định 158/2025/NĐ-CP", V, "3 %"),
    ("bhxh_rate_er_tnld", 50, "2026-01-01", None, "bhxh_rate", "Luật BHXH 41/2024/QH15; Nghị định 158/2025/NĐ-CP", V,
     "0,5 %. Chưa kiểm tra chính sách giảm mức đóng quỹ này (nếu có) trong kỳ."),
    ("bhyt_rate_emp", 150, "2026-01-01", None, "bhyt_rate", "Quy định về BHYT bắt buộc (theo bài của BHXH Hà Nội)", V, "1,5 %"),
    ("bhyt_rate_er", 300, "2026-01-01", None, "bhyt_rate", "Quy định về BHYT bắt buộc (theo bài của BHXH Hà Nội)", V, "3 %"),
    ("bhtn_rate_emp", 100, "2026-01-01", None, "bhtn", "Điều 33 khoản 1 Luật Việc làm 74/2025/QH15", V, "1 %"),
    ("bhtn_rate_er", 100, "2026-01-01", None, "bhtn", "Điều 33 khoản 1 Luật Việc làm 74/2025/QH15", V, "1 %"),
    ("kpcd_rate", 200, "2026-01-01", None, "kpcd", "Điều 29 khoản 1 điểm b Luật Công đoàn 50/2024/QH15", P_,
     "2 % quỹ tiền lương làm căn cứ đóng BHXH bắt buộc. Chưa kiểm tra nghị định hướng dẫn và trường hợp được giảm, tạm dừng đóng."),
]

# ------------------------------------------------------------------ tiện ích ngày, tiền
def month_first(m):
    return m + "-01"


def month_last(m):
    y, mo = int(m[:4]), int(m[5:])
    nxt = datetime.date(y + (mo == 12), mo % 12 + 1, 1)
    return (nxt - datetime.timedelta(days=1)).isoformat()


def month_shift(m, n):
    k = int(m[:4]) * 12 + int(m[5:]) - 1 + n
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


def need_month(v, field="Tháng"):
    if not isinstance(v, str) or not MONTH_RE.fullmatch(v) or not 2000 <= int(v[:4]) <= 2100 or not 1 <= int(v[5:]) <= 12:
        raise ApiError(400, f"{field} không hợp lệ (cần dạng YYYY-MM)")
    return v


def day_before(iso):
    return (datetime.date.fromisoformat(iso) - datetime.timedelta(days=1)).isoformat()


def fd(iso):
    return f"{iso[8:]}/{iso[5:7]}/{iso[:4]}"


def rate(amount, bps):
    """Làm tròn nửa lên: (số tiền x phần vạn) / 10000."""
    return (amount * bps + 5000) // 10000


def need_bool(v, label, default=None):
    if v is None and default is not None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    raise ApiError(400, f"{label} không hợp lệ (đúng hoặc sai)")


def need_money(v, label, hi=10**11):
    if v in (None, ""):
        return 0
    return need_int(v, label, 0, hi)


def _q_int(q, key, lo, hi, label, default=None):
    v = q.get(key)
    if v in (None, ""):
        if default is None:
            raise ApiError(400, f"Thiếu {label}")
        return default
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,6}", v):
        raise ApiError(400, f"{label} không hợp lệ")
    return need_int(int(v), label, lo, hi)


# ------------------------------------------------------------------ tham số pháp luật
class Params:
    """Bảng tham số của một doanh nghiệp, tra theo mã và ngày; ghi nhớ các dòng đã dùng để cảnh báo trạng thái kiểm chứng."""

    def __init__(self, conn, tid):
        self.rows = {}
        for r in conn.execute("SELECT * FROM payroll_params WHERE tenant_id=? ORDER BY code, valid_from", (tid,)):
            self.rows.setdefault(r["code"], []).append(dict(r))
        self.used = {}

    def row(self, code, on):
        for r in reversed(self.rows.get(code, [])):
            if r["valid_from"] <= on and (r["valid_to"] is None or on <= r["valid_to"]):
                self.used[r["id"]] = r
                return r
        label = CATALOG[code][0]
        raise ApiError(409, f"Chưa có tham số \"{label}\" hiệu lực tại ngày {fd(on)}. Hãy bổ sung ở trang Tham số lương.")

    def val(self, code, on):
        return self.row(code, on)["value"]

    def warnings(self):
        out = []
        for r in sorted(self.used.values(), key=lambda x: (x["code"], x["valid_from"])):
            if r["status"] != "verified":
                out.append({"code": r["code"], "label": CATALOG[r["code"]][0], "status": r["status"],
                            "status_label": STATUSES[r["status"]], "valid_from": r["valid_from"],
                            "source_doc": r["source_doc"]})
        return out


def _seed_rows(conn, tid):
    n = 0
    for code, value, vf, vt, src, clause, status, note in DEFAULT_PARAMS:
        doc, url = SOURCES[src]
        n += conn.execute(
            "INSERT OR IGNORE INTO payroll_params(tenant_id,code,value,valid_from,valid_to,source_doc,source_clause,source_url,"
            "status,note,checked_on) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (tid, code, value, vf, vt, doc, clause, url, status, note, CHECKED)).rowcount
    return n


def _ready(ctx):
    """Lần đầu truy cập, nạp tham số khởi tạo cho doanh nghiệp (một lần, có ghi nhật ký)."""
    c = ctx.conn
    if c.execute("SELECT 1 FROM payroll_params WHERE tenant_id=? LIMIT 1", (ctx.tid,)).fetchone():
        return
    with db.tx(c):
        if c.execute("SELECT 1 FROM payroll_params WHERE tenant_id=? LIMIT 1", (ctx.tid,)).fetchone():
            return
        n = _seed_rows(c, ctx.tid)
        aud.audit(c, ctx.tid, ctx.user, "payroll.params_seed", "payroll_params", "", f"{n} tham số khởi tạo")


def _param_value(unit, v, label):
    hi = {"vnd": 10**12, "bps": 10000, "times": 1000, "days": 366}[unit]
    lo = 1 if unit == "days" else 0
    return need_int(v, label, lo, hi)


def _param_out(r):
    d = dict(r)
    d["label"], d["unit"], d["group"] = CATALOG[r["code"]]
    d["status_label"] = STATUSES[r["status"]]
    return d


def _param_fields(b, partial=False):
    out = {}
    out["source_doc"] = need_str(b.get("source_doc"), "Nguồn (tên văn bản)", 300)
    out["source_clause"] = need_str(b.get("source_clause"), "Điều khoản", 300, False)
    url = need_str(b.get("source_url"), "Địa chỉ nguồn (URL)", 500, False)
    if url and not URL_RE.fullmatch(url):
        raise ApiError(400, "Địa chỉ nguồn phải bắt đầu bằng http:// hoặc https:// và chỉ gồm ký tự ASCII hợp lệ")
    out["source_url"] = url
    st = b.get("status")
    if not isinstance(st, str) or st not in STATUSES:
        raise ApiError(400, "Trạng thái kiểm chứng không hợp lệ (verified, partial hoặc unverified)")
    out["status"] = st
    out["note"] = need_str(b.get("note"), "Ghi chú", 600, False)
    return out


@route("GET", "/api/payroll/params", role="viewer")
def h_params(ctx, m, q, b):
    _ready(ctx)
    rows = [_param_out(r) for r in ctx.conn.execute(
        "SELECT * FROM payroll_params WHERE tenant_id=? ORDER BY code, valid_from", (ctx.tid,))]
    return {"rows": rows, "statuses": STATUSES, "disclaimer": DISCLAIMER, "as_of": today(),
            "contracts": {k: v[0] for k, v in CONTRACTS.items()}}


@route("POST", "/api/payroll/params", role="owner")
def h_param_create(ctx, m, q, b):
    b = need_body(b)
    _ready(ctx)
    code = b.get("code")
    if not isinstance(code, str) or code not in CATALOG:
        raise ApiError(400, "Mã tham số không hợp lệ")
    label, unit, _g = CATALOG[code]
    value = _param_value(unit, b.get("value"), label)
    vf = need_date(b.get("valid_from"), "Hiệu lực từ ngày")
    vt = need_date(b.get("valid_to"), "Hiệu lực đến ngày") if b.get("valid_to") else None
    if vt and vt < vf:
        raise ApiError(400, "Ngày hết hiệu lực phải sau hoặc bằng ngày bắt đầu")
    f = _param_fields(b)
    quota(ctx.conn, "payroll_params", ctx.tid, "tham số lương")
    with db.tx(ctx.conn):
        rows = [dict(r) for r in ctx.conn.execute(
            "SELECT * FROM payroll_params WHERE tenant_id=? AND code=? ORDER BY valid_from", (ctx.tid, code))]
        if any(r["valid_from"] == vf for r in rows):
            raise ApiError(409, "Đã có phiên bản tham số bắt đầu cùng ngày này, hãy sửa phiên bản đó")
        prev = [r for r in rows if r["valid_from"] < vf]
        nxt = [r for r in rows if r["valid_from"] > vf]
        if prev and (prev[-1]["valid_to"] is None or prev[-1]["valid_to"] >= vf):
            ctx.conn.execute("UPDATE payroll_params SET valid_to=? WHERE id=? AND tenant_id=?",
                             (day_before(vf), prev[-1]["id"], ctx.tid))
        if nxt and (vt is None or vt >= nxt[0]["valid_from"]):
            vt = day_before(nxt[0]["valid_from"])
        pid = ctx.conn.execute(
            "INSERT INTO payroll_params(tenant_id,code,value,valid_from,valid_to,source_doc,source_clause,source_url,status,note,"
            "checked_on) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ctx.tid, code, value, vf, vt, f["source_doc"], f["source_clause"], f["source_url"], f["status"], f["note"],
             today())).lastrowid
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.param_create", "payroll_param", pid, f"{code}; từ {vf}; {value}; {f['status']}")
    return {"id": pid}


@route("PUT", "/api/payroll/params/([0-9]{1,15})", role="owner")
def h_param_update(ctx, m, q, b):
    b = need_body(b)
    pid = int(m.group(1))
    f = _param_fields(b)
    with db.tx(ctx.conn):
        r = ctx.conn.execute("SELECT * FROM payroll_params WHERE id=? AND tenant_id=?", (pid, ctx.tid)).fetchone()
        if not r:
            raise ApiError(404, "Không tìm thấy tham số")
        label, unit, _g = CATALOG[r["code"]]
        value = _param_value(unit, b.get("value", r["value"]), label)
        vt = r["valid_to"]
        if "valid_to" in b:
            vt = need_date(b["valid_to"], "Hiệu lực đến ngày") if b["valid_to"] else None
        if vt and vt < r["valid_from"]:
            raise ApiError(400, "Ngày hết hiệu lực phải sau hoặc bằng ngày bắt đầu")
        nxt = ctx.conn.execute("SELECT MIN(valid_from) AS d FROM payroll_params WHERE tenant_id=? AND code=? AND valid_from>?",
                               (ctx.tid, r["code"], r["valid_from"])).fetchone()["d"]
        if nxt and (vt is None or vt >= nxt):
            raise ApiError(409, "Hiệu lực của phiên bản này chồng lên phiên bản sau")
        ctx.conn.execute(
            "UPDATE payroll_params SET value=?, valid_to=?, source_doc=?, source_clause=?, source_url=?, status=?, note=?,"
            " checked_on=? WHERE id=? AND tenant_id=?",
            (value, vt, f["source_doc"], f["source_clause"], f["source_url"], f["status"], f["note"], today(), pid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.param_update", "payroll_param", pid,
                  f"{r['code']}; từ {r['valid_from']}; {value}; {f['status']}")
    return {"ok": True}


@route("DELETE", "/api/payroll/params/([0-9]{1,15})", role="owner")
def h_param_delete(ctx, m, q, b):
    pid = int(m.group(1))
    with db.tx(ctx.conn):
        r = ctx.conn.execute("SELECT * FROM payroll_params WHERE id=? AND tenant_id=?", (pid, ctx.tid)).fetchone()
        if not r:
            raise ApiError(404, "Không tìm thấy tham số")
        rows = [dict(x) for x in ctx.conn.execute(
            "SELECT * FROM payroll_params WHERE tenant_id=? AND code=? ORDER BY valid_from", (ctx.tid, r["code"]))]
        if len(rows) < 2:
            raise ApiError(409, "Mỗi tham số phải còn ít nhất một phiên bản")
        ctx.conn.execute("DELETE FROM payroll_params WHERE id=? AND tenant_id=?", (pid, ctx.tid))
        prev = [x for x in rows if x["valid_from"] < r["valid_from"]]
        if r is not None and rows[-1]["id"] == pid and prev and prev[-1]["valid_to"] == day_before(r["valid_from"]):
            ctx.conn.execute("UPDATE payroll_params SET valid_to=? WHERE id=? AND tenant_id=?", (r["valid_to"], prev[-1]["id"], ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.param_delete", "payroll_param", pid, f"{r['code']}; từ {r['valid_from']}")
    return {"ok": True}


# ------------------------------------------------------------------ tính toán
def progressive_tax(base, brackets):
    """Thuế theo biểu lũy tiến từng phần. brackets: [(ngưỡng trên hoặc None, phần vạn), ...]; làm tròn nửa lên một lần."""
    num, lower = 0, 0
    for limit, bps in brackets:
        if base <= lower:
            break
        top = base if limit is None else min(base, limit)
        num += (top - lower) * bps
        if limit is None:
            break
        lower = limit
    return (num + 5000) // 10000


def _brackets(P, on):
    limits = [P.val(f"tncn_b{i}_limit", on) for i in range(1, 5)]
    if limits[0] <= 0 or any(a >= b for a, b in zip(limits, limits[1:])):
        raise ApiError(409, "Biểu thuế lũy tiến trong Tham số lương không hợp lệ (các ngưỡng phải tăng dần)")
    rates = [P.val(f"tncn_b{i}_rate", on) for i in range(1, 6)]
    return list(zip(limits + [None], rates))


def _method(emp):
    if not emp["resident"]:
        return "nonresident"
    return CONTRACTS[emp["contract_type"]][1]


INPUT_FIELDS = (("salary", "Lương"), ("allow_taxable", "Phụ cấp chịu thuế"), ("allow_meal", "Tiền ăn giữa ca chi bằng tiền"),
                ("allow_exempt", "Phụ cấp không chịu thuế khác"), ("bonus", "Thưởng"), ("other_deduction", "Khoản giảm trừ khác"))
RESULT_FIELDS = ("gross", "meal_excess", "taxable_income", "exempt_income", "base_si", "base_ui", "bhxh_e", "bhyt_e", "bhtn_e",
                 "bhxh_er", "bhyt_er", "bhtn_er", "kpcd", "personal_ded", "dependent_ded", "other_ded", "tax_base", "tax", "net")


def calc_line(emp, inp, P, month, pay_date):
    """Tính một dòng lương. emp: hồ sơ người lao động; inp: các khoản nhập; trả về dict kết quả (số nguyên đồng)."""
    si_on, tax_on = month_first(month), pay_date
    gross = sum(inp[k] for k, _ in INPUT_FIELDS if k not in ("other_deduction",))
    meal_cap = P.val("tncn_meal_cap", tax_on)
    meal_exempt = min(inp["allow_meal"], meal_cap)
    meal_excess = inp["allow_meal"] - meal_exempt
    taxable = inp["salary"] + inp["allow_taxable"] + inp["bonus"] + meal_excess
    exempt = inp["allow_exempt"] + meal_exempt
    insured = emp["insured_salary"]
    mw = P.val(f"min_wage_{emp['region']}", si_on)
    base_si = base_ui = 0
    if emp["bhxh"] or emp["bhyt"]:
        floor = P.val("si_floor_override", si_on) or mw
        cap = P.val("si_ceiling_times_base", si_on) * P.val("si_luong_co_so", si_on)
        base_si = min(max(insured, floor), cap)
    if emp["bhtn"]:
        base_ui = min(max(insured, mw), P.val("ui_ceiling_times_minwage", si_on) * mw)
    bhxh_e = rate(base_si, P.val("bhxh_rate_emp", si_on)) if emp["bhxh"] else 0
    bhyt_e = rate(base_si, P.val("bhyt_rate_emp", si_on)) if emp["bhyt"] else 0
    bhtn_e = rate(base_ui, P.val("bhtn_rate_emp", si_on)) if emp["bhtn"] else 0
    er_bhxh_bps = (P.val("bhxh_rate_er_retire", si_on) + P.val("bhxh_rate_er_sick", si_on) + P.val("bhxh_rate_er_tnld", si_on))
    bhxh_er = rate(base_si, er_bhxh_bps) if emp["bhxh"] else 0
    bhyt_er = rate(base_si, P.val("bhyt_rate_er", si_on)) if emp["bhyt"] else 0
    bhtn_er = rate(base_ui, P.val("bhtn_rate_er", si_on)) if emp["bhtn"] else 0
    kpcd = rate(base_si, P.val("kpcd_rate", si_on)) if emp["bhxh"] else 0
    method = _method(emp)
    personal = dependent = other = 0
    if method == "nonresident":
        tax_base = taxable
        tax = rate(taxable, P.val("tncn_nonresident_rate", tax_on))
    elif method == "flat":
        tax_base = taxable
        tax = rate(taxable, P.val("tncn_flat_rate", tax_on)) if taxable >= P.val("tncn_flat_threshold", tax_on) else 0
    else:
        if emp["claim_deduction"]:
            personal = P.val("tncn_personal_deduction", tax_on)
            dependent = emp["dependents"] * P.val("tncn_dependent_deduction", tax_on)
        other = inp["other_deduction"]
        tax_base = max(0, taxable - personal - dependent - bhxh_e - bhyt_e - bhtn_e - other)
        tax = progressive_tax(tax_base, _brackets(P, tax_on))
    net = gross - bhxh_e - bhyt_e - bhtn_e - tax
    return {"gross": gross, "meal_excess": meal_excess, "taxable_income": taxable, "exempt_income": exempt,
            "base_si": base_si, "base_ui": base_ui, "bhxh_e": bhxh_e, "bhyt_e": bhyt_e, "bhtn_e": bhtn_e,
            "bhxh_er": bhxh_er, "bhyt_er": bhyt_er, "bhtn_er": bhtn_er, "kpcd": kpcd,
            "personal_ded": personal, "dependent_ded": dependent, "other_ded": other if method == "progressive" else 0,
            "tax_base": tax_base, "tax": tax, "net": net, "tax_method": method}


# ------------------------------------------------------------------ người lao động
def _emp_out(r):
    d = {k: r[k] for k in ("id", "partner_id", "tax_code", "dependents", "region", "salary", "insured_salary", "join_date",
                           "leave_date", "contract_type", "cost_account", "object_code", "partner_code", "partner_name")}
    for k in ("bhxh", "bhyt", "bhtn", "resident", "claim_deduction"):
        d[k] = bool(r[k])
    d["contract_label"] = CONTRACTS[r["contract_type"]][0]
    return d


EMP_SQL = ("SELECT e.*, p.code AS partner_code, p.name AS partner_name FROM payroll_employees e"
           " JOIN partners p ON p.id=e.partner_id AND p.tenant_id=e.tenant_id WHERE e.tenant_id=?")


def _need_cost_account(conn, tid, code, label, cache=None):
    code = need_str(code, label, 10)
    if cache is not None and code in cache:
        return code
    if not re.fullmatch(r"[0-9]{3,10}", code) or not code.startswith(COST_PREFIXES):
        raise ApiError(400, f"{label}: chỉ dùng tài khoản chi phí nhân công thuộc nhóm 622, 627, 641, 642")
    a = conn.execute("SELECT postable, active FROM accounts WHERE tenant_id=? AND code=?", (tid, code)).fetchone()
    if not a:
        raise ApiError(400, f"{label}: tài khoản {code} không tồn tại")
    if not a["postable"]:
        raise ApiError(400, f"{label}: tài khoản {code} là tài khoản tổng hợp, hãy chọn tài khoản chi tiết (ví dụ 622, 6271, 6411, 6421)")
    if not a["active"]:
        raise ApiError(400, f"{label}: tài khoản {code} đã ngừng sử dụng")
    if cache is not None:
        cache.add(code)
    return code


def _emp_fields(ctx, b, current=None):
    c = ctx.conn
    g = lambda k, d=None: b.get(k, current[k] if current is not None and k in current.keys() else d)
    ct = g("contract_type", "indefinite")
    if not isinstance(ct, str) or ct not in CONTRACTS:
        raise ApiError(400, "Loại hợp đồng không hợp lệ")
    tax = need_str(g("tax_code", ""), "Mã số thuế cá nhân", 14, False)
    if tax and not TAX_RE.fullmatch(tax):
        raise ApiError(400, "Mã số thuế cá nhân không đúng định dạng (10 chữ số, 10 chữ số kèm 3 số phụ, hoặc số định danh 12 chữ số)")
    dep = need_int(g("dependents", 0), "Số người phụ thuộc", 0, 20)
    region = need_int(g("region", 1), "Vùng lương tối thiểu", 1, 4)
    salary = need_money(g("salary", 0), "Lương theo hợp đồng")
    insured = need_money(g("insured_salary", 0), "Lương đóng bảo hiểm")
    flags = {k: need_bool(g(k), lab, True) for k, lab in (("bhxh", "Tham gia BHXH"), ("bhyt", "Tham gia BHYT"), ("bhtn", "Tham gia BHTN"),
                                                           ("resident", "Cá nhân cư trú"), ("claim_deduction", "Tính giảm trừ gia cảnh tại đơn vị"))}
    if (flags["bhxh"] or flags["bhyt"] or flags["bhtn"]) and insured <= 0:
        raise ApiError(400, "Lương đóng bảo hiểm phải lớn hơn 0 khi người lao động tham gia bảo hiểm")
    join = need_date(g("join_date"), "Ngày vào")
    leave = g("leave_date")
    leave = need_date(leave, "Ngày nghỉ") if leave else None
    if leave and leave < join:
        raise ApiError(400, "Ngày nghỉ phải sau hoặc bằng ngày vào")
    cost = _need_cost_account(c, ctx.tid, g("cost_account", "6421"), "Tài khoản chi phí")
    obj = ledger.need_object(g("object_code", ""), "Mã đối tượng tập hợp chi phí")
    if tax and c.execute("SELECT 1 FROM payroll_employees WHERE tenant_id=? AND tax_code=? AND id<>?",
                         (ctx.tid, tax, current["id"] if current is not None else 0)).fetchone():
        raise ApiError(409, "Mã số thuế cá nhân đã được dùng cho người lao động khác")
    return dict(tax_code=tax, dependents=dep, region=region, salary=salary, insured_salary=insured, join_date=join,
                leave_date=leave, contract_type=ct, cost_account=cost, object_code=obj, **{k: int(v) for k, v in flags.items()})


def _new_partner(conn, tid, name, code, tax):
    quota(conn, "partners", tid, "đối tượng")
    code = need_str(code, "Mã nhân viên", 20, False)
    if code and not CODE_RE.fullmatch(code):
        raise ApiError(400, "Mã nhân viên chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang")
    if code and conn.execute("SELECT 1 FROM partners WHERE tenant_id=? AND code=?", (tid, code)).fetchone():
        raise ApiError(409, "Mã đối tượng đã tồn tại")
    if not code:
        while True:
            conn.execute("INSERT INTO counters(tenant_id,key,value) VALUES(?,?,1) ON CONFLICT(tenant_id,key) DO UPDATE SET value=value+1",
                         (tid, "PNV"))
            n = conn.execute("SELECT value FROM counters WHERE tenant_id=? AND key='PNV'", (tid,)).fetchone()["value"]
            code = f"NV{n:04d}"
            if not conn.execute("SELECT 1 FROM partners WHERE tenant_id=? AND code=?", (tid, code)).fetchone():
                break
    return conn.execute("INSERT INTO partners(tenant_id,code,name,kind,tax_code) VALUES(?,?,?,'employee',?)",
                        (tid, code, name, tax)).lastrowid, code


@route("GET", "/api/payroll/employees", role="accountant")
def h_employees(ctx, m, q, b):
    sql, args = EMP_SQL, [ctx.tid]
    if q.get("q"):
        sql += " AND (p.name LIKE ? ESCAPE '\\' OR p.code LIKE ? ESCAPE '\\' OR e.tax_code LIKE ? ESCAPE '\\')"
        args += [ledger._like(q["q"][:100])] * 3
    if q.get("active") == "1":
        sql += " AND (e.leave_date IS NULL OR e.leave_date >= ?)"
        args.append(today())
    return [_emp_out(r) for r in ctx.conn.execute(sql + " ORDER BY p.code LIMIT 5000", args)]


@route("POST", "/api/payroll/employees", role="accountant")
def h_employee_create(ctx, m, q, b):
    b = need_body(b)
    c = ctx.conn
    quota(c, "payroll_employees", ctx.tid, "người lao động")
    with db.tx(c):
        f = _emp_fields(ctx, b)
        pid = b.get("partner_id")
        if pid not in (None, ""):
            pid = need_int(pid, "Đối tượng", 1, 2**62)
            p = c.execute("SELECT kind, code FROM partners WHERE id=? AND tenant_id=?", (pid, ctx.tid)).fetchone()
            if not p:
                raise ApiError(400, "Đối tượng không tồn tại")
            if p["kind"] != "employee":
                raise ApiError(400, "Đối tượng phải thuộc loại Nhân viên")
            code = p["code"]
            if c.execute("SELECT 1 FROM payroll_employees WHERE tenant_id=? AND partner_id=?", (ctx.tid, pid)).fetchone():
                raise ApiError(409, "Đối tượng này đã có hồ sơ người lao động")
        else:
            name = need_str(b.get("name"), "Họ tên người lao động", 200)
            pid, code = _new_partner(c, ctx.tid, name, b.get("code"), f["tax_code"])
            aud.audit(c, ctx.tid, ctx.user, "partner.create", "partner", pid, code)
        ts = now()
        eid = c.execute(
            "INSERT INTO payroll_employees(tenant_id,partner_id,tax_code,dependents,region,salary,insured_salary,join_date,leave_date,"
            "bhxh,bhyt,bhtn,contract_type,resident,claim_deduction,cost_account,object_code,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ctx.tid, pid, f["tax_code"], f["dependents"], f["region"], f["salary"], f["insured_salary"], f["join_date"],
             f["leave_date"], f["bhxh"], f["bhyt"], f["bhtn"], f["contract_type"], f["resident"], f["claim_deduction"],
             f["cost_account"], f["object_code"], ts, ts)).lastrowid
        aud.audit(c, ctx.tid, ctx.user, "payroll.employee_create", "payroll_employee", eid, code)
    return {"id": eid, "partner_id": pid, "code": code}


@route("PUT", "/api/payroll/employees/([0-9]{1,15})", role="accountant")
def h_employee_update(ctx, m, q, b):
    b = need_body(b)
    eid = int(m.group(1))
    with db.tx(ctx.conn):
        cur = ctx.conn.execute("SELECT * FROM payroll_employees WHERE id=? AND tenant_id=?", (eid, ctx.tid)).fetchone()
        if not cur:
            raise ApiError(404, "Không tìm thấy người lao động")
        f = _emp_fields(ctx, b, cur)
        ctx.conn.execute(
            "UPDATE payroll_employees SET tax_code=?,dependents=?,region=?,salary=?,insured_salary=?,join_date=?,leave_date=?,bhxh=?,bhyt=?,"
            "bhtn=?,contract_type=?,resident=?,claim_deduction=?,cost_account=?,object_code=?,updated_at=? WHERE id=? AND tenant_id=?",
            (f["tax_code"], f["dependents"], f["region"], f["salary"], f["insured_salary"], f["join_date"], f["leave_date"], f["bhxh"],
             f["bhyt"], f["bhtn"], f["contract_type"], f["resident"], f["claim_deduction"], f["cost_account"], f["object_code"],
             now(), eid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.employee_update", "payroll_employee", eid, "")
    return {"ok": True}


# ------------------------------------------------------------------ bảng lương
def _employees_map(conn, tid):
    return {r["id"]: dict(r) for r in conn.execute(EMP_SQL, (tid,))}


def _parse_lines(conn, tid, month, raw, emps):
    """Kiểm tra các dòng nhập; trả về danh sách (hồ sơ người lao động, khoản nhập đã chuẩn hóa)."""
    if not isinstance(raw, list) or not raw:
        raise ApiError(400, "Bảng lương cần có ít nhất một người lao động")
    if len(raw) > MAX_SHEET_LINES:
        raise ApiError(400, f"Bảng lương có quá nhiều dòng (tối đa {MAX_SHEET_LINES})")
    first, last = month_first(month), month_last(month)
    seen, out, cache = set(), [], set()
    for i, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            raise ApiError(400, f"Dòng {i}: dữ liệu không hợp lệ")
        eid = need_int(r.get("employee_id"), f"Dòng {i}: người lao động", 1, 2**62)
        e = emps.get(eid)
        if e is None:
            raise ApiError(400, f"Dòng {i}: người lao động không tồn tại")
        if eid in seen:
            raise ApiError(400, f"Dòng {i}: {e['partner_name']} xuất hiện hai lần trong bảng lương")
        seen.add(eid)
        name = e["partner_name"]
        if e["join_date"] > last or (e["leave_date"] and e["leave_date"] < first):
            raise ApiError(400, f"Dòng {i}: {name} chưa vào hoặc đã nghỉ trước tháng {month[5:]}/{month[:4]} (xem ngày vào, ngày nghỉ)")
        inp = {k: need_money(r.get(k), f"Dòng {i}: {lab}") for k, lab in INPUT_FIELDS}
        if sum(inp[k] for k, _ in INPUT_FIELDS if k != "other_deduction") <= 0:
            raise ApiError(400, f"Dòng {i}: tổng thu nhập của {name} phải lớn hơn 0")
        inp["expense_account"] = _need_cost_account(conn, tid, r.get("expense_account") or e["cost_account"], f"Dòng {i}: tài khoản chi phí", cache)
        inp["object_code"] = ledger.need_object(r["object_code"] if "object_code" in r and r["object_code"] is not None else
                                                (r.get("object") if r.get("object") is not None else e["object_code"]), f"Dòng {i}")
        out.append((e, inp))
    return out


def _sheet_dates(b, month=None):
    month = need_month(b.get("month") if month is None else month, "Tháng lương")
    pay = b.get("pay_date")
    pay = need_date(pay, "Ngày chi trả") if pay else month_last(month)
    if not (month_first(month) <= pay <= month_last(month_shift(month, 3))):
        raise ApiError(400, "Ngày chi trả phải nằm trong tháng lương hoặc ba tháng sau đó")
    return month, pay


def compute_sheet(conn, tid, month, pay_date, raw_lines):
    P = Params(conn, tid)
    emps = _employees_map(conn, tid)
    parsed = _parse_lines(conn, tid, month, raw_lines, emps)
    lines = []
    for e, inp in parsed:
        res = calc_line(e, inp, P, month, pay_date)
        if res["net"] < 0:
            raise ApiError(400, f"Thực lĩnh của {e['partner_name']} âm sau khi khấu trừ, hãy kiểm tra các khoản nhập")
        lines.append({"employee_id": e["id"], "partner_id": e["partner_id"], "emp_code": e["partner_code"], "emp_name": e["partner_name"],
                      "tax_code": e["tax_code"], "contract_type": e["contract_type"], "resident": int(e["resident"]),
                      "dependents": e["dependents"] if e["claim_deduction"] else 0, **inp, **res})
    vlines = voucher_lines(month, lines)
    if len(vlines) > ledger.MAX_AUTO_ROWS:
        raise ApiError(400, f"Bảng lương tạo quá nhiều dòng bút toán ({len(vlines)}, tối đa {ledger.MAX_AUTO_ROWS})")
    return {"lines": lines, "totals": totals(lines), "journal": journal_summary(vlines), "voucher_lines": vlines,
            "warnings": P.warnings(), "disclaimer": DISCLAIMER}


def totals(lines):
    t = {k: sum(r[k] for r in lines) for k in RESULT_FIELDS + ("salary", "allow_taxable", "allow_meal", "allow_exempt", "bonus", "other_deduction")}
    t["count"] = len(lines)
    t["bhxh_er_total"] = t["bhxh_er"] + t["bhyt_er"] + t["bhtn_er"] + t["kpcd"]
    t["employee_insurance"] = t["bhxh_e"] + t["bhyt_e"] + t["bhtn_e"]
    t["cost_total"] = t["gross"] + t["bhxh_er_total"]
    return t


def voucher_lines(month, lines):
    """Bút toán chuẩn: Nợ chi phí / Có 334; trích phần doanh nghiệp Nợ chi phí / Có 338; khấu trừ Nợ 334 / Có 338, 3335."""
    mm = f"{month[5:]}/{month[:4]}"
    out = []
    for r in lines:
        out.append({"description": f"Lương, phụ cấp, thưởng tháng {mm} - {r['emp_name']}"[:500], "debit_account": r["expense_account"],
                    "credit_account": ACC_PAYABLE, "amount": r["gross"], "partner_id": r["partner_id"], "object": r["object_code"]})
    agg = {}
    for r in lines:
        for key, acct in (("bhxh_er", ACC_BHXH), ("bhyt_er", ACC_BHYT), ("bhtn_er", ACC_BHTN), ("kpcd", ACC_KPCD)):
            if r[key] > 0:
                k = (r["expense_account"], r["object_code"], acct)
                agg[k] = agg.get(k, 0) + r[key]
    names = {ACC_BHXH: "BHXH", ACC_BHYT: "BHYT", ACC_BHTN: "BHTN", ACC_KPCD: "kinh phí công đoàn"}
    for (exp, obj, acct), amt in sorted(agg.items()):
        out.append({"description": f"Trích {names[acct]} phần doanh nghiệp tháng {mm} (chi phí TK {exp})", "debit_account": exp,
                    "credit_account": acct, "amount": amt, "object": obj})
    for r in lines:
        for key, acct, lab in (("bhxh_e", ACC_BHXH, "BHXH"), ("bhyt_e", ACC_BHYT, "BHYT"), ("bhtn_e", ACC_BHTN, "BHTN"),
                               ("tax", ACC_TNCN, "thuế TNCN")):
            if r[key] > 0:
                out.append({"description": f"Khấu trừ {lab} tháng {mm} - {r['emp_name']}"[:500], "debit_account": ACC_PAYABLE,
                            "credit_account": acct, "amount": r[key], "partner_id": r["partner_id"], "object": r["object_code"]})
    return out


def journal_summary(vlines):
    """Gộp theo cặp tài khoản để hiển thị xem trước."""
    agg = {}
    for v in vlines:
        k = (v["debit_account"], v["credit_account"])
        agg[k] = agg.get(k, 0) + v["amount"]
    return [{"debit_account": d, "credit_account": c, "amount": a} for (d, c), a in sorted(agg.items())]


def _save_lines(conn, tid, sid, lines):
    conn.execute("DELETE FROM payroll_lines WHERE sheet_id=? AND tenant_id=?", (sid, tid))
    cols = (["tenant_id", "sheet_id", "employee_id", "partner_id", "emp_code", "emp_name", "tax_code", "contract_type", "resident",
             "tax_method", "dependents"] + [k for k, _ in INPUT_FIELDS] + ["expense_account", "object_code"] + list(RESULT_FIELDS))
    conn.executemany(f"INSERT INTO payroll_lines({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                     [tuple([tid, sid] + [r[k] for k in cols[2:]]) for r in lines])


def _sheet_row(conn, tid, sid):
    r = conn.execute(
        "SELECT s.*, v.no AS voucher_no, v.status AS voucher_status, v.total AS voucher_total FROM payroll_sheets s"
        " LEFT JOIN vouchers v ON v.id=s.voucher_id AND v.tenant_id=s.tenant_id WHERE s.id=? AND s.tenant_id=?", (sid, tid)).fetchone()
    if not r:
        raise ApiError(404, "Không tìm thấy bảng lương")
    return dict(r)


def _state(s):
    if s["voucher_id"] is None:
        return "draft"
    return "posted" if s["voucher_status"] == "posted" else "voucher_draft"


def _stored_lines(conn, tid, sid):
    return [dict(r) for r in conn.execute("SELECT * FROM payroll_lines WHERE sheet_id=? AND tenant_id=? ORDER BY emp_code, id", (sid, tid))]


def _sheet_out(s):
    d = {k: s[k] for k in ("id", "month", "pay_date", "note", "voucher_id", "voucher_no", "voucher_status", "voucher_total", "posted_at",
                           "created_at", "updated_at")}
    d["state"] = _state(s)
    return d


def _detail(conn, tid, sid):
    s = _sheet_row(conn, tid, sid)
    stored = _stored_lines(conn, tid, sid)
    out = {"sheet": _sheet_out(s), "disclaimer": DISCLAIMER, "error": None}
    if s["voucher_id"] is None:     # bản nháp: tính lại theo hồ sơ và tham số hiện hành để số liệu luôn mới
        raw = [{**{k: r[k] for k, _ in INPUT_FIELDS}, "employee_id": r["employee_id"], "expense_account": r["expense_account"],
                "object_code": r["object_code"]} for r in stored]
        try:
            res = compute_sheet(conn, tid, s["month"], s["pay_date"], raw)
            out.update(lines=res["lines"], totals=res["totals"], journal=res["journal"], warnings=res["warnings"])
            return out
        except ApiError as e:
            out["error"] = e.message
    vl = voucher_lines(s["month"], stored)
    out.update(lines=stored, totals=totals(stored), journal=journal_summary(vl), warnings=[])
    if s["voucher_id"] is not None:
        expected = sum(v["amount"] for v in vl)
        out["voucher_diff"] = (s["voucher_total"] or 0) - expected
    return out


def _sheet_payload(ctx, b, month=None):
    """Đọc phần chung của bản nháp (tháng, ngày chi trả, ghi chú, các dòng); prefill=true dựng dòng từ hồ sơ người lao động."""
    month, pay = _sheet_dates(b, month)
    note = need_str(b.get("note"), "Ghi chú", 300, False)
    raw = b.get("lines")
    if raw is None and b.get("prefill"):
        first, last = month_first(month), month_last(month)
        raw = [{"employee_id": e["id"], "salary": e["salary"]} for e in _employees_map(ctx.conn, ctx.tid).values()
               if e["salary"] > 0 and e["join_date"] <= last and not (e["leave_date"] and e["leave_date"] < first)]
        if not raw:
            raise ApiError(400, "Không có người lao động đang làm việc và có lương theo hợp đồng trong tháng này")
    return month, pay, note, raw


@route("GET", "/api/payroll/sheets", role="accountant")
def h_sheets(ctx, m, q, b):
    year = _q_int(q, "year", 2000, 2100, "Năm", int(today()[:4]))
    rows = ctx.conn.execute(
        "SELECT s.*, v.no AS voucher_no, v.status AS voucher_status, v.total AS voucher_total,"
        " (SELECT COUNT(*) FROM payroll_lines l WHERE l.sheet_id=s.id AND l.tenant_id=s.tenant_id) AS n,"
        " (SELECT COALESCE(SUM(gross),0) FROM payroll_lines l WHERE l.sheet_id=s.id AND l.tenant_id=s.tenant_id) AS gross,"
        " (SELECT COALESCE(SUM(bhxh_e+bhyt_e+bhtn_e),0) FROM payroll_lines l WHERE l.sheet_id=s.id AND l.tenant_id=s.tenant_id) AS insurance,"
        " (SELECT COALESCE(SUM(tax),0) FROM payroll_lines l WHERE l.sheet_id=s.id AND l.tenant_id=s.tenant_id) AS tax,"
        " (SELECT COALESCE(SUM(net),0) FROM payroll_lines l WHERE l.sheet_id=s.id AND l.tenant_id=s.tenant_id) AS net"
        " FROM payroll_sheets s LEFT JOIN vouchers v ON v.id=s.voucher_id AND v.tenant_id=s.tenant_id"
        " WHERE s.tenant_id=? AND s.month BETWEEN ? AND ? ORDER BY s.month DESC", (ctx.tid, f"{year}-01", f"{year}-12"))
    out = []
    for r in rows:
        d = _sheet_out(dict(r))
        d.update(count=r["n"], gross=r["gross"], insurance=r["insurance"], tax=r["tax"], net=r["net"])
        out.append(d)
    return {"year": year, "sheets": out}


@route("GET", "/api/payroll/sheets/([0-9]{1,15})", role="accountant")
def h_sheet_get(ctx, m, q, b):
    _ready(ctx)
    return _detail(ctx.conn, ctx.tid, int(m.group(1)))


@route("POST", "/api/payroll/preview", role="accountant")
def h_preview(ctx, m, q, b):
    b = need_body(b)
    _ready(ctx)
    month, pay, note, raw = _sheet_payload(ctx, b)
    res = compute_sheet(ctx.conn, ctx.tid, month, pay, raw)
    res.pop("voucher_lines")
    return {"month": month, "pay_date": pay, **res}


@route("POST", "/api/payroll/sheets", role="accountant")
def h_sheet_create(ctx, m, q, b):
    b = need_body(b)
    _ready(ctx)
    month, pay, note, raw = _sheet_payload(ctx, b)
    quota(ctx.conn, "payroll_sheets", ctx.tid, "bảng lương")
    quota(ctx.conn, "payroll_lines", ctx.tid, "dòng bảng lương")
    with db.tx(ctx.conn):
        if ctx.conn.execute("SELECT 1 FROM payroll_sheets WHERE tenant_id=? AND month=?", (ctx.tid, month)).fetchone():
            raise ApiError(409, f"Đã có bảng lương tháng {month[5:]}/{month[:4]}")
        res = compute_sheet(ctx.conn, ctx.tid, month, pay, raw)
        ts = now()
        sid = ctx.conn.execute(
            "INSERT INTO payroll_sheets(tenant_id,month,pay_date,note,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (ctx.tid, month, pay, note, ctx.user["id"], ts, ts)).lastrowid
        _save_lines(ctx.conn, ctx.tid, sid, res["lines"])
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.sheet_create", "payroll_sheet", sid,
                  f"{month}; {res['totals']['count']} người; tổng thu nhập {res['totals']['gross']}")
    return _detail(ctx.conn, ctx.tid, sid)


def _need_draft(s):
    if s["voucher_id"] is not None:
        raise ApiError(409, f"Bảng lương đã ghi sổ (chứng từ {s['voucher_no']}), hãy hủy ghi sổ trước khi sửa hoặc xóa")


@route("PUT", "/api/payroll/sheets/([0-9]{1,15})", role="accountant")
def h_sheet_update(ctx, m, q, b):
    b = need_body(b)
    _ready(ctx)
    sid = int(m.group(1))
    with db.tx(ctx.conn):
        s = _sheet_row(ctx.conn, ctx.tid, sid)
        _need_draft(s)
        month, pay, note, raw = _sheet_payload(ctx, {**b, "month": s["month"], "pay_date": b.get("pay_date") or s["pay_date"]}, s["month"])
        res = compute_sheet(ctx.conn, ctx.tid, month, pay, raw)
        ctx.conn.execute("UPDATE payroll_sheets SET pay_date=?, note=?, updated_at=? WHERE id=? AND tenant_id=?", (pay, note, now(), sid, ctx.tid))
        _save_lines(ctx.conn, ctx.tid, sid, res["lines"])
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.sheet_update", "payroll_sheet", sid,
                  f"{month}; {res['totals']['count']} người; tổng thu nhập {res['totals']['gross']}")
    return _detail(ctx.conn, ctx.tid, sid)


@route("DELETE", "/api/payroll/sheets/([0-9]{1,15})", role="accountant")
def h_sheet_delete(ctx, m, q, b):
    sid = int(m.group(1))
    with db.tx(ctx.conn):
        s = _sheet_row(ctx.conn, ctx.tid, sid)
        _need_draft(s)
        ctx.conn.execute("DELETE FROM payroll_sheets WHERE id=? AND tenant_id=?", (sid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.sheet_delete", "payroll_sheet", sid, s["month"])
    return {"ok": True}


@route("POST", "/api/payroll/sheets/([0-9]{1,15})/post", role="accountant")
def h_sheet_post(ctx, m, q, b):
    """Ghi sổ nguyên tử: tính lại theo hồ sơ và tham số hiện hành, lập chứng từ loại payroll (LG) đã ghi sổ, lưu số liệu chốt."""
    _ready(ctx)
    sid = int(m.group(1))
    with db.tx(ctx.conn):
        s = _sheet_row(ctx.conn, ctx.tid, sid)
        _need_draft(s)
        stored = _stored_lines(ctx.conn, ctx.tid, sid)
        raw = [{**{k: r[k] for k, _ in INPUT_FIELDS}, "employee_id": r["employee_id"], "expense_account": r["expense_account"],
                "object_code": r["object_code"]} for r in stored]
        res = compute_sheet(ctx.conn, ctx.tid, s["month"], s["pay_date"], raw)
        mm = f"{s['month'][5:]}/{s['month'][:4]}"
        vid = ledger.save_voucher_tx(ctx.conn, ctx.user, None, {
            "date": month_last(s["month"]), "description": f"Lương và các khoản trích theo lương tháng {mm}",
            "lines": res["voucher_lines"]}, vtype="payroll", post=True)
        _save_lines(ctx.conn, ctx.tid, sid, res["lines"])
        ts = now()
        ctx.conn.execute("UPDATE payroll_sheets SET voucher_id=?, posted_at=?, updated_at=? WHERE id=? AND tenant_id=?", (vid, ts, ts, sid, ctx.tid))
        t = res["totals"]
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.sheet_post", "payroll_sheet", sid,
                  f"{s['month']}; chứng từ {vid}; tổng thu nhập {t['gross']}; thuế TNCN {t['tax']}")
    return _detail(ctx.conn, ctx.tid, sid)


@route("POST", "/api/payroll/sheets/([0-9]{1,15})/unpost", role="accountant")
def h_sheet_unpost(ctx, m, q, b):
    sid = int(m.group(1))
    with db.tx(ctx.conn):
        s = _sheet_row(ctx.conn, ctx.tid, sid)
        if s["voucher_id"] is None:
            raise ApiError(409, "Bảng lương chưa ghi sổ")
        ledger.delete_voucher_tx(ctx.conn, ctx.user, s["voucher_id"])   # chặn nếu kỳ đã khóa sổ
        ctx.conn.execute("UPDATE payroll_sheets SET voucher_id=NULL, posted_at=NULL, updated_at=? WHERE id=? AND tenant_id=?", (now(), sid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "payroll.sheet_unpost", "payroll_sheet", sid, f"{s['month']}; chứng từ {s['voucher_no']}")
    return _detail(ctx.conn, ctx.tid, sid)


# ------------------------------------------------------------------ hồ sơ hỗ trợ kê khai thuế TNCN
GROUPS = (("progressive", "Cá nhân cư trú, khấu trừ theo biểu lũy tiến"),
          ("flat", "Cá nhân cư trú, khấu trừ theo thuế suất toàn phần (không ký hợp đồng lao động, dưới 3 tháng, thử việc)"),
          ("nonresident", "Cá nhân không cư trú"))
DETAIL_HEADER = ["Kỳ khai (tháng chi trả)", "Kỳ lương", "Mã nhân viên", "Họ tên", "Mã số thuế", "Cư trú", "Loại hợp đồng", "Phương pháp",
                 "Thu nhập chịu thuế", "Thu nhập không tính thuế", "Bảo hiểm bắt buộc khấu trừ", "Giảm trừ bản thân",
                 "Giảm trừ người phụ thuộc", "Giảm trừ khác", "Thu nhập tính thuế", "Thuế TNCN đã khấu trừ"]


def _tax_rows(conn, tid, m_from, m_to):
    return [dict(r) for r in conn.execute(
        "SELECT l.*, s.month AS sheet_month, s.pay_date, v.no AS voucher_no FROM payroll_lines l"
        " JOIN payroll_sheets s ON s.id=l.sheet_id AND s.tenant_id=l.tenant_id"
        " JOIN vouchers v ON v.id=s.voucher_id AND v.tenant_id=s.tenant_id"
        " WHERE l.tenant_id=? AND v.status='posted' AND substr(s.pay_date,1,7) BETWEEN ? AND ?"
        " ORDER BY s.pay_date, l.emp_code, l.id", (tid, m_from, m_to))]


def _ins(r):
    return r["bhxh_e"] + r["bhyt_e"] + r["bhtn_e"]


def _group_summary(rows):
    out = []
    for key, label in GROUPS:
        g = [r for r in rows if r["tax_method"] == key]
        out.append({"group": key, "label": label, "people": len({r["employee_id"] for r in g}),
                    "taxable_income": sum(r["taxable_income"] for r in g), "exempt_income": sum(r["exempt_income"] for r in g),
                    "insurance": sum(_ins(r) for r in g),
                    "family_deduction": sum(r["personal_ded"] + r["dependent_ded"] for r in g),
                    "other_deduction": sum(r["other_ded"] for r in g), "tax_base": sum(r["tax_base"] for r in g),
                    "tax": sum(r["tax"] for r in g)})
    return out


def _detail_row(r):
    return [r["pay_date"][:7], r["sheet_month"], r["emp_code"], r["emp_name"], r["tax_code"], "Cư trú" if r["resident"] else "Không cư trú",
            CONTRACTS[r["contract_type"]][0], METHOD_LABEL[r["tax_method"]], r["taxable_income"], r["exempt_income"], _ins(r),
            r["personal_ded"], r["dependent_ded"], r["other_ded"], r["tax_base"], r["tax"]]


@route("GET", "/api/payroll/tax/periodic", role="accountant")
def h_tax_periodic(ctx, m, q, b):
    """Số liệu tổng hợp khấu trừ thuế TNCN theo tháng hoặc quý (dữ liệu hỗ trợ tờ khai 05/KK-TNCN); theo tháng chi trả thu nhập."""
    year = _q_int(q, "year", 2000, 2100, "Năm", int(today()[:4]))
    if q.get("quarter"):
        qn = _q_int(q, "quarter", 1, 4, "Quý")
        m_from, m_to, label = f"{year}-{(qn - 1) * 3 + 1:02d}", f"{year}-{qn * 3:02d}", f"Quý {qn}/{year}"
    else:
        mo = _q_int(q, "month", 1, 12, "Tháng", int(today()[5:7]))
        m_from = m_to = f"{year}-{mo:02d}"
        label = f"Tháng {mo:02d}/{year}"
    rows = _tax_rows(ctx.conn, ctx.tid, m_from, m_to)
    if q.get("format") == "csv":
        if q.get("kind") == "summary":
            return csv_response(["Nhóm", "Số người", "Thu nhập chịu thuế", "Thu nhập không tính thuế", "Bảo hiểm bắt buộc khấu trừ",
                                 "Giảm trừ gia cảnh", "Giảm trừ khác", "Thu nhập tính thuế", "Thuế TNCN đã khấu trừ"],
                                [[g["label"], g["people"], g["taxable_income"], g["exempt_income"], g["insurance"], g["family_deduction"],
                                  g["other_deduction"], g["tax_base"], g["tax"]] for g in _group_summary(rows)],
                                f"tong-hop-khau-tru-tncn-{m_from}-{m_to}.csv")
        return csv_response(DETAIL_HEADER, [_detail_row(r) for r in rows], f"bang-ke-khau-tru-tncn-{m_from}-{m_to}.csv")
    months = sorted({r["pay_date"][:7] for r in rows})
    by_month = [{"month": mo, "people": len({r["employee_id"] for r in rows if r["pay_date"][:7] == mo}),
                 "taxable_income": sum(r["taxable_income"] for r in rows if r["pay_date"][:7] == mo),
                 "tax": sum(r["tax"] for r in rows if r["pay_date"][:7] == mo)} for mo in months]
    return {"label": label, "from": m_from, "to": m_to, "groups": _group_summary(rows), "by_month": by_month,
            "people": len({r["employee_id"] for r in rows}), "taxable_income": sum(r["taxable_income"] for r in rows),
            "exempt_income": sum(r["exempt_income"] for r in rows), "tax": sum(r["tax"] for r in rows),
            "rows": [dict(zip(("tax_month", "sheet_month", "emp_code", "emp_name", "tax_code", "resident_label", "contract_label",
                               "method_label", "taxable_income", "exempt_income", "insurance", "personal_ded", "dependent_ded",
                               "other_ded", "tax_base", "tax"), _detail_row(r))) for r in rows],
            "disclaimer": DISCLAIMER,
            "note": "Số liệu theo bảng lương đã ghi sổ, nhóm theo tháng chi trả thu nhập. Cột chỉ tiêu cụ thể của tờ khai 05/KK-TNCN "
                    "phải đối chiếu mẫu hiện hành (Thông tư 89/2026/TT-BTC, chưa kiểm chứng toàn văn)."}


@route("GET", "/api/payroll/tax/annual", role="accountant")
def h_tax_annual(ctx, m, q, b):
    """Số liệu theo năm cho tờ khai quyết toán 05/QTT-TNCN. Thuế quyết toán tính lại chỉ để tham khảo."""
    _ready(ctx)
    year = _q_int(q, "year", 2000, 2100, "Năm", int(today()[:4]))
    rows = _tax_rows(ctx.conn, ctx.tid, f"{year}-01", f"{year}-12")
    annual = []
    if rows:
        annual = [(None if lim is None else lim * 12, bps) for lim, bps in _brackets(Params(ctx.conn, ctx.tid), f"{year}-12-31")]
    people = {}
    for r in rows:
        p = people.setdefault(r["employee_id"], {
            "employee_id": r["employee_id"], "emp_code": r["emp_code"], "emp_name": r["emp_name"], "tax_code": r["tax_code"],
            "resident": bool(r["resident"]), "method": r["tax_method"], "months": set(), "taxable_income": 0, "exempt_income": 0,
            "insurance": 0, "personal_ded": 0, "dependent_ded": 0, "other_ded": 0, "tax_withheld": 0})
        p["months"].add(r["pay_date"][:7])
        p["taxable_income"] += r["taxable_income"]
        p["exempt_income"] += r["exempt_income"]
        p["insurance"] += _ins(r) if r["tax_method"] == "progressive" else 0
        p["personal_ded"] += r["personal_ded"]
        p["dependent_ded"] += r["dependent_ded"]
        p["other_ded"] += r["other_ded"]
        p["tax_withheld"] += r["tax"]
    out = []
    for p in sorted(people.values(), key=lambda x: x["emp_code"]):
        p["month_count"] = len(p.pop("months"))
        if p["method"] == "progressive":
            p["tax_base"] = max(0, p["taxable_income"] - p["insurance"] - p["personal_ded"] - p["dependent_ded"] - p["other_ded"])
            p["tax_recalc"] = progressive_tax(p["tax_base"], annual)
        else:
            p["tax_base"], p["tax_recalc"] = p["taxable_income"], p["tax_withheld"]
        p["difference"] = p["tax_recalc"] - p["tax_withheld"]
        out.append(p)
    if q.get("format") == "csv":
        return csv_response(
            ["Mã nhân viên", "Họ tên", "Mã số thuế", "Cư trú", "Phương pháp", "Số tháng có chi trả", "Thu nhập chịu thuế cả năm",
             "Thu nhập không tính thuế", "Bảo hiểm bắt buộc đã trừ", "Giảm trừ bản thân đã tính", "Giảm trừ người phụ thuộc đã tính",
             "Giảm trừ khác", "Thu nhập tính thuế cả năm", "Thuế đã khấu trừ trong năm", "Thuế tính lại theo năm (tham khảo)",
             "Chênh lệch (dương: nộp thêm, âm: được hoàn)"],
            [[p["emp_code"], p["emp_name"], p["tax_code"], "Cư trú" if p["resident"] else "Không cư trú", METHOD_LABEL[p["method"]],
              p["month_count"], p["taxable_income"], p["exempt_income"], p["insurance"], p["personal_ded"], p["dependent_ded"],
              p["other_ded"], p["tax_base"], p["tax_withheld"], p["tax_recalc"], p["difference"]] for p in out],
            f"quyet-toan-tncn-{year}.csv")
    return {"year": year, "people": out, "groups": _group_summary(rows), "tax_withheld": sum(p["tax_withheld"] for p in out),
            "disclaimer": DISCLAIMER,
            "note": "Thuế tính lại theo năm áp dụng biểu thuế năm (ngưỡng tháng nhân 12) trên tổng các khoản đã tính hàng tháng, giữ "
                    "nguyên giảm trừ đã tính; không tự bù giảm trừ cho các tháng chưa tính và không xét thu nhập ở nơi khác. "
                    "Chỉ để tham khảo, đối chiếu mẫu 05/QTT-TNCN hiện hành trước khi kê khai."}
