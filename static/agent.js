let ME = {}, D = {};
$("#lo").onclick = logout;
async function boot() {
  if (!TK) return logout();
  try {
    ME = await call("/api/account/me");
    if (ME.role != "agent") return location.href = "/platform";
    if (ME.must_change) return $("#pg").innerHTML = `<p class="card" style="border-color:var(--sun);margin-bottom:12px">First sign-in: choose your own password.</p>` + passwordForm(10);
    D = await call("/api/agent/overview")
  } catch (e) { return fail(e) }
  const k = (l, v) => `<div class="card kpi"><b>${v}</b><span>${l}</span></div>`;
  $("#pg").innerHTML = `<p class="mut" style="margin-bottom:10px">${esc(ME.name)} · your code <b>${esc(ME.code)}</b> (clients can type it when they register)</p>
  <div class="kg">${k("My clients", D.restaurants.length)}${k("Commission rate", D.commission_pct + "%")}${k("Earned", eur(D.earned_cents))}${k("Waiting to be paid to you", eur(D.due_cents))}</div>
  <h3>My clients</h3>${table(["Restaurant", "Owner", "Contact", "Status", "Valid until", ""], D.restaurants.map(r => `<tr><td><b>${esc(r.name)}</b></td><td>${esc(r.owner)}</td><td>${esc(r.contact_name)}<div class="mut">${esc(r.phone)} ${esc(r.city)}</div></td><td>${pill(r.status)}</td><td>${r.valid_until ? day(r.valid_until) : "—"}</td><td><button class="btn ghost sm" data-up="${r.id}">Upload receipt</button></td></tr>`), "No clients yet")}
  <h3>Register a new client</h3><p class="mut" style="margin-bottom:8px">The software admin checks it and gives the owner access.</p>
  <form class="card fg" id="nf"><div><label>Restaurant name</label><input name="restaurant_name" minlength="2" maxlength="60" required></div><div><label>Owner email</label><input name="email" type="email" required></div><div><label>Contact person</label><input name="contact_name" maxlength="60" required></div><div><label>Phone</label><input name="phone" maxlength="30" required></div><div><label>City</label><input name="city" maxlength="60"></div><div><label>Tables</label><input name="tables" type="number" min="0" max="50" value="10"></div><div><label>Currency</label><select name="currency" required>${curOptions(TZ_CUR[myTZ()] || "USD")}</select></div><div><label>Time zone</label><select name="timezone">${tzOptions(myTZ())}</select></div><div><label>Language</label><select name="language">${langOptions("en", LGL)}</select></div><button class="btn" style="grid-column:1/-1">Send to admin</button></form>
  <h3>Receipts sent</h3>${table(["Date", "Restaurant", "Amount", "Status"], D.proofs.map(p => `<tr><td>${day(p.at)}</td><td>${esc(p.restaurant)}</td><td>${eur(p.amount_cents)}</td><td>${pill(p.status)} ${esc(p.review_note)}</td></tr>`), "None")}
  <h3>Commissions</h3>${table(["Date", "Restaurant", "Payment", "Your commission", ""], D.payments.map(p => `<tr><td>${day(p.at)}</td><td>${esc(p.restaurant)}</td><td>${eur(p.amount_cents)}</td><td>${eur(p.commission_cents)}</td><td>${p.paid ? pill("approved").replace("approved", "paid") : pill("pending")}</td></tr>`), "None yet")}
  <h3>My account</h3>${passwordForm(10)}${twofaBox(ME)}`
}
document.addEventListener("click", e => { const b = e.target.closest("[data-up]"); if (b) { const r = D.restaurants.find(x => x.id == b.dataset.up); popup(`<h2>Receipt for ${esc(r.name)}</h2>${proofForm(r.id, "Send receipt")}`) } });
document.addEventListener("submit", async e => {
  const f = e.target;
  try {
    if (f.id == "nf") { e.preventDefault(); const v = Object.fromEntries(new FormData(f)); v.tables = parseInt(v.tables) || 0; await call("/api/agent/restaurants", "POST", v); alert("Sent. The admin will review it."); boot() }
    else if (f.dataset.proof) { e.preventDefault(); const [url, file] = proofUrl(`/api/agent/restaurants/${f.dataset.proof}/proofs`, f); await call(url, "POST", file); $("#dg").close(); alert("Receipt sent"); boot() }
  } catch (x) { fail(x) }
});
boot();
