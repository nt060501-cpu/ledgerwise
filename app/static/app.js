/* Ledgerwise - giao diện web (JavaScript thuần, không phụ thuộc thư viện ngoài).
   An ninh: toàn bộ nội dung động được dựng bằng textContent/createTextNode, không dùng innerHTML;
   phiên nằm trong cookie HttpOnly nên mã JavaScript không đọc được token. */
(() => {
"use strict";

const APP_NAME = "Ledgerwise";
const RANK = { viewer: 1, accountant: 2, owner: 3 };
const ROLE_LABEL = { owner: "Quản trị", accountant: "Kế toán", viewer: "Chỉ xem" };
const KIND_LABEL = { customer: "Khách hàng", supplier: "Nhà cung cấp", employee: "Nhân viên", other: "Đối tượng khác" };
const S = { me: null, accounts: [], accMap: {}, partners: [], items: [] };
let navToken = 0;

// ---------- tiện ích DOM ----------
function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
}
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (["value", "checked", "disabled", "selected", "readOnly", "hidden"].includes(k)) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  return el;
}
// replaceChildren biến null thành chuỗi "null", nên lọc trước khi gắn.
function fill(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
}
function sv(tag, attrs, ...kids) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  add(el, kids);
  return el;
}
const root = document.getElementById("app");
const nf = new Intl.NumberFormat("vi-VN");
const money = (n) => nf.format(n || 0);
const fmt = (n) => (n ? nf.format(n) : "");
const fd = (iso) => (iso ? iso.split("-").reverse().join("/") : "");
const pad = (n) => String(n).padStart(2, "0");
const todayISO = () => { const d = new Date(); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
const yearStart = () => `${new Date().getFullYear()}-01-01`;
const pm = (s) => { const d = String(s || "").replace(/\D/g, ""); return d ? parseInt(d, 10) : 0; };
const can = (role) => S.me && RANK[S.me.user.role] >= RANK[role];

function toast(msg, bad) {
  const t = h("div", { class: "toast" + (bad ? " bad" : ""), role: bad ? "alert" : "status" }, msg);
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), bad ? 6000 : 3000);
}

// ---------- gọi API ----------
async function api(method, path, body, raw) {
  const opts = { method, headers: { "X-Requested-With": "ketoan-web" }, credentials: "same-origin" };
  if (body !== undefined && body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const viaChannel = window.KetoanChannel && window.KetoanChannel.active();
  const res = viaChannel ? await window.KetoanChannel.fetch(method, path, body) : await fetch(path, opts);
  if (raw) return res;
  let data = null;
  try { data = await res.json(); } catch (e) { /* không có thân JSON */ }
  if (res.status === 401 && S.me && path !== "/api/login") {
    S.me = null;
    showAuth("Phiên đăng nhập đã hết hạn, vui lòng đăng nhập lại.");
    throw new Error("Phiên đăng nhập đã hết hạn");
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || `Lỗi ${res.status}`);
    err.code = data && data.error;
    throw err;
  }
  return data;
}

// ---------- thành phần giao diện ----------
function modal(title, content, opts = {}) {
  const prev = document.activeElement;
  let back;
  const close = () => {
    back.remove();
    document.removeEventListener("keydown", onKey);
    if (prev && prev.focus) prev.focus();
    if (opts.onClose) opts.onClose();
  };
  const onKey = (e) => {
    if (e.key === "Escape" && [...document.querySelectorAll(".backdrop")].pop() === back) close();
  };
  const box = h("div", { class: "modal" + (opts.wide ? " wide" : ""), role: "dialog", "aria-modal": "true", "aria-label": title },
    h("div", { class: "modal-head" }, h("h2", null, title),
      h("button", { class: "icon-btn", "aria-label": "Đóng", onclick: close }, "×")),
    h("div", { class: "modal-body" }, content));
  back = h("div", { class: "backdrop" }, box);
  document.addEventListener("keydown", onKey);
  document.body.append(back);
  const first = box.querySelector("input:not([disabled]),select:not([disabled]),textarea");
  if (first) first.focus();
  return { close, box };
}

function confirmBox(msg, okLabel = "Đồng ý", danger = false) {
  return new Promise((resolve) => {
    let m;
    const body = h("div", null, h("p", null, msg),
      h("div", { class: "btn-row" },
        h("button", { class: "btn", onclick: () => { resolve(false); m.close(); } }, "Hủy"),
        h("button", { class: "btn " + (danger ? "danger" : "primary"), onclick: () => { resolve(true); m.close(); } }, okLabel)));
    m = modal("Xác nhận", body, { onClose: () => resolve(false) });
  });
}

function field(label, input, hint, cls) {
  return h("label", { class: "f " + (cls || "") }, label, input, hint ? h("span", { class: "hint" }, hint) : null);
}
function errBox() { return h("div", { class: "err", role: "alert", hidden: true }); }
function showErr(box, e) { box.textContent = e.message || String(e); box.hidden = false; }
function tbl(head, rows, cls) {
  const th = head.map((x) => (Array.isArray(x) ? h("th", { class: x[1] }, x[0]) : h("th", null, x)));
  const trs = rows.map((r) => h("tr", { class: r.cls, onclick: r.onclick },
    r.cells.map((c) => (Array.isArray(c) ? h("td", { class: c[1] }, c[0]) : h("td", null, c)))));
  return h("div", { class: "table-wrap" }, h("table", { class: cls }, h("thead", null, h("tr", null, th)), h("tbody", null, trs)));
}
function setPage(title, actions, ...content) {
  const main = document.getElementById("main");
  main.replaceChildren(
    h("div", { class: "page-head" }, h("h1", null, title), h("div", { class: "actions" }, actions)),
    ...content);
  document.title = `${title} - ${APP_NAME}`;
}

// ---------- dữ liệu tra cứu ----------
async function loadLookups() {
  const [accounts, partners, items, branches] = await Promise.all([api("GET", "/api/accounts"), api("GET", "/api/partners"), api("GET", "/api/items"),
    api("GET", "/api/branches").catch(() => [])]);
  S.branches = Array.isArray(branches) ? branches : [];
  S.accounts = accounts;
  S.accMap = Object.fromEntries(accounts.map((a) => [a.code, a]));
  S.partners = partners;
  S.items = items;
  renderDatalists();
}
function renderDatalists() {
  for (const id of ["dl-acc", "dl-acc-all", "dl-par", "dl-item"]) { const o = document.getElementById(id); if (o) o.remove(); }
  const opt = (v, l) => h("option", { value: v, label: l });
  document.body.append(
    h("datalist", { id: "dl-acc" }, S.accounts.filter((a) => a.postable && a.active).map((a) => opt(a.code, a.name))),
    h("datalist", { id: "dl-acc-all" }, S.accounts.filter((a) => a.active).map((a) => opt(a.code, a.name))),
    h("datalist", { id: "dl-par" }, S.partners.filter((p) => p.active).map((p) => opt(p.code, p.name))),
    h("datalist", { id: "dl-item" }, S.items.filter((p) => p.active).map((p) => opt(p.code, p.name))));
}
const itemCode = (id) => { const p = S.items.find((x) => x.id === id); return p ? p.code : ""; };
const accName = (c) => (S.accMap[c] ? S.accMap[c].name : "");
// Các phân loại báo cáo của một tài khoản (theo tiền tố dài nhất khớp), danh sách [mã, nhãn]; rỗng nếu tài khoản không cần phân loại
function classOpts(acct) {
  let best = null;
  for (const [pre, opts] of (S.me && S.me.class_options) || []) {
    if (String(acct || "").startsWith(pre) && (!best || pre.length > best[0].length)) best = [pre, opts];
  }
  return best ? best[1] : [];
}
// Quy đổi ngoại tệ: số tiền (2 chữ số thập phân) nhân tỷ giá (3 chữ số thập phân), làm tròn nửa lên; trả về số đồng hoặc null
function fxVnd(r) {
  const toUnits = (s, places) => {
    const t = String(s === undefined || s === null ? "" : s).trim().replace(",", ".");
    if (!new RegExp("^[0-9]{1,15}(\\.[0-9]{1," + places + "})?$").test(t)) return null;
    const [i, f = ""] = t.split(".");
    return BigInt(i + f.padEnd(places, "0"));
  };
  const a = toUnits(r.fx_amount, 2), k = toUnits(r.rate, 3);
  if (a === null || k === null || !r.currency) return null;
  return Number((a * k + 50000n) / 100000n);
}
const partnerCode = (id) => { const p = S.partners.find((x) => x.id === id); return p ? p.code : ""; };

// ---------- đăng nhập, đăng ký ----------
function showAuth(msg) {
  document.getElementById("toasts").replaceChildren();
  const tokMatch = /^#\/reset\?token=([A-Za-z0-9_-]{20,80})$/.exec(location.hash || "");
  let mode = tokMatch ? "reset" : "login";
  let canReset = false;
  const card = h("div", { class: "auth-card" });
  const paint = () => {
    const err = errBox();
    if (msg) { showErr(err, new Error(msg)); msg = null; }
    if (mode === "reset" || mode === "forgot") {
      card.replaceChildren(h("h2", null, mode === "reset" ? "Đặt mật khẩu mới" : "Quên mật khẩu"), mode === "reset" ? resetForm(err) : forgotForm(err), err);
      return;
    }
    const tabs = h("div", { class: "tabs", role: "tablist" },
      h("button", { role: "tab", "aria-selected": String(mode === "login"), onclick: () => { mode = "login"; paint(); } }, "Đăng nhập"),
      h("button", { role: "tab", "aria-selected": String(mode === "register"), onclick: () => { mode = "register"; paint(); } }, "Đăng ký doanh nghiệp"));
    card.replaceChildren(tabs, mode === "login" ? loginForm(err) : registerForm(err), err);
  };
  api("GET", "/api/auth/options").then((o) => { canReset = !!(o && o.password_reset); if (mode === "login") paint(); }).catch(() => { /* chưa có thì thôi */ });
  const forgotForm = (err) => {
    const u = h("input", { type: "text", autocomplete: "username", required: true, maxlength: 40 });
    return h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      try { const r = await api("POST", "/api/password-reset/request", { username: u.value.trim() }); toast(r.message); mode = "login"; paint(); } catch (ex) { showErr(err, ex); }
    } }, h("p", null, "Nhập tên đăng nhập. Nếu tài khoản có địa chỉ email đã đăng ký, hệ thống gửi liên kết đặt lại mật khẩu (hiệu lực 30 phút)."),
      field("Tên đăng nhập", u), h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => { mode = "login"; paint(); } }, "Quay lại"),
        h("button", { class: "btn primary", type: "submit" }, "Gửi liên kết")));
  };
  const resetForm = (err) => {
    const p1 = h("input", { type: "password", autocomplete: "new-password", required: true, maxlength: 128 });
    const p2 = h("input", { type: "password", autocomplete: "new-password", required: true, maxlength: 128 });
    const o = h("input", { type: "text", autocomplete: "one-time-code", maxlength: 11, placeholder: "6 chữ số hoặc mã khôi phục" });
    const oWrap = field("Mã xác thực hai lớp", o, "Tài khoản đã bật xác thực hai lớp cần nhập mã hiện tại hoặc một mã khôi phục.");
    oWrap.hidden = true;
    return h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      if (p1.value !== p2.value) return showErr(err, new Error("Hai lần nhập mật khẩu không khớp."));
      try {
        await api("POST", "/api/password-reset/confirm", { token: tokMatch[1], new_password: p1.value, otp: o.value.trim() || undefined });
        history.replaceState(null, "", location.pathname);
        mode = "login"; msg = null; paint(); toast("Đã đặt lại mật khẩu, hãy đăng nhập bằng mật khẩu mới.");
      } catch (ex) {
        if (ex.code === "otp_required") { oWrap.hidden = false; o.focus(); showErr(err, new Error("Tài khoản đã bật xác thực hai lớp. Nhập mã xác thực hoặc mã khôi phục.")); }
        else showErr(err, ex);
      }
    } }, field("Mật khẩu mới", p1, "Tối thiểu 12 ký tự, ít nhất 3 trong 4 nhóm ký tự."), field("Nhập lại mật khẩu mới", p2), oWrap,
      h("div", { class: "btn-row" }, h("button", { class: "btn primary", type: "submit" }, "Đặt mật khẩu")));
  };
  const loginForm = (err) => {
    const u = h("input", { type: "text", autocomplete: "username", required: true, maxlength: 40 });
    const p = h("input", { type: "password", autocomplete: "current-password", required: true, maxlength: 128 });
    const o = h("input", { type: "text", autocomplete: "one-time-code", maxlength: 11, placeholder: "6 chữ số hoặc mã khôi phục" });
    const oWrap = field("Mã xác thực hai lớp", o, "Nhập mã hiện tại của ứng dụng xác thực. Mất điện thoại: dùng một mã khôi phục (dạng ABCDE-FGHIJ, mỗi mã một lần).");
    oWrap.hidden = true;
    return h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault();
      err.hidden = true;
      try {
        S.me = await api("POST", "/api/login", { username: u.value.trim(), password: p.value, otp: o.value.trim() || undefined });
        await afterLogin();
      } catch (ex) {
        if (ex.code === "otp_required") { oWrap.hidden = false; o.focus(); showErr(err, new Error("Tài khoản đã bật xác thực hai lớp. Nhập mã 6 chữ số.")); }
        else showErr(err, ex);
      }
    } },
      field("Tên đăng nhập", u), field("Mật khẩu", p), oWrap,
      h("button", { class: "btn primary", type: "submit" }, "Đăng nhập"),
      canReset ? h("button", { class: "btn small", type: "button", onclick: () => { mode = "forgot"; paint(); } }, "Quên mật khẩu?") : null);
  };
  const registerForm = (err) => {
    const f = {
      company: h("input", { type: "text", required: true, maxlength: 200 }),
      tax: h("input", { type: "text", maxlength: 14, placeholder: "10 hoặc 13 chữ số" }),
      address: h("input", { type: "text", maxlength: 300 }),
      name: h("input", { type: "text", required: true, maxlength: 100, autocomplete: "name" }),
      user: h("input", { type: "text", required: true, maxlength: 40, autocomplete: "username" }),
      pw: h("input", { type: "password", required: true, maxlength: 128, autocomplete: "new-password" }),
    };
    return h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault();
      err.hidden = true;
      try {
        S.me = await api("POST", "/api/register", {
          company: f.company.value, tax_code: f.tax.value, address: f.address.value,
          full_name: f.name.value, username: f.user.value.trim(), password: f.pw.value });
        await afterLogin();
      } catch (ex) { showErr(err, ex); }
    } },
      field("Tên doanh nghiệp", f.company), field("Mã số thuế", f.tax), field("Địa chỉ", f.address),
      field("Họ tên người quản trị", f.name), field("Tên đăng nhập", f.user),
      field("Mật khẩu", f.pw, "Tối thiểu 12 ký tự, gồm ít nhất 3 trong 4 nhóm: chữ thường, chữ hoa, số, ký tự đặc biệt."),
      h("button", { class: "btn primary", type: "submit" }, "Tạo doanh nghiệp"));
  };
  root.replaceChildren(h("div", { class: "auth" },
    h("section", { class: "auth-hero" },
      h("div", { class: "bar" }),
      h("h1", null, "Kế toán doanh nghiệp, rõ ràng và truy vết được"),
      h("p", null, "Sổ cái bút toán kép, công nợ theo đối tượng, khóa sổ theo kỳ và nhật ký thao tác chống sửa."),
      h("ul", null, h("li", null, "Mỗi doanh nghiệp một vùng dữ liệu tách biệt"),
        h("li", null, "Phân quyền theo vai trò, xác thực hai lớp"),
        h("li", null, "Mọi thao tác ghi đều được lưu vết"))),
    card));
  paint();
}

async function afterLogin() {
  if (S.me.user.must_change_pw) { startShell(); forcePasswordChange(); return; }
  await loadLookups();
  startShell();
}

function forcePasswordChange() {
  const old = h("input", { type: "password", autocomplete: "current-password", required: true });
  const nw = h("input", { type: "password", autocomplete: "new-password", required: true });
  const err = errBox();
  const m = modal("Đổi mật khẩu để tiếp tục", h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    try {
      S.me = await api("POST", "/api/me/password", { old_password: old.value, new_password: nw.value });
      m.close();
      await loadLookups();
      route();
    } catch (ex) { showErr(err, ex); }
  } },
    h("p", null, "Tài khoản của bạn được cấp mật khẩu tạm. Hãy đặt mật khẩu mới trước khi sử dụng."),
    field("Mật khẩu tạm hiện tại", old),
    field("Mật khẩu mới", nw, "Tối thiểu 12 ký tự, ít nhất 3 trong 4 nhóm ký tự."), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn primary", type: "submit" }, "Đổi mật khẩu"))),
    { onClose: () => { if (S.me && S.me.user.must_change_pw) logout(); } });
}

async function logout() {
  try { await api("POST", "/api/logout"); } catch (e) { /* đã hết phiên */ }
  if (window.KetoanChannel) { try { await window.KetoanChannel.reset(); } catch (e) { /* bỏ qua */ } }   // xóa khóa kênh lưu trong trình duyệt
  S.me = null;
  showAuth();
}

// ---------- khung ứng dụng ----------
const NAV = [
  ["Tổng quan", [["#/", "Tổng quan"]]],
  ["Nghiệp vụ", [["#/v/cash_receipt", "Phiếu thu"], ["#/v/cash_payment", "Phiếu chi"], ["#/v/bank_receipt", "Giấy báo có"],
    ["#/v/bank_payment", "Giấy báo nợ"], ["#/v/purchase", "Mua hàng"], ["#/v/sale", "Bán hàng"],
    ["#/v/general", "Chứng từ nghiệp vụ khác"], ["#/v/opening", "Số dư đầu kỳ"], ["#/closing", "Kết chuyển cuối kỳ", "accountant"]]],
  ["Danh mục", [["#/accounts", "Hệ thống tài khoản"], ["#/partners", "Khách hàng, nhà cung cấp"], ["#/items", "Hàng hóa, vật tư"]]],
  ["Kho", [["#/inventory", "Tính giá xuất và nhập xuất tồn"]]],
  ["Tài sản cố định", [["#/assets", "Tài sản cố định và khấu hao"]]],
  ["Sổ và báo cáo", [["#/r/journal", "Sổ nhật ký chung"], ["#/r/ledger", "Sổ cái, sổ chi tiết tài khoản"],
    ["#/r/trial", "Bảng cân đối số phát sinh"], ["#/r/partners", "Tổng hợp công nợ"]]],
  ["Báo cáo tài chính", [["#/fs/b01", "Báo cáo tình hình tài chính"], ["#/fs/b02", "Báo cáo kết quả hoạt động kinh doanh"],
    ["#/fs/b03", "Báo cáo lưu chuyển tiền tệ"]]],
  ["Hệ thống", [["#/settings", "Cài đặt"], ["#/users", "Người dùng", "owner"], ["#/audit", "Nhật ký thao tác", "owner"]]],
];

function startShell() {
  const side = h("aside", { class: "side", id: "side", "aria-label": "Điều hướng" },
    h("div", { class: "brand" }, h("img", { src: "/favicon.svg", alt: "" }), APP_NAME),
    h("nav", { class: "nav" }, NAV.map(([g, items]) => [
      h("div", { class: "nav-group" }, g),
      items.filter((i) => !i[2] || can(i[2])).map((i) => h("a", { href: i[0], "data-href": i[0], onclick: () => side.classList.remove("open") }, i[1])),
    ])));
  const u = S.me.user;
  const userMenu = h("div", { class: "user" },
    h("span", null, u.full_name), h("span", { class: "chip" }, ROLE_LABEL[u.role]),
    u.totp_enabled ? h("span", { class: "chip ok" }, "Xác thực 2 lớp: bật") : h("span", { class: "chip warn" }, "Xác thực 2 lớp: tắt"),
    window.KetoanChannel && window.KetoanChannel.active()
      ? h("span", { class: "chip ok", title: "Dấu vân tay khóa máy chủ: " + window.KetoanChannel.serverFingerprint() }, "Mã hóa tầng ứng dụng: bật")
      : h("span", { class: "chip warn", title: "Dữ liệu chỉ được bảo vệ bởi TLS (hoặc không có TLS nếu chạy cục bộ)" }, "Mã hóa tầng ứng dụng: tắt"),
    h("button", { class: "btn small", onclick: openSecurity }, "Bảo mật"),
    h("button", { class: "btn small", onclick: logout }, "Đăng xuất"));
  root.replaceChildren(h("div", { class: "shell" }, side,
    h("div", { class: "main-col" },
      h("header", { class: "top" },
        h("div", { style: null }, h("button", { class: "btn small menu-btn", "aria-label": "Mở menu", onclick: () => side.classList.toggle("open") }, "Menu"),
          " ", h("span", { class: "tenant" }, S.me.tenant.name,
            S.me.tenant.tax_code ? h("small", null, "MST: " + S.me.tenant.tax_code) : null)),
        userMenu),
      h("main", { id: "main" }))));
  if (!S.me.user.must_change_pw) route();
}

// Mã khôi phục xác thực hai lớp: chỉ hiển thị một lần
function showRecoveryCodes(codes) {
  const text = codes.join("\n");
  const m = modal("Lưu mã khôi phục", h("div", { class: "stack" },
    h("p", null, "Mỗi mã dùng được một lần thay cho mã xác thực khi mất điện thoại. Hãy lưu ở nơi an toàn, tách khỏi mật khẩu (ví dụ in ra và cất tủ). Mã này sẽ không hiển thị lại; tạo lại bộ mới sẽ vô hiệu bộ cũ."),
    h("div", { class: "secret", style: null }, codes.map((c) => h("div", null, c))),
    h("div", { class: "btn-row" },
      h("button", { class: "btn", onclick: async () => { try { await navigator.clipboard.writeText(text); toast("Đã chép các mã"); } catch (e) { toast("Không chép được, hãy tự bôi đen và chép", true); } } }, "Chép tất cả"),
      h("button", { class: "btn primary", onclick: () => m.close() }, "Tôi đã lưu các mã"))));
}

function openSecurity() {
  const u = S.me.user;
  const body = h("div", { class: "stack" });
  const err = errBox();
  const paint = () => {
    const pwOld = h("input", { type: "password", autocomplete: "current-password" });
    const pwNew = h("input", { type: "password", autocomplete: "new-password" });
    const chPw = h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      try { S.me = await api("POST", "/api/me/password", { old_password: pwOld.value, new_password: pwNew.value });
        pwOld.value = pwNew.value = ""; toast("Đã đổi mật khẩu. Các phiên khác đã bị đăng xuất."); } catch (ex) { showErr(err, ex); }
    } }, h("h2", null, "Đổi mật khẩu"), field("Mật khẩu hiện tại", pwOld), field("Mật khẩu mới", pwNew, "Tối thiểu 12 ký tự, ít nhất 3 trong 4 nhóm ký tự."),
      h("div", { class: "btn-row" }, h("button", { class: "btn primary", type: "submit" }, "Đổi mật khẩu")));
    const mfa = h("div", { class: "stack" }, h("h2", null, "Xác thực hai lớp (TOTP)"));
    if (!u.totp_enabled) {
      const pw0 = h("input", { type: "password", autocomplete: "current-password" });
      mfa.append(h("p", { class: "muted" }, "Dùng ứng dụng xác thực như Google Authenticator hoặc Microsoft Authenticator. Khuyến nghị bắt buộc với tài khoản Quản trị."),
        field("Nhập mật khẩu để xác nhận", pw0),
        h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: async () => {
          err.hidden = true;
          try {
            const r = await api("POST", "/api/me/totp/setup", { password: pw0.value });
            const code = h("input", { type: "text", inputmode: "numeric", maxlength: 6, autocomplete: "one-time-code" });
            mfa.replaceChildren(h("h2", null, "Xác thực hai lớp (TOTP)"),
              h("p", null, "Trong ứng dụng xác thực, chọn Thêm tài khoản, nhập khóa thủ công rồi nhập khóa sau:"),
              h("div", { class: "secret" }, r.secret.match(/.{1,4}/g).join(" ")),
              field("Nhập mã 6 chữ số hiện tại để xác nhận", code),
              h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: async () => {
                err.hidden = true;
                try { const en = await api("POST", "/api/me/totp/enable", { code: code.value.trim(), password: pw0.value });
                  S.me = await api("GET", "/api/me"); toast("Đã bật xác thực hai lớp"); m.close(); startShell(); showRecoveryCodes(en.recovery_codes); } catch (ex) { showErr(err, ex); }
              } }, "Bật xác thực hai lớp")));
          } catch (ex) { showErr(err, ex); }
        } }, "Cài đặt xác thực hai lớp")));
    } else {
      const pw = h("input", { type: "password", autocomplete: "current-password" });
      const code = h("input", { type: "text", inputmode: "numeric", maxlength: 6, autocomplete: "one-time-code" });
      mfa.append(h("p", null, `Xác thực hai lớp đang bật. Còn ${S.me.user.recovery_left} mã khôi phục chưa dùng.`), field("Mật khẩu", pw), field("Mã 6 chữ số hiện tại", code),
        h("div", { class: "btn-row" }, h("button", { class: "btn", onclick: async () => {
          err.hidden = true;
          try { const r = await api("POST", "/api/me/totp/recovery", { password: pw.value, code: code.value.trim() });
            S.me = await api("GET", "/api/me"); m.close(); showRecoveryCodes(r.recovery_codes); } catch (ex) { showErr(err, ex); }
        } }, "Tạo lại mã khôi phục"), h("button", { class: "btn danger", onclick: async () => {
          err.hidden = true;
          try { await api("POST", "/api/me/totp/disable", { password: pw.value, code: code.value.trim() });
            S.me = await api("GET", "/api/me"); toast("Đã tắt xác thực hai lớp"); m.close(); startShell(); } catch (ex) { showErr(err, ex); }
        } }, "Tắt xác thực hai lớp")));
    }
    body.replaceChildren(chPw, h("hr"), mfa, err);
  };
  const m = modal("Bảo mật tài khoản", body);
  paint();
}

// ---------- định tuyến ----------
const ROUTES = [
  [/^#\/$/, pageDashboard],
  [/^#\/v\/(\w+)$/, pageVouchers],
  [/^#\/accounts$/, pageAccounts],
  [/^#\/partners$/, pagePartners],
  [/^#\/r\/(journal|ledger|trial|partners)$/, pageReport],
  [/^#\/fs\/(b01|b02|b03)$/, pageStatement],
  [/^#\/closing$/, pageClosing],
  [/^#\/items$/, pageItems],
  [/^#\/inventory$/, pageInventory],
  [/^#\/assets$/, pageAssets],
  [/^#\/settings$/, pageSettings],
  [/^#\/users$/, pageUsers],
  [/^#\/audit$/, pageAudit],
];
// Mô-đun mở rộng (static/modules/*.js, gộp thành /modules.js) tự đăng ký menu và trang
for (const mod of window.KETOAN_MODULES || []) {
  for (const [g, items] of mod.nav || []) {
    const ex = NAV.find((x) => x[0] === g);
    if (ex) ex[1].push(...items); else NAV.splice(NAV.length - 1, 0, [g, items]);
  }
  ROUTES.push(...(mod.routes || []));
}
function route() {
  if (!S.me) return;
  const hash = location.hash || "#/";
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.href === hash));
  const token = ++navToken;
  for (const [rx, fn] of ROUTES) {
    const m = rx.exec(hash);
    if (!m) continue;
    Promise.resolve(fn(m, () => token === navToken)).catch((e) => {
      if (token !== navToken || !S.me) return;
      setPage("Có lỗi xảy ra", null, h("div", { class: "err" }, e.message));
    });
    return;
  }
  setPage("Không tìm thấy trang", null, h("p", null, "Đường dẫn không tồn tại."));
}
window.addEventListener("hashchange", route);

// ---------- tổng quan ----------
async function pageDashboard(m, live) {
  const d = await api("GET", "/api/reports/dashboard");
  if (!live()) return;
  const tile = (k, v, note) => h("div", { class: "panel tile" }, h("div", { class: "k" }, k),
    h("div", { class: "v" + (v < 0 ? " neg" : "") }, money(v) + " đ"), note ? h("div", { class: "hint" }, note) : null);
  const empty = d.months.every((x) => x.revenue === 0 && x.expense === 0);
  setPage("Tổng quan", null,
    h("div", { class: "tiles" },
      tile("Tiền mặt và tiền gửi", d.cash, "Đến ngày " + fd(d.as_of)),
      tile("Phải thu khách hàng", d.receivable), tile("Phải trả người bán", d.payable),
      tile("Doanh thu lũy kế năm " + d.year, d.revenue), tile("Chi phí lũy kế năm " + d.year, d.expense),
      tile("Chênh lệch doanh thu và chi phí", d.profit, "Tạm tính từ chứng từ đã ghi sổ")),
    h("section", { class: "panel panel-pad" },
      h("h2", null, "Doanh thu và chi phí theo tháng, năm " + d.year),
      h("div", { class: "legend" }, h("span", null, h("i", { class: "rev" }), "Doanh thu"), h("span", null, h("i", { class: "exp" }), "Chi phí")),
      empty ? h("div", { class: "empty" }, "Chưa có chứng từ ghi sổ trong năm. Hãy nhập số dư đầu kỳ hoặc lập chứng từ đầu tiên.") : chart(d.months)));
}
function chart(months) {
  const W = 760, H = 250, L = 56, B = 28, T = 10, R = 8;
  const max = Math.max(1, ...months.flatMap((x) => [x.revenue, x.expense]));
  const mag = Math.pow(10, Math.floor(Math.log10(max)));
  const top = Math.ceil(max / mag) * mag;
  const ph = H - B - T, bw = (W - L - R) / 12;
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", width: "100%",
    "aria-label": "Biểu đồ cột doanh thu và chi phí theo 12 tháng" });
  for (let i = 0; i <= 4; i++) {
    const y = T + ph - (ph * i) / 4, v = (top * i) / 4;
    svg.append(sv("line", { x1: L, x2: W - R, y1: y, y2: y, class: "grid" }),
      sv("text", { x: L - 6, y: y + 4, "text-anchor": "end" }, v >= 1e6 ? nf.format(v / 1e6) + " tr" : nf.format(v)));
  }
  months.forEach((x, i) => {
    const gx = L + i * bw + bw * 0.18, w = bw * 0.32;
    for (const [val, cls, off] of [[x.revenue, "bar-rev", 0], [x.expense, "bar-exp", w + 2]]) {
      const hh = Math.max(0, (Math.max(val, 0) / top) * ph);
      const r = sv("rect", { x: gx + off, y: T + ph - hh, width: w, height: hh, class: cls });
      r.append(sv("title", null, `Tháng ${x.month}: ${money(val)} đ`));
      svg.append(r);
    }
    svg.append(sv("text", { x: L + i * bw + bw / 2, y: H - 8, "text-anchor": "middle" }, "T" + x.month));
  });
  return svg;
}

// ---------- chứng từ ----------
const STATUS = { posted: ["Đã ghi sổ", "posted"], draft: ["Chưa ghi sổ", "draft"] };
async function pageVouchers(m, live) {
  const vtype = m[1];
  const title = S.me.vtypes[vtype];
  if (!title) { setPage("Không tìm thấy trang", null); return; }
  const f = { from: yearStart(), to: todayISO(), q: "", status: "" };
  const list = h("div");
  const isInv = vtype === "purchase" || vtype === "sale";
  const load = async () => {
    const qs = new URLSearchParams({ vtype, from: f.from, to: f.to, limit: "300" });
    if (f.q) qs.set("q", f.q);
    if (f.status) qs.set("status", f.status);
    let rows;
    try { rows = await api("GET", "/api/vouchers?" + qs); } catch (e) { list.replaceChildren(h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    if (!rows.length) { list.replaceChildren(h("div", { class: "empty" }, "Không có chứng từ trong kỳ đã chọn.")); return; }
    const act = (label, fn, cls) => h("button", { class: "btn small " + (cls || ""), onclick: (e) => { e.stopPropagation(); fn(); } }, label);
    list.replaceChildren(tbl(
      ["Ngày", "Số chứng từ", "Diễn giải", "Đối tượng", isInv ? "Số hóa đơn" : null, ["Số tiền (đ)", "num"], "Trạng thái", ""].filter((x) => x !== null),
      rows.map((r) => ({
        cls: "click", onclick: () => openEditor(vtype, r.id, load),
        cells: [fd(r.date), r.no, r.description, r.partner_name || "", ...(isInv ? [r.invoice_no || ""] : []),
          [money(r.total), "num"], h("span", { class: "badge " + STATUS[r.status][1] }, STATUS[r.status][0]),
          can("accountant") ? [h("div", { class: "row-actions" },
            r.status === "draft" ? act("Ghi sổ", async () => { try { await api("POST", `/api/vouchers/${r.id}/post`); toast("Đã ghi sổ " + r.no); load(); } catch (e) { toast(e.message, true); } })
              : act("Bỏ ghi", async () => { try { await api("POST", `/api/vouchers/${r.id}/unpost`); toast("Đã bỏ ghi sổ " + r.no); load(); } catch (e) { toast(e.message, true); } }),
            act("Xóa", async () => { if (await confirmBox(`Xóa chứng từ ${r.no}? Thao tác được ghi vào nhật ký và không thể hoàn tác.`, "Xóa", true)) {
              try { await api("DELETE", "/api/vouchers/" + r.id); toast("Đã xóa " + r.no); load(); } catch (e) { toast(e.message, true); } } }, "danger"))] : "",
        ],
      }))));
  };
  const inFrom = h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; load(); } });
  const inTo = h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; load(); } });
  const inQ = h("input", { type: "text", placeholder: "Số chứng từ, diễn giải, đối tượng", maxlength: 100,
    onchange: (e) => { f.q = e.target.value.trim(); load(); } });
  const inS = h("select", { onchange: (e) => { f.status = e.target.value; load(); } },
    h("option", { value: "" }, "Tất cả"), h("option", { value: "posted" }, "Đã ghi sổ"), h("option", { value: "draft" }, "Chưa ghi sổ"));
  setPage(title, can("accountant") ? h("button", { class: "btn primary", onclick: () => openEditor(vtype, null, load) }, "Thêm mới") : null,
    h("section", { class: "panel" },
      h("div", { class: "filters" }, field("Từ ngày", inFrom), field("Đến ngày", inTo), field("Tìm kiếm", inQ, null, "grow"), field("Trạng thái", inS)),
      list));
  await load();
}

// Cột của lưới nhập: [khoá, tiêu đề, kiểu]
const COLS = {
  general: [["description", "Diễn giải", "text"], ["debit_account", "TK Nợ", "acct"], ["credit_account", "TK Có", "acct"], ["amount", "Số tiền", "money"], ["partner_id", "Đối tượng", "partner"]],
  cash_receipt: [["description", "Diễn giải", "text"], ["credit_account", "TK Có", "acct"], ["amount", "Số tiền", "money"], ["partner_id", "Đối tượng", "partner"]],
  bank_receipt: [["description", "Diễn giải", "text"], ["credit_account", "TK Có", "acct"], ["amount", "Số tiền", "money"], ["partner_id", "Đối tượng", "partner"]],
  cash_payment: [["description", "Diễn giải", "text"], ["debit_account", "TK Nợ", "acct"], ["amount", "Số tiền", "money"], ["partner_id", "Đối tượng", "partner"]],
  bank_payment: [["description", "Diễn giải", "text"], ["debit_account", "TK Nợ", "acct"], ["amount", "Số tiền", "money"], ["partner_id", "Đối tượng", "partner"]],
  purchase: [["description", "Hàng hóa, dịch vụ", "text"], ["item_id", "Mã hàng", "item"], ["quantity", "Số lượng", "qty"], ["debit_account", "TK Nợ", "acct"], ["amount", "Thành tiền chưa thuế", "money"], ["vat_rate", "Thuế suất GTGT", "vat"], ["_tax", "Tiền thuế", "tax"]],
  sale: [["description", "Hàng hóa, dịch vụ", "text"], ["item_id", "Mã hàng", "item"], ["quantity", "Số lượng", "qty"], ["credit_account", "TK Doanh thu", "acct"], ["amount", "Thành tiền chưa thuế", "money"], ["vat_rate", "Thuế suất GTGT", "vat"], ["_tax", "Tiền thuế", "tax"]],
  opening: [["account", "Tài khoản", "acct"], ["debit", "Dư Nợ", "money"], ["credit", "Dư Có", "money"], ["item_id", "Mã hàng (tồn kho)", "item"], ["quantity", "Số lượng", "qty"], ["partner_id", "Đối tượng", "partner"]],
};
for (const v of ["closing", "cogs", "depreciation", "rollover", "payroll", "costing", "tax"]) COLS[v] = COLS.general;
// Cột nâng cao (bật bằng hộp chọn trong trình soạn): phân loại báo cáo, đối tượng tập hợp chi phí, ngoại tệ
const ADV_COMMON = [["object", "Đối tượng chi phí", "obj"], ["currency", "Ngoại tệ", "cur"], ["fx_amount", "Số tiền ngoại tệ", "fx"],
  ["rate", "Tỷ giá thực tế", "rate"], ["book_rate", "Tỷ giá ghi sổ (tất toán)", "rate"]];
const ADV = {
  general: [["dr_class", "Phân loại TK Nợ", "cls_dr"], ["cr_class", "Phân loại TK Có", "cls_cr"], ...ADV_COMMON,
    ["item_id", "Mã hàng nhập kho", "item"], ["quantity", "Số lượng", "qty"]],
  cash_receipt: [["cr_class", "Phân loại TK Có", "cls_cr"], ...ADV_COMMON],
  bank_receipt: [["cr_class", "Phân loại TK Có", "cls_cr"], ...ADV_COMMON],
  cash_payment: [["dr_class", "Phân loại TK Nợ", "cls_dr"], ...ADV_COMMON],
  bank_payment: [["dr_class", "Phân loại TK Nợ", "cls_dr"], ...ADV_COMMON],
  purchase: [["class", "Phân loại TK Nợ", "cls_main"], ["object", "Đối tượng chi phí", "obj"]],
  sale: [["class", "Phân loại TK Doanh thu", "cls_main"]],
  opening: [["class", "Phân loại (kỳ hạn, hạn chế...)", "cls_open"], ["object", "Đối tượng chi phí (dở dang)", "obj"]],
};
for (const v of ["closing", "cogs", "depreciation", "rollover", "payroll", "costing", "tax"]) ADV[v] = ADV.general;
const ADV_KEYS = ["dr_class", "cr_class", "class", "object", "currency", "fx_amount", "rate", "book_rate"];
const PARTNER_LABEL = { cash_receipt: "Người nộp tiền", cash_payment: "Người nhận tiền", bank_receipt: "Đối tượng", bank_payment: "Đối tượng",
  purchase: "Nhà cung cấp", sale: "Khách hàng", general: "Đối tượng mặc định" };

function blankRow(vtype) {
  const base = { description: "" };
  if (vtype === "purchase") return { ...base, debit_account: "156", amount: 0, vat_rate: undefined };
  if (vtype === "sale") return { ...base, credit_account: "511", amount: 0, vat_rate: undefined };
  if (vtype === "opening") return { account: "", debit: 0, credit: 0, partner_id: null };
  return { ...base, debit_account: "", credit_account: "", amount: 0, partner_id: null };
}

// Xem chứng từ chỉ gồm bút toán (phân loại lại kỳ hạn, đánh giá lại ngoại tệ): không sửa trực tiếp, lập lại ở trang riêng
async function openEntriesView(vtype, id) {
  const r = await api("GET", "/api/vouchers/" + id);
  const clsName = (e) => (e.fs_class ? (classOpts(e.account_code).find((x) => x[0] === e.fs_class) || [0, e.fs_class])[1] : "");
  modal(`${S.me.vtypes[vtype]} ${r.voucher.no}`, h("div", null,
    h("p", null, `Ngày ${fd(r.voucher.date)}. ${r.voucher.description}`),
    tbl(["TK", "Tên tài khoản", "Đối tượng", "Phân loại", "Ngoại tệ", ["Nợ", "num"], ["Có", "num"]],
      r.entries.map((e) => ({ cells: [e.account_code, e.account_name, partnerCode(e.partner_id), clsName(e),
        e.fx_currency ? `${e.fx_currency} ${nf.format(e.fx_amount / 100)} x ${nf.format(e.fx_rate / 1000)}` : "",
        [fmt(e.debit), "num"], [fmt(e.credit), "num"]] }))),
    h("p", { class: "hint" }, "Chứng từ này do hệ thống lập từ trang nghiệp vụ cuối kỳ; muốn thay đổi hãy lập lại ở trang đó hoặc bỏ ghi sổ rồi xóa.")), { wide: true });
}

async function openEditor(vtype, id, done) {
  const title = S.me.vtypes[vtype];
  if (id && (vtype === "reclass" || vtype === "revaluation")) return openEntriesView(vtype, id);
  if (!COLS[vtype]) { toast("Loại chứng từ này được lập ở trang nghiệp vụ riêng", true); return; }
  let p = { vtype, date: todayISO(), description: "", partner_id: null, settlement: "payable", invoice_symbol: "", invoice_no: "",
    invoice_date: "", money_account: "" };
  let info = null;
  if (id) { const r = await api("GET", "/api/vouchers/" + id); p = { ...p, ...r.meta }; info = r.voucher; }
  const isItems = vtype === "purchase" || vtype === "sale";
  const isOpening = vtype === "opening";
  const key = isItems ? "items" : "lines";
  const rows = p[key] && p[key].length ? p[key] : [blankRow(vtype)];
  p._adv = !!ADV[vtype] && rows.some((r) => ADV_KEYS.some((k) => r[k]) || (vtype === "general" && r.item_id));
  const editable = can("accountant");
  const rates = S.me.settings.vat_rates.split(",").map((x) => parseInt(x, 10));
  const err = errBox();
  const el = {};

  // phần đầu chứng từ
  el.date = h("input", { type: "date", value: p.date, onchange: (e) => { p.date = e.target.value; } });
  el.desc = h("input", { type: "text", maxlength: 500, value: p.description, oninput: (e) => { p.description = e.target.value; } });
  const head = [field("Ngày chứng từ", el.date), field("Số chứng từ", h("input", { type: "text", disabled: true, value: info ? info.no : "Tự động khi lưu" }))];
  if (!isOpening) {
    el.par = h("input", { type: "text", list: "dl-par", class: "code", maxlength: 20, value: partnerCode(p.partner_id),
      onchange: (e) => {
        const c = e.target.value.trim();
        const q = S.partners.find((x) => x.code === c);
        p.partner_id = q ? q.id : null;
        if (c && !q) toast("Không tìm thấy đối tượng " + c, true);
      } });
    head.push(field(PARTNER_LABEL[vtype], el.par, "Gõ mã hoặc tên rồi chọn trong danh sách"));
  }
  if (["cash_receipt", "cash_payment", "bank_receipt", "bank_payment"].includes(vtype)) {
    const prefix = vtype.startsWith("cash") ? "111" : "112";
    const def = S.me.settings[vtype.startsWith("cash") ? "cash_account" : "bank_account"];
    el.money = h("select", { onchange: (e) => { p.money_account = e.target.value; } },
      S.accounts.filter((a) => a.postable && a.active && a.code.startsWith(prefix)).map((a) => h("option", { value: a.code }, `${a.code} - ${a.name}`)));
    el.money.value = p.money_account || def;
    p.money_account = el.money.value;
    head.push(field(vtype.startsWith("cash") ? "Tài khoản tiền mặt" : "Tài khoản ngân hàng", el.money));
  }
  if (isItems) {
    el.st = h("select", { onchange: (e) => { p.settlement = e.target.value; } },
      h("option", { value: "payable" }, vtype === "sale" ? "Chưa thu tiền (ghi công nợ phải thu)" : "Chưa trả tiền (ghi công nợ phải trả)"),
      h("option", { value: "cash" }, "Thanh toán tiền mặt"), h("option", { value: "bank" }, "Thanh toán chuyển khoản"));
    el.st.value = p.settlement || "payable";
    head.push(field("Hình thức thanh toán", el.st),
      field("Ký hiệu hóa đơn", h("input", { type: "text", maxlength: 30, value: p.invoice_symbol, oninput: (e) => { p.invoice_symbol = e.target.value; } })),
      field("Số hóa đơn", h("input", { type: "text", maxlength: 30, value: p.invoice_no, oninput: (e) => { p.invoice_no = e.target.value; } })),
      field("Ngày hóa đơn", h("input", { type: "date", value: p.invoice_date, onchange: (e) => { p.invoice_date = e.target.value; } })));
  }
  if (S.branches && S.branches.length) {
    el.branch = h("select", { onchange: (e) => { p.branch = e.target.value; } }, h("option", { value: "" }, "(Không chọn)"),
      S.branches.filter((b) => b.active || b.code === p.branch).map((b) => h("option", { value: b.code }, `${b.code} - ${b.name}`)));
    el.branch.value = p.branch || "";
    head.push(field("Chi nhánh", el.branch));
  }
  if (ADV[vtype]) {
    head.push(h("label", { class: "f full" }, h("span", null, "Cột nâng cao"),
      h("span", null, h("input", { type: "checkbox", checked: p._adv, onchange: (e) => { p._adv = e.target.checked; renderRows(); } }),
        " Hiện cột phân loại báo cáo, đối tượng chi phí, ngoại tệ (dùng khi cần tách ngắn hạn, dài hạn, theo dõi giá thành, ngoại tệ)")));
  }
  head.push(h("label", { class: "f full" }, "Diễn giải chung", el.desc));

  // lưới dòng
  const curCols = () => COLS[vtype].concat(p._adv ? ADV[vtype] || [] : []);
  const thead = h("thead");
  const tbody = h("tbody");
  const totalsBox = h("div", { class: "totals" });
  const taxCells = [];
  const taxOf = (r) => (r.vat_rate === null || r.vat_rate === undefined ? 0 : Math.floor(((r.amount || 0) * r.vat_rate + 50) / 100));
  const upd = () => {
    taxCells.forEach(([r, c]) => { c.textContent = fmt(taxOf(r)); });
    if (isItems) {
      const net = rows.reduce((s, r) => s + (r.amount || 0), 0), tax = rows.reduce((s, r) => s + taxOf(r), 0);
      totalsBox.replaceChildren(h("span", null, "Cộng tiền hàng", h("b", null, money(net))), h("span", null, "Tiền thuế GTGT", h("b", null, money(tax))),
        h("span", null, "Tổng thanh toán", h("b", null, money(net + tax) + " đ")));
    } else if (isOpening) {
      const d = rows.reduce((s, r) => s + (r.debit || 0), 0), c = rows.reduce((s, r) => s + (r.credit || 0), 0);
      totalsBox.replaceChildren(h("span", null, "Tổng dư Nợ", h("b", null, money(d))), h("span", null, "Tổng dư Có", h("b", null, money(c))),
        h("span", { class: d !== c ? "bad" : "" }, "Chênh lệch", h("b", null, money(d - c))));
    } else {
      totalsBox.replaceChildren(h("span", null, "Tổng số tiền", h("b", null, money(rows.reduce((s, r) => s + (r.amount || 0), 0)) + " đ")));
    }
  };
  const cell = ([k, , kind], r) => {
    if (kind === "text") return h("input", { type: "text", maxlength: 500, value: r[k] || "", oninput: (e) => { r[k] = e.target.value; } });
    if (kind === "acct") {
      const i = h("input", { type: "text", list: "dl-acc", class: "code", maxlength: 10, value: r[k] || "", title: accName(r[k]),
        oninput: (e) => { r[k] = e.target.value.trim(); }, onchange: (e) => { e.target.title = accName(r[k]); if (p._adv) renderRows(); } });
      return i;
    }
    if (kind === "money") {
      const i = h("input", { type: "text", inputmode: "numeric", class: "num", value: r[k] ? nf.format(r[k]) : "" });
      i.addEventListener("input", () => { r[k] = pm(i.value); upd(); });
      i.addEventListener("blur", () => { i.value = r[k] ? nf.format(r[k]) : ""; });
      return i;
    }
    if (kind === "partner") {
      return h("input", { type: "text", list: "dl-par", class: "code", maxlength: 20, value: partnerCode(r[k]),
        onchange: (e) => { const c = e.target.value.trim(); const q = S.partners.find((x) => x.code === c); r[k] = q ? q.id : null;
          if (c && !q) toast("Không tìm thấy đối tượng " + c, true); } });
    }
    if (kind === "item") {
      return h("input", { type: "text", list: "dl-item", class: "code", maxlength: 20, value: itemCode(r[k]),
        onchange: (e) => { const c = e.target.value.trim(); const q = S.items.find((x) => x.code === c); r[k] = q ? q.id : null;
          if (c && !q) toast("Không tìm thấy mã hàng " + c, true); } });
    }
    if (kind === "qty") {
      const i = h("input", { type: "text", inputmode: "decimal", class: "num", value: r[k] ? nf.format(r[k]) : "" });
      // Quy ước vi-VN: dấu chấm ngăn nghìn, dấu phẩy thập phân. "2.5" hiểu là 2,5; "1.500" hiểu là 1500.
      const parse = () => {
        const s = String(i.value).trim();
        const t = s.includes(",") ? s.replace(/\./g, "").replace(",", ".") : /^\d{1,3}(\.\d{3})+$/.test(s) ? s.replace(/\./g, "") : s;
        const x = Number(t);
        return Number.isFinite(x) ? Math.round(x * 1000) / 1000 : 0;
      };
      i.addEventListener("input", () => { r[k] = parse(); });
      i.addEventListener("blur", () => { i.value = r[k] ? nf.format(r[k]) : ""; });
      return i;
    }
    if (kind.startsWith("cls_")) {
      const acct = kind === "cls_dr" ? r.debit_account : kind === "cls_cr" ? r.credit_account
        : kind === "cls_open" ? r.account : (vtype === "purchase" ? r.debit_account : r.credit_account);
      const opts = classOpts(acct);
      const s = h("select", { disabled: !opts.length, title: opts.length ? "" : "Tài khoản này không cần phân loại",
        onchange: () => { r[k] = s.value; } }, opts.length ? opts.map(([c, l]) => h("option", { value: c, title: l }, c ? `${c}: ${l}` : l)) : h("option", { value: "" }, "—"));
      s.value = opts.some((o) => o[0] === (r[k] || "")) ? (r[k] || "") : "";
      return s;
    }
    if (kind === "obj") return h("input", { type: "text", maxlength: 20, class: "code", value: r[k] || "", oninput: (e) => { r[k] = e.target.value.trim(); } });
    if (kind === "cur") {
      return h("input", { type: "text", maxlength: 3, class: "code", placeholder: "USD", value: r[k] || "",
        onchange: (e) => { r[k] = e.target.value.trim().toUpperCase(); const v = fxVnd(r); if (v !== null) r.amount = v; renderRows(); } });
    }
    if (kind === "fx" || kind === "rate") {
      return h("input", { type: "text", inputmode: "decimal", class: "num", value: r[k] === undefined || r[k] === null ? "" : String(r[k]),
        onchange: (e) => { r[k] = e.target.value.trim(); if (k !== "book_rate") { const v = fxVnd(r); if (v !== null) r.amount = v; renderRows(); } } });
    }
    if (kind === "vat") {
      const s = h("select", { onchange: () => { r[k] = s.value === "__" ? undefined : s.value === "" ? null : parseInt(s.value, 10); upd(); } },
        h("option", { value: "__" }, "Chọn…"), h("option", { value: "" }, "Không thuế"), rates.map((x) => h("option", { value: String(x) }, x + " %")));
      s.value = r[k] === undefined ? "__" : r[k] === null ? "" : String(r[k]);
      return s;
    }
    const c = h("span", { class: "num" }, fmt(taxOf(r)));
    taxCells.push([r, c]);
    return c;
  };
  const renderRows = () => {
    taxCells.length = 0;
    const cols = curCols();
    thead.replaceChildren(h("tr", null, cols.map((c) => h("th", { class: c[2] === "money" || c[2] === "tax" ? "num" : null }, c[1])), h("th")));
    tbody.replaceChildren(...rows.map((r, idx) => h("tr", null,
      cols.map((c) => h("td", { class: c[2] === "money" || c[2] === "tax" ? "num" : null }, cell(c, r))),
      h("td", { class: "rm" }, editable && rows.length > 1 ? h("button", { class: "icon-btn", "aria-label": "Xóa dòng " + (idx + 1), title: "Xóa dòng",
        onclick: () => { rows.splice(idx, 1); renderRows(); } }, "×") : ""))));
    upd();
  };
  renderRows();
  const grid = h("div", { class: "table-wrap" }, h("table", { class: "grid-edit" }, thead, tbody));

  const save = async (post) => {
    err.hidden = true;
    if (isItems) {
      const bad = rows.findIndex((r) => r.vat_rate === undefined);
      if (bad >= 0) return showErr(err, new Error(`Dòng ${bad + 1}: hãy chọn thuế suất GTGT (chọn "Không thuế" nếu hàng hóa, dịch vụ không chịu thuế).`));
    }
    const payload = { ...p, [key]: rows.map((r) => (r.item_id ? r : { ...r, item_id: undefined, quantity: undefined })), post };
    delete payload._adv;
    if (!isItems) delete payload.items; else delete payload.lines;
    try {
      const r = id ? await api("PUT", "/api/vouchers/" + id, payload) : await api("POST", "/api/vouchers", payload);
      toast((post ? "Đã ghi sổ " : "Đã lưu ") + r.voucher.no);
      mod.close();
      if (done) done();
    } catch (e) { showErr(err, e); }
  };
  const buttons = h("div", { class: "btn-row" }, h("button", { class: "btn", onclick: () => mod.close() }, editable ? "Hủy" : "Đóng"),
    info ? h("button", { class: "btn", onclick: () => { mod.close(); location.hash = "#/print/" + info.id; } }, "In chứng từ") : null,
    editable ? h("button", { class: "btn", onclick: () => save(false) }, id ? "Lưu" : "Cất (chưa ghi sổ)") : null,
    editable && (!info || info.status !== "posted") ? h("button", { class: "btn primary", onclick: () => save(true) }, "Ghi sổ") : null);
  const mod = modal(`${title}${info ? " " + info.no : ""}`, h("div", null,
    info ? h("p", null, h("span", { class: "badge " + STATUS[info.status][1] }, STATUS[info.status][0])) : null,
    h("div", { class: "form-grid" }, head), h("div", { style: null }, grid,
      editable ? h("div", { class: "btn-row" }, h("button", { class: "btn small", onclick: () => { rows.push(blankRow(vtype)); renderRows(); } }, "Thêm dòng")) : null),
    totalsBox, err, buttons), { wide: true });
  if (!editable) mod.box.querySelectorAll("input,select").forEach((x) => { x.disabled = true; });
}

// ---------- danh mục tài khoản ----------
async function pageAccounts(m, live) {
  await loadLookups();
  if (!live()) return;
  const level = (a) => { let n = 1, c = a; while (c.parent_code && S.accMap[c.parent_code]) { n++; c = S.accMap[c.parent_code]; } return n; };
  const rows = S.accounts.map((a) => ({
    cls: a.postable ? "" : "parent",
    cells: [[h("span", { style: null }, " ".repeat((level(a) - 1) * 4) + a.code), "code"], a.name, a.normal_side === "D" ? "Nợ" : "Có",
      a.postable ? "Chi tiết" : "Tổng hợp", a.tracks_partner ? "Có" : "", a.active ? "" : h("span", { class: "badge off" }, "Ngừng dùng"),
      can("owner") ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => accountForm(a) }, "Sửa"))] : ""],
  }));
  setPage("Hệ thống tài khoản", can("owner") ? h("button", { class: "btn primary", onclick: () => accountForm(null) }, "Thêm tài khoản") : null,
    h("div", { class: "note" }, "Bộ tài khoản khởi tạo theo Phần A Phụ lục II Thông tư 99/2025/TT-BTC (71 tài khoản cấp 1, hiệu lực từ 01/01/2026), chép từ toàn văn đăng trên luatvietnam.vn ngày 23/11/2026, chưa đối chiếu bản PDF trên Công báo. Có thể mở thêm tài khoản chi tiết theo yêu cầu quản lý."),
    h("section", { class: "panel" }, tbl(["Mã", "Tên tài khoản", "Bên dư", "Loại", "Theo dõi đối tượng", "Trạng thái", ""], rows)));
}
function accountForm(a) {
  const f = {
    code: h("input", { type: "text", maxlength: 10, value: a ? a.code : "", disabled: !!a, inputmode: "numeric" }),
    name: h("input", { type: "text", maxlength: 200, value: a ? a.name : "" }),
    parent: h("input", { type: "text", list: "dl-acc-all", maxlength: 10, value: a ? a.parent_code || "" : "", disabled: !!a }),
    side: h("select", { disabled: !!a }, h("option", { value: "D" }, "Nợ"), h("option", { value: "C" }, "Có")),
    tracks: h("input", { type: "checkbox", checked: a ? !!a.tracks_partner : false }),
    active: h("input", { type: "checkbox", checked: a ? !!a.active : true }),
  };
  if (a) f.side.value = a.normal_side;
  const err = errBox();
  const mod = modal(a ? "Sửa tài khoản " + a.code : "Thêm tài khoản", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    try {
      if (a) await api("PUT", "/api/accounts/" + a.code, { name: f.name.value, tracks_partner: f.tracks.checked, active: f.active.checked });
      else await api("POST", "/api/accounts", { code: f.code.value.trim(), name: f.name.value, parent_code: f.parent.value.trim() || null,
        normal_side: f.side.value, tracks_partner: f.tracks.checked });
      mod.close(); toast("Đã lưu tài khoản"); route();
    } catch (ex) { showErr(err, ex); }
  } }, h("div", { class: "form-grid" },
    field("Mã tài khoản", f.code, a ? null : "Tối thiểu 3 chữ số"), field("Tên tài khoản", f.name),
    field("Tài khoản cha", f.parent, a ? null : "Bỏ trống nếu là tài khoản cấp 1; mã con phải bắt đầu bằng mã cha"), field("Bên dư thông thường", f.side),
    h("label", { class: "f" }, h("span", null, f.tracks, " Theo dõi theo đối tượng (công nợ)")),
    a ? h("label", { class: "f" }, h("span", null, f.active, " Đang sử dụng")) : null), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}

// ---------- đối tượng ----------
async function pagePartners(m, live) {
  await loadLookups();
  if (!live()) return;
  const f = { q: "", kind: "" };
  const list = h("div");
  const load = async () => {
    const qs = new URLSearchParams();
    if (f.q) qs.set("q", f.q);
    if (f.kind) qs.set("kind", f.kind);
    const rows = await api("GET", "/api/partners?" + qs);
    if (!live()) return;
    list.replaceChildren(rows.length ? tbl(["Mã", "Tên", "Loại", "Mã số thuế", "Địa chỉ", "Điện thoại", "", ""],
      rows.map((r) => ({ cells: [r.code, r.name, KIND_LABEL[r.kind], r.tax_code, r.address, r.phone,
        r.active ? "" : h("span", { class: "badge off" }, "Ngừng dùng"),
        can("accountant") ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => partnerForm(r, async () => { await loadLookups(); load(); }) }, "Sửa"))] : ""] })))
      : h("div", { class: "empty" }, "Chưa có đối tượng nào."));
  };
  setPage("Khách hàng, nhà cung cấp", can("accountant") ? h("button", { class: "btn primary", onclick: () => partnerForm(null, async () => { await loadLookups(); load(); }) }, "Thêm mới") : null,
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Tìm kiếm", h("input", { type: "text", maxlength: 100, placeholder: "Mã, tên, mã số thuế", onchange: (e) => { f.q = e.target.value.trim(); load(); } }), null, "grow"),
      field("Loại", h("select", { onchange: (e) => { f.kind = e.target.value; load(); } }, h("option", { value: "" }, "Tất cả"),
        Object.entries(KIND_LABEL).map(([k, v]) => h("option", { value: k }, v))))), list));
  await load();
}
function partnerForm(r, done) {
  const f = {
    code: h("input", { type: "text", maxlength: 20, value: r ? r.code : "", disabled: !!r, placeholder: "Để trống để tự sinh mã" }),
    name: h("input", { type: "text", maxlength: 200, value: r ? r.name : "" }),
    kind: h("select", null, Object.entries(KIND_LABEL).map(([k, v]) => h("option", { value: k }, v))),
    tax: h("input", { type: "text", maxlength: 14, value: r ? r.tax_code : "" }),
    addr: h("input", { type: "text", maxlength: 300, value: r ? r.address : "" }),
    phone: h("input", { type: "text", maxlength: 30, value: r ? r.phone : "" }),
    active: h("input", { type: "checkbox", checked: r ? !!r.active : true }),
  };
  if (r) f.kind.value = r.kind;
  const err = errBox();
  const mod = modal(r ? "Sửa đối tượng " + r.code : "Thêm đối tượng", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const body = { code: f.code.value.trim(), name: f.name.value, kind: f.kind.value, tax_code: f.tax.value.trim(), address: f.addr.value,
      phone: f.phone.value, active: f.active.checked };
    try {
      if (r) await api("PUT", "/api/partners/" + r.id, body); else await api("POST", "/api/partners", body);
      mod.close(); toast("Đã lưu đối tượng"); done();
    } catch (ex) { showErr(err, ex); }
  } }, h("div", { class: "form-grid" }, field("Mã", f.code), field("Tên", f.name, null, "span2"), field("Loại", f.kind), field("Mã số thuế", f.tax),
    field("Địa chỉ", f.addr, null, "span2"), field("Điện thoại", f.phone),
    r ? h("label", { class: "f" }, h("span", null, f.active, " Đang sử dụng")) : null), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}

// ---------- báo cáo ----------
async function downloadCsv(path) {
  const res = await api("GET", path, null, true);
  if (!res.ok) { let msg = "Không xuất được tệp"; try { msg = (await res.json()).error || msg; } catch (e) { /* bỏ qua */ } throw new Error(msg); }
  const blob = await res.blob();
  const mm = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
  const a = h("a", { href: URL.createObjectURL(blob), download: mm ? mm[1] : "bao-cao.csv" });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

const REPORT_TITLE = { journal: "Sổ nhật ký chung", ledger: "Sổ cái, sổ chi tiết tài khoản", trial: "Bảng cân đối số phát sinh", partners: "Tổng hợp công nợ theo đối tượng" };
async function pageReport(m, live) {
  const kind = m[1];
  await loadLookups();
  if (!live()) return;
  const f = { from: yearStart(), to: todayISO(), account: kind === "partners" ? "131" : "111", branch: "" };
  const out = h("div");
  const params = () => {
    const q = new URLSearchParams({ from: f.from, to: f.to });
    if (f.branch) q.set("branch", f.branch);
    if (kind === "ledger" || kind === "partners") q.set("account", f.account);
    return q;
  };
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tải…"));
    let d;
    try { d = await api("GET", `/api/reports/${kind}?` + params()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    fill(out, h("div", { class: "hint", style: null }, "Đơn vị tính: đồng. Chỉ gồm chứng từ đã ghi sổ."), renderReport(kind, d));
  };
  const accIn = h("input", { type: "text", list: "dl-acc-all", maxlength: 10, value: f.account, onchange: (e) => { f.account = e.target.value.trim(); run(); } });
  setPage(REPORT_TITLE[kind],
    h("button", { class: "btn", onclick: async () => { try { await downloadCsv(`/api/reports/${kind}?` + params() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
      field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } })),
      kind === "ledger" || kind === "partners" ? field("Tài khoản", accIn) : null,
      S.branches && S.branches.length ? field("Chi nhánh", h("select", { onchange: (e) => { f.branch = e.target.value; run(); } },
        h("option", { value: "" }, "Toàn doanh nghiệp"), S.branches.map((b) => h("option", { value: b.code }, `${b.code} - ${b.name}`)))) : null), out));
  await run();
}
function renderReport(kind, d) {
  const N = (v) => [fmt(v), "num"];
  if (kind === "trial") {
    if (!d.rows.length) return h("div", { class: "empty" }, "Không có số liệu trong kỳ.");
    const rows = d.rows.map((r) => ({ cls: r.postable ? "" : "parent",
      cells: [[" ".repeat((r.level - 1) * 3) + r.code, "code"], r.name, N(r.open_d), N(r.open_c), N(r.pd), N(r.pc), N(r.close_d), N(r.close_c)] }));
    const t = d.totals;
    rows.push({ cls: "total", cells: ["", "Tổng cộng", N(t.open_d), N(t.open_c), N(t.pd), N(t.pc), N(t.close_d), N(t.close_c)] });
    return h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", { rowspan: 2 }, "Mã TK"), h("th", { rowspan: 2 }, "Tên tài khoản"), h("th", { colspan: 2, class: "c" }, "Dư đầu kỳ"),
        h("th", { colspan: 2, class: "c" }, "Phát sinh trong kỳ"), h("th", { colspan: 2, class: "c" }, "Dư cuối kỳ")),
        h("tr", null, ["Nợ", "Có", "Nợ", "Có", "Nợ", "Có"].map((x) => h("th", { class: "num" }, x)))),
      h("tbody", null, rows.map((r) => h("tr", { class: r.cls }, r.cells.map((c) => (Array.isArray(c) ? h("td", { class: c[1] }, c[0]) : h("td", null, c))))))));
  }
  if (kind === "partners") {
    if (!d.rows.length) return h("div", { class: "empty" }, "Không có công nợ trong kỳ.");
    const rows = d.rows.map((r) => ({ cells: [r.code, r.name, N(r.open_d), N(r.open_c), N(r.pd), N(r.pc), N(r.close_d), N(r.close_c)] }));
    const t = d.totals;
    rows.push({ cls: "total", cells: ["", "Tổng cộng", N(t.open_d), N(t.open_c), N(t.pd), N(t.pc), N(t.close_d), N(t.close_c)] });
    return tbl(["Mã", "Tên đối tượng", ["Dư đầu kỳ Nợ", "num"], ["Dư đầu kỳ Có", "num"], ["Phát sinh Nợ", "num"], ["Phát sinh Có", "num"], ["Dư cuối kỳ Nợ", "num"], ["Dư cuối kỳ Có", "num"]], rows);
  }
  if (kind === "ledger") {
    // 10 cột: Ngày, Số CT, Diễn giải, TK, TK đối ứng, Đối tượng, Nợ, Có, Dư Nợ, Dư Có
    const rows = [{ cls: "total", cells: ["", "", "Số dư đầu kỳ", "", "", "", "", "", N(d.open_d), N(d.open_c)] }];
    d.rows.forEach((r) => rows.push({ cells: [fd(r.date), r.no, r.description, r.account, r.contra, r.partner, N(r.debit), N(r.credit), N(r.bal_d), N(r.bal_c)] }));
    rows.push({ cls: "total", cells: ["", "", "Cộng phát sinh", "", "", "", N(d.total_d), N(d.total_c), "", ""] });
    rows.push({ cls: "total", cells: ["", "", "Số dư cuối kỳ", "", "", "", "", "", N(d.close_d), N(d.close_c)] });
    return h("div", null, h("p", { class: "muted", style: null }, `Tài khoản ${d.account.code} - ${d.account.name}`),
      tbl(["Ngày", "Số chứng từ", "Diễn giải", "TK", "TK đối ứng", "Đối tượng", ["Nợ", "num"], ["Có", "num"], ["Dư Nợ", "num"], ["Dư Có", "num"]], rows),
      d.truncated ? h("div", { class: "note" }, "Kết quả bị cắt ở 20.000 dòng. Hãy thu hẹp kỳ báo cáo.") : null);
  }
  const rows = d.rows.map((r) => ({ cells: [fd(r.date), r.no, r.description, r.account_code, r.account_name, N(r.debit), N(r.credit)] }));
  rows.push({ cls: "total", cells: ["", "", "Tổng cộng", "", "", N(d.total_d), N(d.total_c)] });
  return h("div", null, rows.length > 1 ? tbl(["Ngày", "Số chứng từ", "Diễn giải", "TK", "Tên tài khoản", ["Nợ", "num"], ["Có", "num"]], rows)
    : h("div", { class: "empty" }, "Không có bút toán trong kỳ."),
    d.truncated ? h("div", { class: "note" }, "Kết quả bị cắt ở 20.000 dòng. Hãy thu hẹp kỳ báo cáo.") : null);
}

// ---------- hàng hóa, kho ----------
async function pageItems(m, live) {
  await loadLookups();
  if (!live()) return;
  const f = { q: "" };
  const list = h("div");
  const load = async () => {
    const qs = new URLSearchParams(f.q ? { q: f.q } : {});
    const rows = await api("GET", "/api/items?" + qs);
    if (!live()) return;
    list.replaceChildren(rows.length ? tbl(["Mã hàng", "Tên hàng", "ĐVT", "TK kho", "", ""],
      rows.map((r) => ({ cells: [r.code, r.name, r.unit, r.inv_account, r.active ? "" : h("span", { class: "badge off" }, "Ngừng dùng"),
        can("accountant") ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => itemForm(r, async () => { await loadLookups(); load(); }) }, "Sửa"))] : ""] })))
      : h("div", { class: "empty" }, "Chưa có hàng hóa, vật tư nào."));
  };
  setPage("Hàng hóa, vật tư", can("accountant") ? h("button", { class: "btn primary", onclick: () => itemForm(null, async () => { await loadLookups(); load(); }) }, "Thêm mới") : null,
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Tìm kiếm", h("input", { type: "text", maxlength: 100, placeholder: "Mã hoặc tên hàng", onchange: (e) => { f.q = e.target.value.trim(); load(); } }), null, "grow")), list));
  await load();
}
function itemForm(r, done) {
  const f = {
    code: h("input", { type: "text", maxlength: 20, value: r ? r.code : "", disabled: !!r, placeholder: "Để trống để tự sinh mã" }),
    name: h("input", { type: "text", maxlength: 200, value: r ? r.name : "" }),
    unit: h("input", { type: "text", maxlength: 20, value: r ? r.unit : "" }),
    acct: h("input", { type: "text", list: "dl-acc", maxlength: 10, value: r ? r.inv_account : "156" }),
    active: h("input", { type: "checkbox", checked: r ? !!r.active : true }),
  };
  const err = errBox();
  const mod = modal(r ? "Sửa hàng " + r.code : "Thêm hàng hóa, vật tư", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const body = { code: f.code.value.trim(), name: f.name.value, unit: f.unit.value, inv_account: f.acct.value.trim(), active: f.active.checked };
    try { if (r) await api("PUT", "/api/items/" + r.id, body); else await api("POST", "/api/items", body); mod.close(); toast("Đã lưu hàng hóa"); done(); }
    catch (ex) { showErr(err, ex); }
  } }, h("div", { class: "form-grid" }, field("Mã hàng", f.code), field("Tên hàng", f.name, null, "span2"), field("Đơn vị tính", f.unit),
    field("Tài khoản kho", f.acct, "152, 153, 155 hoặc 156 (tài khoản chi tiết)"),
    r ? h("label", { class: "f" }, h("span", null, f.active, " Đang sử dụng")) : null), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}

const qtyFmt = new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 3 });
async function pageInventory(m, live) {
  const y = new Date().getFullYear(), mo = pad(new Date().getMonth() + 1);
  const f = { from: `${y}-01`, to: `${y}-${mo}` };
  const out = h("div");
  const p = () => new URLSearchParams({ from_month: f.from, to_month: f.to });
  const N = (v) => [v ? money(v) : "", "num"];
  const Q = (v) => [v ? qtyFmt.format(v) : "", "num"];
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tính…"));
    let d;
    try { d = await api("GET", "/api/inventory/summary?" + p()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const rows = d.rows.map((r) => ({ cells: [r.code, r.name, r.unit, Q(r.open_q), N(r.open_v), Q(r.in_q), N(r.in_v), Q(r.out_q), N(r.out_v), Q(r.close_q), N(r.close_v)] }));
    const t = d.totals;
    rows.push({ cls: "total", cells: ["", "Tổng cộng", "", "", N(t.open_v), "", N(t.in_v), "", N(t.out_v), "", N(t.close_v)] });
    fill(out, 
      d.negative.length ? h("div", { class: "err" }, "Xuất quá số lượng tồn kho: " + d.negative.join("; ") + ". Cần sửa chứng từ trước khi tính giá xuất.") : null,
      ...d.pending.map((x) => h("div", { class: "note" }, `Tháng ${x.month.slice(5)}/${x.month.slice(0, 4)}: giá vốn tính ra ${money(x.computed)} đ, đã ghi sổ ${money(x.posted)} đ. Bấm "Tính giá xuất và lập chứng từ giá vốn".`)),
      ...d.gl_check.map((g) => h("div", { class: g.diff === 0 ? "note ok" : "err" },
        `TK ${g.account}: giá trị tồn kho ${money(g.stock_value)} đ, số dư sổ cái ${money(g.gl_balance)} đ` + (g.diff === 0 ? ". Khớp." : `. Lệch ${money(g.diff)} đ.`))),
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Giá xuất theo bình quân gia quyền cuối kỳ (tháng). Chỉ gồm chứng từ đã ghi sổ."),
      rows.length > 1 ? tbl(["Mã hàng", "Tên hàng", "ĐVT", ["Tồn đầu SL", "num"], ["Tồn đầu GT", "num"], ["Nhập SL", "num"], ["Nhập GT", "num"], ["Xuất SL", "num"], ["Xuất GT", "num"], ["Tồn cuối SL", "num"], ["Tồn cuối GT", "num"]], rows)
        : h("div", { class: "empty" }, "Chưa có phát sinh nhập xuất kho trong kỳ. Hãy nhập mã hàng và số lượng trên chứng từ mua hàng, bán hàng hoặc số dư đầu kỳ."));
  };
  const costing = h("button", { class: "btn primary", onclick: async () => {
    if (!(await confirmBox(`Tính giá xuất kho từ tháng ${f.from} đến tháng ${f.to} và lập chứng từ giá vốn (Nợ 632, Có TK kho)? Chứng từ giá vốn cũ của các tháng này sẽ được thay.`, "Tính giá xuất"))) return;
    try { const r = await api("POST", "/api/inventory/costing", { from_month: f.from, to_month: f.to });
      toast(r.months.length ? `Đã lập ${r.months.length} chứng từ giá vốn` : "Không có giá vốn phát sinh"); run(); }
    catch (e) { toast(e.message, true); } } }, "Tính giá xuất và lập chứng từ giá vốn");
  setPage("Tính giá xuất và nhập xuất tồn", h("div", { class: "actions" },
    h("button", { class: "btn", onclick: async () => { try { await downloadCsv("/api/inventory/summary?" + p() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    can("accountant") ? costing : null),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Từ tháng", h("input", { type: "month", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
      field("Đến tháng", h("input", { type: "month", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } }))), out));
  await run();
}

// ---------- tài sản cố định ----------
async function pageAssets(m, live) {
  await loadLookups();
  if (!live()) return;
  const f = { month: todayISO().slice(0, 7) };
  const out = h("div");
  const mfmt = (s) => (s ? `${s.slice(5)}/${s.slice(0, 4)}` : "");
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tính…"));
    let d;
    try { d = await api("GET", "/api/assets?month=" + f.month); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const N = (v) => [v ? money(v) : "", "num"];
    const rows = d.rows.map((r) => ({ cls: r.disposed ? "muted" : "", cells: [r.code, r.name, mfmt(r.start_month), [String(r.life_months), "num"], N(r.cost), N(r.month_dep), N(r.accumulated), N(r.remaining),
      r.disposed ? h("span", { class: "badge off" }, "Đã thanh lý " + mfmt(r.disposed_month)) : "",
      can("accountant") ? [h("div", { class: "row-actions" }, h("button", { class: "btn small", onclick: () => assetForm(r, run) }, "Sửa"))] : ""] }));
    const t = d.totals;
    rows.push({ cls: "total", cells: ["", "Tổng cộng (không gồm tài sản đã thanh lý)", "", "", N(t.cost), N(t.month_dep), N(t.accumulated), N(t.remaining), "", ""] });
    fill(out, 
      ...d.gl_check.map((g) => h("div", { class: g.diff === 0 ? "note ok" : "err" },
        `${g.kind} TK ${g.account}: sổ tài sản ${money(g.register)} đ, sổ cái ${money(g.gl_balance)} đ` + (g.diff === 0 ? ". Khớp." : `. Lệch ${money(g.diff)} đ (kiểm tra chứng từ mua tài sản, số dư đầu kỳ, khấu hao đã lập).`))),
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Khấu hao đường thẳng theo tháng."),
      d.rows.length ? tbl(["Mã", "Tên tài sản", "Bắt đầu", ["Số tháng", "num"], ["Nguyên giá", "num"], ["Khấu hao tháng", "num"], ["Hao mòn lũy kế", "num"], ["Giá trị còn lại", "num"], "", ""], rows)
        : h("div", { class: "empty" }, "Chưa có tài sản cố định. Bấm Thêm tài sản để khai báo."));
  };
  const dep = h("button", { class: "btn", onclick: () => depForm(f.month, run) }, "Lập chứng từ khấu hao");
  setPage("Tài sản cố định và khấu hao", can("accountant") ? h("div", { class: "actions" }, dep, h("button", { class: "btn primary", onclick: () => assetForm(null, run) }, "Thêm tài sản")) : null,
    h("div", { class: "note" }, "Mua tài sản và số dư đầu kỳ vẫn hạch toán bằng chứng từ thường (Nợ TK 211, 213). Sổ này chỉ tính khấu hao và đối chiếu với sổ cái. Bút toán thanh lý tài sản lập bằng chứng từ nghiệp vụ khác."),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Số liệu đến hết tháng", h("input", { type: "month", value: f.month, onchange: (e) => { f.month = e.target.value; run(); } }))), out));
  await run();
}
function depForm(month, done) {
  const from = h("input", { type: "month", value: month }), to = h("input", { type: "month", value: month });
  const err = errBox();
  const mod = modal("Lập chứng từ khấu hao", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    try { const r = await api("POST", "/api/assets/depreciation", { from_month: from.value, to_month: to.value });
      mod.close(); toast(r.months.length ? `Đã lập ${r.months.length} chứng từ khấu hao` : "Không có khấu hao phát sinh"); done(); }
    catch (ex) { showErr(err, ex); }
  } }, h("p", null, "Mỗi tháng lập một chứng từ (Nợ chi phí, Có TK 214). Lập lại cho tháng đã lập sẽ thay chứng từ cũ."),
    h("div", { class: "form-grid" }, field("Từ tháng", from), field("Đến tháng", to)), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lập chứng từ"))));
}
function assetForm(r, done) {
  const f = {
    code: h("input", { type: "text", maxlength: 20, value: r ? r.code : "", disabled: !!r }),
    name: h("input", { type: "text", maxlength: 200, value: r ? r.name : "" }),
    cost: h("input", { type: "text", inputmode: "numeric", class: "num", value: r ? nf.format(r.cost) : "" }),
    salvage: h("input", { type: "text", inputmode: "numeric", class: "num", value: r && r.salvage ? nf.format(r.salvage) : "" }),
    life: h("input", { type: "text", inputmode: "numeric", value: r ? r.life_months : "" }),
    start: h("input", { type: "month", value: r ? r.start_month : todayISO().slice(0, 7) }),
    disposed: h("input", { type: "month", value: r && r.disposed_month ? r.disposed_month : "" }),
    asset: h("input", { type: "text", list: "dl-acc", maxlength: 10, value: r ? r.asset_account : "211" }),
    accum: h("input", { type: "text", list: "dl-acc", maxlength: 10, value: r ? r.accum_account : "2141" }),
    expense: h("input", { type: "text", list: "dl-acc", maxlength: 10, value: r ? r.expense_account : "6424" }),
  };
  const err = errBox();
  const mod = modal(r ? "Sửa tài sản " + r.code : "Thêm tài sản cố định", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    const body = { code: f.code.value.trim(), name: f.name.value, cost: pm(f.cost.value), salvage: pm(f.salvage.value), life_months: pm(f.life.value),
      start_month: f.start.value, disposed_month: f.disposed.value || null, asset_account: f.asset.value.trim(), accum_account: f.accum.value.trim(),
      expense_account: f.expense.value.trim() };
    try { if (r) await api("PUT", "/api/assets/" + r.id, body); else await api("POST", "/api/assets", body); mod.close(); toast("Đã lưu tài sản"); done(); }
    catch (ex) { showErr(err, ex); }
  } }, h("div", { class: "form-grid" }, field("Mã tài sản", f.code), field("Tên tài sản", f.name, null, "span2"), field("Nguyên giá (đ)", f.cost),
    field("Giá trị thanh lý ước tính (đ)", f.salvage), field("Số tháng sử dụng", f.life), field("Tháng bắt đầu khấu hao", f.start),
    field("Tháng thanh lý", f.disposed, "Để trống nếu còn sử dụng; khấu hao dừng từ tháng này"),
    field("TK nguyên giá", f.asset), field("TK hao mòn", f.accum), field("TK chi phí khấu hao", f.expense, "Ví dụ 6274, 6414, 6424")), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}

// ---------- kết chuyển cuối kỳ ----------
async function pageClosing(m, live) {
  const f = { from: yearStart(), to: todayISO() };
  const out = h("div");
  const body = () => ({ from: f.from, to: f.to });
  const preview = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tính…"));
    let d;
    try { d = await api("GET", "/api/closing/preview?" + new URLSearchParams(body())); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const skipped = (d.skipped || []).length ? h("div", { class: "note" }, "Chi phí sản xuất chưa kết chuyển giá thành (hệ thống chưa tính giá thành sản phẩm, nên không kết chuyển sang TK 911): " +
      d.skipped.map((s) => `${s.code} (${money(s.net)} đ)`).join("; ")) : null;
    if (!d.lines.length) { fill(out, skipped, h("div", { class: "empty" }, "Không có số phát sinh doanh thu, chi phí cần kết chuyển trong kỳ này.")); return; }
    fill(out, 
      skipped,
      h("div", { class: "hint" }, "Chỉ gồm chứng từ đã ghi sổ, bỏ qua các dòng đã đối ứng với TK 911. Đơn vị tính: đồng."),
      tbl(["Diễn giải", "TK Nợ", "TK Có", ["Số tiền", "num"]], d.lines.map((l) => ({ cells: [l.description, l.debit_account, l.credit_account, [money(l.amount), "num"]] }))),
      h("p", null, d.profit >= 0 ? "Lãi của kỳ: " : "Lỗ của kỳ: ", h("b", null, money(Math.abs(d.profit)) + " đ")),
      h("div", { class: "btn-row" }, h("button", { class: "btn primary", onclick: async () => {
        if (!(await confirmBox(`Lập chứng từ kết chuyển kỳ ${fd(f.from)} đến ${fd(f.to)}? Nếu kỳ này đã kết chuyển trước đó, chứng từ cũ sẽ được thay thế.`, "Lập chứng từ"))) return;
        try { const r = await api("POST", "/api/closing", body()); toast("Đã lập chứng từ kết chuyển" + (r.replaced ? " (thay chứng từ cũ)" : "")); preview(); }
        catch (e) { toast(e.message, true); } } }, "Lập chứng từ kết chuyển")));
  };
  setPage("Kết chuyển cuối kỳ", h("a", { class: "btn", href: "#/v/closing" }, "Xem chứng từ kết chuyển"),
    h("div", { class: "note" }, "Kết chuyển tài khoản loại 5, 6, 7, 8 sang TK 911, rồi lãi (lỗ) sang TK 4212 (Lợi nhuận sau thuế chưa phân phối năm nay). Nên làm sau khi đã ghi sổ đủ chứng từ của kỳ và trước khi khóa sổ."),
    h("section", { class: "panel" }, h("div", { class: "filters" },
      field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; preview(); } })),
      field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; preview(); } }))), out));
  await preview();
}

// ---------- báo cáo tài chính ----------
const FS_TITLE = { b01: "Báo cáo tình hình tài chính (Mẫu B01-DN)", b02: "Báo cáo kết quả hoạt động kinh doanh (Mẫu B02-DN)",
  b03: "Báo cáo lưu chuyển tiền tệ (Mẫu B03-DN, phương pháp trực tiếp)" };
async function pageStatement(m, live) {
  const kind = m[1];
  const f = { as_of: todayISO(), from: yearStart(), to: todayISO(), branch: "" };
  const out = h("div");
  const params = () => { const q = new URLSearchParams(kind === "b01" ? { as_of: f.as_of } : { from: f.from, to: f.to }); if (f.branch) q.set("branch", f.branch); return q; };
  const num = (v) => (v === null || v === undefined ? "" : v < 0 ? "(" + nf.format(-v) + ")" : v === 0 ? "-" : nf.format(v));
  const run = async () => {
    fill(out, h("div", { class: "empty" }, "Đang tính…"));
    let d;
    try { d = await api("GET", `/api/statements/${kind}?` + params()); } catch (e) { fill(out, h("div", { class: "err" }, e.message)); return; }
    if (!live()) return;
    const c1 = kind === "b01" ? `Số cuối kỳ (${fd(d.as_of)})` : `Kỳ này (${fd(d.from)} - ${fd(d.to)})`;
    const c2 = kind === "b01" ? `Số đầu năm (${fd(d.prev_as_of)})` : `Kỳ trước (${fd(d.prev_from)} - ${fd(d.prev_to)})`;
    const rows = d.rows.map((r) => ({ cls: r.bold ? "parent" : "", cells: [r.code, [h("span", { class: "indent" + Math.min(r.level, 4) }, r.name), ""], [num(r.cur), "num"], [num(r.prev), "num"]] }));
    fill(out, 
      d.basis ? h("div", { class: "note" }, d.basis) : null,
      ...d.checks.map((c) => h("div", { class: c.ok ? "note ok" : "err" }, (c.ok ? "Đạt: " : "Không đạt: ") + c.message)),
      d.unmapped.length ? h("div", { class: "err" }, "Tài khoản có số dư nhưng chưa nằm trong chỉ tiêu nào của mẫu: " +
        d.unmapped.map((u) => `${u.code} (${money(u.net)} đ)`).join("; ")) : null,
      ...[...new Set(d.warnings)].map((w) => h("div", { class: "note" }, w)),
      d.unsupported && d.unsupported.length ? h("details", { class: "note" },
        h("summary", null, `Có ${d.unsupported.length} chỉ tiêu chưa có số liệu trong hệ thống (luôn hiển thị bằng 0)`),
        h("ul", null, d.unsupported.map((u) => h("li", null, h("b", null, u.code + " "), u.name + ": " + u.reason)))) : null,
      h("div", { class: "hint" }, "Đơn vị tính: đồng. Chỉ gồm chứng từ đã ghi sổ. Số âm đặt trong ngoặc đơn."),
      tbl(["Mã số", "Chỉ tiêu", [c1, "num"], [c2, "num"]], rows, "fs"));
  };
  const filters = kind === "b01"
    ? [field("Số liệu tại ngày", h("input", { type: "date", value: f.as_of, onchange: (e) => { f.as_of = e.target.value; run(); } }))]
    : [field("Từ ngày", h("input", { type: "date", value: f.from, onchange: (e) => { f.from = e.target.value; run(); } })),
       field("Đến ngày", h("input", { type: "date", value: f.to, onchange: (e) => { f.to = e.target.value; run(); } }))];
  if (S.branches && S.branches.length) {
    filters.push(field("Chi nhánh", h("select", { onchange: (e) => { f.branch = e.target.value; run(); } }, h("option", { value: "" }, "Toàn doanh nghiệp"),
      S.branches.map((b) => h("option", { value: b.code }, `${b.code} - ${b.name}`)))));
  }
  setPage(FS_TITLE[kind],
    h("button", { class: "btn", onclick: async () => { try { await downloadCsv(`/api/statements/${kind}?` + params() + "&format=csv"); } catch (e) { toast(e.message, true); } } }, "Xuất CSV"),
    h("div", { class: "note" }, "Bản lập từ sổ cái để quản trị nội bộ, chưa kiểm toán và chưa thay thế báo cáo nộp cơ quan nhà nước."),
    h("section", { class: "panel" }, h("div", { class: "filters" }, filters), out));
  await run();
}

// ---------- cài đặt ----------
async function pageSettings(m, live) {
  S.me = await api("GET", "/api/settings");
  await loadLookups();
  if (!live()) return;
  const s = S.me.settings, t = S.me.tenant, own = can("owner");
  const f = {
    name: h("input", { type: "text", maxlength: 200, value: t.name, disabled: !own }),
    tax: h("input", { type: "text", maxlength: 14, value: t.tax_code, disabled: !own }),
    addr: h("input", { type: "text", maxlength: 300, value: t.address, disabled: !own }),
    lock: h("input", { type: "date", value: s.lock_date, disabled: !own }),
    vat: h("input", { type: "text", value: s.vat_rates, disabled: !own }),
    vat8: h("input", { type: "date", value: s.vat8_until, disabled: !own }),
    eps1: h("input", { type: "text", inputmode: "numeric", value: s.eps_weighted_shares, disabled: !own }),
    eps2: h("input", { type: "text", inputmode: "numeric", value: s.eps_dilutive_shares, disabled: !own }),
    eps3: h("input", { type: "text", inputmode: "numeric", value: s.eps_bonus_fund, disabled: !own }),
  };
  const accIn = (k, label) => { const i = h("input", { type: "text", list: "dl-acc", maxlength: 10, value: s[k], disabled: !own }); f[k] = i; return field(label, i); };
  const err = errBox();
  const unlockBox = h("section", { class: "panel panel-pad stack" });
  const loadUnlock = async () => {
    if (!own) return;
    let d;
    try { d = await api("GET", "/api/settings/unlock-requests"); } catch (e) { fill(unlockBox, h("div", { class: "err" }, e.message)); return; }
    const reason = h("input", { type: "text", maxlength: 300, placeholder: "Nêu lý do (ít nhất 10 ký tự)" });
    const newDate = h("input", { type: "date", max: d.lock_date || undefined });
    const pw = h("input", { type: "password", autocomplete: "current-password" });
    const uerr = errBox();
    const act = (r, what, label, needPw) => h("button", { class: "btn small", onclick: async () => {
      uerr.hidden = true;
      try { await api("POST", `/api/settings/unlock-request/${r.id}/${what}`, needPw ? { password: pw.value } : {}); toast("Đã xử lý yêu cầu");
        S.me = await api("GET", "/api/settings"); await loadUnlock(); } catch (e) { showErr(uerr, e); }
    } }, label);
    fill(unlockBox, h("h2", null, "Yêu cầu mở khóa sổ"),
      d.lock_date ? h("p", null, `Đang khóa sổ đến hết ngày ${fd(d.lock_date)}. ` + (d.owners >= 2
        ? "Doanh nghiệp có từ hai quản trị: yêu cầu cần một quản trị khác phê duyệt trong 24 giờ."
        : "Doanh nghiệp chỉ có một quản trị: mở khóa thực hiện ngay sau khi nhập lại mật khẩu và nêu lý do, đều được ghi vào nhật ký.")) : h("p", null, "Chưa khóa sổ."),
      d.lock_date ? h("div", { class: "form-grid" }, field("Ngày khóa mới (để trống: mở hoàn toàn)", newDate), field("Lý do", reason, null, "span2"),
        field("Mật khẩu của bạn", pw)) : null,
      d.lock_date ? h("div", { class: "btn-row" }, h("button", { class: "btn danger", onclick: async () => {
        uerr.hidden = true;
        try { const r = await api("POST", "/api/settings/unlock-request", { new_lock_date: newDate.value, reason: reason.value, password: pw.value });
          toast(r.status === "approved" ? "Đã mở khóa sổ" : "Đã gửi yêu cầu, chờ quản trị khác phê duyệt"); S.me = await api("GET", "/api/settings"); await loadUnlock();
        } catch (e) { showErr(uerr, e); }
      } }, "Gửi yêu cầu mở khóa")) : null, uerr,
      d.requests.length ? tbl(["Thời gian", "Người lập", "Từ ngày khóa", "Sang", "Lý do", "Trạng thái", ""], d.requests.map((r) => ({ cells: [
        r.created_at.replace("T", " "), r.requester, r.old_lock_date ? fd(r.old_lock_date) : "", r.new_lock_date ? fd(r.new_lock_date) : "Mở hoàn toàn", r.reason,
        { pending: "Chờ phê duyệt", approved: "Đã duyệt", rejected: "Từ chối", cancelled: "Đã hủy" }[r.status] + (r.decider ? " (" + r.decider + ")" : ""),
        r.status === "pending" ? [h("div", { class: "row-actions" }, r.requested_by === S.me.user.id ? act(r, "cancel", "Hủy", false)
          : [act(r, "approve", "Phê duyệt", true), act(r, "reject", "Từ chối", false)])] : ""] }))) : null);
  };
  setPage("Cài đặt", null,
    h("div", { class: "note" }, "Thuế suất GTGT là dữ liệu cấu hình, hệ thống không tự suy đoán. Cần đối chiếu quy định hiện hành (Luật Thuế GTGT số 48/2024/QH15; Nghị quyết 204/2025/QH15 giảm 2 % đối với nhóm hàng hóa, dịch vụ đủ điều kiện, thời hạn đến hết 31/12/2026) trước khi bật hoặc tắt mức thuế suất."),
    h("form", { class: "panel panel-pad stack", onsubmit: async (e) => {
      e.preventDefault(); err.hidden = true;
      const settings = { lock_date: f.lock.value, vat_rates: f.vat.value, vat8_until: f.vat8.value || "2026-12-31", eps_weighted_shares: f.eps1.value.trim() || "0",
        eps_dilutive_shares: f.eps2.value.trim() || "0", eps_bonus_fund: f.eps3.value.trim() || "0" };
      for (const k of ["cash_account", "bank_account", "receivable", "payable", "vat_in", "vat_out"]) settings[k] = f[k].value.trim();
      try { S.me = await api("PUT", "/api/settings", { tenant: { name: f.name.value, tax_code: f.tax.value.trim(), address: f.addr.value }, settings });
        toast("Đã lưu cài đặt"); startShell(); } catch (ex) { showErr(err, ex); }
    } },
      h("h2", null, "Thông tin doanh nghiệp"),
      h("div", { class: "form-grid" }, field("Tên doanh nghiệp", f.name, null, "span2"), field("Mã số thuế", f.tax), field("Địa chỉ", f.addr, null, "span2")),
      h("h2", null, "Tài khoản mặc định"),
      h("div", { class: "form-grid" }, accIn("cash_account", "Tiền mặt"), accIn("bank_account", "Tiền gửi ngân hàng"), accIn("receivable", "Phải thu khách hàng"),
        accIn("payable", "Phải trả người bán"), accIn("vat_in", "Thuế GTGT được khấu trừ"), accIn("vat_out", "Thuế GTGT đầu ra")),
      h("h2", null, "Thuế suất và khóa sổ"),
      h("div", { class: "form-grid" }, field("Các mức thuế suất GTGT cho phép (%)", f.vat, "Cách nhau bằng dấu phẩy, ví dụ 0,5,8,10"),
        field("Thuế suất 8 % áp dụng đến hết ngày", f.vat8, "Mặc định 31/12/2026 theo Nghị quyết 204/2025/QH15; chứng từ ngày sau đó dùng 8 % bị từ chối. Chỉ đổi khi đã có văn bản gia hạn."),
        field("Khóa sổ đến hết ngày", f.lock, "Không sửa, ghi, xóa chứng từ có ngày từ mốc này trở về trước. Ở đây chỉ được dời ngày khóa lên sau; mở khóa hoặc lùi ngày làm ở mục \"Yêu cầu mở khóa sổ\" bên dưới.")),
      h("h2", null, "Lãi trên cổ phiếu (chỉ công ty cổ phần)"),
      h("div", { class: "form-grid" }, field("Số cổ phiếu phổ thông bình quân gia quyền", f.eps1, "0 nếu không áp dụng"),
        field("Số cổ phiếu dự kiến phát hành thêm", f.eps2, "Để tính lãi suy giảm"),
        field("Số ước tính trích quỹ khen thưởng, phúc lợi (đ)", f.eps3, "Trừ vào lợi nhuận sau thuế khi tính lãi cơ bản")), err,
      own ? h("div", { class: "btn-row" }, h("button", { class: "btn primary", type: "submit" }, "Lưu cài đặt")) : h("p", { class: "muted" }, "Chỉ tài khoản Quản trị được thay đổi cài đặt.")),
    own ? unlockBox : null);
  loadUnlock();
}

// ---------- người dùng ----------
async function pageUsers(m, live) {
  const load = async () => {
    const users = await api("GET", "/api/users");
    if (!live()) return;
    const me = S.me.user.id;
    const rows = users.map((u) => ({ cells: [u.username, u.full_name, u.email || "", ROLE_LABEL[u.role],
      u.totp_enabled ? h("span", { class: "chip ok" }, "Bật") : h("span", { class: "chip warn" }, "Tắt"),
      u.active ? "Đang dùng" : h("span", { class: "badge off" }, "Đã khóa"),
      u.id === me ? h("span", { class: "muted" }, "Tài khoản của bạn") : [h("div", { class: "row-actions" },
        h("button", { class: "btn small", onclick: () => userForm(u, load) }, "Sửa"))]] }));
    document.getElementById("users-list").replaceChildren(tbl(["Tên đăng nhập", "Họ tên", "Email", "Vai trò", "Xác thực 2 lớp", "Trạng thái", ""], rows));
  };
  setPage("Người dùng", h("button", { class: "btn primary", onclick: () => userForm(null, load) }, "Thêm người dùng"),
    h("div", { class: "note" }, "Người dùng mới nhận mật khẩu tạm và bắt buộc đổi mật khẩu ở lần đăng nhập đầu. Đổi vai trò, khóa tài khoản hoặc đặt lại mật khẩu sẽ đăng xuất mọi phiên của người đó."),
    h("section", { class: "panel", id: "users-list" }));
  await load();
}
function userForm(u, done) {
  const f = {
    user: h("input", { type: "text", maxlength: 40, value: u ? u.username : "", disabled: !!u, autocomplete: "off" }),
    name: h("input", { type: "text", maxlength: 100, value: u ? u.full_name : "" }),
    email: h("input", { type: "email", maxlength: 254, value: u ? u.email || "" : "", autocomplete: "off" }),
    role: h("select", null, Object.entries(ROLE_LABEL).map(([k, v]) => h("option", { value: k }, v))),
    pw: h("input", { type: "password", autocomplete: "new-password" }),
    active: h("input", { type: "checkbox", checked: u ? !!u.active : true }),
    resetTotp: h("input", { type: "checkbox" }),
    adminPw: h("input", { type: "password", autocomplete: "current-password" }),
  };
  f.role.value = u ? u.role : "accountant";
  const err = errBox();
  const mod = modal(u ? "Sửa người dùng " + u.username : "Thêm người dùng", h("form", { onsubmit: async (e) => {
    e.preventDefault();
    try {
      if (u) await api("PUT", "/api/users/" + u.id, { full_name: f.name.value, email: f.email.value.trim(), role: f.role.value, active: f.active.checked,
        reset_password: f.pw.value || undefined, reset_totp: f.resetTotp.checked || undefined, admin_password: f.adminPw.value || undefined });
      else await api("POST", "/api/users", { username: f.user.value.trim(), full_name: f.name.value, email: f.email.value.trim(), role: f.role.value, password: f.pw.value, admin_password: f.adminPw.value || undefined });
      mod.close(); toast("Đã lưu người dùng"); done();
    } catch (ex) { showErr(err, ex); }
  } }, h("div", { class: "form-grid" }, field("Tên đăng nhập", f.user), field("Họ tên", f.name), field("Email (để đặt lại mật khẩu)", f.email), field("Vai trò", f.role),
    field(u ? "Đặt lại mật khẩu tạm (bỏ trống nếu giữ nguyên)" : "Mật khẩu tạm", f.pw, "Tối thiểu 12 ký tự, ít nhất 3 trong 4 nhóm ký tự"),
    u ? h("label", { class: "f" }, h("span", null, f.active, " Đang sử dụng")) : null,
    u ? h("label", { class: "f" }, h("span", null, f.resetTotp, " Đặt lại xác thực hai lớp")) : null,
    field("Mật khẩu của bạn (bắt buộc khi thêm hoặc sửa tài khoản Quản trị)", f.adminPw, "Tài khoản Quản trị mới sau 24 giờ mới được tính là người phê duyệt mở khóa sổ")), err,
    h("div", { class: "btn-row" }, h("button", { class: "btn", type: "button", onclick: () => mod.close() }, "Hủy"),
      h("button", { class: "btn primary", type: "submit" }, "Lưu"))));
}

// ---------- nhật ký ----------
const ACTION_LABEL = {
  "auth.login": "Đăng nhập", "auth.login_failed": "Đăng nhập sai", "auth.totp_setup": "Tạo khóa xác thực 2 lớp", "auth.password_change": "Đổi mật khẩu", "auth.totp_enable": "Bật xác thực 2 lớp",
  "auth.totp_disable": "Tắt xác thực 2 lớp", "tenant.create": "Tạo doanh nghiệp", "voucher.create": "Tạo chứng từ", "voucher.update": "Sửa chứng từ",
  "voucher.post": "Ghi sổ", "voucher.unpost": "Bỏ ghi sổ", "voucher.delete": "Xóa chứng từ", "account.create": "Thêm tài khoản", "account.update": "Sửa tài khoản",
  "partner.create": "Thêm đối tượng", "partner.update": "Sửa đối tượng", "item.create": "Thêm hàng hóa", "item.update": "Sửa hàng hóa",
  "asset.create": "Thêm tài sản cố định", "asset.update": "Sửa tài sản cố định", "settings.update": "Đổi cài đặt", "user.create": "Thêm người dùng", "user.update": "Sửa người dùng",
  "auth.recovery_used": "Dùng mã khôi phục", "auth.recovery_regenerate": "Tạo lại mã khôi phục", "auth.reset_requested": "Yêu cầu đặt lại mật khẩu",
  "auth.reset_done": "Đặt lại mật khẩu", "settings.unlock": "Mở khóa sổ", "settings.unlock_request": "Yêu cầu mở khóa sổ",
  "tax.cit_adjust": "Điều chỉnh thuế TNDN", "tax.cit_book": "Ghi sổ thuế TNDN", "tax.cit_book_delete": "Hủy ghi sổ thuế TNDN",
  "tax.cit_loss_save": "Lưu lỗ chuyển", "tax.cit_loss_delete": "Xóa lỗ chuyển", "tax.params_update": "Sửa tham số thuế", "tax.vat_adjust": "Điều chỉnh tờ khai GTGT",
  "tax.vat_offset": "Bù trừ thuế GTGT", "tax.vat_offset_delete": "Hủy bù trừ thuế GTGT",
  "costing.object_create": "Thêm đối tượng tập hợp chi phí", "costing.object_update": "Sửa đối tượng tập hợp chi phí", "costing.object_delete": "Xóa đối tượng tập hợp chi phí",
  "costing.save": "Lưu bảng tính giá thành", "costing.post": "Ghi sổ giá thành", "costing.unpost": "Bỏ ghi sổ giá thành",
  "payroll.employee_create": "Thêm người lao động", "payroll.employee_update": "Sửa người lao động", "payroll.sheet_create": "Lập bảng lương",
  "payroll.sheet_update": "Sửa bảng lương", "payroll.sheet_delete": "Xóa bảng lương", "payroll.sheet_post": "Ghi sổ bảng lương", "payroll.sheet_unpost": "Bỏ ghi sổ bảng lương",
  "payroll.param_create": "Thêm tham số lương", "payroll.param_update": "Sửa tham số lương", "payroll.param_delete": "Xóa tham số lương", "payroll.params_seed": "Nạp tham số lương mặc định",
  "einvoice.create": "Lập hóa đơn", "einvoice.update": "Sửa hóa đơn", "einvoice.issue": "Phát hành hóa đơn", "einvoice.cancel": "Hủy hóa đơn", "einvoice.delete": "Xóa hóa đơn",
  "branch.create": "Thêm chi nhánh", "branch.update": "Sửa chi nhánh", "branch.delete": "Xóa chi nhánh",
  "settings.unlock_approve": "Phê duyệt mở khóa sổ", "settings.unlock_reject": "Từ chối mở khóa sổ", "settings.unlock_cancel": "Hủy yêu cầu mở khóa sổ",
};
async function pageAudit(m, live) {
  const rows = await api("GET", "/api/audit?limit=300");
  if (!live()) return;
  const result = h("div");
  const seqIn = h("input", { type: "text", inputmode: "numeric", placeholder: "Số thứ tự mốc đã lưu (tùy chọn)", maxlength: 12 });
  const hashIn = h("input", { type: "text", placeholder: "Mã băm của mốc đã lưu (64 ký tự)", maxlength: 64 });
  const verify = async () => {
    const qs = new URLSearchParams();
    if (seqIn.value.trim()) { qs.set("expect_seq", seqIn.value.trim()); qs.set("expect_hash", hashIn.value.trim().toLowerCase()); }
    try {
      const r = await api("GET", "/api/audit/verify" + (qs.toString() ? "?" + qs : ""));
      fill(result,
        r.ok ? h("div", { class: "note ok" }, `Nhật ký toàn vẹn: đã kiểm ${r.checked} dòng, chuỗi băm khớp.`)
          : h("div", { class: "err" }, (r.reason || "Phát hiện can thiệp vào nhật ký.") + (r.first_bad_id ? ` Dòng mã ${r.first_bad_id} (đã kiểm ${r.checked} dòng trước đó).` : "")),
        r.head ? h("div", { class: "hint" }, `Mốc hiện tại: dòng ${r.head.seq}, mã băm ${r.head.hash}. Hãy lưu hai giá trị này ở nơi ngoài máy chủ; lần sau nhập lại để phát hiện việc bị xóa các dòng cuối.`) : null);
    } catch (e) { toast(e.message, true); }
  };
  setPage("Nhật ký thao tác", h("button", { class: "btn", onclick: verify }, "Kiểm tra toàn vẹn"),
    h("section", { class: "panel" }, h("div", { class: "filters" }, field("Mốc đối chiếu: số thứ tự", seqIn), field("Mốc đối chiếu: mã băm", hashIn, null, "grow"))),
    result, h("section", { class: "panel" }, tbl(["Thời gian", "Người dùng", "Thao tác", "Đối tượng", "Chi tiết"],
      rows.map((r) => ({ cells: [r.at.replace("T", " "), r.username || "", ACTION_LABEL[r.action] || r.action, `${r.entity} ${r.entity_id}`.trim(), r.detail] })))));
}

// ---------- giao diện lập trình cho mô-đun mở rộng (static/modules/*.js được bọc sẵn, xem server._modules_js) ----------
window.KETOAN = { h, fill, sv, add, api, modal, confirmBox, field, errBox, showErr, tbl, setPage, toast, money, fmt, fd, pm, todayISO, yearStart,
  can, loadLookups, accName, partnerCode, itemCode, classOpts, downloadCsv, fxVnd, S, nf };

// ---------- khởi động ----------
async function startChannel() {
  for (;;) {
    try { await window.KetoanChannel.init(); return true; } catch (e) {
      if (e.code === "mode_downgrade" && window.confirm(e.message + "\n\nChỉ chấp nhận nếu quản trị viên xác nhận đã tắt mã hóa tầng ứng dụng. Chấp nhận?")) {
        window.KetoanChannel.acceptOff(); continue;
      }
      if (e.code === "ipk_changed" && window.confirm(e.message + "\n\nDấu vân tay khóa mới: " + e.fp + "\n\nChỉ chấp nhận nếu quản trị viên xác nhận dấu vân tay này. Chấp nhận khóa mới?")) {
        window.KetoanChannel.trust(e.fp); continue;
      }
      showAuth("Không thiết lập được kết nối mã hóa tầng ứng dụng: " + e.message);
      return false;
    }
  }
}

(async function boot() {
  if (window.KetoanChannel && !(await startChannel())) return;
  try {
    S.me = await api("GET", "/api/me");
    await afterLogin();
  } catch (e) {
    S.me = null;
    showAuth();
  }
})();
})();
