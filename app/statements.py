"""Bộ máy lập báo cáo tài chính: tính chỉ tiêu từ sổ cái theo bảng ánh xạ trong fs_mapping.py.

Mỗi chỉ tiêu có công thức là danh sách số hạng (dấu, loại, đối số[, tuỳ chọn]):
  (+1, "D",  "111")   số dư Nợ của TK 111 (gồm tài khoản con) = phần dương của (Nợ - Có)
  (+1, "C",  "214")   số dư Có của TK 214 = phần dương của (Có - Nợ)
  (+1, "Dp", "131")   tổng số dư Nợ chi tiết theo từng đối tượng của TK 131
  (+1, "Cp", "131")   tổng số dư Có chi tiết theo từng đối tượng của TK 131
  (+1, "DL"/"CL", "338")  tổng số dư Nợ (Có) của từng tài khoản hạch toán con, không bù trừ giữa các con
  (+1, "NC"/"ND", "4112") số dư ròng bên Có (Nợ), dư bên kia thì ra số âm
  (+1, "PD", "632", {"contra": [...], "not_contra": [...]})  số phát sinh Nợ trong kỳ
  (+1, "PC", "511", {...})                                    số phát sinh Có trong kỳ
  (+1, "U",  "profit")  lãi (lỗ) chưa kết chuyển của các TK loại 5 đến 9, dương là lãi
  (+1, "L",  "110")   giá trị của chỉ tiêu khác trong cùng báo cáo
Tuỳ chọn "cls": [...] giới hạn trong các phân loại báo cáo (cột fs_class của dòng bút toán: "" là mặc định);
với Dp, Cp số dư tính riêng cho từng cặp (đối tượng, phân loại).
"contra" chỉ tính các dòng đối ứng với các tài khoản đó (khớp tiền tố), "not_contra" loại trừ.
Toàn bộ số tiền là số nguyên đồng. Tham số branch (mã chi nhánh) giới hạn trong chứng từ của chi nhánh đó.
"""
import datetime

from .util import ApiError


def _accounts(conn, tid):
    return {r["code"]: dict(r) for r in conn.execute("SELECT * FROM accounts WHERE tenant_id=?", (tid,))}


def _chain(accts, code):
    out = []
    while code and code in accts:
        out.append(code)
        code = accts[code]["parent_code"]
    return out


def _branch_sql(branch):
    return (" AND v.branch_code = ?", (branch,)) if branch else ("", ())


class Snapshot:
    """Số dư lũy kế đến một ngày: theo tài khoản (gồm tài khoản cha), theo (tài khoản, đối tượng) và theo phân loại."""

    def __init__(self, conn, tid, accts, as_of, branch=None):
        self.accts = accts
        self.net = {}
        self.pnet = {}
        self.leaf = {}       # {tài khoản tổng hợp hoặc chi tiết: {tài khoản hạch toán: số dư ròng}}
        self.cnet = {}       # {(tài khoản, phân loại): số dư ròng}
        self.leafc = {}      # {tài khoản: {(tài khoản hạch toán, phân loại): số dư ròng}}
        self.pcnet = {}      # {tài khoản: {(đối tượng, phân loại): số dư ròng}}
        self.leaf_cls = {}   # {(tài khoản hạch toán, phân loại): số dư ròng}, dùng để phát hiện số dư chưa ánh xạ
        self.result_net = 0  # tổng (Nợ - Có) của TK loại 5 đến 9
        bsql, bargs = _branch_sql(branch)
        q = ("SELECT l.account_code AS code, l.partner_id AS pid, l.fs_class AS cls, SUM(l.debit - l.credit) AS n"
             " FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
             " WHERE l.tenant_id=? AND v.status='posted' AND v.date <= ?" + bsql +
             " GROUP BY l.account_code, l.partner_id, l.fs_class")
        for r in conn.execute(q, (tid, as_of) + bargs):
            n, cls = r["n"], r["cls"]
            if r["code"][:1] in "56789":
                self.result_net += n
            k = (r["code"], cls)
            self.leaf_cls[k] = self.leaf_cls.get(k, 0) + n
            for c in _chain(accts, r["code"]):
                self.net[c] = self.net.get(c, 0) + n
                lf = self.leaf.setdefault(c, {})
                lf[r["code"]] = lf.get(r["code"], 0) + n
                self.cnet[(c, cls)] = self.cnet.get((c, cls), 0) + n
                lc = self.leafc.setdefault(c, {})
                lc[k] = lc.get(k, 0) + n
                if r["pid"] is not None:
                    pk = (c, r["pid"])
                    self.pnet[pk] = self.pnet.get(pk, 0) + n
                    pc = self.pcnet.setdefault(c, {})
                    pc[(r["pid"], cls)] = pc.get((r["pid"], cls), 0) + n
        by_acct = {}
        for (c, _pid), n in self.pnet.items():
            by_acct.setdefault(c, []).append(n)
        self.partner_nets = by_acct

    def term(self, kind, arg, opts):
        cls = opts.get("cls")
        if cls is not None and kind in ("D", "C", "NC", "ND", "Dp", "Cp", "DL", "CL"):
            return self._term_cls(kind, arg, tuple(cls))
        if kind == "D":
            return max(self.net.get(arg, 0), 0)
        if kind == "C":
            return max(-self.net.get(arg, 0), 0)
        if kind == "Dp":
            return sum(n for n in self.partner_nets.get(arg, []) if n > 0)
        if kind == "Cp":
            return sum(-n for n in self.partner_nets.get(arg, []) if n < 0)
        if kind == "DL":   # tổng các số dư Nợ của từng tài khoản hạch toán con (không bù trừ giữa các con)
            return sum(n for n in self.leaf.get(arg, {}).values() if n > 0)
        if kind == "CL":
            return sum(-n for n in self.leaf.get(arg, {}).values() if n < 0)
        if kind == "NC":   # số dư ròng bên Có, dư Nợ thì ra số âm
            return -self.net.get(arg, 0)
        if kind == "ND":   # số dư ròng bên Nợ, dư Có thì ra số âm
            return self.net.get(arg, 0)
        if kind == "U":
            return -self.result_net
        raise ValueError("Loại số hạng không hợp lệ cho báo cáo số dư: " + kind)

    def _term_cls(self, kind, arg, cls):
        if kind in ("D", "C", "NC", "ND"):
            n = sum(self.cnet.get((arg, c), 0) for c in cls)
            return {"D": max(n, 0), "C": max(-n, 0), "NC": -n, "ND": n}[kind]
        if kind in ("Dp", "Cp"):
            agg = {}
            for (pid, c), n in self.pcnet.get(arg, {}).items():
                if c in cls:
                    agg[pid] = agg.get(pid, 0) + n
            return sum(n for n in agg.values() if n > 0) if kind == "Dp" else sum(-n for n in agg.values() if n < 0)
        agg = {}
        for (leaf, c), n in self.leafc.get(arg, {}).items():
            if c in cls:
                agg[leaf] = agg.get(leaf, 0) + n
        return sum(n for n in agg.values() if n > 0) if kind == "DL" else sum(-n for n in agg.values() if n < 0)


class Flows:
    """Số phát sinh trong kỳ theo (tài khoản, tài khoản đối ứng, phân loại)."""

    def __init__(self, conn, tid, accts, frm, to, branch=None):
        self.agg = {}
        bsql, bargs = _branch_sql(branch)
        q = ("SELECT l.account_code AS code, COALESCE(l.contra_account,'') AS contra, l.fs_class AS cls,"
             " SUM(l.debit) AS d, SUM(l.credit) AS c FROM voucher_lines l JOIN vouchers v ON v.id=l.voucher_id"
             " WHERE l.tenant_id=? AND v.status='posted' AND v.date BETWEEN ? AND ?" + bsql +
             " GROUP BY l.account_code, contra, l.fs_class")
        for r in conn.execute(q, (tid, frm, to) + bargs):
            for c in _chain(accts, r["code"]):
                a = self.agg.setdefault((c, r["contra"], r["cls"]), [0, 0])
                a[0] += r["d"]
                a[1] += r["c"]

    def term(self, kind, arg, opts):
        if kind not in ("PD", "PC"):
            raise ValueError("Loại số hạng không hợp lệ cho báo cáo phát sinh: " + kind)
        want = tuple(opts.get("contra") or ())
        skip = tuple(opts.get("not_contra") or ())
        cls = opts.get("cls")
        total = 0
        for (acct, contra, c), (d, cr) in self.agg.items():
            if acct != arg:
                continue
            if cls is not None and c not in cls:
                continue
            if want and not contra.startswith(want):
                continue
            if skip and contra.startswith(skip):
                continue
            total += d if kind == "PD" else cr
        return total


def evaluate(lines, term_fn):
    """Tính mọi chỉ tiêu có công thức; trả về {mã: giá trị}."""
    by_code = {ln["code"]: ln for ln in lines if ln.get("code")}
    memo, stack = {}, set()

    def val(code):
        if code in memo:
            return memo[code]
        if code not in by_code:
            raise ValueError(f"Chỉ tiêu {code} không có trong mẫu")
        if code in stack:
            raise ValueError(f"Công thức vòng ở chỉ tiêu {code}")
        stack.add(code)
        total = 0
        for t in by_code[code].get("f", ()):
            sign, kind, arg = t[0], t[1], t[2]
            opts = t[3] if len(t) > 3 else {}
            total += sign * (val(arg) if kind == "L" else term_fn(kind, arg, opts))
        stack.discard(code)
        memo[code] = total
        return total

    return {c: val(c) for c in by_code}


BAL_KINDS = ("D", "C", "Dp", "Cp", "DL", "CL", "NC", "ND")


def covered(lines):
    """Phạm vi được các chỉ tiêu số dư tham chiếu: (tài khoản có số hạng không giới hạn phân loại, {(tài khoản, phân loại)})."""
    anyc, bycls = set(), set()
    for ln in lines:
        for t in ln.get("f", ()):
            if t[1] not in BAL_KINDS:
                continue
            opts = t[3] if len(t) > 3 else {}
            if opts.get("cls") is None:
                anyc.add(t[2])
            else:
                bycls.update((t[2], c) for c in opts["cls"])
    return anyc, bycls


def covered_accounts(lines):
    """Các tài khoản được ít nhất một chỉ tiêu số dư tham chiếu."""
    anyc, bycls = covered(lines)
    return anyc | {a for a, _ in bycls}


def flow_covered_accounts(lines):
    return {t[2] for ln in lines for t in ln.get("f", ()) if t[1] in ("PD", "PC")}


def _unsupported(spec):
    return [{"code": ln["code"], "name": ln["name"], "reason": ln["na"]} for ln in spec["lines"] if ln.get("na")]


def _vnd(n):
    return f"{n:,}".replace(",", ".")


def _same_day_prev_year(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29/02
        return d.replace(year=d.year - 1, day=28)


def _rows(spec, cur, prev):
    rows = []
    for ln in spec["lines"]:
        code = ln.get("code", "")
        rows.append({"code": code, "name": ln["name"], "level": ln.get("level", 0), "bold": bool(ln.get("bold")),
                     "note": ln.get("note", ""), "cur": cur.get(code) if code and ln.get("f") is not None else None,
                     "prev": prev.get(code) if code and ln.get("f") is not None else None})
    return rows


def _checks(spec, cur):
    out = []
    for a, b, msg in spec.get("checks", ()):
        ok = cur[a] == cur[b]
        out.append({"ok": ok, "message": msg + ("" if ok else f" (lệch {cur[a] - cur[b]} đ)")})
    return out


def _warnings(spec, cur):
    return [ln["warn"] for ln in spec["lines"] if ln.get("warn") and ln.get("code") and cur.get(ln["code"])]


def _label_cls(code, cls):
    from . import ledger
    for c, label in ledger.class_options(code) or ():
        if c == cls:
            return label
    return cls


def balance_statement(conn, tid, spec, as_of, branch=None):
    """Báo cáo theo số dư tại một ngày (Báo cáo tình hình tài chính)."""
    accts = _accounts(conn, tid)
    d = datetime.date.fromisoformat(as_of)
    prev_date = datetime.date(d.year, 1, 1) - datetime.timedelta(days=1)  # cuối năm trước
    s_cur = Snapshot(conn, tid, accts, as_of, branch)
    s_prev = Snapshot(conn, tid, accts, prev_date.isoformat(), branch)
    cur = evaluate(spec["lines"], s_cur.term)
    prev = evaluate(spec["lines"], s_prev.term)
    anyc, bycls = covered(spec["lines"])
    unmapped = []
    for (code, cls), n in sorted(s_cur.leaf_cls.items()):
        a = accts.get(code)
        if not n or a is None or code[:1] in "56789":
            continue
        chain = _chain(accts, code)
        if any(c in anyc or (c, cls) in bycls for c in chain):
            continue
        name = a["name"] + (f" (phân loại: {_label_cls(code, cls)})" if cls else "")
        unmapped.append({"code": code, "name": name, "net": n})
    warnings = _warnings(spec, cur)
    if s_cur.result_net:
        profit = -s_cur.result_net
        warnings.append(f"{'Lãi' if profit > 0 else 'Lỗ'} chưa kết chuyển của các tài khoản loại 5 đến 9 là {_vnd(abs(profit))} đ; "
                        "đã cộng vào lợi nhuận sau thuế chưa phân phối để báo cáo cân. Cần lập chứng từ kết chuyển "
                        "cuối kỳ trước khi khóa sổ.")
    rolled = conn.execute("SELECT 1 FROM vouchers WHERE tenant_id=? AND vtype='rollover' AND status='posted'"
                          " AND date > ? AND date <= ? LIMIT 1", (tid, prev_date.isoformat(), as_of)).fetchone()
    if s_prev.net.get("4212", 0) and not rolled:
        warnings.append("TK 4212 còn số dư của năm trước: cần chứng từ \"Kết chuyển lợi nhuận đầu năm\" (4212 sang 4211) theo hướng dẫn "
                        "TK 421 của Thông tư 99/2025/TT-BTC để chỉ tiêu 420a, 420b đúng.")
    return {"form": spec["form"], "title": spec["title"], "as_of": as_of, "prev_as_of": prev_date.isoformat(),
            "branch": branch or "", "rows": _rows(spec, cur, prev), "checks": _checks(spec, cur), "warnings": warnings,
            "unmapped": unmapped, "unsupported": _unsupported(spec), "basis": spec.get("basis", "")}


def _eps(conn, tid, cur):
    """Lãi cơ bản, suy giảm trên cổ phiếu (chỉ tiêu 70, 71) khi doanh nghiệp khai số cổ phiếu bình quân trong Cài đặt."""
    from . import ledger
    s = ledger.get_settings(conn, tid)
    out = {}

    def num(k):
        v = (s.get(k) or "").strip()
        return int(v) if v.isascii() and v.isdigit() else 0
    shares, extra, fund = num("eps_weighted_shares"), num("eps_dilutive_shares"), num("eps_bonus_fund")
    if shares > 0:
        base = cur["60"] - fund
        out["70"] = (base + shares // 2) // shares if base >= 0 else -((-base + shares // 2) // shares)
        den = shares + extra
        if extra > 0:
            out["71"] = (base + den // 2) // den if base >= 0 else -((-base + den // 2) // den)
    return out


def flow_statement(conn, tid, spec, frm, to, branch=None):
    """Báo cáo theo số phát sinh trong kỳ (Báo cáo kết quả hoạt động kinh doanh)."""
    accts = _accounts(conn, tid)
    f = datetime.date.fromisoformat(frm)
    t = datetime.date.fromisoformat(to)
    pf, pt = _same_day_prev_year(f), _same_day_prev_year(t)
    flows = Flows(conn, tid, accts, frm, to, branch)
    cur = evaluate(spec["lines"], flows.term)
    prev = evaluate(spec["lines"], Flows(conn, tid, accts, pf.isoformat(), pt.isoformat(), branch).term)
    unsupported = _unsupported(spec)
    if spec["form"] == "B02-DN":
        eps = _eps(conn, tid, cur)
        cur.update(eps)
        unsupported = [u for u in unsupported if u["code"] not in eps]
    used = flow_covered_accounts(spec["lines"])
    nets = {}
    for (acct, contra, _cls), (d, c) in flows.agg.items():
        if accts[acct]["postable"] and acct[:1] in "5678" and not contra.startswith("911"):
            nets[acct] = nets.get(acct, 0) + d - c
    unmapped = [{"code": a, "name": accts[a]["name"], "net": n} for a, n in sorted(nets.items())
                if n and not any(x in used for x in _chain(accts, a))]
    return {"form": spec["form"], "title": spec["title"], "from": frm, "to": to,
            "prev_from": pf.isoformat(), "prev_to": pt.isoformat(), "branch": branch or "",
            "rows": _rows(spec, cur, prev), "checks": _checks(spec, cur), "warnings": _warnings(spec, cur),
            "unmapped": unmapped, "unsupported": unsupported, "basis": spec.get("basis", "")}


def build(conn, tid, form, **kw):
    from . import fs_mapping
    spec = fs_mapping.FORMS.get(form)
    if spec is None:
        raise ApiError(404, "Không có mẫu báo cáo này")
    if spec["kind"] == "balance":
        return balance_statement(conn, tid, spec, kw["as_of"], kw.get("branch"))
    return flow_statement(conn, tid, spec, kw["frm"], kw["to"], kw.get("branch"))
