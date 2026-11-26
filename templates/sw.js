{% load static %}/* Service worker: makes the pilot installable and gives a friendly offline screen.
   Privacy rule: only static files and the offline page are cached. Pages with personal data never are. */
const CACHE = "pilot-static-v1";
const OFFLINE = "{% url 'offline' %}";
const ASSETS = [OFFLINE, "{% static 'css/app.css' %}", "{% static 'js/app.js' %}", "{% static 'fonts/rubik-hebrew.woff2' %}", "{% static 'fonts/rubik-latin.woff2' %}", "{% static 'icons/icon.svg' %}"];
self.addEventListener("install", (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())); });
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === "navigate") { e.respondWith(fetch(req).catch(() => caches.match(OFFLINE))); return; }
  if (url.pathname.startsWith("/static/")) {
    e.respondWith(fetch(req).then((res) => { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); return res; }).catch(() => caches.match(req)));
  }
});
