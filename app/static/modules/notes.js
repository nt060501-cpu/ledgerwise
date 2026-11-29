/* Mô-đun giao diện: Bản thuyết minh báo cáo tài chính (Mẫu B09-DN) bản nháp, trang #/fs/b09.
   Máy chủ bọc tệp này trong một hàm riêng và khai báo sẵn các hàm tiện ích của app.js (h, fill, api, field, setPage, downloadCsv, ...),
   nên không khai báo lại các tên đó; mọi tên riêng của mô-đun đều bắt đầu bằng b09. Nội dung động chỉ gắn bằng textContent (h, add). */
(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Báo cáo tài chính", [["#/fs/b09", "Thuyết minh báo cáo tài chính (B09-DN, bản nháp)"]]]],
  routes: [[/^#\/fs\/b09$/, pageB09]],
});

const B09_MISSING = "Cần bổ sung: hệ thống chưa lưu dữ liệu này";

// Số âm đặt trong ngoặc, số 0 là dấu gạch, ô chưa có dữ liệu là dấu ba chấm (giống mẫu của Thông tư).
function b09Num(v) {
  if (v === null || v === undefined) return h("td", { class: "num muted", title: B09_MISSING }, "…");
  if (typeof v === "string") {
    if (!/^-?[0-9]+(\.[0-9]+)?$/.test(v)) return h("td", null, v);
    const neg = v.startsWith("-");
    const [ip, fp] = v.replace("-", "").split(".");
    const t = nf.format(Number(ip)) + (fp ? "," + fp : "");
    return h("td", { class: "num" }, neg ? "(" + t + ")" : t);
  }
  return h("td", { class: "num" }, v < 0 ? "(" + nf.format(-v) + ")" : v === 0 ? "-" : nf.format(v));
}

// Tiêu đề hai tầng: cột có nhóm gộp theo nhóm, cột không nhóm chiếm hai hàng tiêu đề.
function b09Head(cols) {
  const data = cols.slice(1);
  const grouped = data.some((c) => c.group);
  const top = [h("th", { rowspan: grouped ? 2 : 1 }, cols[0].label)];
  let i = 0;
  while (i < data.length) {
    const g = data[i].group;
    let j = i;
    while (j < data.length && data[j].group === g) j++;
    if (g) top.push(h("th", { colspan: j - i, class: "num" }, g));
    else for (let k = i; k < j; k++) top.push(h("th", { class: "num", rowspan: grouped ? 2 : 1 }, data[k].label));
    i = j;
  }
  const rows = [h("tr", null, top)];
  if (grouped) rows.push(h("tr", null, data.filter((c) => c.group).map((c) => h("th", { class: "num" }, c.label))));
  return h("thead", null, rows);
}

function b09Table(s) {
  const ncol = s.columns.length - 1;
  const body = s.rows.map((r) => h("tr", { class: r.bold || r.head ? "parent" : "" },
    h("td", null, h("span", { class: "indent" + Math.min(r.level, 4) }, r.label)),
    r.head ? Array.from({ length: ncol }, () => h("td")) : r.values.map(b09Num)));
  return h("div", { class: "table-wrap" }, h("table", null, b09Head(s.columns), h("tbody", null, body)));
}

function b09Status(s) {
  if (s.kind === "manual") return h("span", { class: "chip warn" }, "Cần bổ sung");
  if (s.rows.some((r) => !r.head && r.values.some((v) => v === null))) return h("span", { class: "chip warn" }, "Một phần cần bổ sung");
  return s.requires.length ? h("span", { class: "chip" }, "Số liệu tự lập, cần thuyết minh thêm") : h("span", { class: "chip ok" }, "Tự lập từ sổ cái");
}

function b09Section(s, anchors) {
  const el = h("section", { class: "panel panel-pad stack", id: "b09-" + s.no });
  anchors.set(s.no, el);
  const kids = [h("h2", null, `${s.no}. ${s.title}`), h("div", null, b09Status(s))];
  if (s.note) kids.push(h("div", { class: "hint" }, s.note));
  if (s.rows.length) kids.push(b09Table(s));
  if (s.requires.length) {
    kids.push(h("div", { class: "note" }, h("b", null, s.kind === "manual" ? "Doanh nghiệp tự khai, bổ sung:" : "Doanh nghiệp tự bổ sung (hệ thống chưa lưu):"),
      h("ul", null, s.requires.map((t) => h("li", null, t)))));
  }
  el.append(...kids);
  return el;
}

function b09Overview(d) {
  const bad = d.checks.filter((c) => !c.ok);
  const ok = d.checks.length - bad.length;
  const dt = (iso) => fd(iso);
  return [
    h("section", { class: "panel panel-pad stack" },
      h("h2", null, "Bản thuyết minh báo cáo tài chính (Mẫu B09-DN) - bản nháp"),
      h("div", null, h("b", null, "Đơn vị báo cáo: "), d.entity.name, d.entity.tax_code ? "; mã số thuế " + d.entity.tax_code : "", d.entity.address ? "; địa chỉ: " + d.entity.address : ""),
      h("div", null, h("b", null, "Kỳ báo cáo: "), `từ ${dt(d.from)} đến ${dt(d.to)}`, d.branch ? ` (chi nhánh ${d.branch})` : " (toàn doanh nghiệp)",
        `; cột Đầu năm lấy tại ${dt(d.open_date)}.`),
      h("div", { class: "hint" }, d.basis)),
    ...d.warnings.map((w) => h("div", { class: "note" }, w)),
    bad.length ? h("div", { class: "err" }, h("b", null, `Có ${bad.length} phép đối chiếu chéo không đạt:`),
      h("ul", null, bad.map((c) => h("li", null, `${c.no}: ${c.message}`)))) : h("div", { class: "note ok" }, `Đạt cả ${ok} phép đối chiếu chéo với B01-DN, B02-DN, B03-DN.`),
    h("details", { class: "note" }, h("summary", null, `Danh sách ${d.checks.length} phép đối chiếu chéo (đạt ${ok}, không đạt ${bad.length})`),
      h("ul", null, d.checks.map((c) => h("li", null, h("b", null, (c.ok ? "Đạt" : "Không đạt") + " - " + c.no + ": "), c.message)))),
    h("details", { class: "note", open: true }, h("summary", null, `Việc doanh nghiệp cần tự khai trước khi ký (${d.todo.length} nội dung: chính sách kế toán, tỷ giá hối đoái, mục tường thuật)`),
      h("ul", null, d.todo.map((t) => h("li", null, t.task.startsWith(t.no) ? "" : h("b", null, t.no + ": "), t.task)))),
  ];
}

async function pageB09(m, live) {
  const f = { from: yearStart(), to: todayISO(), branch: "" };
  const out = h("div", { class: "stack" });
  const jump = h("select", { "aria-label": "Đi tới mục", onchange: (e) => {
    const el = anchors.get(e.target.value);
    if (el) el.scrollIntoView({ block: "start" });
  } }, h("option", { value: "" }, "Đi tới mục..."));
  const anchors = new Map();
  const params = () => { const q = new URLSearchParams({ from: f.from, to: f.to }); if (f.branch) q.set("branch", f.branch); return q; };
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang lập thuyết minh..."));
    let d;
    try { d = await api("GET", "/api/statements/b09?" + params()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    anchors.clear();
    const secs = d.sections.map((s) => b09Section(s, anchors));
    jump.replaceChildren(h("option", { value: "" }, "Đi tới mục..."), ...d.sections.map((s) => h("option", { value: s.no }, `${s.no}. ${s.title}`.slice(0, 90))));
    fill(out, ...b09Overview(d), ...secs);
  };
  const filters = [
    field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
    field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } })),
  ];
  if (S.branches && S.branches.length) {
    filters.push(field("Chi nhánh", h("select", { onchange: (e) => { f.branch = e.target.value; run(); } }, h("option", { value: "" }, "Toàn doanh nghiệp"),
      S.branches.map((b) => h("option", { value: b.code }, `${b.code} - ${b.name}`)))));
  }
  filters.push(field("Mục", jump));
  setPage("Thuyết minh báo cáo tài chính (Mẫu B09-DN, bản nháp)",
    h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/statements/b09?" + params() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    h("div", { class: "note" }, "Bản lập từ sổ cái theo Phụ lục IV Thông tư 99/2025/TT-BTC để doanh nghiệp hoàn thiện: bảng số liệu tự điền khi sổ cái có dữ liệu, ô để trống là nội dung hệ thống chưa lưu, "
      + "mục tường thuật do doanh nghiệp tự khai. Chưa kiểm toán, chưa thay thế bản thuyết minh nộp cơ quan nhà nước."),
    h("section", { class: "panel" }, h("div", { class: "filters" }, filters)),
    out);
  await run();
}
