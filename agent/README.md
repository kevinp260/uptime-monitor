# Uptime agent

A small program that checks your monitors **from another place** and reports to your
Uptime Monitor server. With agents running, a site only counts as DOWN when a
**majority of locations** see it down, so a network problem at the monitoring server
alone no longer triggers alerts, and each monitor page shows how every location sees
the site.

```text
                     ┌──────────────── your tailnet ─────────────────┐
  sites  ◀── checks ──  Monitor server (Django + Celery, built-in checker)
  sites  ◀── checks ──  Agent "Frankfurt VPS"  ── fetch monitors / send results ──▶ server
  sites  ◀── checks ──  Agent "Home"           ── fetch monitors / send results ──▶ server
                     └───────────────────────────────────────────────┘
```

It is a single file with no dependencies (about 6 MB), uses a few MB of memory, and
needs only outbound network access. It is written in Go, so there is nothing to
install on the agent machine: no Python, no Docker, no runtime.

## Where to run agents

- **Somewhere other than the monitoring server**, ideally on a different provider or
  in a different region: a cheap VPS, an always-on home machine, a Raspberry Pi.
- Not on the same server as the sites you monitor: if that server dies, its agent dies
  with it. (That is harmless, since an agent that stops reporting stops voting, but it
  adds nothing.)
- **How many:** two agents (three locations in total) is the sweet spot. With three
  locations, one location with a network problem can neither cause a false alarm nor
  hide a real outage. With one agent (two locations), both must agree before anything is
  DOWN, which removes false alarms but means an outage seen from only one place is not
  alerted.

## Install

Needs: a Linux server with systemd (Ubuntu, Debian, Fedora, Raspberry Pi OS ...) that is
on your tailnet. The dashboard and the agent API are only reachable over Tailscale, so
nothing is exposed to the internet.

1. **Join the server to your tailnet** (skip if it already is):
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```
2. **Create the agent** in the dashboard: **Agents → Add an agent**, give it the place's
   name (e.g. "Frankfurt VPS"), and keep the page open: the two lines it shows are
   needed in step 4 and the token is shown only once.
3. **Download the release files.** On GitHub open **Releases**, pick the newest
   "Uptime agent" release and download into one folder on your computer:
   `install.sh`, `uptime-agent.service`, `SHA256SUMS`, and `uptime-agent-linux-amd64`
   (most servers) or `uptime-agent-linux-arm64` (ARM servers, Raspberry Pi; `uname -m`
   on the server prints `aarch64` for those). Copy the folder to the server:
   ```bash
   scp -r uptime-agent/ user@server:~/
   ```
4. **Run the installer** on the server and paste the two lines when asked:
   ```bash
   cd ~/uptime-agent && sudo sh install.sh
   ```
   It checks the download, saves the settings to `/etc/uptime-agent.env` (readable by
   root only), installs and starts the service, and shows its first log lines.
5. **Check** the Agents page: the agent shows **ONLINE** within a minute, and each
   monitor page gets a **Locations** panel.

## Day-to-day

| Task | How |
|---|---|
| Is it running? | Agents page shows ONLINE / OFFLINE, or `systemctl status uptime-agent` |
| Logs | `journalctl -u uptime-agent -f` |
| Upgrade | Download the new release files and run `sudo sh install.sh` again (settings are kept) |
| Restart / stop | `sudo systemctl restart uptime-agent` / `sudo systemctl stop uptime-agent` |
| Pause it without touching the server | Agents page → **Disable**: its token is rejected and it no longer votes. The service retries every 30 seconds and resumes on its own after **Enable** |
| Token leaked or server rebuilt | Agents page → **New token**, then on the server put it in `/etc/uptime-agent.env` and restart |
| Remove | `sudo sh install.sh --uninstall` on the server, then **Delete** on the Agents page |
| Version | `uptime-agent -version` |

Settings in `/etc/uptime-agent.env`:

```env
UPTIME_SERVER_URL=https://monitor-host.your-tailnet.ts.net
UPTIME_AGENT_TOKEN=uma_...
# Optional: how many checks may run at the same time (1-200, default 20)
#UPTIME_AGENT_CONCURRENCY=20
```

Everything else (which sites, intervals, timeouts, content checks) comes from the
server and is picked up automatically within a minute of a change.

## Troubleshooting

| Log message | Meaning and fix |
|---|---|
| `cannot reach the server yet` | The server is down or this machine is not on the tailnet. Check `tailscale status` and `curl $UPTIME_SERVER_URL/healthz`. The agent keeps retrying. |
| `server rejected the agent token (HTTP 401)` | The agent was disabled or given a new token. Enable it, or put the current token in `/etc/uptime-agent.env`. |
| `checked_at is in the future` (rejected results) | This machine's clock is wrong. Turn on time sync: `sudo timedatectl set-ntp true`. |
| `server rejected a result ... disabled` | A monitor was disabled a moment ago; harmless, it disappears on the next config refresh. |
| Every check fails with `Hostname resolves to a private ... address` | The site is on a private network. Allow private targets on the server (`ALLOW_PRIVATE_TARGETS=true`, see the main README) only if that is intended. |

## How it works

- Every minute the agent asks the server for the list of monitors (`GET /api/agent/v1/config`,
  cheap thanks to an ETag), then checks each one at its own interval, up to 20 at once,
  with the same rules as the built-in checker: status range, redirects, timeouts,
  keyword/JSON content checks, TLS certificate expiry.
- Results are sent in batches every 10 seconds (`POST /api/agent/v1/results`). If the
  server is unreachable they are kept (up to 10,000) and sent later; each has a unique
  ID, so a resend never counts twice.
- The server applies the failure and recovery thresholds per location and marks a
  monitor DOWN when a majority of recently active locations see it DOWN. Alerts name
  those locations ("Failing from: Frankfurt VPS, Monitor server").
- Checks never reach private or local addresses unless the server allows it, and
  each check uses a fresh connection so response times are comparable with the
  built-in checker.

## For developers

Go 1.24+, standard library only. Run from this folder:

```bash
go test -race ./...                 # 51 tests
go run ./cmd/uptime-agent -version
```

| Package | Responsibility |
|---|---|
| `internal/config` | Settings from the environment |
| `internal/api` | Server API client; `types.go` is the wire format, pinned by `testdata/contract/` (the Django tests check the same files) |
| `internal/content` | Keyword and JSON checks (mirrors `monitoring/services/content_checks.py`) |
| `internal/check` | One HTTP check (mirrors `monitoring/services/checker.py`), error classification, private-address blocking |
| `internal/scheduler` | When each monitor is due, result buffering, the concurrent runner |
| `cmd/uptime-agent` | Wiring, config refresh, clean shutdown |

**Releasing:** GitHub Actions (`.github/workflows/agent.yml`) tests every pull request
that touches `agent/`. On `main`, when `Version` in `internal/version/version.go` is new,
it builds the Linux binaries and publishes a release with the files listed under
Install. To ship a change: bump the version in the same pull request.

A container image can also be built from `Dockerfile` (`docker build -t uptime-agent agent/`;
run with `--network host` so it can use the host's Tailscale connection).
