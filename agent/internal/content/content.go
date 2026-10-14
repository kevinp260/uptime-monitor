// Package content implements the optional keyword and JSON checks on a response body.
//
// MILESTONE 2. Make the tests pass:  go test ./internal/content/
//
// It mirrors monitoring/services/content_checks.py on the Django side, including the
// exact failure messages, so a failure reads the same whichever location reports it.
// Reading that Python file next to this one is a good way to see how Go differs.
// Everything here is a pure function (no network, no clock).
//
// Decoded JSON in Go is made of: map[string]any (objects), []any (arrays), string,
// bool, nil, and json.Number (numbers, because decodeJSON calls UseNumber). A type
// switch is the idiomatic way to handle "it could be any of these":
//
//	switch v := value.(type) {
//	case string:  ...
//	case []any:   ...
//	}
package content

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// Outcome is the result of the content checks. Message is empty when OK is true.
type Outcome struct {
	OK      bool
	Message string
}

// HasChecks reports whether the monitor configures any content check, i.e. whether
// the checker needs to read the response body at all. Fields that contain only
// spaces do not count.
func HasChecks(m api.Monitor) bool {
	// TODO(milestone 2)
	return false
}

// ParsePath splits "checks.database" or "$.items.0.state" into its segments.
//
// Trim spaces, drop a leading "$.", then split on ".". Return an error when the path
// is empty, or when any segment is empty or contains a space (unicode.IsSpace).
// Use the same error texts as parse_json_path in content_checks.py.
func ParsePath(path string) ([]string, error) {
	// TODO(milestone 2)
	return nil, errors.New("ParsePath is not implemented yet")
}

// Lookup walks decoded JSON along the segments and returns (value, true), or
// (nil, false) when the path does not exist. On an object, a segment is a key. On an
// array, a segment must be a whole number (strconv.Atoi); negative numbers count from
// the end, so "-1" is the last element, like in Python.
func Lookup(data any, segments []string) (any, bool) {
	// TODO(milestone 2)
	return nil, false
}

// ValueMatches compares a decoded JSON value with the expected text from the form
// (trim the expected text first):
//
//	string       exact match ("OK" does not match "ok")
//	nil          expected is "null", ignoring case
//	bool         expected is "true"/"false", ignoring case
//	json.Number  both parse as float64 and are equal (1 matches "1.0")
//	anything else (objects, arrays): decode expected with decodeJSON and compare
//	             with reflect.DeepEqual
func ValueMatches(value any, expected string) bool {
	// TODO(milestone 2)
	return false
}

// Show formats a JSON value for a failure message: a string is wrapped in double
// quotes; anything else is written as compact JSON (use a json.Encoder with
// SetEscapeHTML(false) so "<b>" stays readable, and drop the trailing newline).
// If the text is longer than 80 characters (runes, not bytes!), keep the first 79
// and add "…" — before adding the quotes.
func Show(value any) string {
	// TODO(milestone 2)
	return ""
}

// SizeLabel turns a byte limit into "128 KB" (from 1024 bytes up, whole KB) or
// "500 bytes".
func SizeLabel(maxBytes int) string {
	// TODO(milestone 2)
	return ""
}

// Evaluate runs the monitor's checks, in order: must contain, must not contain, JSON.
// body is at most maxBytes long; truncated says whether the real body was longer.
// The first failing check decides the message; with no failures, OK is true.
//
//  1. Turn body into a string, replacing invalid UTF-8 (strings.ToValidUTF8).
//     Compare keywords case-insensitively (strings.ToLower on both sides).
//  2. KeywordPresent missing  -> `Expected text "X" not found`, plus
//     ` in the first 128 KB` (SizeLabel) when truncated.
//  3. KeywordAbsent present   -> `Unwanted text "X" found`
//  4. JSONPath set:
//     truncated               -> "JSON response is larger than 128 KB"
//     not valid JSON          -> "Response is not valid JSON"   (use decodeJSON)
//     path invalid            -> "Invalid JSON field path X"
//     field missing           -> "JSON field X is missing"
//     JSONExpected set and !ValueMatches -> `JSON field X is <Show(value)>, expected "Y"`
//     JSONExpected empty and value is nil -> "JSON field X is null"
func Evaluate(m api.Monitor, body []byte, truncated bool, maxBytes int) Outcome {
	// TODO(milestone 2)
	return Outcome{}
}

// decodeJSON decodes exactly one JSON value, keeping numbers as json.Number.
// GIVEN: use it in Evaluate and ValueMatches (the tests use it too).
func decodeJSON(data []byte, into any) error {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	if err := dec.Decode(into); err != nil {
		return err
	}
	if _, err := dec.Token(); err != io.EOF {
		return errors.New("trailing data after JSON value")
	}
	return nil
}
