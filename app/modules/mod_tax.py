"""Hỗ trợ kê khai thuế giá trị gia tăng (mẫu 01/GTGT) và thuế thu nhập doanh nghiệp (tạm tính quý, quyết toán năm).

Đây là công cụ hỗ trợ lập dữ liệu từ sổ cái, KHÔNG thay thế tờ khai nộp qua cổng thuế điện tử và không phải tư vấn thuế.

Nguyên tắc thiết kế:
- Mọi số pháp luật (thuế suất, ngưỡng doanh thu, thời hạn chuyển lỗ, mốc ngày, ngày hạn nộp) nằm trong bảng tax_params có cột
  hiệu lực, nguồn (văn bản, điều khoản, URL) và trạng thái kiểm chứng; mã chỉ đọc bảng này (khối _SEED là dữ liệu khởi tạo duy nhất).
- Số liệu thuế GTGT lấy từ chứng từ Mua hàng, Bán hàng đã ghi sổ (theo từng dòng, làm tròn nửa lên như ledger.build) và đối chiếu với sổ cái.
- Chứng từ bù trừ cuối kỳ (loại 'tax') và chứng từ chi phí thuế TNDN được tạo lại nguyên tử trong một giao dịch ghi.
- Tiền là số nguyên đồng, làm tròn nửa lên.
"""
import calendar
import datetime
import json
import re

from .. import audit as aud
from .. import db, ledger, statements
from ..util import ApiError, need_int, need_str, now, today
from ..web import csv_response, need_body, quota, register_quota, route

DISCLAIMER = ("Công cụ hỗ trợ lập dữ liệu từ sổ cái, không thay thế tờ khai nộp qua cổng thuế điện tử và không phải tư vấn thuế. "
              "Người nộp thuế phải đối chiếu số liệu và quy định hiện hành trước khi nộp.")

MAX_DOCS = 100000               # số chứng từ Mua hàng hoặc Bán hàng tối đa xử lý trong một kỳ
MAX_INT = 10**13
SCOPES = ("Q1", "Q2", "Q3", "Q4", "Y")
VAT_ADJ = {   # khóa -> tên hiển thị; chỉ tiêu do người dùng nhập vì sổ cái không có dữ liệu
    "c32a": "[32a] Hàng hóa, dịch vụ bán ra không phải kê khai, tính thuế GTGT (giá trị)",
    "c32b": "[32b] Hàng hóa, dịch vụ không tính vào giá tính thuế GTGT (giá trị)",
    "c34a": "[34a] Hàng hóa, dịch vụ bán ra không thuộc phạm vi điều chỉnh của thuế GTGT (giá trị)",
    "c37": "[37] Điều chỉnh giảm thuế GTGT còn được khấu trừ của các kỳ trước",
    "c38": "[38] Điều chỉnh tăng thuế GTGT còn được khấu trừ của các kỳ trước",
    "c39a": "[39a] Thuế GTGT nhận bàn giao được khấu trừ (kỳ trước 01/07/2026: chỉ tiêu [39])",
    "c40b": "[40b] Thuế GTGT mua vào của dự án đầu tư được bù trừ với thuế phải nộp của hoạt động sản xuất kinh doanh",
    "c42": "[42] Thuế GTGT đề nghị hoàn",
    "nd25": "Thuế GTGT đầu vào không đủ điều kiện khấu trừ trong kỳ (trừ khỏi [25])",
}
CIT_ADJ_INT = {
    "b4": "[B4] Các khoản chi không được trừ khi xác định thu nhập chịu thuế",
    "b7": "[B7] Các khoản điều chỉnh làm tăng lợi nhuận trước thuế khác",
    "b12": "[B12] Các khoản điều chỉnh làm giảm lợi nhuận trước thuế khác",
    "c2": "[C2] Thu nhập miễn thuế",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS tax_params(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT NOT NULL DEFAULT '',
  value TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', form_line TEXT NOT NULL DEFAULT '',
  source_doc TEXT NOT NULL DEFAULT '', source_clause TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
  verify_status TEXT NOT NULL DEFAULT 'unverified' CHECK(verify_status IN ('verified','secondary','unverified')),
  verified_note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(tenant_id, code, valid_from)
);
CREATE TABLE IF NOT EXISTS tax_vat_adj(
  tenant_id INTEGER NOT NULL, period_key TEXT NOT NULL, data TEXT NOT NULL,
  updated_by INTEGER, updated_at TEXT NOT NULL, PRIMARY KEY(tenant_id, period_key)
);
CREATE TABLE IF NOT EXISTS tax_vat_offsets(
  tenant_id INTEGER NOT NULL, period_key TEXT NOT NULL, from_date TEXT NOT NULL, to_date TEXT NOT NULL,
  voucher_id INTEGER NOT NULL REFERENCES vouchers(id) ON DELETE CASCADE,
  amount INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(tenant_id, period_key)
);
CREATE INDEX IF NOT EXISTS ix_tax_vat_offsets_v ON tax_vat_offsets(voucher_id);
CREATE TABLE IF NOT EXISTS tax_cit_adj(
  tenant_id INTEGER NOT NULL, year INTEGER NOT NULL, scope TEXT NOT NULL, data TEXT NOT NULL,
  updated_by INTEGER, updated_at TEXT NOT NULL, PRIMARY KEY(tenant_id, year, scope)
);
CREATE TABLE IF NOT EXISTS tax_cit_bookings(
  tenant_id INTEGER NOT NULL, year INTEGER NOT NULL, scope TEXT NOT NULL,
  voucher_id INTEGER REFERENCES vouchers(id) ON DELETE CASCADE,
  amount INTEGER NOT NULL, tax_ytd INTEGER NOT NULL, loss_created INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, PRIMARY KEY(tenant_id, year, scope)
);
CREATE INDEX IF NOT EXISTS ix_tax_cit_bookings_v ON tax_cit_bookings(voucher_id);
CREATE TABLE IF NOT EXISTS tax_cit_losses(
  tenant_id INTEGER NOT NULL, loss_year INTEGER NOT NULL,
  amount INTEGER NOT NULL CHECK(amount > 0), used_prior INTEGER NOT NULL DEFAULT 0 CHECK(used_prior >= 0),
  note TEXT NOT NULL DEFAULT '', PRIMARY KEY(tenant_id, loss_year)
);
CREATE TABLE IF NOT EXISTS tax_cit_loss_use(
  tenant_id INTEGER NOT NULL, loss_year INTEGER NOT NULL, use_year INTEGER NOT NULL,
  amount INTEGER NOT NULL CHECK(amount > 0), PRIMARY KEY(tenant_id, loss_year, use_year)
);
""")
for _t, _n in (("tax_params", 500), ("tax_vat_adj", 2000), ("tax_vat_offsets", 2000), ("tax_cit_adj", 2000),
               ("tax_cit_bookings", 1000), ("tax_cit_losses", 200)):
    register_quota(_t, _n)

# ======================================================================================================
# BẢNG THAM SỐ PHÁP LÝ (dữ liệu khởi tạo). Trạng thái: verified = đã đọc văn bản trên trang chính thống của Chính phủ;
# secondary = đối chiếu từ nguồn thứ cấp (báo, hãng kiểm toán, nhà cung cấp phần mềm), chưa đọc bản gốc; unverified = chưa kiểm chứng.
# Ngày kiểm chứng: 23/11/2026. Các tệp PDF/DOC không được tải; URL của bản PDF ghi ở cột verified_note khi biết.
# ======================================================================================================
_URL_L48 = "https://cantho.gdt.gov.vn/wps/wcm/connect/CanTho/site/news/tdkn/37fbcf52-3eef-4773-a121-c97362fb30e1?presentationTemplate=Lib/pt_new_detail_print"
_URL_NQ204 = "https://xaydungchinhsach.chinhphu.vn/toan-van-nghi-quyet-so-204-2025-qh15-ve-giam-thue-gia-tri-gia-tang-119250628082120511.htm"
_URL_ND174 = "https://thuvienphapluat.vn/van-ban/Thue-Phi-Le-Phi/Nghi-dinh-174-2025-ND-CP-chinh-sach-giam-thue-gia-tri-gia-tang-theo-Nghi-quyet-204-2025-QH15-663151.aspx"
_URL_TT89 = "https://chinhphu.vn/?docid=218974&pageid=27160"
_URL_ND252 = "https://kpmg.com/vn/vi/insights/2026/07/decree-252-on-tax-administration.html"
_URL_ND373 = "https://dongthap.gov.vn/tin-tuc/chi-tiet?id=7360721"
_URL_ND181 = "https://einvoice.vn/tin-tuc/tu-01-07-2025-hoa-don-tu-5-trieu-dong-tro-len-chi-duoc-khau-tru-thue-gtgt-khi-thanh-toan-khong-dung-tien-mat"
_URL_L67 = "https://english.luatvietnam.vn/lawoncorporateincometaxno67-2025-qh15datedjune142025ofthenationalassembly-404386-doc1.html"
_URL_ND320 = "https://luatnguyen.vn/van-ban-phap-luat/nghi-dinh-320-2025-nd-cp-2666.html"
_URL_80PCT = "https://mva.vn/thoi-han-tam-nop-thue-tndn-2026-quy-2-quy-3-quy-4/"
_URL_NK = "https://amis.misa.vn/45398/bang-ke-hoa-don-chung-tu-hang-hoa-dich-vu-ban-ra/"
_URL_ND245 = "https://thuvienphapluat.vn/ma-so-thue/phap-luat-thue/han-nop-thue-moi-nam-2026-theo-nghi-dinh-2452026ndcp-227240.html"
_LUAT_QLT_OLD = "Luật Quản lý thuế 38/2019/QH15 (kiến thức nền, chưa tra lại trong phiên kiểm chứng)"


def _p(code, label, value, frm, to, doc, clause, url, status, note, line=""):
    return {"code": code, "label": label, "value": value, "valid_from": frm, "valid_to": to, "form_line": line,
            "source_doc": doc, "source_clause": clause, "source_url": url, "verify_status": status, "verified_note": note}


_SEED = [
    _p("vat_rate_0", "Thuế suất thuế GTGT 0 %", "0", "2025-07-01", "", "Luật Thuế GTGT 48/2024/QH15", "Điều 9 khoản 1", _URL_L48,
       "secondary", "Tóm tắt của Cục Thuế TP. Cần Thơ (gdt.gov.vn); bản PDF Công báo https://datafiles.chinhphu.vn/cpp/files/vbpq/2025/01/luat48.pdf chưa đọc.", "29"),
    _p("vat_rate_5", "Thuế suất thuế GTGT 5 %", "5", "2025-07-01", "", "Luật Thuế GTGT 48/2024/QH15", "Điều 9 khoản 2", _URL_L48,
       "secondary", "Như trên; danh mục hàng hóa, dịch vụ chịu 5 % chưa đối chiếu từng mặt hàng.", "30"),
    _p("vat_rate_10", "Thuế suất thuế GTGT 10 %", "10", "2025-07-01", "", "Luật Thuế GTGT 48/2024/QH15", "Điều 9 khoản 3", _URL_L48,
       "secondary", "Nghị quyết 204/2025/QH15 dẫn 'nhóm tại khoản 3 Điều 9' là nhóm được giảm xuống 8 %, suy ra khoản 3 là mức 10 %.", "32"),
    _p("vat_rate_8", "Thuế suất thuế GTGT 8 % (giảm 2 điểm phần trăm từ 10 %)", "8", "2025-07-01", "2026-12-31",
       "Nghị quyết 204/2025/QH15; Nghị định 174/2025/NĐ-CP", "Nghị quyết Điều 1 khoản 1 và Điều 2 (hiệu lực 01/07/2025 đến hết 31/12/2026)", _URL_NQ204,
       "verified", "Đọc bản tin toàn văn trên xaydungchinhsach.chinhphu.vn ngày 23/11/2026. Nhóm loại trừ (viễn thông, tài chính, ngân hàng, chứng khoán, "
       "bảo hiểm, bất động sản, sản phẩm kim loại, khai khoáng trừ than, hàng chịu thuế tiêu thụ đặc biệt trừ xăng) không kiểm tra được theo từng dòng. "
       "Nghị định 174/2025/NĐ-CP: " + _URL_ND174, "32"),
    _p("vat_standard_rate", "Thuế suất thuế GTGT phổ thông (mốc tính số thuế được giảm)", "10", "2025-07-01", "", "Luật Thuế GTGT 48/2024/QH15",
       "Điều 9 khoản 3", _URL_L48, "secondary", "Dùng để tính phần thuế được giảm thông tin trong phụ lục giảm thuế."),
    _p("vat_period_sales_max", "Ngưỡng tổng doanh thu năm trước liền kề để được khai thuế GTGT theo quý (đồng)", "50000000000", "2020-12-05", "2026-06-30",
       "Nghị định 126/2020/NĐ-CP Điều 9, sửa bởi Nghị định 373/2025/NĐ-CP (hiệu lực 14/02/2026)", "Điều 9", _URL_ND373, "secondary",
       "Cổng thông tin Đồng Tháp và các nguồn thứ cấp thống nhất ngưỡng 50 tỷ đồng; chưa đọc văn bản gốc."),
    _p("vat_period_sales_max", "Ngưỡng tổng doanh thu năm trước liền kề để được khai thuế GTGT theo quý (đồng)", "50000000000", "2026-07-01", "",
       "Nghị định 252/2026/NĐ-CP (hướng dẫn Luật Quản lý thuế 108/2025/QH15)", "Chưa xác định số điều", _URL_ND252, "unverified",
       "Nhiều nguồn thứ cấp nêu ngưỡng 50 tỷ đồng nhưng bản KPMG không nêu; cần đối chiếu Nghị định 252/2026/NĐ-CP và Thông tư 89/2026/TT-BTC (Điều 19 theo một nguồn)."),
    _p("vat_file_day_month", "Hạn nộp hồ sơ khai thuế GTGT theo tháng: ngày thứ mấy của tháng sau", "20", "2020-07-01", "2026-06-30",
       _LUAT_QLT_OLD, "Điều 44", "", "unverified", "Chưa tra lại văn bản gốc trong phiên kiểm chứng."),
    _p("vat_file_day_month", "Hạn nộp hồ sơ khai thuế GTGT theo tháng: ngày thứ mấy của tháng sau", "20", "2026-07-01", "",
       "Nghị định 252/2026/NĐ-CP", "Điều 10", _URL_ND252, "secondary",
       "Nhiều nguồn thứ cấp nêu Điều 10 là ngày thứ 20 của tháng sau; bản tóm tắt KPMG không nêu mốc này. Nếu hạn rơi vào ngày nghỉ thì chuyển sang ngày làm việc kế tiếp (khoản 7 Điều 3 theo nguồn thứ cấp); công cụ chỉ xét thứ Bảy, Chủ nhật, không xét ngày lễ."),
    _p("vat_file_rule_quarter", "Hạn nộp hồ sơ khai thuế GTGT theo quý", "eom_first_month_next_quarter", "2020-07-01", "2026-06-30",
       _LUAT_QLT_OLD, "Điều 44", "", "unverified", "Quy tắc: ngày cuối cùng của tháng đầu quý sau."),
    _p("vat_file_rule_quarter", "Hạn nộp hồ sơ khai thuế GTGT theo quý", "eom_first_month_next_quarter", "2026-07-01", "",
       "Nghị định 252/2026/NĐ-CP", "Điều 10", _URL_ND252, "secondary",
       "Quy tắc: ngày cuối cùng của tháng đầu quý sau (nguồn thứ cấp, ví dụ hạn quý 2/2026 là 31/07/2026)."),
    _p("vat_cashless_threshold", "Ngưỡng giá trị hóa đơn mua vào (đã gồm thuế) phải có chứng từ thanh toán không dùng tiền mặt để khấu trừ (đồng)", "5000000",
       "2025-07-01", "", "Nghị định 181/2025/NĐ-CP", "Điều 26", _URL_ND181, "secondary",
       "Các nguồn thứ cấp thống nhất Điều 26 Nghị định 181/2025/NĐ-CP; một nguồn dẫn số hiệu khác cho trường hợp trả chậm, chưa đối chiếu."),
    _p("vat_form_new_from", "Ngày bắt đầu áp dụng mẫu 01/GTGT theo Thông tư 89/2026/TT-BTC (kỳ có ngày đầu kỳ từ ngày này)", "2026-07-01", "2026-07-01", "",
       "Thông tư 89/2026/TT-BTC (ký 30/06/2026, hiệu lực 01/07/2026)", "Phụ lục I; kỳ tháng 07/2026 và quý 3/2026 trở đi", _URL_TT89, "secondary",
       "Ngày ký, hiệu lực và trích yếu đọc trên chinhphu.vn (bản gốc chỉ có PDF https://datafiles.chinhphu.vn/cpp/files/vbpq/2026/7/89-btc.signed.pdf, bản đính chính "
       "https://datafiles.chinhphu.vn/cpp/files/vbpq/2026/9/dinh-chinh-tt-89-2026-btc.signed.pdf, chưa đọc). Nội dung mẫu lấy từ asp.misa.vn và ketoanthienung.net."),
    _p("invoice_listing_required", "Bảng kê hóa đơn bán ra, mua vào có bắt buộc nộp kèm hồ sơ khai thuế GTGT không", "no", "2015-01-01", "",
       "Luật 71/2014/QH13 (theo nguồn thứ cấp); Thông tư 89/2026/TT-BTC không có mẫu 01-1/GTGT", "Không xác định", _URL_NK, "secondary",
       "Mẫu 01-2/GTGT hiện hành là phụ lục phân bổ thuế thủy điện, không còn là bảng kê mua vào (asp.misa.vn, einvoice.vn). Bảng kê của công cụ là bản đối chiếu nội bộ theo bố cục mẫu cũ, chưa kiểm chứng bố cục."),
    _p("cit_rate_standard", "Thuế suất thuế TNDN phổ thông (%)", "20", "2025-01-01", "", "Luật Thuế TNDN 67/2025/QH15", "Điều 10 khoản 1", _URL_L67,
       "secondary", "Bản dịch tiếng Anh trên english.luatvietnam.vn và nhiều nguồn tiếng Việt; hiệu lực 01/10/2025, áp dụng từ kỳ tính thuế 2025 (Điều 19 khoản 1)."),
    _p("cit_tier1_max_turnover", "Ngưỡng tổng doanh thu năm tối đa để áp dụng thuế suất bậc 1 (đồng)", "3000000000", "2025-01-01", "",
       "Luật Thuế TNDN 67/2025/QH15", "Điều 10 khoản 2", _URL_L67, "secondary", "Doanh thu không quá 3 tỷ đồng."),
    _p("cit_tier1_rate", "Thuế suất thuế TNDN bậc 1 (%)", "15", "2025-01-01", "", "Luật Thuế TNDN 67/2025/QH15", "Điều 10 khoản 2", _URL_L67,
       "secondary", "Doanh nghiệp là công ty con hoặc có quan hệ liên kết có thể bị loại trừ (Nghị định 320/2025/NĐ-CP Điều 11 khoản 4 điểm c)."),
    _p("cit_tier2_max_turnover", "Ngưỡng tổng doanh thu năm tối đa để áp dụng thuế suất bậc 2 (đồng)", "50000000000", "2025-01-01", "",
       "Luật Thuế TNDN 67/2025/QH15", "Điều 10 khoản 3", _URL_L67, "secondary", "Doanh thu trên 3 tỷ đến không quá 50 tỷ đồng."),
    _p("cit_tier2_rate", "Thuế suất thuế TNDN bậc 2 (%)", "17", "2025-01-01", "", "Luật Thuế TNDN 67/2025/QH15", "Điều 10 khoản 3", _URL_L67,
       "secondary", "Doanh thu năm trước liền kề là căn cứ (Điều 10; Nghị định 320/2025/NĐ-CP Điều 11 khoản 4)."),
    _p("cit_turnover_basis", "Cách tính tổng doanh thu xét ngưỡng: net = đã trừ giảm trừ doanh thu; gross = chưa trừ", "net", "2025-01-01", "",
       "Nghị định 320/2025/NĐ-CP", "Điều 11 khoản 4", _URL_ND320, "secondary",
       "Toàn văn đăng lại trên luatnguyen.vn ghi doanh thu bán hàng, cung cấp dịch vụ 'không bao gồm các khoản giảm trừ doanh thu' cộng doanh thu tài chính và thu nhập khác; "
       "báo Pháp luật đồng thuận, xcyber.vn và einvoice.vn diễn giải ngược lại. Cần đối chiếu PDF Công báo."),
    _p("cit_loss_carry_years", "Thời gian chuyển lỗ tối đa (năm liên tục kể từ năm sau năm phát sinh lỗ)", "5", "2025-01-01", "",
       "Luật Thuế TNDN 67/2025/QH15; Nghị định 320/2025/NĐ-CP", "Luật Điều 16 khoản 1; Nghị định Điều 7 khoản 2", _URL_ND320, "secondary",
       "Câu chữ khoản 2 Điều 7 Nghị định 320/2025/NĐ-CP đọc trên luatnguyen.vn; Luật 67/2025/QH15 đọc bản dịch english.luatvietnam.vn."),
    _p("cit_provisional_deadline_rule", "Hạn tạm nộp thuế TNDN theo quý", "eom_first_month_next_quarter", "2026-07-01", "",
       "Nghị định 252/2026/NĐ-CP", "Chưa xác định số điều", _URL_ND252, "secondary",
       "KPMG Việt Nam: chậm nhất ngày cuối cùng của tháng đầu của quý tiếp theo quý phát sinh nghĩa vụ; không phải nộp tờ khai tạm tính, người nộp thuế tự xác định số tạm nộp."),
    _p("cit_final_deadline_month", "Hạn nộp hồ sơ quyết toán thuế TNDN: ngày cuối cùng của tháng thứ mấy kể từ ngày kết thúc năm (năm dương lịch)", "3",
       "2020-07-01", "2026-06-30", _LUAT_QLT_OLD, "Điều 44", "", "unverified", "Chưa tra lại văn bản gốc trong phiên kiểm chứng."),
    _p("cit_final_deadline_month", "Hạn nộp hồ sơ quyết toán thuế TNDN: ngày cuối cùng của tháng thứ mấy kể từ ngày kết thúc năm (năm dương lịch)", "3",
       "2026-07-01", "", "Nghị định 252/2026/NĐ-CP", "Điều 10 khoản 5 điểm a", _URL_ND252, "unverified",
       "Các nguồn thứ cấp diễn đạt khác nhau (90 ngày hoặc ngày cuối cùng của tháng thứ ba); với năm dương lịch cả hai cùng là 31/03 năm sau. Năm tài chính khác năm dương lịch chưa hỗ trợ."),
    _p("cit_provisional_min_pct", "Tổng thuế TNDN đã tạm nộp của 4 quý tối thiểu so với số quyết toán (%)", "80", "2026-07-01", "",
       "Luật Quản lý thuế 108/2025/QH15 và Nghị định 252/2026/NĐ-CP (theo nguồn thứ cấp)", "Chưa xác định số điều", _URL_80PCT, "unverified",
       "Chỉ dùng để cảnh báo, không tính tiền chậm nộp."),
    _p("info_payment_extension", "Thông tin: gia hạn nộp thuế năm 2026 (không áp dụng tự động trong công cụ)",
       "Nghị định 245/2026/NĐ-CP (27/06/2026) gia hạn nộp thuế GTGT, TNDN, TNCN và tiền thuê đất cho nhóm đối tượng nhất định; điều kiện, thủ tục do người nộp thuế tự xác định",
       "2026-06-27", "2026-12-30", "Nghị định 245/2026/NĐ-CP (theo nguồn thứ cấp)", "Điều 1, Điều 2, Phụ lục I", _URL_ND245, "unverified",
       "Chưa đọc văn bản gốc; một nguồn nêu văn bản đề nghị gửi sau 02/11/2026 không được áp dụng."),
]


class Params:
    """Tham số pháp lý của một doanh nghiệp: bản của doanh nghiệp nếu đã có, bổ sung bằng dữ liệu khởi tạo cho mã còn thiếu."""

    def __init__(self, conn, tid):
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM tax_params WHERE tenant_id=? ORDER BY code, valid_from", (tid,))]
        have = {r["code"] for r in rows}
        self.custom = bool(rows)
        self.rows = rows + [dict(s, tenant_id=tid) for s in _SEED if s["code"] not in have]

    def at(self, code, on):
        best = None
        for r in self.rows:
            if r["code"] != code or r["valid_from"] > on or (r["valid_to"] and on > r["valid_to"]):
                continue
            if best is None or r["valid_from"] > best["valid_from"]:
                best = r
        return best

    def text(self, code, on):
        r = self.at(code, on)
        return r["value"] if r else None

    def num(self, code, on):
        r = self.at(code, on)
        if r is None:
            raise ApiError(409, f"Bảng tham số thuế chưa có '{code}' hiệu lực tại ngày {on}. Hãy bổ sung ở trang Tham số pháp lý.")
        try:
            return int(r["value"])
        except ValueError:
            raise ApiError(409, f"Tham số '{code}' không phải số nguyên")

    def vat_rates(self, on):
        """{thuế suất: dòng tham số} có hiệu lực tại ngày `on`."""
        out = {}
        for r in self.rows:
            if r["code"].startswith("vat_rate_") and r["valid_from"] <= on and (not r["valid_to"] or on <= r["valid_to"]):
                try:
                    out[int(r["value"])] = r
                except ValueError:
                    continue
        return out

    def min_from(self, prefix):
        return min((r["valid_from"] for r in self.rows if r["code"].startswith(prefix)), default="0000-01-01")


# ------------------------------------------------------------------------------------------------ tiện ích
_ASCII_INT = re.compile(r"[0-9]{1,6}")
_MONEY = re.compile(r"[0-9]{1,15}")


def _q_int(v, field, lo, hi):
    if not isinstance(v, str) or not _ASCII_INT.fullmatch(v):
        raise ApiError(400, f"{field} không hợp lệ")
    n = int(v)
    if n < lo or n > hi:
        raise ApiError(400, f"{field} phải từ {lo} đến {hi}")
    return n


def _half_up(num, den):
    return (num * 2 + den) // (den * 2) if num >= 0 else -((-num * 2 + den) // (den * 2))


def _tax_rate_amount(amount, pct):
    return _half_up(amount * pct, 100)


def _vnd(n):
    """Số nguyên đồng dạng 1.234.567."""
    return f"{n:,}".replace(",", ".")


def _fmt(d):
    return f"{d[8:]}/{d[5:7]}/{d[:4]}"


def _last_day(y, m):
    return datetime.date(y, m, calendar.monthrange(y, m)[1])


def _next_workday(d):
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


def _make_period(kind, year, no):
    if not isinstance(kind, str) or kind not in ("month", "quarter"):
        raise ApiError(400, "Kỳ khai phải là month (tháng) hoặc quarter (quý)")
    hi = 12 if kind == "month" else 4
    if isinstance(no, bool) or not isinstance(no, int) or not 1 <= no <= hi:
        raise ApiError(400, f"Kỳ phải từ 1 đến {hi}")
    if isinstance(year, bool) or not isinstance(year, int) or not 2000 <= year <= 2100:
        raise ApiError(400, "Năm phải từ 2000 đến 2100")
    m1, m2 = (no, no) if kind == "month" else (3 * no - 2, 3 * no)
    frm = f"{year:04d}-{m1:02d}-01"
    to = _last_day(year, m2).isoformat()
    label = f"tháng {no:02d}/{year}" if kind == "month" else f"quý {no}/{year}"
    return {"kind": kind, "year": year, "no": no, "from": frm, "to": to, "label": label,
            "key": f"{'m' if kind == 'month' else 'q'}{year:04d}-{no:02d}"}


def _period_q(q):
    return _make_period(q.get("kind"), _q_int(q.get("year"), "Năm", 2000, 2100), _q_int(q.get("no"), "Kỳ", 1, 12))


def _period_b(b):
    return _make_period(b.get("kind"), b.get("year"), b.get("no"))


def _vat_deadline(P, per):
    y, m = ((per["year"] + 1, 1) if per["no"] == 12 else (per["year"], per["no"] + 1)) if per["kind"] == "month" else \
        ((per["year"] + 1, 1) if per["no"] == 4 else (per["year"], per["no"] * 3 + 1))
    on = f"{y:04d}-{m:02d}-01"
    if per["kind"] == "month":
        day = P.at("vat_file_day_month", on)
        if not day:
            return None
        d = datetime.date(y, m, min(int(day["value"]), calendar.monthrange(y, m)[1]))
    else:
        rule = P.text("vat_file_rule_quarter", on)
        if rule != "eom_first_month_next_quarter":
            return None
        d = _last_day(y, m)
    return _next_workday(d).isoformat()


def _sum_dc(conn, tid, codes, upto=None, before=None, frm=None, skip_offsets_between=None, skip_cit=False):
    """(tổng Nợ, tổng Có) các dòng đã ghi sổ của các tài khoản `codes`."""
    if not codes:
        return 0, 0
    sql = ("SELECT COALESCE(SUM(l.debit),0) AS d, COALESCE(SUM(l.credit),0) AS c FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
           " WHERE l.tenant_id=? AND v.tenant_id=? AND v.status='posted' AND l.account_code IN (" + ",".join("?" * len(codes)) + ")")
    args = [tid, tid, *codes]
    if before:
        sql += " AND v.date < ?"; args.append(before)
    if frm:
        sql += " AND v.date >= ?"; args.append(frm)
    if upto:
        sql += " AND v.date <= ?"; args.append(upto)
    if skip_offsets_between:
        sql += (" AND v.id NOT IN (SELECT voucher_id FROM tax_vat_offsets WHERE tenant_id=? AND to_date BETWEEN ? AND ?)")
        args += [tid, *skip_offsets_between]
    if skip_cit:
        sql += " AND v.id NOT IN (SELECT voucher_id FROM tax_cit_bookings WHERE tenant_id=? AND voucher_id IS NOT NULL)"
        args.append(tid)
    r = conn.execute(sql, args).fetchone()
    return r["d"], r["c"]


def _balances(conn, tid, codes, upto, skip_offsets_between):
    """{tài khoản: số dư ròng Nợ - Có} đến hết ngày `upto`, bỏ các chứng từ bù trừ nằm trong kỳ."""
    if not codes:
        return {}
    sql = ("SELECT l.account_code AS code, COALESCE(SUM(l.debit - l.credit),0) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
           " WHERE l.tenant_id=? AND v.tenant_id=? AND v.status='posted' AND v.date <= ? AND l.account_code IN (" + ",".join("?" * len(codes)) + ")"
           " AND v.id NOT IN (SELECT voucher_id FROM tax_vat_offsets WHERE tenant_id=? AND to_date BETWEEN ? AND ?) GROUP BY l.account_code")
    args = [tid, tid, upto, *codes, tid, *skip_offsets_between]
    out = {c: 0 for c in codes}
    for r in conn.execute(sql, args):
        out[r["code"]] = r["n"]
    return out


def _input_accounts(conn, tid):
    return [r["code"] for r in conn.execute(
        "SELECT code FROM accounts WHERE tenant_id=? AND code LIKE '133%' AND postable=1 AND active=1 ORDER BY code", (tid,))]


# ------------------------------------------------------------------------------------------------ chứng từ nguồn
def _docs(conn, tid, vtype, frm, to, P):
    rows = conn.execute(
        "SELECT v.id, v.no, v.date, v.partner_id, v.meta, p.code AS pcode, p.name AS pname, p.tax_code AS ptax"
        " FROM vouchers v LEFT JOIN partners p ON p.id=v.partner_id AND p.tenant_id=v.tenant_id"
        " WHERE v.tenant_id=? AND v.vtype=? AND v.status='posted' AND v.date BETWEEN ? AND ? ORDER BY v.date, v.id LIMIT ?",
        (tid, vtype, frm, to, MAX_DOCS + 1)).fetchall()
    if len(rows) > MAX_DOCS:
        raise ApiError(413, f"Kỳ có quá nhiều chứng từ (hơn {MAX_DOCS}); hãy chọn kỳ ngắn hơn")
    docs, rate_cache = [], {}
    for r in rows:
        try:
            meta = json.loads(r["meta"])
        except ValueError:
            meta = {}
        rates = rate_cache.get(r["date"])
        if rates is None:
            rates = rate_cache[r["date"]] = P.vat_rates(r["date"])
        std = P.num("vat_standard_rate", r["date"]) if rates else 0
        lines = []
        for it in meta.get("items") or []:
            amount = it.get("amount")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
                continue
            rate = it.get("vat_rate")
            rate = rate if isinstance(rate, int) and not isinstance(rate, bool) else None
            tax = ledger.vat_amount(amount, rate) if rate else 0
            if rate is None:
                group, form_line = "none", ""
            elif rate in rates:
                group, form_line = f"r{rate}", rates[rate]["form_line"]
            else:
                group, form_line = "other", ""
            cut = ledger.vat_amount(amount, std) - tax if (form_line == "32" and rate is not None and rate < std) else 0
            lines.append({"amount": amount, "rate": rate, "tax": tax, "group": group, "form_line": form_line, "cut": cut})
        docs.append({"id": r["id"], "no": r["no"], "date": r["date"], "partner_id": r["partner_id"], "pcode": r["pcode"] or "",
                     "pname": r["pname"] or "", "ptax": r["ptax"] or "", "symbol": (meta.get("invoice_symbol") or "").strip(),
                     "number": (meta.get("invoice_no") or "").strip(), "inv_date": meta.get("invoice_date") or "",
                     "settlement": meta.get("settlement") or "", "lines": lines})
    return docs


def _sum_group(docs):
    """Cộng giá trị và thuế theo nhóm chỉ tiêu (form_line), theo thuế suất, và các nhóm đặc biệt."""
    by_line, by_rate = {}, {}
    none = [0, 0]
    other = [0, 0]
    cut, rv, rt = 0, 0, 0
    for d in docs:
        for ln in d["lines"]:
            if ln["group"] == "none":
                none[0] += ln["amount"]
                continue
            if ln["group"] == "other":
                other[0] += ln["amount"]; other[1] += ln["tax"]
            else:
                a = by_line.setdefault(ln["form_line"], [0, 0])
                a[0] += ln["amount"]; a[1] += ln["tax"]
            b = by_rate.setdefault(ln["rate"], [0, 0])
            b[0] += ln["amount"]; b[1] += ln["tax"]
            if ln["cut"]:
                cut += ln["cut"]; rv += ln["amount"]; rt += ln["tax"]
    return {"by_line": by_line, "by_rate": by_rate, "none": none, "other": other, "cut": cut, "reduced_value": rv, "reduced_tax": rt}


def _flags(docs, P, side, frm, to):
    """Cảnh báo chất lượng dữ liệu của các chứng từ; trả về (danh sách cảnh báo, đặt cờ theo chứng từ)."""
    w, per_doc = [], {}
    seen = {}

    def add(code, level, msg, items):
        if items:
            w.append({"code": code, "level": level, "message": msg, "count": len(items), "items": items[:10]})

    miss_inv, miss_tax, no_partner, outside, cash, dup, unk = [], [], [], [], [], [], []
    for d in docs:
        notes = per_doc.setdefault(d["id"], [])
        if not d["lines"]:
            continue
        if not d["symbol"] or not d["number"]:
            miss_inv.append(d["no"]); notes.append("Thiếu ký hiệu hoặc số hóa đơn")
        if d["partner_id"] is None:
            no_partner.append(d["no"]); notes.append("Không có đối tượng")
        elif not d["ptax"] and any(ln["group"] != "none" for ln in d["lines"]):
            miss_tax.append(f"{d['pname'] or d['pcode']} ({d['no']})"); notes.append("Đối tượng thiếu mã số thuế")
        if d["inv_date"] and not (frm <= d["inv_date"] <= to):
            outside.append(f"{d['no']} (hóa đơn {_fmt(d['inv_date'])})"); notes.append("Ngày hóa đơn ngoài kỳ")
        bad = sorted({ln["rate"] for ln in d["lines"] if ln["group"] == "other"})
        if bad:
            unk.append(f"{d['no']} (thuế suất {', '.join(str(x) for x in bad)} %)"); notes.append("Thuế suất ngoài danh mục")
        if d["symbol"] and d["number"]:
            key = (d["partner_id"], d["symbol"].upper(), d["number"].upper())
            if key in seen:
                dup.append(f"{d['no']} trùng {seen[key]}"); notes.append("Trùng ký hiệu và số hóa đơn")
            else:
                seen[key] = d["no"]
        if side == "purchase" and d["settlement"] == "cash":
            thr = P.num("vat_cashless_threshold", d["date"]) if P.at("vat_cashless_threshold", d["date"]) else 0
            total = sum(ln["amount"] + ln["tax"] for ln in d["lines"])
            if thr and total >= thr and any(ln["tax"] for ln in d["lines"]):
                cash.append(f"{d['no']} ({_vnd(total)} đ)"); notes.append("Thanh toán tiền mặt từ ngưỡng")
    who = "bán ra" if side == "sale" else "mua vào"
    add("rate_unknown", "block", f"Hóa đơn {who} có thuế suất không có trong bảng tham số hoặc đã hết hiệu lực tại ngày chứng từ "
        "(chặn lập chứng từ bù trừ cho đến khi sửa chứng từ hoặc cập nhật bảng tham số)", unk)
    add("invoice_missing", "warn", f"Chứng từ {who} thiếu ký hiệu hoặc số hóa đơn", miss_inv)
    add("partner_missing", "warn", f"Chứng từ {who} không có đối tượng", no_partner)
    add("partner_no_tax_code", "warn", f"Đối tượng ở chứng từ {who} thiếu mã số thuế", miss_tax)
    add("invoice_date_outside", "warn", f"Ngày hóa đơn {who} nằm ngoài kỳ ghi sổ", outside)
    add("invoice_duplicate", "warn", f"Hóa đơn {who} trùng ký hiệu và số với cùng một đối tượng", dup)
    add("cash_threshold", "warn", "Hóa đơn mua vào thanh toán tiền mặt từ ngưỡng phải có chứng từ không dùng tiền mặt mới được khấu trừ thuế; "
        "cân nhắc nhập phần thuế này vào ô 'thuế đầu vào không đủ điều kiện khấu trừ' nếu chưa có chứng từ", cash)
    return w, per_doc


# ------------------------------------------------------------------------------------------------ điều chỉnh do người dùng nhập
def _load_json(row, default):
    if not row:
        return dict(default)
    try:
        v = json.loads(row["data"])
        return v if isinstance(v, dict) else dict(default)
    except ValueError:
        return dict(default)


def _vat_adj_get(conn, tid, key):
    row = conn.execute("SELECT data FROM tax_vat_adj WHERE tenant_id=? AND period_key=?", (tid, key)).fetchone()
    d = _load_json(row, {})
    return {k: d[k] for k in VAT_ADJ if isinstance(d.get(k), int) and not isinstance(d.get(k), bool) and 0 <= d[k] <= MAX_INT}


# ------------------------------------------------------------------------------------------------ tờ khai GTGT
def vat_result(conn, tid, per, P=None):
    P = P or Params(conn, tid)
    first = P.min_from("vat_rate_")
    if per["from"] < first:
        raise ApiError(400, f"Công cụ chỉ hỗ trợ kỳ từ {_fmt(first)} trở đi (Luật Thuế GTGT 48/2024/QH15 có hiệu lực từ ngày này)")
    settings = ledger.get_settings(conn, tid)
    frm, to = per["from"], per["to"]
    form_from = P.text("vat_form_new_from", to)
    new_form = bool(form_from) and frm >= form_from
    sales = _docs(conn, tid, "sale", frm, to, P)
    buys = _docs(conn, tid, "purchase", frm, to, P)
    ws, _ = _flags(sales, P, "sale", frm, to)
    wp, _ = _flags(buys, P, "purchase", frm, to)
    warnings = ws + wp
    S, B = _sum_group(sales), _sum_group(buys)
    adj = _vat_adj_get(conn, tid, per["key"])
    drafts = conn.execute("SELECT COUNT(*) AS n FROM vouchers WHERE tenant_id=? AND vtype IN ('sale','purchase') AND status='draft' AND date BETWEEN ? AND ?",
                          (tid, frm, to)).fetchone()["n"]
    if drafts:
        warnings.append({"code": "drafts", "level": "warn", "count": drafts, "items": [],
                         "message": f"Có {drafts} chứng từ Mua hàng, Bán hàng chưa ghi sổ trong kỳ; chưa được tính vào tờ khai"})

    ins = _input_accounts(conn, tid)
    out_acct = settings["vat_out"]
    skip = (frm, to)
    op_d, op_c = _sum_dc(conn, tid, ins, before=frm)
    opening_net = op_d - op_c
    bal = _balances(conn, tid, ins, to, skip)
    end_in = sum(max(n, 0) for n in bal.values())
    if any(n < 0 for n in bal.values()):
        warnings.append({"code": "vat_in_credit", "level": "warn", "count": 1, "items": [],
                         "message": "Có tài khoản thuế GTGT được khấu trừ đang dư Có; số dư này không được tính vào số khấu trừ"})
    in_d, in_c = _sum_dc(conn, tid, ins, frm=frm, upto=to, skip_offsets_between=skip)
    out_d, out_c = _sum_dc(conn, tid, [out_acct], frm=frm, upto=to, skip_offsets_between=skip)

    v, t = {}, {}
    v["22"] = max(opening_net, 0)
    # [23], [24]: mọi dòng mua vào có thuế suất (kể cả 0 %); dòng ngoài danh mục tính riêng ở "other" nên cộng thêm để khớp sổ cái
    v["23"] = sum(x[0] for x in B["by_line"].values()) + B["other"][0]
    t["24"] = sum(x[1] for x in B["by_line"].values()) + B["other"][1]
    v["23a"], t["24a"] = 0, 0
    nd25 = min(adj.get("nd25", 0), t["24"])
    t["25"] = t["24"] - nd25
    v["26"] = S["none"][0]
    bl = S["by_line"]
    v["29"] = bl.get("29", [0, 0])[0]
    v["30"], t["31"] = bl.get("30", [0, 0])
    v["32"], t["33"] = bl.get("32", [0, 0])
    v["32a"] = adj.get("c32a", 0)
    v["32b"] = adj.get("c32b", 0) if new_form else 0
    v["34a"] = adj.get("c34a", 0) if new_form else 0
    other_sale = S["other"]
    v["27"] = v["29"] + v["30"] + v["32"] + v["32a"] - v["32b"]
    t["28"] = t["31"] + t["33"]
    v["34"] = v["26"] + v["27"] + v["34a"]
    t["35"] = t["28"]
    t["36"] = t["35"] - t["25"]
    v["37"], v["38"], v["39a"] = adj.get("c37", 0), adj.get("c38", 0), adj.get("c39a", 0)
    x = t["36"] - v["22"] + v["37"] - v["38"] - v["39a"]
    t["40a"] = max(x, 0)
    t["40b"] = min(adj.get("c40b", 0), t["40a"])
    t["40"] = t["40a"] - t["40b"]
    t["41"] = max(-x, 0)
    t["42"] = min(adj.get("c42", 0), t["41"])
    t["43"] = t["41"] - t["42"]
    if adj.get("c40b", 0) > t["40b"] or adj.get("c42", 0) > t["42"] or adj.get("nd25", 0) > nd25:
        warnings.append({"code": "adj_capped", "level": "warn", "count": 1, "items": [],
                         "message": "Giá trị nhập ở [40b], [42] hoặc thuế đầu vào không đủ điều kiện vượt giới hạn của chỉ tiêu liên quan; đã giới hạn khi tính"})

    # đối chiếu với sổ cái
    if in_d != t["24"]:
        warnings.append({"code": "ledger_in_diff", "level": "warn", "count": 1, "items": [],
                         "message": f"Phát sinh Nợ TK 133 trên sổ cái ({_vnd(in_d)} đ) khác thuế mua vào [24] lập từ chứng từ Mua hàng ({_vnd(t['24'])} đ); "
                                    "có thể có thuế đầu vào ghi trực tiếp bằng chứng từ khác. Tờ khai chỉ lấy theo chứng từ Mua hàng."})
    if out_c != t["35"]:
        warnings.append({"code": "ledger_out_diff", "level": "warn", "count": 1, "items": [],
                         "message": f"Phát sinh Có TK {out_acct} trên sổ cái ({_vnd(out_c)} đ) khác thuế bán ra [35] lập từ chứng từ Bán hàng ({_vnd(t['35'])} đ); "
                                    "có thể có thuế đầu ra ghi trực tiếp bằng chứng từ khác. Tờ khai chỉ lấy theo chứng từ Bán hàng."})
    has_activity = bool(sales or buys or in_d or in_c or out_d or out_c)
    flag21 = not has_activity

    # chứng từ bù trừ: Nợ 33311, Có 133 phần được khấu trừ
    avail = max(0, v["22"] + t["25"] + v["38"] - v["37"] + v["39a"])
    target = min(t["35"], avail)
    offset = min(target, end_in)
    if offset < target:
        warnings.append({"code": "offset_capped", "level": "warn", "count": 1, "items": [],
                         "message": f"Số dư TK 133 trên sổ cái cuối kỳ ({_vnd(end_in)} đ) thấp hơn số được khấu trừ theo tờ khai ({_vnd(target)} đ); "
                                    "chứng từ bù trừ chỉ lập theo số dư sổ cái. Cần lập chứng từ điều chỉnh thuế đầu vào."})
    plan, left = [], offset
    for code in ins:
        a = min(left, max(bal.get(code, 0), 0))
        if a > 0:
            plan.append({"description": f"Bù trừ thuế GTGT đầu vào được khấu trừ (TK {code}) {per['label']}"[:200],
                         "debit_account": out_acct, "credit_account": code, "amount": a})
            left -= a
    row = conn.execute("SELECT o.voucher_id, o.amount, o.created_at, v.no, v.date FROM tax_vat_offsets o JOIN vouchers v ON v.id=o.voucher_id"
                       " WHERE o.tenant_id=? AND v.tenant_id=? AND o.period_key=?", (tid, tid, per["key"])).fetchone()
    existing = dict(row) if row else None

    # kỳ khai theo ngưỡng doanh thu năm trước
    py = per["year"] - 1
    prior = conn.execute(
        "SELECT v.meta FROM vouchers v WHERE v.tenant_id=? AND v.vtype='sale' AND v.status='posted' AND v.date BETWEEN ? AND ? LIMIT ?",
        (tid, f"{py:04d}-01-01", f"{py:04d}-12-31", MAX_DOCS + 1)).fetchall()
    prior_sales, have_prior = 0, bool(prior)
    for r in prior[:MAX_DOCS]:
        try:
            for it in json.loads(r["meta"]).get("items") or []:
                if isinstance(it.get("amount"), int) and not isinstance(it.get("amount"), bool):
                    prior_sales += it["amount"]
        except ValueError:
            continue
    thr = P.at("vat_period_sales_max", frm)
    freq = {"prior_year": py, "prior_year_sales": prior_sales, "threshold": int(thr["value"]) if thr else None, "have_prior_data": have_prior}
    if not thr:
        freq["message"] = "Chưa có tham số ngưỡng doanh thu để xác định kỳ khai."
    elif not have_prior:
        freq["message"] = (f"Không có dữ liệu bán hàng năm {py}. Doanh nghiệp mới thành lập được chọn khai theo quý hoặc tháng và áp dụng ổn định trong năm; "
                           "doanh nghiệp đã hoạt động cần đối chiếu doanh thu năm trước trên tờ khai.")
    elif prior_sales > freq["threshold"]:
        freq["message"] = f"Doanh thu bán ra năm {py} lập từ sổ cái là {_vnd(prior_sales)} đ, vượt ngưỡng {_vnd(freq['threshold'])} đ: phải khai theo tháng."
        if per["kind"] == "quarter":
            warnings.append({"code": "frequency", "level": "warn", "count": 1, "items": [], "message": freq["message"]})
    else:
        freq["message"] = f"Doanh thu bán ra năm {py} lập từ sổ cái là {_vnd(prior_sales)} đ, không vượt ngưỡng {_vnd(freq['threshold'])} đ: được chọn khai theo quý hoặc tháng."

    blockers = [x for x in warnings if x["level"] == "block"]
    if per["to"] >= today() and per["from"] <= today():
        warnings.append({"code": "period_open", "level": "warn", "count": 1, "items": [],
                         "message": "Kỳ chưa kết thúc; số liệu có thể thay đổi khi ghi thêm chứng từ"})

    status_unv = "unverified"
    st = "secondary"
    spec = [
        ("21", "", "[21] Không phát sinh hoạt động mua, bán trong kỳ", 0, False, st, ""),
        ("", "22", "[22] Thuế GTGT còn được khấu trừ kỳ trước chuyển sang (số dư Nợ TK 133 đầu kỳ)", 0, False, st, ""),
        ("", "", "A. Hàng hóa, dịch vụ mua vào trong kỳ", 0, True, st, ""),
        ("23", "24", "Giá trị và thuế GTGT của hàng hóa, dịch vụ mua vào", 1, False, st,
         "Gồm mọi dòng mua vào có thuế suất (kể cả 0 %); dòng không có thuế suất không đưa vào."),
        ("23a", "24a", "Trong đó: hàng hóa nhập khẩu", 2, False, status_unv, "Chưa hỗ trợ: hệ thống chưa có chứng từ nhập khẩu; tên chỉ tiêu đổi ở mẫu mới."),
        ("", "25", "[25] Tổng số thuế GTGT được khấu trừ kỳ này", 1, True, st, "[25] = [24] trừ thuế đầu vào không đủ điều kiện khấu trừ do người dùng nhập."),
        ("", "", "B. Hàng hóa, dịch vụ bán ra trong kỳ", 0, True, st, ""),
        ("26", "", "Hàng hóa, dịch vụ bán ra không chịu thuế GTGT", 1, False, st, "Dòng bán hàng bỏ trống thuế suất."),
        ("27", "28", "Hàng hóa, dịch vụ bán ra chịu thuế GTGT", 1, True, status_unv,
         "[27] = [29]+[30]+[32]+[32a]" + ("-[32b]" if new_form else "") + "; [28] = [31]+[33]. Công thức có [32a], [32b] chưa đối chiếu bản gốc."),
        ("29", "", "Hàng hóa, dịch vụ bán ra chịu thuế suất 0 %", 2, False, st, ""),
        ("30", "31", "Hàng hóa, dịch vụ bán ra chịu thuế suất 5 %", 2, False, st, ""),
        ("32", "33", "Hàng hóa, dịch vụ bán ra chịu thuế suất 10 % (gồm hàng đang giảm còn 8 %)", 2, False, st,
         "Doanh thu hàng đang giảm còn 8 % ghi chung vào [32]; [33] là số thuế sau giảm, đúng bằng thuế trên hóa đơn."),
        ("32a", "", "Hàng hóa, dịch vụ bán ra không phải kê khai, tính thuế GTGT (do người dùng nhập)", 2, False, status_unv,
         "Chưa kiểm chứng định nghĩa chỉ tiêu ở mẫu mới."),
    ]
    if new_form:
        spec += [("32b", "", "Hàng hóa, dịch vụ không tính vào giá tính thuế GTGT (do người dùng nhập)", 2, False, status_unv, "Chỉ tiêu mới ở mẫu 2026, chưa kiểm chứng."),
                 ("34a", "", "Hàng hóa, dịch vụ bán ra không thuộc phạm vi điều chỉnh của thuế GTGT (do người dùng nhập)", 1, False, status_unv,
                  "Chỉ tiêu mới ở mẫu 2026, chưa kiểm chứng.")]
    spec += [
        ("34", "35", "Tổng doanh thu và thuế GTGT của hàng hóa, dịch vụ bán ra", 1, True, status_unv,
         "[34] = [26]+[27]" + ("+[34a]" if new_form else "") + "; [35] = [28]. Công thức [34] chưa đối chiếu bản gốc."),
        ("", "36", "[36] Thuế GTGT phát sinh trong kỳ ([36] = [35] - [25])", 0, True, st, ""),
        ("", "37", "[37] Điều chỉnh giảm thuế GTGT còn được khấu trừ của các kỳ trước (do người dùng nhập)", 1, False, st, ""),
        ("", "38", "[38] Điều chỉnh tăng thuế GTGT còn được khấu trừ của các kỳ trước (do người dùng nhập)", 1, False, st, ""),
        ("", "39a" if new_form else "39", "[39a] Thuế GTGT nhận bàn giao được khấu trừ (do người dùng nhập)" if new_form
         else "[39] Thuế GTGT đã nộp ở địa phương khác của hoạt động kinh doanh xây dựng, lắp đặt, bán hàng, bất động sản ngoại tỉnh (do người dùng nhập)",
         1, False, status_unv if new_form else st, "Nội dung chỉ tiêu đổi giữa mẫu cũ và mẫu mới." if new_form else ""),
        ("", "40a", "[40a] Thuế GTGT phải nộp của hoạt động sản xuất kinh doanh trong kỳ ([36]-[22]+[37]-[38]-[39a] nếu không âm)", 1, False, st, ""),
        ("", "40b", "[40b] Thuế GTGT mua vào của dự án đầu tư được bù trừ (do người dùng nhập, không vượt [40a])", 1, False, st, ""),
        ("", "40", "[40] Thuế GTGT còn phải nộp trong kỳ ([40] = [40a]-[40b])", 0, True, st, ""),
        ("", "41", "[41] Thuế GTGT chưa được khấu trừ hết kỳ này (số dương của phần âm)", 0, True, st, ""),
        ("", "42", "[42] Thuế GTGT đề nghị hoàn (do người dùng nhập, không vượt [41])", 1, False, st, ""),
        ("", "43", "[43] Thuế GTGT còn được khấu trừ chuyển kỳ sau ([43] = [41]-[42])", 0, True, st, ""),
    ]
    vals = {**v, **t}
    if not new_form:
        vals["39"] = vals.pop("39a")
    rows = []
    for cv, ct, label, level, bold, status, note in spec:
        rows.append({"code_value": cv, "code_tax": ct, "label": label, "level": level, "bold": bold,
                     "value": vals.get(cv) if cv else None, "tax": vals.get(ct) if ct else None,
                     "flag": flag21 if cv == "21" else None, "status": status, "note": note})
    # dòng thông tin: hàng giảm 8 %
    memo = {"value": S["reduced_value"], "tax": S["reduced_tax"], "cut": S["cut"]}
    for i, r in enumerate(rows):
        if r["code_value"] == "32":
            rows.insert(i + 1, {"code_value": "", "code_tax": "", "label": "Trong đó: hàng hóa, dịch vụ đang giảm thuế GTGT (phụ lục giảm thuế): giá trị, thuế sau giảm",
                                "level": 3, "bold": False, "value": memo["value"], "tax": memo["tax"], "flag": None, "status": status_unv,
                                "note": f"Số thuế được giảm: {_vnd(memo['cut'])} đ. Thông tin cho phụ lục giảm thuế, không cộng vào chỉ tiêu."})
            break
    return {
        "period": {**per, "deadline": _vat_deadline(P, per), "form": "TT89" if new_form else "TT80",
                   "form_label": "Mẫu 01/GTGT theo Thông tư 89/2026/TT-BTC" if new_form else "Mẫu 01/GTGT theo Thông tư 80/2021/TT-BTC (kỳ trước 01/07/2026)"},
        "today": today(), "disclaimer": DISCLAIMER, "rows": rows, "values": {k: val for k, val in vals.items()},
        "other_sales": {"value": other_sale[0], "tax": other_sale[1]},
        "adjustments": adj, "adjustment_labels": VAT_ADJ, "warnings": warnings, "blockers": [b["message"] for b in blockers],
        "frequency": freq, "ledger": {"opening": v["22"], "end_before_offset": end_in, "input_debit": in_d, "output_credit": out_c, "out_account": out_acct},
        "offset": {"amount": offset, "lines": plan, "voucher": existing, "date": to, "available": avail},
        "counts": {"sales": len(sales), "purchases": len(buys)},
    }


def vat_listing(conn, tid, per, side, P=None):
    P = P or Params(conn, tid)
    vtype = "sale" if side == "sales" else "purchase"
    docs = _docs(conn, tid, vtype, per["from"], per["to"], P)
    warns, notes = _flags(docs, P, vtype, per["from"], per["to"])
    groups = {}
    for d in docs:
        per_rate = {}
        for ln in d["lines"]:
            key = ln["group"] if ln["group"] in ("none", "other") else f"r{ln['rate']}"
            if ln["group"] == "other":
                key = f"r{ln['rate']}"
            a = per_rate.setdefault(key, {"value": 0, "tax": 0, "rate": ln["rate"], "group": ln["group"]})
            a["value"] += ln["amount"]; a["tax"] += ln["tax"]
        for key, a in per_rate.items():
            g = groups.setdefault(key, {"key": key, "rate": a["rate"], "group": a["group"], "rows": [], "total_value": 0, "total_tax": 0})
            g["rows"].append({"voucher_id": d["id"], "voucher_no": d["no"], "voucher_date": d["date"], "invoice_symbol": d["symbol"],
                              "invoice_no": d["number"], "invoice_date": d["inv_date"], "partner_code": d["pcode"], "partner_name": d["pname"],
                              "partner_tax_code": d["ptax"], "value": a["value"], "rate": a["rate"], "tax": a["tax"],
                              "note": "; ".join(notes.get(d["id"], []))})
            g["total_value"] += a["value"]; g["total_tax"] += a["tax"]
    order = sorted(groups.values(), key=lambda g: (0 if g["group"] == "none" else 1, g["rate"] if g["rate"] is not None else -1))
    for g in order:
        if g["group"] == "none":
            g["label"] = "Không chịu thuế GTGT hoặc không có thuế suất" if side == "sales" else "Mua vào không có thuế GTGT (không đưa vào [23], [24])"
        else:
            g["label"] = f"Thuế suất {g['rate']} %" + (" (ngoài danh mục tham số)" if g["group"] == "other" else "")
        for i, r in enumerate(g["rows"], 1):
            r["stt"] = i
    return {"period": per, "side": side, "groups": order, "warnings": warns, "disclaimer": DISCLAIMER,
            "note": ("Bảng kê đối chiếu nội bộ theo bố cục mẫu 01-1/GTGT (bán ra) và 01-2/GTGT (mua vào) cũ; bảng kê không còn là thành phần bắt buộc của hồ sơ khai thuế GTGT "
                     "và mã 01-2/GTGT hiện hành đã dùng cho phụ lục khác. Bố cục chưa được kiểm chứng với mẫu chính thức.")}


# ------------------------------------------------------------------------------------------------ API: tham số
def _param_view(r, custom):
    return {k: r[k] for k in ("code", "label", "value", "valid_from", "valid_to", "form_line", "source_doc", "source_clause",
                              "source_url", "verify_status", "verified_note")} | {"customized": custom}


@route("GET", "/api/tax/params", role="viewer")
def h_params(ctx, m, q, b):
    P = Params(ctx.conn, ctx.tid)
    return {"rows": [_param_view(r, P.custom) for r in sorted(P.rows, key=lambda r: (r["code"], r["valid_from"]))],
            "customized": P.custom, "disclaimer": DISCLAIMER,
            "status_labels": {"verified": "Đã kiểm chứng", "secondary": "Đối chiếu nguồn thứ cấp", "unverified": "Chưa kiểm chứng"}}



def _materialize(conn, tid, P):
    """Chép các tham số mặc định chưa có vào bảng của doanh nghiệp (trong giao dịch ghi đang mở)."""
    for r in P.rows:
        if conn.execute("SELECT 1 FROM tax_params WHERE tenant_id=? AND code=? AND valid_from=?", (tid, r["code"], r["valid_from"])).fetchone():
            continue
        conn.execute("INSERT INTO tax_params(tenant_id,code,valid_from,valid_to,value,label,form_line,source_doc,source_clause,source_url,"
                     "verify_status,verified_note,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (tid, r["code"], r["valid_from"], r["valid_to"], r["value"], r["label"], r["form_line"], r["source_doc"],
                      r["source_clause"], r["source_url"], r["verify_status"], r["verified_note"], now()))

_PARAM_CODE = re.compile(r"[a-z0-9_]{1,60}")
_DATE_ONLY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@route("PUT", "/api/tax/params", role="owner")
def h_params_update(ctx, m, q, b):
    b = need_body(b)
    code = b.get("code")
    vf = b.get("valid_from")
    if not isinstance(code, str) or not _PARAM_CODE.fullmatch(code) or not isinstance(vf, str) or not _DATE_ONLY.fullmatch(vf):
        raise ApiError(400, "Cần mã tham số và ngày bắt đầu hiệu lực hợp lệ")
    status = b.get("verify_status")
    if status is not None and (not isinstance(status, str) or status not in ("verified", "secondary", "unverified")):
        raise ApiError(400, "Trạng thái kiểm chứng không hợp lệ")
    conn = ctx.conn
    with db.tx(conn):
        P = Params(conn, ctx.tid)
        cur = next((r for r in P.rows if r["code"] == code and r["valid_from"] == vf), None)
        if cur is None:
            raise ApiError(404, "Không tìm thấy tham số")
        _materialize(conn, ctx.tid, P)      # sao chép bản mặc định sang doanh nghiệp (một lần), sau đó sửa bản của doanh nghiệp
        row = dict(conn.execute("SELECT * FROM tax_params WHERE tenant_id=? AND code=? AND valid_from=?", (ctx.tid, code, vf)).fetchone())
        value = row["value"]
        if "value" in b:
            value = b["value"]
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                raise ApiError(400, "Giá trị tham số không hợp lệ")
            value = str(value).strip()
            numeric = code.startswith(("vat_rate_", "vat_standard", "vat_period", "vat_file_day", "vat_cashless", "cit_rate", "cit_tier", "cit_loss", "cit_provisional_min", "cit_final"))
            if numeric and not _MONEY.fullmatch(value):
                raise ApiError(400, "Giá trị tham số phải là số nguyên không âm")
            if code == "vat_form_new_from" and not _DATE_ONLY.fullmatch(value):
                raise ApiError(400, "Giá trị phải là ngày dạng YYYY-MM-DD")
            if code in ("vat_file_rule_quarter", "cit_provisional_deadline_rule") and value != "eom_first_month_next_quarter":
                raise ApiError(400, "Chỉ hỗ trợ quy tắc eom_first_month_next_quarter")
            if code == "cit_turnover_basis" and value not in ("net", "gross"):
                raise ApiError(400, "Chỉ nhận net hoặc gross")
            if len(value) > 400:
                raise ApiError(400, "Giá trị quá dài")
        vt = row["valid_to"]
        if "valid_to" in b:
            vt = b["valid_to"] or ""
            if vt and (not isinstance(vt, str) or not _DATE_ONLY.fullmatch(vt) or vt < vf):
                raise ApiError(400, "Ngày hết hiệu lực không hợp lệ")
        vnote = need_str(b.get("verified_note", row["verified_note"]), "Ghi chú kiểm chứng", 1500, False)
        conn.execute("UPDATE tax_params SET value=?, valid_to=?, verify_status=?, verified_note=?, updated_at=? WHERE tenant_id=? AND code=? AND valid_from=?",
                     (value, vt, status or row["verify_status"], vnote, now(), ctx.tid, code, vf))
        aud.audit(conn, ctx.tid, ctx.user, "tax.params_update", "tax_param", code, f"{code}; {vf}; {value[:60]}; {status or row['verify_status']}")
    return h_params(ctx, m, q, None)


# ------------------------------------------------------------------------------------------------ API: GTGT
def _vat_csv(d):
    per = d["period"]
    rows = [[r["code_value"], r["code_tax"], r["label"], "" if r["value"] is None else r["value"], "" if r["tax"] is None else r["tax"], r["status"]]
            for r in d["rows"] if not r["label"].startswith("Trong đó: hàng hóa, dịch vụ đang giảm")]
    return csv_response(["Chỉ tiêu giá trị", "Chỉ tiêu thuế", "Nội dung", "Giá trị", "Thuế", "Trạng thái kiểm chứng"], rows,
                        f"{today().replace('-', '.')}-To_Khai_GTGT_{per['key']}.csv")


@route("GET", "/api/tax/vat/return", role="viewer")
def h_vat_return(ctx, m, q, b):
    per = _period_q(q)
    d = vat_result(ctx.conn, ctx.tid, per)
    return _vat_csv(d) if q.get("format") == "csv" else d


@route("GET", "/api/tax/vat/listing", role="viewer")
def h_vat_listing(ctx, m, q, b):
    per = _period_q(q)
    side = q.get("side")
    if not isinstance(side, str) or side not in ("sales", "purchases"):
        raise ApiError(400, "Bảng kê phải là sales (bán ra) hoặc purchases (mua vào)")
    d = vat_listing(ctx.conn, ctx.tid, per, side)
    if q.get("format") != "csv":
        return d
    rows = []
    for g in d["groups"]:
        for r in g["rows"]:
            rows.append([g["label"], r["stt"], r["voucher_no"], r["invoice_symbol"], r["invoice_no"], r["invoice_date"], r["partner_code"], r["partner_name"],
                         r["partner_tax_code"], r["value"], "" if r["rate"] is None else r["rate"], r["tax"], r["note"]])
        rows.append([g["label"], "", "Tổng", "", "", "", "", "", "", g["total_value"], "", g["total_tax"], ""])
    name = "Bang_Ke_Ban_Ra" if side == "sales" else "Bang_Ke_Mua_Vao"
    return csv_response(["Nhóm", "STT", "Số chứng từ", "Ký hiệu hóa đơn", "Số hóa đơn", "Ngày hóa đơn", "Mã đối tượng", "Tên đối tượng", "Mã số thuế",
                         "Giá trị chưa thuế", "Thuế suất (%)", "Thuế GTGT", "Ghi chú"], rows, f"{today().replace('-', '.')}-{name}_{per['key']}.csv")


def _assert_offset_unlocked(conn, tid, per):
    if conn.execute("SELECT 1 FROM tax_vat_offsets WHERE tenant_id=? AND period_key=?", (tid, per["key"])).fetchone():
        ledger.assert_unlocked(ledger.get_settings(conn, tid), per["to"])


@route("PUT", "/api/tax/vat/adjustments", role="accountant")
def h_vat_adj(ctx, m, q, b):
    b = need_body(b)
    per = _period_b(b)
    vals = b.get("values")
    if not isinstance(vals, dict) or len(vals) > 20:
        raise ApiError(400, "Cần có values là một đối tượng các chỉ tiêu cần nhập")
    clean = {}
    for k, v in vals.items():
        if k not in VAT_ADJ:
            raise ApiError(400, f"Chỉ tiêu nhập tay không hợp lệ: {str(k)[:20]}")
        clean[k] = None if v is None else need_int(v, VAT_ADJ[k].split("]")[0] + "]" if k != "nd25" else "Thuế đầu vào không đủ điều kiện", 0, MAX_INT)
    conn = ctx.conn
    with db.tx(conn):
        P = Params(conn, ctx.tid)
        if per["from"] < P.min_from("vat_rate_"):
            raise ApiError(400, "Kỳ nằm ngoài phạm vi hỗ trợ")
        _assert_offset_unlocked(conn, ctx.tid, per)
        cur = _vat_adj_get(conn, ctx.tid, per["key"])
        for k, v in clean.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        if conn.execute("SELECT 1 FROM tax_vat_adj WHERE tenant_id=? AND period_key=?", (ctx.tid, per["key"])).fetchone() is None:
            quota(conn, "tax_vat_adj", ctx.tid, "kỳ có điều chỉnh thuế GTGT")
        conn.execute("INSERT INTO tax_vat_adj(tenant_id,period_key,data,updated_by,updated_at) VALUES(?,?,?,?,?)"
                     " ON CONFLICT(tenant_id,period_key) DO UPDATE SET data=excluded.data, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                     (ctx.tid, per["key"], json.dumps(cur, sort_keys=True), ctx.user["id"], now()))
        aud.audit(conn, ctx.tid, ctx.user, "tax.vat_adjust", "tax_vat", per["key"], ", ".join(f"{k}={v}" for k, v in sorted(cur.items()))[:300])
        return vat_result(conn, ctx.tid, per)


def _check_overlap(conn, tid, per):
    r = conn.execute("SELECT period_key FROM tax_vat_offsets WHERE tenant_id=? AND period_key<>? AND from_date<=? AND to_date>=?",
                     (tid, per["key"], per["to"], per["from"])).fetchone()
    if r:
        raise ApiError(409, f"Đã có chứng từ bù trừ của kỳ khác trùng thời gian ({r['period_key']}); xóa chứng từ đó trước hoặc chọn đúng kỳ khai")


@route("POST", "/api/tax/vat/offset", role="accountant")
def h_vat_offset(ctx, m, q, b):
    """Lập (hoặc lập lại) chứng từ bù trừ thuế GTGT cuối kỳ: Nợ 33311, Có 133. Xóa chứng từ cũ và lập chứng từ mới trong một giao dịch."""
    b = need_body(b)
    per = _period_b(b)
    conn = ctx.conn
    with db.tx(conn):
        P = Params(conn, ctx.tid)
        d = vat_result(conn, ctx.tid, per, P)
        if d["blockers"]:
            raise ApiError(409, "Không lập chứng từ bù trừ vì dữ liệu chưa hợp lệ: " + "; ".join(d["blockers"])[:400])
        _check_overlap(conn, ctx.tid, per)
        old = conn.execute("SELECT voucher_id FROM tax_vat_offsets WHERE tenant_id=? AND period_key=?", (ctx.tid, per["key"])).fetchone()
        if old:
            ledger.delete_voucher_tx(conn, ctx.user, old["voucher_id"])   # khóa sổ thì ném 409; mapping tự xóa theo khóa ngoại
            conn.execute("DELETE FROM tax_vat_offsets WHERE tenant_id=? AND period_key=?", (ctx.tid, per["key"]))
        plan = d["offset"]
        vid, no = None, ""
        if plan["amount"] > 0:
            quota(conn, "tax_vat_offsets", ctx.tid, "chứng từ bù trừ thuế GTGT") if not old else None
            vid = ledger.save_voucher_tx(conn, ctx.user, None, {"date": per["to"], "description": f"Bù trừ thuế GTGT {per['label']}",
                                                                "lines": plan["lines"]}, vtype="tax", post=True)
            no = conn.execute("SELECT no FROM vouchers WHERE id=? AND tenant_id=?", (vid, ctx.tid)).fetchone()["no"]
            conn.execute("INSERT INTO tax_vat_offsets(tenant_id,period_key,from_date,to_date,voucher_id,amount,created_at) VALUES(?,?,?,?,?,?,?)",
                         (ctx.tid, per["key"], per["from"], per["to"], vid, plan["amount"], now()))
        aud.audit(conn, ctx.tid, ctx.user, "tax.vat_offset", "tax_vat", per["key"], f"{per['label']}; {plan['amount']}; {no or 'không có chứng từ'}")
    return {"period": per, "amount": plan["amount"], "voucher_id": vid, "voucher_no": no, "replaced": bool(old)}


@route("DELETE", "/api/tax/vat/offset", role="accountant")
def h_vat_offset_delete(ctx, m, q, b):
    per = _period_q(q)
    conn = ctx.conn
    with db.tx(conn):
        old = conn.execute("SELECT voucher_id FROM tax_vat_offsets WHERE tenant_id=? AND period_key=?", (ctx.tid, per["key"])).fetchone()
        if not old:
            raise ApiError(404, "Kỳ này chưa có chứng từ bù trừ")
        ledger.delete_voucher_tx(conn, ctx.user, old["voucher_id"])
        conn.execute("DELETE FROM tax_vat_offsets WHERE tenant_id=? AND period_key=?", (ctx.tid, per["key"]))
        aud.audit(conn, ctx.tid, ctx.user, "tax.vat_offset_delete", "tax_vat", per["key"], per["label"])
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ thuế TNDN
def _scope_range(year, scope):
    if scope == "Y":
        return f"{year:04d}-01-01", f"{year:04d}-12-31"
    qn = int(scope[1])
    return f"{year:04d}-01-01", _last_day(year, qn * 3).isoformat()


def _need_scope(v):
    if not isinstance(v, str) or v not in SCOPES:
        raise ApiError(400, "Kỳ phải là Q1, Q2, Q3, Q4 (tạm tính lũy kế) hoặc Y (quyết toán năm)")
    return v


def _cit_adj_get(conn, tid, year, scope):
    row = conn.execute("SELECT data FROM tax_cit_adj WHERE tenant_id=? AND year=? AND scope=?", (tid, year, scope)).fetchone()
    d = _load_json(row, {})
    out = {}
    for k in CIT_ADJ_INT:
        v = d.get(k)
        out[k] = v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_INT else 0
    g2 = d.get("g2")
    out["g2"] = g2 if isinstance(g2, int) and not isinstance(g2, bool) and 0 <= g2 <= MAX_INT else None
    ro = d.get("rate_override")
    out["rate_override"] = ro if isinstance(ro, int) and not isinstance(ro, bool) and 0 <= ro <= 100 else None
    out["linked"] = bool(d.get("linked"))
    pm = d.get("prev_months")
    out["prev_months"] = pm if isinstance(pm, int) and not isinstance(pm, bool) and 1 <= pm <= 12 else 12
    return out


def _prev_turnover(conn, tid, P, year):
    """Tổng doanh thu năm trước liền kề xét ngưỡng thuế suất, lập từ báo cáo kết quả kinh doanh của năm trước."""
    st = statements.build(conn, tid, "B02-DN", frm=f"{year - 1:04d}-01-01", to=f"{year - 1:04d}-12-31")
    cur = {r["code"]: (r["cur"] or 0) for r in st["rows"] if r["code"]}
    basis = P.text("cit_turnover_basis", f"{year}-12-31") or "net"
    first = cur["10"] if basis == "net" else cur["01"]
    known = any(cur.get(c) for c in ("01", "10", "11", "22", "23", "25", "26", "31", "32"))
    return first + cur["22"] + cur["31"], known, basis


def _loss_pool(conn, tid, P, year):
    carry = P.num("cit_loss_carry_years", f"{year}-12-31")
    manual = {r["loss_year"]: dict(r) for r in conn.execute(
        "SELECT loss_year, amount, used_prior, note FROM tax_cit_losses WHERE tenant_id=?", (tid,))}
    derived = {r["year"]: r["loss_created"] for r in conn.execute(
        "SELECT year, loss_created FROM tax_cit_bookings WHERE tenant_id=? AND scope='Y' AND loss_created>0", (tid,))}
    used = {r["loss_year"]: r["u"] for r in conn.execute(
        "SELECT u.loss_year, SUM(u.amount) AS u FROM tax_cit_loss_use u JOIN tax_cit_bookings b"
        " ON b.tenant_id=u.tenant_id AND b.year=u.use_year AND b.scope='Y' WHERE u.tenant_id=? AND u.use_year<? GROUP BY u.loss_year", (tid, year))}
    items = []
    for ly in sorted(set(manual) | set(derived)):
        if ly in manual:
            amount, prior, src, note = manual[ly]["amount"], manual[ly]["used_prior"], "manual", manual[ly]["note"]
        else:
            amount, prior, src, note = derived[ly], 0, "booking", "Lỗ tính từ quyết toán đã ghi sổ trong hệ thống"
        last_year = ly + carry
        eligible = ly < year <= last_year
        remaining = max(0, amount - prior - used.get(ly, 0))
        items.append({"loss_year": ly, "amount": amount, "used_prior": prior, "used_in_system": used.get(ly, 0), "remaining": remaining,
                      "last_year": last_year, "eligible": eligible, "expired": year > last_year, "source": src, "note": note})
    return items, carry


def _booked(conn, tid, year):
    return {r["scope"]: dict(r) for r in conn.execute(
        "SELECT b.scope, b.voucher_id, b.amount, b.tax_ytd, b.loss_created, b.created_at, v.no FROM tax_cit_bookings b"
        " LEFT JOIN vouchers v ON v.id=b.voucher_id AND v.tenant_id=b.tenant_id WHERE b.tenant_id=? AND b.year=?", (tid, year))}


def _cit_deadline(P, year, scope):
    if scope == "Y":
        mth = P.at("cit_final_deadline_month", f"{year + 1:04d}-03-01")
        if not mth:
            return None
        return _next_workday(_last_day(year + 1, int(mth["value"]))).isoformat()
    qn = int(scope[1])
    y, mo = (year + 1, 1) if qn == 4 else (year, qn * 3 + 1)
    if P.text("cit_provisional_deadline_rule", f"{y:04d}-{mo:02d}-01") != "eom_first_month_next_quarter":
        return None
    return _next_workday(_last_day(y, mo)).isoformat()


def _expense_account_or_blank(conn, tid):
    try:
        return _cit_expense_account(conn, tid)
    except ApiError:
        return ""


def cit_result(conn, tid, year, scope, P=None):
    P = P or Params(conn, tid)
    on = f"{year:04d}-12-31"
    first = P.min_from("cit_rate_")
    if f"{year:04d}-01-01" < first:
        raise ApiError(400, f"Công cụ chỉ hỗ trợ kỳ tính thuế TNDN từ năm {first[:4]} (Luật Thuế TNDN 67/2025/QH15)")
    frm, to = _scope_range(year, scope)
    st = statements.build(conn, tid, "B02-DN", frm=frm, to=to)
    cur = {r["code"]: (r["cur"] or 0) for r in st["rows"] if r["code"]}
    a1 = cur["50"]
    adj = _cit_adj_get(conn, tid, year, scope)
    warnings = []
    std, t1m, t1r, t2m, t2r = (P.num(c, on) for c in ("cit_rate_standard", "cit_tier1_max_turnover", "cit_tier1_rate", "cit_tier2_max_turnover", "cit_tier2_rate"))
    allowed = {std, t1r, t2r}
    turnover, known, basis = _prev_turnover(conn, tid, P, year)
    scaled = _half_up(turnover * 12, adj["prev_months"]) if adj["prev_months"] != 12 else turnover
    if adj["linked"]:
        rate, rate_note = std, "Doanh nghiệp được đánh dấu thuộc diện loại trừ thuế suất ưu đãi theo quy mô (công ty con hoặc có quan hệ liên kết); áp dụng thuế suất phổ thông."
    elif adj["rate_override"] is not None:
        if adj["rate_override"] not in allowed:
            raise ApiError(409, "Thuế suất ghi đè không còn nằm trong bảng tham số; hãy nhập lại")
        rate, rate_note = adj["rate_override"], "Thuế suất do người dùng chọn (ví dụ doanh nghiệp mới thành lập tự xác định theo doanh thu dự kiến)."
    elif not known:
        rate, rate_note = std, f"Không có số liệu kết quả kinh doanh năm {year - 1}: tạm áp dụng thuế suất phổ thông. Doanh nghiệp mới thành lập tự xác định theo doanh thu dự kiến và chọn ở ô thuế suất."
        warnings.append({"code": "rate_unknown", "level": "warn", "message": rate_note, "count": 1, "items": []})
    elif scaled <= t1m:
        rate, rate_note = t1r, f"Tổng doanh thu năm {year - 1} là {_vnd(scaled)} đ, không quá {_vnd(t1m)} đ."
    elif scaled <= t2m:
        rate, rate_note = t2r, f"Tổng doanh thu năm {year - 1} là {_vnd(scaled)} đ, trên {_vnd(t1m)} đ đến {_vnd(t2m)} đ."
    else:
        rate, rate_note = std, f"Tổng doanh thu năm {year - 1} là {_vnd(scaled)} đ, trên {_vnd(t2m)} đ."
    if rate != std and not adj["linked"]:
        warnings.append({"code": "rate_exclusion", "level": "warn", "count": 1, "items": [],
                         "message": "Thuế suất ưu đãi theo quy mô không áp dụng cho công ty con hoặc doanh nghiệp có quan hệ liên kết không đủ điều kiện về doanh thu; hãy tự kiểm tra và đánh dấu nếu thuộc diện này."})
    pool, carry = _loss_pool(conn, tid, P, year)
    b1 = adj["b4"] + adj["b7"]
    b8 = adj["b12"]
    b13 = a1 + b1 - b8
    c1 = b13
    c2 = adj["c2"]
    pre_loss = c1 - c2
    avail = sum(x["remaining"] for x in pool if x["eligible"])
    c3 = min(avail, max(pre_loss, 0))
    uses, left = [], c3
    for x in pool:
        if not x["eligible"] or left <= 0:
            continue
        u = min(x["remaining"], left)
        if u > 0:
            uses.append({"loss_year": x["loss_year"], "amount": u}); left -= u
    c4 = pre_loss - c3
    base = max(c4, 0)
    tax = _tax_rate_amount(base, rate)
    loss_created = max(-pre_loss, 0) if scope == "Y" else 0
    booked = _booked(conn, tid, year)
    idx = SCOPES.index(scope)
    cum_before = sum(booked[s]["amount"] for s in SCOPES[:idx] if s in booked)
    delta = tax - cum_before
    later = [s for s in SCOPES[idx + 1:] if s in booked]
    g2_sug = _sum_dc(conn, tid, ["3334"], frm=f"{year:04d}-01-01", upto=f"{year:04d}-12-31", skip_cit=True)[0]
    g2 = adj["g2"] if adj["g2"] is not None else g2_sug
    if any(x["eligible"] for x in pool) or any(x["expired"] for x in pool):
        warnings.append({"code": "loss_check", "level": "warn", "count": 1, "items": [],
                         "message": "Số lỗ còn được chuyển = số lỗ phát sinh trừ số đã dùng (do bạn nhập hoặc đã ghi sổ quyết toán trong hệ thống). Hãy đối chiếu với phụ lục chuyển lỗ các năm trước."})
    expired = [x for x in pool if x["expired"] and x["remaining"] > 0]
    if expired:
        warnings.append({"code": "loss_expired", "level": "warn", "count": len(expired),
                         "items": [f"Lỗ năm {x['loss_year']}: {_vnd(x['remaining'])} đ, hết hạn chuyển sau năm {x['last_year']}" for x in expired],
                         "message": f"Có khoản lỗ quá thời hạn chuyển lỗ ({carry} năm); không được trừ vào thu nhập năm {year}"})
    if scope == "Y":
        e1 = tax
        if e1 > 0 and g2 * 100 < e1 * (P.num("cit_provisional_min_pct", f"{year + 1:04d}-03-01") if P.at("cit_provisional_min_pct", f"{year + 1:04d}-03-01") else 0):
            warnings.append({"code": "provisional_low", "level": "warn", "count": 1, "items": [],
                             "message": "Số thuế đã tạm nộp thấp hơn mức tối thiểu so với số quyết toán; có thể phát sinh tiền chậm nộp (chỉ cảnh báo, chưa tính)."})
    if later:
        warnings.append({"code": "later_booked", "level": "warn", "count": len(later), "items": later,
                         "message": "Các kỳ sau đã ghi sổ; muốn ghi sổ lại kỳ này phải xóa ghi sổ của kỳ sau trước."})
    st_s, st_u = "secondary", "unverified"
    lines = [
        ("A1", "Tổng lợi nhuận kế toán trước thuế (chỉ tiêu 50 của báo cáo kết quả kinh doanh)", a1, 1, True, st_s, ""),
        ("B1", "Điều chỉnh tăng tổng lợi nhuận trước thuế (B1 = B2+...+B7; công cụ chỉ có B4 và B7)", b1, 1, False, st_s, ""),
        ("B4", "Các khoản chi không được trừ khi xác định thu nhập chịu thuế (người dùng nhập)", adj["b4"], 2, False, st_s, ""),
        ("B7", "Các khoản điều chỉnh làm tăng lợi nhuận trước thuế khác (người dùng nhập)", adj["b7"], 2, False, st_s, ""),
        ("B8", "Điều chỉnh giảm tổng lợi nhuận trước thuế (B8 = B9+...+B12; công cụ chỉ có B12)", b8, 1, False, st_s, ""),
        ("B12", "Các khoản điều chỉnh làm giảm lợi nhuận trước thuế khác (người dùng nhập)", adj["b12"], 2, False, st_s, ""),
        ("B13", "Tổng thu nhập chịu thuế (B13 = A1 + B1 - B8)", b13, 1, True, st_s, ""),
        ("B14", "Thu nhập chịu thuế từ hoạt động sản xuất kinh doanh (chưa hỗ trợ chuyển nhượng bất động sản, B15 = 0)", b13, 1, False, st_s, ""),
        ("C1", "Thu nhập chịu thuế (C1 = B14)", c1, 1, False, st_s, ""),
        ("C2", "Thu nhập miễn thuế (người dùng nhập)", c2, 1, False, st_s, ""),
        ("C3", "Chuyển lỗ (C3 = C3a + C3b; công cụ chỉ có C3a, lỗ từ hoạt động sản xuất kinh doanh các năm trước)", c3, 1, False, st_s,
         "Tạm chuyển lỗ khi tạm tính quý, chuyển chính thức khi quyết toán năm." if scope != "Y" else ""),
        ("C4", "Thu nhập tính thuế (C4 = C1 - C2 - C3; âm là lỗ của kỳ)", c4, 1, True, st_s, ""),
        ("C5", "Trích lập quỹ khoa học và công nghệ (chưa hỗ trợ, bằng 0)", 0, 1, False, st_u, "Chưa hỗ trợ."),
        ("C6", "Thu nhập tính thuế sau khi trích lập quỹ (C6 = C4 - C5)", c4, 1, False, st_s, ""),
        ("C7", "Thu nhập tính thuế áp dụng thuế suất phổ thông (phần dương của C6)", base, 2, False, st_s,
         "Mẫu 2026 dùng C7, C7a, C8, C8a cho thuế suất; công cụ chỉ dùng một mức thuế suất theo quy mô."),
        ("C7a", f"Thuế suất áp dụng (%): {rate_note}", rate, 2, False, st_u, "Cột nhãn C7a ở mẫu 2026 không in giá trị; thuế suất lấy từ bảng tham số."),
        ("C9", "Thuế TNDN tính theo thuế suất (C9 = C7 x C7a, làm tròn nửa lên)", tax, 1, True, st_s, ""),
        ("C10", "Thuế TNDN được ưu đãi, miễn, giảm (chưa hỗ trợ, bằng 0)", 0, 1, False, st_u, "Chưa hỗ trợ ưu đãi, miễn giảm, thuế đã nộp ở nước ngoài (C10 đến C16)."),
        ("C17", "Thuế TNDN phải nộp của hoạt động sản xuất kinh doanh (C17 = C9 - C10 - C14 - C15 - C16)", tax, 1, True, st_s, ""),
    ]
    if scope == "Y":
        lines += [("E1", "Thuế TNDN phải nộp quyết toán của hoạt động sản xuất kinh doanh (E1 = C17; E = E1)", tax, 1, True, st_s, ""),
                  ("G2", "Thuế TNDN đã tạm nộp trong năm (gợi ý từ phát sinh Nợ TK 3334, người dùng có thể ghi đè)", g2, 1, False, st_s,
                   f"Gợi ý từ sổ cái: {_vnd(g2_sug)} đ; gồm cả tiền nộp của năm trước nếu có, cần kiểm tra."),
                  ("H1", "Chênh lệch phải nộp và đã tạm nộp (H1 = E1 + E5 - G2; âm là nộp thừa)", tax - g2, 1, False, st_s, ""),
                  ("I1", "Thuế TNDN còn phải nộp đến hạn nộp hồ sơ quyết toán (I1 = E1 + E5 - G1 - G2; G1 = 0)", tax - g2, 1, True, st_s, "")]
    rows = [{"code": c, "label": lb, "value": val, "level": lv, "bold": bd, "status": s, "note": n} for c, lb, val, lv, bd, s, n in lines]
    return {
        "year": year, "scope": scope, "from": frm, "to": to, "today": today(), "disclaimer": DISCLAIMER,
        "rows": rows, "rate": rate, "rate_note": rate_note, "prev_turnover": {"year": year - 1, "value": turnover, "scaled": scaled, "known": known, "basis": basis,
                                                                              "tier1_max": t1m, "tier2_max": t2m, "months": adj["prev_months"]},
        "summary": {"a1": a1, "b13": b13, "c1": c1, "c2": c2, "c3": c3, "c4": c4, "tax_ytd": tax, "booked_before": cum_before, "delta": delta,
                    "tax_booked_b02": cur["51"], "loss_created": loss_created, "g2": g2, "g2_suggested": g2_sug},
        "adjustments": adj, "adjustment_labels": CIT_ADJ_INT, "rate_choices": sorted(allowed), "losses": pool, "loss_uses": uses,
        "booked": booked.get(scope), "booked_all": booked, "deadline": _cit_deadline(P, year, scope), "warnings": warnings,
        "can_book": not later, "expense_account": _expense_account_or_blank(conn, tid),
    }


def _cit_csv(d):
    return csv_response(["Chỉ tiêu", "Nội dung", "Giá trị", "Trạng thái kiểm chứng"], [[r["code"], r["label"], r["value"], r["status"]] for r in d["rows"]],
                        f"{today().replace('-', '.')}-Thue_TNDN_{d['year']}_{d['scope']}.csv")


@route("GET", "/api/tax/cit/calc", role="viewer")
def h_cit_calc(ctx, m, q, b):
    year = _q_int(q.get("year"), "Năm", 2000, 2100)
    d = cit_result(ctx.conn, ctx.tid, year, _need_scope(q.get("scope")))
    return _cit_csv(d) if q.get("format") == "csv" else d


@route("PUT", "/api/tax/cit/adjustments", role="accountant")
def h_cit_adj(ctx, m, q, b):
    b = need_body(b)
    year = need_int(b.get("year"), "Năm", 2000, 2100)
    scope = _need_scope(b.get("scope"))
    vals = b.get("values")
    if not isinstance(vals, dict) or len(vals) > 20:
        raise ApiError(400, "Cần có values là một đối tượng các giá trị nhập")
    clean = {}
    for k, v in vals.items():
        if k in CIT_ADJ_INT:
            clean[k] = need_int(v, CIT_ADJ_INT[k].split("]")[0] + "]", 0, MAX_INT)
        elif k == "g2":
            clean[k] = None if v is None else need_int(v, "Thuế đã tạm nộp", 0, MAX_INT)
        elif k == "rate_override":
            clean[k] = None if v is None else need_int(v, "Thuế suất", 0, 100)
        elif k == "linked":
            if not isinstance(v, bool):
                raise ApiError(400, "Giá trị linked phải là true hoặc false")
            clean[k] = v
        elif k == "prev_months":
            clean[k] = need_int(v, "Số tháng hoạt động năm trước", 1, 12)
        else:
            raise ApiError(400, f"Giá trị nhập không hợp lệ: {str(k)[:20]}")
    conn = ctx.conn
    with db.tx(conn):
        P = Params(conn, ctx.tid)
        if f"{year:04d}-01-01" < P.min_from("cit_rate_"):
            raise ApiError(400, "Năm nằm ngoài phạm vi hỗ trợ")
        if clean.get("rate_override") is not None:
            on = f"{year:04d}-12-31"
            if clean["rate_override"] not in {P.num("cit_rate_standard", on), P.num("cit_tier1_rate", on), P.num("cit_tier2_rate", on)}:
                raise ApiError(400, "Thuế suất phải là một trong các mức trong bảng tham số")
        if scope in _booked(conn, ctx.tid, year):
            ledger.assert_unlocked(ledger.get_settings(conn, ctx.tid), _scope_range(year, scope)[1])
        row = conn.execute("SELECT data FROM tax_cit_adj WHERE tenant_id=? AND year=? AND scope=?", (ctx.tid, year, scope)).fetchone()
        cur = _load_json(row, {})
        for k, v in clean.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        if row is None:
            quota(conn, "tax_cit_adj", ctx.tid, "kỳ có điều chỉnh thuế TNDN")
        conn.execute("INSERT INTO tax_cit_adj(tenant_id,year,scope,data,updated_by,updated_at) VALUES(?,?,?,?,?,?)"
                     " ON CONFLICT(tenant_id,year,scope) DO UPDATE SET data=excluded.data, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                     (ctx.tid, year, scope, json.dumps(cur, sort_keys=True), ctx.user["id"], now()))
        aud.audit(conn, ctx.tid, ctx.user, "tax.cit_adjust", "tax_cit", f"{year}-{scope}", ", ".join(f"{k}={v}" for k, v in sorted(cur.items()))[:300])
        return cit_result(conn, ctx.tid, year, scope, P)


def _cit_expense_account(conn, tid):
    """Tài khoản chi tiết ghi chi phí thuế TNDN hiện hành: 8211 nếu hạch toán được, nếu không thì 82111."""
    for code in ("8211", "82111"):
        a = conn.execute("SELECT postable, active FROM accounts WHERE tenant_id=? AND code=?", (tid, code)).fetchone()
        if a and a["postable"] and a["active"]:
            return code
    raise ApiError(409, "Không có tài khoản chi tiết chi phí thuế TNDN hiện hành (8211 hoặc 82111) đang sử dụng")


@route("POST", "/api/tax/cit/book", role="accountant")
def h_cit_book(ctx, m, q, b):
    """Ghi sổ chi phí thuế TNDN hiện hành (Nợ 8211 Có 3334) của kỳ: số lũy kế trừ số đã ghi sổ các kỳ trước trong năm. Ghi lại thì thay chứng từ cũ."""
    b = need_body(b)
    year = need_int(b.get("year"), "Năm", 2000, 2100)
    scope = _need_scope(b.get("scope"))
    conn = ctx.conn
    with db.tx(conn):
        P = Params(conn, ctx.tid)
        d = cit_result(conn, ctx.tid, year, scope, P)
        if not d["can_book"]:
            raise ApiError(409, "Các kỳ sau của năm đã ghi sổ; hãy xóa ghi sổ của kỳ sau trước khi ghi lại kỳ này")
        exp = _cit_expense_account(conn, ctx.tid)
        old = conn.execute("SELECT voucher_id FROM tax_cit_bookings WHERE tenant_id=? AND year=? AND scope=?", (ctx.tid, year, scope)).fetchone()
        if old and old["voucher_id"]:
            ledger.delete_voucher_tx(conn, ctx.user, old["voucher_id"])
        conn.execute("DELETE FROM tax_cit_bookings WHERE tenant_id=? AND year=? AND scope=?", (ctx.tid, year, scope))
        conn.execute("DELETE FROM tax_cit_loss_use WHERE tenant_id=? AND use_year=?", (ctx.tid, year)) if scope == "Y" else None
        s = d["summary"]
        delta, vid, no = s["delta"], None, ""
        label = f"quyết toán năm {year}" if scope == "Y" else f"quý {scope[1]}/{year} (lũy kế từ đầu năm)"
        if delta != 0:
            line = ({"description": f"Chi phí thuế TNDN hiện hành {label}", "debit_account": exp, "credit_account": "3334", "amount": delta} if delta > 0 else
                    {"description": f"Điều chỉnh giảm chi phí thuế TNDN hiện hành {label}", "debit_account": "3334", "credit_account": exp, "amount": -delta})
            vid = ledger.save_voucher_tx(conn, ctx.user, None, {"date": d["to"], "description": f"Chi phí thuế TNDN hiện hành {label}", "lines": [line]},
                                         vtype="tax", post=True)
            no = conn.execute("SELECT no FROM vouchers WHERE id=? AND tenant_id=?", (vid, ctx.tid)).fetchone()["no"]
        quota(conn, "tax_cit_bookings", ctx.tid, "bản ghi ghi sổ thuế TNDN") if not old else None
        conn.execute("INSERT INTO tax_cit_bookings(tenant_id,year,scope,voucher_id,amount,tax_ytd,loss_created,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (ctx.tid, year, scope, vid, delta, s["tax_ytd"], s["loss_created"], now()))
        if scope == "Y":
            for u in d["loss_uses"]:
                conn.execute("INSERT INTO tax_cit_loss_use(tenant_id,loss_year,use_year,amount) VALUES(?,?,?,?)", (ctx.tid, u["loss_year"], year, u["amount"]))
        aud.audit(conn, ctx.tid, ctx.user, "tax.cit_book", "tax_cit", f"{year}-{scope}", f"{label}; thuế lũy kế {s['tax_ytd']}; ghi sổ {delta}; {no or 'không có chứng từ'}")
    return {"year": year, "scope": scope, "delta": delta, "tax_ytd": s["tax_ytd"], "voucher_id": vid, "voucher_no": no, "replaced": bool(old)}


@route("DELETE", "/api/tax/cit/book", role="accountant")
def h_cit_book_delete(ctx, m, q, b):
    year = _q_int(q.get("year"), "Năm", 2000, 2100)
    scope = _need_scope(q.get("scope"))
    conn = ctx.conn
    with db.tx(conn):
        booked = _booked(conn, ctx.tid, year)
        if scope not in booked:
            raise ApiError(404, "Kỳ này chưa ghi sổ")
        if [s for s in SCOPES[SCOPES.index(scope) + 1:] if s in booked]:
            raise ApiError(409, "Chỉ xóa được ghi sổ của kỳ gần nhất; hãy xóa các kỳ sau trước")
        vid = booked[scope]["voucher_id"]
        if vid:
            ledger.delete_voucher_tx(conn, ctx.user, vid)
        conn.execute("DELETE FROM tax_cit_bookings WHERE tenant_id=? AND year=? AND scope=?", (ctx.tid, year, scope))
        if scope == "Y":
            conn.execute("DELETE FROM tax_cit_loss_use WHERE tenant_id=? AND use_year=?", (ctx.tid, year))
        aud.audit(conn, ctx.tid, ctx.user, "tax.cit_book_delete", "tax_cit", f"{year}-{scope}", "")
    return {"ok": True}


@route("GET", "/api/tax/cit/losses", role="viewer")
def h_losses(ctx, m, q, b):
    year = _q_int(q.get("year"), "Năm", 2000, 2100)
    P = Params(ctx.conn, ctx.tid)
    pool, carry = _loss_pool(ctx.conn, ctx.tid, P, year)
    return {"year": year, "carry_years": carry, "rows": pool, "available": sum(x["remaining"] for x in pool if x["eligible"])}


@route("PUT", "/api/tax/cit/losses", role="accountant")
def h_loss_save(ctx, m, q, b):
    b = need_body(b)
    ly = need_int(b.get("loss_year"), "Năm phát sinh lỗ", 1990, 2100)
    amount = need_int(b.get("amount"), "Số lỗ", 1, MAX_INT)
    prior = need_int(b.get("used_prior") or 0, "Số lỗ đã dùng các năm trước", 0, MAX_INT)
    if prior > amount:
        raise ApiError(400, "Số lỗ đã dùng không được vượt số lỗ phát sinh")
    note = need_str(b.get("note"), "Ghi chú", 200, False)
    conn = ctx.conn
    with db.tx(conn):
        if conn.execute("SELECT 1 FROM tax_cit_losses WHERE tenant_id=? AND loss_year=?", (ctx.tid, ly)).fetchone() is None:
            quota(conn, "tax_cit_losses", ctx.tid, "khoản lỗ chuyển")
        conn.execute("INSERT INTO tax_cit_losses(tenant_id,loss_year,amount,used_prior,note) VALUES(?,?,?,?,?)"
                     " ON CONFLICT(tenant_id,loss_year) DO UPDATE SET amount=excluded.amount, used_prior=excluded.used_prior, note=excluded.note",
                     (ctx.tid, ly, amount, prior, note))
        aud.audit(conn, ctx.tid, ctx.user, "tax.cit_loss_save", "tax_cit_loss", ly, f"{ly}; {amount}; đã dùng {prior}")
    return {"ok": True}


@route("DELETE", "/api/tax/cit/losses", role="accountant")
def h_loss_delete(ctx, m, q, b):
    ly = _q_int(q.get("loss_year"), "Năm phát sinh lỗ", 1990, 2100)
    conn = ctx.conn
    with db.tx(conn):
        r = conn.execute("DELETE FROM tax_cit_losses WHERE tenant_id=? AND loss_year=?", (ctx.tid, ly))
        if r.rowcount == 0:
            raise ApiError(404, "Không có khoản lỗ này")
        aud.audit(conn, ctx.tid, ctx.user, "tax.cit_loss_delete", "tax_cit_loss", ly, "")
    return {"ok": True}
