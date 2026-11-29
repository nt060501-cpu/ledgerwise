/* Mô-đun giao diện: Chi nhánh (#/branches). Máy chủ bọc tệp này trong một hàm riêng và khai báo sẵn các hàm tiện ích của app.js
   (h, fill, api, modal, ...), nên không khai báo lại các tên đó ở đây. */
async function pageBranches(m, live) {
  const owner = can("owner");
  const f = { from: todayISO().slice(0, 4) + "-01-01", to: todayISO() };
  const list = h("div");

  const refreshLookups = async () => { try { await loadLookups(); } catch (e) { /* danh sách tra cứu sẽ tải lại ở lần sau */ } };

  const load = async () => {
    let all, sum;
    try {
      [all, sum] = await Promise.all([api("GET", "/api/branches"),
        api("GET", "/api/branches/summary?" + new URLSearchParams({ from: f.from, to: f.to }))]);
    } catch (e) { fill(list, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const rows = sum.rows.map((r) => {
      const unassigned = r.code === "";
      return {
        cells: [unassigned ? "" : r.code, r.name, r.active ? "" : h("span", { class: "badge off" }, "Ngừng dùng"),
          [String(r.total), "num"], [String(r.posted), "num"], [String(r.draft), "num"], r.last_date ? fd(r.last_date) : "",
          [String(r.total_all), "num"],
          !unassigned && owner ? [h("div", { class: "row-actions" },
            h("button", { class: "btn small", onclick: () => branchForm(r, load) }, "Sửa"),
            r.total_all === 0 ? h("button", { class: "btn small danger", onclick: () => removeBranch(r) }, "Xóa") : null)] : "",
        ],
      };
    });
    fill(list, tbl(["Mã", "Tên chi nhánh", "Trạng thái", ["Chứng từ trong kỳ", "num"], ["Đã ghi sổ", "num"], ["Chưa ghi sổ", "num"],
      "Chứng từ gần nhất", ["Tổng mọi kỳ", "num"], ""], rows),
      all.length ? null : h("div", { class: "empty" }, "Chưa có chi nhánh nào."));
  };

  const removeBranch = async (r) => {
    if (!(await confirmBox(`Xóa chi nhánh ${r.code}? Thao tác được ghi vào nhật ký và không thể hoàn tác.`, "Xóa", true))) return;
    try { await api("DELETE", "/api/branches/" + encodeURIComponent(r.code)); toast("Đã xóa chi nhánh " + r.code); await refreshLookups(); load(); }
    catch (e) { toast(e.message, true); }
  };

  const branchForm = (r, done) => {
    const fc = {
      code: h("input", { type: "text", maxlength: 20, value: r ? r.code : "", disabled: !!r }),
      name: h("input", { type: "text", maxlength: 200, value: r ? r.name : "" }),
      active: h("input", { type: "checkbox", checked: r ? !!r.active : true }),
    };
    const err = errBox();
    const mod = modal(r ? "Sửa chi nhánh " + r.code : "Thêm chi nhánh", h("form", { onsubmit: async (e) => {
      e.preventDefault();
      err.hidden = true;
      try {
        if (r) await api("PUT", "/api/branches/" + encodeURIComponent(r.code), { name: fc.name.value, active: fc.active.checked });
        else await api("POST", "/api/branches", { code: fc.code.value.trim(), name: fc.name.value });
        mod.close(); toast("Đã lưu chi nhánh"); await refreshLookups(); done();
      } catch (ex) { showErr(err, ex); }
    } },
      h("div", { class: "form-grid" },
        field("Mã chi nhánh", fc.code, r ? "Không đổi được mã" : "Chữ, số, dấu chấm, gạch dưới, gạch ngang; tối đa 20 ký tự"),
        field("Tên chi nhánh", fc.name),
        r ? h("label", { class: "f" }, h("span", null, fc.active, " Đang sử dụng")) : null),
      err,
      h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
        h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
  };

  setPage("Chi nhánh", owner ? h("button", { class: "btn primary", onclick: () => branchForm(null, load) }, "Thêm chi nhánh") : null,
    h("div", { class: "note" }, "Chỉ người có vai trò Quản trị tạo, sửa, ngừng dùng chi nhánh. Chi nhánh đã có chứng từ không xóa được, chỉ ngừng sử dụng. " +
      "Chi nhánh ngừng sử dụng không chọn được khi lập chứng từ mới nhưng chứng từ cũ vẫn giữ mã."),
    h("section", { class: "panel" },
      h("div", { class: "filters" },
        field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; load(); } })),
        field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; load(); } }))),
      list));
  await load();
}

(window.KETOAN_MODULES = window.KETOAN_MODULES || []).push({
  nav: [["Danh mục", [["#/branches", "Chi nhánh"]]]],
  routes: [[/^#\/branches$/, pageBranches]],
});
