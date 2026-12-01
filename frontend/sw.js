/* Link2Text PWA Service Worker
 * 策略：
 * - /api/* 全部直连网络，绝不拦截音频 Range、任务轮询、下载与编辑请求。
 * - 静态外壳（首页、manifest、图标）采用 Network-First + 缓存兜底，联网永远获取最新版。
 */
const CACHE_NAME = "link2text-shell-v1";
const SHELL_ASSETS = [
  "/",
  "/manifest.json",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon.svg"
];

self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(SHELL_ASSETS))
      .catch(() => {})
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", event => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // 所有 API 与音频/文件流严格直连网络
  if (url.pathname.startsWith("/api/")) return;

  event.respondWith(
    fetch(req)
      .then(resp => {
        if (resp && resp.ok && resp.type === "basic") {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(req, clone)).catch(() => {});
        }
        return resp;
      })
      .catch(() => caches.match(req).then(hit => hit || caches.match("/")))
  );
});
