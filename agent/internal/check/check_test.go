package check

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// Test servers listen on 127.0.0.1, so most tests allow private targets.
var testOpts = Options{UserAgent: "SelfHostedUptimeMonitor/1.0 (agent: test)", MaxRedirects: 10, ContentMaxBytes: 4096, AllowPrivate: true}

func monitor(url string) api.Monitor {
	return api.Monitor{ID: 7, URL: url, TimeoutSeconds: 5, ExpectedStatusMin: 200, ExpectedStatusMax: 399, FollowRedirects: true}
}

func serve(t *testing.T, handler http.HandlerFunc) *httptest.Server {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	return server
}

func run(t *testing.T, m api.Monitor) api.Result {
	t.Helper()
	return Check(context.Background(), NewHTTPClient(testOpts), m, testOpts)
}

func wantFailure(t *testing.T, r api.Result, errorType, message string) {
	t.Helper()
	if r.Success {
		t.Fatalf("expected failure %s, got success: %+v", errorType, r)
	}
	if r.ErrorType != errorType || r.ErrorMessage != message {
		t.Errorf("got %s %q\n    want %s %q", r.ErrorType, r.ErrorMessage, errorType, message)
	}
}

func TestSuccess(t *testing.T) {
	var userAgent string
	server := serve(t, func(w http.ResponseWriter, r *http.Request) {
		userAgent = r.Header.Get("User-Agent")
		w.WriteHeader(http.StatusNoContent)
	})
	before := time.Now().UTC()
	r := run(t, monitor(server.URL+"/healthz"))
	if !r.Success || r.ErrorType != "" || r.ErrorMessage != "" {
		t.Fatalf("expected success, got %+v", r)
	}
	if r.StatusCode == nil || *r.StatusCode != 204 {
		t.Errorf("StatusCode = %v, want 204", r.StatusCode)
	}
	if r.ResponseTimeMS == nil || *r.ResponseTimeMS < 0 || *r.ResponseTimeMS > 2000 {
		t.Errorf("ResponseTimeMS = %v", r.ResponseTimeMS)
	}
	if r.FinalURL != server.URL+"/healthz" || r.MonitorID != 7 {
		t.Errorf("FinalURL = %q, MonitorID = %d", r.FinalURL, r.MonitorID)
	}
	if r.CheckedAt.Before(before.Add(-time.Second)) || r.CheckedAt.Location() != time.UTC {
		t.Errorf("CheckedAt = %v, want the start time in UTC", r.CheckedAt)
	}
	if userAgent != testOpts.UserAgent {
		t.Errorf("site saw User-Agent %q, want %q", userAgent, testOpts.UserAgent)
	}
	if r.TLSExpiresAt != nil {
		t.Errorf("plain HTTP must not report a certificate")
	}
}

func TestHTTPErrorStatuses(t *testing.T) {
	for _, status := range []int{404, 500, 502, 503, 504} {
		server := serve(t, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(status) })
		r := run(t, monitor(server.URL))
		wantFailure(t, r, HTTPError, fmt.Sprintf("HTTP %d %s", status, http.StatusText(status)))
		if r.StatusCode == nil || *r.StatusCode != status || r.ResponseTimeMS == nil {
			t.Errorf("status %d: StatusCode=%v ResponseTimeMS=%v", status, r.StatusCode, r.ResponseTimeMS)
		}
	}
}

func TestCustomStatusRange(t *testing.T) {
	server := serve(t, func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusAccepted) })
	m := monitor(server.URL)
	m.ExpectedStatusMin, m.ExpectedStatusMax = 200, 200
	wantFailure(t, run(t, m), HTTPError, "HTTP 202 Accepted")
}

func TestRedirects(t *testing.T) {
	var hits []string
	server := serve(t, func(w http.ResponseWriter, r *http.Request) {
		hits = append(hits, r.URL.Path)
		switch r.URL.Path {
		case "/":
			http.Redirect(w, r, "/login", http.StatusFound)
		case "/login":
			http.Redirect(w, r, "/ready", http.StatusMovedPermanently)
		default:
			w.Write([]byte("ok"))
		}
	})

	r := run(t, monitor(server.URL+"/"))
	if !r.Success || r.FinalURL != server.URL+"/ready" || *r.StatusCode != 200 {
		t.Fatalf("followed redirects: got %+v", r)
	}
	if strings.Join(hits, ",") != "/,/login,/ready" {
		t.Errorf("requests = %v", hits)
	}

	m := monitor(server.URL + "/")
	m.FollowRedirects = false
	r = run(t, m)
	if !r.Success || *r.StatusCode != 302 || r.FinalURL != server.URL+"/" {
		t.Errorf("not following: a 302 is within 200-399, got %+v", r)
	}
}

func TestTooManyRedirects(t *testing.T) {
	server := serve(t, func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, "/again", http.StatusFound) })
	opts := testOpts
	opts.MaxRedirects = 3
	r := Check(context.Background(), NewHTTPClient(opts), monitor(server.URL), opts)
	wantFailure(t, r, HTTPError, "Too many redirects (more than 3)")
	if r.StatusCode == nil || *r.StatusCode != 302 {
		t.Errorf("StatusCode = %v, want 302", r.StatusCode)
	}
}

func TestTimeout(t *testing.T) {
	t.Parallel()
	server := serve(t, func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-r.Context().Done():
		case <-time.After(5 * time.Second):
		}
	})
	m := monitor(server.URL)
	m.TimeoutSeconds = 1
	start := time.Now()
	r := run(t, m)
	wantFailure(t, r, Timeout, "Request exceeded 1 seconds")
	if took := time.Since(start); took > 3*time.Second {
		t.Errorf("check took %v; the timeout must cover the whole request", took)
	}
	if r.StatusCode != nil || r.ResponseTimeMS == nil {
		t.Errorf("a timeout has no status code but does have an elapsed time: %+v", r)
	}
}

func TestConnectionRefused(t *testing.T) {
	server := httptest.NewServer(http.NotFoundHandler())
	url := server.URL
	server.Close() // nothing listens there now
	wantFailure(t, run(t, monitor(url)), ConnectionError, "Connection failed")
}

func TestInvalidURLs(t *testing.T) {
	tests := map[string]string{
		"ftp://example.com/":           "Only HTTP and HTTPS URLs are allowed",
		"https:///path":                "URL must include a hostname",
		"https://user:pw@example.com/": "Credentials in monitor URLs are not allowed",
		"https://exa mple.com/%zz":     "Malformed URL",
	}
	for url, message := range tests {
		r := run(t, monitor(url))
		wantFailure(t, r, InvalidURL, message)
	}
}

func TestTLS(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {}))
	t.Cleanup(server.Close)
	cert := server.Certificate()

	// server.Client() trusts the test certificate, like a real site with a real CA.
	trusted := Check(context.Background(), server.Client(), monitor(server.URL), testOpts)
	if !trusted.Success {
		t.Fatalf("expected success with a trusted certificate: %+v", trusted)
	}
	if trusted.TLSExpiresAt == nil || !trusted.TLSExpiresAt.Equal(cert.NotAfter) {
		t.Errorf("TLSExpiresAt = %v, want %v", trusted.TLSExpiresAt, cert.NotAfter)
	}
	if trusted.TLSHost != "127.0.0.1" {
		t.Errorf("TLSHost = %q", trusted.TLSHost)
	}

	// The normal client does not trust the self-signed test certificate.
	untrusted := run(t, monitor(server.URL))
	wantFailure(t, untrusted, TLSError, "TLS certificate or handshake validation failed")
}

func TestTLSOnlyOnSuccess(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(500) }))
	t.Cleanup(server.Close)
	r := Check(context.Background(), server.Client(), monitor(server.URL), testOpts)
	if r.Success || r.TLSExpiresAt != nil || r.TLSHost != "" {
		t.Errorf("failed checks must not report a certificate: %+v", r)
	}
}

func TestContentChecks(t *testing.T) {
	server := serve(t, func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/error":
			w.Write([]byte("<h1>Something went wrong</h1>"))
		case "/health":
			w.Header().Set("Content-Type", "application/json")
			json.NewEncoder(w).Encode(map[string]any{"status": "degraded", "checks": map[string]string{"database": "error"}})
		case "/big":
			w.Write([]byte(strings.Repeat("a", 10000) + "needle"))
		case "/gzip":
			if !strings.Contains(r.Header.Get("Accept-Encoding"), "gzip") {
				t.Error("Go's transport should ask for gzip by itself")
			}
			var buf bytes.Buffer
			zw := gzip.NewWriter(&buf)
			zw.Write([]byte("<p>Sign in</p>"))
			zw.Close()
			w.Header().Set("Content-Encoding", "gzip")
			w.Write(buf.Bytes())
		case "/to-maintenance":
			http.Redirect(w, r, "/maintenance", http.StatusFound)
		case "/maintenance":
			w.Write([]byte("Down for maintenance"))
		case "/503":
			w.WriteHeader(503)
			w.Write([]byte("Sign in"))
		}
	})
	with := func(path string, change func(*api.Monitor)) api.Result {
		m := monitor(server.URL + path)
		change(&m)
		return run(t, m)
	}

	r := with("/error", func(m *api.Monitor) { m.KeywordPresent = "Expenshare" })
	wantFailure(t, r, ContentError, `Expected text "Expenshare" not found`)
	if r.StatusCode == nil || *r.StatusCode != 200 {
		t.Errorf("content failures keep the HTTP status: %v", r.StatusCode)
	}

	r = with("/health", func(m *api.Monitor) { m.JSONPath, m.JSONExpected = "checks.database", "ok" })
	wantFailure(t, r, ContentError, `JSON field checks.database is "error", expected "ok"`)

	r = with("/big", func(m *api.Monitor) { m.KeywordPresent = "needle" })
	wantFailure(t, r, ContentError, `Expected text "needle" not found in the first 4 KB`)

	if r = with("/gzip", func(m *api.Monitor) { m.KeywordPresent = "sign in" }); !r.Success {
		t.Errorf("gzip bodies must be decompressed: %+v", r)
	}

	r = with("/to-maintenance", func(m *api.Monitor) { m.KeywordAbsent = "maintenance" })
	wantFailure(t, r, ContentError, `Unwanted text "maintenance" found`)
	if r.FinalURL != server.URL+"/maintenance" {
		t.Errorf("content is checked on the final page, FinalURL = %q", r.FinalURL)
	}

	r = with("/503", func(m *api.Monitor) { m.KeywordPresent = "Sign in" })
	wantFailure(t, r, HTTPError, "HTTP 503 Service Unavailable")
}

func TestBodyNotReadWithoutContentChecks(t *testing.T) {
	t.Parallel()
	server := serve(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
		w.(http.Flusher).Flush()
		<-r.Context().Done() // the body never ends; reading it would hit the timeout
	})
	m := monitor(server.URL)
	m.TimeoutSeconds = 2
	start := time.Now()
	if r := run(t, m); !r.Success {
		t.Fatalf("expected success without reading the body: %+v", r)
	}
	if took := time.Since(start); took > time.Second {
		t.Errorf("took %v: the body must not be read when there are no content checks", took)
	}
}

func TestCheckIDs(t *testing.T) {
	uuid4 := regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	seen := map[string]bool{}
	for i := 0; i < 1000; i++ {
		id := NewCheckID()
		if !uuid4.MatchString(id) {
			t.Fatalf("NewCheckID() = %q is not a version 4 UUID", id)
		}
		if seen[id] {
			t.Fatalf("duplicate id %q", id)
		}
		seen[id] = true
	}
}
