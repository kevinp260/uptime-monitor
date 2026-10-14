package api

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"testing"
	"time"
)

// These tests are GIVEN and should already pass. They prove the Go types above match
// the JSON fixtures that the Django tests also check, so the two sides agree.

func readFixture(t *testing.T, name string) []byte {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "testdata", "contract", name))
	if err != nil {
		t.Fatalf("reading fixture: %v", err)
	}
	return data
}

func decodeStrict(t *testing.T, data []byte, into any) {
	t.Helper()
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields() // a field Django sends that Go doesn't know is a failure
	if err := dec.Decode(into); err != nil {
		t.Fatalf("fixture does not match Go types: %v", err)
	}
}

func keysOf(t *testing.T, data []byte) []string {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(data, &m); err != nil {
		t.Fatal(err)
	}
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func TestConfigFixtureDecodes(t *testing.T) {
	var cfg Config
	decodeStrict(t, readFixture(t, "config.json"), &cfg)
	if cfg.SchemaVersion != 1 || len(cfg.Monitors) != 2 {
		t.Fatalf("unexpected config: %+v", cfg)
	}
	if got := cfg.Monitors[1].JSONPath; got != "checks.database" {
		t.Errorf("JSONPath = %q", got)
	}
	if cfg.Monitors[0].Interval() != 5*time.Minute {
		t.Errorf("Interval() = %v", cfg.Monitors[0].Interval())
	}

	// Every key Django sends must exist in Go, and every Go field must exist in Django.
	encoded, _ := json.Marshal(cfg)
	if !reflect.DeepEqual(keysOf(t, encoded), keysOf(t, readFixture(t, "config.json"))) {
		t.Errorf("Config fields differ from fixture:\n go:      %v\n fixture: %v", keysOf(t, encoded), keysOf(t, readFixture(t, "config.json")))
	}
}

func TestResultsFixtureRoundTrips(t *testing.T) {
	var req ResultsRequest
	decodeStrict(t, readFixture(t, "results_request.json"), &req)
	if len(req.Results) != 2 {
		t.Fatalf("got %d results", len(req.Results))
	}
	failed := req.Results[1]
	if failed.Success || failed.TLSExpiresAt != nil || failed.ErrorType != "CONTENT_ERROR" {
		t.Errorf("unexpected decode: %+v", failed)
	}

	var rawRequest struct{ Results []json.RawMessage }
	_ = json.Unmarshal(readFixture(t, "results_request.json"), &rawRequest)
	encoded, err := json.Marshal(failed)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(keysOf(t, encoded), keysOf(t, rawRequest.Results[1])) {
		t.Errorf("Result fields differ from fixture:\n go:      %v\n fixture: %v", keysOf(t, encoded), keysOf(t, rawRequest.Results[1]))
	}
	if !bytes.Contains(encoded, []byte(`"tls_expires_at":null`)) {
		t.Errorf("nil TLSExpiresAt must encode as null: %s", encoded)
	}
}

func TestResultsResponseFixtureDecodes(t *testing.T) {
	var resp ResultsResponse
	decodeStrict(t, readFixture(t, "results_response.json"), &resp)
	if resp.Accepted != 1 || len(resp.Rejected) != 1 || resp.Rejected[0].Index != 1 {
		t.Errorf("unexpected decode: %+v", resp)
	}
}
