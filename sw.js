/* Open Congress service worker: the site always loads fresh from the network when online; pages and data you have
   already opened are kept so they still open without a connection. Only same-origin GET requests are handled. */
var SHELL = "oc-shell-v1", DATA = "oc-data-v1", MAX_DATA = 400;
var CORE = ["./", "index.html", "site.js", "site.css", "manifest.webmanifest", "icons/icon-192.png"];

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(SHELL).then(function (c) { return c.addAll(CORE).catch(function () {}); }).then(function () { return self.skipWaiting(); }));
});
self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (ks) {
    return Promise.all(ks.filter(function (k) { return k !== SHELL && k !== DATA; }).map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});
function trim(name, max) {
  return caches.open(name).then(function (c) {
    return c.keys().then(function (ks) { if (ks.length > max) return Promise.all(ks.slice(0, ks.length - max).map(function (k) { return c.delete(k); })); });
  });
}
self.addEventListener("fetch", function (e) {
  var req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (/\/data\/live\.json$/.test(url.pathname)) return;           // the live floor box must never be stale
  var isData = /\/data\//.test(url.pathname), name = isData ? DATA : SHELL;
  e.respondWith(
    fetch(req).then(function (res) {
      if (res && res.ok) {
        var copy = res.clone();
        caches.open(name).then(function (c) { return c.put(req, copy); }).then(function () { if (isData) return trim(DATA, MAX_DATA); });
      }
      return res;
    }).catch(function () {
      return caches.match(req, { ignoreSearch: false }).then(function (hit) {
        return hit || (req.mode === "navigate" ? caches.match(url.pathname.replace(/[^\/]*$/, "") + "index.html") || caches.match("index.html") : undefined);
      });
    })
  );
});
