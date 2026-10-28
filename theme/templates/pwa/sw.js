const VERSION = 'v2';  // bump this whenever you want every device to drop its saved copies
const CACHE = 'app-' + VERSION;
const PRECACHE = ['/offline/', '{{ static_css }}', '{{ static_js }}'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin) return;
  // Pages: always go to the network (data must be live and private). If offline, show the offline page.
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).catch(() => caches.match('/offline/')));
    return;
  }
  // CSS and JS: newest copy from the network first (so updates show up straight away); the saved copy is only a fallback when offline.
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    }).catch(() => caches.match(req)));
    return;
  }
  // Icons change rarely: saved copy first.
  if (url.pathname.startsWith('/pwa/icon/')) {
    e.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
      const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); return res;
    })));
  }
});
