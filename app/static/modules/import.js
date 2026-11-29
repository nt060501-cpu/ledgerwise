/* Mô-đun giao diện: Nhập dữ liệu từ CSV (#/import). Máy chủ bọc tệp trong một hàm riêng và khai báo sẵn h, fill, api, modal...
   Tệp CSV được đọc ngay trên trình duyệt bằng bộ đọc riêng (có giới hạn kích thước, số dòng, số cột, độ dài ô), chuẩn hóa thành JSON
   rồi gửi lên máy chủ; máy chủ kiểm tra lại toàn bộ. Không dùng eval, không dựng HTML từ dữ liệu tệp. */
const IMP_KINDS = {
  customers: { label: "Khách hàng", dup: true, fields: ["code", "name", "tax_code", "address", "phone", "active"] },
  suppliers: { label: "Nhà cung cấp", dup: true, fields: ["code", "name", "tax_code", "address", "phone", "active"] },
  items: { label: "Hàng hóa", dup: true, fields: ["code", "name", "unit", "inv_account", "active"] },
  opening: { label: "Số dư đầu kỳ", dup: false, fields: ["account", "debit", "credit", "partner_code", "item_code", "quantity"] },
};
const IMP_FIELD_LABEL = {
  code: "Mã", name: "Tên", tax_code: "Mã số thuế", address: "Địa chỉ", phone: "Điện thoại", active: "Đang dùng", unit: "Đơn vị tính",
  inv_account: "TK kho", account: "Tài khoản", debit: "Dư Nợ", credit: "Dư Có", partner_code: "Mã đối tượng", item_code: "Mã hàng",
  quantity: "Số lượng", date: "Ngày", confirm_existing: "Xác nhận", "": "Chung",
};
// Tên cột chấp nhận (đã bỏ dấu, chữ thường); bản mẫu dùng tên đầu tiên của mỗi nhóm trong mod_import.TEMPLATES
const IMP_ALIASES = {
  customers: {
    code: ["ma", "ma khach hang", "ma doi tuong", "ma kh", "code"], name: ["ten", "ten khach hang", "ten doi tuong", "name"],
    tax_code: ["ma so thue", "mst", "tax code", "taxcode", "tax"], address: ["dia chi", "address"],
    phone: ["dien thoai", "so dien thoai", "sdt", "phone", "tel"], active: ["dang dung", "dang su dung", "hoat dong", "active"],
  },
  suppliers: {
    code: ["ma", "ma nha cung cap", "ma doi tuong", "ma ncc", "code"], name: ["ten", "ten nha cung cap", "ten doi tuong", "name"],
    tax_code: ["ma so thue", "mst", "tax code", "taxcode", "tax"], address: ["dia chi", "address"],
    phone: ["dien thoai", "so dien thoai", "sdt", "phone", "tel"], active: ["dang dung", "dang su dung", "hoat dong", "active"],
  },
  items: {
    code: ["ma hang", "ma", "ma vat tu", "ma hang hoa", "code"], name: ["ten hang", "ten", "ten vat tu", "ten hang hoa", "name"],
    unit: ["don vi tinh", "dvt", "don vi", "unit"], inv_account: ["tk kho", "tai khoan kho", "inv account", "inv_account"],
    active: ["dang dung", "dang su dung", "hoat dong", "active"],
  },
  opening: {
    account: ["tai khoan", "tk", "so hieu tai khoan", "account"], debit: ["du no", "so du no", "no", "debit"],
    credit: ["du co", "so du co", "co", "credit"], partner_code: ["ma doi tuong", "ma khach hang", "ma nha cung cap", "doi tuong", "partner code", "partner"],
    item_code: ["ma hang", "ma hang hoa", "ma vat tu", "item code", "item"], quantity: ["so luong", "sl", "quantity", "qty"],
  },
};
const IMP_REQUIRED = { customers: ["code", "name"], suppliers: ["code", "name"], items: ["code", "name"], opening: ["account"] };

class ImpCsvError extends Error {}

const impNoDiacritics = (s) => String(s).normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/đ/g, "d").replace(/Đ/g, "D");
const impNormHeader = (s) => impNoDiacritics(String(s).replace(/\([^)]*\)/g, " ")).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

/* Bộ đọc CSV theo RFC 4180: BOM, dấu phân tách phẩy, chấm phẩy hoặc tab (tự nhận ở bản ghi đầu), ô trong ngoặc kép có thể chứa dấu phân tách,
   xuống dòng và "" (ngoặc kép kép), kết thúc dòng CRLF, LF hoặc CR. Trả về { delimiter, rows: [{ line, cells }] } (dòng trống bị bỏ qua).
   Ném ImpCsvError khi vượt giới hạn hoặc sai cú pháp. */
function impParseCsv(text, limits) {
  const lim = Object.assign({ maxRows: 2000, maxCols: 30, maxCell: 1000 }, limits || {});
  if (typeof text !== "string") throw new ImpCsvError("Nội dung tệp không hợp lệ");
  if (text.charCodeAt(0) === 0xFEFF) text = text.slice(1);
  const n = text.length;
  let delim = ",";
  {
    const cnt = { ",": 0, ";": 0, "\t": 0 };
    let inQ = false, seen = false;
    for (let i = 0; i < n; i++) {
      const ch = text[i];
      if (ch === '"') { inQ = !inQ; seen = true; }
      else if (!inQ) {
        if (ch === "\n" || ch === "\r") { if (seen) break; }
        else { seen = true; if (ch in cnt) cnt[ch]++; }
      }
    }
    let best = 0;
    for (const k of [",", ";", "\t"]) if (cnt[k] > best) { best = cnt[k]; delim = k; }
  }
  const rows = [];
  let row = [], field = "", inQ = false, quoted = false, line = 1, rowLine = 1, quoteLine = 1;
  const tooLong = () => new ImpCsvError(`Có ô dài quá ${lim.maxCell} ký tự ở dòng ${line}`);
  const pushField = () => {
    if (row.length >= lim.maxCols) throw new ImpCsvError(`Dòng ${rowLine} có quá ${lim.maxCols} cột`);
    row.push(field); field = ""; quoted = false;
  };
  const pushRow = () => {
    pushField();
    if (!(row.length === 1 && row[0] === "")) {
      if (rows.length >= lim.maxRows + 1) throw new ImpCsvError(`Tệp có quá ${lim.maxRows} dòng dữ liệu; hãy tách tệp`);
      rows.push({ line: rowLine, cells: row });
    }
    row = [];
  };
  for (let i = 0; i < n; i++) {
    const ch = text[i];
    if (inQ) {
      if (ch === '"') {
        if (text[i + 1] === '"') { field += '"'; i++; } else inQ = false;
      } else {
        field += ch;
        if (ch === "\n" || (ch === "\r" && text[i + 1] !== "\n")) line++;
      }
      if (field.length > lim.maxCell) throw tooLong();
      continue;
    }
    if (ch === '"') {
      if (field === "" && !quoted) { inQ = true; quoted = true; quoteLine = line; continue; }
      throw new ImpCsvError(`Dấu ngoặc kép đặt sai chỗ ở dòng ${line}: ô có dấu ngoặc kép phải được đặt trong cặp ngoặc kép`);
    }
    if (quoted && ch !== delim && ch !== "\n" && ch !== "\r") throw new ImpCsvError(`Có ký tự thừa sau dấu ngoặc kép đóng ở dòng ${line}`);
    if (ch === delim) { pushField(); continue; }
    if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      pushRow(); line++; rowLine = line;
      continue;
    }
    field += ch;
    if (field.length > lim.maxCell) throw tooLong();
  }
  if (inQ) throw new ImpCsvError(`Dấu ngoặc kép mở ở dòng ${quoteLine} chưa được đóng`);
  if (field !== "" || row.length > 0 || quoted) pushRow();
  return { delimiter: delim, rows };
}

const impNormVnd = (s) => {
  const t = s.replace(/\s/g, "");
  if (/^[0-9]+$/.test(t)) return t;
  if (/^[0-9]{1,3}([.,][0-9]{3})+$/.test(t)) return t.replace(/[.,]/g, "");
  return s;                                  // giữ nguyên để máy chủ báo lỗi rõ ràng
};
const impNormQty = (s) => {
  const t = s.replace(/\s/g, "");
  if (t.includes(",")) return t.replace(/\./g, "").replace(",", ".");
  if (/^[0-9]{1,3}(\.[0-9]{3})+$/.test(t)) return t.replace(/\./g, "");
  return t;
};
const impNormActive = (s) => {
  const t = impNoDiacritics(s).toLowerCase().trim();
  if (t === "") return null;
  if (["1", "co", "true", "x", "yes", "y", "dang dung", "hoat dong"].includes(t)) return 1;
  if (["0", "khong", "false", "no", "n", "ngung", "ngung dung"].includes(t)) return 0;
  return s;
};

/* Ánh xạ cột theo tên (bỏ dấu, không phân biệt hoa thường) và chuyển các dòng thành đối tượng JSON gửi lên máy chủ. */
function impBuildRows(kind, parsed) {
  if (parsed.rows.length < 2) throw new ImpCsvError("Tệp không có dòng dữ liệu nào (cần dòng tiêu đề và ít nhất một dòng dữ liệu)");
  const aliases = IMP_ALIASES[kind];
  const map = {}, unknown = [];
  parsed.rows[0].cells.forEach((cell, idx) => {
    const key = Object.keys(aliases).find((k) => aliases[k].includes(impNormHeader(cell)));
    if (!key) { if (cell.trim() !== "") unknown.push(cell.trim()); return; }
    if (Object.values(map).includes(key)) throw new ImpCsvError(`Cột "${IMP_FIELD_LABEL[key]}" xuất hiện hai lần trong dòng tiêu đề`);
    map[idx] = key;
  });
  const present = new Set(Object.values(map));
  const missing = IMP_REQUIRED[kind].filter((k) => !present.has(k));
  if (missing.length) throw new ImpCsvError("Thiếu cột bắt buộc: " + missing.map((k) => IMP_FIELD_LABEL[k]).join(", ") + ". Hãy dùng bản mẫu.");
  if (kind === "opening" && !present.has("debit") && !present.has("credit")) throw new ImpCsvError("Cần ít nhất một trong hai cột Dư Nợ, Dư Có");
  const rows = parsed.rows.slice(1).map((r) => {
    const o = { line: r.line };
    for (const [idx, key] of Object.entries(map)) {
      let v = (r.cells[idx] === undefined ? "" : r.cells[idx]).trim();
      if (key === "debit" || key === "credit") v = impNormVnd(v);
      else if (key === "quantity") v = impNormQty(v);
      else if (key === "active") { v = impNormActive(v); if (v === null) continue; }
      o[key] = v;
    }
    return o;
  });
  return { rows, unknown, columns: Object.values(map) };
}

// Ghi CSV có chống chèn công thức: giá trị bắt đầu bằng = + - @ (hoặc tab, CR) được thêm dấu nháy đơn phía trước.
const impCsvCell = (v) => {
  let s = v === null || v === undefined ? "" : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return /[",;\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
};
const impCsvText = (rows) => "﻿" + rows.map((r) => r.map(impCsvCell).join(",")).join("\r\n") + "\r\n";

function impReadText(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result));
    fr.onerror = () => reject(new Error("Không đọc được tệp"));
    fr.readAsText(file, "UTF-8");
  });
}

async function pageImport(m, live) {
  const limits = await api("GET", "/api/import/limits");
  if (!live()) return;
  const st = { kind: "customers", file: null, built: null, preview: null, fingerprint: "" };
  const err = errBox();
  const info = h("div", { class: "hint" });
  const out = h("div");
  const optBox = h("div", { class: "form-grid" });

  const kindSel = h("select", { onchange: () => { st.kind = kindSel.value; st.file = null; fileIn.value = ""; reset(); paintOptions(); } },
    Object.entries(IMP_KINDS).map(([k, v]) => h("option", { value: k }, v.label)));
  const fileIn = h("input", { type: "file", accept: ".csv,.txt,text/csv", onchange: () => analyze() });
  const dupSel = h("select", { onchange: () => reset(true) },
    h("option", { value: "" }, "Chọn cách xử lý mã trùng…"), h("option", { value: "skip" }, "Bỏ qua dòng trùng mã, giữ nguyên dữ liệu hiện có"),
    h("option", { value: "update" }, "Cập nhật dữ liệu hiện có theo tệp (ô trống không xóa dữ liệu)"));
  const dateIn = h("input", { type: "date", value: todayISO().slice(0, 4) + "-01-01", onchange: () => reset(true) });
  const branchSel = h("select", { onchange: () => reset(true) }, h("option", { value: "" }, "(Không gắn chi nhánh)"),
    (S.branches || []).filter((b) => b.active).map((b) => h("option", { value: b.code }, `${b.code} - ${b.name}`)));
  const confirmCb = h("input", { type: "checkbox", onchange: () => reset(true) });
  const previewBtn = h("button", { class: "btn", disabled: true, onclick: () => submit("preview") }, "Xem trước (không ghi gì)");
  const commitBtn = h("button", { class: "btn primary", disabled: true, onclick: () => commit() }, "Ghi vào hệ thống");
  const exportBtn = h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/import/export/" + st.kind); } catch (e) { toast(e.message, true); } } }, "Xuất dữ liệu hiện có");

  const fingerprint = () => [st.kind, st.file ? st.file.name + st.file.size + st.file.lastModified : "", dupSel.value, dateIn.value, branchSel.value, confirmCb.checked].join("|");
  const syncButtons = () => {
    previewBtn.disabled = !st.built;
    commitBtn.disabled = !(st.preview && st.preview.ok && st.preview.mode === "preview" && st.fingerprint === fingerprint());
  };
  function reset(keepFile) {
    st.preview = null; err.hidden = true;
    fill(out);
    if (!keepFile) { st.built = null; fill(info); }
    syncButtons();
  }
  function paintOptions() {
    const k = IMP_KINDS[st.kind];
    exportBtn.hidden = st.kind === "opening";
    fill(optBox,
      k.dup ? field("Khi mã đã có trong hệ thống (bắt buộc chọn)", dupSel, "Không có lựa chọn mặc định để tránh ghi đè hoặc bỏ sót ngoài ý muốn.", "span2") : [
        field("Ngày chứng từ số dư đầu kỳ", dateIn, "Thường là ngày cuối kỳ trước hoặc ngày bắt đầu sử dụng"),
        (S.branches || []).length ? field("Chi nhánh", branchSel) : null,
        h("p", { class: "full hint" }, `Tạo MỘT chứng từ Số dư đầu kỳ, cân Nợ Có, tối đa ${limits.opening_max_rows} dòng. Tài khoản theo dõi công nợ cần mã đối tượng; hàng tồn kho cần mã hàng và số lượng, nhập ở cột Dư Nợ.`)]);
  }

  async function analyze() {
    reset(false);
    const file = fileIn.files && fileIn.files[0];
    if (!file) return;
    st.file = file;
    try {
      if (file.size > limits.max_file_bytes) throw new ImpCsvError(`Tệp lớn quá ${money(limits.max_file_bytes)} byte; hãy tách thành nhiều tệp`);
      const text = await impReadText(file);
      if (text.includes("�")) throw new ImpCsvError("Tệp không phải mã hóa UTF-8 (có ký tự lỗi). Hãy lưu lại dạng CSV UTF-8 rồi chọn lại.");
      const parsed = impParseCsv(text, { maxRows: limits.max_rows });
      const built = impBuildRows(st.kind, parsed);
      const cap = st.kind === "opening" ? limits.opening_max_rows : limits.max_rows;
      if (built.rows.length > cap) throw new ImpCsvError(`Tệp có ${built.rows.length} dòng dữ liệu, vượt giới hạn ${cap} dòng của loại dữ liệu này`);
      if (!live()) return;
      st.built = built;
      const sep = parsed.delimiter === "\t" ? "tab" : parsed.delimiter === ";" ? "chấm phẩy" : "phẩy";
      fill(info, `Đã đọc ${built.rows.length} dòng dữ liệu, dấu phân tách: ${sep}. Cột nhận diện: ${built.columns.map((c) => IMP_FIELD_LABEL[c]).join(", ")}.` +
        (built.unknown.length ? ` Cột bị bỏ qua: ${built.unknown.join(", ")}.` : ""));
    } catch (e) { showErr(err, e); st.built = null; }
    syncButtons();
  }

  function payload(mode) {
    const k = IMP_KINDS[st.kind];
    const b = { mode, rows: st.built.rows, source: st.file ? st.file.name.slice(0, 100) : "" };
    if (k.dup) b.on_duplicate = dupSel.value;
    else {
      b.date = dateIn.value;
      if (branchSel.value) b.branch = branchSel.value;
      b.confirm_existing = confirmCb.checked;
    }
    const size = new TextEncoder().encode(JSON.stringify(b)).length;
    if (size > 1_900_000) throw new Error("Dữ liệu sau chuẩn hóa quá lớn (gần 2 MB); hãy tách tệp thành nhiều phần");
    return b;
  }

  async function submit(mode) {
    err.hidden = true;
    if (IMP_KINDS[st.kind].dup && !dupSel.value) { showErr(err, new Error("Hãy chọn cách xử lý khi mã đã có trong hệ thống.")); return null; }
    previewBtn.disabled = commitBtn.disabled = true;
    try {
      const r = await api("POST", "/api/import/" + st.kind, payload(mode));
      if (!live()) return null;
      st.preview = r; st.fingerprint = fingerprint();
      render(r);
      return r;
    } catch (e) { showErr(err, e); return null; } finally { syncButtons(); }
  }

  async function commit() {
    const p = st.preview;
    if (!p || !p.ok) return;
    const c = p.counts;
    const what = st.kind === "opening" ? `chứng từ Số dư đầu kỳ (${p.lines} dòng, tổng Nợ ${money(p.debit)} đ)`
      : `${c.create} thêm mới, ${c.update} cập nhật, ${c.skip} bỏ qua`;
    if (!(await confirmBox(`Ghi vào hệ thống: ${what}? Việc ghi chạy trong một giao dịch: nếu có lỗi thì không ghi gì. Thao tác được ghi vào nhật ký.`, "Ghi dữ liệu"))) return;
    const r = await submit("commit");
    if (r && r.committed) {
      st.preview = null;
      toast(st.kind === "opening" ? `Đã tạo chứng từ ${r.voucher.no}` : `Đã nhập: ${r.counts.create} thêm, ${r.counts.update} cập nhật, ${r.counts.skip} bỏ qua`);
      try { await loadLookups(); } catch (e) { /* tải lại ở lần sau */ }
    }
    syncButtons();
  }

  function downloadErrors(r) {
    const rows = [["Dòng", "Cột", "Thông báo"], ...r.errors.map((e) => [e.row || "", IMP_FIELD_LABEL[e.field] || e.field, e.message])];
    if (r.error_count > r.errors.length) rows.push(["", "", `Còn ${r.error_count - r.errors.length} lỗi nữa chưa liệt kê`]);
    const blob = new Blob([impCsvText(rows)], { type: "text/csv;charset=utf-8" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `${todayISO().replace(/-/g, ".")}-Loi_Nhap_${st.kind}.csv` });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  function render(r) {
    const c = r.counts;
    const tile = (k, v, bad) => h("div", { class: "panel tile" }, h("div", { class: "k" }, k), h("div", { class: "v" + (bad && v ? " neg" : "") }, String(v)));
    const kids = [];
    if (r.committed) kids.push(h("div", { class: "note ok" }, st.kind === "opening" ? `Đã ghi chứng từ ${r.voucher.no} ngày ${fd(r.voucher.date)}, tổng ${money(r.voucher.total)} đ.`
      : `Đã ghi: ${c.create} thêm mới, ${c.update} cập nhật, ${c.skip} bỏ qua.`));
    else if (r.ok) kids.push(h("div", { class: "note ok" }, "Kiểm tra xong, không có lỗi. Chưa ghi gì vào hệ thống. Bấm Ghi vào hệ thống để thực hiện."));
    else kids.push(h("div", { class: "err" }, `Có ${r.error_count} lỗi. Không dòng nào được ghi; hãy sửa tệp rồi xem trước lại.`));
    kids.push(st.kind === "opening"
      ? h("div", { class: "tiles" }, tile("Số dòng", r.total), tile("Tổng Nợ (đ)", money(r.debit || 0)), tile("Tổng Có (đ)", money(r.credit || 0)), tile("Dòng lỗi", c.error_rows, true))
      : h("div", { class: "tiles" }, tile("Tổng số dòng", r.total), tile("Thêm mới", c.create), tile("Cập nhật", c.update), tile("Bỏ qua", c.skip), tile("Dòng lỗi", c.error_rows, true)));
    if (r.errors.length) {
      kids.push(h("section", { class: "panel panel-pad" }, h("h2", null, "Lỗi theo từng dòng"),
        tbl([["Dòng", "num"], "Cột", "Thông báo"], r.errors.map((e) => ({ cells: [[e.row ? String(e.row) : "", "num"], IMP_FIELD_LABEL[e.field] || e.field, e.message] }))),
        r.error_count > r.errors.length ? h("div", { class: "hint" }, `Mới liệt kê ${r.errors.length} lỗi đầu tiên trong ${r.error_count} lỗi.`) : null,
        h("div", { class: "btn-row" }, h("button", { class: "btn", onclick: () => downloadErrors(r) }, "Tải báo cáo lỗi (CSV)"))));
    }
    if (r.warnings.length) {
      kids.push(h("section", { class: "panel panel-pad" }, h("h2", null, "Cảnh báo (không chặn việc ghi)"),
        tbl([["Dòng", "num"], "Cột", "Nội dung"], r.warnings.map((e) => ({ cells: [[e.row ? String(e.row) : "", "num"], IMP_FIELD_LABEL[e.field] || e.field, e.message] })))));
    }
    if (r.preview.length) {
      const ACT = { create: "Thêm mới", update: "Cập nhật", skip: "Bỏ qua" };
      kids.push(h("section", { class: "panel panel-pad" }, h("h2", null, `Các dòng đầu tiên (tối đa ${r.preview.length})`),
        tbl([["Dòng", "num"], "Việc sẽ làm", "Mã", "Tên"], r.preview.map((p) => ({ cells: [[String(p.row), "num"], ACT[p.action] || p.action, p.code, p.name] })))));
    }
    fill(out, kids);
  }

  setPage("Nhập dữ liệu từ tệp CSV", null,
    h("div", { class: "note" }, "Chọn loại dữ liệu, tải bản mẫu, điền rồi chọn tệp CSV (UTF-8, dấu phẩy hoặc chấm phẩy). Luôn xem trước trước khi ghi: " +
      "bước xem trước không ghi gì; bước ghi chạy trong một giao dịch, còn lỗi thì không ghi gì. " +
      `Tối đa ${money(limits.max_rows)} dòng và ${money(limits.max_file_bytes)} byte mỗi tệp.`),
    h("section", { class: "panel panel-pad stack" },
      h("div", { class: "form-grid" },
        field("Loại dữ liệu", kindSel),
        field("Tệp CSV", fileIn, "Cột nhận theo tên (không phân biệt dấu, hoa thường); dùng bản mẫu cho chắc chắn"),
        h("div", { class: "f" }, h("span", null, "Bản mẫu và dữ liệu hiện có"), h("div", { class: "btn-row" },
          h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/import/template/" + st.kind); } catch (e) { toast(e.message, true); } } }, "Tải bản mẫu"),
          exportBtn))),
      optBox, info, err,
      h("div", { class: "btn-row" }, previewBtn, commitBtn)),
    out);
  paintOptions();
  window.KETOAN_IMPORT = { parseCsv: impParseCsv, buildRows: impBuildRows, csvText: impCsvText };   // dùng cho kiểm thử thủ công trong trình duyệt
}

(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Danh mục", [["#/import", "Nhập dữ liệu từ CSV", "accountant"]]]],
  routes: [[/^#\/import$/, pageImport]],
});
