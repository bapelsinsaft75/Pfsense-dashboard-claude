/* Filmkväll – service worker för push-notiser till administratörer.
   Fångar inga sidanrop (ingen fetch-hanterare), så sidan fungerar precis som utan den. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.title || "Filmkväll", {
    body: d.body || "",
    tag: d.tag || "filmkvall",
    renotify: true,
    icon: "/icon-192.png",
    badge: "/icon-192.png",
    data: { url: d.url || "/anvandare#varningar" }
  }));
});

self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if ("focus" in c) { c.navigate ? c.navigate(url).catch(function () {}) : null; return c.focus(); }
    }
    return self.clients.openWindow(url);
  }));
});
