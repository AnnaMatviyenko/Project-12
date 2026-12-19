'use strict';
/* Сервис-воркер: позволяет установить приложение и открывать его без интернета.
   Файлы приложения — «сначала сеть» (обновления приходят сразу), без сети — из кэша.
   Движок Pyodide с CDN — «сначала кэш» (у него версия в адресе). Запросы /api/ не кэшируются. */
const CACHE = 'sales-app-v1';
const CDN = 'https://cdn.jsdelivr.net/';
const SHELL = ['bridge.js', 'py/db.py', 'py/demo.py', 'py/importer.py', 'py/logic.py', 'py/server.py', 'py/xlsx_writer.py', './', 'index.html', 'app.js', 'style.css', 'pwa.js', 'manifest.webmanifest',
  'icons/icon-192.png', 'icons/apple-touch-icon.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => Promise.all(SHELL.map((u) => c.add(u).catch(() => null)))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

const cacheable = (url) => {
  const u = new URL(url, self.location.href);
  if (u.href.startsWith(CDN)) return true;
  return u.origin === self.location.origin && !u.pathname.includes('/api/');
};

async function networkFirst(req) {
  const cache = await caches.open(CACHE);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req, { ignoreSearch: true }) || (req.mode === 'navigate' ? await cache.match('index.html') : null);
    if (hit) return hit;
    throw err;
  }
}

async function cacheFirst(req) {
  const cache = await caches.open(CACHE);
  const hit = await cache.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok || res.type === 'opaque') cache.put(req, res.clone());  // <script> с CDN приходит «непрозрачным»
  return res;
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET' || !cacheable(req.url)) return;
  e.respondWith(req.url.startsWith(CDN) ? cacheFirst(req) : networkFirst(req));
});

/* Страница присылает список уже загруженных файлов (движок, модули), чтобы они были доступны без сети. */
self.addEventListener('message', (e) => {
  if (!e.data || e.data.type !== 'cache-urls') return;
  e.waitUntil(caches.open(CACHE).then(async (cache) => {
    for (const url of e.data.urls) {
      if (!cacheable(url) || await cache.match(url)) continue;
      try { const res = await fetch(url); if (res.ok) await cache.put(url, res); } catch (err) { /* нет сети — позже */ }
    }
  }));
});
