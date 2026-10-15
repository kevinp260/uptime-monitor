package content

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// decode is a test helper: JSON text -> the same kind of value Evaluate works with.
func decode(t *testing.T, s string) any {
	t.Helper()
	var v any
	if err := decodeJSON([]byte(s), &v); err != nil {
		t.Fatalf("bad test JSON %q: %v", s, err)
	}
	return v
}

func TestHasChecks(t *testing.T) {
	if HasChecks(api.Monitor{}) {
		t.Error("empty monitor should have no checks")
	}
	if HasChecks(api.Monitor{KeywordPresent: "   "}) {
		t.Error("whitespace-only keyword should not count")
	}
	for _, m := range []api.Monitor{{KeywordPresent: "a"}, {KeywordAbsent: "b"}, {JSONPath: "c"}} {
		if !HasChecks(m) {
			t.Errorf("HasChecks(%+v) = false", m)
		}
	}
}

func TestParsePath(t *testing.T) {
	good := map[string][]string{
		"status":          {"status"},
		"checks.database": {"checks", "database"},
		"$.items.0.state": {"items", "0", "state"},
		"  status  ":      {"status"},
	}
	for in, want := range good {
		got, err := ParsePath(in)
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Errorf("ParsePath(%q) = %v, %v; want %v", in, got, err, want)
		}
	}
	for _, bad := range []string{"", "a..b", "has space", ".lead", "trail."} {
		if _, err := ParsePath(bad); err == nil {
			t.Errorf("ParsePath(%q) should fail", bad)
		}
	}
}

func TestLookup(t *testing.T) {
	data := decode(t, `{"items": [{"state": "ok"}, {"state": "down"}], "n": 0, "nested": {"x": null}}`)
	tests := []struct {
		path  string
		want  any
		found bool
	}{
		{"items.1.state", "down", true},
		{"items.-1.state", "down", true},
		{"items.-2.state", "ok", true},
		{"items.5", nil, false},
		{"items.x", nil, false},
		{"n", json.Number("0"), true},
		{"n.x", nil, false},
		{"nested.x", nil, true}, // present, and null
		{"missing", nil, false},
	}
	for _, tt := range tests {
		got, found := Lookup(data, strings.Split(tt.path, "."))
		if found != tt.found || !reflect.DeepEqual(got, tt.want) {
			t.Errorf("Lookup(%q) = %v, %v; want %v, %v", tt.path, got, found, tt.want, tt.found)
		}
	}
}

func TestValueMatches(t *testing.T) {
	tests := []struct {
		json     string
		expected string
		want     bool
	}{
		{`"ok"`, "ok", true},
		{`"ok"`, " ok ", true},
		{`"OK"`, "ok", false}, // strings are exact
		{`true`, "True", true},
		{`false`, "true", false},
		{`null`, "NULL", true},
		{`1`, "1.0", true},
		{`200`, "200", true},
		{`1`, "one", false},
		{`[]`, "[]", true},
		{`{"a": 1}`, `{"a": 1}`, true},
		{`{"a": 1}`, `{"a": 2}`, false},
	}
	for _, tt := range tests {
		if got := ValueMatches(decode(t, tt.json), tt.expected); got != tt.want {
			t.Errorf("ValueMatches(%s, %q) = %v, want %v", tt.json, tt.expected, got, tt.want)
		}
	}
}

func TestShow(t *testing.T) {
	tests := map[string]string{
		`"error"`:       `"error"`,
		`false`:         `false`,
		`null`:          `null`,
		`12.5`:          `12.5`,
		`["a",1]`:       `["a",1]`,
		`{"tag":"<b>"}`: `{"tag":"<b>"}`, // no < escaping
	}
	for in, want := range tests {
		if got := Show(decode(t, in)); got != want {
			t.Errorf("Show(%s) = %s, want %s", in, got, want)
		}
	}
	long := Show(strings.Repeat("é", 200))
	if n := len([]rune(long)); n != 82 || !strings.HasSuffix(long, `…"`) {
		t.Errorf("long strings should be cut to 80 characters plus quotes, got %d: %s", n, long)
	}
}

func TestSizeLabel(t *testing.T) {
	for in, want := range map[int]string{131072: "128 KB", 2048: "2 KB", 1024: "1 KB", 500: "500 bytes"} {
		if got := SizeLabel(in); got != want {
			t.Errorf("SizeLabel(%d) = %q, want %q", in, got, want)
		}
	}
}

func TestEvaluate(t *testing.T) {
	health := `{"status": "degraded", "checks": {"database": "error", "redis": "ok"}}`
	tests := []struct {
		name      string
		monitor   api.Monitor
		body      string
		truncated bool
		maxBytes  int
		want      Outcome
	}{
		{"no checks", api.Monitor{}, "anything", false, 1024, Outcome{OK: true}},
		{"keyword present ignores case", api.Monitor{KeywordPresent: "Sign in"}, "<h1>SIGN IN</h1>", false, 1024, Outcome{OK: true}},
		{"keyword missing", api.Monitor{KeywordPresent: "Sign in"}, "Something went wrong", false, 1024,
			Outcome{Message: `Expected text "Sign in" not found`}},
		{"keyword missing in truncated page", api.Monitor{KeywordPresent: "footer"}, "xxxx", true, 2048,
			Outcome{Message: `Expected text "footer" not found in the first 2 KB`}},
		{"unwanted keyword", api.Monitor{KeywordAbsent: "maintenance"}, "Down for Maintenance", false, 1024,
			Outcome{Message: `Unwanted text "maintenance" found`}},
		{"json equal", api.Monitor{JSONPath: "checks.redis", JSONExpected: "ok"}, health, false, 1024, Outcome{OK: true}},
		{"json mismatch", api.Monitor{JSONPath: "checks.database", JSONExpected: "ok"}, health, false, 1024,
			Outcome{Message: `JSON field checks.database is "error", expected "ok"`}},
		{"json bool mismatch", api.Monitor{JSONPath: "ok", JSONExpected: "true"}, `{"ok": false}`, false, 1024,
			Outcome{Message: `JSON field ok is false, expected "true"`}},
		{"json exists", api.Monitor{JSONPath: "version"}, `{"version": "1.2"}`, false, 1024, Outcome{OK: true}},
		{"json false still exists", api.Monitor{JSONPath: "healthy"}, `{"healthy": false}`, false, 1024, Outcome{OK: true}},
		{"json missing", api.Monitor{JSONPath: "version"}, `{}`, false, 1024, Outcome{Message: "JSON field version is missing"}},
		{"json null", api.Monitor{JSONPath: "version"}, `{"version": null}`, false, 1024, Outcome{Message: "JSON field version is null"}},
		{"not json", api.Monitor{JSONPath: "status"}, "<html>", false, 1024, Outcome{Message: "Response is not valid JSON"}},
		{"trailing garbage", api.Monitor{JSONPath: "status"}, `{"status": "ok"} extra`, false, 1024, Outcome{Message: "Response is not valid JSON"}},
		{"truncated json", api.Monitor{JSONPath: "status"}, `{"status": "ok"`, true, 1024, Outcome{Message: "JSON response is larger than 1 KB"}},
		{"bad path", api.Monitor{JSONPath: "a..b"}, `{}`, false, 1024, Outcome{Message: "Invalid JSON field path a..b"}},
		{"checks run in order", api.Monitor{KeywordPresent: "status", KeywordAbsent: "maintenance", JSONPath: "status", JSONExpected: "ok"},
			`{"status": "ok", "note": "maintenance window"}`, false, 1024, Outcome{Message: `Unwanted text "maintenance" found`}},
		{"invalid utf-8 is tolerated", api.Monitor{KeywordPresent: "café"}, "caf\xff café", false, 1024, Outcome{OK: true}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got := Evaluate(tt.monitor, []byte(tt.body), tt.truncated, tt.maxBytes)
			if got != tt.want {
				t.Errorf("Evaluate() = %+v\n                 want %+v", got, tt.want)
			}
		})
	}
}

// jsAppPages loads the sample pages shared with monitoring/tests/test_content_checks.py.
func jsAppPages(t *testing.T) []struct {
	Name  string `json:"name"`
	HTML  string `json:"html"`
	JSApp bool   `json:"js_app"`
} {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "testdata", "pages", "js_app.json"))
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Pages []struct {
			Name  string `json:"name"`
			HTML  string `json:"html"`
			JSApp bool   `json:"js_app"`
		} `json:"pages"`
	}
	if err := json.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	if len(file.Pages) == 0 {
		t.Fatal("no sample pages")
	}
	return file.Pages
}

func TestLooksLikeJSApp(t *testing.T) {
	for _, page := range jsAppPages(t) {
		t.Run(page.Name, func(t *testing.T) {
			if got := LooksLikeJSApp(page.HTML); got != page.JSApp {
				t.Errorf("LooksLikeJSApp() = %v, want %v (visible text: %d chars)", got, page.JSApp, VisibleTextLength(page.HTML))
			}
		})
	}
}

func TestMissingKeywordHint(t *testing.T) {
	for _, page := range jsAppPages(t) {
		t.Run(page.Name, func(t *testing.T) {
			got := Evaluate(api.Monitor{KeywordPresent: "text that is nowhere"}, []byte(page.HTML), false, 131072)
			want := `Expected text "text that is nowhere" not found`
			if page.JSApp {
				want += ". " + JSShellHint
			}
			if got != (Outcome{Message: want}) {
				t.Errorf("Evaluate() = %+v\nwant message %q", got, want)
			}
		})
	}
	shell := `<div id="root"></div><script src="/a.js"></script>`
	got := Evaluate(api.Monitor{KeywordPresent: "x"}, []byte(shell), true, 2048)
	if want := `Expected text "x" not found in the first 2 KB`; got.Message != want {
		t.Errorf("truncated page: got %q, want %q", got.Message, want)
	}
}
