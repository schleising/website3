const CACHE_NAME = 'ai-shell-v2';
const SHELL_URLS = [
  '/',
  '/css/ai/ai.css?v1.0.0',
  '/js/ai/pwa.js?v1.0.1',
  '/js/ai/chat.js?v1.0.1',
  '/icons/ai/ai-icon-192.png',
  '/icons/ai/ai-icon-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  // Never cache dynamic HTML or chat/profile pages.
  if (event.request.method !== 'GET' || url.pathname === '/' || url.pathname.startsWith('/chat/') || url.pathname.startsWith('/profile/')) {
    return;
  }
  const isShell = SHELL_URLS.includes(url.pathname) || url.pathname.startsWith('/css/ai/') || url.pathname.startsWith('/js/ai/') || url.pathname.startsWith('/icons/ai/');
  if (!isShell) return;
  event.respondWith(
    caches.match(event.request).then((cached) => cached || fetch(event.request).then((response) => {
      const clone = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
      return response;
    }))
  );
});
