/* Menu del cliente: envio a domicilio, reservas, estrellas por plato y pedidos guardados sin conexion */
const TXX = {
  en: { dlv: "Delivery", dfee: "Delivery fee", dph: "Phone", dad: "Delivery address", dneed: "Enter your phone and delivery address.", dminE: "Minimum order for delivery: {m}", dminT: "Minimum order for delivery: {m}. Delivery fee: {f}.",
    rsb: "Book a table", rsT: "Book a table", rsN: "Your name", rsP: "Phone", rsE: "Email (optional, to get the confirmation)", rsG: "Guests", rsD: "Date", rsTm: "Time", rsNote: "Note (optional)", rsS: "Send booking", rsX: "Close",
    rsOk: "Booking sent. Your code is {c}. The restaurant will confirm it.", rsBad: "Choose a time at least 30 minutes from now and within 90 days.", rsSt: "Your booking", rsCancel: "Cancel booking", rsErr: "Could not send. Check the data.",
    rateH: "Rate your dishes", rateS: "Send ratings", rateThx: "Thank you for your rating!", rateC: "Comment (optional)", offOrder: "No connection. Your order is saved on this phone and will be sent as soon as you are online ({n}).",
    rs_pending: "Waiting for confirmation", rs_confirmed: "Confirmed", rs_cancelled: "Cancelled", rs_seated: "Seated", rs_no_show: "No show" },
  es: { dlv: "A domicilio", dfee: "Coste de envío", dph: "Teléfono", dad: "Dirección de entrega", dneed: "Indica tu teléfono y dirección de entrega.", dminE: "Pedido mínimo para envío: {m}", dminT: "Pedido mínimo para envío: {m}. Coste de envío: {f}.",
    rsb: "Reservar mesa", rsT: "Reservar mesa", rsN: "Tu nombre", rsP: "Teléfono", rsE: "Email (opcional, para recibir la confirmación)", rsG: "Personas", rsD: "Fecha", rsTm: "Hora", rsNote: "Nota (opcional)", rsS: "Enviar reserva", rsX: "Cerrar",
    rsOk: "Reserva enviada. Tu código es {c}. El restaurante la confirmará.", rsBad: "Elige una hora con al menos 30 minutos de antelación y dentro de 90 días.", rsSt: "Tu reserva", rsCancel: "Cancelar reserva", rsErr: "No se pudo enviar. Revisa los datos.",
    rateH: "Valora tus platos", rateS: "Enviar valoración", rateThx: "¡Gracias por tu valoración!", rateC: "Comentario (opcional)", offOrder: "Sin conexión. Tu pedido está guardado en este teléfono y se enviará en cuanto haya internet ({n}).",
    rs_pending: "Pendiente de confirmar", rs_confirmed: "Confirmada", rs_cancelled: "Cancelada", rs_seated: "Sentados", rs_no_show: "No vino" }
};
let PEND = (() => { try { return JSON.parse(localStorage.getItem("pend-" + SLUG)) || [] } catch (e) { return [] } })();
const fx = (s, o) => String(s).replace(/\{(\w+)\}/g, (_, k) => o[k]);
function extraLang() {
  const set = (id, k) => { const e = document.getElementById(id); if (e) e.textContent = t(k) };
  set("l_d", "dlv"); set("l_ph", "dph"); set("l_ad", "dad"); set("rsb", "rsb");
  const m = document.getElementById("dmin"); if (m && M) { const d = M.restaurant.delivery; m.textContent = d.min_cents ? fx(t("dminT"), { m: eur(d.min_cents), f: eur(d.fee_cents) }) : (d.fee_cents ? `${t("dfee")}: ${eur(d.fee_cents)}` : "") }
}
function extraUI() {
  const R = M.restaurant;
  if (R.delivery.on && !TB) { const l = document.getElementById("dlv"); l.hidden = false; const s = document.getElementById("chseg"); s.style.gridTemplateColumns = "repeat(auto-fit,minmax(0,1fr))" }
  if (R.reservations && !document.getElementById("rsb")) {
    const b = document.createElement("button"); b.className = "btn ghost"; b.id = "rsb"; b.style.cssText = "width:100%;margin-top:10px"; document.getElementById("callb").after(b); b.onclick = openRsv
  }
  extraLang(); pendBar(); flushPend()
}
/* ---- reservas */
function openRsv() {
  let d = document.getElementById("rv"); if (d) d.remove(); d = document.createElement("dialog"); d.id = "rv";
  const day = new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10), code = localStorage.getItem("rsv-" + SLUG);
  d.innerHTML = `<form class="sh" id="rvf" style="display:grid;gap:10px"><h2>${t("rsT")}</h2><div id="rvs"></div>
  <label>${t("rsN")}<input name="n" maxlength="60" required value="${esc(localStorage.cname || "")}"></label><label>${t("rsP")}<input name="p" type="tel" maxlength="30" required></label><label>${t("rsE")}<input name="e" type="email" maxlength="120"></label>
  <label>${t("rsG")}<input name="g" type="number" min="1" max="30" value="2" required></label><label>${t("rsD")}<input name="d" type="date" min="${day}" value="${day}" required></label><label>${t("rsTm")}<input name="tm" type="time" value="20:00" required></label><label>${t("rsNote")}<input name="no" maxlength="200"></label>
  <p class="err" id="rve"></p><div class="row"><button type="button" class="btn ghost" id="rvx">${t("rsX")}</button><button class="btn">${t("rsS")}</button></div></form>`;
  document.body.append(d); d.showModal(); d.querySelector("#rvx").onclick = () => d.close();
  if (code) api("/reservations/" + code).then(x => { if (!["cancelled", "seated", "no_show"].includes(x.status)) d.querySelector("#rvs").innerHTML = `<div class="card"><b>${t("rsSt")}: ${t("rs_" + x.status)}</b><p class="mut">${esc(x.at.replace("T", " "))} · ${x.guests}</p><button type="button" class="btn ghost sm" id="rvc">${t("rsCancel")}</button></div>`; const c = d.querySelector("#rvc"); if (c) c.onclick = async () => { await api(`/reservations/${code}/cancel`, { method: "POST" }); localStorage.removeItem("rsv-" + SLUG); d.close() } }).catch(() => { });
  d.querySelector("#rvf").onsubmit = async e => {
    e.preventDefault(); const f = e.target; d.querySelector("#rve").textContent = ""; localStorage.cname = f.n.value;
    try { const r = await api("/reservations", { method: "POST", body: { name: f.n.value, phone: f.p.value, email: f.e.value, guests: +f.g.value, date: f.d.value, time: f.tm.value, note: f.no.value } }); localStorage.setItem("rsv-" + SLUG, r.code); d.querySelector("#rvf").innerHTML = `<h2>${t("rsT")}</h2><p>${esc(fx(t("rsOk"), { c: r.code }))}</p><button type="button" class="btn" id="rvx2">${t("rsX")}</button>`; d.querySelector("#rvx2").onclick = () => d.close() }
    catch (x) { d.querySelector("#rve").textContent = x.detail == "res_time" ? t("rsBad") : t("rsErr") }
  }
}
/* ---- estrellas (solo platos de ese pedido, cuando esta listo) */
const RATE = {}, RTXT = {};
function rateBox(o) {
  const old = document.getElementById("ratebox"); if (old) old.remove();
  if (!o.can_review) return; const host = document.querySelector("#view main"); if (!host) return;
  const seen = new Set(), its = o.lines.filter(l => !seen.has(l.item_id) && seen.add(l.item_id)), done = o.reviews || {}, all = its.every(l => done[l.item_id]);
  const box = document.createElement("div"); box.className = "card"; box.id = "ratebox"; box.style.marginTop = "12px";
  const row = l => { const cur = RATE[l.item_id] || done[l.item_id] || 0, nm = lname(l, "name", L); return `<div style="margin:10px 0"><b>${esc(nm)}</b><div role="radiogroup" aria-label="${esc(nm)}" style="display:flex;gap:4px;font-size:1.7rem;line-height:1">${[1, 2, 3, 4, 5].map(n => `<button type="button" data-rt="${l.item_id}" data-n="${n}" aria-label="${n}" style="background:none;border:0;padding:2px;cursor:pointer;color:${n <= cur ? "#e8a317" : "#8a8499"}">${n <= cur ? "★" : "☆"}</button>`).join("")}</div>${done[l.item_id] ? "" : `<input data-rc="${l.item_id}" maxlength="300" placeholder="${esc(t("rateC"))}" value="${esc(RTXT[l.item_id] || "")}" style="width:100%;margin-top:4px">`}</div>` };
  box.innerHTML = `<h3>${all ? t("rateThx") : t("rateH")}</h3>${its.map(row).join("")}${all ? "" : `<button class="btn" id="rsend" ${its.some(l => RATE[l.item_id]) ? "" : "disabled"}>${t("rateS")}</button>`}`;
  host.append(box);
  box.onclick = async e => {
    const b = e.target.closest("[data-rt]");
    if (b) { RATE[b.dataset.rt] = +b.dataset.n; rateBox(o); return }
    if (e.target.id == "rsend") {
      const code = localStorage.getItem("trk-" + SLUG), reviews = its.filter(l => RATE[l.item_id]).map(l => ({ item_id: l.item_id, rating: RATE[l.item_id], comment: RTXT[l.item_id] || "" }));
      try { await api(`/track/${code}/reviews`, { method: "POST", body: { reviews } }); reviews.forEach(r => { delete RATE[r.item_id]; delete RTXT[r.item_id] }); showTrack() } catch (x) { }
    }
  };
  box.oninput = e => { if (e.target.dataset.rc) RTXT[e.target.dataset.rc] = e.target.value }
}
/* ---- pedidos guardados sin conexion */
function pendBar() {
  let b = document.getElementById("pendbar");
  if (!PEND.length) { if (b) b.remove(); return }
  if (!b) { b = document.createElement("div"); b.id = "pendbar"; b.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:99;background:#b3341f;color:#fff;text-align:center;padding:12px;font-weight:700"; document.body.append(b) }
  b.textContent = fx(t("offOrder"), { n: PEND.length })
}
let pbusy = false;
async function flushPend() {
  if (pbusy || !PEND.length || !navigator.onLine) return; pbusy = true;
  while (PEND.length) {
    try { const r = await api("/orders", { method: "POST", body: PEND[0] }); PEND.shift(); localStorage.setItem("pend-" + SLUG, JSON.stringify(PEND)); localStorage.setItem("trk-" + SLUG, r.track_code); pendBar(); showTrack() }
    catch (x) { if (!x.status) break; PEND.shift(); localStorage.setItem("pend-" + SLUG, JSON.stringify(PEND)); pendBar() }
  }
  pbusy = false
}
addEventListener("online", flushPend); setInterval(flushPend, 10000);
