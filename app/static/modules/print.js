/* Mô-đun giao diện: In chứng từ (#/print/<id>). Máy chủ bọc tệp trong một hàm riêng và khai báo sẵn h, fill, api, setPage, money, fd...
   CSS in không nằm trong mô-đun (máy chủ chỉ phục vụ tệp phẳng, không sửa style.css): trang dùng các lớp có sẵn và thêm các lớp
   ketoan-doc, ketoan-doc-title, ketoan-sign, no-print; quy tắc đề xuất ghi trong docs/2026.11.23-Mo_Dun_Hoa_Don_Nhap_Lieu_In.md. */
const dmy = (iso) => {
  const p = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(iso || "");
  return p ? `Ngày ${parseInt(p[3], 10)} tháng ${parseInt(p[2], 10)} năm ${p[1]}` : "";
};
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

async function pagePrint(m, live) {
  const d = await api("GET", "/api/print/" + m[1]);
  if (!live()) return;
  const v = d.voucher;
  const row = (label, value) => (value ? h("div", { class: "ketoan-doc-line" }, h("b", null, label + ": "), value) : null);
  const partnerText = d.partner ? `${d.partner.name} (${d.partner.code})` + (d.partner.tax_code ? `, MST ${d.partner.tax_code}` : "") : "";
  const inv = d.invoice ? [d.invoice.symbol, d.invoice.no && "số " + d.invoice.no, d.invoice.date && "ngày " + fd(d.invoice.date)].filter(Boolean).join(", ") : "";
  const body = d.entries.map((e, i) => ({
    cells: [[String(i + 1), "c"], e.description || "", [h("span", { class: "code" }, e.account_code), "code"], e.account_name,
      e.partner_name || "", [e.debit ? money(e.debit) : "", "num"], [e.credit ? money(e.credit) : "", "num"]],
  }));
  body.push({ cls: "total", cells: ["", "Cộng", "", "", "", [money(d.total_debit), "num"], [money(d.total_credit), "num"]] });

  const doc = h("section", { class: "panel panel-pad ketoan-doc" },
    h("div", { class: "form-grid ketoan-doc-head" },
      h("div", null, h("b", null, d.tenant.name), h("div", null, d.tenant.tax_code ? "Mã số thuế: " + d.tenant.tax_code : null),
        h("div", null, d.tenant.address ? "Địa chỉ: " + d.tenant.address : null),
        d.branch ? h("div", null, `Chi nhánh: ${d.branch.code}${d.branch.name ? " - " + d.branch.name : ""}`) : null),
      h("div", { class: "ketoan-doc-no" }, h("div", null, "Số: ", h("b", null, v.no)), h("div", null, dmy(v.date)),
        v.status === "draft" ? h("div", { class: "hint" }, "(Chứng từ chưa ghi sổ)") : null)),
    h("h2", { class: "ketoan-doc-title" }, d.title),
    row(d.partner_label, partnerText), row("Diễn giải", v.description), row("Hóa đơn", inv),
    h("div", { class: "table-wrap" }, h("table", { class: "ketoan-doc-table" },
      h("thead", null, h("tr", null, [["STT", "c"], "Diễn giải", "Tài khoản", "Tên tài khoản", "Đối tượng", ["Nợ", "num"], ["Có", "num"]]
        .map((x) => (Array.isArray(x) ? h("th", { class: x[1] }, x[0]) : h("th", null, x))))),
      h("tbody", null, body.map((r) => h("tr", { class: r.cls }, r.cells.map((c) => (Array.isArray(c) ? h("td", { class: c[1] }, c[0]) : h("td", null, c)))))))),
    h("div", { class: "ketoan-doc-line" }, h("b", null, "Tổng số tiền: "), money(d.total) + " đồng"),
    h("div", { class: "ketoan-doc-line" }, h("b", null, "Số tiền viết bằng chữ: "), cap(d.amount_words) + "."),
    h("div", { class: "tiles ketoan-doc-sign" }, d.signatures.map((s) => h("div", { class: "ketoan-sign" },
      h("b", null, s), h("div", { class: "hint" }, "(Ký, họ tên)"), h("br"), h("br"), h("br")))));

  setPage(`${d.title} ${v.no}`,
    [h("button", { class: "btn", onclick: () => history.back() }, "Quay lại"),
      h("button", { class: "btn primary", onclick: () => window.print() }, "In")],
    h("div", { class: "note no-print" }, "Bản in dùng để lưu hồ sơ nội bộ. Bố cục khối ký tên theo thông lệ, không phải mẫu chứng từ bắt buộc; " +
      "cần đối chiếu hướng dẫn chứng từ kế toán hiện hành trước khi dùng làm chứng từ gốc."),
    doc);
  document.title = `${d.title} ${v.no}`;
}

(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [],
  routes: [[/^#\/print\/([0-9]{1,15})$/, pagePrint]],
});
