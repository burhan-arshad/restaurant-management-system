const P = "/api/platform", FT = ["invoices", "team_roles", "table_alerts", "cash_close", "weekly_menu", "ar_3d", "delivery", "reservations", "reviews", "branches", "menu_import"],
  FL = { invoices: "Invoices", team_roles: "Cashier and waiter accounts", table_alerts: "Call a waiter", cash_close: "Cash closing", weekly_menu: "Weekly menu + QR", ar_3d: "3D / AR dish view", delivery: "Delivery orders", reservations: "Table reservations", reviews: "Dish star ratings", branches: "Multiple branches", menu_import: "Excel/CSV menu import" };
const TABS = [["home", "Overview"], ["appr", "Approvals"], ["rest", "Restaurants"], ["users", "Users"], ["pay", "Payments"], ["agents", "Agents"], ["plans", "Plans"], ["sys", "Database & backups"], ["acc", "My account"], ["log", "Activity log"]];
let TAB = sessionStorage.ptab || "home", ME = {}, R = [], PL = [], AG = [], USERS = [], PAYS = [], PROOFS = [], Q = "", MON = "", CURR = null;
const num = v => parseInt(v) || 0, cents = v => Math.round(parseFloat(v || 0) * 100) || 0;
const opts = (list, sel) => list.map(([v, l]) => `<option value="${esc(v)}" ${v == sel ? "selected" : ""}>${esc(l)}</option>`).join("");
const planOpts = sel => opts(PL.map(p => [p.code, p.name]), sel);

$("#lo").onclick = logout;
$("#lf").onsubmit = async e => {
  e.preventDefault(); $("#er").textContent = "";
  const r = await fetch(P + "/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: $("#em").value, password: $("#pw").value, code: $("#code").value }) });
  const d = await r.json().catch(() => ({}));
  if (r.ok) { if (d.role != "admin") return location.href = d.url; TK = d.token; sessionStorage.pt = TK; return boot() }
  if (String(d.detail).startsWith("2fa")) { $("#cw").hidden = false; $("#code").focus(); $("#er").textContent = d.detail == "2fa_invalid" ? "Wrong code" : "" }
  else $("#er").textContent = r.status == 429 ? "Too many attempts. Wait 15 minutes." : "Wrong email or password."
};
async function boot() {
  if (!TK) return $("#lf").hidden = false;
  try { ME = await call("/api/account/me") } catch (e) { return }
  if (ME.role != "admin") return location.href = "/agent";
  try { const st0 = await call(P + "/settings"); setCur(st0.billing_currency) } catch (e) { }
  $("#lf").hidden = true; $("#app").hidden = false; $("#lo").hidden = false;
  if (ME.must_change) { $("#nav").innerHTML = ""; return $("#pg").innerHTML = `<p class="card" style="border-color:var(--sun);margin-bottom:12px">First sign-in: choose your own password before using the panel.</p>` + passwordForm(12) }
  $("#nav").innerHTML = TABS.map(([k, l]) => `<button data-tab="${k}">${l}</button>`).join("");
  show(TAB)
}
async function show(t) {
  TAB = TABS.some(x => x[0] == t) ? t : "home"; sessionStorage.ptab = TAB;
  document.querySelectorAll("#nav button").forEach(b => b.classList.toggle("on", b.dataset.tab == TAB));
  try { [R, PL, AG] = await Promise.all([call(P + "/restaurants"), call(P + "/plans"), call(P + "/agents")]); await VIEW[TAB]() } catch (e) { fail(e) }
}
const restRow = r => `<tr><td><b>${esc(r.name)}</b><div class="mut">/r/${esc(r.slug)}</div></td><td>${esc(r.owner)}<div class="mut">${esc(r.contact_name)} ${esc(r.phone)} ${esc(r.city)}</div></td><td>${pill(r.effective)}</td><td>${esc(r.plan_name)}<div class="mut">until ${r.valid_until ? day(r.valid_until) : "no limit"}</div></td><td>${r.orders} orders<div class="mut">${r.tables} tables · ${r.staff} staff</div></td><td>${esc(r.agent || "—")}</td><td><button class="btn sm" data-open="${r.id}">Manage</button></td></tr>`;
const REST_HEAD = ["Restaurant", "Owner / contact", "Status", "Subscription", "Usage", "Agent", ""];

const VIEW = {
  async home() {
    const d = await call(P + "/dashboard"), c = d.counts || {}, k = (l, v) => `<div class="card kpi"><b>${v}</b><span>${l}</span></div>`;
    $("#pg").innerHTML = `${ME.totp_enabled ? "" : `<p class="card" style="border-color:var(--tom);margin-bottom:12px">Two-step verification is OFF. Turn it on in <b>My account</b>.</p>`}
    <div class="kg">${k("Waiting for approval", c.pending || 0)}${k("Receipts to check", d.pending_proofs.length)}${k("Restaurants", d.total)}${k("Active", c.active || 0)}${k("On trial", c.trial || 0)}${k("Expired / late", (c.expired || 0) + (c.past_due || 0))}${k("User accounts", d.users)}${k("Agents", d.agents)}${k("Monthly recurring", eur(d.mrr_cents))}${k("Received this month", eur(d.revenue_month_cents))}${k("Received total", eur(d.revenue_total_cents))}${k("Commission to pay", eur(d.commission_due_cents))}</div>
    <h3>Expiring in 7 days</h3>${table(REST_HEAD, d.expiring.map(restRow), "None")}<h3>Overdue</h3>${table(REST_HEAD, d.overdue.map(restRow), "None")}
    <h3>Plan requests from owners</h3>${table(["When", "Restaurant", "Plan", "Amount", ""], d.requests.map(q => `<tr><td>${when(q.at)}</td><td>${esc(q.restaurant)}</td><td>${esc(q.plan)} (${esc(q.cycle)})</td><td>${eur(q.amount_cents || 0)}</td><td><button class="btn ghost sm" data-open="${q.restaurant_id}">Manage</button></td></tr>`), "None")}`
  },
  async appr() {
    const waiting = R.filter(r => r.status == "pending");
    $("#pg").innerHTML = `<p class="mut">Nobody can sign in to a new restaurant until you approve it here. Check the person and the payment first.</p>
    <h3>New requests (${waiting.length})</h3>${table(["Restaurant", "Owner", "Contact", "Agent", "Requested", ""], waiting.map(r => `<tr><td><b>${esc(r.name)}</b></td><td>${esc(r.owner)}</td><td>${esc(r.contact_name)}<div class="mut">${esc(r.phone)} ${esc(r.city)}</div></td><td>${esc(r.agent || "direct")}</td><td>${day(r.created)}</td><td><button class="btn sm" data-open="${r.id}">Review</button></td></tr>`), "No requests waiting")}
    <h3>Add a restaurant yourself</h3><form class="card fg" id="newf"><div><label>Restaurant name</label><input name="restaurant_name" minlength="2" maxlength="60" required></div><div><label>Owner email</label><input name="email" type="email" required></div><div><label>Contact person</label><input name="contact_name" maxlength="60"></div><div><label>Phone</label><input name="phone" maxlength="30"></div><div><label>City</label><input name="city" maxlength="60"></div><div><label>Tables</label><input name="tables" type="number" min="0" max="50" value="10"></div><div><label>Currency</label><select name="currency" required>${curOptions(TZ_CUR[myTZ()] || "USD")}</select></div><div><label>Time zone</label><select name="timezone">${tzOptions(myTZ())}</select></div><div><label>Language</label><select name="language">${langOptions("en", LGL)}</select></div><div><label>Plan</label><select name="plan">${planOpts("trial")}</select></div><div><label>Trial days</label><input name="trial_days" type="number" min="0" max="365" value="30"></div><div><label>Or paid months</label><input name="months" type="number" min="0" max="36" value="0"></div><div><label>Agent</label><select name="agent_id">${opts([["", "none"], ...AG.map(a => [a.id, a.name])], "")}</select></div><button class="btn" style="grid-column:1/-1">Create and approve</button></form>`
  },
  rest() {
    const draw = () => { const L = R.filter(r => !Q || [r.name, r.slug, r.owner, r.phone, r.city, r.agent, r.effective].join(" ").toLowerCase().includes(Q)); $("#rl").innerHTML = table(REST_HEAD, L.map(restRow), "No restaurants") };
    $("#pg").innerHTML = `<input id="q" placeholder="Search name, email, phone, city, agent, status" value="${esc(Q)}" style="width:100%;margin-bottom:10px"><div id="rl"></div>`;
    $("#q").oninput = e => { Q = e.target.value.toLowerCase(); draw() }; draw()
  },
  async users() {
    USERS = await call(P + "/users");
    const draw = q => $("#ul").innerHTML = table(["Login ID", "Restaurant", "Role", "2-step", "Last sign-in", ""], USERS.filter(u => !q || (u.login_id + u.restaurant + u.role).toLowerCase().includes(q)).map(userRow), "No users");
    $("#pg").innerHTML = `<p class="mut">${USERS.length} accounts. Passwords are stored encrypted and cannot be read by anyone; you can only reset them.</p><input id="q" placeholder="Search" style="width:100%;margin:8px 0"><div id="ul"></div>`;
    $("#q").oninput = e => draw(e.target.value.toLowerCase()); draw("")
  },
  async pay() {
    [PAYS, PROOFS] = await Promise.all([call(P + "/payments?month=" + MON), call(P + "/proofs")]);
    const wait = PROOFS.filter(p => p.status == "pending");
    $("#pg").innerHTML = `<h3>Receipts waiting for you (${wait.length})</h3>${table(["Restaurant", "Uploaded by", "Amount", "Months", "Method / reference", "File", "Decision"], wait.map(p => `<tr><td>${esc(p.restaurant)}</td><td>${esc(p.by)}<div class="mut">${esc(p.by_role)} · ${day(p.at)}</div></td><td>${eur(p.amount_cents)}</td><td>${p.months}</td><td>${esc(p.method)} ${esc(p.reference)}</td><td><button class="btn ghost sm" data-file="${p.id}">Download</button></td><td><button class="btn sm" data-ok="${p.id}">Accept</button> <button class="btn tom sm" data-no="${p.id}">Reject</button></td></tr>`), "Nothing to check")}
    <h3>Payments</h3><div class="row" style="margin-bottom:10px"><input id="pm" type="month" value="${esc(MON)}"><button class="btn ghost" id="csv">Download CSV</button></div>
    <p class="mut">${PAYS.length} payments · total ${eur(PAYS.reduce((a, p) => a + p.amount_cents, 0))} · ${PAYS.filter(p => !p.proof_id).length} without a receipt</p>
    ${table(["Date", "Restaurant", "Amount", "Method", "Receipt uploaded?", "Agent commission"], PAYS.map(p => `<tr><td>${day(p.at)}</td><td>${esc(p.restaurant)}<div class="mut">${esc(p.plan)} +${p.months}m</div></td><td>${eur(p.amount_cents)}</td><td>${esc(p.method)}<div class="mut">${esc(p.reference)}</div></td><td>${p.proof_id ? `<span class="pill p-paid">yes</span> <button class="btn ghost sm" data-file="${p.proof_id}">Download</button>` : `<span class="pill p-unpaid">no</span> <label class="btn ghost sm">Upload<input type="file" hidden data-attach="${p.id}" accept=".pdf,image/png,image/jpeg,image/webp"></label>`}</td><td>${p.agent ? `${esc(p.agent)}<div class="mut">${eur(p.commission_cents)} ${p.commission_paid ? "paid" : "due"}</div>` : "—"}</td></tr>`), "No payments")}`;
    $("#pm").onchange = e => { MON = e.target.value; show("pay") };
    $("#csv").onclick = () => download(P + "/payments.csv?month=" + MON, "payments.csv").catch(fail)
  },
  agents() {
    $("#pg").innerHTML = `<p class="mut">Agents sign in on the home page. They can request new restaurants and upload payment receipts for their own clients. They cannot approve anything or see other agents' clients.</p>
    ${table(["Agent", "Code", "Commission", "Clients", "Earned", "Due", "Last sign-in", ""], AG.map(a => `<tr><td><b>${esc(a.name)}</b> ${a.active ? "" : pill("blocked")}<div class="mut">${esc(a.email)} ${esc(a.phone)}</div></td><td><code>${esc(a.code)}</code></td><td>${a.commission_pct}%</td><td>${a.restaurants}</td><td>${eur(a.earned_cents)}</td><td>${eur(a.due_cents)}</td><td>${when(a.last_login)}</td><td><button class="btn ghost sm" data-ag="${a.id}">Manage</button></td></tr>`), "No agents yet")}
    <h3>Add an agent</h3><form class="card fg" id="agf"><div><label>Name</label><input name="name" minlength="2" maxlength="60" required></div><div><label>Email</label><input name="email" type="email" required></div><div><label>Phone</label><input name="phone" maxlength="30"></div><div><label>Commission %</label><input name="commission_pct" type="number" min="0" max="100" value="10"></div><button class="btn" style="grid-column:1/-1">Create agent</button></form>`
  },
  plans() {
    $("#pg").innerHTML = `<button class="btn" data-plan="" style="margin-bottom:12px">+ New plan</button>` + table(["Plan", "Price", "Limits", "Features", "Restaurants", ""], PL.map(p => `<tr><td><b>${esc(p.name)}</b> <span class="mut">${esc(p.code)}</span><div class="mut">${p.active ? "" : "inactive "}${p.public ? "" : "hidden"}</div></td><td>${eur(p.price_month_cents)}/mo<div class="mut">${eur(p.price_year_cents)}/yr · trial ${p.trial_days}d</div></td><td>${p.max_tables} tables · ${p.max_staff} staff</td><td>${FT.filter(f => p.features[f]).map(f => FL[f]).join(", ") || "—"}<div class="mut">Not included: ${FT.filter(f => !p.features[f]).map(f => FL[f]).join(", ") || "none"}</div></td><td>${p.restaurants}</td><td><button class="btn ghost sm" data-plan="${esc(p.code)}">Edit</button></td></tr>`))
  },
  async sys() {
    const [s, st] = await Promise.all([call(P + "/system"), call(P + "/settings")]), yes = v => `<span class="pill ${v ? "p-paid" : "p-unpaid"}">${v ? "yes" : "no"}</span>`, li = (a, b) => `<div class="li"><span>${a}</span><b style="word-break:break-all">${b}</b></div>`;
    $("#pg").innerHTML = `<h3>Where your data lives</h3><div class="card">${li("Database", esc(s.database))}${li("Database location", esc(s.location))}${li("Database size", mb(s.size_bytes))}${li("Uploaded 3D models and receipts", esc(s.uploads_dir))}${li("Uploads size", mb(s.uploads_bytes))}${li("Backups folder", esc(s.backup_dir))}${li("Last full backup", when(s.last_backup))}${li("Free disk space", mb(s.disk_free_bytes) + " of " + mb(s.disk_total_bytes))}</div>
    <h3>Records</h3><div class="kg">${Object.entries(s.rows).map(([k, v]) => `<div class="card kpi"><b>${v}</b><span>${esc(k)}</span></div>`).join("")}</div>
    <h3>Backups</h3><div class="row"><button class="btn" id="bkrun">Back up now</button><button class="btn ghost" id="bkdl">Download everything</button></div><p class="mut" style="margin-top:8px">A backup also runs automatically every day. Keep a copy on another computer or cloud drive: a backup on the same server is lost with the server.</p>
    ${table(["File", "Size"], s.backups.map(b => `<tr><td>${esc(b.name)}</td><td>${mb(b.size)}</td></tr>`), "No backups yet")}
    <h3>Money and payment details</h3><form class="card fg" id="bsf"><div><label>Currency of your subscription prices</label><select name="billing_currency">${curOptions(st.billing_currency)}</select></div><div style="grid-column:1/-1"><label>How owners pay you (bank account, wallet number, link...). Shown on their Subscription screen.</label><textarea name="payment_instructions" rows="4" maxlength="1500">${esc(st.payment_text)}</textarea></div><button class="btn" style="grid-column:1/-1">Save</button></form>
    <h3>Email</h3><div class="card"><p class="mut">Provider: <b>${esc(st.mail_provider || "none")}</b>. Set BREVO_API_KEY (or RESEND_API_KEY) and MAIL_FROM in your server settings. Render free blocks normal SMTP.</p><form id="mtf" class="row" style="margin-top:10px"><input name="to" type="email" placeholder="Send a test email to..." required><button class="btn ghost">Send test</button></form></div>
    <h3>Server settings</h3><div class="card">${li("Production mode", yes(st.production))}${li("Own SECRET_KEY set", yes(st.secret_key))}${li("Public address", esc(st.public_url || "not set"))}${li("Email (SMTP)", yes(st.smtp))}${li("Payment instructions shown to owners", yes(st.instructions))}${li("Stripe", yes(st.stripe))}${li("Your address as the server sees it", esc(st.your_ip))}${li("TRUST_PROXY", esc(st.trust_proxy || "not set"))}</div><p class="mut" style="margin-top:6px">If every visitor shows the same address, rate limits would hit everyone. Behind Render keep TRUST_PROXY=1 and check that this shows your real address.</p><button class="btn ghost" id="rem" style="margin-top:10px">Send due payment reminders now</button>`;
    $("#bkrun").onclick = async () => { try { const r = await call(P + "/system/backup", "POST"); alert(`Backup done (${r.restaurants} restaurants)`); show("sys") } catch (e) { fail(e) } };
    $("#bkdl").onclick = () => { popup(`<h2>Download everything</h2><p class="mut">This file contains every restaurant's data. Keep it private.</p><form id="dlf" style="display:grid;gap:10px;margin-top:10px"><input name="p" type="password" placeholder="Your password again" required><button class="btn">Download</button></form>`) };
    $("#bsf").onsubmit = async e => { e.preventDefault(); const f = e.target; try { await call(P + "/settings", "PUT", { billing_currency: f.billing_currency.value, payment_instructions: f.payment_instructions.value }); setCur(f.billing_currency.value); alert("Saved") } catch (x) { fail(x) } };
    $("#mtf").onsubmit = async e => { e.preventDefault(); try { await call(P + "/mail/test", "POST", { to: e.target.to.value }); alert("Test email sent") } catch (x) { fail(x) } };
    $("#pg").insertAdjacentHTML("beforeend", '<h3>Automatic translation (Gemini)</h3><div class="card" id="aip">Loading…</div><h3>Languages</h3><div class="card" id="lgp">Loading…</div>'); aiPanel(); langPanel();
    $("#rem").onclick = async () => { try { const r = await call(P + "/reminders/run", "POST"); alert(`Sent: ${r.sent}${r.smtp ? "" : " (email not configured)"}`) } catch (e) { fail(e) } }
  },
  acc() { $("#pg").innerHTML = `<p class="mut" style="margin-bottom:10px">Signed in as <b>${esc(ME.email)}</b></p>` + passwordForm(12) + twofaBox(ME) },
  async log() { const L = await call(P + "/log?limit_=300"), names = Object.fromEntries(R.map(r => [r.id, r.name])); $("#pg").innerHTML = table(["When", "Action", "Restaurant", "Detail"], L.map(x => `<tr><td>${when(x.at)}</td><td>${esc(x.action)}</td><td>${esc(names[x.restaurant_id] || "")}</td><td style="word-break:break-all">${esc(x.detail)}</td></tr>`), "Empty") }
};
const userRow = u => `<tr><td><b>${esc(u.login_id)}</b></td><td>${esc(u.restaurant)}</td><td>${esc(u.role)}</td><td>${u.totp ? "on" : "off"}</td><td>${when(u.last_login)}</td><td><button class="btn ghost sm" data-upw="${u.id}" data-name="${esc(u.login_id)}">Reset password</button> <button class="btn ghost sm" data-udel="${u.id}" data-name="${esc(u.login_id)}">Delete</button></td></tr>`;

async function openRest(id) {
  const r = await call(`${P}/restaurants/${id}`); CURR = r; const u = r.usage, locked = r.status == "pending" || r.status == "blocked", plan = PL.find(p => p.code == r.plan);
  const sug = plan ? (Math.round((r.cycle == "year" ? plan.price_year_cents : plan.price_month_cents) * (100 - r.discount_pct) / 100) / 100).toFixed(2) : "";
  popup(`<h2>${esc(r.name)} ${pill(r.effective)}</h2><p class="mut">/r/${esc(r.slug)} · ${esc(r.owner)} · ${esc(r.contact_name)} ${esc(r.phone)} ${esc(r.city)} · agent: ${esc(r.agent || "none")} · since ${day(r.created)}</p>
  ${locked ? `<div class="card" style="border-color:var(--pist);margin:12px 0"><h3>${r.status == "pending" ? "Approve this restaurant" : "Unblock and approve"}</h3><form id="apf" class="fg"><div><label>Plan</label><select name="plan">${planOpts(r.plan)}</select></div><div><label>Trial days</label><input name="trial_days" type="number" min="0" max="365" value="30"></div><div><label>Or paid months</label><input name="months" type="number" min="0" max="36" value="0"></div><button class="btn" style="grid-column:1/-1">Approve: give access</button></form>${r.payments.length ? '<p class="mut" style="margin-top:8px">A payment is already recorded: the paid time and plan are kept.</p>' : ""}</div>` : ""}
  <h3>What they use</h3><div class="kg">${[["Dishes", u.dishes], ["3D models", u.dishes_with_3d_model], ["Tables", u.tables], ["Orders (30 days)", u.orders_last_30_days], ["Sales (30 days)", money(u.sales_last_30_days_cents, r.currency)], ["Invoices", u.invoices_issued], ["Table calls", u.table_calls], ["Days closed", u.days_closed], ["Storage", mb(u.storage_bytes)]].map(([l, v]) => `<div class="card kpi"><b>${v}</b><span>${l}</span></div>`).join("")}</div>
  <h3>Accounts</h3>${table(["Login ID", "Restaurant", "Role", "2-step", "Last sign-in", ""], r.users.map(userRow))}
  <h3>Subscription</h3><form id="rf" class="fg"><div><label>Plan</label><select name="plan">${planOpts(r.plan)}</select></div><div><label>Cycle</label><select name="billing_cycle">${opts([["month", "month"], ["year", "year"]], r.cycle)}</select></div>${r.status == "pending" ? "" : `<div><label>Status</label><select name="status">${opts(["trial", "active", "suspended", "cancelled", "blocked"].map(x => [x, x]), r.status)}</select></div><div><label>Valid until</label><input name="valid_until" type="date" value="${esc(r.valid_until)}"></div>`}<div><label>Max tables</label><input name="max_tables" type="number" value="${r.max_tables}"></div><div><label>Max staff</label><input name="max_staff" type="number" value="${r.max_staff}"></div><div><label>Discount %</label><input name="discount_pct" type="number" min="0" max="100" value="${r.discount_pct}"></div><div><label>Agent</label><select name="agent_id">${opts([["", "none"], ...AG.map(a => [a.id, a.name])], r.agent_id || "")}</select></div><div><label>Contact</label><input name="contact_name" value="${esc(r.contact_name)}"></div><div><label>Phone</label><input name="phone" value="${esc(r.phone)}"></div><div><label>City</label><input name="city" value="${esc(r.city)}"></div><div style="grid-column:1/-1"><label>Private notes (only you)</label><textarea name="notes" rows="2" maxlength="500">${esc(r.notes)}</textarea></div><button class="btn" style="grid-column:1/-1">Save</button></form>
  <h3>Payments and receipts</h3>${table(["Date", "Amount", "Method", "Receipt"], r.payments.map(p => `<tr><td>${day(p.at)}</td><td>${eur(p.amount_cents)}</td><td>${esc(p.method)} ${esc(p.reference)}</td><td>${p.proof_id ? `<button class="btn ghost sm" data-file="${p.proof_id}">Download</button>` : pill("pending").replace("pending", "missing")}</td></tr>`), "No payments yet")}
  ${r.proofs.filter(p => p.status != "approved").length ? table(["Uploaded receipt", "Amount", "Status", ""], r.proofs.filter(p => p.status != "approved").map(p => `<tr><td>${day(p.at)} by ${esc(p.by)}</td><td>${eur(p.amount_cents)}</td><td>${pill(p.status)} ${esc(p.review_note)}</td><td><button class="btn ghost sm" data-file="${p.id}">Download</button> ${p.status == "pending" ? `<button class="btn sm" data-ok="${p.id}">Accept</button> <button class="btn tom sm" data-no="${p.id}">Reject</button>` : ""}</td></tr>`)) : ""}
  <h3>Record a payment you received</h3><form id="pf" class="fg"><div><label>Amount (${CUR})</label><input name="a" type="number" step="0.01" min="0" value="${sug}" required></div><div><label>Method</label><select name="method">${opts([["bank", "Bank transfer"], ["wallet", "Mobile wallet"], ["card", "Card"], ["cash", "Cash"], ["online", "Online payment"], ["other", "Other"]], "bank")}</select></div><div><label>Months</label><input name="months" type="number" min="0" max="36" value="${r.cycle == "year" ? 12 : 1}"></div><div><label>Reference</label><input name="reference" maxlength="100"></div><div style="grid-column:1/-1"><label>Receipt (optional, PDF or image)</label><input name="file" type="file" accept=".pdf,image/png,image/jpeg,image/webp"></div><button class="btn" style="grid-column:1/-1">Record and extend subscription</button></form>
  <h3>Free extra days</h3><form id="ef" class="fg"><div><label>Days</label><input name="days" type="number" min="1" max="365" value="7" required></div><div><label>Reason</label><input name="reason" maxlength="200"></div><button class="btn ghost" style="grid-column:1/-1">Add days</button></form>
  <h3>Actions</h3><div class="acts">${locked ? "" : `<button class="btn sm" data-imp="${r.id}">Open as owner (support)</button>`}<button class="btn ghost sm" data-exp="${r.id}">Export data</button><button class="btn ghost sm" data-email="${r.id}">Change owner email</button>${r.status == "blocked" ? "" : `<button class="btn tom sm" data-block="${r.id}">Block completely</button>`}<button class="btn tom sm" data-delr="${r.id}">Delete</button></div>`)
}
function openPlan(code) {
  const p = PL.find(x => x.code == code) || { code: "", name: "", description: "", price_month_cents: 0, price_year_cents: 0, trial_days: 0, max_tables: 20, max_staff: 5, features: Object.fromEntries(FT.map(f => [f, true])), active: true, public: true, sort: 0, pay_link_month: "", pay_link_year: "" }, n = !code;
  popup(`<h2>${n ? "New plan" : "Edit plan"}</h2><form id="plf" data-new="${n ? 1 : ""}" class="fg"><div><label>Code</label><input name="code" value="${esc(p.code)}" pattern="[a-z0-9_\\-]{2,20}" ${n ? "" : "readonly"} required></div><div><label>Name</label><input name="name" value="${esc(p.name)}" required></div><div style="grid-column:1/-1"><label>Description</label><input name="description" value="${esc(p.description)}"></div><div><label>Price / month (€)</label><input name="pm" type="number" step="0.01" value="${p.price_month_cents / 100}"></div><div><label>Price / year (€)</label><input name="py" type="number" step="0.01" value="${p.price_year_cents / 100}"></div><div><label>Trial days</label><input name="trial_days" type="number" value="${p.trial_days}"></div><div><label>Max tables</label><input name="max_tables" type="number" value="${p.max_tables}"></div><div><label>Max staff</label><input name="max_staff" type="number" value="${p.max_staff}"></div><div><label>Order</label><input name="sort" type="number" value="${p.sort}"></div>
  <div style="grid-column:1/-1" class="row">${FT.map(f => `<label class="tg"><input type="checkbox" name="f_${f}" ${p.features[f] ? "checked" : ""}> ${FL[f]}</label>`).join("")}<label class="tg"><input type="checkbox" name="active" ${p.active ? "checked" : ""}> active</label><label class="tg"><input type="checkbox" name="public" ${p.public ? "checked" : ""}> public</label></div><div style="grid-column:1/-1"><label>Payment link / month (https)</label><input name="pay_link_month" value="${esc(p.pay_link_month)}"></div><div style="grid-column:1/-1"><label>Payment link / year</label><input name="pay_link_year" value="${esc(p.pay_link_year)}"></div>${n ? "" : `<label class="tg" style="grid-column:1/-1"><input type="checkbox" name="apply"> apply table/staff limits to restaurants already on this plan</label>`}<button class="btn" style="grid-column:1/-1">Save plan</button></form>${n ? "" : `<button type="button" class="btn tom sm" data-pdel="${esc(p.code)}" style="margin-top:10px">Delete plan</button>`}`)
}
function openAgent(id) {
  const a = AG.find(x => x.id == id);
  popup(`<h2>${esc(a.name)}</h2><p class="mut">${esc(a.email)} · code ${esc(a.code)}</p><form id="age" data-id="${a.id}" class="fg"><div><label>Name</label><input name="name" value="${esc(a.name)}"></div><div><label>Phone</label><input name="phone" value="${esc(a.phone)}"></div><div><label>Commission % (new payments)</label><input name="commission_pct" type="number" min="0" max="100" value="${a.commission_pct}"></div><label class="tg"><input type="checkbox" name="active" ${a.active ? "checked" : ""}> can sign in</label><button class="btn" style="grid-column:1/-1">Save</button></form><div class="acts" style="margin-top:12px"><button class="btn ghost sm" data-agpw="${a.id}">Reset password</button><button class="btn sm" data-agpay="${a.id}">Mark ${eur(a.due_cents)} commission as paid</button></div>`)
}
const refresh = async () => { await show(TAB); if ($("#dg").open && CURR) await openRest(CURR.id) };
$("#dg").addEventListener("close", () => CURR = null);

document.addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return; const d = b.dataset;
  try {
    if (d.tab) show(d.tab);
    else if (d.open) await openRest(d.open);
    else if (d.plan !== undefined) openPlan(d.plan);
    else if (d.ag) openAgent(d.ag);
    else if (d.file) await download(`${P}/proofs/${d.file}/file`, "receipt-" + d.file);
    else if (d.ok) {
      const p = (CURR ? CURR.proofs : PROOFS).find(x => x.id == d.ok), a = prompt("Amount received (" + CUR + "). Check the receipt first.", (p.amount_cents / 100).toFixed(2)); if (a === null) return;
      const m = prompt("Months to add to the subscription", p.months); if (m === null) return;
      const r = await call(`${P}/proofs/${d.ok}/approve`, "POST", { amount_cents: cents(a.replace(",", ".")), months: num(m) });
      if (r.still_pending_approval) alert("Payment saved. This restaurant still needs your approval before anyone can sign in."); await refresh()
    }
    else if (d.no) { const why = prompt("Why is this receipt rejected?"); if (why !== null) { await call(`${P}/proofs/${d.no}/reject`, "POST", { reason: why }); await refresh() } }
    else if (d.upw) { if (confirm(`Reset the password of ${d.name}? Their 2-step verification is also turned off.`)) { const r = await call(`${P}/users/${d.upw}/reset-password`, "POST"); CURR = null; secretBox("New password", d.name, r.temp_password) } }
    else if (d.udel) { if (confirm(`Delete the account ${d.name}?`)) { await call(`${P}/users/${d.udel}`, "DELETE"); await refresh() } }
    else if (d.imp) { const r = await call(`${P}/restaurants/${d.imp}/impersonate`, "POST"); window.open(r.url, "_blank", "noopener") }
    else if (d.exp) await download(`${P}/restaurants/${d.exp}/export`, CURR.slug + "-export.json.gz");
    else if (d.email) { const v = prompt("New owner email", CURR.owner); if (v) { await call(`${P}/restaurants/${d.email}/owner-email`, "POST", { email: v }); await refresh() } }
    else if (d.block) { const why = prompt("Block this restaurant? Nobody will be able to sign in. Reason:"); if (why !== null) { await call(`${P}/restaurants/${d.block}/reject`, "POST", { reason: why }); await refresh() } }
    else if (d.delr) {
      const c = prompt(`This erases the restaurant for ever. Type its code to confirm: ${CURR.slug}`); if (!c) return;
      const pw = prompt("Your admin password"); if (!pw) return; const force = confirm("Also delete its invoices and subscription payments (if it has any)? They are normally kept for the records. This cannot be undone.\n\nOK = delete everything, Cancel = keep them (the delete is refused if records exist)"); await call(`${P}/restaurants/${d.delr}/delete`, "POST", { confirm: c, password: pw, force }); $("#dg").close(); show(TAB)
    }
    else if (d.pdel) { if (confirm("Delete plan " + d.pdel + "?")) { await call(`${P}/plans/${d.pdel}`, "DELETE"); $("#dg").close(); show("plans") } }
    else if (d.agpw) { const a = AG.find(x => x.id == d.agpw), r = await call(`${P}/agents/${d.agpw}/reset-password`, "POST"); secretBox("New agent password", a.email, r.temp_password) }
    else if (d.agpay) { if (confirm("Have you really paid this commission?")) { await call(`${P}/agents/${d.agpay}/pay-commissions`, "POST"); $("#dg").close(); show("agents") } }
  } catch (x) { fail(x) }
});
document.addEventListener("change", async e => {
  const t = e.target;
  if (t.dataset.attach && t.files[0]) { try { await call(`${P}/payments/${t.dataset.attach}/proof?file_name=${encodeURIComponent(t.files[0].name.slice(0, 120))}`, "POST", t.files[0]); await refresh() } catch (x) { fail(x) } }
  else if (t.name == "plan" && t.form && t.form.id == "rf") { const p = PL.find(x => x.code == t.value); if (p) { t.form.max_tables.value = p.max_tables; t.form.max_staff.value = p.max_staff } }
});
const formData = f => Object.fromEntries(new FormData(f));
document.addEventListener("submit", async e => {
  const f = e.target; if (!["newf", "apf", "rf", "pf", "ef", "plf", "agf", "age", "dlf"].includes(f.id)) return; e.preventDefault();
  const done = (title, r) => r.temp_password ? (CURR = null, secretBox(title, r.owner, r.temp_password, r.emailed ? '<p class="mut">An email was also sent (without the password).</p>' : "")) : ($("#dg").open && $("#dg").close(), alert(title));
  try {
    if (f.id == "newf") { const v = formData(f); for (const k of ["tables", "trial_days", "months"]) v[k] = num(v[k]); v.agent_id = v.agent_id ? +v.agent_id : null; const r = await call(P + "/restaurants", "POST", v); await show("appr"); done("Restaurant created", r) }
    else if (f.id == "apf") { const r = await call(`${P}/restaurants/${CURR.id}/approve`, "POST", { plan: f.plan.value, trial_days: num(f.trial_days.value), months: num(f.months.value) }); await show(TAB); done("Approved: they can sign in now", r) }
    else if (f.id == "rf") { const v = formData(f); for (const k of ["max_tables", "max_staff", "discount_pct"]) v[k] = num(v[k]); v.agent_id = v.agent_id ? +v.agent_id : null; await call(`${P}/restaurants/${CURR.id}`, "PATCH", v); await refresh(); alert("Saved") }
    else if (f.id == "pf") {
      const r = await call(`${P}/restaurants/${CURR.id}/payments`, "POST", { amount_cents: cents(f.a.value), method: f.method.value, months: num(f.months.value), reference: f.reference.value });
      if (f.file.files[0]) try { await call(`${P}/payments/${r.payment_id}/proof`, "POST", f.file.files[0]) } catch (x) { alert("Payment saved, but the receipt was not accepted: " + x.message) }
      await refresh()
    }
    else if (f.id == "ef") { await call(`${P}/restaurants/${CURR.id}/extend`, "POST", { days: num(f.days.value), reason: f.reason.value }); await refresh() }
    else if (f.id == "plf") {
      const v = { code: f.elements.code.value, name: f.elements.name.value, description: f.description.value, price_month_cents: cents(f.pm.value), price_year_cents: cents(f.py.value), trial_days: num(f.trial_days.value), max_tables: num(f.max_tables.value), max_staff: num(f.max_staff.value), sort: num(f.sort.value), active: f.elements.active.checked, public: f.elements.public.checked, pay_link_month: f.pay_link_month.value, pay_link_year: f.pay_link_year.value, features: {} }; FT.forEach(k => v.features[k] = f.elements["f_" + k].checked);
      if (f.dataset.new) await call(P + "/plans", "POST", v); else await call(`${P}/plans/${v.code}?apply=${f.elements.apply && f.elements.apply.checked ? 1 : 0}`, "PATCH", v); $("#dg").close(); show("plans")
    }
    else if (f.id == "agf") { const v = formData(f); v.commission_pct = num(v.commission_pct); const r = await call(P + "/agents", "POST", v); await show("agents"); secretBox("Agent created", v.email, r.temp_password, `<p>Agent code (for the sign-up form): <b>${esc(r.code)}</b></p>`) }
    else if (f.id == "age") { await call(`${P}/agents/${f.dataset.id}`, "PATCH", { name: f.elements.name.value, phone: f.phone.value, commission_pct: num(f.commission_pct.value), active: f.elements.active.checked }); $("#dg").close(); show("agents") }
    else if (f.id == "dlf") { await download(P + "/system/backup/download", "starops-full-backup.zip", "POST", { password: f.p.value }); $("#dg").close() }
  } catch (x) { fail(x) }
});
boot();

/* Idiomas: en/es vienen incluidos; el resto se generan con un clic (traduccion automatica) y se guardan en la base de datos */
let LGT = null;
async function langPanel() {
  const box = $("#lgp"); if (!box) return;
  try {
    const d = await call(P + "/languages"), run = d.languages.some(l => l.state == "running");
    box.innerHTML = `<p class="mut">Translation provider: <b>${esc(d.provider || "none")}</b>${d.provider ? "" : ". Add a Gemini key in the box above (or set another provider in your server settings)."} English and Spanish are built in. Generate any other language once (about a minute); it is saved and works without the provider afterwards. Dish names and descriptions are translated automatically when a customer opens the menu in that language.</p>` +
      d.languages.map(l => `<div class="li"><span><b>${esc(l.name)}</b> <span class="mut">${esc(l.english)}${l.rtl ? " · right-to-left" : ""}</span></span><span>${l.builtin ? '<span class="pill p-paid">built in</span>' : l.state == "running" ? `<span class="pill">${l.done || 0}/${l.total || "…"}</span>` : l.ready ? `<span class="pill p-paid">ready</span> <button class="btn ghost sm" data-lgre="${l.code}">Regenerate</button> <button class="btn ghost sm" data-lgrm="${l.code}">Remove</button>` : `${l.state == "error" ? `<span class="err" title="${esc(l.error || "")}">failed</span> ` : ""}<button class="btn sm" data-lggo="${l.code}">Generate</button>`}</span></div>`).join("");
    box.onclick = async e => { const b = e.target.closest("button"); if (!b) return; try { if (b.dataset.lggo || b.dataset.lgre) await call(P + "/languages/" + (b.dataset.lggo || b.dataset.lgre), "POST"); else if (b.dataset.lgrm && confirm("Remove this language?")) await call(P + "/languages/" + b.dataset.lgrm, "DELETE"); langPanel() } catch (x) { fail(x) } };
    d.languages.filter(l => l.state == "error" && l.error).forEach(l => { box.insertAdjacentHTML("beforeend", `<p class="err">${esc(l.name)}: ${esc(l.error)}</p>`) });
    clearTimeout(LGT); if (run) LGT = setTimeout(langPanel, 3000)
  } catch (e) { box.textContent = "Could not load languages." }
}

/* Claves Gemini: varias, con limite diario propio; si una se agota o falla, se usa la siguiente. El dueno del restaurante no hace nada. */
async function aiPanel() {
  const box = $("#aip"); if (!box) return;
  try {
    const d = await call(P + "/ai"), dt = x => x ? new Date(x).toLocaleString() : "", opts = (sel, none) => (none ? '<option value="">— none —</option>' : "") + d.presets.concat(d.presets.includes(sel) || !sel ? [] : [sel]).map(m => `<option ${m == sel ? "selected" : ""}>${esc(m)}</option>`).join("");
    box.innerHTML = `<p class="mut">Free keys: create one at <b>aistudio.google.com/apikey</b> (use a different Google account/project for each extra key). Requests rotate across your keys, the least-used first; a key that hits its limit pauses by itself and the next one takes over. Used today: <b>${d.used_today}</b> requests. ${d.env_key ? "A key from the server settings (GEMINI_API_KEY) is also in use." : ""}</p>
    <form id="aim" class="row" style="margin:10px 0"><label>Model<select name="p">${opts(d.model)}</select></label><label>Backup model<select name="f">${opts(d.fallback, 1)}</select></label><button class="btn sm">Save models</button></form>
    ${table(["Name", "Key", "Today", "Status", ""], d.keys.map(k => `<tr><td>${esc(k.label)}</td><td><code>${esc(k.masked)}</code></td><td>${k.used_today}${k.daily_limit ? " / " + k.daily_limit : ""} <span class="mut">(total ${k.total_used})</span></td><td>${!k.enabled ? '<span class="pill st-cancelled">off</span>' : k.paused_until ? `<span class="pill p-unpaid">paused until ${esc(dt(k.paused_until))}</span>` : '<span class="pill p-paid">active</span>'}${k.last_error ? `<div class="sm2 err">${esc(k.last_error)}</div>` : ""}</td><td style="white-space:nowrap"><button class="btn ghost sm" data-aitest="${k.id}">Test</button> <button class="btn ghost sm" data-aitg="${k.id}" data-v="${k.enabled ? 0 : 1}">${k.enabled ? "Turn off" : "Turn on"}</button> <button class="btn ghost sm" data-ailim="${k.id}" data-v="${k.daily_limit}">Limit</button>${k.paused_until ? ` <button class="btn ghost sm" data-aiun="${k.id}">Resume</button>` : ""} <button class="btn ghost sm" data-aidel="${k.id}">Delete</button></td></tr>`), "No keys yet")}
    <form id="aik" class="row" style="margin-top:12px"><input name="l" placeholder="Name (e.g. Key 1)" maxlength="40"><input name="k" type="password" placeholder="Paste Gemini API key" autocomplete="off" required><input name="d" type="number" min="0" placeholder="Daily limit (0 = none)" style="max-width:190px"><button class="btn sm">Add key</button></form>
    <p class="mut" style="margin-top:8px;font-size:.82rem">Keys are stored encrypted. If you change SECRET_KEY on the server you must add them again. On a free key Google may use the text you send (dish names and screen texts) to improve its products; the EU/UK/Switzerland terms require a paid key for apps serving users there.</p>`;
    const again = () => aiPanel();
    $("#aim").onsubmit = async e => { e.preventDefault(); try { await call(P + "/ai/models", "PUT", { primary: e.target.p.value, fallback: e.target.f.value }); alert("Saved"); again() } catch (x) { fail(x) } };
    $("#aik").onsubmit = async e => { e.preventDefault(); const f = e.target; try { await call(P + "/ai/keys", "POST", { label: f.l.value, key: f.k.value.trim(), daily_limit: +f.d.value || 0 }); again(); langPanel() } catch (x) { fail(x) } };
    box.onclick = async e => { const b = e.target.closest("button"); if (!b) return; const D = b.dataset; try {
      if (D.aitest) { b.textContent = "…"; const r = await call(P + "/ai/keys/" + D.aitest + "/test", "POST"); alert(r.ok ? `Works ✓ (${r.model}) — "Hello" → "${r.sample}"` : "Failed: " + r.error); again() }
      else if (D.aitg) { await call(P + "/ai/keys/" + D.aitg, "PATCH", { enabled: D.v == 1 }); again(); langPanel() }
      else if (D.ailim) { const v = prompt("Daily request limit for this key (0 = no limit). Free keys usually allow a few hundred a day.", D.v); if (v === null) return; await call(P + "/ai/keys/" + D.ailim, "PATCH", { daily_limit: Math.max(0, +v || 0) }); again() }
      else if (D.aiun) { await call(P + "/ai/keys/" + D.aiun, "PATCH", { clear_pause: true }); again() }
      else if (D.aidel && confirm("Delete this key?")) { await call(P + "/ai/keys/" + D.aidel, "DELETE"); again(); langPanel() } } catch (x) { fail(x) } }
  } catch (e) { box.textContent = "Could not load." }
}
