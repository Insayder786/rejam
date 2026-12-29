// Rejam: sahifa internetsiz ham ochiladi; vazifalarning oxirgi nusxasini sahifaning o'zi (localStorage) saqlaydi.
const CACHE = 'rejam-v19';
const SHELL = ['/', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/') || url.pathname === '/login') return;
  // Avval tarmoq (yangi versiya darhol ko'rinsin), internet bo'lmasa saqlangan nusxa.
  e.respondWith(fetch(e.request).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(c => c.put(url.pathname, copy)); }
    return res;
  }).catch(() => caches.match(url.pathname)));
});

// Vazifa vaqti kelganda server yuboradigan eslatma.
self.addEventListener('push', e => {
  let msg = { title: 'Rejam', body: '' };
  try { msg = Object.assign(msg, e.data.json()); } catch (err) {}
  e.waitUntil(self.registration.showNotification(msg.title, {
    body: msg.body, icon: '/icon-192.png', badge: '/icon-192.png', tag: msg.tag, data: { url: '/' },
  }));
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
    for (const c of list) if ('focus' in c) return c.focus();
    return self.clients.openWindow('/');
  }));
});
