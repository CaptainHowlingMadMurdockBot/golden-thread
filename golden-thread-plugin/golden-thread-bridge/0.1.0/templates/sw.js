// gt phone service worker: keeps the page openable offline and shows push alerts. A push carries a kind, whose
// words are fixed here, and may carry the session's id and name and why (encrypted to this phone). A tap opens the
// page on the place the kind names (the waiting card, the session, or the notifications list) and on that session.
// With the Mac's phone_push_detail on descriptive, a push may also carry `t`: what happened, in words the Mac made
// and cleaned. It is shown as plain text in place of the fixed words, never stored and never sent to a page.
"use strict";
const CACHE = "gt-phone-v2";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon-192.png", "icon-512.png"];
const TEXT = { "needs-you": "A session is waiting for you", "approval": "An approval is waiting for you",
  "question": "Claude asked you a question", "failed": "A session failed", "finished": "A session finished",
  "stopped": "A job stopped", "job-failed": "A job failed", "engine": "A model engine is not available",
  "stuck": "A session looks stuck", "cap": "Usage or context is high", "idle": "A session is idle",
  "notice": "Your Mac has a notification", "test": "Push alerts are working", "reply": "A session replied" };
// Where a tap on each kind opens the page; any other kind opens the session.
const GO = { "needs-you": "cards", "approval": "cards", "question": "cards", "notice": "notices", "engine": "notices",
  "stopped": "notices", "job-failed": "notices" };
const PLACES = ["cards", "session", "notices"];
// An approval or question push that names the asking session (its title, at most 40 characters, cleaned again
// here) reads "<title>: an approval is waiting". With no title the fixed words above are shown.
const WHO = { "approval": "an approval is waiting", "question": "a question is waiting" };

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL.map(u => new Request(u, { cache: "reload" })))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("gt-phone-") && k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
// Stored copy first, so the page opens at once; the newer copy is fetched behind it and used on the next opening.
// Only this site's own fixed list of files is ever answered or kept, and always under its bare path (no query,
// no hash): GitHub API calls, feed files and anything else are never touched or stored.
const ROOT = new URL("./", self.location).pathname;
const KEYS = new Set(SHELL.map(u => new URL(u, self.location).pathname));
function sameBytes(a, b) {
  if (a.byteLength !== b.byteLength) return false;
  const x = new Uint8Array(a), y = new Uint8Array(b);
  for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return false;
  return true;
}
// Fetches the newer copy of one listed file. Only a plain 200 answer from this origin replaces the stored copy;
// a failed fetch gives nothing and changes nothing. Open windows are told when the stored copy changed.
async function refresh(key) {
  let net;
  try { net = await fetch(self.location.origin + key, { cache: "no-cache", credentials: "same-origin" }); }
  catch (err) { return undefined; }
  if (net.status !== 200 || net.type !== "basic" || net.redirected) return net;
  try {
    const copy = net.clone(), probe = net.clone();
    const c = await caches.open(CACHE);
    const old = await c.match(key, { ignoreSearch: true });
    const fresh = await probe.arrayBuffer();
    const had = old ? await old.arrayBuffer() : null;
    if (had && sameBytes(fresh, had)) return net;
    await c.put(key, copy);
    if (had) {
      const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const w of list) w.postMessage({ gt: "page" });
    }
  } catch (err) { /* the stored copy stays as it was */ }
  return net;
}
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== self.location.origin || !KEYS.has(u.pathname)) return;
  const key = u.pathname;
  const newer = refresh(key);
  e.waitUntil(newer);
  e.respondWith(caches.open(CACHE).then(c => c.match(key, { ignoreSearch: true }))
    .then(hit => hit || newer.then(r => r || caches.match(ROOT, { ignoreSearch: true })))
    .then(r => r || Response.error()));
});
self.addEventListener("push", e => {
  let kind = "", sid = "", name = "", why = "", text = "";
  try {
    const d = e.data.json();
    kind = String(d.k);
    if (typeof d.s === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(d.s)) sid = d.s;
    if (typeof d.n === "string") name = d.n.slice(0, 60);
    if (typeof d.w === "string") why = d.w.slice(0, 140);
    if (typeof d.t === "string") {
      text = d.t.replace(/[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069]/g, " ").replace(/\s+/g, " ").trim().slice(0, 160);
    }
  } catch (err) { kind = ""; text = ""; }
  const known = Object.prototype.hasOwnProperty.call(TEXT, kind);
  const who = Object.prototype.hasOwnProperty.call(WHO, kind);
  if (who) name = name.replace(/[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g, " ").replace(/\s+/g, " ").trim().slice(0, 40).trim();
  const words = who && name ? WHO[kind] : (known ? TEXT[kind] : "Something changed on your Mac");
  const body = (name ? name + ": " : "") + (known && text ? text : words + (why ? " (" + why + ")" : ""));
  const go = known && Object.prototype.hasOwnProperty.call(GO, kind) ? GO[kind] : "session";
  // An open page is told only that a push came (no kind, no words), so it fetches the sealed feed at once.
  const tell = self.clients.matchAll({ type: "window", includeUncontrolled: true })
    .then(list => { for (const c of list) c.postMessage({ gt: "push" }); }).catch(() => {});
  e.waitUntil(Promise.all([
    self.registration.showNotification("gt", { body: body, icon: "icon-192.png", badge: "icon-192.png",
      tag: "gt-" + (known ? kind : "other") + (sid ? "-" + sid : ""), renotify: true, data: { go: go, s: sid } }),
    tell]));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const d = e.notification.data, go = d && typeof d.go === "string" && PLACES.indexOf(d.go) >= 0 ? d.go : "session";
  const s = d && typeof d.s === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(d.s) ? d.s : "";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(list => {
    for (const c of list) if ("focus" in c) { c.postMessage(s ? { gt: "go", go: go, s: s } : { gt: "go", go: go }); return c.focus(); }
    return self.clients.openWindow("./#go=" + go + (s ? "&s=" + s : ""));
  }));
});
