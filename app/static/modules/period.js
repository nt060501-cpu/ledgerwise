// Nghiệp vụ cuối kỳ và đầu năm: kết chuyển lợi nhuận đầu năm, đánh giá lại ngoại tệ, phân loại lại kỳ hạn.
(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Cuối kỳ", [
    ["#/period/reclass", "Phân loại lại kỳ hạn", "accountant"],
    ["#/period/fx", "Đánh giá lại ngoại tệ", "accountant"],
    ["#/period/rollover", "Kết chuyển lợi nhuận đầu năm", "accountant"],
  ]]],
  routes: [
    [/^#\/period\/rollover$/, pageRollover],
    [/^#\/period\/fx$/, pageFx],
    [/^#\/period\/reclass$/, pageReclass],
  ],
});

async function pageRollover(m, live) {
  const out = h("div");
  const inY = h("input", { type: "number", min: "2000", max: "2100", value: String(new Date().getFullYear()) });
  const err = errBox();
  const show = async () => {
    err.hidden = true;
    let d;
    try { d = await api("GET", "/api/period/rollover?year=" + encodeURIComponent(inY.value)); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    if (!d.net) { fill(out, h("div", { class: "empty" }, "TK 4212 không có số dư cần kết chuyển đến hết 31/12/" + (d.year - 1) + ". Hãy lập chứng từ kết chuyển lãi lỗ cuối kỳ trước.")); return; }
    fill(out,
      h("p", null, `Số dư TK 4212 đến hết 31/12/${d.year - 1}: `, h("b", null, money(Math.abs(d.net)) + " đ"), d.net < 0 ? " (lãi, dư Có)" : " (lỗ, dư Nợ)"),
      tbl(["Diễn giải", "TK Nợ", "TK Có", ["Số tiền", "num"]], d.lines.map((l) => ({ cells: [l.description, l.debit_account, l.credit_account, [money(l.amount), "num"]] }))),
      err,
      h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: async () => {
        if (!(await confirmBox(`Lập chứng từ kết chuyển đầu năm ${d.year} (ngày ${fd(d.date)})? Làm lại cho cùng năm sẽ thay chứng từ cũ.`, "Lập chứng từ"))) return;
        try { const r = await api("POST", "/api/period/rollover", { year: d.year }); toast(r.replaced ? "Đã thay chứng từ kết chuyển cũ" : "Đã lập chứng từ kết chuyển"); show(); } catch (e) { showErr(err, e); }
      } }, "Lập chứng từ")));
  };
  setPage("Kết chuyển lợi nhuận đầu năm", null,
    h("div", { class: "note" }, "Đầu năm sau, kết chuyển số dư TK 4212 (lợi nhuận sau thuế chưa phân phối năm nay) sang TK 4211 (lũy kế đến cuối năm trước) theo hướng dẫn TK 421 của Thông tư 99/2025/TT-BTC, để chỉ tiêu 420a và 420b của báo cáo tình hình tài chính đúng."),
    h("section", { class: "panel panel-pad stack" }, h("div", { class: "filters" }, field("Năm bắt đầu", inY), h("button", { class: "btn", onclick: show }, "Xem")), out));
  await show();
}

async function pageFx(m, live) {
  const out = h("div");
  const inD = h("input", { type: "date", value: todayISO() });
  const inR = h("input", { type: "text", placeholder: "USD:25432.5, EUR:27800", maxlength: 300 });
  const err = errBox();
  const parseRates = () => {
    const o = {};
    for (const part of inR.value.split(",")) {
      const t = part.trim();
      if (!t) continue;
      const [k, v] = t.split(":");
      if (!v) throw new Error("Tỷ giá nhập theo dạng USD:25432.5, các loại cách nhau bằng dấu phẩy");
      o[k.trim().toUpperCase()] = v.trim();
    }
    return o;
  };
  const balances = async () => {
    let d;
    try { d = await api("GET", "/api/fx/balances?as_of=" + inD.value); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    fill(out, d.rows.length ? tbl(["Tài khoản", "Đối tượng", "Ngoại tệ", ["Số dư ngoại tệ", "num"], ["Số dư quy đổi (đ)", "num"]],
      d.rows.map((r) => ({ cells: [r.account + " " + accName(r.account), partnerCode(r.pid), r.cur, [nf.format(r.fx / 100), "num"], [money(r.book), "num"]] })))
      : h("div", { class: "empty" }, "Chưa có số dư ngoại tệ tại ngày này."));
  };
  const preview = async () => {
    err.hidden = true;
    try {
      const d = await api("GET", `/api/fx/preview?as_of=${inD.value}&rates=${encodeURIComponent(Object.entries(parseRates()).map(([k, v]) => k + ":" + v).join(","))}`);
      fill(out,
        tbl(["Tài khoản", "Đối tượng", "Ngoại tệ", ["Số dư ngoại tệ", "num"], ["Sổ sách (đ)", "num"], ["Sau đánh giá lại (đ)", "num"], ["Chênh lệch (đ)", "num"]],
          d.groups.map((g) => ({ cells: [g.account + " " + accName(g.account), partnerCode(g.pid), g.cur, [nf.format(g.fx / 100), "num"],
            [money(g.book), "num"], [money(g.target), "num"], [money(g.diff), "num"]] }))),
        h("p", null, d.net > 0 ? "Lãi chênh lệch tỷ giá thuần (ghi Có TK 515): " : d.net < 0 ? "Lỗ chênh lệch tỷ giá thuần (ghi Nợ TK 635): " : "Không có chênh lệch. ", d.net ? h("b", null, money(Math.abs(d.net)) + " đ") : ""));
    } catch (e) { showErr(err, e); }
  };
  const run = async () => {
    err.hidden = true;
    try {
      if (!(await confirmBox(`Lập chứng từ đánh giá lại ngoại tệ ngày ${fd(inD.value)}? Làm lại cho cùng ngày sẽ thay chứng từ cũ.`, "Lập chứng từ"))) return;
      const r = await api("POST", "/api/fx/revalue", { date: inD.value, rates: parseRates() });
      toast(r.replaced ? "Đã thay chứng từ đánh giá lại cũ" : "Đã lập chứng từ đánh giá lại"); balances();
    } catch (e) { showErr(err, e); }
  };
  setPage("Đánh giá lại số dư ngoại tệ", null,
    h("div", { class: "note" }, "Cuối kỳ, đánh giá lại các khoản mục tiền tệ có gốc ngoại tệ (tiền, phải thu, phải trả, vay...) theo tỷ giá cuối kỳ do bạn nhập (tỷ giá mua bán chuyển khoản trung bình của ngân hàng thương mại nơi doanh nghiệp thường xuyên có giao dịch; riêng tiền gửi không kỳ hạn theo ngân hàng nơi mở tài khoản, Điều 6 Thông tư 99/2025/TT-BTC, cần đối chiếu). Chênh lệch thuần ghi vào TK 515 (lãi) hoặc 635 (lỗ). Chênh lệch khi thanh toán thực tế được ghi nhận ở lần đánh giá lại tiếp theo."),
    h("section", { class: "panel panel-pad stack" },
      h("div", { class: "filters" }, field("Ngày đánh giá lại", inD), field("Tỷ giá cuối kỳ (đ trên 1 đơn vị ngoại tệ)", inR, "Dạng USD:25432.5, các loại cách nhau bằng dấu phẩy", "grow")),
      h("div", { class: "btn-row" }, h("button", { class: "btn", onclick: balances }, "Xem số dư ngoại tệ"), h("button", { class: "btn", onclick: preview }, "Xem trước"),
        h("button", { class: "btn primary", onclick: run }, "Lập chứng từ")), err, out));
  await balances();
}

async function pageReclass(m, live) {
  await loadLookups();
  const out = h("div");
  const inD = h("input", { type: "date", value: todayISO() });
  const err = errBox();
  const amounts = new Map();
  const label = (acct, cls) => { const o = classOpts(acct).find((x) => x[0] === cls); return o ? o[1] : cls || "Mặc định"; };
  const load = async () => {
    err.hidden = true; amounts.clear();
    let d;
    try { d = await api("GET", "/api/period/class-balances?as_of=" + inD.value); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const rows = d.rows.filter((r) => r.class !== "");
    if (!rows.length) { fill(out, h("div", { class: "empty" }, "Không có số dư nào đang ở phân loại khác ngắn hạn (dài hạn, thanh lý...) tại ngày này.")); return; }
    fill(out, tbl(["Tài khoản", "Đối tượng", "Phân loại hiện tại", ["Số dư (đ)", "num"], ["Chuyển sang ngắn hạn (đ)", "num"]],
      rows.map((r, i) => ({ cells: [r.account + " " + accName(r.account), partnerCode(r.partner_id), label(r.account, r.class),
        [money(Math.abs(r.net)) + (r.net < 0 ? " (Có)" : " (Nợ)"), "num"],
        [h("input", { type: "text", inputmode: "numeric", class: "num", "aria-label": "Số tiền chuyển dòng " + (i + 1),
          oninput: (e) => { amounts.set(i, Math.min(pm(e.target.value), Math.abs(r.net))); } }), "num"]] }))),
      h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: async () => {
        const lines = [];
        rows.forEach((r, i) => { const a = amounts.get(i) || 0;
          if (a > 0) lines.push({ account: r.account, side: r.net > 0 ? "asset" : "liability", from_class: r.class, to_class: "", amount: a, partner_id: r.partner_id || undefined }); });
        if (!lines.length) return showErr(err, new Error("Nhập số tiền cần chuyển ở ít nhất một dòng."));
        try { const r = await api("POST", "/api/vouchers", { vtype: "reclass", date: inD.value, description: "Phân loại lại kỳ hạn tại ngày " + fd(inD.value), lines, post: true });
          toast("Đã lập chứng từ " + r.voucher.no); load(); } catch (e) { showErr(err, e); }
      } }, "Lập chứng từ phân loại lại")), err);
  };
  setPage("Phân loại lại kỳ hạn", null,
    h("div", { class: "note" }, "Cuối kỳ, khoản dài hạn đến hạn thu, trả trong vòng 12 tháng phải chuyển sang ngắn hạn (nợ phải thu, vay, ký quỹ...). Chứng từ này chỉ đổi cột phân loại của báo cáo tình hình tài chính, số dư tài khoản không đổi. Riêng chi phí chờ phân bổ dài hạn không tái phân loại sang ngắn hạn (hướng dẫn chỉ tiêu 271)."),
    h("section", { class: "panel panel-pad stack" }, h("div", { class: "filters" }, field("Tại ngày", inD), h("button", { class: "btn", onclick: load }, "Tải số dư")), out));
  await load();
}
