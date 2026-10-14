// Package config reads the agent's settings from environment variables.
package config

import (
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"
)

// Config is everything the agent needs before it can talk to the server.
type Config struct {
	ServerURL   string // e.g. https://monitor-host.your-tailnet.ts.net (no trailing slash)
	Token       string // starts with "uma_"
	Concurrency int    // how many checks may run at the same time
}

const (
	DefaultConcurrency = 20
	MaxConcurrency     = 200
)

// Load builds a Config from environment variables, using getenv to read them.
//
// Taking getenv as a parameter (instead of calling os.Getenv directly) lets tests pass
// a fake environment. main.go calls config.Load(os.Getenv).
//
//	UPTIME_SERVER_URL        required, http:// or https://, trailing "/" removed
//	UPTIME_AGENT_TOKEN       required, must start with "uma_"
//	UPTIME_AGENT_CONCURRENCY optional, 1..200, default 20
func Load(getenv func(string) string) (Config, error) {
	cfg := Config{Concurrency: DefaultConcurrency}

	raw := strings.TrimSpace(getenv("UPTIME_SERVER_URL"))
	if raw == "" {
		return Config{}, errors.New("UPTIME_SERVER_URL is required")
	}
	u, err := url.Parse(raw)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return Config{}, fmt.Errorf("UPTIME_SERVER_URL must be an http:// or https:// URL, got %q", raw)
	}
	cfg.ServerURL = strings.TrimRight(raw, "/")

	cfg.Token = strings.TrimSpace(getenv("UPTIME_AGENT_TOKEN"))
	if cfg.Token == "" {
		return Config{}, errors.New("UPTIME_AGENT_TOKEN is required")
	}
	if !strings.HasPrefix(cfg.Token, "uma_") {
		return Config{}, errors.New(`UPTIME_AGENT_TOKEN must start with "uma_" (copy it from the Agents page)`)
	}

	if s := strings.TrimSpace(getenv("UPTIME_AGENT_CONCURRENCY")); s != "" {
		n, err := strconv.Atoi(s)
		if err != nil || n < 1 || n > MaxConcurrency {
			return Config{}, fmt.Errorf("UPTIME_AGENT_CONCURRENCY must be a whole number from 1 to %d, got %q", MaxConcurrency, s)
		}
		cfg.Concurrency = n
	}
	return cfg, nil
}
