// Package config reads the agent's settings from environment variables.
//
// MILESTONE 1. Make the tests pass:  go test ./internal/config/
package config

import "errors"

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
//	UPTIME_SERVER_URL        required, http:// or https:// with a host; remove a trailing "/"
//	UPTIME_AGENT_TOKEN       required, must start with "uma_"
//	UPTIME_AGENT_CONCURRENCY optional, a whole number 1..200, default 20
//
// Trim spaces around every value. On a problem, return an error whose message names
// the variable, so the person running the agent knows what to fix. The exact wording
// the tests look for is in config_test.go.
//
// Useful: strings.TrimSpace, strings.TrimRight, strings.HasPrefix, net/url.Parse
// (look at u.Scheme and u.Host), strconv.Atoi, errors.New, fmt.Errorf.
func Load(getenv func(string) string) (Config, error) {
	// TODO(milestone 1): read and validate the three variables.
	return Config{}, errors.New("config.Load is not implemented yet")
}
