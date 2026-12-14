// Comun a la consola del admin (/platform) y a la pagina de agentes (/agent)
let TK = sessionStorage.pt || "";
const day = d => d ? new Date(d + (d.includes("T") && !d.endsWith("Z") ? "Z" : "")).toLocaleDateString("en-GB") : "—";
const when = d => d ? new Date(d + "Z").toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" }) : "never";
const mb = n => n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.ceil(n / 1e3) + " KB";
const PILL = { active: "p-paid", approved: "p-paid", trial: "st-new", pending: "st-preparing", past_due: "st-preparing", expired: "p-unpaid", blocked: "p-unpaid", rejected: "p-unpaid", suspended: "st-cancelled", cancelled: "st-cancelled" };
const pill = s => `<span class="pill ${PILL[s] || ""}">${esc(String(s).replace("_", " "))}</span>`;
const table = (heads, rows, empty = "Nothing here") => rows.length ? `<div class="scroll"><table class="tb"><thead><tr>${heads.map(h => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>` : `<p class="mut">${empty}</p>`;

function logout() { TK = ""; sessionStorage.removeItem("pt"); location.href = "/#login" }
async function call(url, method = "GET", body) {
    const file = body instanceof Blob;
    const r = await fetch(url, { method, headers: { Authorization: "Bearer " + TK, "Content-Type": file ? "application/octet-stream" : "application/json" }, body: body ? (file ? body : JSON.stringify(body)) : undefined });
    if (r.status == 401) { logout(); throw new Error("Session ended") }
    if (!r.ok) { let d = ""; try { d = (await r.json()).detail } catch (e) { } throw new Error(typeof d == "string" && d ? d : "Error " + r.status + " (check the fields)") }
    return r.headers.get("content-type").includes("json") ? r.json() : r.blob()
}
async function download(url, name, method, body) { const blob = await call(url, method, body), a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; a.click() }
const fail = e => alert(e.message || "Error");

function popup(html) { $("#dgb").innerHTML = html + `<div class="acts" style="margin-top:14px"><button type="button" class="btn ghost sm" data-close>Close</button></div>`; if (!$("#dg").open) $("#dg").showModal(); $("#dg").scrollTop = 0 }
function secretBox(title, email, password, extra = "") {
    popup(`<h2>${esc(title)}</h2><p class="mut">Copy this now and send it to the person. It is shown only once.</p>
    <div class="card" style="margin:10px 0"><div>Sign-in page: <b>${esc(location.origin)}</b></div><div>Email / ID: <b>${esc(email)}</b></div><div>Temporary password: <b style="font-family:monospace;font-size:1.15rem">${esc(password)}</b></div></div>${extra}`)
}
function proofForm(id, label, sug = "") {
    return `<form class="fg" data-proof="${id}"><div><label>Amount (${CUR})</label><input name="a" type="number" step="0.01" min="0" value="${sug}" required></div><div><label>Method</label><select name="method">${[["bank", "Bank transfer"], ["wallet", "Mobile wallet"], ["card", "Card"], ["cash", "Cash"], ["online", "Online payment"], ["other", "Other"]].map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></div><div><label>Months paid</label><input name="months" type="number" min="0" max="36" value="1"></div><div><label>Reference</label><input name="reference" maxlength="100"></div><div style="grid-column:1/-1"><label>Receipt / invoice (PDF, JPG, PNG, max 5 MB)</label><input name="file" type="file" accept=".pdf,image/png,image/jpeg,image/webp" required></div><button class="btn ghost" style="grid-column:1/-1">${label}</button></form>`
}
function proofUrl(base, f) {
    const file = f.file.files[0], q = new URLSearchParams({ amount_cents: Math.round(parseFloat(f.a.value || 0) * 100), method: f.method.value, months: parseInt(f.months.value) || 0, reference: f.reference.value, file_name: file.name.slice(0, 120) });
    return [base + "?" + q, file]
}
document.addEventListener("click", e => { if (e.target.closest("[data-close]")) $("#dg").close() });

// ---- cambio de contrasena y 2FA
function passwordForm(min) {
    return `<form class="card" data-pwform style="display:grid;gap:10px;max-width:420px"><h3>Change password</h3><div><label>Current password</label><input name="old" type="password" autocomplete="current-password" required></div><div><label>New password (at least ${min} characters)</label><input name="n" type="password" minlength="${min}" autocomplete="new-password" required></div><div><label>Repeat new password</label><input name="n2" type="password" minlength="${min}" autocomplete="new-password" required></div><button class="btn">Save password</button></form>`
}
document.addEventListener("submit", async e => {
    const f = e.target.closest("[data-pwform]"); if (!f) return; e.preventDefault();
    if (f.n.value != f.n2.value) return alert("The two new passwords are different");
    try { const r = await call("/api/account/password", "POST", { password: f.old.value, new: f.n.value }); TK = r.token; sessionStorage.pt = TK; alert("Password changed"); location.reload() } catch (x) { fail(x) }
});
function twofaBox(me) {
    return `<div class="card" id="tfbox" style="max-width:420px;margin-top:14px"><h3>Two-step verification ${me.totp_enabled ? pill("active") : '<span class="pill p-unpaid">off</span>'}</h3>${me.totp_enabled
        ? `<form id="tfoff" style="display:grid;gap:10px;margin-top:10px"><input name="p" type="password" placeholder="Password" required><input name="c" placeholder="6-digit or recovery code" required><button class="btn tom">Turn off</button></form>`
        : `<p class="mut" style="margin:6px 0 10px">Use Google Authenticator or Authy. Strongly recommended.</p><button type="button" class="btn" id="tfstart">Turn on</button>`}</div>`
}
document.addEventListener("click", async e => {
    if (e.target.id != "tfstart") return;
    try { const s = await call("/api/account/2fa/setup", "POST"); $("#tfbox").innerHTML = `<h3>Scan this code</h3><div style="background:#fff;color:#000;border-radius:12px;padding:10px;max-width:240px;margin:10px 0">${s.qr_svg}</div><p class="mut" style="word-break:break-all">${esc(s.secret)}</p><form id="tfon" style="display:grid;gap:10px;margin-top:10px"><input name="c" inputmode="numeric" maxlength="8" placeholder="6-digit code" required><button class="btn">Confirm</button></form>` } catch (x) { fail(x) }
});
document.addEventListener("submit", async e => {
    const f = e.target; if (f.id != "tfon" && f.id != "tfoff") return; e.preventDefault();
    try {
        if (f.id == "tfon") { const r = await call("/api/account/2fa/enable", "POST", { code: f.c.value }); $("#tfbox").innerHTML = `<h3>Save your recovery codes</h3><p class="mut">Each works once if you lose your phone.</p><pre>${r.recovery_codes.map(esc).join("\n")}</pre><button type="button" class="btn" id="tfdone">I saved them</button>`; $("#tfdone").onclick = () => location.reload() }
        else { await call("/api/account/2fa/disable", "POST", { password: f.p.value, code: f.c.value }); location.reload() }
    } catch (x) { fail(x) }
});
