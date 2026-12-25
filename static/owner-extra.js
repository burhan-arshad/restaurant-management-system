/* Panel del dueno: datos del restaurante, logo, fotos, carga rapida, reservas, opiniones y sedes */
const OX = { sections: false, branches: null };
const oapi = (p, o = {}) => api(p, o, 1);
const stars = n => "★".repeat(Math.round(n)) + "☆".repeat(5 - Math.round(n));
const fillN = (s, o) => s.replace(/\{(\w+)\}/g, (_, k) => o[k]);
async function shrink(file, max, keepPng) {
  const bmp = await createImageBitmap(file), s = Math.min(1, max / Math.max(bmp.width, bmp.height)), c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(bmp.width * s)); c.height = Math.max(1, Math.round(bmp.height * s));
  const g = c.getContext("2d"); if (!keepPng) { g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height) } g.drawImage(bmp, 0, 0, c.width, c.height);
  return new Promise(r => c.toBlob(r, keepPng ? "image/png" : "image/jpeg", .85))
}
function rawUp(path, blob, method = "POST") {
  return fetch(API + path, { method, headers: { Authorization: "Bearer " + localStorage.getItem("tok-" + SLUG), "Content-Type": "application/octet-stream" }, body: blob }).then(r => { if (!r.ok) throw r; return r.json() })
}
function extraTabs(tabs, role) {
  const out = []; for (const t of tabs) {
    out.push(t);
    if (t[0] == "ord") { out.push(["dlv", "tDlv"]); out.push(["res", "tRes"]) }
    if (role == "owner" && t[0] == "menu") out.push(["rev", "tRev"]);
    if (role == "owner" && t[0] == "tab") out.push(["br", "tBr"]);
  } return out
}
function extraInit(role) {
  const wrap = document.querySelector(".wrap");
  for (const k of ["res", "rev", "br", "dlv"]) { const s = document.createElement("section"); s.dataset.tab = k; s.hidden = true; s.id = "x-" + k; wrap.append(s) }
  OX.sections = true;
  if (RINFO && RINFO.logo) { const b = document.querySelector(".brand"); b.insertAdjacentHTML("afterbegin", `<img src="${logoUrl()}" alt="" style="height:38px;max-width:120px;object-fit:contain;border-radius:8px;display:block;margin-bottom:6px">`) }
  if (role == "owner") oapi("/owner/branches").then(b => {
    OX.branches = b; const act = b.branches.filter(x => x.status != "pending" && x.status != "blocked");
    if (b.branches.length > 1) document.querySelector(".brand").insertAdjacentHTML("beforeend", `<select id="brsw" aria-label="${esc(tr("brSwitch"))}" style="margin-top:6px;max-width:200px">${act.map(x => `<option value="${esc(x.slug)}" ${x.slug == b.current ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select>`)
  }).catch(() => { })
}
document.addEventListener("change", async e => {
  const t = e.target;
  if (t.id == "brsw" && t.value != SLUG) return switchBranch(t.value);
  const f = t.files && t.files[0]; if (!f) return;
  try {
    if (t.dataset.img) { await rawUp(`/owner/items/${t.dataset.img}/image`, await shrink(f, 900, false)); await loadMenu() }
    else if (t.id == "logofile") { await rawUp("/owner/logo", await shrink(f, 600, true)); location.reload() }
  } catch (x) { alert(tr("imgBad")) }
  t.value = ""
});
async function switchBranch(slug) {
  try { const r = await oapi("/owner/switch/" + slug, { method: "POST" }); localStorage.setItem("tok-" + slug, r.token); location.href = r.url } catch (x) { alert(tr("aBad")); const s = document.getElementById("brsw"); if (s) s.value = SLUG }
}
document.addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return; const d = b.dataset;
  try {
    if (d.imgx) { await oapi(`/owner/items/${d.imgx}/image`, { method: "DELETE" }); await loadMenu() }
    else if (b.id == "logodel") { await oapi("/owner/logo", { method: "DELETE" }); location.reload() }
    else if (d.rsv) { await oapi(`/owner/reservations/${d.rsv}`, { method: "PATCH", body: { status: d.st, table_no: "" } }); loadRes() }
    else if (d.rsall) { OX.all = d.rsall == "1"; loadRes() }
    else if (d.sw) switchBranch(d.sw)
  } catch (x) { alert(/wifi/.test(String(x && x.message || x)) ? tr("wfBad") : tr("aBad")) }
});
function extraShow(t, role) {
  if (t == "set" && role == "owner") profileCard();
  if (t == "dlv") dlvLoad(role); if (t == "res") loadRes(); if (t == "rev" && role == "owner") loadRev(); if (t == "br" && role == "owner") loadBr();
}
/* ---- datos del restaurante */
async function profileCard() {
  let host = document.getElementById("prc"); if (!host) { host = document.createElement("div"); host.className = "card"; host.id = "prc"; host.style.marginBottom = "18px"; document.getElementById("ff").before(host) }
  const p = await oapi("/owner/profile"), cents = c => (c / 100).toFixed(2);
  host.innerHTML = `<h3>${tr("prH")}</h3>
  <div style="display:flex;gap:12px;align-items:center;margin:10px 0">${p.logo ? `<img src="/r/${SLUG}/img/${p.logo}" alt="" style="height:56px;max-width:140px;object-fit:contain;border-radius:8px;background:#fff">` : ""}<label class="btn ghost sm">${tr("logoUp")}<input type="file" id="logofile" accept="image/png,image/jpeg,image/webp" hidden></label>${p.logo ? `<button class="btn ghost sm" id="logodel">${tr("logoDel")}</button>` : ""}</div>
  <p class="mut" style="font-size:.8rem;margin-bottom:10px">${tr("logoHelp")}</p>
  <form id="prf" style="display:grid;gap:10px"><label>${tr("prName")}<input name="name" value="${esc(p.name)}" minlength="2" maxlength="60" required></label>
  <label>${tr("prLang")}<select name="language">${langOptions(p.language || LG, p.languages)}</select></label><label>${tr("prCur")}<select name="currency">${curOptions(p.currency)}</select></label><label>${tr("prTz")}<select name="timezone">${tzOptions(p.timezone)}</select></label>
  <label class="tg"><input type="checkbox" name="delivery_on" ${p.delivery_on ? "checked" : ""}> ${tr("prDelOn")}</label>
  <label>${tr("prFee")}<input name="fee" type="number" min="0" step="0.01" value="${cents(p.delivery_fee_cents)}"></label><label>${tr("prMin")}<input name="min" type="number" min="0" step="0.01" value="${cents(p.delivery_min_cents)}"></label>
  <label class="tg"><input type="checkbox" name="reservations_on" ${p.reservations_on ? "checked" : ""}> ${tr("prResOn")}</label>
  <div style="border-top:1px solid var(--line);padding-top:10px;display:grid;gap:8px"><b>${tr("wfH")}</b><p class="mut" style="font-size:.8rem">${tr("wfHelp")}</p>
  <label class="tg"><input type="checkbox" name="wifi_on" ${p.wifi_on ? "checked" : ""}> ${tr("wfOn")}</label>
  <div id="wfb" style="display:${p.wifi_on ? "grid" : "none"};gap:8px"><label>${tr("wfName")}<input name="wifi_ssid" maxlength="32" value="${esc(p.wifi_ssid || "")}"></label>
  <label>${tr("wfSec")}<select name="wifi_sec"><option value="WPA" ${p.wifi_sec == "WPA" ? "selected" : ""}>WPA / WPA2 / WPA3</option><option value="WEP" ${p.wifi_sec == "WEP" ? "selected" : ""}>WEP</option><option value="nopass" ${p.wifi_sec == "nopass" ? "selected" : ""}>${tr("wfOpen")}</option></select></label>
  <label>${tr("wfPass")}<input name="wifi_pass" maxlength="63" autocomplete="off" value="${esc(p.wifi_pass || "")}"></label>
  <label class="tg"><input type="checkbox" name="wifi_hidden" ${p.wifi_hidden ? "checked" : ""}> ${tr("wfHid")}</label></div></div>
  <label>${tr("prPaper")}<select name="paper_mm"><option value="80" ${p.paper_mm == 80 ? "selected" : ""}>80 mm</option><option value="58" ${p.paper_mm == 58 ? "selected" : ""}>58 mm</option></select></label>
  <button class="btn">${tr("prSave")}</button></form>`;
  document.getElementById("prf").wifi_on.onchange = e => document.getElementById("wfb").style.display = e.target.checked ? "grid" : "none";
  document.getElementById("prf").onsubmit = async e => {
    e.preventDefault(); const f = e.target, c = v => Math.round(parseFloat(v || 0) * 100) || 0;
    try { await oapi("/owner/profile", { method: "PUT", body: { name: f.name.value, language: f.language.value, currency: f.currency.value, timezone: f.timezone.value, delivery_on: f.delivery_on.checked, delivery_fee_cents: c(f.fee.value), delivery_min_cents: c(f.min.value), reservations_on: f.reservations_on.checked, paper_mm: +f.paper_mm.value, wifi_on: f.wifi_on.checked, wifi_ssid: f.wifi_ssid.value, wifi_pass: f.wifi_sec.value == "nopass" ? "" : f.wifi_pass.value, wifi_sec: f.wifi_sec.value, wifi_hidden: f.wifi_hidden.checked } }); alert(tr("prSaved")); useLang(f.language.value) || location.reload() } catch (x) { alert(tr("aBad")) }
  }
}
/* ---- reservas */
async function loadRes() {
  const host = document.getElementById("x-res"), L = await oapi("/owner/reservations?scope=" + (OX.all ? "all" : "upcoming")), when = d => new Date(d).toLocaleString(LOCD(), { dateStyle: "medium", timeStyle: "short" });
  const off = RINFO && !RINFO.reservations ? `<p class="mut" style="margin-bottom:10px">${tr("rsOff")}</p>` : "";
  host.innerHTML = `${off}<div class="row" style="display:flex;gap:8px;margin-bottom:10px"><h2 style="flex:1">${tr("rsH")}</h2><button class="btn ghost sm" data-rsall="${OX.all ? 0 : 1}">${OX.all ? tr("rsUp") : tr("rsAll")}</button></div>` +
    (L.length ? L.map(x => `<div class="card" style="margin-bottom:10px"><div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center"><b style="flex:1">${esc(when(x.at))} · ${esc(fillN(tr("rsGuests"), { n: x.guests }))}</b><span class="pill">${esc(tr("rs_" + x.status))}</span></div><p>${esc(x.name)} · <a href="tel:${esc(x.phone)}">${esc(x.phone)}</a>${x.email ? " · " + esc(x.email) : ""}</p>${x.note ? `<p class="mut">${esc(x.note)}</p>` : ""}
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">${x.status == "pending" ? `<button class="btn sm" data-rsv="${x.id}" data-st="confirmed">${tr("rsConfirm")}</button>` : ""}${["pending", "confirmed"].includes(x.status) ? `<button class="btn ghost sm" data-rsv="${x.id}" data-st="seated">${tr("rsSeated")}</button><button class="btn ghost sm" data-rsv="${x.id}" data-st="no_show">${tr("rsNoShow")}</button><button class="btn tom sm" data-rsv="${x.id}" data-st="cancelled">${tr("rsCancel")}</button>` : ""}</div></div>`).join("") : `<p class="mut">${tr("rsNone")}</p>`)
}
setInterval(() => { const s = document.getElementById("x-res"); if (s && !s.hidden) loadRes().catch(() => { }) }, 20000);
/* ---- opiniones */
async function loadRev() {
  const host = document.getElementById("x-rev"), d = await oapi("/owner/reviews");
  host.innerHTML = `<h2>${tr("rvH")}</h2>` + (d.items.length ? d.items.map(x => `<div class="li"><span style="flex:1">${esc(x.name)}</span><span style="color:var(--sun,#e8a317);letter-spacing:2px" aria-label="${x.avg}">${stars(x.avg)}</span><b>${x.avg}</b><span class="mut">(${x.n})</span></div>`).join("") : `<p class="mut">${tr("rvNone")}</p>`) +
    (d.latest.some(x => x.comment) ? `<h3 style="margin:18px 0 8px">${tr("rvLatest")}</h3>` + d.latest.filter(x => x.comment).map(x => `<div class="li" style="display:block"><b>${esc(x.item)}</b> <span style="color:var(--sun,#e8a317)">${stars(x.rating)}</span><p>${esc(x.comment)} <span class="mut">· ${esc(x.name)}</span></p></div>`).join("") : "")
}
/* ---- sedes */
async function loadBr() {
  const host = document.getElementById("x-br"), [b, rep] = await Promise.all([oapi("/owner/branches"), oapi("/owner/org-report")]); OX.branches = b;
  const fee = fillN(tr("brFee"), { m: money(b.fee_month_cents, b.currency), y: money(b.fee_year_cents, b.currency) });
  host.innerHTML = `<h2>${tr("brH")}</h2>` + b.branches.map(x => `<div class="card" style="margin:10px 0"><div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center"><b style="flex:1">${esc(x.name)} ${x.is_main ? `<span class="mut">· ${tr("brMain")}</span>` : ""}</b><span class="pill">${esc(x.effective)}</span>${x.slug == b.current ? `<span class="mut">${tr("brHere")}</span>` : (["pending", "blocked"].includes(x.status) ? "" : `<button class="btn ghost sm" data-sw="${esc(x.slug)}">${tr("brOpen")}</button>`)}</div>
    ${x.status == "pending" ? `<p class="mut" style="margin:8px 0">${tr("brPending")}</p><form class="brpay" data-b="${esc(x.slug)}" style="display:grid;gap:8px"><b>${tr("brPayH")}</b><p class="mut" style="white-space:pre-wrap">${esc(b.instructions || "")}</p><input name="a" type="number" step="0.01" min="0" placeholder="${esc(money(b.fee_month_cents, b.currency))}" required><select name="m"><option value="bank">Bank transfer</option><option value="wallet">Mobile wallet</option><option value="card">Card</option><option value="cash">Cash</option><option value="online">Online payment</option><option value="other">Other</option></select><input name="r" placeholder="Reference" maxlength="80"><input name="f" type="file" accept="application/pdf,image/png,image/jpeg,image/webp" required><button class="btn">${tr("rcpSend")}</button></form>` : ""}</div>`).join("") +
    `<p class="mut" style="margin:6px 0 14px">${esc(fee)}</p>
    <form id="brf" class="card" style="display:grid;gap:10px;margin-bottom:18px"><h3>${tr("brAdd")}</h3><input name="n" placeholder="${esc(tr("brName"))}" minlength="2" maxlength="60" required><input name="c" placeholder="${esc(tr("brCity"))}" maxlength="60"><label>${tr("brTables")}<input name="t" type="number" min="0" max="50" value="10"></label><label class="tg"><input type="checkbox" name="cp" checked> ${tr("brCopy")}</label><button class="btn">${tr("brSend")}</button></form>` +
    (rep.length > 1 ? `<h3 style="margin:10px 0 8px">${tr("brRep")}</h3>${rep.map(x => `<div class="li"><span style="flex:1">${esc(x.name)}</span><span>${tr("brToday")}: ${money(x.sales_today_cents, x.currency)} (${x.orders_today})</span><span class="mut">${tr("brMonth")}: ${money(x.sales_30d_cents, x.currency)} (${x.orders_30d})</span></div>`).join("")}` : "");
  document.getElementById("brf").onsubmit = async e => {
    e.preventDefault(); const f = e.target;
    try { await oapi("/owner/branches", { method: "POST", body: { name: f.n.value, city: f.c.value, tables: +f.t.value || 0, copy_menu: f.cp.checked } }); alert(tr("brDone")); loadBr() } catch (x) { alert(tr("aBad")) }
  };
  host.querySelectorAll(".brpay").forEach(f => f.onsubmit = async e => {
    e.preventDefault(); const file = f.f.files[0], q = new URLSearchParams({ amount_cents: Math.round(parseFloat(f.a.value || 0) * 100), method: f.m.value, months: 1, reference: f.r.value, file_name: file.name.slice(0, 120) });
    try { await rawUp(`/owner/branches/${f.dataset.b}/proofs?` + q, file); alert(tr("rcpOk")); loadBr() } catch (x) { alert(tr("rcpBad")) }
  })
}
