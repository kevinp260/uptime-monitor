package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

const testToken = "uma_test-token"

// newServer starts a fake Uptime Monitor. handler gets every request after the auth
// header has been checked.
func newServer(t *testing.T, handler http.HandlerFunc) (*httptest.Server, *Client) {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("Authorization"); got != "Bearer "+testToken {
			t.Errorf("Authorization header = %q, want %q", got, "Bearer "+testToken)
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		if got := r.Header.Get("User-Agent"); got != "uptime-agent/test" {
			t.Errorf("User-Agent = %q, want %q", got, "uptime-agent/test")
		}
		handler(w, r)
	}))
	t.Cleanup(server.Close)
	client := NewClient(server.URL+"/", testToken, "uptime-agent/test", server.Client())
	return server, client
}

func TestFetchConfig(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/api/agent/v1/config" {
			t.Errorf("request = %s %s, want GET /api/agent/v1/config", r.Method, r.URL.Path)
		}
		if r.Header.Get("If-None-Match") != "" {
			t.Errorf("first fetch must not send If-None-Match")
		}
		w.Header().Set("ETag", `"v1"`)
		w.Write(readFixture(t, "config.json"))
	})
	cfg, etag, notModified, err := client.FetchConfig(context.Background(), "")
	if err != nil {
		t.Fatalf("FetchConfig: %v", err)
	}
	if notModified || etag != `"v1"` {
		t.Errorf("notModified=%v etag=%q, want false and \"v1\"", notModified, etag)
	}
	if len(cfg.Monitors) != 2 || cfg.Monitors[0].Name != "Expenshare" {
		t.Errorf("config not decoded: %+v", cfg)
	}
}

func TestFetchConfigNotModified(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("If-None-Match"); got != `"v1"` {
			t.Errorf("If-None-Match = %q, want the previous ETag", got)
		}
		w.WriteHeader(http.StatusNotModified)
	})
	cfg, etag, notModified, err := client.FetchConfig(context.Background(), `"v1"`)
	if err != nil || !notModified || etag != `"v1"` || len(cfg.Monitors) != 0 {
		t.Errorf("got cfg=%+v etag=%q notModified=%v err=%v; want empty, \"v1\", true, nil", cfg, etag, notModified, err)
	}
}

func TestFetchConfigRejectsUnknownSchema(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"schema_version": 2, "monitors": []}`))
	})
	if _, _, _, err := client.FetchConfig(context.Background(), ""); err == nil {
		t.Fatal("expected an error for schema_version 2")
	}
}

func TestErrors(t *testing.T) {
	status := http.StatusUnauthorized
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(status)
		w.Write([]byte(`{"error": "nope"}`))
	})

	_, _, _, err := client.FetchConfig(context.Background(), "")
	if !errors.Is(err, ErrUnauthorized) {
		t.Errorf("401 should return ErrUnauthorized, got %v", err)
	}
	_, err = client.SubmitResults(context.Background(), []Result{{CheckID: "x"}})
	if !errors.Is(err, ErrUnauthorized) {
		t.Errorf("401 on submit should return ErrUnauthorized, got %v", err)
	}

	status = http.StatusBadGateway
	_, _, _, err = client.FetchConfig(context.Background(), "")
	var se *StatusError
	if !errors.As(err, &se) || se.StatusCode != 502 || se.Body != `{"error": "nope"}` {
		t.Errorf("502 should return *StatusError with the code and body, got %#v", err)
	}
}

func TestSubmitResults(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/api/agent/v1/results" {
			t.Errorf("request = %s %s, want POST /api/agent/v1/results", r.Method, r.URL.Path)
		}
		if ct := r.Header.Get("Content-Type"); ct != "application/json" {
			t.Errorf("Content-Type = %q", ct)
		}
		var body ResultsRequest
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Errorf("server could not decode request: %v", err)
			return
		}
		if len(body.Results) != 2 || body.Results[0].StatusCode == nil || *body.Results[0].StatusCode != 200 {
			t.Errorf("unexpected body: %+v", body)
		}
		w.Write(readFixture(t, "results_response.json"))
	})
	now := time.Now()
	resp, err := client.SubmitResults(context.Background(), []Result{
		{CheckID: "a", MonitorID: 1, CheckedAt: now, Success: true, StatusCode: IntPtr(200)},
		{CheckID: "b", MonitorID: 2, CheckedAt: now, ErrorType: "TIMEOUT", ErrorMessage: "Request exceeded 5 seconds"},
	})
	if err != nil {
		t.Fatalf("SubmitResults: %v", err)
	}
	if resp.Accepted != 1 || len(resp.Rejected) != 1 {
		t.Errorf("response not decoded: %+v", resp)
	}
}

func TestSubmitNothingSendsNothing(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		t.Error("an empty batch must not make a request")
	})
	if _, err := client.SubmitResults(context.Background(), nil); err != nil {
		t.Fatal(err)
	}
}

func TestRespectsContext(t *testing.T) {
	_, client := newServer(t, func(w http.ResponseWriter, r *http.Request) {
		<-r.Context().Done() // hang until the client gives up
	})
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, _, _, err := client.FetchConfig(ctx, "")
	if err == nil || time.Since(start) > 2*time.Second {
		t.Errorf("expected a quick context error, got %v after %v", err, time.Since(start))
	}
}
