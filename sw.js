/* Project BRAHMA — service worker: the whole app shell works offline.
   - page (index.html): cache-first for an instant, fully offline launch; a fresh copy is fetched in the
     background and the page is told ("new version ready") when it changed
   - icons / manifest: cache-first
   - Google Fonts: stale-while-revalidate (cached after the first online visit)
   - archive.org / YouTube / counters / comments: never cached (live streaming needs internet)
   Bump VERSION whenever you want every device to drop its old cache. */
const VERSION = 'brahma-v5';
const ASR_CACHE = 'brahma-asr';   // offline-voice engine files (kept across VERSION bumps)
const FONT_CSS = 'https://fonts.googleapis.com/css2?family=Tiro+Devanagari+Hindi&family=Hind:wght@400;500;600&family=Spline+Sans+Mono:wght@500&display=swap';
const CORE = ['./', './index.html', './manifest.webmanifest',
  './icons/icon-192.png', './icons/icon-512.png', './icons/icon-maskable-512.png', './icons/apple-touch-icon.png'];
const FONT_HOSTS = ['fonts.googleapis.com', 'fonts.gstatic.com'];

self.addEventListener('install', e => {
  e.waitUntil((async () => {
    const c = await caches.open(VERSION);
    await Promise.all(CORE.map(u => c.add(new Request(u, { cache: 'reload' })).catch(() => {})));
    await precacheFonts(c);                                   // best effort: fonts available offline from the very first install
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => /^brahma-v\d+$/.test(k) && k !== VERSION).map(k => caches.delete(k)));
    await self.clients.claim();
  })());
});

async function precacheFonts(c) {
  try {
    const r = await fetch(FONT_CSS);
    if (!r.ok) return;
    await c.put(FONT_CSS, r.clone());
    const css = await r.text();
    const urls = [...new Set(css.match(/https:\/\/fonts\.gstatic\.com[^)'"\s]+/g) || [])];
    await Promise.all(urls.map(u => fetch(u).then(x => x.ok && c.put(u, x)).catch(() => {})));
  } catch (_) {}
}

const sig = r => r.headers.get('etag') || r.headers.get('last-modified') || r.headers.get('content-length') || '';
async function notifyUpdated() {
  const cs = await self.clients.matchAll({ type: 'window' });
  cs.forEach(c => c.postMessage({ t: 'updated' }));
}

async function pageOfflineFirst(e) {
  const c = await caches.open(VERSION);
  const cached = (await c.match('./index.html')) || (await c.match('./'));
  const refresh = fetch(e.request).then(async res => {
    if (res && res.ok) {
      const changed = cached && sig(cached) && sig(res) && sig(cached) !== sig(res);
      await c.put('./index.html', res.clone());
      if (changed) notifyUpdated();
    }
    return res;
  }).catch(() => null);
  if (cached) { e.waitUntil(refresh); return cached; }        // instant, works with no network at all
  const res = await refresh;                                  // very first visit: needs the network once
  return res || new Response('<h1>Offline</h1><p>Open the app once while online to enable offline use.</p>',
    { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

async function cacheFirst(req) {
  const c = await caches.open(VERSION);
  const hit = await c.match(req, { ignoreSearch: true });
  if (hit) return hit;
  const res = await fetch(req);
  if (res && res.ok) c.put(req, res.clone());
  return res;
}

async function staleWhileRevalidate(req) {
  const c = await caches.open(VERSION);
  const hit = await c.match(req);
  const net = fetch(req).then(res => { if (res && (res.ok || res.type === 'opaque')) c.put(req, res.clone()); return res; }).catch(() => null);
  return hit || (await net) || Response.error();
}

async function asrLib(req) {
  const c = await caches.open(ASR_CACHE);
  const hit = await c.match(req);
  if (hit) return hit;                                       // immutable, versioned URLs: cache-first
  const res = await fetch(req);
  if (res && (res.ok || res.type === 'opaque')) c.put(req, res.clone());
  return res;
}

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.searchParams.has('ping')) return;                 // connectivity probe must hit the real network
  if (req.headers.has('range')) return;                     // media seeking: leave to the browser
  if (req.mode === 'navigate' && url.origin === location.origin) { e.respondWith(pageOfflineFirst(e)); return; }
  if (url.origin === location.origin) {
    if (/\/(sw\.js)$/.test(url.pathname)) return;
    e.respondWith(cacheFirst(req).catch(() => Response.error()));
    return;
  }
  if (url.hostname === 'cdn.jsdelivr.net') { e.respondWith(asrLib(req)); return; }   // transformers.js + ONNX wasm for offline voice
  if (FONT_HOSTS.includes(url.hostname)) { e.respondWith(staleWhileRevalidate(req)); return; }
  // everything else (archive.org, youtube, countapi, giscus ...) goes straight to the network
});
