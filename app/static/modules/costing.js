/* Mô-đun giao diện: tập hợp chi phí và tính giá thành sản phẩm, dịch vụ (Thông tư 99/2025/TT-BTC).
   Bốn trang: Đối tượng tập hợp chi phí, Tính giá thành theo tháng, Bảng tính giá thành, Thẻ giá thành.
   Không dùng innerHTML, không thuộc tính on... dạng chuỗi, không style nội tuyến (CSP chặt).
   Máy chủ bọc tệp này trong một hàm và khai báo sẵn các hàm tiện ích của app.js (h, fill, api, modal, field, tbl, setPage, toast, money, fd, pm,
   can, downloadCsv, ...), nên tệp này không khai báo lại các tên đó. */
(function () {
"use strict";

const GROUPS = ["621", "622", "623", "627"];
const GROUP_LABEL = { 621: "Chi phí nguyên liệu, vật liệu trực tiếp", 622: "Chi phí nhân công trực tiếp", 623: "Chi phí sử dụng máy thi công", 627: "Chi phí sản xuất chung" };
const KIND = { product: "Sản phẩm nhập kho", service: "Dịch vụ", project: "Công trình" };
const BASIS = { cost621: "Theo chi phí nguyên liệu, vật liệu trực tiếp (TK 621)", cost622: "Theo chi phí nhân công trực tiếp (TK 622)",
  output: "Theo sản lượng hoàn thành", manual: "Nhập tay theo từng tài khoản" };

// ---------- tiện ích nhập liệu ----------
const qtyFmt = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 3 });
const pad2 = (n) => String(n).padStart(2, "0");
const thisMonth = () => { const d = new Date(); return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}`; };
const mmyyyy = (m) => (m ? `${m.slice(5)}/${m.slice(0, 4)}` : "");
/** Số nguyên có dấu: dùng pm của app.js cho phần chữ số. */
const pms = (s) => (/^\s*-/.test(String(s || "")) ? -pm(s) : pm(s));
/** Chuẩn hóa số lượng người dùng gõ: dấu phẩy là phần thập phân, dấu chấm ngăn nghìn (1.000 là một nghìn). */
function qtyCanon(s) {
  s = String(s || "").trim().replace(/\s+/g, "");
  if (!s) return "";
  if (s.includes(",")) return s.replace(/\./g, "").replace(",", ".");
  if (/^[1-9][0-9]{0,2}(\.[0-9]{3})+$/.test(s)) return s.replace(/\./g, "");
  return s;
}
const qtyShow = (s) => { const n = parseFloat(s); return Number.isFinite(n) && n !== 0 ? qtyFmt.format(n) : ""; };

/** Hộp xác nhận: trả lời trước rồi mới đóng hộp. (confirmBox của app.js đóng hộp trước nên onClose giải quyết false trước khi bấm Đồng ý được tính.) */
function askConfirm(msg, okLabel = "Đồng ý", danger = false) {
  return new Promise((resolve) => {
    let m, done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    m = modal("Xác nhận", h("div", null, h("p", null, msg), h("div", { class: "btn-row" },
      h("button", { class: "btn", onclick: () => { finish(false); m.close(); } }, "Hủy"),
      h("button", { class: "btn " + (danger ? "danger" : "primary"), onclick: () => { finish(true); m.close(); } }, okLabel))),
    { onClose: () => finish(false) });
  });
}

// ---------- trang 1: đối tượng tập hợp chi phí ----------
async function pageObjects(m, live) {
  if (!live()) return;
  const edit = can("accountant");
  const list = h("div");
  const itemList = async () => (await api("GET", "/api/items")).filter((i) => i.active && String(i.inv_account).startsWith("155"));
  const load = async () => {
    const rows = await api("GET", "/api/costing/objects");
    if (!live()) return;
    fill(list, rows.length ? tbl(["Mã", "Tên đối tượng", "Loại", "Mặt hàng kho (TK 155)", "Trạng thái", ""],
      rows.map((r) => ({ cells: [r.code, r.name, r.kind_label, r.item_code ? `${r.item_code} - ${r.item_name}` : "",
        r.active ? "" : h("span", { class: "badge off" }, "Ngừng dùng"),
        edit ? [h("div", { class: "row-actions" },
          h("button", { class: "btn small", onclick: () => objectForm(r, load) }, "Sửa"),
          h("button", { class: "btn small", onclick: async () => {
            if (!(await askConfirm(`Xóa đối tượng ${r.code}? Chỉ xóa được khi chưa có chứng từ hoặc kết quả giá thành gắn mã này.`, "Xóa", true))) return;
            try { await api("DELETE", "/api/costing/objects/" + r.id); toast("Đã xóa đối tượng"); load(); } catch (e) { toast(e.message, true); }
          } }, "Xóa"))] : ""] })))
      : h("div", { class: "empty" }, "Chưa có đối tượng nào. Bấm Thêm đối tượng để khai báo sản phẩm, dịch vụ hoặc công trình cần tính giá thành."));
  };
  async function objectForm(r, done) {
    const items = await itemList();
    const f = {
      code: h("input", { type: "text", maxlength: 20, value: r ? r.code : "", disabled: !!r, placeholder: "Ví dụ SP01" }),
      name: h("input", { type: "text", maxlength: 200, value: r ? r.name : "" }),
      kind: h("select", { onchange: () => sync() }, Object.entries(KIND).map(([v, l]) => h("option", { value: v }, l))),
      item: h("select", null, h("option", { value: "" }, "(không liên kết)"), items.map((i) => h("option", { value: String(i.id) }, `${i.code} - ${i.name}`))),
      active: h("input", { type: "checkbox", checked: r ? !!r.active : true }),
    };
    f.kind.value = r ? r.kind : "product";
    f.item.value = r && r.item_id ? String(r.item_id) : "";
    const sync = () => { const p = f.kind.value === "product"; f.item.disabled = !p; if (!p) f.item.value = ""; };
    sync();
    const err = errBox();
    const mod = modal(r ? "Sửa đối tượng " + r.code : "Thêm đối tượng tập hợp chi phí", h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      const body = { code: f.code.value.trim(), name: f.name.value, kind: f.kind.value, item_id: f.item.value ? Number(f.item.value) : null, active: f.active.checked };
      try {
        if (r) await api("PUT", "/api/costing/objects/" + r.id, body); else await api("POST", "/api/costing/objects", body);
        mod.close(); toast("Đã lưu đối tượng"); done();
      } catch (ex) { showErr(err, ex); }
    } }, h("div", { class: "form-grid" },
      field("Mã đối tượng", f.code, r ? "Mã không đổi được vì đã dùng trên chứng từ" : "Chữ, số, dấu chấm, gạch dưới, gạch ngang; ghi vào cột Đối tượng khi nhập chứng từ"),
      field("Tên đối tượng", f.name, null, "span2"), field("Loại", f.kind, "Sản phẩm nhập kho: Nợ 155 Có 154. Dịch vụ, công trình: Nợ 632 Có 154"),
      field("Mặt hàng kho (TK 155)", f.item, "Bắt buộc khi ghi sổ giá thành của sản phẩm nhập kho"),
      r ? h("label", { class: "f" }, h("span", null, f.active, " Đang sử dụng")) : null), err,
      h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
        h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
  }
  setPage("Đối tượng tập hợp chi phí", edit ? h("button", { class: "btn primary", onclick: () => objectForm(null, load) }, "Thêm đối tượng") : null,
    h("div", { class: "note" }, "Đối tượng tập hợp chi phí là sản phẩm, nhóm sản phẩm, dịch vụ hoặc công trình cần tính giá thành. Khi nhập chứng từ, ghi mã đối tượng vào cột Đối tượng của dòng chi phí TK 621, 622, 623, 627, 154 để chi phí được tập hợp đúng đối tượng. Chi phí không ghi mã được phân bổ ở bước tính giá thành."),
    h("section", { class: "panel" }, list));
  await load();
}

// ---------- trang 2: tính giá thành theo tháng ----------
async function pageRun(m, live) {
  if (!live()) return;
  const edit = can("accountant");
  const st = { calc: null, posted: null, inputs: null, tab: 0, seq: 0, err: "" };
  const f = { month: m[1] || thisMonth() };
  const els = { basis: {}, wip: {}, out: {}, manual: {} };
  const status = h("div"), alerts = h("div"), actions = h("div", { class: "btn-row" });
  const panels = [h("div"), h("div"), h("div"), h("div")];
  const TABS = ["1. Tập hợp chi phí", "2. Phân bổ chi phí chung", "3. Dở dang và giá thành", "4. Bút toán và ghi sổ"];
  const tabs = h("div", { class: "tabs", role: "tablist" }, TABS.map((t, i) => h("button", { role: "tab", type: "button", onclick: () => showTab(i) }, t)));
  const N = (v) => [v ? money(v) : "", "num"];
  const showTab = (i) => {
    st.tab = i;
    [...tabs.children].forEach((b, k) => b.setAttribute("aria-selected", k === i ? "true" : "false"));
    panels.forEach((p, k) => { p.hidden = k !== i; });
  };

  const numInput = (value, signed) => h("input", { type: "text", inputmode: "numeric", class: "num", "data-keep": "1", disabled: !edit,
    value: value ? money(value) : "", onchange: (e) => { const n = signed ? pms(e.target.value) : pm(e.target.value); e.target.value = n ? money(n) : ""; refresh(); } });
  const qtyInput = (value) => h("input", { type: "text", inputmode: "decimal", class: "num", "data-keep": "1", disabled: !edit,
    value: qtyShow(value), onchange: (e) => { const c = qtyCanon(e.target.value); e.target.value = c && Number.isFinite(parseFloat(c)) ? qtyShow(c) || "0" : e.target.value; refresh(); } });
  const initNodes = (d) => {
    for (const k of Object.keys(els)) els[k] = {};
    for (const g of GROUPS) {
      const sel = h("select", { "data-keep": "1", disabled: !edit, onchange: () => refresh() }, Object.entries(BASIS).map(([v, l]) => h("option", { value: v }, l)));
      sel.value = d.inputs.basis[g] || "output";
      els.basis[g] = sel;
    }
    for (const r of d.calc.rows) {
      const cur = d.inputs.objects[r.code] || { wip_close: 0, output: "0" };
      els.wip[r.code] = numInput(cur.wip_close, false);
      els.out[r.code] = qtyInput(cur.output);
    }
    for (const [leaf, row] of Object.entries(d.inputs.manual || {})) for (const [c, v] of Object.entries(row)) els.manual[leaf + "|" + c] = numInput(v, true);
  };
  const manualNode = (leaf, c) => (els.manual[leaf + "|" + c] = els.manual[leaf + "|" + c] || numInput(0, true));
  const collect = () => {
    const o = { basis: {}, objects: {}, manual: {} };
    for (const g of GROUPS) o.basis[g] = els.basis[g].value;
    for (const r of st.calc.rows) o.objects[r.code] = { wip_close: pm(els.wip[r.code].value), output: qtyCanon(els.out[r.code].value) };
    for (const [k, node] of Object.entries(els.manual)) {
      const [leaf, c] = k.split("|");
      const n = pms(node.value);
      if (n) { o.manual[leaf] = o.manual[leaf] || {}; o.manual[leaf][c] = n; }
    }
    return o;
  };

  async function refresh() {
    if (!edit || !st.calc) return;
    const my = ++st.seq;
    try {
      const r = await api("POST", "/api/costing/preview", { month: f.month, inputs: collect() });
      if (my !== st.seq || !live()) return;
      st.calc = r.calc; st.posted = r.posted; st.err = "";
    } catch (e) { if (my !== st.seq || !live()) return; st.err = e.message; }
    render();
  }

  // ----- hiển thị -----
  const renderStatus = () => {
    const p = st.posted;
    fill(status, p ? h("div", { class: p.valid ? "note ok" : "err" },
      p.valid ? `Tháng ${mmyyyy(f.month)} đã ghi sổ giá thành` + (p.posted_at ? ` lúc ${p.posted_at.replace("T", " ")}` : "") + ": " +
        [p.kc ? `chứng từ kết chuyển ${p.kc.no}` : null, p.nk ? `chứng từ nhập kho, giá vốn ${p.nk.no}` : null].filter(Boolean).join("; ") + ". "
        : "Chứng từ giá thành của tháng này không còn nguyên vẹn. ", h("a", { href: "#/v/costing" }, "Xem chứng từ giá thành")) : null,
      st.calc && st.calc.locked ? h("div", { class: "note" }, "Kỳ này đã khóa sổ: chỉ xem, không ghi sổ hoặc hủy được.") : null);
  };
  const renderAlerts = () => {
    const c = st.calc;
    fill(alerts, st.err ? h("div", { class: "err" }, st.err) : null,
      c.issues.length ? h("div", { class: "err" }, h("b", null, "Chưa ghi sổ được: "), h("ul", null, c.issues.map((i) => h("li", null, i)))) : null,
      c.warnings.map((w) => h("div", { class: "note" }, w)));
  };
  const renderStep1 = () => {
    const c = st.calc;
    const rows = c.rows.map((r) => ({ cells: [r.code, r.name, KIND[r.kind], N(r.wip_open), ...GROUPS.map((g) => N(r.direct[g])), N(r.d154)] }));
    const sum = (f2) => c.rows.reduce((a, r) => a + f2(r), 0);
    rows.push({ cls: "total", cells: ["", "Cộng", "", N(sum((r) => r.wip_open)), ...GROUPS.map((g) => N(sum((r) => r.direct[g]))), N(sum((r) => r.d154))] });
    const pools = c.pools.map((p) => ({ cells: [p.account, GROUP_LABEL[p.group], N(p.amount)] }));
    fill(panels[0],
      h("div", { class: "hint" }, "Chi phí đã gắn mã đối tượng trên chứng từ đã ghi sổ trong tháng (bỏ qua chứng từ nháp). Dở dang đầu kỳ lấy từ số dư TK 154 theo đối tượng đến hết tháng trước. Đơn vị tính: đồng."),
      c.rows.length ? tbl(["Mã", "Tên đối tượng", "Loại", ["Dở dang đầu kỳ", "num"], ["TK 621", "num"], ["TK 622", "num"], ["TK 623", "num"], ["TK 627", "num"], ["TK 154 phát sinh trực tiếp", "num"]], rows)
        : h("div", { class: "empty" }, "Chưa có đối tượng nào. Hãy khai báo ở trang Đối tượng tập hợp chi phí."),
      h("h2", null, "Chi phí chưa gắn đối tượng (cần phân bổ)"),
      pools.length ? tbl(["Tài khoản", "Khoản mục", ["Số tiền", "num"]], pools) : h("div", { class: "empty" }, "Không có chi phí chưa gắn đối tượng trong tháng."));
  };
  const renderStep2 = () => {
    const c = st.calc;
    const blocks = [];
    for (const g of GROUPS) {
      const gp = c.pools.filter((p) => p.group === g);
      if (!gp.length) continue;
      const manual = els.basis[g].value === "manual";
      const total = gp.reduce((a, p) => a + p.amount, 0);
      let grid = null;
      if (manual) {
        const rows = c.rows.map((r) => ({ cells: [`${r.code} - ${r.name}`, ...gp.map((p) => [manualNode(p.account, r.code), "num"])] }));
        rows.push({ cls: "total", cells: ["Tổng đã nhập / cần phân bổ", ...gp.map((p) => {
          const sum = c.rows.reduce((a, r) => a + pms(manualNode(p.account, r.code).value), 0);
          return [`${money(sum)} / ${money(p.amount)}` + (sum === p.amount ? "" : " (chưa khớp)"), "num"];
        })] });
        grid = h("div", null, h("p", { class: "hint" }, "Nhập số tiền phân bổ cho từng đối tượng theo từng tài khoản; tổng phải đúng bằng số cần phân bổ."),
          tbl(["Đối tượng", ...gp.map((p) => [`TK ${p.account}`, "num"])], rows));
      }
      const res = c.rows.map((r) => ({ cells: [`${r.code} - ${r.name}`, ...gp.map((p) => N(p.shares[r.code] || 0)), N(gp.reduce((a, p) => a + (p.shares[r.code] || 0), 0))] }));
      const allocated = gp.map((p) => (Object.keys(p.shares).length ? p.amount : 0));
      res.push({ cls: "total", cells: ["Cộng", ...allocated.map((v) => N(v)), N(allocated.reduce((a, v) => a + v, 0))] });
      blocks.push(h("section", { class: "panel panel-pad" },
        h("h2", null, `TK ${g} - ${GROUP_LABEL[g]}`),
        h("p", { class: "muted" }, `Chi phí chưa gắn đối tượng: ${money(total)} đ`),
        h("div", { class: "form-grid" }, field("Tiêu thức phân bổ", els.basis[g])), grid,
        tbl(["Kết quả phân bổ", ...gp.map((p) => [`TK ${p.account}`, "num"]), ["Cộng", "num"]], res),
        ...gp.filter((p) => p.remainder_to && p.remainder).map((p) => h("div", { class: "hint" }, `TK ${p.account}: phần dư làm tròn ${money(p.remainder)} đ dồn vào đối tượng ${p.remainder_to} (tiêu thức lớn nhất).`))));
    }
    fill(panels[1],
      h("div", { class: "hint" }, "Mỗi phần = làm tròn nửa lên của số cần phân bổ nhân tiêu thức của đối tượng chia tổng tiêu thức; phần dư dồn vào đối tượng có tiêu thức lớn nhất để tổng khớp tuyệt đối. Thứ tự phân bổ: TK 621, 622, 623, 627; tiêu thức theo chi phí dùng số đã xác định đến lúc đó."),
      blocks.length ? blocks : h("div", { class: "empty" }, "Không có chi phí nào cần phân bổ: mọi chi phí đã gắn mã đối tượng."));
  };
  const renderStep3 = () => {
    const c = st.calc;
    const rows = c.rows.map((r) => ({ cls: r.active ? "" : "muted", cells: [r.code, r.name, KIND[r.kind], N(r.wip_open), N(r.incurred), [els.wip[r.code], "num"], N(r.cost),
      [els.out[r.code], "num"], N(r.unit_cost), [r.output_milli && r.rounding_diff ? money(r.rounding_diff) : "", "num"]] }));
    const t = c.totals;
    rows.push({ cls: "total", cells: ["", "Cộng", "", N(t.wip_open), N(t.incurred), N(t.wip_close), N(t.cost), "", "", ""] });
    fill(panels[2],
      h("div", { class: "hint" }, "Giá thành = dở dang đầu kỳ + chi phí phát sinh trong kỳ (gồm phần phân bổ) - dở dang cuối kỳ. Giá thành đơn vị = giá thành / sản lượng hoàn thành, làm tròn nửa lên; phần dư làm tròn = giá thành - giá thành đơn vị x sản lượng. Số lượng nhập kho ghi đúng sản lượng, giá trị ghi đúng giá thành. Số lượng: dấu phẩy là phần thập phân, tối đa 3 chữ số."),
      c.rows.length ? tbl(["Mã", "Tên đối tượng", "Loại", ["Dở dang đầu kỳ", "num"], ["Phát sinh trong kỳ", "num"], ["Dở dang cuối kỳ", "num"], ["Giá thành", "num"],
        ["Sản lượng hoàn thành", "num"], ["Giá thành đơn vị", "num"], ["Phần dư làm tròn", "num"]], rows) : h("div", { class: "empty" }, "Chưa có đối tượng nào."));
  };
  const renderStep4 = () => {
    const c = st.calc;
    const kc = c.lines_kc.map((l) => ({ cells: [l.description, l.debit_account, l.credit_account, l.object, N(l.amount)] }));
    kc.push({ cls: "total", cells: ["Cộng", "", "", "", N(c.lines_kc.reduce((a, l) => a + l.amount, 0))] });
    const nk = c.lines_nk.map((l) => ({ cells: [l.description, l.debit_account, l.credit_account, l.object, [l.quantity ? qtyShow(l.quantity) : "", "num"], N(l.amount)] }));
    nk.push({ cls: "total", cells: ["Cộng", "", "", "", "", N(c.lines_nk.reduce((a, l) => a + l.amount, 0))] });
    fill(panels[3],
      h("div", { class: "hint" }, "Ghi sổ lập hai chứng từ loại Tập hợp chi phí, giá thành (GT) ngày cuối tháng. Ghi sổ lại cho cùng tháng sẽ xóa hai chứng từ cũ và lập mới trong một giao dịch."),
      h("h2", null, "Bước 1: kết chuyển chi phí vào TK 154"),
      c.lines_kc.length ? tbl(["Diễn giải", "TK Nợ", "TK Có", "Đối tượng", ["Số tiền", "num"]], kc) : h("div", { class: "empty" }, "Không có chi phí để kết chuyển."),
      h("h2", null, "Bước 2: nhập kho thành phẩm, giá vốn dịch vụ, công trình"),
      c.lines_nk.length ? tbl(["Diễn giải", "TK Nợ", "TK Có", "Đối tượng", ["Số lượng", "num"], ["Giá thành", "num"]], nk) : h("div", { class: "empty" }, "Không có giá thành hoàn thành trong tháng."));
  };
  const renderActions = () => {
    const c = st.calc;
    if (!edit) { fill(actions); return; }
    fill(actions,
      st.posted ? h("button", { class: "btn danger", disabled: c.locked, onclick: unpost }, "Hủy ghi sổ tháng này") : null,
      h("button", { class: "btn", onclick: save }, "Lưu nháp dữ liệu nhập"),
      h("button", { class: "btn primary", disabled: !c.ok || c.locked, onclick: post }, "Ghi sổ giá thành"));
  };
  function render() {
    if (!st.calc) return;
    const a = document.activeElement;
    renderStatus(); renderAlerts(); renderStep1(); renderStep2(); renderStep3(); renderStep4(); renderActions();
    if (a && a.getAttribute && a.getAttribute("data-keep") && a.isConnected && a !== document.activeElement) a.focus();
  }

  // ----- thao tác -----
  async function load() {
    fill(alerts, h("div", { class: "empty" }, "Đang tải…"));
    let d;
    try { d = await api("GET", "/api/costing/period?month=" + f.month); } catch (e) { fill(alerts, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    st.calc = d.calc; st.posted = d.posted; st.err = "";
    initNodes(d);
    render();
  }
  async function save() {
    try { await api("PUT", "/api/costing/period", { month: f.month, inputs: collect() }); toast("Đã lưu dữ liệu nhập của tháng " + mmyyyy(f.month)); }
    catch (e) { toast(e.message, true); }
  }
  async function post() {
    if (!(await askConfirm(`Ghi sổ giá thành tháng ${mmyyyy(f.month)}? Nếu tháng này đã ghi sổ, hai chứng từ cũ sẽ được thay bằng chứng từ mới.`, "Ghi sổ"))) return;
    try {
      const r = await api("POST", "/api/costing/post", { month: f.month, inputs: collect() });
      toast(`Đã ghi sổ giá thành tháng ${mmyyyy(f.month)}` + (r.replaced ? " (thay chứng từ cũ)" : ""));
      await load();
    } catch (e) { toast(e.message, true); }
  }
  async function unpost() {
    if (!(await askConfirm(`Hủy ghi sổ giá thành tháng ${mmyyyy(f.month)}? Hai chứng từ giá thành sẽ bị xóa; dữ liệu nhập được giữ lại.`, "Hủy ghi sổ", true))) return;
    try { await api("POST", "/api/costing/unpost", { month: f.month }); toast("Đã hủy ghi sổ giá thành"); await load(); }
    catch (e) { toast(e.message, true); }
  }

  setPage("Tính giá thành theo tháng", actions,
    h("div", { class: "note" }, "Làm lần lượt bốn bước: xem chi phí đã tập hợp, chọn tiêu thức phân bổ chi phí chung, nhập dở dang cuối kỳ và sản lượng, rồi ghi sổ. Kết quả xem trước tính lại ngay khi đổi số liệu và chưa ghi gì vào sổ cái. Giả định kế toán xem tài liệu docs/2026.11.23-Mo_Dun_Gia_Thanh.md."),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Tháng tính giá thành", h("input", { type: "month", value: f.month, onchange: (e) => {
        if (!/^[0-9]{4}-(0[1-9]|1[0-2])$/.test(e.target.value)) return;
        f.month = e.target.value; history.replaceState(null, "", "#/costing/run/" + f.month); load();
      } })), status)),
    alerts, tabs, ...panels);
  showTab(0);
  await load();
}

// ---------- trang 3: bảng tính giá thành ----------
const SHEET_HEAD = ["Tháng", "Mã", "Tên đối tượng", "Loại", ["Dở dang đầu kỳ", "num"], ["TK 621", "num"], ["TK 622", "num"], ["TK 623", "num"], ["TK 627", "num"],
  ["TK 154 trực tiếp", "num"], ["Cộng phát sinh", "num"], ["Dở dang cuối kỳ", "num"], ["Giá thành", "num"], ["Sản lượng", "num"], ["Giá thành đơn vị", "num"], ["Phần dư làm tròn", "num"], ""];
async function pageSheet(m, live) {
  if (!live()) return;
  const y = new Date().getFullYear();
  const f = { from: `${y}-01`, to: thisMonth() };
  const out = h("div");
  const qs = () => new URLSearchParams({ from_month: f.from, to_month: f.to });
  const N = (v) => [v ? money(v) : "", "num"];
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tải…"));
    let d;
    try { d = await api("GET", "/api/costing/sheet?" + qs()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const rows = d.rows.map((r) => ({ cells: [mmyyyy(r.month), r.code, r.name, r.kind_label, N(r.wip_open), N(r.c621), N(r.c622), N(r.c623), N(r.c627), N(r.c154), N(r.incurred),
      N(r.wip_close), N(r.cost), [r.output === "0" ? "" : qtyShow(r.output), "num"], N(r.unit_cost), N(r.rounding_diff),
      [h("a", { class: "btn small", href: "#/costing/card/" + r.code }, "Thẻ")]] }));
    const t = d.totals;
    rows.push({ cls: "total", cells: ["", "", "Cộng", "", N(t.wip_open), N(t.c621), N(t.c622), N(t.c623), N(t.c627), N(t.c154), N(t.incurred), N(t.wip_close), N(t.cost), "", "", "", ""] });
    fill(out, d.problems.map((p) => h("div", { class: "err" }, p)),
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Chỉ gồm các tháng đã ghi sổ giá thành" + (d.months.length ? ": " + d.months.map(mmyyyy).join(", ") + "." : ".")),
      d.rows.length ? tbl(SHEET_HEAD, rows) : h("div", { class: "empty" }, "Chưa có tháng nào ghi sổ giá thành trong khoảng này."));
  };
  setPage("Bảng tính giá thành", h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/costing/sheet?" + qs() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Từ tháng", h("input", { type: "month", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
      field("Đến tháng", h("input", { type: "month", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } }))), out));
  await run();
}

// ---------- trang 4: thẻ giá thành ----------
const CARD_ROWS = [["Dở dang đầu kỳ", "wip_open", false], ["TK 621 - Chi phí nguyên liệu, vật liệu trực tiếp", "c621", true], ["TK 622 - Chi phí nhân công trực tiếp", "c622", true],
  ["TK 623 - Chi phí sử dụng máy thi công", "c623", true], ["TK 627 - Chi phí sản xuất chung", "c627", true], ["TK 154 phát sinh trực tiếp", "c154", true],
  ["Cộng chi phí phát sinh trong kỳ", "incurred", true], ["Dở dang cuối kỳ", "wip_close", false], ["Giá thành", "cost", true], ["Sản lượng hoàn thành", "output", false],
  ["Giá thành đơn vị", "unit_cost", false], ["Phần dư làm tròn", "rounding_diff", false]];
async function pageCard(m, live) {
  if (!live()) return;
  const objs = await api("GET", "/api/costing/objects");
  if (!live()) return;
  const y = new Date().getFullYear();
  const f = { code: m[1] || (objs[0] ? objs[0].code : ""), from: `${y}-01`, to: thisMonth() };
  const out = h("div");
  const qs = () => new URLSearchParams({ object: f.code, from_month: f.from, to_month: f.to });
  const run = async () => {
    if (!f.code) { fill(out, h("div", { class: "empty" }, "Chưa có đối tượng nào. Hãy khai báo ở trang Đối tượng tập hợp chi phí.")); return; }
    fill(out, h("div", { class: "empty" }, "Đang tải…"));
    let d;
    try { d = await api("GET", "/api/costing/card?" + qs()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    if (!d.rows.length) { fill(out, d.problems.map((p) => h("div", { class: "err" }, p)), h("div", { class: "empty" }, "Đối tượng này chưa có tháng nào ghi sổ giá thành trong khoảng đã chọn.")); return; }
    const cell = (r, k) => (k === "output" ? [r.output === "0" ? "" : qtyShow(r.output), "num"] : [r[k] ? money(r[k]) : "", "num"]);
    const rows = CARD_ROWS.map(([label, k, summed]) => ({ cls: k === "cost" || k === "incurred" ? "total" : "",
      cells: [label, ...d.rows.map((r) => cell(r, k)), [summed ? (d.totals[k] ? money(d.totals[k]) : "") : "", "num"]] }));
    fill(out, d.problems.map((p) => h("div", { class: "err" }, p)),
      h("p", { class: "muted" }, `${d.object.code} - ${d.object.name} (${d.object.kind_label})`),
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Dở dang được nhập một số tổng, không chia theo khoản mục, nên thẻ trình bày chi phí phát sinh theo khoản mục và giá thành chung của đối tượng."),
      tbl(["Khoản mục", ...d.rows.map((r) => [mmyyyy(r.month), "num"]), ["Cộng", "num"]], rows));
  };
  const sel = h("select", { onchange: (e) => { f.code = e.target.value; history.replaceState(null, "", "#/costing/card/" + f.code); run(); } },
    objs.map((o) => h("option", { value: o.code }, `${o.code} - ${o.name}`)));
  sel.value = f.code;
  setPage("Thẻ giá thành", h("button", { class: "btn", onclick: async () => { if (!f.code) return; try { await downloadCsv("/api/costing/card?" + qs() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    h("section", { class: "panel" }, h("div", { class: "filters" }, field("Đối tượng", sel, null, "grow"),
      field("Từ tháng", h("input", { type: "month", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
      field("Đến tháng", h("input", { type: "month", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } }))), out));
  await run();
}

(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Giá thành", [["#/costing/objects", "Đối tượng tập hợp chi phí"], ["#/costing/run", "Tính giá thành theo tháng"],
    ["#/costing/sheet", "Bảng tính giá thành"], ["#/costing/card", "Thẻ giá thành"]]]],
  routes: [
    [/^#\/costing\/objects$/, pageObjects],
    [/^#\/costing\/run(?:\/([0-9]{4}-[0-9]{2}))?$/, pageRun],
    [/^#\/costing\/sheet$/, pageSheet],
    [/^#\/costing\/card(?:\/([A-Za-z0-9._-]{1,20}))?$/, pageCard],
  ],
});
})();
