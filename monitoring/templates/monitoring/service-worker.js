{% load static %}
"use strict";

const CACHE_NAME = "uptime-monitor-shell-v6";
const STATIC_ASSETS = [
  "{% static 'monitoring.css' %}",
  "{% static 'ui-icons.css' %}",
  "{% static 'charts.css' %}",
  "{% static 'pwa.js' %}",
  "{% static 'autorefresh.js' %}",
  "{% static 'icons/lucide/chevron-down.svg' %}",
  "{% static 'icons/uptime-32.png' %}",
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

self.addEventListener("push", (event) => {
  let payload = {
    title: "Uptime Monitor",
    body: "A monitor changed state.",
    url: "/",
    icon: "{% static 'icons/uptime-192.png' %}",
    badge: "{% static 'icons/uptime-32.png' %}",
  };
  if (event.data) {
    try {
      payload = { ...payload, ...event.data.json() };
    } catch (_error) {
      payload.body = event.data.text().slice(0, 220);
    }
  }
  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      tag: payload.tag || "uptime-monitor",
      icon: payload.icon,
      badge: payload.badge,
      data: { url: payload.url || "/" },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  let destination = "/";
  try {
    const candidate = new URL(event.notification.data?.url || "/", self.location.origin);
    if (candidate.origin === self.location.origin) destination = candidate.href;
  } catch (_error) {
    destination = "/";
  }

  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then((windows) => {
      for (const client of windows) {
        if ("focus" in client) {
          client.navigate(destination);
          return client.focus();
        }
      }
      return clients.openWindow(destination);
    })
  );
});
