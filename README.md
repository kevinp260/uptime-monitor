# Self-Hosted Uptime Monitor

A small private operations tool that checks HTTP/HTTPS services, confirms failures, records incidents, and alerts only when a monitor becomes `DOWN` or recovers. The management UI is intended to be reachable only through Tailscale, uses Django credentials plus TOTP, and can deliver Web Push notifications to an installed PWA. Monitors are stored in PostgreSQL; no target is hardcoded.

## The deployment rule that matters most

Run this monitor on a different server and failure domain from the applications it checks:

- VPS/server A: this uptime monitor
- VPS/server B/C/etc.: production websites and APIs

If the monitored VPS loses power, networking, or its reverse proxy, the monitor must still be alive to send the alert. This application also cannot detect the total loss of its own host, so configure one independent third-party uptime check against `https://monitor.kvn.onl/healthz`.

## What it does

- Tailscale-private dashboard and simple monitor create/edit/enable/disable/delete UI
- Password plus authenticator-app TOTP for every dashboard and Django admin route
- Installable PWA and Web Push alerts, with automatic persisted email fallback
- HTTP status and response-time checks without downloading response bodies
- Per-monitor intervals, timeouts, accepted status range, redirect behavior, and failure/recovery thresholds
- Normalized HTTP, timeout, DNS, connection, TLS, invalid URL, and unknown network errors
- Atomic outage confirmation, one open incident per monitor, and recovery tracking
- One-time DOWN and RECOVERY alerts with a persisted, idempotent delivery outbox
- Paginated check history, filterable incident history, and check-based uptime percentages
- Visual dashboard: hourly uptime strips and response-time sparklines per monitor, a response-time gauge, a 24h/7d/30d response-time chart (median and 95th percentile, failed checks, outages, slow-alert line) and 90 daily uptime bars, all rendered server-side as SVG
- TLS certificate expiry tracking with one warning before expiry and one notice after renewal
- Slow-response warnings when a site stays much slower than its own usual speed, without marking it DOWN
- Optional content checks per monitor: text the page must or must not contain, and a JSON field that must equal an expected value
- Optional remote agents (a small Go program in [`agent/`](agent/README.md)) that check from other locations; a monitor is DOWN only when a majority of locations agree
- SSRF protection that rejects private, loopback, link-local, multicast, and reserved targets by default
- Celery Beat scheduling, separate Celery check jobs, Redis broker, and PostgreSQL persistence
- Ninety-day check-result retention by default; incident history is retained
- Public minimal `GET /healthz` endpoint and an opt-in, read-only [`GET /api/widget-status`](#phone-widget-status) for a phone widget; every other public route returns 404
- Installable PWA with a purpose-built icon and a privacy-safe offline shell

## Architecture

```text
Public internet -> monitor.kvn.onl/healthz -> Nginx -> Gunicorn
Phone widget -> monitor.kvn.onl/api/widget-status -> Nginx -> Gunicorn
Public internet -> every other path ---------------------> 404

Phone/browser -> Tailscale HTTPS -> 127.0.0.1:8080 Nginx -> Gunicorn -> PostgreSQL
                                                        |
Celery Beat -> due dispatcher -> Redis -> Celery worker -> target URLs
                                                 |
                           state/incident -> kvn-notify queue -> Web Push -> email fallback

Go agents on other servers (optional, over Tailscale)
  -> fetch the monitor list, check target URLs, post results -> same state machine
```

Beat asks for due monitors every 60 seconds. The dispatcher atomically advances each monitor's persisted `next_check_at` and enqueues one task per monitor. A database-backed, expiring execution claim prevents overlapping requests for the same monitor. The state machine writes the check result, counters and incident, and queues the alert with [kvn-notify](https://github.com/kevinp260/kvn-notify), in one transaction. Push and SMTP happen afterward in the worker, never inside the monitor transaction.

The pinned deployment stack uses Django 5.2 LTS, Celery 5.6, PostgreSQL 18, Redis 8.2, Gunicorn, and WhiteNoise. Gunicorn is published only on host loopback. PostgreSQL and Redis have no published host ports in Compose. Tailscale access is an additional network boundary, not a replacement for the application's password, OTP, CSRF, and HTTPS protections.

## Quick production-style setup with Docker Compose

Requirements: Docker Engine with the Compose plugin, Nginx, Certbot, Tailscale on the monitor host and your phone/computer, a DNS record for `monitor.kvn.onl`, and outbound access to target sites, browser push services, and your SMTP server.

1. Copy and edit the environment file:

   ```bash
   cp .env.example .env
   python -c 'import secrets; print(secrets.token_urlsafe(64))'
   ```

   Put the generated value in `SECRET_KEY`. Set a strong `POSTGRES_PASSWORD` and the SMTP values. Django and the PostgreSQL container use the same `POSTGRES_*` settings, so there is no duplicate connection URL to maintain. Never commit `.env`.

   Join the host to your tailnet, find its full `*.ts.net` DNS name with `tailscale status`, and replace `monitor-host.your-tailnet.ts.net` in both `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`. Keep the public `monitor.kvn.onl` entries because the public health probe uses them.

2. Build and start the stack:

   ```bash
   docker compose build
   docker compose up -d
   docker compose ps
   ```

   The web container runs database migrations before Gunicorn starts. Worker and Beat wait for the web health check, so they do not query an unmigrated database.

3. Generate one long-lived VAPID key pair:

   ```bash
   docker compose run --rm web python manage.py generate_vapid_keys
   ```

   Copy both printed values into `.env`, set `VAPID_SUBJECT` to a monitored `mailto:` address, and set `WEB_PUSH_ENABLED=true`. Keep the private key secret and backed up. Recreate the application services after changing `.env`:

   ```bash
   docker compose up -d --force-recreate web worker beat
   ```

4. Create the initial administrator:

   ```bash
   docker compose exec web python manage.py createsuperuser
   ```

5. Configure public Certbot and private Tailscale Serve as described below. Open the private URL printed by `tailscale serve`, for example `https://monitor-host.your-tailnet.ts.net/`. Starting at `/` ensures first-time users are sent directly into TOTP enrollment after entering their password.

6. Sign in with the superuser credentials. On the first login, scan the QR code into an authenticator app or password manager and verify one code. Save the generated recovery codes somewhere separate from your phone. Then choose **Add monitor**, enter a name and complete public URL, and save. Enabled monitors are due immediately and normally show a result after the next one-minute dispatcher cycle. **Check now** enqueues a worker task and returns immediately.

7. Open **Notifications** from each private browser/PWA and select **Enable on this device**, then send a test. Browser permission and subscriptions are per origin and per browser profile.

### Install on a phone or desktop

Once Tailscale Serve is active, open the private `https://…ts.net` URL in a current browser and use **Install app** or **Add to Home Screen**. The installed app opens in its own window with the Uptime Monitor icon and includes shortcuts for adding a monitor and viewing incidents where supported.

If you previously installed the PWA from `https://monitor.kvn.onl`, uninstall it and install again from the private Tailscale URL. A PWA, service worker, login session, notification permission, and push subscription are all tied to their web origin; they cannot migrate from the public hostname to the private hostname.

The PWA never stores authenticated dashboards, monitor results, or incident data in its cache. If the device is offline, it shows a generic connection screen rather than stale operational data. Installing or uninstalling the PWA has no effect on Celery: monitoring and alerts continue on the server.

Useful status commands:

```bash
docker compose ps
docker compose logs --tail=200 web
docker compose logs --tail=200 worker
docker compose logs --tail=200 beat
curl -fsS https://monitor.kvn.onl/healthz
curl -I https://monitor.kvn.onl/
tailscale serve status
```

## Local development without Compose

This path is optional; the hosted deployment does not use a host virtual environment. A local `.venv` is ignored by Git and can be deleted at any time. SQLite is allowed only for development/tests; production uses PostgreSQL.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements/production.txt
export DEBUG=true
export SECRET_KEY=development-only
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Celery still needs Redis. In separate shells, with the same environment:

```bash
celery -A config worker -l INFO
celery -A config beat -l INFO
```

## Adding and managing monitors

The dashboard is private and requires a password plus a verified TOTP device. There is no public registration. A monitor form exposes:

- name and HTTP/HTTPS URL
- enabled state
- common intervals from 1 to 60 minutes
- request timeout from 3 to 60 seconds
- consecutive failure and recovery thresholds
- accepted final HTTP status range (default `200–399`)
- redirect following
- slow-response alerts on/off and an optional fixed threshold in milliseconds
- optional content checks (see below)
- optional name on the phone widget (see below)

The detail page provides **Check now**, edit, enable/disable, permanent deletion, recent checks, recent incidents, streak counters, and configuration. Permanent deletion cascades to history and requires a confirmation page; disabling preserves history. Disabling a monitor that is DOWN closes its open incident as **STOPPED** (ended when monitoring stopped, no recovery alert; an opening alert not yet sent is cancelled) and resets its state to UNKNOWN. If it is enabled again while still failing, the outage is confirmed afresh: a new incident and a DOWN alert once the failure threshold is reached.

## Login, TOTP, and session behavior

The initial user is created manually with Django's standard `createsuperuser`; no default password or automatic privileged account exists. All dashboard routes and `/admin/` require a verified OTP session. TOTP uses the standard authenticator format, so it works with authenticator apps and password managers that support six-digit time-based codes. Recovery codes are available under **Security**.

Wrong passwords are limited: after 5 for one username within 15 minutes, that username is locked until the 15 minutes are up, even for the right password, and the web log shows `login locked after 5 wrong passwords username=…`. A wider limit of 20 failures across all usernames stops someone cycling through names. The admin uses the same login page, so it's covered too. The six-digit code step has its own throttle from django-otp. Tune with `LOGIN_FAILURE_LIMIT`, `LOGIN_FAILURE_LIMIT_ALL_USERS` and `LOGIN_LOCKOUT_SECONDS`. If you lock yourself out, wait it out or clear the counters with `docker compose exec web python manage.py shell -c "from django.core.cache import cache; cache.clear()"`.

The signed-in session uses Django's server-side session framework, secure/HttpOnly/SameSite cookies, and a sliding 90-day expiry. Activity extends the expiry; signing out, deleting the session server-side, changing relevant account state, or clearing browser data ends it. There is no permanent bearer token or secret embedded in the PWA. Tailscale access can also be revoked independently at the device or identity level.

Receiving Web Push does not depend on the dashboard session staying logged in: the browser's push service can wake the service worker and show the alert. If the session has expired, opening that notification asks for password and TOTP again. The device must be connected to Tailscale to open the private dashboard link, but the notification itself may arrive over the browser vendor's normal push channel.

## How outage confirmation works

With the default failure threshold of 2:

```text
10:00  HTTP 200 -> UP
10:05  HTTP 502 -> remains UP; failure streak begins
10:10  HTTP 502 -> DOWN; incident starts at 10:05; one DOWN event
10:15  HTTP 502 -> same incident; no new alert
10:20  HTTP 200 -> UP; incident resolves; one RECOVERY event
```

The task stores every actual result. Application exceptions before a real outcome are logged as internal failures and do not change the target's state. An execution UUID makes redelivered check jobs idempotent.

## Content checks

A status code alone misses many real failures: a framework error page served with `200`, a hosting "maintenance" or "suspended" page, a blank page after a bad deploy, or a health endpoint that answers `200` with `{"status": "degraded"}`. Each monitor can optionally require:

| Setting | Fails the check when | Example |
|---|---|---|
| Page must contain | the text is missing (not case-sensitive) | `Sign in` |
| Page must not contain | the text is present (not case-sensitive) | `Maintenance` |
| JSON field + expected value | the field is missing, or not equal to the value | `checks.database` = `ok` |

JSON paths are dot-separated; numeric segments index lists (`items.0.state`). Strings compare exactly; `true`/`false`/`null` ignore case; numbers compare numerically (`200` matches `200.0`). With an empty expected value the field just has to exist and not be `null`.

A failed content check is recorded as `CONTENT_ERROR` (e.g. `JSON field checks.database is "error", expected "ok"`) and goes through the normal failure threshold, incident, DOWN and RECOVERY flow. HTTP errors are reported first, and content is checked on the final page after redirects.

The body is only downloaded for monitors that configure a content check, and only up to `CONTENT_CHECK_MAX_BYTES` (default 131072, i.e. 128 KB), decompressed and decoded with the response's charset. Text after that point is not searched, for "must contain" and "must not contain" alike, so choose words near the top of the page. Decompression is bounded by the same limit, so a small, highly compressed response cannot use more memory than that, and the monitor's timeout covers the whole check, including redirects and reading the body. Response times are still measured to the arrival of the response headers, so enabling a content check does not change the charts or slow alerts. A JSON response larger than the cap fails with a clear message rather than being parsed partially.

Pages are read as the server sends them; JavaScript is not run. A single-page app (React, Vue, Angular, etc. without server-side rendering) sends an almost empty HTML shell and draws its text in the browser, so words such as "Sign in" are not in what the monitor downloads. For those sites, use text that is in the page source (view it with Ctrl+U; the `<title>` is a good choice), or better, add a monitor for the app's API with a JSON check. When "must contain" fails on a page that looks like such a shell (scripts present, under 200 characters of visible text), the error message says so.

## Remote agents (multiple check locations)

The built-in Celery checker runs on the monitoring server. Agents add more locations: each is a small Go program on another machine that fetches the monitor list from this server, checks every monitor on its own schedule, and posts the results back.

**Deploying one:** add it on the **Agents** page, download the latest "Uptime agent" release from GitHub (built automatically by `.github/workflows/agent.yml`), copy it to a Linux server on your tailnet and run `sudo sh install.sh`. The step-by-step guide, where to place agents and troubleshooting are in [`agent/README.md`](agent/README.md).

- **Majority rule.** Each location applies the monitor's failure and recovery thresholds to its own checks. A monitor goes DOWN when a majority of the locations that reported recently see it DOWN (1 of 1, 2 of 2, 2 of 3, ...), and recovers when that is no longer true. A location that has not reported for about three check intervals stops voting, and a disabled agent never votes. With no agents, behaviour is exactly the single-checker behaviour described above.
- **What you see.** The dashboard notes "Failing from …" when only some locations see a problem. Each monitor page gets a **Locations** panel (state, last result, response time, 24 h uptime and certificate per location), and check lists get a Location column. DOWN alerts name the locations that confirmed the outage. Charts, uptime percentages and slow-response alerts stay on the built-in checker so response times from different places are never mixed.
- **Managing agents.** Open **Agents** to add one. Its token is shown once; only a SHA-256 hash is stored. Agents can be disabled (token rejected, no vote), given a new token, or deleted along with their check history.
- **Network.** Agents use `GET /api/agent/v1/config` and `POST /api/agent/v1/results` with a bearer token; these endpoints have no session, cookies or CSRF. Like the dashboard, they are only reachable through Tailscale, so each agent host joins the tailnet and nothing new is exposed publicly. Results are idempotent by `check_id`; results older than an hour, for unknown or disabled monitors, or malformed ones are rejected individually and reported back to the agent.

```env
# How the built-in checker is labelled, and how often agents re-read the monitor list.
PRIMARY_LOCATION_NAME=Monitor server
AGENT_CONFIG_POLL_SECONDS=60
```

## Warnings: expiring certificates and slow responses

Warnings are for sites that are **UP but need attention**. They are separate from outages: they never create incidents, never change UP/DOWN state, and an error while evaluating them is logged without affecting the check. Each warning sends one alert when it opens and one notice when it clears, through the same Web Push → email outbox as outages.

**Certificate expiry.** Every healthy HTTPS check records the verified certificate's expiry date. When redirects are followed, the soonest-expiring certificate along the redirect chain is the one tracked, and the host is shown. A warning opens when it is within `SSL_EXPIRY_WARNING_DAYS` (default 14) and clears automatically once a renewed certificate is seen. An already expired certificate fails TLS verification, so the normal DOWN logic takes over.

**Slow responses.** Each monitor learns a baseline from its own successful checks over the last 7 days (the most recent hour excluded, refreshed hourly, at least 30 samples). The automatic threshold is the largest of `SLOW_RESPONSE_FACTOR` × the 7-day median, the 7-day 95th percentile, and `SLOW_RESPONSE_MIN_MS`. A warning opens when the median of the last `SLOW_RESPONSE_WINDOW` checks (all healthy) exceeds it, so one slow request never alerts. It clears once that median falls below 80% of the threshold, which prevents flapping. A fixed threshold can be set per monitor instead, and alerts can be turned off per monitor. Because the baseline adapts, a slowdown that lasts for days eventually becomes the new normal and clears.

```env
SSL_EXPIRY_WARNING_DAYS=14
SLOW_RESPONSE_WINDOW=5
SLOW_RESPONSE_FACTOR=3
SLOW_RESPONSE_MIN_MS=500
```

## Dashboard visuals

Charts are plain SVG generated by `monitoring/services/charts.py` from aggregates in `monitoring/services/stats.py`, coloured by `static/charts.css`. There is no chart library, CDN or JavaScript build step, which keeps them compatible with the strict Content-Security-Policy (`script-src 'self'; style-src 'self'`, no inline styles). Hovering any bar, cell or time slot shows a native tooltip with the exact numbers.

Status strips use three cues so they are readable without colour: healthy cells are short, cells with failed checks are full height and hatched, and cells that overlap a confirmed outage are full height and solid. The gauge's zones come from the monitor's own baseline (green up to the usual 95th percentile, red from the slow-alert threshold); after a failed check it shows "Last check failed" rather than a misleadingly fast error-page time. The dashboard and detail pages reload every 60 seconds while visible (`static/autorefresh.js`), pausing while the tab is hidden or a form field has focus.

## Phone widget status

`GET /api/widget-status` returns a small JSON summary for a home-screen widget. It is **public**: a widget can't sign in or keep a secret, so anyone who finds the address can read it. That's why nothing is in it by default. To add a monitor, edit it, open **Phone widget** and enter a neutral name such as `App 1`; clear the name to remove it. Changes show within 30 seconds.

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-17T00:40:00+00:00",
  "monitors": [
    {
      "label": "App 1",
      "state": "UP",
      "stale": false,
      "down_since": null,
      "last_outage_at": "2026-12-14T09:10:00+00:00",
      "response_ms": 240,
      "uptime_24h": 100.0,
      "ssl_days": 12,
      "hourly_ms": [231, 240, null]
    }
  ]
}
```

- `state` is `UP`, `DOWN`, `UNKNOWN` or `PAUSED` (disabled). Monitors that are down come first.
- `stale` is true when checks stopped running, for example because the worker is down: don't trust `state` then.
- `response_ms` is null when the last check failed. `hourly_ms` has 24 averages, one per clock hour, oldest first (shortened above); null means no healthy check in that hour.

URLs, real names, hosts, status codes, error texts and locations are never included. The widget is for a glance; alerts still go out by push and email. The reasoning is in [docs/decisions/0001](docs/decisions/0001-public-widget-status.md).

## Web Push and SMTP fallback

Alerts are delivered by [kvn-notify](https://github.com/kevinp260/kvn-notify), declared in `monitoring/notification_types.py` and queued from `monitoring/alerts.py`. When Web Push is enabled, each DOWN, RECOVERY, warning or warning-cleared alert is pushed to every active device. If at least one push service accepts it, email is not sent. If there are no devices, or every device fails, one email goes to `ALERT_EMAIL_TO`. Temporary push errors are retried after 1, 2, 4 and 8 minutes before counting as failed. A `404` or `410` response from a push service deactivates that device. Without Web Push, alerts go straight to email.

Every alert and each delivery attempt is visible in Django admin under **Notifications**, with its status and last error. The **Retry the selected deliveries now** action queues failed ones again. Sent records are deleted after 90 days.

The status bar badge on phones is `static/icons/uptime-badge-96.png`, a white symbol on transparency; `python manage.py check` warns if it is ever replaced with an image Android would show as a white square.

Push messages contain only the monitor name, state, a concise cause/duration, and a private in-app path. They do not contain Python tracebacks or credentials. The private VAPID key lives only in `.env`; the public key is intentionally sent to the browser. If VAPID keys are changed, existing browser subscriptions should be disabled and registered again.

SMTP remains the required fallback. Configure these values in `.env`:

```env
EMAIL_ENABLED=true
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_USE_TLS=true
EMAIL_USE_SSL=false
EMAIL_HOST_USER=monitor@example.com
EMAIL_HOST_PASSWORD=replace-me
EMAIL_FROM=monitor@example.com
ALERT_EMAIL_TO=owner@example.com,second-owner@example.com
# The dashboard's public address, for the button in alert emails.
# Defaults to the first CSRF_TRUSTED_ORIGINS entry.
SITE_URL=https://monitor.example.com
```

Use TLS or SSL, never both. Alert recipients may be comma-separated. An email delivery error does not roll back or reopen an incident. The persisted email event is marked failed and retried by the periodic dispatcher with bounded exponential backoff. Logs contain IDs and errors, not SMTP credentials.

## URL safety and private targets

Only `http://` and `https://` URLs without embedded credentials are accepted. Before each request and each redirect, DNS answers are checked. Every address that is not publicly routable is rejected by default: private RFC1918, loopback, link-local (including common cloud metadata endpoints), multicast, unspecified, reserved, documentation and benchmarking ranges, and the shared address space `100.64.0.0/10` (carrier-grade NAT, some metadata endpoints such as `100.100.100.200`, and **Tailscale addresses**). Agents apply the same rules. TLS verification remains enabled.

To monitor services by their Tailscale address or `*.ts.net` name, set `ALLOW_PRIVATE_TARGETS=true`; otherwise those checks fail with "resolves to a private, local, or reserved address".

For a trusted internal network, `ALLOW_PRIVATE_TARGETS=true` allows private targets. This deliberately expands SSRF reach: any authenticated administrator can then make workers connect to internal HTTP services. Keep administrator access tightly controlled and use host/firewall egress restrictions as a second layer.

## Production reverse proxy and HTTPS

The example [Nginx configuration](deploy/nginx.conf) contains two deliberately different listeners:

- Public port 80 for `monitor.kvn.onl`: ACME challenge files, exact `/healthz`, exact `/api/widget-status` (rate-limited), and `404` for everything else. It contains no certificate paths or port 443 listener; Certbot adds those.
- Private `127.0.0.1:8080`: the complete application, reachable only on the host and used as Tailscale Serve's upstream.

### Public health endpoint and Certbot

1. Point the public DNS A/AAAA records for `monitor.kvn.onl` at this independent monitor VPS.
2. Install and enable the supplied Nginx server block, run `sudo nginx -t`, and reload Nginx.
3. Run `sudo certbot --nginx -d monitor.kvn.onl --redirect`.
4. Run `sudo nginx -t`, reload if needed, and verify renewal with `sudo certbot renew --dry-run`.
5. Inspect the Certbot-created HTTPS server and retain the same exact `/healthz` and `/api/widget-status` proxies and catch-all `404` rule.

Verify from a device that is not connected to Tailscale:

```bash
curl -fsS https://monitor.kvn.onl/healthz
curl -fsS https://monitor.kvn.onl/api/widget-status
curl -I https://monitor.kvn.onl/
curl -I https://monitor.kvn.onl/admin/
curl -I https://monitor.kvn.onl/api/agent/v1/config
```

The first command must return `{"status":"ok"}`, the second the widget JSON. The last three must return `404`, not a redirect to login. Configure the independent third-party monitor against the exact health URL.

**Adding the widget address to an existing server:** Certbot has edited the live file, so don't overwrite it with the one from this repository. Copy two parts of `deploy/nginx.conf` into it: the `limit_req_zone` line above the first `server {`, and the `location = /api/widget-status` block into the `monitor.kvn.onl` server that has `listen 443 ssl`. Then run `sudo nginx -t` and `sudo systemctl reload nginx`.

### Private management access with Tailscale Serve

Install [Tailscale](https://tailscale.com/docs/features/tailscale-serve) on the VPS and each authorized phone/computer, sign them into the same tailnet, and enable MagicDNS/HTTPS when prompted. Then run on the VPS:

```bash
sudo tailscale up
sudo tailscale serve --bg --https=443 http://127.0.0.1:8080
tailscale serve status
```

Use the `https://<node>.<tailnet>.ts.net` address printed by the command. Tailscale terminates a valid private HTTPS certificate and proxies only tailnet traffic to the loopback Nginx listener. Do not use `tailscale funnel`: Funnel is specifically for public exposure. Do not open port `8080` in the host firewall.

Tailscale access-control policy still applies to Serve. On a shared tailnet, restrict TCP 443 on this node to your identity or chosen devices in the Tailscale admin policy. Test the policy from an allowed device and from a tailnet identity/device that should be denied before relying on it.

Set `ALLOWED_HOSTS` to both `monitor.kvn.onl` and the exact Tailscale DNS hostname. Add both corresponding `https://` origins to `CSRF_TRUSTED_ORIGINS`. Django trusts the proxy's HTTPS header, uses secure cookies, and emits the configured HSTS policy. The private Nginx listener adds a same-origin CSP compatible with the local PWA and push subscription calls.

This application remains secure even if a tailnet member discovers the private URL because Django authentication, TOTP, CSRF, and normal authorization still apply. Tailscale is the outer network boundary, not an authentication shortcut.

## Migrations and application updates

Migrations run automatically when the web service starts. To inspect or run them manually:

```bash
docker compose exec web python manage.py showmigrations
docker compose exec web python manage.py migrate
```

For an update, back up first, replace the application files, review `.env.example` for new settings, and run:

```bash
docker compose build --pull
docker compose up -d
docker compose ps
```

Watch web and worker logs through at least one successful dispatcher cycle. Do not blindly prune the PostgreSQL volume.

Remote agents are updated separately and only when a new "Uptime agent" release is published. A server update never requires one. See [`agent/README.md`](agent/README.md#upgrading) for upgrading an agent, and its "Shipping an agent change" section for how a code change becomes a release.

## Backups and restore

The persistent database is the Compose volume named `uptime-monitor_postgres_data` (the Compose project prefix may differ if explicitly overridden). Check results, monitor configuration, incidents, users, TOTP devices/recovery codes, browser subscriptions, and alert events all live in PostgreSQL. Redis is only the task broker; PostgreSQL is the source of truth.

Create a compressed logical backup:

```bash
docker compose exec -T postgres pg_dump -U uptime_monitor -d uptime_monitor -Fc > uptime-monitor.dump
```

Test backups on a separate environment. To restore, stop writers, make a safety backup of the current database, then run the destructive restore deliberately:

```bash
docker compose stop web worker beat
docker compose exec -T postgres pg_restore -U uptime_monitor -d uptime_monitor --clean --if-exists < uptime-monitor.dump
docker compose up -d
```

If the target database does not yet contain the schema, add `--create` and connect to the `postgres` maintenance database as appropriate. Back up `.env` separately in an encrypted secret store; it contains credentials, including the VAPID private key, and is intentionally excluded from version control. Also document which Tailscale identity owns the server so access can be recovered deliberately.

## Data retention

`CHECK_RESULT_RETENTION_DAYS=90` controls raw check-result retention. A daily Celery task deletes only older check results. Incidents, monitors and users are not deleted by this cleanup. Alert delivery records are kept for 90 days by kvn-notify.

The UI's uptime percentage is explicitly check-based (`successful checks / total checks`) and is not millisecond-accurate availability accounting.

## Testing and validation

Tests never call public websites. HTTPX uses a mock transport and DNS is mocked.

```bash
DEBUG=true SECRET_KEY=test python manage.py makemigrations --check --dry-run
DEBUG=true SECRET_KEY=test python manage.py migrate --noinput
DEBUG=true SECRET_KEY=test python manage.py check
DEBUG=true SECRET_KEY=test python manage.py test
UPTIME_ENV_FILE=.env.example docker compose --env-file .env.example config --quiet
docker compose build
```

The suite covers healthy checks, temporary and confirmed failures, continued outages, recovery thresholds, 404/500/502/503/504, timeout/DNS/connection/TLS errors, redirects, private-address rejection, disabled scheduling, persistent execution claims, alert idempotency/failure/fallback, certificate expiry and renewal, slow-response baselines and hysteresis, keyword and JSON content checks, multi-location majority voting, the agent API and its JSON contract (shared with the Go tests), the public widget status and the fields it may expose, chart aggregation and SVG output, OTP-gated routes, CSRF-protected push registration, expired push subscriptions, health, and monitor registration.

## Troubleshooting

- **Monitors remain UNKNOWN:** check `worker` and `beat` logs, then verify Redis and PostgreSQL health with `docker compose ps`.
- **Check now says it cannot queue:** Redis is unavailable or `REDIS_URL` is wrong.
- **Checks show DNS_ERROR:** the message says which kind. *Name not found* means the domain has no such record: check the URL and the domain's DNS. *No answer from the DNS server* means the lookup itself failed; it was already retried once after a second. The worker uses the host's DNS. Response times include the name lookup, so a slow resolver makes every check of the affected domains slower: pointing the worker at public DNS (1.1.1.1, 9.9.9.9, 8.8.8.8 with `dns:` in `compose.yml`) was tried in October 2026 and made checks of some domains 2–4× slower than the provider's resolver, while removing the rare unanswered lookups. With the retry and a second location, the host's resolver is the better trade-off. To try a different resolver, compare a week of response times before and after.
- **Checks show INVALID_URL:** inspect the URL and DNS answers. A public hostname resolving to any private/reserved address is blocked unless private targets are enabled.
- **No email:** inspect failed deliveries under **Notifications** in Django admin and the worker logs. Verify `EMAIL_ENABLED`, recipients, TLS/SSL choice, SMTP firewall egress, and provider credentials.
- **No push prompt:** use the private HTTPS Tailscale URL, check browser support and site permission, and make sure the PWA was not installed from the old public origin.
- **Test push is queued but never arrives:** inspect the delivery under **Notifications** in Django admin and the worker logs, confirm outbound HTTPS/DNS, then disable and re-enable notifications on that device. Email fallback applies to incident transitions, not the manual test button.
- **CSRF or DisallowedHost errors:** ensure both the public hostname and exact Tailscale HTTPS hostname/origin are in `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, then recreate the web container.
- **Private URL does not open:** verify the client is connected to the same tailnet, `tailscale serve status` points to `127.0.0.1:8080`, Nginx listens there, and the tailnet access policy permits the device.
- **Public dashboard is visible:** stop and fix Nginx immediately. The public `/`, `/admin/`, `/account/`, static, manifest, and service-worker paths must all return 404; only exact `/healthz`, exact `/api/widget-status` and ACME validation are public.
- **502 from Nginx:** verify `web` is healthy and listening only on `127.0.0.1:8000`; inspect migration and Gunicorn logs.
- **Repeated rapid checks after downtime:** the scheduler skips missed intervals and advances from the persisted schedule to the next future slot; inspect `next_check_at` in Django admin if behavior differs.

## Monitoring applications you own

A useful convention is:

```text
GET /health/live/   web process is alive
GET /health/ready/  dependencies needed to serve users are healthy
```

Keep these responses small and free of secrets. Also monitor the public homepage or API entry point: an internal readiness endpoint alone does not prove that public DNS, TLS, routing, and the reverse proxy work.
