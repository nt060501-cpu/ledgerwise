/* Kênh mã hóa tầng ứng dụng giữa trình duyệt và máy chủ (xem app/channel.py), đặt trên TLS.
   WebCrypto: ECDH P-256 tạm thời, HKDF-SHA256, AES-256-GCM, kiểm tra chữ ký ECDSA của khóa nhận diện máy chủ (ghim dấu vân tay
   ở lần đầu). Khóa kênh là CryptoKey không xuất được, lưu trong IndexedDB để tải lại trang vẫn dùng tiếp. */
(() => {
"use strict";
const VERSION = "ketoan-channel-v1";
const enc = new TextEncoder(), dec = new TextDecoder();
const b64e = (buf) => { const a = new Uint8Array(buf); let s = ""; for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000)); return btoa(s); };
const b64d = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const cat = (...parts) => { const o = new Uint8Array(parts.reduce((n, p) => n + p.length, 0)); let k = 0; for (const p of parts) { o.set(p, k); k += p.length; } return o; };
const hex = (buf) => Array.from(new Uint8Array(buf), (x) => x.toString(16).padStart(2, "0")).join("");
const PIN_KEY = "ketoan_ipk_fp:" + location.origin;
const MODE_KEY = "ketoan_ch_mode:" + location.origin;
const st = { mode: "off", active: false, ch: null, fp: "" };

const lsGet = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* bỏ qua */ } };

// Đổi tên sản phẩm: chuyển dấu vân tay đã ghim và chế độ kênh từ khóa lưu cũ sang khóa mới. Mất ghim nghĩa là trình duyệt tin
// khóa máy chủ lần đầu thêm một lần nữa, nên phải giữ. Cơ sở IndexedDB cũ chỉ chứa khóa kênh tạm: xóa, kênh được dựng lại khi bắt tay.
for (const [oldKey, newKey] of [["pg_ipk_fp:" + location.origin, PIN_KEY], ["pg_ch_mode:" + location.origin, MODE_KEY]]) {
  const v = lsGet(oldKey);
  if (v !== null) {
    if (lsGet(newKey) === null) lsSet(newKey, v);
    try { localStorage.removeItem(oldKey); } catch (e) { /* bỏ qua */ }
  }
}
try { indexedDB.deleteDatabase("pg_channel"); } catch (e) { /* bỏ qua */ }

// ---- IndexedDB (cố gắng hết sức, không có cũng chạy được: mở lại kênh khi tải trang) ----
const idb = () => new Promise((res, rej) => {
  const r = indexedDB.open("ketoan_channel", 1);
  r.onupgradeneeded = () => r.result.createObjectStore("keys");
  r.onsuccess = () => res(r.result);
  r.onerror = () => rej(r.error);
});
async function idbGet() {
  try {
    const db = await idb();
    return await new Promise((res) => { const q = db.transaction("keys").objectStore("keys").get(location.origin); q.onsuccess = () => res(q.result || null); q.onerror = () => res(null); });
  } catch (e) { return null; }
}
async function idbPut(v) {
  try { const db = await idb(); await new Promise((res) => { const t = db.transaction("keys", "readwrite"); t.objectStore("keys").put(v, location.origin); t.oncomplete = res; t.onerror = res; }); } catch (e) { /* bỏ qua */ }
}
async function idbDel() {
  try { const db = await idb(); await new Promise((res) => { const t = db.transaction("keys", "readwrite"); t.objectStore("keys").delete(location.origin); t.oncomplete = res; t.onerror = res; }); } catch (e) { /* bỏ qua */ }
}

async function openChannel() {
  const kp = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
  const cpub = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  const cn = crypto.getRandomValues(new Uint8Array(16));
  const res = await fetch("/api/_ch/open", { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "ketoan-web" }, body: JSON.stringify({ cpub: b64e(cpub), cn: b64e(cn) }) });
  const js = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(js.error || "Không thiết lập được kênh mã hóa");
  const spub = b64d(js.spub), sn = b64d(js.sn), sig = b64d(js.sig), ipk = b64d(js.ipk), idb_ = enc.encode(js.id);
  const fp = hex(await crypto.subtle.digest("SHA-256", ipk));
  const pinned = lsGet(PIN_KEY);
  if (pinned && pinned !== fp) {
    const e = new Error("Khóa nhận diện của máy chủ đã thay đổi so với lần truy cập trước. Có thể máy chủ vừa đổi khóa, cũng có thể có kẻ đang chen vào giữa.");
    e.code = "ipk_changed"; e.fp = fp;
    throw e;
  }
  const vk = await crypto.subtle.importKey("raw", ipk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, vk, sig, cat(enc.encode(VERSION + "|"), cpub, cn, spub, sn, idb_));
  if (!ok) throw new Error("Chữ ký bắt tay của máy chủ không hợp lệ nên không thiết lập kênh mã hóa.");
  const peer = await crypto.subtle.importKey("raw", spub, { name: "ECDH", namedCurve: "P-256" }, false, []);
  const shared = await crypto.subtle.deriveBits({ name: "ECDH", public: peer }, kp.privateKey, 256);
  const hk = await crypto.subtle.importKey("raw", shared, "HKDF", false, ["deriveBits"]);
  const okm = new Uint8Array(await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: cat(cn, sn), info: cat(enc.encode(VERSION + "|"), idb_) }, hk, 512));
  const kc = await crypto.subtle.importKey("raw", okm.slice(0, 32), "AES-GCM", false, ["encrypt"]);
  const ks = await crypto.subtle.importKey("raw", okm.slice(32), "AES-GCM", false, ["decrypt"]);
  if (!pinned) lsSet(PIN_KEY, fp);
  return { id: js.id, kc, ks, fp, exp: Date.now() + (js.ttl - 60) * 1000 };
}

async function ensure() {
  if (st.ch && st.ch.exp > Date.now()) return st.ch;
  const saved = await idbGet();
  if (saved && saved.exp > Date.now() && saved.id && saved.kc && saved.ks) { st.ch = saved; return saved; }
  st.ch = await openChannel();
  await idbPut(st.ch);
  return st.ch;
}

async function reset() { st.ch = null; await idbDel(); }

async function channelFetch(method, path, body) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const ch = await ensure();
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const plain = enc.encode(JSON.stringify({ ts: Date.now(), m: method, p: path, b: body === undefined ? null : body }));
    const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: enc.encode("c2s|" + ch.id) }, ch.kc, plain);
    const res = await fetch("/api/_ch/call", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "ketoan-web", "X-Ketoan-Channel": ch.id },
      body: JSON.stringify({ iv: b64e(iv), d: b64e(ct) }) });
    let js = null;
    try { js = await res.json(); } catch (e) { /* không có thân JSON */ }
    if (res.status === 409 && js && js.channel === "expired" && attempt === 0) { await reset(); continue; }
    if (!res.ok || !js || !js.d) {
      return new Response(JSON.stringify(js || { error: `Lỗi ${res.status}` }), { status: res.status || 500, headers: { "Content-Type": "application/json" } });
    }
    const out = JSON.parse(dec.decode(await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: b64d(js.iv), additionalData: cat(enc.encode("s2c|" + ch.id), iv) }, ch.ks, b64d(js.d))));
    if (out.k === "raw") {
      return new Response(b64d(out.b64), { status: out.s, headers: { "Content-Type": out.ct, "Content-Disposition": `attachment; filename="${out.fn}"` } });
    }
    return new Response(JSON.stringify(out.d), { status: out.s, headers: { "Content-Type": "application/json" } });
  }
  return new Response(JSON.stringify({ error: "Kênh mã hóa không ổn định, vui lòng tải lại trang" }), { status: 503, headers: { "Content-Type": "application/json" } });
}

async function init() {
  let info = { mode: "off" };
  try { info = await (await fetch("/api/_ch/info", { credentials: "same-origin" })).json(); } catch (e) { /* coi như tắt */ }
  st.mode = info.mode || "off";
  st.fp = info.fp || "";
  // /api/_ch/info chưa được xác thực: kẻ chen vào giữa có thể báo "off" để ép gửi mật khẩu dạng rõ. Đã từng dùng kênh mã hóa thì không tin lời báo tắt.
  if (st.mode === "off" && lsGet(MODE_KEY) === "on") {
    const e = new Error("Máy chủ báo đã tắt mã hóa tầng ứng dụng trong khi lần truy cập trước đang bật. Có thể quản trị vừa tắt, cũng có thể có kẻ đang can thiệp đường truyền.");
    e.code = "mode_downgrade";
    throw e;
  }
  if (st.mode === "off") return;
  if (!(window.crypto && crypto.subtle)) {
    if (st.mode === "required") throw new Error("Máy chủ yêu cầu mã hóa tầng ứng dụng nhưng trình duyệt không hỗ trợ (cần mở bằng HTTPS hoặc localhost).");
    st.mode = "off";
    return;
  }
  await ensure();
  st.active = true;
  lsSet(MODE_KEY, "on");
}

window.KetoanChannel = {
  init, reset,
  active: () => st.active,
  mode: () => st.mode,
  fingerprint: () => (st.ch ? st.ch.fp : ""),
  serverFingerprint: () => st.fp,
  fetch: channelFetch,
  trust: (fp) => lsSet(PIN_KEY, fp),
  acceptOff: () => { try { localStorage.removeItem(MODE_KEY); } catch (e) { /* bỏ qua */ } },
};
})();
