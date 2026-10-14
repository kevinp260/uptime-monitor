#!/bin/sh
# Install, upgrade or remove the Uptime Monitor agent on a Linux server with systemd.
#
#   sudo sh install.sh               install or upgrade (asks for the server URL and token)
#   sudo sh install.sh --uninstall   stop and remove the agent
#
# Put this script in the same folder as uptime-agent-linux-amd64 (or -arm64) and
# uptime-agent.service, all downloaded from the same agent release.
#
# The values can also be passed in the environment to skip the questions:
#   sudo UPTIME_SERVER_URL=https://... UPTIME_AGENT_TOKEN=uma_... sh install.sh
set -eu

BIN=/usr/local/bin/uptime-agent
UNIT=/etc/systemd/system/uptime-agent.service
ENV_FILE=/etc/uptime-agent.env
HERE=$(cd "$(dirname "$0")" && pwd)

say() { printf '%s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run this with sudo: sudo sh $0"
command -v systemctl >/dev/null 2>&1 || fail "systemd is required (systemctl not found)"

if [ "${1:-}" = "--uninstall" ]; then
    systemctl disable --now uptime-agent 2>/dev/null || true
    rm -f "$BIN" "$UNIT"
    systemctl daemon-reload
    say "Agent removed. Settings kept in $ENV_FILE (delete it to remove the token)."
    say "Also delete the agent on the Agents page so it stops counting as a location."
    exit 0
fi

# 1. Pick the binary for this machine.
case "$(uname -m)" in
    x86_64 | amd64) ARCH=amd64 ;;
    aarch64 | arm64) ARCH=arm64 ;;
    *) fail "unsupported CPU type $(uname -m); build from source (see agent/README.md)" ;;
esac
SRC_BIN="$HERE/uptime-agent-linux-$ARCH"
[ -f "$SRC_BIN" ] || fail "$SRC_BIN not found: download uptime-agent-linux-$ARCH from the release into $HERE"
[ -f "$HERE/uptime-agent.service" ] || fail "$HERE/uptime-agent.service not found: download it from the release too"
if [ -f "$HERE/SHA256SUMS" ] && command -v sha256sum >/dev/null 2>&1; then
    (cd "$HERE" && grep " uptime-agent-linux-$ARCH\$" SHA256SUMS | sha256sum -c --quiet -) ||
        fail "checksum mismatch for uptime-agent-linux-$ARCH: download it again"
fi

# 2. Settings: keep an existing file (upgrade), otherwise ask once.
if [ -f "$ENV_FILE" ]; then
    say "Keeping existing settings in $ENV_FILE."
    UPTIME_SERVER_URL=$(sed -n 's/^UPTIME_SERVER_URL=//p' "$ENV_FILE" | tail -n 1)
else
    URL=${UPTIME_SERVER_URL:-}
    TOKEN=${UPTIME_AGENT_TOKEN:-}
    if [ -z "$URL" ]; then
        printf 'Server URL (UPTIME_SERVER_URL from the Agents page): '
        read -r URL
    fi
    if [ -z "$TOKEN" ]; then
        printf 'Agent token (UPTIME_AGENT_TOKEN, starts with uma_): '
        if [ -t 0 ]; then stty -echo; fi
        read -r TOKEN
        if [ -t 0 ]; then stty echo; printf '\n'; fi
    fi
    URL=$(printf '%s' "$URL" | sed 's/^UPTIME_SERVER_URL=//; s/[[:space:]]//g; s#/*$##')
    TOKEN=$(printf '%s' "$TOKEN" | sed 's/^UPTIME_AGENT_TOKEN=//; s/[[:space:]]//g')
    case "$URL" in http://* | https://*) ;; *) fail "the server URL must start with https:// (or http://)" ;; esac
    case "$TOKEN" in uma_*) ;; *) fail "the token must start with uma_ (copy it from the Agents page)" ;; esac
    old_umask=$(umask)
    umask 077
    printf 'UPTIME_SERVER_URL=%s\nUPTIME_AGENT_TOKEN=%s\n' "$URL" "$TOKEN" >"$ENV_FILE"
    umask "$old_umask"
    chmod 600 "$ENV_FILE"
    UPTIME_SERVER_URL=$URL
    say "Saved settings to $ENV_FILE (readable by root only)."
fi

# 3. Can this machine reach the server? (Usually: is it on the tailnet?)
if command -v curl >/dev/null 2>&1; then
    if curl -fsS --max-time 10 "$UPTIME_SERVER_URL/healthz" >/dev/null 2>&1; then
        say "Server reachable: $UPTIME_SERVER_URL"
    else
        say "Warning: cannot reach $UPTIME_SERVER_URL/healthz from this machine."
        say "  Check that Tailscale is running here and logged in to your tailnet (tailscale status)."
        say "  Installing anyway; the agent keeps retrying until the server is reachable."
    fi
fi

# 4. Install the program and the service, then (re)start it.
install -m 0755 "$SRC_BIN" "$BIN"
install -m 0644 "$HERE/uptime-agent.service" "$UNIT"
systemctl daemon-reload
systemctl enable uptime-agent >/dev/null 2>&1
systemctl restart uptime-agent
say "Installed $("$BIN" -version)."

sleep 5
if systemctl is-active --quiet uptime-agent; then
    say "The agent is running. It should show as ONLINE on the Agents page within a minute."
else
    say "The agent is not running. Its recent log:"
fi
journalctl -u uptime-agent -n 10 --no-pager 2>/dev/null || true
say ""
say "Follow the log: journalctl -u uptime-agent -f"
