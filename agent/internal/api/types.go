// Package api talks to the Uptime Monitor server.
//
// The types in this file are the wire format. They are GIVEN (not an exercise): the
// JSON field names must match what Django sends and expects, and contract_test.go
// checks them against the shared fixtures in ../../testdata/contract/, which the
// Django test suite checks too.
package api

import "time"

// Config is the response of GET /api/agent/v1/config.
type Config struct {
	SchemaVersion         int       `json:"schema_version"`
	Agent                 AgentInfo `json:"agent"`
	PollIntervalSeconds   int       `json:"poll_interval_seconds"`
	SubmitIntervalSeconds int       `json:"submit_interval_seconds"`
	MaxBatchSize          int       `json:"max_batch_size"`
	UserAgent             string    `json:"user_agent"`
	AllowPrivateTargets   bool      `json:"allow_private_targets"`
	ContentMaxBytes       int       `json:"content_max_bytes"`
	MaxRedirects          int       `json:"max_redirects"`
	Monitors              []Monitor `json:"monitors"`
}

// AgentInfo describes this agent as the server knows it.
type AgentInfo struct {
	Name string `json:"name"`
}

// Monitor is one site to check, with the same settings the built-in checker uses.
type Monitor struct {
	ID                int    `json:"id"`
	Name              string `json:"name"`
	URL               string `json:"url"`
	IntervalSeconds   int    `json:"interval_seconds"`
	TimeoutSeconds    int    `json:"timeout_seconds"`
	ExpectedStatusMin int    `json:"expected_status_min"`
	ExpectedStatusMax int    `json:"expected_status_max"`
	FollowRedirects   bool   `json:"follow_redirects"`
	KeywordPresent    string `json:"keyword_present"`
	KeywordAbsent     string `json:"keyword_absent"`
	JSONPath          string `json:"json_path"`
	JSONExpected      string `json:"json_expected"`
}

// Interval returns the monitor's check interval as a time.Duration.
func (m Monitor) Interval() time.Duration { return time.Duration(m.IntervalSeconds) * time.Second }

// Timeout returns the monitor's request timeout as a time.Duration.
func (m Monitor) Timeout() time.Duration { return time.Duration(m.TimeoutSeconds) * time.Second }

// Result is one check, sent in POST /api/agent/v1/results.
//
// Pointer fields (*int, *time.Time) encode as JSON null when nil: a timeout has no
// status code, a plain-HTTP site has no certificate.
type Result struct {
	CheckID        string     `json:"check_id"`
	MonitorID      int        `json:"monitor_id"`
	CheckedAt      time.Time  `json:"checked_at"`
	Success        bool       `json:"success"`
	StatusCode     *int       `json:"status_code"`
	ResponseTimeMS *int       `json:"response_time_ms"`
	ErrorType      string     `json:"error_type"`
	ErrorMessage   string     `json:"error_message"`
	FinalURL       string     `json:"final_url"`
	TLSExpiresAt   *time.Time `json:"tls_expires_at"`
	TLSHost        string     `json:"tls_host"`
}

// ResultsRequest is the body of POST /api/agent/v1/results.
type ResultsRequest struct {
	Results []Result `json:"results"`
}

// ResultsResponse is the server's reply to a results batch.
type ResultsResponse struct {
	Accepted   int              `json:"accepted"`
	Duplicates int              `json:"duplicates"`
	Rejected   []RejectedResult `json:"rejected"`
}

// RejectedResult explains why one result in a batch was not stored.
type RejectedResult struct {
	Index   int    `json:"index"`
	CheckID any    `json:"check_id"`
	Error   string `json:"error"`
}

// IntPtr is a small helper for filling *int fields: api.IntPtr(200).
func IntPtr(v int) *int { return &v }
