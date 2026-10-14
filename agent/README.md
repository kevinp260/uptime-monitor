# Uptime agent (Go)

A small program that checks your monitors **from another place** and reports to your
Uptime Monitor server. With one or more agents running, a site only counts as DOWN
when a **majority of locations** see it down, so a network problem at the monitoring
server alone no longer wakes you up, and the monitor page shows how each location
sees each site.

```text
                     ┌──────────────── your tailnet ─────────────────┐
  sites  ◀── checks ──  Monitor server (Django + Celery, built-in checker)
  sites  ◀── checks ──  Agent "Frankfurt VPS"  ── GET config / POST results ──▶ Django
  sites  ◀── checks ──  Agent "Home"           ── GET config / POST results ──▶ Django
                     └───────────────────────────────────────────────┘
```

The Django side is finished. **The Go code is yours to write**: the structure, types,
function signatures and tests are here; the function bodies are `TODO`s. Work
through the milestones below and the tests tell you when each part is right.

## Before you start

1. Install Go 1.24 or newer from [go.dev/dl](https://go.dev/dl/) and check with `go version`.
2. In VS Code, install the official **Go** extension (it adds `gopls`: completion,
   go-to-definition, inline errors, and run/debug buttons above each test).
3. Skim [A Tour of Go](https://go.dev/tour/) up to "Methods and interfaces". Keep
   [Go by Example](https://gobyexample.com/) open; it has a short page for nearly
   everything you'll need.

Everything below runs from this `agent/` directory:

```bash
go test ./...                                   # all tests (they fail until you write the code)
go test ./internal/content/                     # one package
go test ./internal/content/ -run TestEvaluate -v   # one test, with output
go test -race ./internal/scheduler/             # with the race detector
go vet ./... && gofmt -l .                      # common mistakes / formatting (gofmt -w . fixes it)
```

Test files are documentation: each one shows exactly what a function must do,
usually as a **table-driven test** (a slice of cases looped over with `t.Run`), the
standard Go style. Read the test before writing the code.

## Layout

| Path | What it is | You write it? |
|---|---|---|
| `internal/api/types.go` | Wire format (JSON structs) | Given |
| `internal/api/contract_test.go` | Checks the types against `testdata/contract/` | Given, already passes |
| `internal/config/` | Read settings from the environment | Milestone 1 |
| `internal/content/` | Keyword and JSON checks on a body | Milestone 2 |
| `internal/api/client.go` | Talk to the server | Milestone 3 |
| `internal/check/` | One HTTP check, error classification, IDs | Milestone 4 |
| `internal/scheduler/schedule.go`, `buffer.go` | When to check, results waiting to send | Milestone 5 |
| `internal/scheduler/runner.go` | Goroutines tying it together | Milestone 6 |
| `cmd/uptime-agent/main.go` | The program | Milestone 7 |
| `internal/check/safety.go` | Block private addresses | Milestone 8 (stretch) |
| `testdata/contract/*.json` | Example API messages, also checked by the Django tests | Given |
| `Dockerfile`, `deploy/` | Running it on a server | Given |

The Go code uses only the standard library: no packages to install.

## Milestones

Do them in order; each builds on the previous ones. When a package's tests pass, commit,
push a branch, and open a pull request. Reviewing it is a good way to get feedback.

### 1. Configuration: `internal/config`

`go test ./internal/config/`

Read three environment variables, validate them, return errors that say what to fix.
**You'll learn:** packages, structs, multiple return values, `error`, the `strings`
and `strconv` packages, passing functions as values (`getenv`).

Tip: Go has no exceptions. Functions return `(value, error)` and callers check
`if err != nil { return ..., err }` right away.

### 2. Content checks: `internal/content`

`go test ./internal/content/`

Port `monitoring/services/content_checks.py` to Go: same rules, same messages. All
pure functions, so this is the best place to get comfortable with the language.
**You'll learn:** slices and maps, `for range`, type switches over decoded JSON
(`map[string]any`, `[]any`, `json.Number`, ...), runes vs bytes, `fmt.Sprintf`.

Tip: start with `SizeLabel` and `HasChecks`, then `ParsePath`, `Lookup`,
`ValueMatches`, `Show`, and finally `Evaluate`, which uses them all.

### 3. API client: `internal/api/client.go`

`go test ./internal/api/`

`FetchConfig` (with ETag caching: the server answers `304 Not Modified` when nothing
changed) and `SubmitResults`. The tests start a fake server with `httptest`.
**You'll learn:** `net/http` clients, `context.Context`, `defer`, JSON encoding and
decoding, sentinel errors (`errors.Is`) and error types (`errors.As`).

### 4. The check: `internal/check`

`go test ./internal/check/`

`validateURL`, `NewCheckID`, `Classify`, then `Check`. Port `check_http_monitor` from
`monitoring/services/checker.py`: follow redirects yourself, measure time to headers,
read the TLS certificate's expiry, read the body only for content checks, and turn
every error into one of the error types. The doc comment on `Check` lists the steps.
The tests run real HTTP and HTTPS servers in-process, including a timeout, a refused
connection and an untrusted certificate.
**You'll learn:** `http.Request`/`Response`, redirects, `context.WithTimeout`,
`io.LimitReader`, `crypto/tls` and `x509`, wrapped errors.

### 5. Schedule and buffer: `internal/scheduler`

`go test ./internal/scheduler/ -run 'Test(Buffer|Take|New|Running|Keeps|Update)'`

Two plain data structures with no goroutines: which monitors are due (keeping a
steady rhythm, never overlapping a monitor with itself), and results waiting to be
sent (oldest first, capped so a long server outage can't fill memory).
**You'll learn:** maps of pointers, `time.Time` arithmetic, slice aliasing (why `Take`
must copy), `sort.Slice`.

### 6. The runner: `internal/scheduler/runner.go`

`go test -race ./internal/scheduler/`

The concurrent heart of the agent: a loop that starts due checks in goroutines (at
most `Concurrency` at once), collects their results, sends batches every few seconds,
retries when the server is unreachable, and shuts down cleanly. The comment on `Run`
suggests a design. These tests take a few seconds because they use real time.
**You'll learn:** goroutines, channels, `select`, `time.Ticker`, `sync.WaitGroup`, a
buffered channel as a semaphore, context cancellation, and the race detector.

### 7. Wire it up: `cmd/uptime-agent/main.go`

No unit tests: run it against your server (see the next section). The comment on
`run` lists the steps.
**You'll learn:** `os/signal` for clean shutdown, `log/slog` structured logs, retry
with backoff, building and cross-compiling a binary.

### 8. Stretch: block private addresses: `internal/check/safety.go`

Delete the `t.Skip` lines in `internal/check/safety_test.go`, then
`go test ./internal/check/`.

The server refuses to monitor private and local addresses unless you allow it; the
agent should too. Do it in the dialer, on the resolved IP, so a public hostname that
resolves to `10.0.0.5` is blocked as well.
**You'll learn:** `net.Dialer.Control`, `net.IP`, defence against server-side request
forgery (SSRF).

## Running it against your server

**Locally, against the Django dev server:**

1. Start Django (`DEBUG=true python manage.py runserver`), sign in, open **Agents**,
   add one called "Laptop" and copy the two lines it shows.
2. To let the agent check sites on your own machine (`localhost`), start Django with
   `ALLOW_PRIVATE_TARGETS=true` (the agent copies that setting from the server).
3. Run the agent:

   ```bash
   UPTIME_SERVER_URL=http://127.0.0.1:8000 UPTIME_AGENT_TOKEN=uma_... go run ./cmd/uptime-agent
   ```

4. Within a few seconds the Agents page shows it **online** and each monitor page has a
   **Locations** panel. Stop a test site and watch both locations agree before the
   monitor goes DOWN. Press Ctrl-C to stop the agent.

**On another server (production):**

1. Install Tailscale on that server and join it to your tailnet. The monitor's dashboard
   and API are only reachable over Tailscale, so nothing new is exposed to the internet.
   Check with `curl https://monitor-host.your-tailnet.ts.net/healthz`.
2. Build a Linux binary on your laptop: `GOOS=linux GOARCH=amd64 go build -o uptime-agent ./cmd/uptime-agent`
   (`GOARCH=arm64` for ARM servers). Copy it over.
3. Follow the comments at the top of `deploy/uptime-agent.service`: install the binary,
   put the two lines from the Agents page into `/etc/uptime-agent.env` (`chmod 600`), and
   enable the service. Logs: `journalctl -u uptime-agent -f`.

   Or with Docker: see the comment at the top of `Dockerfile`.

## How the server uses the results

- Every location (the built-in checker and each agent) applies the monitor's failure
  and recovery thresholds to **its own** checks.
- The monitor is DOWN when a majority of the locations that reported recently see it
  DOWN: 1 of 1, 2 of 2, 2 of 3, 3 of 4 ... A location that has not reported for about
  three check intervals stops voting, so a dead agent can't block alerts.
- The alert says which locations saw the outage ("Failing from: Frankfurt VPS, Monitor server").
- Charts, uptime percentages and slow-response alerts use the built-in checker only, so
  response times from different places are never mixed; the Locations panel shows
  each location's own figures.
- Results are idempotent by `check_id`: resending a batch after a network error is safe.
  Results older than one hour, or for disabled monitors, are rejected and listed in the
  response so you can log them.

## API reference

All requests send `Authorization: Bearer <token>`. Examples of every message are in
`testdata/contract/`.

| Request | Response |
|---|---|
| `GET /api/agent/v1/config` (optional `If-None-Match: <etag>`) | `200` config JSON with an `ETag` header, or `304` when unchanged; `401` bad token |
| `POST /api/agent/v1/results` with `{"results": [...]}` (max 500) | `200 {"accepted", "duplicates", "rejected": [{"index", "check_id", "error"}]}`; `400` malformed; `413` too many |

## Stuck?

Ask Claude for a hint on a specific milestone or test, or open a pull request and ask
for a review. A reference solution that passes every test exists, so hints can be as
small or as big as you want.
