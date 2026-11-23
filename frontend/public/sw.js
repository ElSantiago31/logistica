/// Service Worker — AyC Eventos PWA
const CACHE_NAME = 'ayc-v3';
const STATIC_ASSETS = [
  '/',
  '/enrolamiento/login',
  '/static/frontend/logo.jpeg',
  '/static/frontend/manifest.json',
];

// Install — cache shell
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

// Activate — clean old caches
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// Fetch — network first, cache fallback
self.addEventListener('fetch', event => {
  // Skip non-GET and API calls
  if (event.request.method !== 'GET') return;
  if (event.request.url.includes('/api/')) return;
  if (event.request.url.includes('/webhook/')) return;

  // [FOTOS-WEBP] Fotos de operadores: stale-while-revalidate (cache-first con
  // refresco en background). Antes network-first obligaba a un round-trip por
  // miniatura en CADA visita aunque ya estuviera cacheada. Es seguro servirlas
  // de caché: re-subir una foto genera una URL nueva (sufijo único).
  const url = new URL(event.request.url);
  if (url.pathname.startsWith('/static/photos/')) {
    event.respondWith(
      caches.open(CACHE_NAME).then(cache =>
        cache.match(event.request).then(cached => {
          const network = fetch(event.request).then(resp => {
            if (resp.ok) cache.put(event.request, resp.clone());
            return resp;
          }).catch(() => cached);
          return cached || network;
        })
      )
    );
    return;
  }

  event.respondWith(
    fetch(event.request)
      .then(response => {
        // Cache successful responses
        if (response.ok) {
          const clone = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(event.request, clone));
        }
        return response;
      })
      .catch(() => caches.match(event.request))
  );
});