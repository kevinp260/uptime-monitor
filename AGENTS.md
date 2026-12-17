# AGENTS.md — Self-Hosted Uptime Monitoring Service

## 1. Mission

Build a small, reliable, self-hosted uptime monitoring application that checks a configurable list of websites/services at regular intervals and alerts the owner only when something is wrong or when the service recovers.

The primary use case is detecting failures such as:

- HTTP 500/502/503/504 responses
- connection refused
- DNS failures
- TLS/SSL errors
- request timeouts
- unexpected HTTP status codes
- a site being completely unreachable

The application must answer:

1. Is the monitored URL reachable?
2. Is it returning an acceptable HTTP response?
3. How long did it take to respond?
4. When did a failure begin?
5. When did it recover?
6. How long was it unavailable?
7. Was an alert sent?

This application is intended to be hosted independently from the services it monitors.

---

# 2. Critical Product Rule

The monitoring service MUST NOT depend on the same server/VPS as the applications it monitors.

The deployment documentation must explicitly recommend:

- monitoring service on VPS/server A
- production applications on VPS/server B/C/etc.

If the monitored VPS dies completely, the monitoring service must remain alive and be able to send an alert.

---

# 3. MVP Scope

Implement the following first.

## Required

- authenticated admin dashboard
- create/edit/delete/enable/disable monitors
- HTTP/HTTPS URL checks
- configurable check interval
- configurable request timeout
- configurable number of consecutive failures before declaring DOWN
- configurable number of consecutive successes before declaring RECOVERED
- HTTP response status validation
- response-time measurement
- automatic retry/failure confirmation
- incident creation
- incident recovery
- email notifications
- notification only on meaningful state transitions
- check history
- incident history
- basic uptime calculations
- Docker deployment
- PostgreSQL persistence
- Redis + Celery background scheduling
- application health endpoint
- production deployment documentation
- tests for monitoring and alerting logic

## Optional after MVP

- WhatsApp notification adapter
- generic webhook adapter
- SSL certificate expiration monitoring
- keyword/content checks
- JSON response validation
- public status page
- weekly summary report
- multiple users / teams
- API tokens
- ping/TCP monitoring
- domain expiration monitoring

Do NOT delay the MVP to implement optional features.

---

# 4. Recommended Stack

Use the following unless there is a strong technical reason not to.

## Backend

- Python
- Django
- PostgreSQL

## Background work

- Celery
- Redis
- Celery Beat

## HTTP client

Prefer:

- `httpx`

The monitoring logic must not run inside normal Django web requests.

## Frontend

Use Django templates.

Do NOT build a separate SPA unless explicitly requested.

The UI should be clean, responsive, and usable on desktop and mobile.

Avoid adding a Node frontend toolchain unless required.

## Production server

- Gunicorn
- Nginx or another reverse proxy on the host
- Docker Compose

---

# 5. Project Philosophy

Prioritize:

1. reliability
2. simplicity
3. clear failure detection
4. easy deployment
5. easy debugging
6. low maintenance

Do not turn this into a general-purpose observability platform.

This application is an uptime monitor, not a replacement for Prometheus, Grafana, Sentry, or centralized logging.

---

# 6. Authentication

Use Django authentication.

For the MVP:

- no public registration
- only authenticated users may access monitoring data
- create the initial superuser through a management command or normal Django `createsuperuser`
- dashboard routes must require login

A public status page may be implemented later but must be disabled by default.

One exception exists: `GET /api/widget-status` is public and read-only for the phone
widget. A monitor is in it only when the owner gives it a widget name. Read
`docs/decisions/0001-public-widget-status.md` before changing what it returns.

Decisions like this one are recorded in `docs/decisions/`.

---

# 7. Core Data Model

The exact field names may be adjusted to fit Django conventions, but preserve the concepts below.

## Monitor

Required fields/concepts:

```text
id
name
url
enabled

interval_seconds
timeout_seconds

failure_threshold
recovery_threshold

expected_status_min
expected_status_max

follow_redirects

last_checked_at
next_check_at

current_state
last_status_code
last_response_time_ms
last_error

consecutive_failures
consecutive_successes

created_at
updated_at
```

Suggested `current_state` choices:

```text
UNKNOWN
UP
DOWN
```

Default values:

```text
interval_seconds = 300
timeout_seconds = 10
failure_threshold = 2
recovery_threshold = 1
expected_status_min = 200
expected_status_max = 399
follow_redirects = true
enabled = true
```

Allow common intervals in the UI:

```text
1 minute
2 minutes
5 minutes
10 minutes
15 minutes
30 minutes
60 minutes
```

The backend may support arbitrary values >= 60 seconds.

---

## CheckResult

Store every actual check result.

Suggested fields:

```text
id
monitor
checked_at
success
status_code
response_time_ms
error_type
error_message
final_url
```

Keep the model efficient because it can grow quickly.

Add indexes for:

- `monitor, checked_at`
- `checked_at`
- `success`

Do not store the entire HTTP response body.

---

## Incident

Represents one continuous outage.

Suggested fields:

```text
id
monitor
started_at
detected_at
resolved_at

initial_error_type
initial_error_message
initial_status_code

last_error_type
last_error_message
last_status_code

failure_count
recovery_count

down_alert_sent_at
recovery_alert_sent_at
```

An incident is open when:

```text
resolved_at IS NULL
```

There must never be multiple open incidents for the same monitor.

Enforce this in application logic and preferably with a database constraint where practical.

---

# 8. Monitoring Logic

## Check execution

For every enabled monitor that is due:

1. record the start time
2. make an HTTP GET request
3. follow redirects if configured
4. validate the resulting response status
5. measure elapsed time
6. create `CheckResult`
7. update the monitor state counters
8. determine whether a state transition occurred
9. create/resolve an incident when appropriate
10. enqueue notifications after the database transaction commits

Use a recognizable User-Agent such as:

```text
SelfHostedUptimeMonitor/1.0
```

Do not download large responses unnecessarily.

Use streaming or otherwise avoid loading multi-megabyte files into memory.

A check should only need enough information to determine:

- connection success
- TLS success
- final HTTP status
- response latency

---

# 9. What Counts as Healthy

Default healthy response:

```text
HTTP 200 through 399
```

This should be configurable per monitor.

Examples:

```text
200 -> UP
204 -> UP
301 -> UP when redirects are accepted
302 -> UP when redirects are accepted
404 -> DOWN by default
500 -> DOWN
502 -> DOWN
503 -> DOWN
504 -> DOWN
```

If redirects are followed, evaluate the final response status.

---

# 10. Error Classification

Normalize failures into useful categories.

At minimum:

```text
HTTP_ERROR
TIMEOUT
DNS_ERROR
CONNECTION_ERROR
TLS_ERROR
INVALID_URL
UNKNOWN_ERROR
```

Store a human-readable error message as well.

Examples:

```text
HTTP_ERROR: HTTP 502 Bad Gateway
TIMEOUT: Request exceeded 10 seconds
DNS_ERROR: Host could not be resolved
CONNECTION_ERROR: Connection refused
TLS_ERROR: Certificate verification failed
```

Do not expose internal Python tracebacks in notification messages.

Tracebacks may be written to application logs.

---

# 11. Failure Confirmation / Retry Rules

A temporary network hiccup should not immediately create an outage.

Default:

```text
failure_threshold = 2
```

Example:

```text
10:00 -> 200 OK
10:05 -> 502
10:10 -> 502
```

At 10:10:

- monitor becomes DOWN
- incident is created
- DOWN notification is sent

The incident start time should represent the time of the FIRST failed check, not merely the time when the threshold was reached.

Therefore keep enough state to know when the current failure streak began.

If useful, add:

```text
failure_streak_started_at
```

to `Monitor`.

---

# 12. Recovery Logic

Default:

```text
recovery_threshold = 1
```

Example:

```text
10:05 -> failure
10:10 -> failure -> DOWN notification
10:15 -> 200 OK
```

At 10:15:

- monitor becomes UP
- open incident is resolved
- recovery notification is sent
- downtime duration is calculated

Do not create a second incident for repeated failed checks during the same outage.

---

# 13. Notification Philosophy

The application should be quiet when everything is working.

DO NOT send a message after every successful check.

Default notification behavior:

```text
UP -> DOWN       send DOWN alert
DOWN -> DOWN     no repeated alert
DOWN -> UP       send RECOVERY alert
UP -> UP         no alert
UNKNOWN -> UP    no alert
UNKNOWN -> DOWN  send alert after failure threshold
```

Repeated DOWN reminders may be implemented later as an optional setting.

They must be disabled by default.

---

# 14. Email Notifications

Email is a REQUIRED notification channel.

Use SMTP.

All credentials must come from environment variables.

Example variables:

```env
EMAIL_ENABLED=true
EMAIL_HOST=smtp.example.com
EMAIL_PORT=587
EMAIL_USE_TLS=true
EMAIL_USE_SSL=false
EMAIL_HOST_USER=monitor@example.com
EMAIL_HOST_PASSWORD=change-me
EMAIL_FROM=monitor@example.com
ALERT_EMAIL_TO=owner@example.com
```

Support one or more recipient addresses if convenient.

Never commit credentials.

---

# 15. DOWN Email Content

Example:

```text
Subject: [DOWN] Expenshare — HTTP 502

Expenshare is unavailable.

URL: https://expenshare.net/
Status: DOWN
Error: HTTP 502 Bad Gateway
Detected: 2026-08-11 10:10 Europe/Tirane
First failed check: 2026-08-11 10:05 Europe/Tirane
Confirmed failures: 2
Last response time: 184 ms

Incident ID: 142
```

Keep messages concise.

---

# 16. Recovery Email Content

Example:

```text
Subject: [RECOVERED] Expenshare

Expenshare is responding normally again.

URL: https://expenshare.net/
Status: UP
Recovered: 2026-08-11 10:25 Europe/Tirane
Downtime: approximately 20 minutes
HTTP status: 200
Response time: 132 ms

Incident ID: 142
```

The application timezone must be configurable.

Default deployment documentation may use:

```env
TZ=Europe/Tirane
```

Do not hardcode this timezone into application logic.

---

# 17. WhatsApp Notifications

WhatsApp is OPTIONAL.

The monitoring core must not depend on WhatsApp.

Design notifications behind an interface such as:

```python
class NotificationProvider:
    def send_down_alert(self, incident):
        ...

    def send_recovery_alert(self, incident):
        ...
```

Implement:

```text
EmailNotificationProvider
```

first.

A future implementation may add:

```text
WhatsAppNotificationProvider
WebhookNotificationProvider
```

If WhatsApp is implemented:

- prefer an official supported API
- credentials must come from environment variables
- do not use browser automation or fragile WhatsApp Web scraping
- do not promise that WhatsApp delivery is free
- failures in WhatsApp delivery must NOT prevent email fallback
- notification failures must be logged

Desired behavior when both are configured:

```text
Try WhatsApp
    |
    +-- delivered -> done
    |
    +-- fails -> send email fallback
```

Optionally allow email to always be sent as well.

---

# 18. Background Scheduling

Do not create one long-running HTTP request loop inside Django web workers.

Use:

```text
Celery Worker
Celery Beat
Redis
```

Recommended scheduling architecture:

```text
Celery Beat
    |
    every 60 seconds
    |
    v
dispatch_due_monitors
    |
    +--> check_monitor(id=1)
    +--> check_monitor(id=2)
    +--> check_monitor(id=3)
```

The dispatcher queries:

```text
enabled = true
next_check_at <= now
```

For each due monitor:

1. atomically claim/update `next_check_at`
2. enqueue a separate check task

Avoid running two checks for the same monitor concurrently.

Use database locking, an atomic claim, Redis locking, or another robust mechanism.

Do not rely only on in-memory locks.

---

# 19. next_check_at

After claiming a monitor, calculate:

```text
next_check_at = scheduled check time + interval
```

Avoid creating a permanent drift based solely on when a slow worker happened to finish.

If a monitor has been disabled for hours and is re-enabled, schedule a new check immediately or within the next dispatcher cycle.

---

# 20. Request Safety

Only allow:

```text
http://
https://
```

Reject malformed URLs.

By default, prevent monitoring URLs that resolve to:

```text
127.0.0.0/8
::1
link-local addresses
private RFC1918 networks
cloud metadata endpoints
```

unless the operator explicitly enables private-network monitoring.

Suggested environment variable:

```env
ALLOW_PRIVATE_TARGETS=false
```

This reduces SSRF risk.

If private monitoring is enabled, clearly document the security implications.

Do not disable TLS certificate verification globally.

---

# 21. Check Timeouts

Each request must have a strict timeout.

Default:

```text
10 seconds
```

Allow monitor-specific values such as:

```text
3
5
10
15
30
```

Avoid allowing extremely long request times.

Cap at a reasonable maximum, e.g. 60 seconds.

---

# 22. Dashboard

Create a useful dashboard.

The first screen should answer:

> What is currently broken?

Display monitors with:

```text
Name
Current state
URL / hostname
Last check
HTTP status or error
Response time
Uptime percentage
```

Sort DOWN monitors before UP monitors.

Suggested state badges:

```text
UP
DOWN
UNKNOWN
DISABLED
```

Do not rely on color alone; display labels/icons as well.

---

# 23. Monitor Detail Page

Include:

- monitor name
- URL
- current status
- last checked time
- latest HTTP status
- latest response time
- current consecutive failures/successes
- configuration
- recent checks
- recent incidents

Actions:

```text
Check now
Edit
Disable / Enable
Delete
```

`Check now` should enqueue a background check rather than making the browser wait on an external URL.

---

# 24. Monitor Create/Edit Form

Fields:

```text
Name
URL
Enabled
Check interval
Timeout
Failure threshold
Recovery threshold
Expected HTTP range
Follow redirects
```

Use safe defaults.

Make advanced settings visually secondary.

---

# 25. Incident History

Provide a page/table showing:

```text
Monitor
Started
Detected
Resolved
Duration
Cause
Status
```

Allow filtering by:

```text
monitor
open/resolved
date range
```

Open incidents should be visually obvious.

---

# 26. Check History

Do not render tens of thousands of rows at once.

Use pagination.

Show:

```text
Timestamp
Success
HTTP status
Response time
Error
```

Charts are optional for MVP.

If response-time charts are easy to implement without significant complexity, they may be added after the core monitoring behavior is correct.

---

# 27. Uptime Calculation

For MVP, uptime may be calculated from stored check results.

Example:

```text
successful checks / total checks * 100
```

Provide common periods when practical:

```text
24 hours
7 days
30 days
```

Clearly label this as check-based uptime.

Do not pretend this is millisecond-accurate downtime accounting.

Incident durations may be used later for more exact calculations.

---

# 28. Data Retention

Check results can grow quickly.

Default retention:

```text
90 days
```

Make it configurable:

```env
CHECK_RESULT_RETENTION_DAYS=90
```

Create a scheduled cleanup task.

Do NOT delete incident history with the same short retention unless explicitly configured.

---

# 29. Self-Health Endpoint

Expose:

```text
GET /healthz
```

It must not require authentication.

Return:

```json
{
  "status": "ok"
}
```

HTTP 200 only when the Django application itself can serve the request.

A richer endpoint may also validate the database.

Do not leak credentials, versions with known vulnerabilities, environment variables, or internal infrastructure details.

---

# 30. Logging

Use structured, useful logs.

Important events:

```text
monitor check started
monitor check completed
monitor check failed
monitor became DOWN
incident created
monitor recovered
incident resolved
notification sent
notification failed
scheduler claimed monitor
```

Include identifiers such as:

```text
monitor_id
incident_id
```

Never log:

- SMTP passwords
- WhatsApp tokens
- Django secret key
- database passwords

---

# 31. Docker Compose

Provide a production-oriented `compose.yml` containing at least:

```text
web
worker
beat
postgres
redis
```

Suggested shape:

```yaml
services:
  web:
    build: .
    restart: unless-stopped
    env_file: .env
    depends_on:
      - postgres
      - redis
    ports:
      - "127.0.0.1:8000:8000"

  worker:
    build: .
    restart: unless-stopped
    env_file: .env
    command: celery -A config worker -l INFO
    depends_on:
      - postgres
      - redis

  beat:
    build: .
    restart: unless-stopped
    env_file: .env
    command: celery -A config beat -l INFO
    depends_on:
      - postgres
      - redis

  postgres:
    image: postgres:<supported-version>-alpine
    restart: unless-stopped
    volumes:
      - postgres_data:/var/lib/postgresql/data

  redis:
    image: redis:<supported-version>-alpine
    restart: unless-stopped
```

Use actual current supported image versions when implementing.

Do not use `latest` tags for production dependencies.

Add appropriate health checks where helpful.

Persist:

- PostgreSQL data

Do not rely on container filesystem persistence for application state.

---

# 32. Environment Configuration

Provide:

```text
.env.example
```

It should include at least:

```env
DEBUG=false
SECRET_KEY=change-me

ALLOWED_HOSTS=monitor.example.com
CSRF_TRUSTED_ORIGINS=https://monitor.example.com

DATABASE_URL=postgresql://...
REDIS_URL=redis://redis:6379/0

TZ=Europe/Tirane

EMAIL_ENABLED=true
EMAIL_HOST=
EMAIL_PORT=587
EMAIL_USE_TLS=true
EMAIL_USE_SSL=false
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
EMAIL_FROM=
ALERT_EMAIL_TO=

ALLOW_PRIVATE_TARGETS=false

CHECK_RESULT_RETENTION_DAYS=90
```

Do not put actual secrets in `.env.example`.

---

# 33. Production Django Settings

Production settings must include:

```text
DEBUG = False
secure SECRET_KEY
ALLOWED_HOSTS
CSRF_TRUSTED_ORIGINS
secure cookies when behind HTTPS
proxy SSL header when appropriate
```

Use HTTPS in production.

Static files must work without the Django development server.

Use WhiteNoise or a documented Nginx static-files setup.

---

# 34. Reverse Proxy Documentation

Provide an example Nginx configuration for:

```text
monitor.example.com
```

Proxy to:

```text
127.0.0.1:8000
```

Include:

- forwarded host
- forwarded protocol
- client IP headers
- HTTPS setup notes
- Let's Encrypt/Certbot instructions at a high level

Do not expose PostgreSQL or Redis publicly.

---

# 35. Backup Documentation

Document at minimum:

- PostgreSQL backup command
- PostgreSQL restore command
- which Docker volume contains persistent data
- `.env` must be backed up securely but not committed

A monitoring system without recoverable configuration is not finished.

---

# 36. Tests

Core state-machine behavior must be tested thoroughly.

At minimum test:

## Healthy monitor

```text
UNKNOWN -> successful check -> UP
```

## Single temporary failure

With threshold = 2:

```text
UP -> failure -> remains UP
```

No alert.

## Confirmed outage

```text
UP
failure #1
failure #2
DOWN
incident created
one DOWN notification
```

## Continued outage

```text
DOWN
failure
failure
failure
```

No duplicate incident.
No duplicate DOWN notifications.

## Recovery

```text
DOWN
success
UP
incident resolved
one recovery notification
```

## HTTP errors

Test:

```text
404
500
502
503
504
```

## Network errors

Mock:

```text
timeout
DNS failure
connection refused
TLS failure
```

## Redirects

Test enabled and disabled behavior.

## Disabled monitor

Must not be scheduled.

## Notification failure

Monitoring state must still update even if SMTP fails.

## Scheduler concurrency

Ensure the same monitor cannot be claimed repeatedly by concurrent dispatchers.

---

# 37. Test HTTP Calls

Never make unit tests depend on real public websites.

Mock `httpx`, or use a local test HTTP server for integration tests.

Tests must be deterministic.

---

# 38. Database Transactions

State transitions and incident changes must be atomic.

Example:

When a monitor crosses the failure threshold:

```text
update Monitor
create Incident
commit
then enqueue alert
```

Use `transaction.on_commit()` or equivalent so an email is not sent for a transaction that later rolls back.

Apply the same rule for recovery alerts.

---

# 39. Idempotency

Background workers may retry tasks.

Design tasks so retries do not:

- create duplicate incidents
- send duplicate DOWN alerts
- send duplicate recovery alerts
- corrupt failure counters

Use persisted notification timestamps / event state.

Celery retry behavior must be deliberate.

---

# 40. Deletion Rules

Deleting a monitor with historical incidents is destructive.

Prefer:

- soft disabling monitors
- explicit confirmation for permanent deletion

If actual deletion is supported, make cascade behavior clear.

For MVP, a simple confirmation screen is enough.

---

# 41. Security Requirements

Required:

- login required for dashboard
- CSRF protection
- secure cookies in production
- no secrets committed
- URL validation
- SSRF protections
- TLS verification enabled
- database/Redis not publicly exposed
- escaped output in templates
- dependency pinning
- sensible HTTP security headers

Do not build custom authentication cryptography.

Use Django's built-in authentication/password hashing.

---

# 42. Monitoring the Monitor

The documentation must explain that this application cannot reliably alert if its own host goes offline.

Recommend using one external/free uptime check against:

```text
https://monitor.example.com/healthz
```

This can be a third-party uptime service or another independent checker.

The application itself should not pretend it can detect its own total network/server failure.

---

# 43. Optional Application Health Standards

For applications owned by the operator, document a recommended convention:

```text
GET /health/live/
GET /health/ready/
```

Meaning:

```text
/live/  -> web process is alive
/ready/ -> app dependencies required to serve users are healthy
```

Example readiness response:

```json
{
  "status": "ok",
  "checks": {
    "database": "ok",
    "redis": "ok"
  }
}
```

The uptime monitor should still check the public homepage/API entry point as well.

A healthy internal endpoint does not guarantee Nginx/DNS/public routing is working.

---

# 44. Documentation Files

At completion provide:

```text
README.md
AGENTS.md
.env.example
compose.yml
```

README must explain:

1. purpose
2. architecture
3. local setup
4. production deployment
5. creating admin user
6. adding monitors
7. SMTP configuration
8. Celery/Redis architecture
9. migrations
10. backups
11. updating the application
12. troubleshooting
13. why monitoring should run on a separate server

---

# 45. Suggested Repository Structure

Use a simple structure similar to:

```text
/
├── AGENTS.md
├── README.md
├── compose.yml
├── Dockerfile
├── .env.example
├── manage.py
├── requirements/
│   ├── base.txt
│   └── production.txt
├── config/
│   ├── settings.py
│   ├── urls.py
│   ├── celery.py
│   └── wsgi.py
├── monitoring/
│   ├── admin.py
│   ├── apps.py
│   ├── models.py
│   ├── forms.py
│   ├── services/
│   │   ├── checker.py
│   │   ├── state_machine.py
│   │   └── scheduler.py
│   ├── notifications/
│   │   ├── base.py
│   │   └── email.py
│   ├── tasks.py
│   ├── urls.py
│   ├── views.py
│   ├── tests/
│   └── templates/
└── static/
```

Adjust if necessary, but keep business logic out of Django views.

---

# 46. Separation of Responsibilities

Keep these concerns separate.

## `checker.py`

Responsible only for making a request and returning normalized result data.

Example result concept:

```python
CheckOutcome(
    success=True,
    status_code=200,
    response_time_ms=124,
    error_type=None,
    error_message=None,
    final_url="https://example.com/",
)
```

## `state_machine.py`

Responsible for:

- counters
- UP/DOWN transitions
- incidents
- determining notification events

It should not know how SMTP works.

## `notifications/`

Responsible for sending messages.

It should not decide whether a monitor is DOWN.

## `tasks.py`

Responsible for orchestration and Celery integration.

Avoid putting all logic in one task function.

---

# 47. UI Quality

The interface should feel like an operations tool.

Prefer:

- compact information
- clear state badges
- obvious failures
- readable timestamps
- responsive layout
- few clicks

Avoid:

- decorative animations
- excessive gradients
- complicated onboarding
- marketing pages
- unnecessary settings

The dashboard is private operational software.

---

# 48. Date and Time Handling

Store timestamps in UTC.

Display them in the configured Django timezone.

Do not store naive datetimes.

Downtime duration should be computed from timezone-aware timestamps.

---

# 49. Manual Check

A user must be able to press:

```text
Check now
```

Behavior:

1. enqueue a Celery task
2. immediately return UI acknowledgement
3. check runs in worker
4. user can refresh/poll dashboard for result

If HTMX is used, lightweight polling may refresh the monitor status.

Do not make the request synchronously from the web process.

---

# 50. Error Handling

If the monitoring task itself crashes unexpectedly:

- log the exception
- allow Celery's controlled retry mechanism where appropriate
- do not incorrectly mark the target DOWN merely because application code crashed before a real check result existed

Distinguish:

```text
target failure
```

from:

```text
monitoring system internal failure
```

---

# 51. Alert Delivery Failure

If an email cannot be delivered:

- keep the monitor/incident state correct
- log delivery error
- allow controlled retry
- never reopen or duplicate the incident just because notification failed

If possible record notification attempts in a small model.

Optional model:

```text
NotificationAttempt
```

Fields:

```text
incident
event_type
provider
attempted_at
success
error_message
```

This is useful but may be implemented after core MVP if necessary.

---

# 52. MVP Acceptance Criteria

The MVP is complete only when the following scenario works end-to-end.

1. Deploy the app with Docker Compose.
2. Login.
3. Add:

```text
Name: Test Site
URL: https://example.com
Interval: 5 minutes
Failure threshold: 2
```

4. Worker automatically checks it.
5. Dashboard shows UP.
6. Change target/mocking environment so it returns HTTP 502.
7. First failed check does not alert.
8. Second consecutive failed check:
   - monitor becomes DOWN
   - incident is created
   - one DOWN email is sent.
9. More failed checks:
   - no new incident
   - no repeated email.
10. Target returns 200.
11. Next check:
   - monitor becomes UP
   - incident gets `resolved_at`
   - recovery email is sent with downtime.
12. History remains visible after containers restart.
13. Restarting the web container does not erase data.
14. Restarting workers does not create duplicate incidents/alerts.

---

# 53. Implementation Order

Agents should implement in this order.

## Phase 1 — Foundation

- Django project
- PostgreSQL
- Redis
- Celery
- Docker
- authentication
- models/migrations

## Phase 2 — Monitoring Core

- HTTP checker
- normalized outcomes
- scheduler
- check tasks
- state machine
- incidents

## Phase 3 — Alerts

- SMTP settings
- email provider
- DOWN alert
- recovery alert
- idempotency

## Phase 4 — UI

- dashboard
- monitor CRUD
- details
- incidents
- check history
- manual check

## Phase 5 — Reliability

- concurrency protection
- retention cleanup
- tests
- logging
- health endpoint
- production security

## Phase 6 — Deployment Docs

- `.env.example`
- Compose
- Nginx example
- backups
- restore
- update process

## Phase 7 — Optional Integrations

Only after MVP acceptance criteria pass:

- WhatsApp
- webhook
- SSL expiry checks
- public status page
- summary reports

---

# 54. Agent Rules

When an AI coding agent operates on this repository:

1. Read this entire file before making architectural changes.
2. Inspect the current repository before generating new structure.
3. Preserve working code unless there is a concrete reason to replace it.
4. Prefer incremental changes.
5. Run tests after meaningful changes.
6. Run Django system checks.
7. Run migrations in development/test before considering model work complete.
8. Never commit credentials.
9. Never use production secrets in tests.
10. Do not silently weaken TLS or authentication.
11. Do not add optional complexity before the core outage workflow works.
12. Keep monitoring logic testable independently from Celery.
13. Keep notification logic testable independently from the checker.
14. Document new environment variables.
15. Update README when deployment behavior changes.
16. If a choice is ambiguous, choose the simplest industry-standard implementation compatible with this specification.
17. If an existing project convention conflicts with this file, preserve the existing convention when it does not compromise monitoring correctness or security.
18. Do not introduce Kubernetes, Prometheus, Grafana, Kafka, microservices, or other infrastructure unless explicitly requested.

---

# 55. Definition of Done

Do not report the project as complete because the UI renders.

It is complete only after:

```text
scheduled checking works
failure confirmation works
502 detection works
incident creation works
one-time DOWN alert works
continued outage does not spam
recovery detection works
recovery alert works
data survives restart
Docker deployment works
tests pass
production documentation exists
```

The most important behavior is:

> If a hosted application begins returning 502 or becomes unreachable, the owner learns about it shortly after the configured failure threshold, without receiving repetitive messages while everything is healthy.
