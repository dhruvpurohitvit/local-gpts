// Minimal service worker: makes the app installable and opens instantly by
// caching the app shell. API responses are never cached: answers, files and
// sessions always come from the live server.
const CACHE = "sovereign-shell-v1";
const SHELL = ["/", "/manifest.webmanifest", "/icon.svg"];
const API = /^\/(api|auth|users|chat|jobs|pair|sessions|models|projects|history|artifacts|download|sentry|system)(\/|$)/;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || API.test(url.pathname)) return;
  // Network first, so a rebuilt app shows up at once; cache only when offline.
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(event.request, copy));
        }
        return response;
      })
      .catch(() => caches.match(event.request).then((hit) => hit || caches.match("/")))
  );
});
