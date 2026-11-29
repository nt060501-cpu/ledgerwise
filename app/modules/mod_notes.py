"""API bản thuyết minh báo cáo tài chính (Mẫu B09-DN) bản nháp: lõi tính ở app/notes.py. Chỉ đọc sổ cái, không ghi dữ liệu."""
import datetime
import re

from .. import notes
from ..util import ApiError
from ..web import csv_response, period, route

CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")
MAX_DAYS = 3660          # 120 tháng
LEAD_RE = re.compile(r"^[-+]\s+")


def _csv_rows(d):
    """Mọi bảng ở dạng dòng dài: mục, tiêu đề, loại, chỉ tiêu, cột, giá trị (ô chưa có số liệu để trống, loại là "Cần bổ sung")."""
    rows = []
    for s in d["sections"]:
        head = [s["no"], s["title"]]
        if s["kind"] == "table":
            cols = s["columns"][1:]
            for r in s["rows"]:
                label = LEAD_RE.sub("", r["label"])
                if r["head"] or not cols:
                    rows.append(head + ["Tiêu đề dòng", label, "", ""])
                    continue
                for c, v in zip(cols, r["values"]):
                    name = f"{c['group']} - {c['label']}" if c["group"] else c["label"]
                    rows.append(head + ["Số liệu" if v is not None else "Cần bổ sung", label, name, "" if v is None else v])
        else:
            rows.append(head + ["Cần bổ sung", "Mục tường thuật hoặc chưa có số liệu trong hệ thống", "", ""])
        if s["note"]:
            rows.append(head + ["Ghi chú", s["note"], "", ""])
        for rq in s["requires"]:
            rows.append(head + ["Việc cần bổ sung", rq, "", ""])
    for c in d["checks"]:
        rows.append([c["no"], "Đối chiếu chéo", "Đạt" if c["ok"] else "Không đạt", c["message"], "", ""])
    for w in d["warnings"]:
        rows.append(["", "Cảnh báo", "Cảnh báo", w, "", ""])
    return rows


@route("GET", "/api/statements/b09", role="viewer")
def h_b09(ctx, m, q, b):
    frm, to = period(q)
    branch = q.get("branch") or None
    if branch is not None and not CODE_RE.fullmatch(branch):
        raise ApiError(400, "Mã chi nhánh không hợp lệ")
    y = int(frm[:4])
    if y < 2003 or y > 2100:
        raise ApiError(400, "Năm bắt đầu kỳ báo cáo phải từ 2003 đến 2100")
    if (datetime.date.fromisoformat(to) - datetime.date.fromisoformat(frm)).days > MAX_DAYS:
        raise ApiError(400, "Kỳ báo cáo tối đa 120 tháng")
    d = notes.build(ctx.conn, ctx.tid, frm, to, branch)
    if q.get("format") == "csv":
        return csv_response(["Mục", "Tiêu đề mục", "Loại", "Chỉ tiêu hoặc nội dung", "Cột", "Giá trị"], _csv_rows(d), f"b09-dn-{frm}-{to}.csv")
    return d
