package config

import (
	"strings"
	"testing"
)

// env turns a map into the getenv function Load expects.
func env(values map[string]string) func(string) string {
	return func(key string) string { return values[key] }
}

func TestLoadValid(t *testing.T) {
	cfg, err := Load(env(map[string]string{
		"UPTIME_SERVER_URL":  "https://monitor.example.ts.net/",
		"UPTIME_AGENT_TOKEN": "  uma_abc123  ",
	}))
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if cfg.ServerURL != "https://monitor.example.ts.net" {
		t.Errorf("ServerURL = %q, want the trailing slash removed", cfg.ServerURL)
	}
	if cfg.Token != "uma_abc123" {
		t.Errorf("Token = %q, want surrounding spaces trimmed", cfg.Token)
	}
	if cfg.Concurrency != DefaultConcurrency {
		t.Errorf("Concurrency = %d, want default %d", cfg.Concurrency, DefaultConcurrency)
	}
}

func TestLoadConcurrency(t *testing.T) {
	base := map[string]string{"UPTIME_SERVER_URL": "http://localhost:8000", "UPTIME_AGENT_TOKEN": "uma_x"}
	base["UPTIME_AGENT_CONCURRENCY"] = "5"
	cfg, err := Load(env(base))
	if err != nil || cfg.Concurrency != 5 {
		t.Fatalf("got %+v, %v; want Concurrency 5", cfg, err)
	}
}

func TestLoadErrors(t *testing.T) {
	tests := []struct {
		name    string
		env     map[string]string
		wantErr string // a substring the error message must contain
	}{
		{"missing url", map[string]string{"UPTIME_AGENT_TOKEN": "uma_x"}, "UPTIME_SERVER_URL is required"},
		{"bad scheme", map[string]string{"UPTIME_SERVER_URL": "ftp://x", "UPTIME_AGENT_TOKEN": "uma_x"}, "http:// or https://"},
		{"no host", map[string]string{"UPTIME_SERVER_URL": "https://", "UPTIME_AGENT_TOKEN": "uma_x"}, "http:// or https://"},
		{"missing token", map[string]string{"UPTIME_SERVER_URL": "https://m"}, "UPTIME_AGENT_TOKEN is required"},
		{"wrong token", map[string]string{"UPTIME_SERVER_URL": "https://m", "UPTIME_AGENT_TOKEN": "abc"}, `must start with "uma_"`},
		{"concurrency text", map[string]string{"UPTIME_SERVER_URL": "https://m", "UPTIME_AGENT_TOKEN": "uma_x", "UPTIME_AGENT_CONCURRENCY": "lots"}, "UPTIME_AGENT_CONCURRENCY"},
		{"concurrency zero", map[string]string{"UPTIME_SERVER_URL": "https://m", "UPTIME_AGENT_TOKEN": "uma_x", "UPTIME_AGENT_CONCURRENCY": "0"}, "1 to 200"},
		{"concurrency huge", map[string]string{"UPTIME_SERVER_URL": "https://m", "UPTIME_AGENT_TOKEN": "uma_x", "UPTIME_AGENT_CONCURRENCY": "201"}, "1 to 200"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := Load(env(tt.env))
			if err == nil {
				t.Fatalf("expected an error containing %q, got nil", tt.wantErr)
			}
			if !strings.Contains(err.Error(), tt.wantErr) {
				t.Errorf("error %q does not contain %q", err, tt.wantErr)
			}
		})
	}
}
