/* Mô-đun giao diện: Lương, bảo hiểm và thuế thu nhập cá nhân (#/payroll/...).
   Máy chủ bọc tệp này trong một hàm riêng và khai báo sẵn các hàm tiện ích của app.js (h, fill, api, modal, field, tbl, setPage,
   money, fd, pm, can, toast, ...), nên không khai báo lại các tên đó ở đây. Không dùng innerHTML hay thuộc tính on... dạng chuỗi. */
(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Nhân sự và lương", [
    ["#/payroll/employees", "Người lao động", "accountant"],
    ["#/payroll/sheets", "Bảng lương theo tháng", "accountant"],
    ["#/payroll/tax", "Thuế TNCN khấu trừ", "accountant"],
    ["#/payroll/params", "Tham số lương và bảo hiểm"],
  ]]],
  routes: [
    [/^#\/payroll\/employees$/, payrollEmployeesPage],
    [/^#\/payroll\/sheets$/, payrollSheetsPage],
    [/^#\/payroll\/sheet\/([0-9]+)$/, payrollSheetPage],
    [/^#\/payroll\/tax$/, payrollTaxPage],
    [/^#\/payroll\/params$/, payrollParamsPage],
  ],
});

const PR_DISCLAIMER = "Công cụ hỗ trợ tính toán và hạch toán, không phải tư vấn pháp lý hay thuế. Kế toán trưởng cần đối chiếu tham số với văn bản hiện hành trước khi ghi sổ, khấu trừ và kê khai.";
const PR_CONTRACTS = [
  ["indefinite", "Hợp đồng lao động không xác định thời hạn"],
  ["fixed", "Hợp đồng lao động xác định thời hạn từ 3 tháng trở lên"],
  ["short", "Hợp đồng lao động dưới 3 tháng"],
  ["probation", "Hợp đồng thử việc"],
  ["service", "Hợp đồng dịch vụ, không ký hợp đồng lao động"],
];
const PR_STATE = { draft: ["Bản nháp", "draft"], posted: ["Đã ghi sổ", "posted"], voucher_draft: ["Chứng từ chưa ghi sổ", "off"] };
const PR_STATUS_CLASS = { verified: "posted", partial: "draft", unverified: "off" };
const PR_GROUP_LABEL = { tax: "Thuế thu nhập cá nhân", si: "Bảo hiểm, kinh phí công đoàn, lương tối thiểu và lương cơ sở", info: "Chỉ để tham khảo (mô-đun không dùng để tính)" };

// confirmBox của app.js luôn trả về false (onClose chạy trước resolve(true)), nên mô-đun dùng hộp xác nhận riêng.
function prConfirm(msg, okLabel, danger) {
  return new Promise((resolve) => {
    let decided = false, m;
    const done = (v) => { if (!decided) { decided = true; resolve(v); } };
    const body = h("div", null, h("p", null, msg), h("div", { class: "btn-row" },
      h("button", { class: "btn", type: "button", onclick: () => { done(false); m.close(); } }, "Hủy"),
      h("button", { class: "btn " + (danger ? "danger" : "primary"), type: "button", onclick: () => { done(true); m.close(); } }, okLabel || "Đồng ý")));
    m = modal("Xác nhận", body, { onClose: () => done(false) });
  });
}
function prNote() { return h("div", { class: "note" }, PR_DISCLAIMER); }
function prNum(v) { return [v ? money(v) : "", "num"]; }
function prSelect(options, value, onchange) {
  return h("select", { onchange }, options.map(([k, l]) => h("option", { value: k, selected: String(k) === String(value) }, l)));
}
function prMoneyInput(value, onset, label) {
  const el = h("input", { type: "text", inputmode: "numeric", class: "num", size: "13", value: value ? nf.format(value) : "", "aria-label": label || "Số tiền" });
  el.addEventListener("input", () => onset(pm(el.value)));
  el.addEventListener("blur", () => { const v = pm(el.value); el.value = v ? nf.format(v) : ""; });
  return el;
}
function prUnitText(unit, v) {
  if (unit === "bps") return nf.format(v / 100) + " %";
  if (unit === "times") return v + " lần";
  if (unit === "days") return v + " ngày";
  return money(v) + " đ";
}
function prBadge(status, label) { return h("span", { class: "badge " + (PR_STATUS_CLASS[status] || "off") }, label); }
function prLink(url) {
  if (!/^https?:\/\/[A-Za-z0-9._~:\/?#@!$&'()*+,;=%\[\]-]+$/.test(url || "")) return url || "";
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, "Mở nguồn");
}
function prMonthText(m) { return m ? m.slice(5) + "/" + m.slice(0, 4) : ""; }

// ---------------------------------------------------------------- người lao động
async function payrollEmployeesPage(m, live) {
  await loadLookups();
  if (!live()) return;
  const f = { q: "", active: true };
  const out = h("div");
  let rows = [];
  const load = async () => {
    const qs = new URLSearchParams();
    if (f.q) qs.set("q", f.q);
    if (f.active) qs.set("active", "1");
    try { rows = await api("GET", "/api/payroll/employees?" + qs); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const yn = (b) => (b ? "Có" : "");
    const trs = rows.map((r) => ({
      cls: r.leave_date && r.leave_date < todayISO() ? "muted" : "",
      cells: [r.partner_code, r.partner_name, r.tax_code, [String(r.dependents), "num"], "Vùng " + ["I", "II", "III", "IV"][r.region - 1],
        prNum(r.insured_salary), [[yn(r.bhxh), yn(r.bhyt), yn(r.bhtn)].map((x) => (x ? "x" : "-")).join(" "), "c"],
        r.contract_label, fd(r.join_date), r.leave_date ? fd(r.leave_date) : "", r.cost_account + (r.object_code ? " / " + r.object_code : ""),
        r.resident ? "" : h("span", { class: "badge off" }, "Không cư trú"),
        [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => payrollEmployeeForm(r, rows, afterSave) }, "Sửa"))]],
    }));
    fill(out, rows.length ? tbl(["Mã", "Họ tên", "Mã số thuế", ["Người phụ thuộc", "num"], "Vùng lương", ["Lương đóng bảo hiểm", "num"], ["BHXH BHYT BHTN", "c"],
      "Loại hợp đồng", "Ngày vào", "Ngày nghỉ", "TK chi phí / bộ phận", "", ""], trs)
      : h("div", { class: "empty" }, "Chưa có người lao động. Bấm Thêm người lao động để khai báo."));
  };
  const afterSave = async () => { try { await loadLookups(); } catch (e) { /* danh sách tra cứu tải lại ở lần sau */ } load(); };
  setPage("Người lao động", can("accountant") ? h("button", { class: "btn primary", onclick: () => payrollEmployeeForm(null, rows, afterSave) }, "Thêm người lao động") : null,
    prNote(),
    h("div", { class: "note" }, "Mỗi người lao động liên kết với một đối tượng loại Nhân viên để hạch toán TK 334 theo từng người. Thông tin mã số thuế và người phụ thuộc là dữ liệu cá nhân, chỉ vai trò Kế toán trở lên được xem."),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Tìm theo mã, tên, mã số thuế", h("input", { type: "text", maxlength: 100, onchange: (e) => { f.q = e.target.value.trim(); load(); } }), null, "grow"),
      h("label", { class: "f" }, h("span", null, h("input", { type: "checkbox", checked: true, onchange: (e) => { f.active = e.target.checked; load(); } }), " Chỉ người đang làm việc"))), out));
  await load();
}

function payrollEmployeeForm(r, all, done) {
  const linked = new Set(all.map((x) => x.partner_id));
  const candidates = (S.partners || []).filter((p) => p.kind === "employee" && p.active && !linked.has(p.id));
  const v = r || { tax_code: "", dependents: 0, region: 1, salary: 0, insured_salary: 0, join_date: todayISO(), leave_date: "", contract_type: "indefinite",
    bhxh: true, bhyt: true, bhtn: true, resident: true, claim_deduction: true, cost_account: "6421", object_code: "" };
  const fe = {
    partner: prSelect([["", "Tạo nhân viên mới"], ...candidates.map((p) => [String(p.id), p.code + " - " + p.name])], "", () => sync()),
    name: h("input", { type: "text", maxlength: 200 }),
    code: h("input", { type: "text", maxlength: 20, placeholder: "Để trống để tự đánh số" }),
    tax: h("input", { type: "text", inputmode: "numeric", maxlength: 14, value: v.tax_code }),
    dep: h("input", { type: "number", min: "0", max: "20", value: String(v.dependents) }),
    region: prSelect([[1, "Vùng I"], [2, "Vùng II"], [3, "Vùng III"], [4, "Vùng IV"]], v.region),
    salary: h("input", { type: "text", inputmode: "numeric", class: "num", value: v.salary ? nf.format(v.salary) : "" }),
    insured: h("input", { type: "text", inputmode: "numeric", class: "num", value: v.insured_salary ? nf.format(v.insured_salary) : "" }),
    join: h("input", { type: "date", value: v.join_date }),
    leave: h("input", { type: "date", value: v.leave_date || "" }),
    contract: prSelect(PR_CONTRACTS, v.contract_type),
    bhxh: h("input", { type: "checkbox", checked: !!v.bhxh }), bhyt: h("input", { type: "checkbox", checked: !!v.bhyt }),
    bhtn: h("input", { type: "checkbox", checked: !!v.bhtn }), resident: h("input", { type: "checkbox", checked: !!v.resident }),
    claim: h("input", { type: "checkbox", checked: !!v.claim_deduction }),
    cost: h("input", { type: "text", list: "dl-acc", maxlength: 10, value: v.cost_account }),
    obj: h("input", { type: "text", maxlength: 20, value: v.object_code }),
  };
  const nameField = field("Họ tên", fe.name, null, "span2");
  const codeField = field("Mã nhân viên", fe.code);
  const sync = () => { const isNew = !fe.partner.value; nameField.hidden = !isNew; codeField.hidden = !isNew; };
  const err = errBox();
  const mod = modal(r ? "Sửa người lao động " + r.partner_code + " - " + r.partner_name : "Thêm người lao động", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    err.hidden = true;
    const body = { tax_code: fe.tax.value.trim(), dependents: pm(fe.dep.value), region: Number(fe.region.value), salary: pm(fe.salary.value),
      insured_salary: pm(fe.insured.value), join_date: fe.join.value, leave_date: fe.leave.value || null, contract_type: fe.contract.value,
      bhxh: fe.bhxh.checked, bhyt: fe.bhyt.checked, bhtn: fe.bhtn.checked, resident: fe.resident.checked, claim_deduction: fe.claim.checked,
      cost_account: fe.cost.value.trim(), object_code: fe.obj.value.trim() };
    try {
      if (r) await api("PUT", "/api/payroll/employees/" + r.id, body);
      else {
        if (fe.partner.value) body.partner_id = Number(fe.partner.value); else { body.name = fe.name.value; body.code = fe.code.value.trim(); }
        await api("POST", "/api/payroll/employees", body);
      }
      mod.close(); toast("Đã lưu người lao động"); done();
    } catch (ex) { showErr(err, ex); }
  } },
    h("div", { class: "form-grid" },
      r ? null : field("Đối tượng liên kết", fe.partner, "Chọn nhân viên đã có ở danh mục đối tượng hoặc tạo mới"), r ? null : nameField, r ? null : codeField,
      field("Mã số thuế cá nhân", fe.tax, "10 chữ số, hoặc số định danh 12 chữ số"), field("Số người phụ thuộc", fe.dep),
      field("Vùng lương tối thiểu", fe.region, "Theo nơi làm việc của người lao động"), field("Loại hợp đồng", fe.contract, null, "span2"),
      field("Lương theo hợp đồng (đ)", fe.salary, "Dùng điền sẵn khi tạo bảng lương"), field("Lương đóng bảo hiểm (đ)", fe.insured, "Hệ thống tự áp mức sàn và mức trần"),
      field("Ngày vào", fe.join), field("Ngày nghỉ", fe.leave, "Để trống nếu còn làm việc"),
      field("TK chi phí lương", fe.cost, "622, 6271, 6411, 6421... (chọn theo bộ phận)"), field("Mã đối tượng tập hợp chi phí (bộ phận)", fe.obj, "Tùy chọn"),
      h("label", { class: "f" }, h("span", null, fe.bhxh, " Tham gia BHXH")), h("label", { class: "f" }, h("span", null, fe.bhyt, " Tham gia BHYT")),
      h("label", { class: "f" }, h("span", null, fe.bhtn, " Tham gia BHTN")), h("label", { class: "f" }, h("span", null, fe.resident, " Cá nhân cư trú")),
      h("label", { class: "f span2" }, h("span", null, fe.claim, " Tính giảm trừ gia cảnh tại đơn vị này (chỉ một nơi được tính)"))),
    err, h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))), { wide: true });
  sync();
}

// ---------------------------------------------------------------- danh sách bảng lương
async function payrollSheetsPage(m, live) {
  const f = { year: new Date().getFullYear() };
  const out = h("div");
  const load = async () => {
    let d;
    try { d = await api("GET", "/api/payroll/sheets?year=" + f.year); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    fill(out, d.sheets.length ? tbl(["Tháng", "Ngày chi trả", ["Số người", "num"], ["Tổng thu nhập", "num"], ["Bảo hiểm người lao động", "num"], ["Thuế TNCN", "num"],
      ["Thực lĩnh", "num"], "Trạng thái", "Chứng từ", ""], d.sheets.map((s) => ({
      cells: [prMonthText(s.month), fd(s.pay_date), [String(s.count), "num"], prNum(s.gross), prNum(s.insurance), prNum(s.tax), prNum(s.net),
        h("span", { class: "badge " + PR_STATE[s.state][1] }, PR_STATE[s.state][0]), s.voucher_no || "",
        [h("div", { class: "row-actions" }, h("a", { class: "btn small", href: "#/payroll/sheet/" + s.id }, "Mở"))]] })))
      : h("div", { class: "empty" }, "Chưa có bảng lương trong năm này. Bấm Tạo bảng lương tháng."));
  };
  const create = () => {
    const mon = h("input", { type: "month", value: todayISO().slice(0, 7) }), pay = h("input", { type: "date" });
    const err = errBox();
    const mod = modal("Tạo bảng lương tháng", h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      try {
        const body = { month: mon.value, prefill: true };
        if (pay.value) body.pay_date = pay.value;
        const d = await api("POST", "/api/payroll/sheets", body);
        mod.close(); location.hash = "#/payroll/sheet/" + d.sheet.id;
      } catch (ex) { showErr(err, ex); }
    } }, h("p", null, "Bảng lương được điền sẵn từ các người lao động đang làm việc trong tháng và có lương theo hợp đồng. Bạn chỉnh các khoản rồi xem trước, lưu nháp và ghi sổ."),
      h("div", { class: "form-grid" }, field("Tháng lương", mon), field("Ngày chi trả thu nhập", pay, "Để trống: ngày cuối tháng. Xác định kỳ tính thuế và tham số thuế áp dụng.")),
      err, h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
        h("button", { class: "btn primary", type: "submit" }, "Tạo bảng lương"))));
  };
  setPage("Bảng lương theo tháng", h("button", { class: "btn primary", onclick: create }, "Tạo bảng lương tháng"), prNote(),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Năm", h("input", { type: "number", min: "2000", max: "2100", value: String(f.year), onchange: (e) => { f.year = Number(e.target.value) || f.year; load(); } }))), out));
  await load();
}

// ---------------------------------------------------------------- một bảng lương
async function payrollSheetPage(m, live) {
  await loadLookups();
  const id = m[1];
  let d;
  try { d = await api("GET", "/api/payroll/sheets/" + id); } catch (e) { setPage("Bảng lương", null, h("div", { class: "err" }, e.message)); return; }
  if (!live()) return;
  const employees = can("accountant") ? await api("GET", "/api/payroll/employees").catch(() => []) : [];
  if (!live()) return;
  const body = h("div");
  const st = { sheet: d.sheet, rows: [], res: new Map(), totals: d.totals, journal: d.journal, warnings: d.warnings || [], error: d.error, diff: d.voucher_diff || 0, busy: false };
  const adopt = (data) => {
    st.sheet = data.sheet; st.totals = data.totals; st.journal = data.journal; st.warnings = data.warnings || []; st.error = data.error || null;
    st.diff = data.voucher_diff || 0;
    st.res = new Map(data.lines.map((l) => [l.employee_id, l]));
    st.rows = data.lines.map((l) => ({ employee_id: l.employee_id, emp_code: l.emp_code, emp_name: l.emp_name, expense_account: l.expense_account, object_code: l.object_code || "",
      salary: l.salary, allow_taxable: l.allow_taxable, allow_meal: l.allow_meal, allow_exempt: l.allow_exempt, bonus: l.bonus, other_deduction: l.other_deduction }));
  };
  adopt(d);
  const isDraft = () => st.sheet.state === "draft";
  const payload = () => ({ pay_date: st.sheet.pay_date, note: st.sheet.note, lines: st.rows.map((r) => ({ employee_id: r.employee_id, expense_account: r.expense_account.trim(),
    object_code: r.object_code.trim(), salary: r.salary, allow_taxable: r.allow_taxable, allow_meal: r.allow_meal, allow_exempt: r.allow_exempt,
    bonus: r.bonus, other_deduction: r.other_deduction })) });
  const run = async (fn) => {
    if (st.busy) return;
    st.busy = true;
    try { await fn(); } catch (e) { toast(e.message, true); } finally { st.busy = false; }
  };
  const preview = () => run(async () => {
    const r = await api("POST", "/api/payroll/preview", { month: st.sheet.month, ...payload() });
    st.totals = r.totals; st.journal = r.journal; st.warnings = r.warnings; st.error = null;
    st.res = new Map(r.lines.map((l) => [l.employee_id, l]));
    paint(); toast("Đã tính lại theo tham số hiện hành");
  });
  const save = async () => { adopt(await api("PUT", "/api/payroll/sheets/" + id, payload())); };
  const saveBtn = () => run(async () => { await save(); paint(); toast("Đã lưu bản nháp"); });
  const post = () => run(async () => {
    if (!(await prConfirm(`Ghi sổ bảng lương tháng ${prMonthText(st.sheet.month)}? Hệ thống tính lại theo hồ sơ và tham số hiện hành, lập chứng từ LG đã ghi sổ (Nợ chi phí, Có TK 334, TK 338; khấu trừ Nợ TK 334).`, "Ghi sổ"))) return;
    await save();
    adopt(await api("POST", `/api/payroll/sheets/${id}/post`));
    paint(); toast("Đã ghi sổ chứng từ " + st.sheet.voucher_no);
  });
  const unpost = () => run(async () => {
    if (!(await prConfirm(`Hủy ghi sổ: xóa chứng từ ${st.sheet.voucher_no} và đưa bảng lương về bản nháp?`, "Hủy ghi sổ", true))) return;
    adopt(await api("POST", `/api/payroll/sheets/${id}/unpost`));
    paint(); toast("Đã hủy ghi sổ");
  });
  const del = () => run(async () => {
    if (!(await prConfirm(`Xóa bản nháp bảng lương tháng ${prMonthText(st.sheet.month)}?`, "Xóa", true))) return;
    await api("DELETE", "/api/payroll/sheets/" + id);
    location.hash = "#/payroll/sheets";
  });
  const addRow = (eid) => {
    const e = employees.find((x) => String(x.id) === String(eid));
    if (!e || st.rows.some((r) => r.employee_id === e.id)) return;
    st.rows.push({ employee_id: e.id, emp_code: e.partner_code, emp_name: e.partner_name, expense_account: e.cost_account, object_code: e.object_code || "",
      salary: e.salary, allow_taxable: 0, allow_meal: 0, allow_exempt: 0, bonus: 0, other_deduction: 0 });
    paint();
  };
  const textInput = (row, key, props) => { const el = h("input", { type: "text", ...props, value: row[key] }); el.addEventListener("input", () => { row[key] = el.value; }); return el; };

  const gridHead = ["Người lao động", "TK chi phí", "Bộ phận", ["Lương", "num"], ["Phụ cấp chịu thuế", "num"], ["Tiền ăn (bằng tiền)", "num"], ["Phụ cấp không chịu thuế", "num"],
    ["Thưởng", "num"], ["Giảm trừ khác", "num"], ["Tổng thu nhập", "num"], ["BHXH", "num"], ["BHYT", "num"], ["BHTN", "num"], ["Thu nhập tính thuế", "num"],
    ["Thuế TNCN", "num"], ["Thực lĩnh", "num"], ["BH và KPCĐ doanh nghiệp", "num"], ""];
  const paint = () => {
    const s = st.sheet, t = st.totals || {}, draft = isDraft();
    const rowsEl = st.rows.map((r, i) => {
      const x = st.res.get(r.employee_id);
      const money_in = (key, label) => (draft ? h("td", { class: "num" }, prMoneyInput(r[key], (v) => { r[key] = v; }, label + " " + r.emp_name)) : h("td", { class: "num" }, r[key] ? money(r[key]) : ""));
      const calc = (v) => h("td", { class: "num" }, x ? (v ? money(v) : "") : "");
      return h("tr", null,
        h("td", null, r.emp_code + " - " + r.emp_name + (x && x.tax_method !== "progressive" ? " (" + (x.tax_method === "flat" ? "khấu trừ toàn phần" : "không cư trú") + ")" : "")),
        h("td", null, draft ? textInput(r, "expense_account", { list: "dl-acc", maxlength: 10, "aria-label": "TK chi phí " + r.emp_name, class: "code" }) : r.expense_account),
        h("td", null, draft ? textInput(r, "object_code", { maxlength: 20, "aria-label": "Bộ phận " + r.emp_name, class: "code" }) : r.object_code),
        money_in("salary", "Lương"), money_in("allow_taxable", "Phụ cấp chịu thuế"), money_in("allow_meal", "Tiền ăn"), money_in("allow_exempt", "Phụ cấp không chịu thuế"),
        money_in("bonus", "Thưởng"), money_in("other_deduction", "Giảm trừ khác"),
        calc(x && x.gross), calc(x && x.bhxh_e), calc(x && x.bhyt_e), calc(x && x.bhtn_e), calc(x && x.tax_base), calc(x && x.tax), calc(x && x.net),
        calc(x && x.bhxh_er + x.bhyt_er + x.bhtn_er + x.kpcd),
        h("td", { class: "rm" }, draft ? h("button", { class: "icon-btn", type: "button", "aria-label": "Bỏ " + r.emp_name, onclick: () => { st.rows.splice(i, 1); st.res.delete(r.employee_id); paint(); } }, "×") : null));
    });
    const totalRow = h("tr", { class: "total" }, h("td", null, "Tổng cộng (" + st.rows.length + " người)"), h("td"), h("td"),
      ...["salary", "allow_taxable", "allow_meal", "allow_exempt", "bonus", "other_deduction"].map((k) => h("td", { class: "num" }, money(st.rows.reduce((a, r) => a + r[k], 0)))),
      ...[t.gross, t.bhxh_e, t.bhyt_e, t.bhtn_e, t.tax_base, t.tax, t.net, t.bhxh_er_total].map((v) => h("td", { class: "num" }, v ? money(v) : "")), h("td"));
    const free = employees.filter((e) => !st.rows.some((r) => r.employee_id === e.id));
    const picker = h("select", { "aria-label": "Chọn người lao động để thêm" }, h("option", { value: "" }, "Thêm người lao động..."),
      free.map((e) => h("option", { value: String(e.id) }, e.partner_code + " - " + e.partner_name)));
    picker.addEventListener("change", () => { if (picker.value) addRow(picker.value); });
    const stateInfo = PR_STATE[s.state];
    const dateIn = h("input", { type: "date", value: s.pay_date, disabled: !draft });
    dateIn.addEventListener("change", () => { st.sheet.pay_date = dateIn.value; });
    const noteIn = h("input", { type: "text", maxlength: 300, value: s.note || "", disabled: !draft });
    noteIn.addEventListener("input", () => { st.sheet.note = noteIn.value; });
    const actions = h("div", { class: "actions" },
      draft ? [h("button", { class: "btn", onclick: preview }, "Xem trước (tính lại)"), h("button", { class: "btn", onclick: saveBtn }, "Lưu bản nháp"),
        h("button", { class: "btn primary", onclick: post }, "Ghi sổ"), h("button", { class: "btn danger", onclick: del }, "Xóa bản nháp")]
        : h("button", { class: "btn danger", onclick: unpost }, "Hủy ghi sổ"));
    const journal = (st.journal || []).map((j) => ({ cells: [j.debit_account + " " + accName(j.debit_account), j.credit_account + " " + accName(j.credit_account), prNum(j.amount)] }));
    const journalTotal = (st.journal || []).reduce((a, j) => a + j.amount, 0);
    if (journal.length) journal.push({ cls: "total", cells: ["Tổng", "", prNum(journalTotal)] });
    fill(body,
      h("div", { class: "panel panel-pad stack" },
        h("div", { class: "filters" },
          h("div", null, h("b", null, "Tháng " + prMonthText(s.month)), " ", h("span", { class: "badge " + stateInfo[1] }, stateInfo[0]),
            s.voucher_no ? h("span", null, " Chứng từ ", h("a", { href: "#/v/payroll" }, s.voucher_no), " (" + money(s.voucher_total) + " đ)") : null),
          field("Ngày chi trả thu nhập", dateIn, "Xác định kỳ tính thuế và tham số thuế"), field("Ghi chú", noteIn, null, "grow")),
        actions),
      st.error ? h("div", { class: "err" }, "Không tính được theo tham số hiện hành, đang hiển thị số liệu đã lưu: " + st.error) : null,
      st.diff ? h("div", { class: "err" }, `Chứng từ ${s.voucher_no} lệch ${money(st.diff)} đ so với bảng lương (chứng từ có thể đã bị sửa ở màn hình chứng từ). Hủy ghi sổ và ghi sổ lại để đồng bộ.`) : null,
      st.warnings.length ? h("details", { class: "note" }, h("summary", null, `Có ${st.warnings.length} tham số chưa kiểm chứng đầy đủ đang được dùng`),
        h("ul", null, st.warnings.map((w) => h("li", null, `${w.label} (từ ${fd(w.valid_from)}): ${w.status_label}. Nguồn: ${w.source_doc}`)))) : null,
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Tổng thu nhập gồm lương, phụ cấp, tiền ăn, thưởng. Tiền ăn chi bằng tiền được miễn đến mức trần theo Tham số lương, phần vượt tính vào thu nhập chịu thuế. Giảm trừ khác: từ thiện, nhân đạo, khuyến học, hưu trí tự nguyện... trong mức được trừ; người dùng tự chịu trách nhiệm xác định."),
      h("div", { class: "table-wrap" }, h("table", { class: "grid-edit" },
        h("thead", null, h("tr", null, gridHead.map((x) => (Array.isArray(x) ? h("th", { class: x[1] }, x[0]) : h("th", null, x))))),
        h("tbody", null, rowsEl, totalRow))),
      draft && free.length ? h("div", { class: "filters" }, picker) : null,
      h("section", { class: "panel panel-pad" }, h("h2", null, "Bút toán dự kiến khi ghi sổ"),
        journal.length ? tbl(["Nợ tài khoản", "Có tài khoản", ["Số tiền", "num"]], journal) : h("div", { class: "empty" }, "Bấm Xem trước để tính bút toán."),
        h("div", { class: "hint" }, "Chi tiết theo từng người lao động (TK 334, 3383, 3384, 3386, 3335) nằm trong chứng từ; trích phần doanh nghiệp gộp theo tài khoản chi phí và bộ phận.")));
    setPage("Bảng lương tháng " + prMonthText(s.month), h("a", { class: "btn", href: "#/payroll/sheets" }, "Về danh sách"), prNote(), body);
  };
  paint();
}

// ---------------------------------------------------------------- thuế TNCN khấu trừ
async function payrollTaxPage(m, live) {
  const now = new Date();
  const f = { scope: "month", year: now.getFullYear(), month: now.getMonth() + 1, quarter: Math.floor(now.getMonth() / 3) + 1 };
  const out = h("div");
  const pathFor = (extra) => {
    if (f.scope === "year") return "/api/payroll/tax/annual?" + new URLSearchParams({ year: f.year, ...extra });
    const q = { year: f.year, ...extra };
    if (f.scope === "quarter") q.quarter = f.quarter; else q.month = f.month;
    return "/api/payroll/tax/periodic?" + new URLSearchParams(q);
  };
  const exp = async (extra) => { try { await downloadCsv(pathFor({ format: "csv", ...extra })); } catch (e) { toast(e.message, true); } };
  const load = async () => {
    let d;
    try { d = await api("GET", pathFor({})); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    if (f.scope === "year") {
      fill(out, h("div", { class: "note" }, d.note),
        d.people.length ? tbl(["Mã", "Họ tên", "Mã số thuế", "Số tháng", ["Thu nhập chịu thuế", "num"], ["Không tính thuế", "num"], ["Bảo hiểm đã trừ", "num"], ["Giảm trừ bản thân", "num"],
          ["Giảm trừ phụ thuộc", "num"], ["Thu nhập tính thuế", "num"], ["Thuế đã khấu trừ", "num"], ["Thuế tính lại (tham khảo)", "num"], ["Chênh lệch", "num"]],
          d.people.map((p) => ({ cells: [p.emp_code, p.emp_name, p.tax_code, [String(p.month_count), "num"], prNum(p.taxable_income), prNum(p.exempt_income), prNum(p.insurance),
            prNum(p.personal_ded), prNum(p.dependent_ded), prNum(p.tax_base), prNum(p.tax_withheld), prNum(p.tax_recalc), [p.difference ? money(p.difference) : "", "num"]] })))
          : h("div", { class: "empty" }, "Chưa có bảng lương đã ghi sổ có ngày chi trả trong năm này."),
        h("div", { class: "hint" }, "Tổng thuế đã khấu trừ trong năm: " + money(d.tax_withheld) + " đ."));
      return;
    }
    fill(out, h("h2", null, d.label), h("div", { class: "note" }, d.note),
      tbl(["Nhóm", ["Số người", "num"], ["Thu nhập chịu thuế", "num"], ["Không tính thuế", "num"], ["Bảo hiểm khấu trừ", "num"], ["Giảm trừ gia cảnh", "num"], ["Giảm trừ khác", "num"],
        ["Thu nhập tính thuế", "num"], ["Thuế đã khấu trừ", "num"]],
        [...d.groups.map((g) => ({ cells: [g.label, [String(g.people), "num"], prNum(g.taxable_income), prNum(g.exempt_income), prNum(g.insurance), prNum(g.family_deduction),
          prNum(g.other_deduction), prNum(g.tax_base), prNum(g.tax)] })),
          { cls: "total", cells: ["Tổng cộng", [String(d.people), "num"], prNum(d.taxable_income), prNum(d.exempt_income), "", "", "", "", prNum(d.tax)] }]),
      d.by_month.length > 1 ? tbl(["Tháng chi trả", ["Số người", "num"], ["Thu nhập chịu thuế", "num"], ["Thuế đã khấu trừ", "num"]],
        d.by_month.map((x) => ({ cells: [prMonthText(x.month), [String(x.people), "num"], prNum(x.taxable_income), prNum(x.tax)] }))) : null,
      h("h2", null, "Bảng kê chi tiết"),
      d.rows.length ? tbl(["Kỳ khai", "Mã", "Họ tên", "Mã số thuế", "Phương pháp", ["Thu nhập chịu thuế", "num"], ["Bảo hiểm", "num"], ["Giảm trừ gia cảnh", "num"], ["Thu nhập tính thuế", "num"], ["Thuế", "num"]],
        d.rows.slice(0, 500).map((r) => ({ cells: [prMonthText(r.tax_month), r.emp_code, r.emp_name, r.tax_code, r.method_label, prNum(r.taxable_income), prNum(r.insurance),
          prNum(r.personal_ded + r.dependent_ded), prNum(r.tax_base), prNum(r.tax)] })))
        : h("div", { class: "empty" }, "Chưa có bảng lương đã ghi sổ có ngày chi trả trong kỳ này."),
      d.rows.length > 500 ? h("div", { class: "hint" }, "Chỉ hiển thị 500 dòng đầu; tệp CSV có đầy đủ.") : null);
  };
  const paintFilters = () => {
    const scope = prSelect([["month", "Theo tháng"], ["quarter", "Theo quý"], ["year", "Theo năm (quyết toán)"]], f.scope, (e) => { f.scope = e.target.value; paintFilters(); load(); });
    const year = h("input", { type: "number", min: "2000", max: "2100", value: String(f.year), onchange: (e) => { f.year = Number(e.target.value) || f.year; load(); } });
    const month = prSelect(Array.from({ length: 12 }, (_, i) => [i + 1, "Tháng " + (i + 1)]), f.month, (e) => { f.month = Number(e.target.value); load(); });
    const quarter = prSelect([[1, "Quý 1"], [2, "Quý 2"], [3, "Quý 3"], [4, "Quý 4"]], f.quarter, (e) => { f.quarter = Number(e.target.value); load(); });
    fill(filters, field("Kỳ", scope), field("Năm", year), f.scope === "month" ? field("Tháng", month) : null, f.scope === "quarter" ? field("Quý", quarter) : null);
  };
  const filters = h("div", { class: "filters" });
  const exportBtns = h("div", { class: "actions" },
    h("button", { class: "btn", onclick: () => exp({}) }, "Xuất CSV bảng kê"),
    h("button", { class: "btn", onclick: () => exp({ kind: "summary" }) }, "Xuất CSV tổng hợp theo nhóm"));
  paintFilters();
  setPage("Thuế TNCN khấu trừ", exportBtns, prNote(),
    h("div", { class: "note" }, "Tổng hợp từ các bảng lương đã ghi sổ, nhóm theo tháng chi trả thu nhập. Kỳ tháng, quý: dữ liệu hỗ trợ tờ khai 05/KK-TNCN. Kỳ năm: dữ liệu hỗ trợ tờ khai quyết toán 05/QTT-TNCN. Bảng xuất theo kỳ năm có cột thuế tính lại chỉ để tham khảo; nút CSV tổng hợp chỉ áp dụng cho kỳ tháng, quý."),
    h("section", { class: "panel" }, filters), h("section", { class: "panel panel-pad" }, out));
  await load();
}

// ---------------------------------------------------------------- tham số lương
async function payrollParamsPage(m, live) {
  let d;
  try { d = await api("GET", "/api/payroll/params"); } catch (e) { setPage("Tham số lương và bảo hiểm", null, h("div", { class: "err" }, e.message)); return; }
  if (!live()) return;
  const owner = can("owner");
  const f = { current: true };
  const out = h("div");
  let rows = d.rows;
  const reload = async () => { try { d = await api("GET", "/api/payroll/params"); rows = d.rows; } catch (e) { toast(e.message, true); return; } paint(); };
  const today = todayISO();
  const paint = () => {
    const shown = rows.filter((r) => !f.current || r.valid_to === null || r.valid_to >= today);
    const live_ = rows.filter((r) => r.valid_from <= today && (r.valid_to === null || r.valid_to >= today));
    const count = (s) => live_.filter((r) => r.status === s).length;
    const groups = ["tax", "si", "info"].map((g) => {
      const part = shown.filter((r) => r.group === g);
      if (!part.length) return null;
      return h("section", { class: "panel" }, h("h2", { class: "panel-pad" }, PR_GROUP_LABEL[g]),
        tbl(["Tham số", ["Giá trị", "num"], "Từ ngày", "Đến ngày", "Kiểm chứng", "Nguồn và điều khoản", "Ghi chú", ""], part.map((r) => ({
          cls: r.valid_to !== null && r.valid_to < today ? "muted" : "",
          cells: [r.label, [prUnitText(r.unit, r.value), "num"], fd(r.valid_from), r.valid_to ? fd(r.valid_to) : "Chưa kết thúc", prBadge(r.status, r.status_label),
            h("div", null, r.source_doc, r.source_clause ? h("div", { class: "hint" }, r.source_clause) : null, h("div", null, prLink(r.source_url), r.checked_on ? h("span", { class: "hint" }, " Kiểm tra ngày " + fd(r.checked_on)) : null)),
            r.note, owner ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => payrollParamForm(r, rows, reload) }, "Sửa"),
              h("button", { class: "btn small danger", onclick: () => removeParam(r) }, "Xóa"))] : ""] }))));
    });
    fill(out, h("div", { class: count("unverified") + count("partial") ? "err" : "note ok" },
      `Đang hiệu lực hôm nay: ${count("verified")} tham số đã kiểm chứng, ${count("partial")} kiểm chứng một phần, ${count("unverified")} chưa kiểm chứng. Tham số chưa kiểm chứng đầy đủ phải được kế toán trưởng đối chiếu văn bản gốc.`), ...groups);
  };
  const removeParam = async (r) => {
    if (!(await prConfirm(`Xóa phiên bản "${r.label}" từ ${fd(r.valid_from)}? Thao tác được ghi vào nhật ký.`, "Xóa", true))) return;
    try { await api("DELETE", "/api/payroll/params/" + r.id); toast("Đã xóa phiên bản tham số"); reload(); } catch (e) { toast(e.message, true); }
  };
  setPage("Tham số lương và bảo hiểm", owner ? h("button", { class: "btn primary", onclick: () => payrollParamForm(null, rows, reload) }, "Thêm phiên bản tham số") : null,
    h("div", { class: "note" }, d.disclaimer + " Mọi tham số pháp luật nằm ở bảng này, có hiệu lực từ ngày, đến ngày, nguồn và trạng thái kiểm chứng; kiểm chứng lần đầu ngày 23/11/2026 (chỉ đọc trang web, chưa đối chiếu bản PDF toàn văn). Tỷ lệ lưu theo phần vạn: 8 % = 800, 17,5 % = 1750."),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      h("label", { class: "f" }, h("span", null, h("input", { type: "checkbox", checked: true, onchange: (e) => { f.current = e.target.checked; paint(); } }), " Ẩn các phiên bản đã hết hiệu lực")))),
    out);
  paint();
}

function payrollParamForm(r, rows, done) {
  const catalog = new Map();
  for (const x of rows) if (!catalog.has(x.code)) catalog.set(x.code, x);
  const v = r || { code: [...catalog.keys()][0], value: 0, valid_from: todayISO(), valid_to: null, source_doc: "", source_clause: "", source_url: "", status: "unverified", note: "" };
  const fp = {
    code: prSelect([...catalog.values()].map((x) => [x.code, x.label]), v.code, () => hint()),
    value: h("input", { type: "text", inputmode: "numeric", class: "num", value: String(v.value) }),
    from: h("input", { type: "date", value: v.valid_from, disabled: !!r }),
    to: h("input", { type: "date", value: v.valid_to || "" }),
    doc: h("input", { type: "text", maxlength: 300, value: v.source_doc }),
    clause: h("input", { type: "text", maxlength: 300, value: v.source_clause }),
    url: h("input", { type: "text", maxlength: 500, value: v.source_url, placeholder: "https://..." }),
    status: prSelect([["verified", "Đã kiểm chứng"], ["partial", "Kiểm chứng một phần"], ["unverified", "Chưa kiểm chứng"]], v.status),
    note: h("input", { type: "text", maxlength: 600, value: v.note }),
  };
  fp.code.disabled = !!r;
  const unitHint = h("span", { class: "hint" });
  const hint = () => {
    const x = catalog.get(fp.code.value);
    unitHint.textContent = x ? ({ vnd: "Đơn vị: đồng", bps: "Đơn vị: phần vạn (8 % = 800)", times: "Đơn vị: số lần", days: "Đơn vị: ngày" }[x.unit] || "") : "";
  };
  const err = errBox();
  const mod = modal(r ? "Sửa tham số: " + r.label : "Thêm phiên bản tham số", h("form", { onsubmit: async (e) => {
    e.preventDefault(); err.hidden = true;
    const body = { value: pm(fp.value.value), valid_to: fp.to.value || null, source_doc: fp.doc.value, source_clause: fp.clause.value, source_url: fp.url.value.trim(),
      status: fp.status.value, note: fp.note.value };
    try {
      if (r) await api("PUT", "/api/payroll/params/" + r.id, body);
      else await api("POST", "/api/payroll/params", { ...body, code: fp.code.value, valid_from: fp.from.value });
      mod.close(); toast("Đã lưu tham số"); done();
    } catch (ex) { showErr(err, ex); }
  } },
    h("p", null, r ? "Sửa số liệu hoặc nguồn của phiên bản này." : "Phiên bản mới có hiệu lực từ ngày chọn; phiên bản trước đó tự kết thúc vào ngày liền trước."),
    h("div", { class: "form-grid" }, field("Tham số", fp.code, null, "span2"), h("label", { class: "f" }, "Giá trị", fp.value, unitHint), field("Hiệu lực từ ngày", fp.from),
      field("Hiệu lực đến ngày", fp.to, "Để trống nếu chưa biết ngày kết thúc"), field("Trạng thái kiểm chứng", fp.status),
      field("Nguồn: tên văn bản", fp.doc, null, "span2"), field("Điều, khoản", fp.clause, null, "span2"),
      field("Địa chỉ nguồn (URL trang web)", fp.url, "Chỉ ghi liên kết trang HTML, không tải tệp", "span2"), field("Ghi chú", fp.note, null, "span2")),
    err, h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))), { wide: true });
  hint();
}
