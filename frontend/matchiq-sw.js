"use strict";

const CACHE = "matchiq-shell-v1";
const SHELL = [
  "./",
  "./index.html",
  "./matchiq-pwa.css",
  "./matchiq-elite.css",
  "./matchiq-elite.js",
  "./matchiq-best-choices.css",
  "./matchiq-best-choices.js",
  "./matchiq-multi-voice.css",
  "./matchiq-multi-voice.js",
  "./matchiq-icon-192.png",
  "./matchiq-icon-512.png",
  "./matchiq.webmanifest"
];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await Promise.all(SHELL.map(async (path) => {
      try {
        const response = await fetch(path, { cache: "reload" });
        if (response.ok) await cache.put(path, response);
      } catch (_) {
        // Un fichier facultatif absent ne doit pas bloquer l'installation.
      }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(names.filter((name) => name.startsWith("matchiq-shell-") && name !== CACHE)
      .map((name) => caches.delete(name)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.includes("/api/")) return;

  if (request.mode === "navigate") {
    event.respondWith((async () => {
      try {
        const live = await fetch(request);
        if (live.ok) {
          const cache = await caches.open(CACHE);
          await cache.put("./index.html", live.clone());
        }
        return live;
      } catch (_) {
        return (await caches.match(request)) ||
          (await caches.match("./index.html")) ||
          new Response("MatchIQ est hors connexion. Reconnecte-toi pour actualiser les analyses.", {
            status: 503,
            headers: { "Content-Type": "text/plain; charset=utf-8" }
          });
      }
    })());
    return;
  }

  event.respondWith((async () => {
    const cached = await caches.match(request);
    if (cached) return cached;
    try {
      const response = await fetch(request);
      if (response.ok && url.pathname.match(/\.(css|js|png|svg|webmanifest|woff2?)$/i)) {
        const cache = await caches.open(CACHE);
        await cache.put(request, response.clone());
      }
      return response;
    } catch (_) {
      return new Response("Ressource indisponible hors connexion.", { status: 503 });
    }
  })());
});
