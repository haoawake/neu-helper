/* NEU Helper 手机版的 Service Worker。

   只缓存"壳"(页面、样式、脚本、图标),让电脑关机时也能从主屏幕打开、
   看到上次存下的数据。接口数据不归它管 —— m.js 自己存在 localStorage 里,
   而且要标明是几点的。

   **网络优先,4 秒拿不到才用缓存。** 反过来(缓存优先)的话,电脑上更新了
   版本,手机要多开一次才看得到新页面。等 4 秒是因为电脑关机时 Tailscale
   的连接不会立刻失败,会一直挂到超时。 */
'use strict';

const VERSION = 'nh-m-1';
const SHELL = ['/', '/m.css', '/m.js', '/manifest.webmanifest',
               '/icon-192.png', '/apple-touch-icon.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  e.respondWith((async () => {
    const cache = await caches.open(VERSION);
    try {
      const res = await Promise.race([
        fetch(req),
        new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), 4000)),
      ]);
      if (res.ok) cache.put(req, res.clone());
      return res;
    } catch (err) {
      const hit = await cache.match(req, { ignoreSearch: true });
      if (hit) return hit;
      throw err;
    }
  })());
});
