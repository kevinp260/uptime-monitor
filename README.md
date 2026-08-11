# Self-Hosted Uptime Monitor

A small private operations tool that checks HTTP/HTTPS services, confirms failures, records incidents, and sends email only when a monitor becomes `DOWN` or recovers. Monitors are added through the authenticated web UI and stored in PostgreSQL; no target is hardcoded.

## The deployment rule that matters most

Run this monitor on a different server and failure domain from the applications it checks:

- VPS/server A: this uptime monitor
- VPS/server B/C/etc.: production websites and APIs

If the monitored VPS loses power, networking, or its reverse proxy, the monitor must still be alive to send the alert. This application also cannot detect the total loss of its own host, so configure one independent third-party uptime check against `https://monitor.kvn.onl/healthz`.

## What it does

- Authenticated dashboard and simple monitor create/edit/enable/disable/delete UI
- HTTP status and response-time checks without downloading response bodies
- Per-monitor intervals, timeouts, accepted status range, redirect behavior, and failure/recovery thresholds
- Normalized HTTP, timeout, DNS, connection, TLS, invalid URL, and unknown network errors
- Atomic outage confirmation, one open incident per monitor, and recovery tracking
- One-time DOWN and RECOVERY SMTP alerts with a persisted retry outbox
- Paginated check history, filterable incident history, and check-based uptime percentages
- SSRF protection that rejects private, loopback, link-local, multicast, and reserved targets by default
- Celery Beat scheduling, separate Celery check jobs, Redis broker, and PostgreSQL persistence
- Ninety-day check-result retention by default; incident history is retained
- Public minimal `GET /healthz` endpoint
- Installable PWA with a purpose-built icon and a privacy-safe offline shell

## Architecture

```text
Browser -> Nginx/HTTPS -> Django + Gunicorn -> PostgreSQL
                              |
Celery Beat -> due dispatcher -> Redis -> Celery worker -> target URLs
                                                 |
                                  state/incident/outbox -> SMTP
```

Beat asks for due monitors every 60 seconds. The dispatcher atomically advances each monitor's persisted `next_check_at` and enqueues one task per monitor. A database-backed, expiring execution claim prevents overlapping requests for the same monitor. The state machine writes the check result, counters, incident, and notification event in one transaction. SMTP happens afterward, never inside the monitor transaction.

The pinned deployment stack uses Django 5.2 LTS, Celery 5.6, PostgreSQL 18, Redis 8.2, Gunicorn, and WhiteNoise. PostgreSQL and Redis have no published host ports in Compose.

## Quick production-style setup with Docker Compose

Requirements: Docker Engine with the Compose plugin, a DNS record for the monitor hostname, and outbound access to target sites and your SMTP server.

1. Copy and edit the environment file:

   ```bash
   cp .env.example .env
   python -c 'import secrets; print(secrets.token_urlsafe(64))'
   ```

   Put the generated value in `SECRET_KEY`. Set a strong `POSTGRES_PASSWORD`, the real hostname, and the SMTP values. Django and the PostgreSQL container use the same `POSTGRES_*` settings, so there is no duplicate connection URL to maintain. Never commit `.env`.

2. Build and start the stack:

   ```bash
   docker compose build
   docker compose up -d
   docker compose ps
   ```

   The web container runs database migrations before Gunicorn starts. Worker and Beat wait for the web health check, so they do not query an unmigrated database.

3. Create the initial administrator:

   ```bash
   docker compose exec web python manage.py createsuperuser
   ```

4. Configure the HTTPS reverse proxy below, then open `https://monitor.kvn.onl/login/`.

5. Sign in, choose **Add monitor**, enter a name and complete public URL, and save. Enabled monitors are due immediately and normally show a result after the next one-minute dispatcher cycle. **Check now** enqueues a worker task and returns immediately.

### Install on a phone or desktop

Once HTTPS is active, open `https://monitor.kvn.onl` in a current browser and use **Install app** or **Add to Home Screen** from the browser menu. The installed app opens in its own window with the Uptime Monitor icon and includes shortcuts for adding a monitor and viewing incidents where the platform supports them.

The PWA never stores authenticated dashboards, monitor results, or incident data in its cache. If the device is offline, it shows a generic connection screen rather than stale operational data. Installing or uninstalling the PWA has no effect on Celery: monitoring and alerts continue on the server.

Useful status commands:

```bash
docker compose ps
docker compose logs --tail=200 web
docker compose logs --tail=200 worker
docker compose logs --tail=200 beat
curl -fsS https://monitor.kvn.onl/healthz
```

## Local development without Compose

SQLite is allowed only for development/tests. Production uses PostgreSQL.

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

The dashboard is private and requires Django authentication. There is no public registration. A monitor form exposes:

- name and HTTP/HTTPS URL
- enabled state
- common intervals from 1 to 60 minutes
- request timeout from 3 to 60 seconds
- consecutive failure and recovery thresholds
- accepted final HTTP status range (default `200–399`)
- redirect following

The detail page provides **Check now**, edit, enable/disable, permanent deletion, recent checks, recent incidents, streak counters, and configuration. Permanent deletion cascades to history and requires a confirmation page; disabling preserves history.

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

## SMTP alerts

Configure these values in `.env`:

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
```

Use TLS or SSL, never both. Alert recipients may be comma-separated. A delivery error does not roll back or reopen an incident. The persisted notification event is marked failed and retried by the periodic dispatcher with bounded exponential backoff. Logs contain IDs and errors, not SMTP credentials.

## URL safety and private targets

Only `http://` and `https://` URLs without embedded credentials are accepted. Before each request and each redirect, DNS answers are checked. Private RFC1918, loopback, link-local (including common cloud metadata endpoints), multicast, unspecified, and reserved addresses are rejected by default. TLS verification remains enabled.

For a trusted internal network, `ALLOW_PRIVATE_TARGETS=true` allows private targets. This deliberately expands SSRF reach: any authenticated administrator can then make workers connect to internal HTTP services. Keep administrator access tightly controlled and use host/firewall egress restrictions as a second layer.

## Production reverse proxy and HTTPS

The example [Nginx configuration](deploy/nginx.conf) is an HTTP-only bootstrap server that proxies `monitor.kvn.onl` to the loopback-only Compose port and supplies forwarded host, protocol, and client address headers. It intentionally contains no certificate paths or port 443 listener; Certbot adds those.

At a high level:

1. Install Nginx, Certbot, and Certbot's Nginx plugin on the host.
2. Point the DNS A/AAAA record for `monitor.kvn.onl` at this independent monitor VPS.
3. Install and enable the supplied HTTP server block, run `nginx -t`, and reload Nginx.
4. Run `sudo certbot --nginx -d monitor.kvn.onl --redirect`.
5. Run `nginx -t` again, reload Nginx if needed, and verify automatic renewal with `sudo certbot renew --dry-run`.

Do not sign in over plain HTTP before the certificate is installed. The ACME challenge path is served directly by Nginx, while Django redirects other insecure application requests to HTTPS.

Set `ALLOWED_HOSTS=monitor.kvn.onl,127.0.0.1,localhost` and `CSRF_TRUSTED_ORIGINS=https://monitor.kvn.onl`. Django trusts `X-Forwarded-Proto`, redirects any request not marked secure, uses secure session and CSRF cookies, and emits a one-year HSTS policy with `includeSubDomains` and `preload`. Nginx also redirects public HTTP before a request reaches Django. HSTS is emitted only by Django to avoid duplicate headers. Do not publish ports for PostgreSQL or Redis.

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

## Backups and restore

The persistent database is the Compose volume named `uptime-monitor_postgres_data` (the Compose project prefix may differ if explicitly overridden). Check results, monitor configuration, incidents, users, and alert events all live in PostgreSQL. Redis is only the task broker; PostgreSQL is the source of truth.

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

If the target database does not yet contain the schema, add `--create` and connect to the `postgres` maintenance database as appropriate. Back up `.env` separately in an encrypted secret store; it contains credentials and is intentionally excluded from version control.

## Data retention

`CHECK_RESULT_RETENTION_DAYS=90` controls raw check-result retention. A daily Celery task deletes only older check results. Incidents, monitors, users, and notification events are not deleted by this cleanup.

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

The suite covers healthy checks, temporary and confirmed failures, continued outages, recovery thresholds, 404/500/502/503/504, timeout/DNS/connection/TLS errors, redirects, private-address rejection, disabled scheduling, persistent execution claims, alert idempotency/failure, authentication, health, and monitor registration.

## Troubleshooting

- **Monitors remain UNKNOWN:** check `worker` and `beat` logs, then verify Redis and PostgreSQL health with `docker compose ps`.
- **Check now says it cannot queue:** Redis is unavailable or `REDIS_URL` is wrong.
- **Checks show INVALID_URL:** inspect the URL and DNS answers. A public hostname resolving to any private/reserved address is blocked unless private targets are enabled.
- **No email:** inspect failed `NotificationEvent` rows in Django admin and worker logs. Verify `EMAIL_ENABLED`, recipients, TLS/SSL choice, SMTP firewall egress, and provider credentials.
- **CSRF or DisallowedHost errors:** ensure the public hostname and exact HTTPS origin are in `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, then recreate the web container.
- **502 from Nginx:** verify `web` is healthy and listening only on `127.0.0.1:8000`; inspect migration and Gunicorn logs.
- **Repeated rapid checks after downtime:** the scheduler skips missed intervals and advances from the persisted schedule to the next future slot; inspect `next_check_at` in Django admin if behavior differs.

## Monitoring applications you own

A useful convention is:

```text
GET /health/live/   web process is alive
GET /health/ready/  dependencies needed to serve users are healthy
```

Keep these responses small and free of secrets. Also monitor the public homepage or API entry point: an internal readiness endpoint alone does not prove that public DNS, TLS, routing, and the reverse proxy work.
