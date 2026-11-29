"""Tập hợp chi phí và tính giá thành sản phẩm, dịch vụ (Thông tư 99/2025/TT-BTC: TK 154, 621, 622, 623, 627, 155).

Luồng một tháng: (1) tập hợp chi phí theo đối tượng từ các dòng bút toán đã ghi sổ có mã đối tượng (trường object);
(2) phân bổ chi phí chưa gắn đối tượng (thường là TK 627) theo tiêu thức người dùng chọn; (3) trừ dở dang cuối kỳ nhập
tay, cộng dở dang đầu kỳ lấy từ số dư TK 154 theo đối tượng của sổ cái; (4) ghi sổ hai chứng từ loại 'costing':
kết chuyển Nợ 154 Có 621, 622, 623, 627 và nhập kho thành phẩm Nợ 155 Có 154 (hoặc dịch vụ, công trình Nợ 632 Có 154).

Mọi số tiền là số nguyên đồng, làm tròn nửa lên. Tính lại cùng kỳ xóa hai chứng từ cũ rồi lập mới trong một giao dịch
db.tx nên không nhân đôi và không mất dữ liệu khi lỗi. Các giả định kế toán xem docs/2026.11.23-Mo_Dun_Gia_Thanh.md.
"""
import calendar
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation

from .. import audit as aud, db, ledger
from ..util import ApiError, need_int, need_str, now, today
from ..web import csv_response, need_body, quota, register_quota, route

db.register_schema("""
CREATE TABLE IF NOT EXISTS cost_objects(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('product','service','project')),
  item_id INTEGER REFERENCES items(id),
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS cost_periods(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  month TEXT NOT NULL,
  inputs TEXT NOT NULL DEFAULT '{}',
  kc_voucher_id INTEGER, nk_voucher_id INTEGER,
  kc_total INTEGER NOT NULL DEFAULT 0, nk_total INTEGER NOT NULL DEFAULT 0,
  posted_at TEXT, posted_by INTEGER,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(tenant_id, month)
);
CREATE TABLE IF NOT EXISTS cost_results(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  month TEXT NOT NULL, object_code TEXT NOT NULL,
  wip_open INTEGER NOT NULL, c621 INTEGER NOT NULL, c622 INTEGER NOT NULL, c623 INTEGER NOT NULL,
  c627 INTEGER NOT NULL, c154 INTEGER NOT NULL, wip_close INTEGER NOT NULL, cost INTEGER NOT NULL,
  output_milli INTEGER NOT NULL, unit_cost INTEGER NOT NULL, rounding_diff INTEGER NOT NULL,
  PRIMARY KEY(tenant_id, month, object_code)
);
CREATE INDEX IF NOT EXISTS ix_cost_results_obj ON cost_results(tenant_id, object_code, month);
""")
register_quota("cost_objects", 2000)
register_quota("cost_periods", 1200)
register_quota("cost_results", 500000)

GROUPS = ("621", "622", "623", "627")
GROUP_LABEL = {"621": "Chi phí nguyên liệu, vật liệu trực tiếp", "622": "Chi phí nhân công trực tiếp",
               "623": "Chi phí sử dụng máy thi công", "627": "Chi phí sản xuất chung"}
WIP = "154"
COGS = "632"
KINDS = {"product": "Sản phẩm nhập kho", "service": "Dịch vụ", "project": "Công trình"}
BASES = {"cost621": "Theo chi phí nguyên liệu, vật liệu trực tiếp (TK 621)",
         "cost622": "Theo chi phí nhân công trực tiếp (TK 622)",
         "output": "Theo sản lượng hoàn thành", "manual": "Nhập tay theo từng tài khoản"}
DEFAULT_BASIS = "output"
MAX_OBJECTS = 2000
MONEY_MAX = 10**13
MAX_LINES = ledger.MAX_AUTO_ROWS
OBJ_RE = ledger.OBJ_RE
_MONTH_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_QTY_RE = re.compile(r"[0-9]{1,10}(\.[0-9]{1,3})?")
_LEAF_RE = re.compile(r"[0-9]{3,10}")
_MISSING = object()


# ===================== tiện ích =====================
def need_month_str(v, label="Tháng"):
    if not isinstance(v, str) or not _MONTH_RE.fullmatch(v) or not "2000-01" <= v <= "2100-12":
        raise ApiError(400, f"{label} không hợp lệ (cần dạng YYYY-MM, từ 2000-01 đến 2100-12)")
    return v


def month_end(m):
    y, mo = int(m[:4]), int(m[5:])
    return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}"


def _mm(m):
    return f"{m[5:]}/{m[:4]}"


def _vnd(n):
    return f"{n:,}".replace(",", ".")


def _qty_str(milli):
    return f"{milli // 1000}.{milli % 1000:03d}".rstrip("0").rstrip(".")


def need_output(v, label):
    """Sản lượng không âm, tối đa 3 chữ số thập phân; trả về đơn vị phần nghìn. Chỉ chấp nhận số hoặc chuỗi ASCII."""
    if v is None or v == "":
        return 0
    if isinstance(v, bool):
        raise ApiError(400, f"{label} không hợp lệ")
    if isinstance(v, str):
        if not _QTY_RE.fullmatch(v):
            raise ApiError(400, f"{label} không hợp lệ (số không âm, tối đa 3 chữ số thập phân)")
        d = Decimal(v)
    elif isinstance(v, (int, float)):
        try:
            d = Decimal(repr(v))
        except InvalidOperation:
            raise ApiError(400, f"{label} không hợp lệ")
        if not d.is_finite() or d < 0:
            raise ApiError(400, f"{label} phải là số không âm")
    else:
        raise ApiError(400, f"{label} không hợp lệ")
    if d > Decimal(10**9):
        raise ApiError(400, f"{label} không được vượt quá 1.000.000.000")
    milli = d * 1000
    if milli != milli.to_integral_value():
        raise ApiError(400, f"{label} chỉ được tối đa 3 chữ số thập phân")
    return int(milli)


def allocate(total, weights):
    """Phân bổ số nguyên `total` (có thể âm) cho các đối tượng theo trọng số không âm.

    Mỗi phần = làm tròn nửa lên (total x trọng số / tổng trọng số); phần dư (hoặc thiếu) dồn vào đối tượng có trọng số lớn
    nhất (bằng nhau thì lấy mã nhỏ hơn theo thứ tự chữ cái) để tổng khớp tuyệt đối. Nếu phép dồn làm phần của đối tượng
    đó âm (chỉ xảy ra khi số tiền nhỏ hơn số đối tượng), dùng phương pháp phần dư lớn nhất để không có phần âm.
    Trả về (từ điển phần, mã đối tượng nhận phần dư hoặc None, phần dư đã dồn).
    """
    ks = {c: w for c, w in weights.items() if w > 0}
    s = sum(ks.values())
    if total == 0:
        return {c: 0 for c in weights}, None, 0
    if s <= 0:
        raise ValueError("tổng trọng số phải lớn hơn 0")
    sign, t = (1, total) if total > 0 else (-1, -total)
    out = {c: (2 * t * w + s) // (2 * s) for c, w in ks.items()}
    big = min(ks, key=lambda c: (-ks[c], c))
    diff = t - sum(out.values())
    out[big] += diff
    if out[big] < 0:
        out = {c: t * w // s for c, w in ks.items()}
        left = t - sum(out.values())
        for c in sorted(ks, key=lambda c: (-(t * ks[c] % s), -ks[c], c))[:left]:
            out[c] += 1
        big, diff = None, 0
    return {c: sign * out.get(c, 0) for c in weights}, big, sign * diff


def unit_cost(cost, out_milli):
    """Giá thành đơn vị (đồng, làm tròn nửa lên) và phần dư làm tròn = giá thành - đơn giá x sản lượng (làm tròn nửa lên)."""
    if out_milli <= 0 or cost < 0:
        return 0, 0
    unit = (2 * cost * 1000 + out_milli) // (2 * out_milli)
    return unit, cost - (unit * out_milli + 500) // 1000


# ===================== dữ liệu đầu vào của một kỳ =====================
def norm_inputs(raw, codes, strict=True):
    """Chuẩn hóa dữ liệu nhập của kỳ: tiêu thức, dở dang cuối kỳ, sản lượng, số nhập tay.
    strict=False dùng khi đọc dữ liệu đã lưu (bỏ qua mã không còn hợp lệ thay vì báo lỗi)."""
    if raw is None or raw == "":
        raw = {}
    if not isinstance(raw, dict):
        raise ApiError(400, "Dữ liệu đầu vào của kỳ không hợp lệ")
    out = {"basis": {}, "objects": {}, "manual": {}}
    basis = {} if raw.get("basis") is None else raw["basis"]
    if not isinstance(basis, dict):
        raise ApiError(400, "Tiêu thức phân bổ không hợp lệ")
    for g, b in basis.items():
        if g not in GROUPS or not isinstance(b, str) or b not in BASES:
            if strict:
                raise ApiError(400, "Tiêu thức phân bổ không hợp lệ")
            continue
        out["basis"][g] = b
    objs = {} if raw.get("objects") is None else raw["objects"]
    if not isinstance(objs, dict) or len(objs) > MAX_OBJECTS:
        raise ApiError(400, "Danh sách đối tượng không hợp lệ hoặc quá dài")
    for code, v in objs.items():
        if code not in codes:
            if strict:
                raise ApiError(400, "Đối tượng chưa khai báo trong danh mục: " + (code[:20] if OBJ_RE.fullmatch(code[:20]) else "(mã không hợp lệ)"))
            continue
        if not isinstance(v, dict):
            raise ApiError(400, f"Dữ liệu của đối tượng {code} không hợp lệ")
        wip = v.get("wip_close")
        wip = need_int(0 if wip in (None, "") else wip, f"Dở dang cuối kỳ của {code}", 0, MONEY_MAX)
        if not strict and "output_milli" in v:     # dạng lưu trong cơ sở dữ liệu; đầu vào từ máy khách chỉ dùng "output"
            milli = need_int(v["output_milli"], f"Sản lượng của {code}", 0, 10**12)
        else:
            milli = need_output(v.get("output"), f"Sản lượng của {code}")
        if wip or milli:
            out["objects"][code] = {"wip_close": wip, "output_milli": milli}
    man = {} if raw.get("manual") is None else raw["manual"]
    if not isinstance(man, dict) or len(man) > 200:
        raise ApiError(400, "Số nhập tay không hợp lệ")
    for leaf, row in man.items():
        if not _LEAF_RE.fullmatch(leaf) or leaf[:3] not in GROUPS:
            if strict:
                raise ApiError(400, "Tài khoản của số nhập tay không hợp lệ (phải thuộc TK 621, 622, 623, 627)")
            continue
        if not isinstance(row, dict) or len(row) > MAX_OBJECTS:
            raise ApiError(400, f"Số nhập tay của TK {leaf} không hợp lệ")
        clean = {}
        for code, amt in row.items():
            if code not in codes:
                if strict:
                    raise ApiError(400, f"Số nhập tay của TK {leaf}: đối tượng chưa khai báo trong danh mục")
                continue
            n = need_int(0 if amt in (None, "") else amt, f"Số nhập tay TK {leaf} cho {code}", -MONEY_MAX, MONEY_MAX)
            if n:
                clean[code] = n
        if clean:
            out["manual"][leaf] = clean
    return out


def public_inputs(inputs):
    return {"basis": {g: inputs["basis"].get(g, DEFAULT_BASIS) for g in GROUPS},
            "objects": {c: {"wip_close": v["wip_close"], "output": _qty_str(v["output_milli"])} for c, v in inputs["objects"].items()},
            "manual": inputs["manual"]}


def _stored_inputs(period):
    if not period:
        return {}
    try:
        v = json.loads(period["inputs"])
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


# ===================== đọc sổ cái =====================
def _load_objects(conn, tid):
    return {r["code"]: dict(r) for r in conn.execute("SELECT * FROM cost_objects WHERE tenant_id=? ORDER BY code", (tid,))}


def _load_items(conn, tid, ids):
    ids = sorted(set(ids))
    out = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        ph = ",".join("?" * len(part))
        for r in conn.execute(f"SELECT id, code, name, unit, inv_account, active FROM items WHERE tenant_id=? AND id IN ({ph})", (tid, *part)):
            out[r["id"]] = dict(r)
    return out


def _get_period(conn, tid, month):
    return conn.execute("SELECT * FROM cost_periods WHERE tenant_id=? AND month=?", (tid, month)).fetchone()


def _skip_ids(period):
    return [x for x in ((period["kc_voucher_id"], period["nk_voucher_id"]) if period else ()) if x]


def _load_flows(conn, tid, month, skip):
    """Chi phí phát sinh trong tháng (chứng từ đã ghi sổ, trừ hai chứng từ giá thành của chính kỳ này) và dở dang đầu kỳ."""
    first, last = month + "-01", month_end(month)
    skip = list(skip) or [-1]
    ph = ",".join("?" * len(skip))
    direct, pools, d154, un154 = {}, {}, {}, 0
    q = ("SELECT l.account_code AS acct, l.object_code AS obj, SUM(l.debit - l.credit) AS n FROM voucher_lines l"
         " JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.tenant_id=? AND v.status='posted'"
         " AND v.date BETWEEN ? AND ? AND substr(l.account_code,1,3) IN ('621','622','623','627','154')"
         f" AND v.id NOT IN ({ph}) GROUP BY l.account_code, l.object_code")
    for r in conn.execute(q, (tid, tid, first, last, *skip)):
        acct, obj, n = r["acct"], r["obj"], r["n"]
        if n == 0:
            continue
        if acct.startswith(WIP):
            if obj:
                d154[obj] = d154.get(obj, 0) + n
            else:
                un154 += n
        elif obj:
            direct[(acct, obj)] = n
        else:
            pools[acct] = n
    open_by, open_un = {}, 0
    q = ("SELECT l.object_code AS obj, SUM(l.debit - l.credit) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
         " WHERE l.tenant_id=? AND v.tenant_id=? AND v.status='posted' AND v.date < ? AND substr(l.account_code,1,3)='154'"
         " GROUP BY l.object_code")
    for r in conn.execute(q, (tid, tid, first)):
        if r["obj"]:
            open_by[r["obj"]] = r["n"]
        else:
            open_un += r["n"]
    drafts = conn.execute(
        "SELECT COUNT(DISTINCT v.id) AS n FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id WHERE l.tenant_id=? AND v.tenant_id=?"
        " AND v.status='draft' AND v.date BETWEEN ? AND ? AND substr(l.account_code,1,3) IN ('621','622','623','627','154')",
        (tid, tid, first, last)).fetchone()["n"]
    return {"direct": direct, "pools": pools, "d154": d154, "un154": un154, "open_by": open_by, "open_un": open_un, "drafts": drafts}


# ===================== tính toán =====================
def calculate(objs, items, fl, inputs, ok_accts):
    """Tính tập hợp, phân bổ, giá thành và dựng bút toán. Hàm thuần: không đọc cơ sở dữ liệu."""
    issues, warns = [], []
    direct, pools, d154, open_by = fl["direct"], fl["pools"], fl["d154"], fl["open_by"]
    inp = inputs["objects"]
    data_codes = ({o for (_, o), n in direct.items() if n} | {o for o, n in d154.items() if n} | {o for o, n in open_by.items() if n})
    unknown = sorted(data_codes - set(objs))
    if unknown:
        issues.append("Mã đối tượng có số liệu trên sổ cái nhưng chưa khai báo trong danh mục: " + ", ".join(unknown[:10])
                      + (" và các mã khác" if len(unknown) > 10 else "") + ". Hãy khai báo mã hoặc sửa mã trên chứng từ.")
    parts = sorted(c for c, o in objs.items() if o["active"] or c in data_codes or inp.get(c))
    P = {}
    for c in parts:
        o = objs[c]
        P[c] = {"code": c, "name": o["name"], "kind": o["kind"], "active": bool(o["active"]), "item_id": o["item_id"],
                "wip_open": open_by.get(c, 0), "direct": {g: 0 for g in GROUPS}, "alloc": {g: 0 for g in GROUPS},
                "d154": d154.get(c, 0), "wip_close": inp.get(c, {}).get("wip_close", 0),
                "output_milli": inp.get(c, {}).get("output_milli", 0)}
        if open_by.get(c, 0) < 0:
            warns.append(f"Dở dang đầu kỳ của đối tượng {c} đang âm ({_vnd(open_by[c])} đ): kiểm tra các chứng từ ghi có TK 154 đã gắn mã này.")
    leaf_amt = {}
    for (leaf, c), n in direct.items():
        if c in P:
            P[c]["direct"][leaf[:3]] += n
            leaf_amt[(leaf, c)] = leaf_amt.get((leaf, c), 0) + n
    # phân bổ chi phí chưa gắn đối tượng, lần lượt TK 621, 622, 623, 627; tiêu thức theo chi phí dùng số đã xác định đến lúc đó
    cur = {g: {c: P[c]["direct"][g] for c in parts} for g in GROUPS}
    basis = {g: inputs["basis"].get(g, DEFAULT_BASIS) for g in GROUPS}
    pool_rows = []
    for g in GROUPS:
        gp = sorted((a, n) for a, n in pools.items() if a[:3] == g and n)
        if not gp:
            continue
        b = basis[g]
        w = None
        if b != "manual":
            if b == "output":
                w = {c: P[c]["output_milli"] for c in parts}
            else:
                src = cur["621" if b == "cost621" else "622"]
                w = {c: max(0, src[c]) for c in parts}
        for leaf, amount in gp:
            row = {"account": leaf, "group": g, "amount": amount, "basis": b, "shares": {}, "remainder_to": None, "remainder": 0}
            if b == "manual":
                man = inputs["manual"].get(leaf, {})
                if any(c not in P for c in man):
                    issues.append(f"TK {leaf}: số nhập tay có đối tượng không nằm trong danh sách của kỳ.")
                shares = {c: man.get(c, 0) for c in parts}
                if sum(shares.values()) != amount:
                    issues.append(f"TK {leaf}: tổng số nhập tay {_vnd(sum(shares.values()))} đ khác chi phí cần phân bổ {_vnd(amount)} đ.")
                    shares = None
            elif sum(w.values()) <= 0:
                issues.append(f"TK {leaf}: chưa có cơ sở phân bổ ({BASES[b].lower()} của mọi đối tượng đều bằng 0). "
                              "Hãy nhập số liệu hoặc chọn tiêu thức khác.")
                shares = None
            else:
                shares, big, diff = allocate(amount, w)
                row["remainder_to"], row["remainder"] = big, diff
            if shares is not None:
                row["shares"] = shares
                for c, s in shares.items():
                    if s:
                        leaf_amt[(leaf, c)] = leaf_amt.get((leaf, c), 0) + s
                        P[c]["alloc"][g] += s
            pool_rows.append(row)
        for c in parts:
            cur[g][c] = P[c]["direct"][g] + P[c]["alloc"][g]
    # dở dang, giá thành, giá thành đơn vị
    rows, nk = [], []
    tot = {k: 0 for k in ("wip_open", "621", "622", "623", "627", "d154", "incurred", "wip_close", "cost")}
    for c in parts:
        p = P[c]
        amt = {g: p["direct"][g] + p["alloc"][g] for g in GROUPS}
        incurred = sum(amt.values()) + p["d154"]
        cost = p["wip_open"] + incurred - p["wip_close"]
        out = p["output_milli"]
        unit, rd = unit_cost(cost, out)
        r = {"code": c, "name": p["name"], "kind": p["kind"], "active": p["active"], "wip_open": p["wip_open"],
             "direct": p["direct"], "alloc": p["alloc"], "amount": amt, "d154": p["d154"], "incurred": incurred,
             "wip_close": p["wip_close"], "output": _qty_str(out), "output_milli": out, "cost": cost,
             "unit_cost": unit, "rounding_diff": rd}
        rows.append(r)
        if cost < 0:
            issues.append(f"Đối tượng {c}: dở dang cuối kỳ {_vnd(p['wip_close'])} đ lớn hơn dở dang đầu kỳ cộng chi phí phát sinh "
                          f"({_vnd(p['wip_open'] + incurred)} đ), giá thành âm.")
        elif cost > 0 and out == 0:
            issues.append(f"Đối tượng {c}: giá thành {_vnd(cost)} đ nhưng sản lượng hoàn thành bằng 0. Hãy nhập sản lượng "
                          "hoặc đưa phần chi phí này vào dở dang cuối kỳ.")
        elif cost == 0 and out > 0 and p["kind"] == "product":
            issues.append(f"Đối tượng {c}: có sản lượng nhập kho nhưng giá thành bằng 0, không lập được dòng nhập kho.")
        if cost > 0 and out > 0:
            if p["kind"] == "product":
                it = items.get(p["item_id"]) if p["item_id"] else None
                if it is None or not it["active"] or not it["inv_account"].startswith("155"):
                    issues.append(f"Đối tượng {c} là sản phẩm nhập kho nhưng chưa liên kết mặt hàng đang dùng có tài khoản kho thuộc TK 155.")
                else:
                    nk.append({"description": f"Nhập kho thành phẩm {it['code']} ({c})", "debit_account": it["inv_account"],
                               "credit_account": WIP, "amount": cost, "object": c, "item_id": it["id"], "quantity": _qty_str(out)})
            else:
                nk.append({"description": f"Giá thành {'dịch vụ' if p['kind'] == 'service' else 'công trình'} {c} hoàn thành",
                           "debit_account": COGS, "credit_account": WIP, "amount": cost, "object": c})
        for k, v in (("wip_open", p["wip_open"]), ("621", amt["621"]), ("622", amt["622"]), ("623", amt["623"]),
                     ("627", amt["627"]), ("d154", p["d154"]), ("incurred", incurred), ("wip_close", p["wip_close"]), ("cost", cost)):
            tot[k] += v
    kc = []
    for (leaf, c), n in sorted(leaf_amt.items()):
        if n == 0:
            continue
        base = {"description": f"Kết chuyển TK {leaf} cho đối tượng {c}", "amount": abs(n), "object": c}
        kc.append({**base, "debit_account": WIP, "credit_account": leaf} if n > 0
                  else {**base, "debit_account": leaf, "credit_account": WIP})
    if (kc or nk) and WIP not in ok_accts:
        issues.append(f"TK {WIP} chưa có, đã ngừng sử dụng hoặc là tài khoản tổng hợp, không ghi sổ được.")
    if any(x["debit_account"] == COGS for x in nk) and COGS not in ok_accts:
        issues.append(f"TK {COGS} chưa có hoặc đã ngừng sử dụng, không ghi sổ được giá vốn dịch vụ, công trình.")
    if len(kc) > MAX_LINES or len(nk) > MAX_LINES:
        issues.append(f"Số dòng bút toán vượt giới hạn {MAX_LINES} dòng mỗi chứng từ.")
    if fl["drafts"]:
        warns.append(f"Có {fl['drafts']} chứng từ chưa ghi sổ trong tháng liên quan TK 621, 622, 623, 627, 154; "
                     "các chứng từ này chưa được tính vào giá thành.")
    if fl["un154"]:
        warns.append(f"TK 154 có phát sinh {_vnd(fl['un154'])} đ trong tháng chưa gắn mã đối tượng; khoản này không được tính "
                     "vào giá thành của đối tượng nào.")
    if fl["open_un"]:
        warns.append(f"Số dư TK 154 chưa gắn đối tượng đến đầu kỳ: {_vnd(fl['open_un'])} đ (ví dụ từ chứng từ Số dư đầu kỳ, "
                     "loại chứng từ này chưa có trường đối tượng). Khoản này không nằm trong dở dang đầu kỳ của đối tượng nào.")
    return {"rows": rows, "pools": pool_rows, "lines_kc": kc, "lines_nk": nk, "totals": tot,
            "issues": issues, "warnings": warns, "basis": basis, "ok": not issues and bool(kc or nk)}


def _calc(conn, tid, month, inputs, period, objs=None):
    objs = objs if objs is not None else _load_objects(conn, tid)
    items = _load_items(conn, tid, [o["item_id"] for o in objs.values() if o["item_id"]])
    fl = _load_flows(conn, tid, month, _skip_ids(period))
    ok = {r["code"] for r in conn.execute(
        "SELECT code FROM accounts WHERE tenant_id=? AND postable=1 AND active=1 AND code IN (?,?)", (tid, WIP, COGS))}
    res = calculate(objs, items, fl, inputs, ok)
    later = [r["month"] for r in conn.execute(
        "SELECT month FROM cost_periods WHERE tenant_id=? AND month>? AND (kc_voucher_id IS NOT NULL OR nk_voucher_id IS NOT NULL)"
        " ORDER BY month LIMIT 12", (tid, month))]
    if later:
        res["warnings"].append("Các tháng sau đã ghi sổ giá thành (" + ", ".join(_mm(x) for x in later) + "). Dở dang đầu kỳ của các tháng đó "
                               "lấy từ số dư TK 154 của tháng này, nên cần tính lại chúng sau khi thay đổi tháng này.")
    lock = ledger.get_settings(conn, tid).get("lock_date") or ""
    res["locked"] = bool(lock) and month_end(month) <= lock
    res["month"] = month
    return res


# ===================== trạng thái ghi sổ =====================
def _status(conn, tid, p):
    if not p or not (p["kc_voucher_id"] or p["nk_voucher_id"]):
        return None
    info, problems, valid = {}, [], True
    labels = {"kc": "Chứng từ kết chuyển chi phí", "nk": "Chứng từ nhập kho thành phẩm, giá vốn dịch vụ"}
    for key, vid, total in (("kc", p["kc_voucher_id"], p["kc_total"]), ("nk", p["nk_voucher_id"], p["nk_total"])):
        info[key] = None
        if not vid:
            continue
        v = conn.execute("SELECT id, no, date, total, status FROM vouchers WHERE id=? AND tenant_id=?", (vid, tid)).fetchone()
        if v is None:
            valid = False
            problems.append(f"{labels[key]} đã bị xóa ngoài mô-đun giá thành.")
            continue
        info[key] = {"id": v["id"], "no": v["no"], "date": v["date"], "total": v["total"], "status": v["status"]}
        if v["status"] != "posted":
            valid = False
            problems.append(f"{labels[key]} {v['no']} đã bị bỏ ghi sổ ngoài mô-đun giá thành.")
        elif v["total"] != total:
            problems.append(f"{labels[key]} {v['no']} đã bị sửa ngoài mô-đun giá thành (tổng tiền khác lúc ghi sổ).")
    return {"valid": valid, "problems": problems, "posted_at": p["posted_at"], **info}


def _snapshot(conn, tid, month):
    return {r["object_code"]: (r["wip_open"], r["c621"], r["c622"], r["c623"], r["c627"], r["c154"], r["wip_close"], r["cost"],
                               r["output_milli"])
            for r in conn.execute("SELECT * FROM cost_results WHERE tenant_id=? AND month=?", (tid, month))}


def _live_tuple(r):
    a = r["amount"]
    return (r["wip_open"], a["621"], a["622"], a["623"], a["627"], r["d154"], r["wip_close"], r["cost"], r["output_milli"])


def _period_view(conn, tid, month):
    period = _get_period(conn, tid, month)
    objs = _load_objects(conn, tid)
    inputs = norm_inputs(_stored_inputs(period), set(objs), strict=False)
    calc = _calc(conn, tid, month, inputs, period, objs)
    st = _status(conn, tid, period)
    if st and st["valid"]:
        live = {r["code"]: _live_tuple(r) for r in calc["rows"] if any(_live_tuple(r))}
        if live != _snapshot(conn, tid, month):
            calc["warnings"].append("Kết quả tính lại từ số liệu hiện tại khác kết quả đã ghi sổ (chứng từ nguồn, kỳ trước hoặc dữ liệu nhập đã "
                                    "thay đổi). Hãy xem lại và ghi sổ lại tháng này nếu cần.")
    if st:
        calc["warnings"].extend(st["problems"])
    return {"month": month, "inputs": public_inputs(inputs), "calc": calc, "posted": st,
            "kinds": KINDS, "bases": BASES, "group_labels": GROUP_LABEL}


# ===================== danh mục đối tượng =====================
def _object_fields(ctx, b):
    name = need_str(b.get("name"), "Tên đối tượng", 200)
    kind = b.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ApiError(400, "Loại đối tượng không hợp lệ (sản phẩm nhập kho, dịch vụ hoặc công trình)")
    item_id = b.get("item_id")
    if item_id in (None, ""):
        return name, kind, None
    item_id = need_int(item_id, "Mặt hàng", 1, 2**62)
    if kind != "product":
        raise ApiError(400, "Chỉ đối tượng loại sản phẩm nhập kho mới liên kết mặt hàng kho")
    it = ctx.conn.execute("SELECT code, inv_account, active FROM items WHERE id=? AND tenant_id=?", (item_id, ctx.tid)).fetchone()
    if not it:
        raise ApiError(400, "Mặt hàng không tồn tại")
    if not it["active"]:
        raise ApiError(400, f"Mặt hàng {it['code']} đã ngừng sử dụng")
    if not it["inv_account"].startswith("155"):
        raise ApiError(400, f"Mặt hàng {it['code']} có tài khoản kho {it['inv_account']}, cần tài khoản kho thuộc TK 155 (Sản phẩm)")
    return name, kind, item_id


@route("GET", "/api/costing/objects", role="viewer")
def h_objects(ctx, m, q, b):
    rows = ctx.conn.execute(
        "SELECT o.id, o.code, o.name, o.kind, o.item_id, o.active, i.code AS item_code, i.name AS item_name FROM cost_objects o"
        " LEFT JOIN items i ON i.id=o.item_id AND i.tenant_id=o.tenant_id WHERE o.tenant_id=? ORDER BY o.code LIMIT 5000",
        (ctx.tid,))
    return [{**dict(r), "active": bool(r["active"]), "kind_label": KINDS[r["kind"]]} for r in rows]


@route("POST", "/api/costing/objects", role="accountant")
def h_object_create(ctx, m, q, b):
    b = need_body(b)
    code = need_str(b.get("code"), "Mã đối tượng", 20)
    if not OBJ_RE.fullmatch(code):
        raise ApiError(400, "Mã đối tượng chỉ gồm chữ, số, dấu chấm, gạch dưới, gạch ngang (tối đa 20 ký tự)")
    name, kind, item_id = _object_fields(ctx, b)
    try:
        with db.tx(ctx.conn):
            quota(ctx.conn, "cost_objects", ctx.tid, "đối tượng tập hợp chi phí")
            if ctx.conn.execute("SELECT 1 FROM cost_objects WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone():
                raise ApiError(409, "Mã đối tượng đã tồn tại")
            oid = ctx.conn.execute("INSERT INTO cost_objects(tenant_id,code,name,kind,item_id) VALUES(?,?,?,?,?)",
                                   (ctx.tid, code, name, kind, item_id)).lastrowid
            aud.audit(ctx.conn, ctx.tid, ctx.user, "costing.object_create", "cost_object", oid, f"{code}; {kind}")
    except sqlite3.IntegrityError:
        raise ApiError(409, "Mã đối tượng đã tồn tại")
    return {"id": oid, "code": code}


@route("PUT", "/api/costing/objects/([0-9]{1,15})", role="accountant")
def h_object_update(ctx, m, q, b):
    b = need_body(b)
    oid = int(m.group(1))
    name, kind, item_id = _object_fields(ctx, b)
    active = b.get("active", True)
    if not isinstance(active, bool):
        raise ApiError(400, "Trạng thái sử dụng không hợp lệ")
    with db.tx(ctx.conn):
        row = ctx.conn.execute("SELECT code FROM cost_objects WHERE id=? AND tenant_id=?", (oid, ctx.tid)).fetchone()
        if not row:
            raise ApiError(404, "Không tìm thấy đối tượng")
        ctx.conn.execute("UPDATE cost_objects SET name=?, kind=?, item_id=?, active=? WHERE id=? AND tenant_id=?",
                         (name, kind, item_id, 1 if active else 0, oid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "costing.object_update", "cost_object", oid, f"{row['code']}; {kind}; active={int(active)}")
    return {"ok": True}


@route("DELETE", "/api/costing/objects/([0-9]{1,15})", role="accountant")
def h_object_delete(ctx, m, q, b):
    oid = int(m.group(1))
    with db.tx(ctx.conn):
        row = ctx.conn.execute("SELECT code FROM cost_objects WHERE id=? AND tenant_id=?", (oid, ctx.tid)).fetchone()
        if not row:
            raise ApiError(404, "Không tìm thấy đối tượng")
        code = row["code"]
        if ctx.conn.execute("SELECT 1 FROM voucher_lines WHERE tenant_id=? AND object_code=? LIMIT 1", (ctx.tid, code)).fetchone() \
                or ctx.conn.execute("SELECT 1 FROM cost_results WHERE tenant_id=? AND object_code=? LIMIT 1", (ctx.tid, code)).fetchone():
            raise ApiError(409, "Đối tượng đã có chứng từ hoặc kết quả giá thành, không xóa được. Hãy chuyển sang ngừng sử dụng.")
        ctx.conn.execute("DELETE FROM cost_objects WHERE id=? AND tenant_id=?", (oid, ctx.tid))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "costing.object_delete", "cost_object", oid, code)
    return {"ok": True}


# ===================== tính giá thành theo tháng =====================
def _body_month(b):
    return need_month_str(b.get("month"), "Tháng")


@route("GET", "/api/costing/period", role="viewer")
def h_period(ctx, m, q, b):
    return _period_view(ctx.conn, ctx.tid, need_month_str(q.get("month") or today()[:7], "Tháng"))


@route("POST", "/api/costing/preview", role="accountant")
def h_preview(ctx, m, q, b):
    b = need_body(b)
    month = _body_month(b)
    objs = _load_objects(ctx.conn, ctx.tid)
    inputs = norm_inputs(b.get("inputs"), set(objs))
    period = _get_period(ctx.conn, ctx.tid, month)
    return {"month": month, "inputs": public_inputs(inputs), "calc": _calc(ctx.conn, ctx.tid, month, inputs, period, objs),
            "posted": _status(ctx.conn, ctx.tid, period)}


def _upsert_period(conn, user, month, inputs_json):
    tid = user["tenant_id"]
    if _get_period(conn, tid, month) is None:
        quota(conn, "cost_periods", tid, "kỳ tính giá thành")
        conn.execute("INSERT INTO cost_periods(tenant_id,month,inputs,updated_at) VALUES(?,?,?,?)", (tid, month, inputs_json, now()))
    else:
        conn.execute("UPDATE cost_periods SET inputs=?, updated_at=? WHERE tenant_id=? AND month=?", (inputs_json, now(), tid, month))


@route("PUT", "/api/costing/period", role="accountant")
def h_period_save(ctx, m, q, b):
    b = need_body(b)
    month = _body_month(b)
    with db.tx(ctx.conn):
        ledger.assert_unlocked(ledger.get_settings(ctx.conn, ctx.tid), month_end(month))
        inputs = norm_inputs(b.get("inputs"), set(_load_objects(ctx.conn, ctx.tid)))
        _upsert_period(ctx.conn, ctx.user, month, json.dumps(inputs, ensure_ascii=False, separators=(",", ":")))
        aud.audit(ctx.conn, ctx.tid, ctx.user, "costing.save", "cost_period", month, f"{month}; {len(inputs['objects'])} đối tượng")
    return _period_view(ctx.conn, ctx.tid, month)


def _delete_period_vouchers(conn, user, period):
    n = 0
    for vid in (period["kc_voucher_id"], period["nk_voucher_id"]):
        if vid and conn.execute("SELECT 1 FROM vouchers WHERE id=? AND tenant_id=?", (vid, user["tenant_id"])).fetchone():
            ledger.delete_voucher_tx(conn, user, vid)
            n += 1
    conn.execute("DELETE FROM cost_results WHERE tenant_id=? AND month=?", (user["tenant_id"], period["month"]))
    return n


def post_tx(conn, user, month, raw_inputs=_MISSING):
    """Ghi sổ giá thành một tháng. PHẢI gọi trong db.tx(): xóa hai chứng từ cũ của kỳ (nếu có), tính lại và lập hai chứng từ mới."""
    tid = user["tenant_id"]
    ledger.assert_unlocked(ledger.get_settings(conn, tid), month_end(month))
    objs = _load_objects(conn, tid)
    period = _get_period(conn, tid, month)
    inputs = norm_inputs(_stored_inputs(period) if raw_inputs is _MISSING else raw_inputs, set(objs), strict=raw_inputs is not _MISSING)
    replaced = _delete_period_vouchers(conn, user, period) if period else 0
    res = _calc(conn, tid, month, inputs, None, objs)   # đã xóa chứng từ cũ nên không còn dòng nào của kỳ cần loại trừ
    if res["issues"]:
        raise ApiError(400, "Chưa thể ghi sổ giá thành: " + " ".join(res["issues"][:6]))
    if not (res["lines_kc"] or res["lines_nk"]):
        raise ApiError(400, "Không có chi phí hoặc giá thành nào để ghi sổ trong tháng này")
    end, mm = month_end(month), _mm(month)
    kc_id = nk_id = None
    kc_total = sum(x["amount"] for x in res["lines_kc"])
    nk_total = sum(x["amount"] for x in res["lines_nk"])
    if res["lines_kc"]:
        kc_id = ledger.save_voucher_tx(conn, user, None, {"date": end, "description": f"Kết chuyển chi phí sản xuất tháng {mm}",
                                                          "lines": res["lines_kc"]}, vtype="costing", post=True)
    if res["lines_nk"]:
        nk_id = ledger.save_voucher_tx(conn, user, None, {"date": end, "description": f"Nhập kho thành phẩm, giá vốn dịch vụ, công trình tháng {mm}",
                                                          "lines": res["lines_nk"]}, vtype="costing", post=True)
    quota(conn, "cost_results", tid, "dòng kết quả giá thành")
    saved = [r for r in res["rows"] if any(_live_tuple(r)) or r["unit_cost"]]
    conn.executemany(
        "INSERT INTO cost_results(tenant_id,month,object_code,wip_open,c621,c622,c623,c627,c154,wip_close,cost,output_milli,unit_cost,rounding_diff)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(tid, month, r["code"], r["wip_open"], r["amount"]["621"], r["amount"]["622"], r["amount"]["623"], r["amount"]["627"],
          r["d154"], r["wip_close"], r["cost"], r["output_milli"], r["unit_cost"], r["rounding_diff"]) for r in saved])
    inputs_json = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"))
    if period is None:
        quota(conn, "cost_periods", tid, "kỳ tính giá thành")
        conn.execute("INSERT INTO cost_periods(tenant_id,month,inputs,updated_at) VALUES(?,?,?,?)", (tid, month, inputs_json, now()))
    conn.execute("UPDATE cost_periods SET inputs=?, kc_voucher_id=?, nk_voucher_id=?, kc_total=?, nk_total=?, posted_at=?, posted_by=?,"
                 " updated_at=? WHERE tenant_id=? AND month=?",
                 (inputs_json, kc_id, nk_id, kc_total, nk_total, now(), user["id"], now(), tid, month))
    aud.audit(conn, tid, user, "costing.post", "cost_period", month,
              f"{month}; kết chuyển {kc_total}; nhập kho, giá vốn {nk_total}; {len(saved)} đối tượng; thay {replaced} chứng từ cũ")
    return {"month": month, "kc_voucher_id": kc_id, "nk_voucher_id": nk_id, "kc_total": kc_total, "nk_total": nk_total,
            "replaced": replaced, "objects": len(saved)}


@route("POST", "/api/costing/post", role="accountant")
def h_post(ctx, m, q, b):
    b = need_body(b)
    month = _body_month(b)
    with db.tx(ctx.conn):
        r = post_tx(ctx.conn, ctx.user, month, b["inputs"] if "inputs" in b else _MISSING)
    return r


@route("POST", "/api/costing/unpost", role="accountant")
def h_unpost(ctx, m, q, b):
    b = need_body(b)
    month = _body_month(b)
    tid = ctx.tid
    with db.tx(ctx.conn):
        ledger.assert_unlocked(ledger.get_settings(ctx.conn, tid), month_end(month))
        period = _get_period(ctx.conn, tid, month)
        if not period or not (period["kc_voucher_id"] or period["nk_voucher_id"]):
            raise ApiError(404, "Tháng này chưa ghi sổ giá thành")
        n = _delete_period_vouchers(ctx.conn, ctx.user, period)
        ctx.conn.execute("UPDATE cost_periods SET kc_voucher_id=NULL, nk_voucher_id=NULL, kc_total=0, nk_total=0, posted_at=NULL,"
                         " posted_by=NULL, updated_at=? WHERE tenant_id=? AND month=?", (now(), tid, month))
        aud.audit(ctx.conn, tid, ctx.user, "costing.unpost", "cost_period", month, f"{month}; hủy {n} chứng từ")
    return {"month": month, "deleted": n}


# ===================== báo cáo =====================
def _month_range(q):
    y = today()[:4]
    m_from = need_month_str(q.get("from_month") or f"{y}-01", "Từ tháng")
    m_to = need_month_str(q.get("to_month") or today()[:7], "Đến tháng")
    if m_from > m_to:
        raise ApiError(400, "Từ tháng phải trước hoặc bằng đến tháng")
    if (int(m_to[:4]) - int(m_from[:4])) * 12 + int(m_to[5:]) - int(m_from[5:]) + 1 > 120:
        raise ApiError(400, "Khoảng thời gian tối đa 120 tháng mỗi lần")
    return m_from, m_to


def _results(conn, tid, m_from, m_to, code=None):
    """Kết quả giá thành đã ghi sổ trong khoảng tháng. Chỉ lấy tháng mà chứng từ giá thành còn tồn tại và còn ghi sổ."""
    valid, problems = {}, []
    for p in conn.execute("SELECT * FROM cost_periods WHERE tenant_id=? AND month BETWEEN ? AND ?"
                          " AND (kc_voucher_id IS NOT NULL OR nk_voucher_id IS NOT NULL) ORDER BY month", (tid, m_from, m_to)):
        st = _status(conn, tid, p)
        if st["valid"]:
            valid[p["month"]] = st
        problems += [f"Tháng {_mm(p['month'])}: {x}" for x in st["problems"]]
    sql = ("SELECT r.*, o.name AS name, o.kind AS kind FROM cost_results r JOIN cost_objects o ON o.tenant_id=r.tenant_id"
           " AND o.code=r.object_code WHERE r.tenant_id=? AND r.month BETWEEN ? AND ?")
    args = [tid, m_from, m_to]
    if code:
        sql += " AND r.object_code=?"
        args.append(code)
    rows = []
    for r in conn.execute(sql + " ORDER BY r.month, r.object_code", args):
        if r["month"] not in valid:
            continue
        inc = r["c621"] + r["c622"] + r["c623"] + r["c627"] + r["c154"]
        rows.append({"month": r["month"], "code": r["object_code"], "name": r["name"], "kind": r["kind"], "kind_label": KINDS[r["kind"]],
                     "wip_open": r["wip_open"], "c621": r["c621"], "c622": r["c622"], "c623": r["c623"], "c627": r["c627"],
                     "c154": r["c154"], "incurred": inc, "wip_close": r["wip_close"], "cost": r["cost"],
                     "output": _qty_str(r["output_milli"]), "unit_cost": r["unit_cost"], "rounding_diff": r["rounding_diff"]})
    return rows, problems, sorted(valid)


MONEY_COLS = ("wip_open", "c621", "c622", "c623", "c627", "c154", "incurred", "wip_close", "cost")
CSV_HEAD = ["Mã đối tượng", "Tên đối tượng", "Loại", "Dở dang đầu kỳ", "TK 621", "TK 622", "TK 623", "TK 627", "TK 154 phát sinh trực tiếp",
            "Cộng chi phí phát sinh", "Dở dang cuối kỳ", "Giá thành", "Sản lượng hoàn thành", "Giá thành đơn vị", "Phần dư làm tròn"]


def _csv_row(r):
    return [r["code"], r["name"], r["kind_label"], r["wip_open"], r["c621"], r["c622"], r["c623"], r["c627"], r["c154"], r["incurred"],
            r["wip_close"], r["cost"], r["output"], r["unit_cost"], r["rounding_diff"]]


def _sum_rows(rows):
    return {k: sum(r[k] for r in rows) for k in MONEY_COLS}


@route("GET", "/api/costing/sheet", role="viewer")
def h_sheet(ctx, m, q, b):
    m_from, m_to = _month_range(q)
    code = q.get("object") or None
    if code and not OBJ_RE.fullmatch(code):
        raise ApiError(400, "Mã đối tượng không hợp lệ")
    rows, problems, months = _results(ctx.conn, ctx.tid, m_from, m_to, code)
    if q.get("format") == "csv":
        return csv_response(["Tháng"] + CSV_HEAD, [[_mm(r["month"])] + _csv_row(r) for r in rows],
                            f"bang-tinh-gia-thanh-{m_from}-{m_to}.csv")
    return {"from_month": m_from, "to_month": m_to, "rows": rows, "totals": _sum_rows(rows), "months": months, "problems": problems}


@route("GET", "/api/costing/card", role="viewer")
def h_card(ctx, m, q, b):
    m_from, m_to = _month_range(q)
    code = q.get("object") or ""
    if not OBJ_RE.fullmatch(code):
        raise ApiError(400, "Mã đối tượng không hợp lệ")
    o = ctx.conn.execute("SELECT code, name, kind, item_id, active FROM cost_objects WHERE tenant_id=? AND code=?", (ctx.tid, code)).fetchone()
    if not o:
        raise ApiError(404, "Không tìm thấy đối tượng")
    rows, problems, _months = _results(ctx.conn, ctx.tid, m_from, m_to, code)
    if q.get("format") == "csv":
        return csv_response(["Tháng"] + CSV_HEAD, [[_mm(r["month"])] + _csv_row(r) for r in rows],
                            f"the-gia-thanh-{code}-{m_from}-{m_to}.csv")
    return {"object": {"code": o["code"], "name": o["name"], "kind": o["kind"], "kind_label": KINDS[o["kind"]], "active": bool(o["active"])},
            "from_month": m_from, "to_month": m_to, "rows": rows, "totals": _sum_rows(rows), "problems": problems}
