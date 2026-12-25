const LF = window.L; /* Leaflet: la pagina del cliente usa 'L' para el idioma, asi que se guarda aparte */
/* Panel (dueno y cajero): pestana Reparto. Pedidos a domicilio, asignar repartidor, mapa con repartidores y ajustes de pago online (Stripe) */
const DA = { orders: [], riders: [], map: null, mk: {}, S: null, role: "", timer: null, ws: null };
const dfmt = (k, o = {}) => Object.entries(o).reduce((s, [a, b]) => s.replace("{" + a + "}", b), tr(k));
async function dlvLoad(role) {
  DA.role = role; const host = document.getElementById("x-dlv"); if (!host) return;
  if (!host.dataset.init) { host.dataset.init = 1; host.innerHTML = `<div id="dla"></div><div id="dls"></div>`; DA.ws = live(`/ws/r/${SLUG}/kitchen`, dlvRefresh, localStorage.getItem("tok-" + SLUG)); DA.timer = setInterval(() => { if (!host.hidden) dlvRefresh() }, 12000) }
  await dlvRefresh(); if (role == "owner") dlvSettings()
}
async function dlvRefresh() {
  const host = document.getElementById("x-dlv"); if (!host || host.hidden) return;
  try { const d = await oapi("/owner/deliveries"); DA.orders = d.orders; DA.riders = d.riders; dlvDraw() } catch (e) { }
}
function dlvPos(p) { return p ? (p.age_s < 90 ? "🟢" : "⚪") + " " + dfmt("dvaAgo", { n: p.age_s }) : "· " + tr("dvaNoPos") }
function dlvDraw() {
  const host = document.getElementById("dla"); if (!host) return; const sel = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.asg; if (sel) return;  // no se repinta mientras se elige repartidor
  const R = DA.riders, opts = id => `<option value="">${esc(tr("dvaAssign"))}</option>` + R.map(r => `<option value="${r.id}" ${r.id == id ? "selected" : ""}>${esc(r.username)} (${esc(dfmt("dvaBusy", { n: r.active }))})</option>`).join("");
  const stLbl = { "": "", assigned: "🛵 " + tr("dvaAssign").replace("…", ""), picked: "🛵 →", delivered: "✓" };
  const card = o => {
    const pay = o.payment_method == "online" ? (o.paid ? tr("dvaOnl") : tr("dvaOnlP")) : tr("dvaCod"), locked = o.dstatus == "picked" || o.dstatus == "delivered";
    return `<div class="card" style="margin-bottom:10px;${o.cust_ok == 2 ? "border-color:var(--tom)" : ""}"><div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center"><b style="font-size:1.2rem">#${o.number}</b><span class="pill st-${o.status}">${esc(tr("st_" + o.status))}</span>
      <span class="pill ${o.paid ? "p-paid" : "p-unpaid"}">${esc(pay)}</span><b style="flex:1;text-align:right">${esc(eur(o.total_cents + o.tip_cents))}</b></div>
      <p style="margin:6px 0"><b>${esc(o.name)}</b> · <a href="tel:${esc(o.phone)}">${esc(o.phone)}</a>${o.lat != null ? ` · <a target="_blank" rel="noopener" href="https://www.openstreetmap.org/?mlat=${o.lat}&mlon=${o.lng}#map=17/${o.lat}/${o.lng}">📍</a>` : ""}</p>
      <p class="mut" style="font-size:.9rem">${esc(o.address)}</p><p class="mut" style="font-size:.85rem;margin:4px 0">${esc(o.summary)}</p>
      ${o.cust_ok == 2 ? `<p style="color:var(--tom);font-weight:800">⚠ ${esc(tr("dvaProblem"))}</p>` : ""}${o.payment_method == "online" && !o.paid ? `<p class="mut">${esc(tr("dvaAwait"))}</p>` : ""}
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;align-items:center">${o.dstatus == "delivered" ? `<span>✓ ${esc(o.rider_name)}</span>` : locked ? `<span>🛵 ${esc(o.rider_name)}${o.rider_eta_min ? " · " + o.rider_eta_min + " min" : ""}</span>` :
        `<select data-asg="${o.id}" ${o.payment_method == "online" && !o.paid ? "disabled" : ""}>${opts(o.rider_id)}</select>${o.rider_id ? `<button class="btn ghost sm" data-un="${o.id}">${esc(tr("dvaUn"))}</button>` : ""}`}
        ${o.dstatus != "delivered" && !(o.payment_method == "online" && !o.paid) ? `<button class="btn ghost sm" data-fin="${o.id}">${esc(tr("dvaDone"))}</button>` : ""}</div></div>`
  };
  const act = DA.orders.filter(o => o.dstatus != "delivered"), done = DA.orders.filter(o => o.dstatus == "delivered");
  host.innerHTML = `<h2 style="margin-bottom:10px">${esc(tr("dvaH"))}</h2>
    <div class="card" style="margin-bottom:14px"><h3 style="margin-bottom:6px">${esc(tr("dvaRiders"))}</h3>${R.length ? R.map(r => `<div class="li"><span><b>${esc(r.username)}</b> · ${esc(dfmt("dvaBusy", { n: r.active }))}</span><span class="mut">${esc(dlvPos(r.pos))}</span></div>`).join("") : `<p class="mut">${esc(tr("dvaNoRiders"))}</p>`}
      <div id="dlmap" style="height:260px;border-radius:14px;margin-top:10px;overflow:hidden"></div></div>
    ${act.length ? act.map(card).join("") : `<p class="mut" style="margin:14px 0">${esc(tr("dvaNone"))}</p>`}${done.length ? done.map(card).join("") : ""}`;
  dlvMap()
}
function dlvMap() {
  const el = document.getElementById("dlmap"); if (!el || !LF) return; if (DA.map) { DA.map.remove(); DA.map = null } DA.mk = {};
  const pts = [], pin = (lat, lng, html, title) => { pts.push([lat, lng]); LF.marker([lat, lng], { icon: LF.divIcon({ className: "dvpin", html: `<span>${html}</span>`, iconSize: [34, 34], iconAnchor: [17, 17] }), title }).addTo(DA.map) };
  DA.map = LF.map(el); LF.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, referrerPolicy: "origin", attribution: "© OpenStreetMap" }).addTo(DA.map);
  if (DA.S && DA.S.rest_lat != null) pin(DA.S.rest_lat, DA.S.rest_lng, "🍽️", "");
  DA.riders.forEach(r => r.pos && pin(r.pos.lat, r.pos.lng, "🛵", r.username));
  DA.orders.filter(o => o.dstatus != "delivered" && o.lat != null).forEach(o => pin(o.lat, o.lng, "🏠", "#" + o.number));
  if (pts.length > 1) DA.map.fitBounds(pts, { padding: [30, 30], maxZoom: 16 }); else if (pts.length) DA.map.setView(pts[0], 14); else DA.map.setView([20, 0], 2);
  setTimeout(() => DA.map && DA.map.invalidateSize(), 200)
}
document.addEventListener("change", async e => {
  const s = e.target.closest && e.target.closest("[data-asg]"); if (!s) return;
  try { await oapi(`/owner/orders/${s.dataset.asg}/assign`, { method: "POST", body: { rider_id: +s.value || 0 } }) } catch (x) { alert(tr("err") || "Error") } s.blur(); dlvRefresh()
});
document.addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return;
  try {
    if (b.dataset.un) { await oapi(`/owner/orders/${b.dataset.un}/assign`, { method: "POST", body: { rider_id: 0 } }); dlvRefresh() }
    if (b.dataset.fin && confirm(tr("dvaConfirmDone"))) { await oapi(`/owner/orders/${b.dataset.fin}/delivered`, { method: "POST" }); dlvRefresh() }
  } catch (x) { alert(tr("err") || "Error") }
});
/* ajustes: Stripe y ubicacion del local (solo dueno) */
async function dlvSettings() {
  const host = document.getElementById("dls"); if (!host) return; DA.S = await oapi("/owner/delivery"); const s = DA.S;
  host.innerHTML = `<div class="card"><h3 style="margin-bottom:6px">${esc(tr("dvsH"))}</h3>${s.delivery_on ? "" : `<p class="mut" style="margin-bottom:8px">${esc(tr("dvsOffNote"))}</p>`}
    <form id="dsf" style="display:grid;gap:10px"><h4>${esc(tr("dvsStripe"))}</h4><p class="mut" style="font-size:.85rem">${esc(tr("dvsHelp"))}</p>
    ${s.stripe_set ? `<p>🔒 ${esc(dfmt("dvsSet", { k: s.stripe_mask }))} <button type="button" class="btn ghost sm" id="dsclr">${esc(tr("dvsClear"))}</button></p>` : ""}
    <label>${esc(tr("dvsKey"))}<input name="k" type="password" autocomplete="off" placeholder="sk_live_…" maxlength="200"></label>
    <label class="tg"><input type="checkbox" name="on" ${s.stripe_on ? "checked" : ""}> <span>${esc(tr("dvsOn"))}</span></label>
    <h4>${esc(tr("dvsLoc"))}</h4><div class="row"><input name="lat" type="number" step="any" placeholder="lat" value="${s.rest_lat ?? ""}"><input name="lng" type="number" step="any" placeholder="lng" value="${s.rest_lng ?? ""}"></div>
    <button type="button" class="btn ghost" id="dsloc">📍 ${esc(tr("dvsUse"))}</button><button class="btn">${esc(tr("dvsSave"))}</button><p id="dsm" class="mut"></p></form></div>`;
  dlvMap()
}
document.addEventListener("click", e => {
  if (e.target.id == "dsloc") navigator.geolocation && navigator.geolocation.getCurrentPosition(p => { const f = document.getElementById("dsf"); f.lat.value = p.coords.latitude.toFixed(6); f.lng.value = p.coords.longitude.toFixed(6) });
  if (e.target.id == "dsclr") oapi("/owner/delivery", { method: "PUT", body: { stripe_clear: true } }).then(dlvSettings)
});
document.addEventListener("submit", async e => {
  if (e.target.id != "dsf") return; e.preventDefault(); const f = e.target, m = document.getElementById("dsm"); m.textContent = "";
  const num = v => v === "" ? null : +v;
  try { DA.S = await oapi("/owner/delivery", { method: "PUT", body: { stripe_on: f.on.checked, stripe_key: f.k.value.trim(), rest_lat: num(f.lat.value), rest_lng: num(f.lng.value) } }); f.k.value = ""; m.textContent = tr("dvsSaved"); dlvSettings() }
  catch (x) { m.textContent = x.detail == "stripe_key" ? tr("dvsBad") : (tr("err") || "Error") }
});
