// Service Worker：让看板可安装、可离线
// 策略：页面与数据走 network-first（拿最新），网络失败回落到缓存（不白屏）
// data.js 带时间戳防缓存，缓存键统一去掉 query，避免无限膨胀
const CACHE = 'tt-dash-v1';
const SHELL = ['./board.html', './manifest.json', './icon-192.png', './icon-512.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;

  // 只处理看板自身资源
  const key = url.origin + url.pathname;

  e.respondWith(
    fetch(req).then(res => {
      // 成功就顺手更新缓存（data.js 也存，保证离线有数）
      if (res && res.ok) {
        const clone = res.clone();
        caches.open(CACHE).then(c => c.put(key, clone)).catch(() => {});
      }
      return res;
    }).catch(() =>
      caches.match(key).then(hit => hit || caches.match('./board.html'))
    )
  );
});
