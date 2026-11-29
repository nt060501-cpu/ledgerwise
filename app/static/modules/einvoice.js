/* Mô-đun giao diện: Sổ hóa đơn điện tử bán ra (#/einvoice). Máy chủ bọc tệp trong một hàm riêng và khai báo sẵn h, fill, api, modal...
   Trang này CHỈ ghi nhận, đối chiếu và xuất tệp nháp; không phát hành hóa đơn có giá trị pháp lý. */
const KIND = { original: "Gốc", replacement: "Thay thế", adjustment: "Điều chỉnh" };
const STATUS = { draft: ["Nháp", "draft"], issued: ["Đã phát hành", "posted"], cancelled: ["Đã hủy", "off"],
  replaced: ["Bị thay thế", "off"], adjusted: ["Bị điều chỉnh", "draft"] };
const TEMPLATES = ["1 - Giá trị gia tăng", "2 - Bán hàng", "3 - Bán tài sản công", "4 - Bán hàng dự trữ quốc gia",
  "5 - Tem, vé, thẻ, phiếu thu điện tử", "6 - Phiếu xuất kho kiêm vận chuyển nội bộ", "7 - Thương mại điện tử",
  "8 - GTGT tích hợp biên lai", "9 - Bán hàng tích hợp biên lai"];
const REASON = { none: "Chưa có hóa đơn", only_draft: "Chỉ có hóa đơn nháp", no_effective: "Hóa đơn đã hủy hoặc bị thay thế, chưa có hóa đơn hiệu lực" };

function parseMoney(s, signed) {
  const t = String(s || "").trim().replace(/[\s.]/g, "");
  const d = t.replace(/[^0-9]/g, "");
  const n = d ? parseInt(d, 10) : 0;
  return signed && t.startsWith("-") ? -n : n;
}
const symText = (r) => `${r.template_no || ""}${r.symbol || ""}`;

async function pageEinvoice(m, live) {
  const info = await api("GET", "/api/einvoice/info");
  if (!live()) return;
  const accountant = can("accountant");
  const today = todayISO();
  const st = { tab: "book", f: { from: today.slice(0, 4) + "-01-01", to: today, status: "", q: "" }, recon: { from: today.slice(0, 4) + "-01-01", to: today }, year: today.slice(0, 4) };
  const badge = (s) => h("span", { class: "badge " + (STATUS[s] || [s, "draft"])[1] }, (STATUS[s] || [s])[0]);

  // ---- hộp thoại nhỏ dùng chung
  const dialog = (title, fields, okLabel, onOk, danger) => {
    const err = errBox();
    let mod;
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      try { await onOk(); mod.close(); } catch (ex) { showErr(err, ex); }
    } }, h("div", { class: "form-grid" }, fields), err,
      h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
        h("button", { class: "btn " + (danger ? "danger" : "primary"), type: "submit" }, okLabel)));
    mod = modal(title, form);
    return mod;
  };

  // ---- chọn chứng từ bán hàng (datalist, tra cứu từ máy chủ)
  const voucherPicker = (initialNo, disabled, onPick) => {
    let list = [], pickedId = null;
    const dl = h("datalist", { id: "ketoan-einv-vouchers" });
    const input = h("input", { type: "text", list: "ketoan-einv-vouchers", maxlength: 30, value: initialNo || "", disabled: !!disabled,
      placeholder: "Gõ số chứng từ hoặc tên khách rồi chọn" });
    const load = async (q) => {
      try {
        list = await api("GET", "/api/einvoice/vouchers?limit=50" + (q ? "&q=" + encodeURIComponent(q) : ""));
        fill(dl, list.map((x) => h("option", { value: x.no, label: `${fd(x.date)} - ${x.partner_name || ""} - ${money(x.total)}${x.invoice_count ? " - đã có hóa đơn" : ""}` })));
      } catch (e) { /* bỏ qua lỗi tra cứu gợi ý */ }
    };
    input.addEventListener("input", () => load(input.value.trim()));
    input.addEventListener("focus", () => { if (!list.length) load(""); });
    input.addEventListener("change", () => {
      const x = list.find((v) => v.no === input.value.trim());
      pickedId = x ? x.id : null;
      if (!x && input.value.trim()) toast("Không tìm thấy chứng từ bán hàng " + input.value.trim(), true);
      if (onPick) onPick(x || null);
    });
    return { input, dl, id: () => pickedId, setId: (v) => { pickedId = v; } };
  };

  // ---- biểu mẫu lập, sửa hóa đơn nháp hoặc ghi nhận hóa đơn đã phát hành
  const invoiceForm = (opts) => {
    const inv = opts.inv || null;
    const kind = inv ? inv.kind : opts.kind || "original";
    const rel = opts.related || null;
    const signed = kind === "adjustment";
    const init = inv || {
      voucher_id: rel ? rel.voucher_id : null, voucher_no: rel ? rel.voucher_no : "", template_no: "", symbol: "", number: null, invoice_date: today,
      buyer_tax_code: rel ? rel.buyer_tax_code : "", buyer_name: rel ? rel.buyer_name : "", buyer_address: rel ? rel.buyer_address : "",
      total_amount: rel && !signed ? rel.total_amount : 0, tax_amount: rel && !signed ? rel.tax_amount : 0, tax_authority_code: "", note: "",
    };
    const el = {
      tpl: h("select", null, h("option", { value: "" }, "Chọn…"), TEMPLATES.map((t) => h("option", { value: t[0] }, t))),
      sym: h("input", { type: "text", maxlength: 6, value: init.symbol, placeholder: "Ví dụ C26TAA" }),
      num: h("input", { type: "text", inputmode: "numeric", maxlength: 8, value: init.number === null ? "" : String(init.number) }),
      date: h("input", { type: "date", value: init.invoice_date, max: today }),
      mst: h("input", { type: "text", maxlength: 14, value: init.buyer_tax_code, placeholder: "10 hoặc 13 chữ số, hoặc số định danh 12 chữ số" }),
      name: h("input", { type: "text", maxlength: 200, value: init.buyer_name }),
      addr: h("input", { type: "text", maxlength: 300, value: init.buyer_address }),
      total: h("input", { type: "text", inputmode: "numeric", class: "num", value: init.total_amount ? money(init.total_amount) : "" }),
      tax: h("input", { type: "text", inputmode: "numeric", class: "num", value: init.tax_amount ? money(init.tax_amount) : "" }),
      code: h("input", { type: "text", maxlength: 64, value: init.tax_authority_code }),
      note: h("input", { type: "text", maxlength: 500, value: init.note }),
    };
    el.tpl.value = init.template_no || "";
    el.sym.addEventListener("input", () => { el.sym.value = el.sym.value.toUpperCase(); });
    const mstHint = h("span", { class: "hint" });
    el.mst.addEventListener("change", async () => {
      const s = el.mst.value.trim();
      mstHint.textContent = "";
      if (!s) return;
      try {
        const r = await api("GET", "/api/einvoice/check-tax-code?mst=" + encodeURIComponent(s));
        mstHint.textContent = r.ok ? "Mã số thuế hợp lệ" + (r.kind === "person" ? " (số định danh cá nhân)" : "") : r.message;
      } catch (e) { /* bỏ qua */ }
    });
    const existing = h("div", { class: "hint" });
    const vp = voucherPicker(init.voucher_no, kind !== "original", async (x) => {
      existing.textContent = "";
      if (!x) return;
      try {
        const p = await api("GET", "/api/einvoice/prefill/" + x.id);
        el.name.value = p.buyer_name; el.mst.value = p.buyer_tax_code; el.addr.value = p.buyer_address;
        el.total.value = money(p.total_amount); el.tax.value = p.tax_amount ? money(p.tax_amount) : ""; el.date.value = p.invoice_date;
        if (p.existing.length) existing.textContent = `Chứng từ này đã có ${p.existing.length} hóa đơn trong sổ; chỉ lập thêm nếu hóa đơn trước đã hủy.`;
      } catch (e) { toast(e.message, true); }
    });
    vp.setId(init.voucher_id);
    if (opts.voucherId && !inv) {
      api("GET", "/api/einvoice/prefill/" + opts.voucherId).then((p) => {
        vp.input.value = p.voucher_no; vp.setId(p.voucher_id);
        el.name.value = p.buyer_name; el.mst.value = p.buyer_tax_code; el.addr.value = p.buyer_address;
        el.total.value = money(p.total_amount); el.tax.value = p.tax_amount ? money(p.tax_amount) : ""; el.date.value = p.invoice_date;
      }).catch((e) => toast(e.message, true));
    }
    const err = errBox();
    let mod;
    const body = () => ({
      kind, voucher_id: vp.id(), template_no: el.tpl.value, symbol: el.sym.value.trim(), number: el.num.value.trim() || null,
      invoice_date: el.date.value, buyer_tax_code: el.mst.value.trim(), buyer_name: el.name.value, buyer_address: el.addr.value,
      total_amount: parseMoney(el.total.value, signed), tax_amount: parseMoney(el.tax.value, signed),
      tax_authority_code: el.code.value.trim(), note: el.note.value,
    });
    const save = async (issue) => {
      err.hidden = true;
      try {
        const b = body();
        let r;
        if (inv) {
          r = await api("PUT", "/api/einvoice/invoices/" + inv.id, b);
          if (issue) r = await api("POST", `/api/einvoice/invoices/${inv.id}/issue`, {});
        } else {
          if (rel) b.related_id = rel.id;
          b.status = issue ? "issued" : "draft";
          r = await api("POST", "/api/einvoice/invoices", b);
        }
        toast(issue ? "Đã ghi nhận hóa đơn đã phát hành" : "Đã lưu hóa đơn nháp");
        if (r.warnings && r.warnings.length) toast(r.warnings.join(" "), true);
        mod.close();
        opts.done();
      } catch (ex) { showErr(err, ex); }
    };
    const title = (inv ? "Sửa hóa đơn nháp" : kind === "replacement" ? "Hóa đơn thay thế" : kind === "adjustment" ? "Hóa đơn điều chỉnh" : "Hóa đơn bán ra");
    mod = modal(title, h("div", null,
      h("div", { class: "note" }, "Ghi nhận hóa đơn đã lập ở hệ thống của nhà cung cấp, hoặc lập bản nháp để xuất tệp nhập vào hệ thống đó. " +
        "Phần mềm không phát hành hóa đơn, không gọi cơ quan thuế. Số hóa đơn, ký hiệu, mã của cơ quan thuế do nhà cung cấp cấp."),
      rel ? h("p", null, `Hóa đơn gốc: ${symText(rel)} số ${rel.number === null ? "(chưa có)" : rel.number}, ngày ${fd(rel.invoice_date)}, người mua ${rel.buyer_name}.`) : null,
      vp.dl,
      h("div", { class: "form-grid" },
        field("Chứng từ bán hàng", vp.input, kind === "original" ? "Gõ để tìm; chọn chứng từ sẽ điền sẵn người mua, tổng tiền, thuế" : "Cùng chứng từ với hóa đơn gốc", "span2"),
        existing,
        field("Ký hiệu mẫu số", el.tpl), field("Ký hiệu hóa đơn", el.sym, "6 ký tự: C hoặc K, 2 số năm, 1 chữ cái loại, 2 ký tự tự chọn"),
        field("Số hóa đơn", el.num, "Tối đa 8 chữ số; bỏ trống nếu chưa có (bản nháp)"), field("Ngày lập", el.date, "Không sau ngày hiện tại"),
        field("Mã số thuế người mua", el.mst, null), mstHint,
        field("Tên người mua", el.name, null, "span2"), field("Địa chỉ người mua", el.addr, null, "span2"),
        field(signed ? "Tổng tiền điều chỉnh (có thể âm)" : "Tổng tiền thanh toán (đã gồm thuế)", el.total),
        field(signed ? "Tiền thuế điều chỉnh (có thể âm)" : "Tiền thuế GTGT", el.tax),
        field("Mã của cơ quan thuế", el.code, "Chỉ với ký hiệu C (hóa đơn có mã); bỏ trống nếu chưa có"), field("Ghi chú", el.note, null, "span2")),
      err,
      h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
        h("button", { class: "btn", type: "button", onclick: () => save(false) }, "Lưu nháp"),
        h("button", { class: "btn primary", type: "button", onclick: () => save(true) }, "Ghi nhận đã phát hành"))), { wide: true });
  };

  // ---- chi tiết một hóa đơn và các thao tác
  const openDetail = async (id, reload) => {
    let d;
    try { d = await api("GET", "/api/einvoice/invoices/" + id); } catch (e) { toast(e.message, true); return; }
    const err = errBox();
    let mod;
    const done = () => { mod.close(); reload(); };
    const act = (label, fn, cls) => h("button", { class: "btn " + (cls || ""), onclick: async () => { err.hidden = true; try { await fn(); } catch (e) { showErr(err, e); } } }, label);
    const kv = (k, v) => (v === "" || v === null || v === undefined ? null : h("div", null, h("b", null, k + ": "), v));
    const refText = (x) => `${KIND[x.kind]} ${symText(x)} số ${x.number === null ? "(chưa có)" : x.number} - ${(STATUS[x.status] || [x.status])[0]}`;
    const btns = [];
    if (accountant) {
      if (d.status === "draft") {
        btns.push(act("Sửa nháp", () => { mod.close(); invoiceForm({ inv: d, done: reload }); }),
          act("Ghi nhận đã phát hành", () => issueDialog(d, done)),
          act("Xóa nháp", async () => {
            if (!(await confirmBox("Xóa hóa đơn nháp này? Thao tác được ghi vào nhật ký.", "Xóa", true))) return;
            await api("DELETE", "/api/einvoice/invoices/" + d.id); toast("Đã xóa hóa đơn nháp"); done();
          }, "danger"));
      }
      if (d.status === "issued") {
        btns.push(act("Lập hóa đơn thay thế", () => { mod.close(); invoiceForm({ kind: "replacement", related: d, done: reload }); }),
          act("Lập hóa đơn điều chỉnh", () => { mod.close(); invoiceForm({ kind: "adjustment", related: d, done: reload }); }),
          act("Hủy hóa đơn", () => cancelDialog(d, done), "danger"));
      } else if (d.status === "adjusted") {
        btns.push(act("Lập hóa đơn điều chỉnh", () => { mod.close(); invoiceForm({ kind: "adjustment", related: d, done: reload }); }));
      }
      if (d.status !== "draft") btns.push(act("Sửa ghi chú, mã cơ quan thuế", () => metaDialog(d, done)));
      if (d.status !== "draft" && d.voucher_id === null && d.kind === "original") btns.push(act("Gắn chứng từ bán hàng", () => linkDialog(d, done)));
    }
    btns.push(act("Xuất JSON nháp", () => downloadCsv("/api/einvoice/export?id=" + d.id)));
    mod = modal(`Hóa đơn ${symText(d) || "(chưa có ký hiệu)"} ${d.number === null ? "" : "số " + d.number}`, h("div", { class: "stack" },
      h("div", null, badge(d.status), " ", h("span", { class: "chip" }, KIND[d.kind])),
      d.warnings.length ? h("div", { class: "note" }, d.warnings.join(" ")) : null,
      h("div", { class: "form-grid" },
        kv("Ngày lập", fd(d.invoice_date)), kv("Chứng từ bán hàng", d.voucher_id === null && d.voucher_no ? d.voucher_no + " (chứng từ đã bị xóa hoặc chưa gắn)" : d.voucher_no || "Chưa gắn chứng từ"),
        kv("Người mua", d.buyer_name), kv("Mã số thuế", d.buyer_tax_code), kv("Địa chỉ", d.buyer_address),
        kv("Tổng tiền", money(d.total_amount) + " đ"), kv("Tiền thuế", money(d.tax_amount) + " đ"),
        kv("Mã của cơ quan thuế", d.tax_authority_code), kv("Ghi chú", d.note),
        d.related ? kv("Hóa đơn gốc", refText(d.related)) : null,
        d.children.length ? kv("Hóa đơn thay thế, điều chỉnh", d.children.map(refText).join("; ")) : null),
      err, h("div", { class: "btn-row" }, btns)), { wide: true });
  };

  const issueDialog = (d, done) => {
    const tpl = h("select", null, h("option", { value: "" }, "Chọn…"), TEMPLATES.map((t) => h("option", { value: t[0] }, t)));
    tpl.value = d.template_no || "";
    const sym = h("input", { type: "text", maxlength: 6, value: d.symbol });
    sym.addEventListener("input", () => { sym.value = sym.value.toUpperCase(); });
    const num = h("input", { type: "text", inputmode: "numeric", maxlength: 8, value: d.number === null ? "" : String(d.number) });
    const date = h("input", { type: "date", value: d.invoice_date, max: today });
    const code = h("input", { type: "text", maxlength: 64, value: d.tax_authority_code });
    dialog("Ghi nhận hóa đơn đã phát hành", [
      h("p", { class: "full" }, "Chỉ ghi nhận sau khi nhà cung cấp dịch vụ hóa đơn điện tử đã phát hành hóa đơn này. Phần mềm không phát hành hộ."),
      field("Ký hiệu mẫu số", tpl), field("Ký hiệu hóa đơn", sym), field("Số hóa đơn", num), field("Ngày lập", date),
      field("Mã của cơ quan thuế (nếu có)", code, null, "span2")], "Ghi nhận", async () => {
      const r = await api("POST", `/api/einvoice/invoices/${d.id}/issue`, { template_no: tpl.value, symbol: sym.value.trim(), number: num.value.trim() || null,
        invoice_date: date.value, tax_authority_code: code.value.trim() });
      toast("Đã ghi nhận hóa đơn đã phát hành");
      if (r.warnings && r.warnings.length) toast(r.warnings.join(" "), true);
      done();
    });
  };
  const cancelDialog = (d, done) => {
    const reason = h("input", { type: "text", maxlength: 300 });
    dialog("Hủy hóa đơn", [h("p", { class: "full" }, "Chỉ ghi nhận việc hủy sau khi đã thực hiện thủ tục hủy ở hệ thống của nhà cung cấp. Số hóa đơn đã hủy vẫn được giữ, không dùng lại."),
      field("Lý do hủy", reason, null, "full")], "Hủy hóa đơn", async () => {
      await api("POST", `/api/einvoice/invoices/${d.id}/cancel`, { reason: reason.value }); toast("Đã ghi nhận hủy hóa đơn"); done();
    }, true);
  };
  const metaDialog = (d, done) => {
    const code = h("input", { type: "text", maxlength: 64, value: d.tax_authority_code });
    const note = h("input", { type: "text", maxlength: 500, value: d.note });
    dialog("Sửa ghi chú, mã của cơ quan thuế", [field("Mã của cơ quan thuế", code, null, "full"), field("Ghi chú", note, null, "full")], "Lưu", async () => {
      await api("PUT", "/api/einvoice/invoices/" + d.id, { tax_authority_code: code.value.trim(), note: note.value }); toast("Đã lưu"); done();
    });
  };
  const linkDialog = (d, done) => {
    const vp = voucherPicker("", false);
    dialog("Gắn chứng từ bán hàng", [vp.dl, field("Chứng từ bán hàng", vp.input, "Gõ để tìm rồi chọn trong danh sách", "full")], "Gắn", async () => {
      if (!vp.id()) throw new Error("Hãy chọn một chứng từ bán hàng trong danh sách gợi ý");
      await api("PUT", "/api/einvoice/invoices/" + d.id, { voucher_id: vp.id() }); toast("Đã gắn chứng từ"); done();
    });
  };

  // ---- thẻ 1: sổ hóa đơn
  const bookTab = (box) => {
    const f = st.f;
    const list = h("div");
    const params = () => {
      const q = new URLSearchParams({ from: f.from, to: f.to });
      if (f.status) q.set("status", f.status);
      if (f.q) q.set("q", f.q);
      return q;
    };
    const load = async () => {
      let rows;
      try { rows = await api("GET", "/api/einvoice/invoices?" + params() + "&limit=300"); } catch (e) { fill(list, h("div", { class: "err" }, e.message)); return; }
      if (!live()) return;
      fill(list, rows.length ? tbl(["Ngày lập", "Mẫu số, ký hiệu", ["Số", "num"], "Loại", "Người mua", "Mã số thuế", ["Tổng tiền (đ)", "num"], ["Thuế (đ)", "num"], "Trạng thái", "Chứng từ"],
        rows.map((r) => ({ cls: "click", onclick: () => openDetail(r.id, load),
          cells: [fd(r.invoice_date), symText(r), [r.number === null ? "" : String(r.number), "num"], KIND[r.kind], r.buyer_name, r.buyer_tax_code,
            [money(r.total_amount), "num"], [money(r.tax_amount), "num"], badge(r.status), r.voucher_no] })))
        : h("div", { class: "empty" }, "Không có hóa đơn trong kỳ đã chọn."));
    };
    const sel = h("select", { onchange: (e) => { f.status = e.target.value; load(); } }, h("option", { value: "" }, "Tất cả"),
      Object.entries(STATUS).map(([k, v]) => h("option", { value: k }, v[0])));
    sel.value = f.status;
    fill(box, h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; load(); } })),
      field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; load(); } })),
      field("Trạng thái", sel),
      field("Tìm kiếm", h("input", { type: "text", maxlength: 100, value: f.q, placeholder: "Số, ký hiệu, người mua, mã số thuế, chứng từ",
        onchange: (e) => { f.q = e.target.value.trim(); load(); } }), null, "grow"),
      h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/einvoice/invoices?" + params() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV sổ"),
      h("button", { class: "btn", onclick: async () => {
        const q = new URLSearchParams({ from: f.from, to: f.to, status: "draft" });
        try { await downloadCsv("/api/einvoice/export?" + q); } catch (e) { toast(e.message, true); }
      } }, "Xuất JSON các hóa đơn nháp")), list));
    box.__reload = load;
    return load();
  };

  // ---- thẻ 2: đối chiếu
  const reconTab = (box) => {
    const f = st.recon;
    const out = h("div");
    const run = async () => {
      fill(out, h("div", { class: "empty" }, "Đang đối chiếu…"));
      let d;
      try { d = await api("GET", "/api/einvoice/reconcile?" + new URLSearchParams({ from: f.from, to: f.to })); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
      if (!live()) return;
      const s = d.summary;
      const tile = (k, v, bad) => h("div", { class: "panel tile" }, h("div", { class: "k" }, k), h("div", { class: "v" + (bad && v ? " neg" : "") }, String(v)));
      const N = (v) => [money(v), "num"];
      fill(out,
        d.truncated ? h("div", { class: "note" }, "Kỳ có quá nhiều chứng từ bán hàng, chỉ đối chiếu phần đầu. Hãy thu hẹp khoảng ngày.") : null,
        h("div", { class: "tiles" }, tile("Chứng từ bán hàng đã kiểm", s.vouchers_checked), tile("Khớp", s.matched),
          tile("Chứng từ thiếu hóa đơn", s.missing_invoice, true), tile("Lệch tổng tiền hoặc thuế", s.mismatch, true), tile("Hóa đơn thiếu chứng từ", s.missing_voucher, true)),
        d.missing_invoice.length ? h("section", { class: "panel panel-pad" }, h("h2", null, "Chứng từ bán hàng thiếu hóa đơn"),
          tbl(["Số chứng từ", "Ngày", "Khách hàng", ["Tổng tiền (đ)", "num"], "Lý do", ""], d.missing_invoice.map((r) => ({
            cells: [r.voucher_no, fd(r.date), r.partner_name, N(r.total), REASON[r.reason] || r.reason,
              accountant ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => invoiceForm({ voucherId: r.voucher_id, done: run }) }, "Lập hóa đơn"))] : ""] })))) : null,
        d.mismatch.length ? h("section", { class: "panel panel-pad" }, h("h2", null, "Lệch tổng tiền hoặc thuế giữa hóa đơn và chứng từ"),
          tbl(["Số chứng từ", "Ngày", "Khách hàng", ["Tổng chứng từ", "num"], ["Tổng hóa đơn", "num"], ["Chênh lệch", "num"], ["Thuế chứng từ", "num"], ["Thuế hóa đơn", "num"], ["Chênh lệch thuế", "num"], ""],
            d.mismatch.map((r) => ({ cells: [r.voucher_no, fd(r.date), r.partner_name, N(r.voucher_total), N(r.invoice_total), N(r.diff_total), N(r.voucher_tax), N(r.invoice_tax), N(r.diff_tax),
              [h("div", { class: "row-actions" }, r.invoices.map((i) => h("button", { class: "btn small", onclick: () => openDetail(i.id, run) }, "Mở " + (i.number === null ? "#" + i.id : i.number))))]] })))) : null,
        d.missing_voucher.length ? h("section", { class: "panel panel-pad" }, h("h2", null, "Hóa đơn thiếu chứng từ"),
          tbl(["Mẫu số, ký hiệu", ["Số", "num"], "Ngày", "Người mua", ["Tổng tiền (đ)", "num"], "Chứng từ đã gắn trước đây", ""], d.missing_voucher.map((r) => ({
            cells: [symText(r), [String(r.number === null ? "" : r.number), "num"], fd(r.date), r.buyer_name, N(r.total_amount), r.voucher_no ? r.voucher_no + " (đã xóa)" : "",
              [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => openDetail(r.id, run) }, "Mở"))]] })))) : null,
        !d.missing_invoice.length && !d.mismatch.length && !d.missing_voucher.length ? h("div", { class: "note ok" }, "Sổ hóa đơn khớp với chứng từ bán hàng trong kỳ đã chọn.") : null);
    };
    fill(box, h("div", { class: "hint" }, "Chỉ tính hóa đơn Đã phát hành và Bị điều chỉnh (hóa đơn điều chỉnh cộng theo dấu). Chứng từ bán hàng thiếu hóa đơn chỉ xét chứng từ đã ghi sổ."),
      h("section", { class: "panel" }, h("div", { class: "filters" },
        field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; } })),
        field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; } })),
        h("button", { class: "btn primary", onclick: run }, "Đối chiếu"))), out);
    return run();
  };

  // ---- thẻ 3: kiểm tra đánh số
  const numberingTab = (box) => {
    const out = h("div");
    const run = async () => {
      let d;
      try { d = await api("GET", "/api/einvoice/numbering?year=" + encodeURIComponent(st.year)); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
      if (!live()) return;
      fill(out, d.groups.length ? tbl(["Mẫu số", "Ký hiệu", ["Số hóa đơn đã ghi", "num"], ["Số đầu", "num"], ["Số cuối", "num"], ["Số bị thiếu", "num"], "Khoảng thiếu"],
        d.groups.map((g) => ({ cls: g.gap_total || !g.starts_at_1 ? "parent" : "", cells: [g.template_no, g.symbol, [String(g.count), "num"], [String(g.first), "num"], [String(g.last), "num"], [String(g.gap_total), "num"],
          (g.gaps.map((x) => (x[0] === x[1] ? String(x[0]) : `${x[0]}-${x[1]}`)).join(", ") || "Liên tục") + (g.starts_at_1 ? "" : "; không bắt đầu từ 1")] })))
        : h("div", { class: "empty" }, "Chưa có hóa đơn nào có số trong năm này."));
    };
    fill(box, h("div", { class: "hint" }, "Số hóa đơn không được trùng trong cùng mẫu số và ký hiệu (phần mềm chặn). Số bị bỏ cách chỉ là cảnh báo vì số do nhà cung cấp cấp; " +
      "ký hiệu bắt đầu giữa năm có thể không bắt đầu từ 1."),
      h("section", { class: "panel" }, h("div", { class: "filters" },
        field("Năm", h("input", { type: "text", maxlength: 4, value: st.year, onchange: (e) => { st.year = e.target.value.trim(); run(); } })))), out);
    return run();
  };

  // ---- khung trang
  const body = h("div", { class: "stack" });
  const tabsBar = h("div", { class: "tabs", role: "tablist" });
  const TABS = [["book", "Sổ hóa đơn", bookTab], ["recon", "Đối chiếu với chứng từ bán hàng", reconTab], ["num", "Kiểm tra đánh số", numberingTab]];
  const show = (t) => {
    st.tab = t;
    fill(tabsBar, TABS.map(([k, label]) => h("button", { role: "tab", "aria-selected": String(k === t), onclick: () => show(k) }, label)));
    const box = h("div", { class: "stack" });
    fill(body, box);
    TABS.find((x) => x[0] === t)[2](box);
  };
  const legal = h("details", { class: "note" }, h("summary", null, "Căn cứ pháp lý và trạng thái kiểm chứng (tra cứu ngày 23/11/2026)"),
    h("ul", null, info.legal_basis.map((x) => h("li", null, x.van_ban + ". ", h("a", { href: x.nguon, target: "_blank", rel: "noopener noreferrer" }, "Nguồn"), ". " + x.trang_thai))),
    h("p", null, "Tài liệu cung cấp dữ kiện, không phải tư vấn pháp lý; BPC cần rà soát trước khi áp dụng."));
  setPage("Sổ hóa đơn điện tử bán ra",
    accountant ? h("button", { class: "btn primary", onclick: () => invoiceForm({ done: () => show(st.tab) }) }, "Lập hóa đơn nháp") : null,
    h("div", { class: "note" }, info.not_issuing), legal, tabsBar, body);
  show("book");
}

(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Hóa đơn điện tử", [["#/einvoice", "Sổ hóa đơn điện tử"]]]],
  routes: [[/^#\/einvoice$/, pageEinvoice]],
});
