const LF = window.L; /* Leaflet: la pagina del cliente usa 'L' para el idioma, asi que se guarda aparte */
/* Cliente: pedir a domicilio con GPS, pagar online (Stripe) y ver todo en vivo: tiempos de cocina + repartidor, mapa y confirmacion de entrega */
const DV = { lat: null, lng: null, map: null, mk: {}, last: null, verifying: false };
const dvq = s => document.querySelector(s), dvEsc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const dvFmt = (k, o = {}) => Object.entries(o).reduce((s, [a, b]) => s.replace("{" + a + "}", b), tr(k));

/* ---------- formulario de pedido: boton GPS y forma de pago ---------- */
function dvInit(M) {
  const dw = dvq("#dw"); if (!dw || dvq("#dvgps")) return;
  dw.insertAdjacentHTML("beforeend", `<div id="dvgps"><button type="button" class="btn ghost" id="dvgb" style="width:100%">📍 ${dvEsc(tr("dvGps"))}</button><p class="mut" id="dvgm" style="font-size:.8rem;margin-top:6px">${dvEsc(tr("dvGpsHelp"))}</p></div>`);
  dvq("#dvgb").onclick = () => {
    const m = dvq("#dvgm"); if (!navigator.geolocation) { m.textContent = tr("dvGpsBad"); return }
    m.textContent = tr("dvGpsWait");
    navigator.geolocation.getCurrentPosition(p => { DV.lat = +p.coords.latitude.toFixed(6); DV.lng = +p.coords.longitude.toFixed(6); m.textContent = dvFmt("dvGpsOk", { n: Math.round(p.coords.accuracy || 0) }); dvq("#dvgb").classList.remove("ghost") },
      () => { DV.lat = DV.lng = null; m.textContent = tr("dvGpsBad") }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 })
  };
  // forma de pago de los pedidos a domicilio: contra entrega u online (la tarjeta en mostrador no tiene sentido a domicilio)
  const seg = dvq("[name=pm]").closest(".seg"), online = !!(M.restaurant.delivery && M.restaurant.delivery.online);
  const cc = seg.querySelector("[value=card_counter]").closest("label");
  if (online) seg.insertAdjacentHTML("beforeend", `<label id="dvonl" hidden><input type="radio" name="pm" value="online"><span>${dvEsc(tr("dvPayOnline"))}</span></label>`);
  const sync = () => {
    const del = (document.querySelector("[name=ch]:checked") || {}).value == "delivery";
    cc.hidden = del; const on = dvq("#dvonl"); if (on) on.hidden = !del;
    const cash = seg.querySelector("[value=cash]"); const cur = seg.querySelector("[name=pm]:checked");
    if (del) { if (cur && (cur.value == "card_counter")) cash.checked = true; const l = dvq("#l_c"); if (l) l.dataset.o = l.dataset.o || l.textContent, l.textContent = tr("dvPayCod") }
    else { if (cur && cur.value == "online") cash.checked = true; const l = dvq("#l_c"); if (l && l.dataset.o) l.textContent = l.dataset.o }
    dvq("#dvgps").hidden = !del;
    const lon = dvq("#l_on"); if (lon) lon.hidden = del && online;  // "online payment: coming soon" no longer applies when Stripe is on
  };
  document.querySelectorAll("[name=ch]").forEach(r => r.addEventListener("change", sync)); sync(); setTimeout(sync, 400)
}

/* ---------- seguimiento en vivo ---------- */
function dvBox() { let b = dvq("#dvbox"); if (!b) { b = document.createElement("div"); b.id = "dvbox"; dvq("#view").after(b) } return b }
function dvMarker(key, lat, lng, html, label) {
  if (!DV.map) return; const pos = [lat, lng];
  if (DV.mk[key]) { DV.mk[key].setLatLng(pos); return }
  DV.mk[key] = LF.marker(pos, { icon: LF.divIcon({ className: "dvpin", html: `<span>${html}</span>`, iconSize: [34, 34], iconAnchor: [17, 17] }), title: label }).addTo(DV.map)
}
function dvFit() {
  if (!DV.map) return; const pts = Object.values(DV.mk).map(m => m.getLatLng()); if (!pts.length) return;
  if (pts.length == 1) DV.map.setView(pts[0], 15); else DV.map.fitBounds(LF.latLngBounds(pts), { padding: [40, 40], maxZoom: 16 })
}
function dvTrack(o, code) {
  const box = dvBox(); const d = o.delivery;
  if (o.channel != "delivery" || !d || o.status == "cancelled") { box.innerHTML = ""; DV.map && (DV.map.remove(), DV.map = null, DV.mk = {}); return }
  const st = d.dstatus, K = tr("dvKitchen");
  // pago online pendiente
  let pay = "";
  if (d.online_pending) pay = `<div class="card" style="border-color:var(--sun);margin-bottom:12px"><p>${dvEsc(tr("dvPayWait"))}</p><button class="btn" id="dvpay" style="width:100%;margin-top:10px">💳 ${dvEsc(tr("dvPayNow"))}</button><p class="err" id="dvpe"></p></div>`;
  const line = (cls, txt) => `<div class="li"><span class="${cls}">${txt}</span></div>`;
  let rows = "";
  if (st == "delivered") rows = line("", "✓ " + dvEsc(tr("dvDelivered")));
  else {
    rows += line("", st ? dvEsc(st == "picked" ? dvFmt("dvPicked", { n: d.rider_name }) : dvFmt("dvAssigned", { n: d.rider_name })) : dvEsc(tr("dvWaitRider")));
    if (st != "picked") rows += line("mut", dvEsc(d.kitchen_left_min > 0 ? dvFmt("dvKitchen", { n: d.kitchen_left_min }) : tr("dvKitchenDone")));
    rows += line("mut", dvEsc(dvFmt(d.eta_from_rider ? "dvTravel" : "dvTravelEst", { n: d.travel_min })));
    rows += `<p style="margin-top:10px;font-weight:900;font-size:1.15rem;color:var(--pist)">${dvEsc(dvFmt("dvTotal", { n: d.total_min }))}</p>`
  }
  let conf = "";
  if (st == "delivered") {
    if (d.cust_ok == 1) conf = `<p style="margin-top:10px;font-weight:900">${dvEsc(tr("dvThanks"))}</p>`;
    else if (d.cust_ok == 2) conf = `<p style="margin-top:10px;font-weight:900">${dvEsc(tr("dvProblem"))}</p>`;
    else conf = `<div style="margin-top:12px"><p style="font-weight:900;margin-bottom:8px">${dvEsc(tr("dvConfirmQ"))}</p><div class="row"><button class="btn" id="dvyes">${dvEsc(tr("dvYes"))}</button><button class="btn ghost" id="dvno">${dvEsc(tr("dvNo"))}</button></div></div>`
  }
  const wantMap = st != "delivered" && (d.cust || d.rest || d.rider); const key = JSON.stringify([pay, rows, conf, !!wantMap]);
  if (DV.last != key) {  // solo se repinta el texto cuando cambia: el mapa no parpadea
    DV.last = key; const hadMap = !!dvq("#dvmap");
    box.innerHTML = `<main style="padding-top:0">${pay}<div class="card" style="margin-bottom:12px"><h3 style="margin-bottom:8px">${dvEsc(tr("dvTitle"))}</h3>${rows}${conf}${wantMap ? `<div id="dvmap" style="height:300px;border-radius:14px;margin-top:12px;overflow:hidden"></div><p class="mut" id="dvmsg" style="font-size:.78rem;margin-top:6px"></p>` : ""}</div></main>`;
    if (hadMap || !wantMap) { DV.map && DV.map.remove(); DV.map = null; DV.mk = {} }
    const b = dvq("#dvpay"); if (b) b.onclick = async () => { b.disabled = true; try { const r = await api(`/track/${code}/pay`, { method: "POST" }); location.href = r.url } catch (e) { dvq("#dvpe").textContent = tr("dvPayFail"); b.disabled = false } };
    const ans = ok => async () => { try { await api(`/track/${code}/received`, { method: "POST", body: { ok } }) } catch (e) { } DV.last = null; dvRefresh(code) };
    if (dvq("#dvyes")) { dvq("#dvyes").onclick = ans(true); dvq("#dvno").onclick = ans(false) }
  }
  if (wantMap && LF && dvq("#dvmap")) {
    if (!DV.map) { DV.map = LF.map("dvmap", { zoomControl: true, attributionControl: true }); LF.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, referrerPolicy: "origin", attribution: tr("dvAttr") }).addTo(DV.map); DV.mk = {}; DV.fitted = false }
    if (d.cust) dvMarker("c", d.cust.lat, d.cust.lng, "🏠", tr("dvYou"));
    if (d.rest) dvMarker("s", d.rest.lat, d.rest.lng, "🍽️", tr("dvShop"));
    if (d.rider && d.rider.age_s < d.stale_s) dvMarker("r", d.rider.lat, d.rider.lng, "🛵", tr("dvRider")); else if (DV.mk.r) { DV.map.removeLayer(DV.mk.r); delete DV.mk.r }
    const msg = dvq("#dvmsg"); if (msg) msg.textContent = st == "picked" && !(d.rider && d.rider.age_s < d.stale_s) ? tr("dvNoSignal") : "";
    const n = Object.keys(DV.mk).length; if (!DV.fitted || DV.n != n || (DV.mk.r && !DV.userMoved)) { dvFit(); DV.fitted = true; DV.n = n }
    setTimeout(() => DV.map && DV.map.invalidateSize(), 200)
  }
}
/* al volver de Stripe (?paid=1) se comprueba el pago */
async function dvReturn() {
  const q = new URLSearchParams(location.search); if (!q.has("paid")) return;
  history.replaceState(null, "", location.pathname);
  const code = localStorage.getItem("trk-" + SLUG); if (!code || q.get("paid") != "1") return;
  try { await api(`/track/${code}/pay/verify`, { method: "POST" }) } catch (e) { }
  dvRefresh(code)
}
async function dvRefresh(code) { try { const o = await api("/track/" + code); dvTrack(o, code) } catch (e) { } }
