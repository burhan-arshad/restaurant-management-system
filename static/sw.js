/* Service worker: la carta, el panel y las pantallas de cocina y sala siguen abriendo sin conexion.
   Las peticiones POST/PATCH nunca pasan por aqui: las guarda la propia pagina y las reenvia al volver internet. */
const V = "starops-v11", API_OK = /^\/api\/r\/[^/]+\/(menu|tables|staff\/orders|staff\/alerts|owner\/orders|owner\/report|owner\/tables|owner\/staff|owner\/reservations|owner\/profile|track\/[^/]+|reservations\/[^/]+)$/;
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil((async () => { for (const k of await caches.keys()) if (k !== V) await caches.delete(k); await self.clients.claim() })()));
self.addEventListener("message", e => { if (e.data === "clear") e.waitUntil(caches.delete(V)) });
const timeout = (p, ms) => new Promise((ok, ko) => { const t = setTimeout(() => ko(new Error("slow")), ms); p.then(v => { clearTimeout(t); ok(v) }, x => { clearTimeout(t); ko(x) }) });
/* La clave de cache incluye una huella del token: lo guardado con una sesion NUNCA se sirve a otra persona ni sin sesion */
const hash = s => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(36) };
function keyOf(req) {
  const a = req.headers.get("authorization"); if (!a) return req;
  const u = new URL(req.url); u.searchParams.set("__s", hash(a)); return new Request(u.toString())
}
async function networkFirst(req, ms) {
  const c = await caches.open(V), k = keyOf(req);
  try { const r = await timeout(fetch(req), ms); if (r.ok && r.status === 200) c.put(k, r.clone()); return r }
  catch (e) { const hit = await c.match(k); if (hit) return hit; throw e }
}
async function staleWhileRevalidate(req) {
  const c = await caches.open(V), hit = await c.match(req), net = fetch(req).then(r => { if (r.ok) c.put(req, r.clone()); return r }).catch(() => hit);
  return hit || net
}
self.addEventListener("fetch", e => {
  const r = e.request; if (r.method !== "GET") return;
  const u = new URL(r.url); if (u.origin !== location.origin) return;
  const p = u.pathname;
  if (p.startsWith("/static/") && !p.endsWith("/sw.js")) return e.respondWith(staleWhileRevalidate(r));
  if (p.startsWith("/api/")) { if (API_OK.test(p)) e.respondWith(networkFirst(r, 4000)); return }
  if (p.startsWith("/i18n/")) return e.respondWith(networkFirst(r, 3000));
  if (/^\/r\/[^/]+\/(img|models)\//.test(p)) return e.respondWith(staleWhileRevalidate(r));
  if (r.mode === "navigate" && /^\/(r\/[^/]+(\/(admin|kitchen|waiter|t\/\d+|ticket))?)?$/.test(p) && p !== "/") e.respondWith(networkFirst(r, 4000));
});
