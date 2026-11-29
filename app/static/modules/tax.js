// Hỗ trợ kê khai thuế GTGT (mẫu 01/GTGT) và thuế thu nhập doanh nghiệp (tạm tính quý, quyết toán năm).
// Công cụ hỗ trợ lập dữ liệu từ sổ cái, không thay thế tờ khai nộp qua cổng thuế điện tử và không phải tư vấn thuế.
// Các hàm tiện ích (h, fill, api, tbl, field, modal, ...) do máy chủ khai báo sẵn; tệp này không khai báo lại các tên đó.
(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Thuế", [
    ["#/tax/vat", "Tờ khai thuế GTGT"],
    ["#/tax/cit", "Thuế thu nhập doanh nghiệp"],
    ["#/tax/params", "Tham số pháp lý thuế"],
  ]]],
  routes: [
    [/^#\/tax\/vat$/, pageTaxVat],
    [/^#\/tax\/cit$/, pageTaxCit],
    [/^#\/tax\/params$/, pageTaxParams],
  ],
});

const TX_STATUS = { verified: ["posted", "Đã kiểm chứng"], secondary: ["draft", "Nguồn thứ cấp"], unverified: ["off", "Chưa kiểm chứng"] };
const TX_DISCLAIMER = "Công cụ hỗ trợ lập dữ liệu từ sổ cái, không thay thế tờ khai nộp qua cổng thuế điện tử và không phải tư vấn thuế. " +
  "Người nộp thuế phải đối chiếu số liệu và quy định hiện hành trước khi nộp.";

const txNum = (v) => (v === null || v === undefined ? "" : v < 0 ? "(" + money(-v) + ")" : money(v));
const txBadge = (s) => { const t = TX_STATUS[s] || TX_STATUS.unverified; return h("span", { class: "badge " + t[0] }, t[1]); };
const txDate = (iso) => (iso ? fd(iso) : "chưa xác định");

// "1234567" -> 1234567; "" -> null; nhập sai thì báo lỗi (số nguyên không âm, tối đa 13 chữ số)
function txInt(text, label) {
  const s = String(text).trim();
  if (s === "") return null;
  if (!/^[0-9]{1,13}$/.test(s)) throw new Error(label + " phải là số nguyên không âm (tối đa 13 chữ số)");
  return Number(s);
}

function txWarnings(list) {
  return (list || []).map((w) => {
    if (w.level === "block") return h("div", { class: "err", role: "alert" }, w.message);
    const n = w.count && w.count > 1 ? ` (${w.count})` : "";
    if (!w.items || !w.items.length) return h("div", { class: "note" }, w.message);
    return h("details", { class: "note" }, h("summary", null, w.message + n),
      h("ul", null, w.items.map((x) => h("li", null, x)), w.count > w.items.length ? h("li", null, `và ${w.count - w.items.length} mục khác`) : null));
  });
}

function txTabs(items, current, onPick) {
  return h("div", { class: "tabs", role: "tablist" }, items.map(([key, label]) =>
    h("button", { type: "button", role: "tab", "aria-selected": String(current === key), onclick: () => onPick(key) }, label)));
}

// ======================================================================================= TỜ KHAI THUẾ GTGT
async function pageTaxVat(m, live) {
  const now = new Date();
  const cq = Math.ceil((now.getMonth() + 1) / 3);
  const f = { kind: "quarter", year: now.getFullYear() - (cq === 1 ? 1 : 0), no: cq === 1 ? 4 : cq - 1, tab: "return" };
  const out = h("div");
  const qs = () => new URLSearchParams({ kind: f.kind, year: String(f.year), no: String(f.no) });
  const noSel = h("select", { onchange: (e) => { f.no = Number(e.target.value); run(); } });
  const fillNo = () => {
    const n = f.kind === "month" ? 12 : 4;
    if (f.no > n) f.no = n;
    fill(noSel, Array.from({ length: n }, (_, i) => h("option", { value: String(i + 1) }, (f.kind === "month" ? "Tháng " : "Quý ") + (i + 1))));
    noSel.value = String(f.no);
  };
  const kindSel = h("select", { onchange: (e) => { f.kind = e.target.value; fillNo(); run(); } },
    h("option", { value: "quarter" }, "Theo quý"), h("option", { value: "month" }, "Theo tháng"));
  kindSel.value = f.kind;
  const yearIn = h("input", { type: "number", min: "2000", max: "2100", value: String(f.year),
    onchange: (e) => { const y = Number(e.target.value); if (Number.isInteger(y) && y >= 2000 && y <= 2100) { f.year = y; run(); } } });
  const csv = (path) => async () => { try { await downloadCsv(path); } catch (e) { toast(e.message, true); } };
  setPage("Tờ khai thuế GTGT (mẫu 01/GTGT)", [
    h("button", { class: "btn", onclick: () => csv("/api/tax/vat/return?" + qs() + "&format=csv")() }, "Xuất CSV tờ khai"),
    h("button", { class: "btn", onclick: () => csv("/api/tax/vat/listing?" + qs() + "&side=sales&format=csv")() }, "Xuất CSV bảng kê bán ra"),
    h("button", { class: "btn", onclick: () => csv("/api/tax/vat/listing?" + qs() + "&side=purchases&format=csv")() }, "Xuất CSV bảng kê mua vào"),
  ],
  h("div", { class: "note" }, TX_DISCLAIMER),
  h("section", { class: "panel" }, h("div", { class: "filters" }, field("Kỳ khai", kindSel), field("Năm", yearIn), field("Kỳ", noSel)), out));
  fillNo();

  let cache = null;
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang lập số liệu…"));
    try { cache = await api("GET", "/api/tax/vat/return?" + qs()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    paint();
  };
  const paint = () => {
    const d = cache;
    const body = h("div");
    fill(out,
      h("div", { class: "filters" }, h("div", null,
        h("b", null, d.period.form_label), h("div", { class: "hint" }, `Kỳ ${d.period.label}: từ ${fd(d.period.from)} đến ${fd(d.period.to)}. Hạn nộp hồ sơ khai: ${txDate(d.period.deadline)} `
          + "(chỉ xét thứ Bảy, Chủ nhật, chưa xét ngày lễ hoặc gia hạn nộp thuế)."),
        h("div", { class: "hint" }, d.frequency.message || ""))),
      ...txWarnings(d.warnings),
      txTabs([["return", "Tờ khai 01/GTGT"], ["sales", "Bảng kê bán ra"], ["purchases", "Bảng kê mua vào"]], f.tab, (k) => { f.tab = k; paint(); }),
      body);
    if (f.tab === "return") fill(body, vatReturnView(d, run));
    else vatListingView(body, f.tab, qs, live);
  };
  await run();
}

function vatReturnView(d, reload) {
  const rows = d.rows.map((r) => {
    const code = [r.code_value, r.code_tax].filter(Boolean).map((c) => "[" + c + "]").join(" ");
    const val = r.flag !== null && r.flag !== undefined ? (r.flag ? "X" : "") : txNum(r.value);
    return { cls: r.bold ? "parent" : "", cells: [
      code,
      [h("span", { class: "indent" + Math.min(r.level, 4) }, r.label.replace(/^\[[0-9a-z]+\]\s*/, ""), r.note ? h("div", { class: "hint" }, r.note) : null), ""],
      [val, "num"], [txNum(r.tax), "num"], [r.code_value || r.code_tax ? txBadge(r.status) : "", ""]] };
  });
  const adjErr = errBox();
  const inputs = {};
  const adjForm = h("div", { class: "form-grid" }, Object.entries(d.adjustment_labels).map(([k, label]) => {
    inputs[k] = h("input", { type: "text", inputmode: "numeric", maxlength: 14, value: d.adjustments[k] === undefined ? "" : String(d.adjustments[k]),
      disabled: !can("accountant") });
    return field(label, inputs[k], null, k === "nd25" || k === "c40b" ? "span2" : "");
  }));
  const saveAdj = async () => {
    adjErr.hidden = true;
    try {
      const values = {};
      for (const [k, el] of Object.entries(inputs)) values[k] = txInt(el.value, d.adjustment_labels[k].split("]")[0] + "]");
      await api("PUT", "/api/tax/vat/adjustments", { kind: d.period.kind, year: d.period.year, no: d.period.no, values });
      toast("Đã lưu số nhập tay"); reload();
    } catch (e) { showErr(adjErr, e); }
  };
  const off = d.offset;
  const offErr = errBox();
  const blocked = d.blockers.length > 0;
  const post = async () => {
    const txt = `Lập chứng từ bù trừ thuế GTGT ${d.period.label}: Nợ TK ${d.ledger.out_account}, Có TK 133 số tiền ${money(off.amount)} đ, ngày ${fd(off.date)}? `
      + (off.voucher ? "Chứng từ bù trừ cũ của kỳ này sẽ được thay thế." : "");
    if (!(await confirmBox(txt, off.voucher ? "Lập lại" : "Lập chứng từ"))) return;
    offErr.hidden = true;
    try {
      const r = await api("POST", "/api/tax/vat/offset", { kind: d.period.kind, year: d.period.year, no: d.period.no });
      toast(r.voucher_no ? `Đã lập chứng từ ${r.voucher_no}` : "Không có số tiền bù trừ; không có chứng từ"); reload();
    } catch (e) { showErr(offErr, e); }
  };
  const del = async () => {
    if (!(await confirmBox("Xóa chứng từ bù trừ của kỳ này?", "Xóa", true))) return;
    try { await api("DELETE", `/api/tax/vat/offset?kind=${d.period.kind}&year=${d.period.year}&no=${d.period.no}`); toast("Đã xóa chứng từ bù trừ"); reload(); }
    catch (e) { showErr(offErr, e); }
  };
  return [
    tbl(["Chỉ tiêu", "Nội dung", ["Giá trị", "num"], ["Thuế GTGT", "num"], "Kiểm chứng"], rows, "fs"),
    h("div", { class: "hint" }, "Đơn vị tính: đồng. Chỉ gồm chứng từ đã ghi sổ. Số âm đặt trong ngoặc đơn. Chỉ tiêu 'Chưa kiểm chứng' cần đối chiếu Phụ lục I Thông tư 89/2026/TT-BTC trước khi dùng."),
    h("h2", null, "Số nhập tay (sổ cái không có dữ liệu)"),
    h("div", { class: "hint" }, "Bỏ trống để xóa. Số nhập chỉ dùng để tính tờ khai và chứng từ bù trừ, không tạo bút toán."),
    adjForm, adjErr,
    can("accountant") ? h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: saveAdj }, "Lưu số nhập tay")) : null,
    h("h2", null, "Chứng từ bù trừ thuế GTGT cuối kỳ"),
    h("div", { class: "hint" }, `Số được bù trừ: ${money(off.amount)} đ = nhỏ nhất của thuế đầu ra [35], số được khấu trừ theo tờ khai (${money(off.available)} đ) và số dư TK 133 cuối kỳ trên sổ cái (${money(d.ledger.end_before_offset)} đ).`),
    off.lines.length ? tbl(["Diễn giải", "TK Nợ", "TK Có", ["Số tiền", "num"]],
      off.lines.map((l) => ({ cells: [l.description, l.debit_account, l.credit_account, [money(l.amount), "num"]] }))) : h("div", { class: "empty" }, "Không có số tiền cần bù trừ trong kỳ này."),
    off.voucher ? h("div", { class: "note ok" }, `Đã có chứng từ ${off.voucher.no} ngày ${fd(off.voucher.date)}, số tiền ${money(off.voucher.amount)} đ. `,
      h("a", { href: "#/v/tax" }, "Xem các chứng từ loại Thuế")) : null,
    blocked ? h("div", { class: "err" }, "Chưa lập được chứng từ bù trừ: " + d.blockers.join("; ")) : null,
    offErr,
    can("accountant") ? h("div", { class: "btn-row" },
      off.voucher ? h("button", { class: "btn danger", onclick: del }, "Xóa chứng từ bù trừ") : null,
      h("button", { class: "btn primary", disabled: blocked, onclick: post }, off.voucher ? "Lập lại chứng từ bù trừ" : "Lập chứng từ bù trừ")) : null,
  ];
}

async function vatListingView(body, side, qs, live) {
  fill(body, h("div", { class: "empty" }, "Đang lập bảng kê…"));
  let d;
  try { d = await api("GET", "/api/tax/vat/listing?" + qs() + "&side=" + side); } catch (e) { fill(body, h("div", { class: "err" }, e.message)); return; }
  if (!live()) return;
  const sales = side === "sales";
  const head = ["STT", "Số chứng từ", "Ký hiệu hóa đơn", "Số hóa đơn", "Ngày hóa đơn", sales ? "Người mua" : "Người bán", "Mã số thuế",
    ["Giá trị chưa thuế", "num"], ["Thuế suất", "num"], ["Thuế GTGT", "num"], "Ghi chú"];
  const rows = [];
  let tv = 0, tt = 0;
  for (const g of d.groups) {
    rows.push({ cls: "parent", cells: [[g.label, ""], "", "", "", "", "", "", "", "", "", ""] });
    for (const r of g.rows) {
      rows.push({ cells: [String(r.stt), r.voucher_no, r.invoice_symbol, r.invoice_no, r.invoice_date ? fd(r.invoice_date) : "", r.partner_name, r.partner_tax_code,
        [money(r.value), "num"], [r.rate === null ? "" : r.rate + " %", "num"], [money(r.tax), "num"], r.note] });
    }
    rows.push({ cls: "total", cells: ["", "Tổng", "", "", "", "", "", [money(g.total_value), "num"], "", [money(g.total_tax), "num"], ""] });
    tv += g.total_value; tt += g.total_tax;
  }
  fill(body,
    h("div", { class: "note" }, d.note),
    d.groups.length ? tbl(head, rows) : h("div", { class: "empty" }, "Không có hóa đơn trong kỳ."),
    d.groups.length ? h("div", { class: "totals" }, h("span", null, "Tổng giá trị", h("b", null, money(tv))), h("span", null, "Tổng thuế GTGT", h("b", null, money(tt)))) : null);
}

// ======================================================================================= THUẾ TNDN
async function pageTaxCit(m, live) {
  const now = new Date();
  const f = { year: now.getFullYear(), scope: "Y" };
  const out = h("div");
  const yearIn = h("input", { type: "number", min: "2000", max: "2100", value: String(f.year),
    onchange: (e) => { const y = Number(e.target.value); if (Number.isInteger(y) && y >= 2000 && y <= 2100) { f.year = y; run(); } } });
  const scopeSel = h("select", { onchange: (e) => { f.scope = e.target.value; run(); } },
    ["Q1", "Q2", "Q3", "Q4"].map((s) => h("option", { value: s }, `Tạm tính quý ${s[1]} (lũy kế từ đầu năm)`)), h("option", { value: "Y" }, "Quyết toán năm"));
  scopeSel.value = f.scope;
  setPage("Thuế thu nhập doanh nghiệp", [
    h("button", { class: "btn", onclick: async () => { try { await downloadCsv(`/api/tax/cit/calc?year=${f.year}&scope=${f.scope}&format=csv`); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
  ],
  h("div", { class: "note" }, TX_DISCLAIMER),
  h("section", { class: "panel" }, h("div", { class: "filters" }, field("Kỳ tính thuế (năm)", yearIn), field("Kỳ", scopeSel)), out));
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang lập số liệu…"));
    let d;
    try { d = await api("GET", `/api/tax/cit/calc?year=${f.year}&scope=${f.scope}`); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    fill(out, citView(d, run));
  };
  await run();
}

function citView(d, reload) {
  const s = d.summary;
  const rows = d.rows.map((r) => ({ cls: r.bold ? "parent" : "", cells: [
    r.code,
    [h("span", { class: "indent" + Math.min(r.level, 4) }, r.label, r.note ? h("div", { class: "hint" }, r.note) : null), ""],
    [r.code === "C7a" ? r.value + " %" : txNum(r.value), "num"], [txBadge(r.status), ""]] }));
  const isY = d.scope === "Y";
  const canEdit = can("accountant");
  const inputs = {};
  const adjErr = errBox();
  const mk = (k, label, hint) => {
    inputs[k] = h("input", { type: "text", inputmode: "numeric", maxlength: 14, disabled: !canEdit,
      value: d.adjustments[k] === null || d.adjustments[k] === undefined ? "" : String(d.adjustments[k]) });
    return field(label, inputs[k], hint);
  };
  const fields = Object.entries(d.adjustment_labels).map(([k, label]) => mk(k, label + (isY ? "" : " (lũy kế từ đầu năm)"), null));
  if (isY) fields.push(mk("g2", "[G2] Thuế TNDN đã tạm nộp trong năm (bỏ trống để dùng số gợi ý từ sổ cái: " + money(s.g2_suggested) + " đ)", null));
  const rate = h("select", { disabled: !canEdit }, h("option", { value: "" }, "Tự xác định theo doanh thu năm trước"),
    d.rate_choices.map((r) => h("option", { value: String(r) }, r + " %")));
  rate.value = d.adjustments.rate_override === null ? "" : String(d.adjustments.rate_override);
  const linked = h("input", { type: "checkbox", checked: !!d.adjustments.linked, disabled: !canEdit });
  const months = h("input", { type: "text", inputmode: "numeric", maxlength: 2, value: String(d.adjustments.prev_months), disabled: !canEdit });
  const saveAdj = async () => {
    adjErr.hidden = true;
    try {
      const values = {};
      for (const [k, el] of Object.entries(inputs)) {
        const v = txInt(el.value, k);
        if (k === "g2") values[k] = v; else values[k] = v === null ? 0 : v;
      }
      values.rate_override = rate.value === "" ? null : Number(rate.value);
      values.linked = linked.checked;
      const pm12 = txInt(months.value, "Số tháng hoạt động năm trước");
      values.prev_months = pm12 === null ? 12 : pm12;
      await api("PUT", "/api/tax/cit/adjustments", { year: d.year, scope: d.scope, values });
      toast("Đã lưu số nhập tay"); reload();
    } catch (e) { showErr(adjErr, e); }
  };
  const bookErr = errBox();
  const label = isY ? `quyết toán năm ${d.year}` : `quý ${d.scope[1]}/${d.year}`;
  const book = async () => {
    const ex = d.expense_account || "8211";
    const what = s.delta >= 0 ? `Nợ TK ${ex}, Có TK 3334 số tiền ${money(s.delta)} đ` : `Nợ TK 3334, Có TK ${ex} số tiền ${money(-s.delta)} đ (điều chỉnh giảm)`;
    const txt = `Ghi sổ chi phí thuế TNDN hiện hành ${label}: ${s.delta === 0 ? "không có số tiền chênh lệch, không lập chứng từ" : what}, ngày ${fd(d.to)}? `
      + (d.booked ? "Ghi sổ cũ của kỳ này sẽ được thay thế." : "");
    if (!(await confirmBox(txt, d.booked ? "Ghi lại" : "Ghi sổ"))) return;
    bookErr.hidden = true;
    try {
      const r = await api("POST", "/api/tax/cit/book", { year: d.year, scope: d.scope });
      toast(r.voucher_no ? `Đã lập chứng từ ${r.voucher_no}` : "Đã ghi nhận, không có chứng từ (chênh lệch bằng 0)"); reload();
    } catch (e) { showErr(bookErr, e); }
  };
  const unbook = async () => {
    if (!(await confirmBox(`Xóa ghi sổ chi phí thuế ${label}? Chứng từ liên quan sẽ bị xóa.`, "Xóa", true))) return;
    try { await api("DELETE", `/api/tax/cit/book?year=${d.year}&scope=${d.scope}`); toast("Đã xóa ghi sổ"); reload(); } catch (e) { showErr(bookErr, e); }
  };
  const lossErr = errBox();
  const ly = h("input", { type: "text", inputmode: "numeric", maxlength: 4, placeholder: "Năm phát sinh lỗ", disabled: !canEdit });
  const la = h("input", { type: "text", inputmode: "numeric", maxlength: 14, placeholder: "Số lỗ (đồng)", disabled: !canEdit });
  const lu = h("input", { type: "text", inputmode: "numeric", maxlength: 14, placeholder: "Đã dùng các năm trước", disabled: !canEdit });
  const ln = h("input", { type: "text", maxlength: 200, placeholder: "Ghi chú", disabled: !canEdit });
  const saveLoss = async () => {
    lossErr.hidden = true;
    try {
      const body = { loss_year: txInt(ly.value, "Năm phát sinh lỗ"), amount: txInt(la.value, "Số lỗ"), used_prior: txInt(lu.value, "Số đã dùng") || 0, note: ln.value };
      if (body.loss_year === null || body.amount === null) throw new Error("Cần nhập năm phát sinh lỗ và số lỗ");
      await api("PUT", "/api/tax/cit/losses", body);
      toast("Đã lưu khoản lỗ"); reload();
    } catch (e) { showErr(lossErr, e); }
  };
  const lossRows = d.losses.map((x) => ({ cells: [String(x.loss_year), [money(x.amount), "num"], [money(x.used_prior), "num"], [money(x.used_in_system), "num"], [money(x.remaining), "num"],
    "đến hết năm " + x.last_year, x.expired ? h("span", { class: "badge off" }, "Hết hạn chuyển lỗ") : x.eligible ? h("span", { class: "badge posted" }, "Được chuyển") : h("span", { class: "badge draft" }, "Chưa đến năm sử dụng"),
    x.source === "manual" ? "Nhập tay" : "Từ quyết toán đã ghi sổ",
    x.source === "manual" && canEdit ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: async () => {
      if (!(await confirmBox(`Xóa khoản lỗ năm ${x.loss_year}?`, "Xóa", true))) return;
      try { await api("DELETE", `/api/tax/cit/losses?loss_year=${x.loss_year}`); toast("Đã xóa"); reload(); } catch (e) { showErr(lossErr, e); }
    } }, "Xóa")), ""] : ""] }));
  const bk = d.booked;
  return h("div", null,
    h("div", { class: "filters" }, h("div", null,
      h("b", null, `Thuế suất áp dụng: ${d.rate} %`), h("div", { class: "hint" }, d.rate_note),
      h("div", { class: "hint" }, `Kỳ ${label}: ${fd(d.from)} đến ${fd(d.to)}. ${isY ? "Hạn nộp hồ sơ quyết toán" : "Hạn tạm nộp thuế (không phải nộp tờ khai tạm tính)"}: ${txDate(d.deadline)}. `
        + "Hạn có thể được gia hạn theo văn bản riêng; công cụ không xét.")),
    ),
    ...txWarnings(d.warnings),
    tbl(["Chỉ tiêu", "Nội dung", ["Giá trị", "num"], "Kiểm chứng"], rows, "fs"),
    h("div", { class: "hint" }, "Đơn vị tính: đồng. Lợi nhuận kế toán trước thuế lấy từ chỉ tiêu 50 của báo cáo kết quả kinh doanh (B02-DN). Số âm đặt trong ngoặc đơn."),
    h("div", { class: "totals" },
      h("span", null, "Thuế TNDN lũy kế đến hết kỳ", h("b", null, money(s.tax_ytd))),
      h("span", null, "Đã ghi sổ các kỳ trước", h("b", null, money(s.booked_before))),
      h("span", null, s.delta >= 0 ? "Cần ghi sổ kỳ này" : "Điều chỉnh giảm kỳ này", h("b", null, money(Math.abs(s.delta))))),
    h("h2", null, "Số nhập tay"),
    h("div", { class: "hint" }, isY ? "Nhập số của cả năm." : "Nhập số lũy kế từ đầu năm đến hết quý (tạm tính theo lũy kế, tạm chuyển lỗ)."),
    h("div", { class: "form-grid" }, fields, field("Thuế suất áp dụng", rate, "Doanh nghiệp mới thành lập tự xác định theo doanh thu dự kiến."),
      field("Số tháng hoạt động của năm trước (1 đến 12)", months, "Dưới 12 tháng thì doanh thu được quy đổi theo năm."),
      h("label", { class: "f" }, h("span", null, linked, " Thuộc diện loại trừ thuế suất 15 %, 17 % (công ty con, có quan hệ liên kết không đủ điều kiện)"))),
    adjErr,
    canEdit ? h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: saveAdj }, "Lưu số nhập tay")) : null,
    h("h2", null, "Ghi sổ chi phí thuế TNDN hiện hành"),
    bk ? h("div", { class: "note ok" }, `Đã ghi sổ ${label}: ${bk.no ? "chứng từ " + bk.no + ", " : "không có chứng từ, "}số tiền ${txNum(bk.amount)} đ, thuế lũy kế ${money(bk.tax_ytd)} đ.`) : null,
    bookErr,
    canEdit ? h("div", { class: "btn-row" },
      bk ? h("button", { class: "btn danger", onclick: unbook }, "Xóa ghi sổ kỳ này") : null,
      h("button", { class: "btn primary", disabled: !d.can_book, onclick: book }, bk ? "Ghi sổ lại" : "Ghi sổ chi phí thuế")) : null,
    h("div", { class: "hint" }, "Chi phí thuế hiện hành ghi vào tài khoản chi tiết 8211 hoặc 82111 (TK 8211 có tài khoản con thì dùng 82111), đối ứng TK 3334. "
      + "Ghi sổ quyết toán năm sẽ ghi nhận số lỗ đã dùng và lỗ phát sinh của năm."),
    h("h2", null, "Lỗ được chuyển"),
    h("div", { class: "hint" }, "Lỗ được chuyển liên tục tối đa số năm theo bảng tham số, kể từ năm sau năm phát sinh lỗ; dùng khoản lỗ cũ nhất trước."),
    d.losses.length ? tbl(["Năm phát sinh", ["Số lỗ", "num"], ["Đã dùng trước (nhập)", "num"], ["Đã dùng trong hệ thống", "num"], ["Còn lại", "num"], "Hạn chuyển", "Tình trạng", "Nguồn", ""], lossRows)
      : h("div", { class: "empty" }, "Chưa có khoản lỗ nào."),
    canEdit ? h("div", { class: "form-grid" }, field("Năm phát sinh lỗ", ly), field("Số lỗ", la), field("Đã dùng các năm trước", lu), field("Ghi chú", ln)) : null,
    lossErr,
    canEdit ? h("div", { class: "btn-row" }, h("button", { class: "btn", onclick: saveLoss }, "Thêm hoặc cập nhật khoản lỗ")) : null);
}

// ======================================================================================= THAM SỐ PHÁP LÝ
async function pageTaxParams(m, live) {
  const out = h("div");
  const load = async () => {
    let d;
    try { d = await api("GET", "/api/tax/params"); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const own = can("owner");
    const rows = d.rows.map((r) => ({ cells: [
      [h("div", null, h("b", null, r.code), h("div", { class: "hint" }, r.label)), ""],
      [r.value.length > 40 ? r.value.slice(0, 40) + "…" : r.value, "num"],
      `${fd(r.valid_from)} đến ${r.valid_to ? fd(r.valid_to) : "nay"}`,
      [h("div", null, r.source_doc, r.source_clause ? h("div", { class: "hint" }, r.source_clause) : null,
        /^https:\/\//.test(r.source_url) ? h("a", { href: r.source_url, target: "_blank", rel: "noopener noreferrer" }, "Mở nguồn") : null,
        r.verified_note ? h("div", { class: "hint" }, r.verified_note) : null), ""],
      txBadge(r.verify_status),
      own ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => editParam(r, load) }, "Sửa")), ""] : ""] }));
    fill(out, tbl(["Tham số", ["Giá trị", "num"], "Hiệu lực", "Nguồn pháp lý", "Kiểm chứng", ""], rows));
  };
  setPage("Tham số pháp lý thuế", null,
    h("div", { class: "note" }, "Mọi thuế suất, hạn mức, mốc ngày dùng trong tính thuế nằm ở bảng này, có thời gian hiệu lực, nguồn và trạng thái kiểm chứng. "
      + "Đã kiểm chứng: đọc văn bản trên trang chính thống. Nguồn thứ cấp: đối chiếu từ báo, hãng kiểm toán hoặc nhà cung cấp phần mềm, chưa đọc bản gốc. Chưa kiểm chứng: cần đối chiếu trước khi dựa vào. "
      + "Bản PDF, DOC không được tải; URL bản PDF nếu biết nằm ở ghi chú. " + TX_DISCLAIMER),
    h("section", { class: "panel" }, out));
  await load();
}

function editParam(r, done) {
  const value = h("input", { type: "text", maxlength: 400, value: r.value });
  const to = h("input", { type: "date", value: r.valid_to || "" });
  const st = h("select", null, Object.entries(TX_STATUS).map(([k, v]) => h("option", { value: k }, v[1])));
  st.value = r.verify_status;
  const note = h("textarea", { rows: 4, maxlength: 1500, value: r.verified_note || "" });
  const err = errBox();
  const mod = modal(`Sửa tham số ${r.code} (từ ${fd(r.valid_from)})`, h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    try {
      await api("PUT", "/api/tax/params", { code: r.code, valid_from: r.valid_from, value: value.value, valid_to: to.value, verify_status: st.value, verified_note: note.value });
      mod.close(); toast("Đã lưu tham số"); done();
    } catch (ex) { showErr(err, ex); }
  } },
    h("div", { class: "note" }, "Sửa tham số làm đổi cách tính của doanh nghiệp này. Chỉ đổi khi đã đối chiếu văn bản gốc; ghi rõ cách kiểm chứng vào ghi chú."),
    field("Giá trị", value), field("Ngày hết hiệu lực (bỏ trống nếu còn hiệu lực)", to), field("Trạng thái kiểm chứng", st), field("Ghi chú kiểm chứng", note), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"), h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}
