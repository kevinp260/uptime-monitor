{% load static %}
"use strict";

const CACHE_NAME = "uptime-monitor-shell-v7";
const STATIC_ASSETS = [
  "{% static 'monitoring.css' %}",
  "{% static 'ui-icons.css' %}",
  "{% static 'charts.css' %}",
  "{% static 'pwa.js' %}",
  "{% static 'autorefresh.js' %}",
  "{% static 'icons/lucide/chevron-down.svg' %}",
  "{% static 'icons/uptime-32.png' %}",
  "{% static 'icons/uptime-badge-96.png' %}",
  "{% static 'icons/uptime-180.png' %}",
  "{% static 'icons/uptime-192.png' %}",
  "{% static 'icons/uptime-512.png' %}",
  "{% url 'pwa_offline' %}"
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((names) =>
      Promise.all(
        names
          .filter((name) => name.startsWith("uptime-monitor-") && name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);

  if (request.method !== "GET" || url.origin !== self.location.origin) {
    return;
  }

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.match(request).then((cached) => cached || fetch(request)));
    return;
  }

  if (request.mode === "navigate") {
    // Authenticated monitor and incident pages are deliberately never cached.
    event.respondWith(fetch(request).catch(() => caches.match("{% url 'pwa_offline' %}")));
  }
});

// Push notifications: shown and opened by kvn-notify's handlers. The server sends the
// title, text, icon, badge and link with every alert.
self.KVN_NOTIFY_SW_OPTIONS = { defaultTitle: "Uptime Monitor" };
importScripts("{% static 'kvn_notify/sw.js' %}");
