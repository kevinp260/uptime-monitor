# 0001 — A public, read-only status address for the phone widget

Date: 2026-12-17. Status: accepted.

## Context

A phone home-screen widget should show the state of the monitored apps. A widget loads
by itself in the background: it can't sign in, and it can't keep a password or API key.
The dashboard is reachable only through Tailscale, and the widget must work with
Tailscale off.

## Decision

`GET /api/widget-status` is public, next to `/healthz`. Nginx opens that exact path on
the public host; everything else there still returns 404.

Because anyone who finds the address can read it:

- **Off by default, per monitor.** A monitor appears only after it gets a *Name on the
  widget* (`Monitor.widget_label`) in its form. One field does both jobs, so the real
  name can't be published by accident.
- **Fixed list of fields:** label, state, stale flag, outage times, response times, 24-hour
  uptime, days left on the certificate. Never the URL, real name, host, status code, error
  text, location or database id. A test fails if a field is added.
- **Read-only and cheap:** GET/HEAD only, computed at most once per 30 seconds, and
  limited by Nginx to 30 requests a minute per address.

`stale` is true when checks have stopped running, so the widget doesn't show an old UP as
current.

## Alternatives not taken

- **A secret in the link or a token:** it would be a password stored inside the widget.
- **Reaching the dashboard over Tailscale:** the widget would only work while the phone is
  connected.
- **A Claude connector with sign-in:** possible later if the data must become private, but
  much more work than this data needs.

## Consequences

A stranger can learn that "App 1" is up and how fast it answers. The widget is for a
glance only: alerts still go out by push and email.
