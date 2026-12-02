/* Ark Mail service worker: caches the app shell and static files, never mail or any signed-in page. */
const VERSION = "ark-mail-v1";
const STATIC = VERSION + "-static";
const PRECACHE = ["/offline", "/static/favicon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(STATIC).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => !k.startsWith(VERSION)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;

  if (url.pathname.startsWith("/static/")) {
    // Static files are versioned with ?v=, so stale-while-revalidate is safe.
    event.respondWith(
      caches.open(STATIC).then(async (cache) => {
        const hit = await cache.match(req);
        const fresh = fetch(req).then((r) => { if (r.ok) cache.put(req, r.clone()); return r; }).catch(() => hit);
        return hit || fresh;
      }),
    );
    return;
  }

  if (req.mode === "navigate") {
    // Pages are never cached (they hold private mail); offline shows a small notice instead.
    event.respondWith(fetch(req).catch(() => caches.match("/offline")));
  }
});
