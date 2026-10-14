// Package content implements the optional keyword and JSON checks on a response body.
//
// It mirrors monitoring/services/content_checks.py on the Django side, including the
// exact failure messages, so a failure reads the same whichever location reports it.
// Everything here is a pure function (no network, no clock), which makes it a good
// first package to write: read the tests, make them pass one by one.
package content

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"reflect"
	"strconv"
	"strings"
	"unicode"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// Outcome is the result of the content checks. Message is empty when OK is true.
type Outcome struct {
	OK      bool
	Message string
}

const shownValueChars = 80

// HasChecks reports whether the monitor configures any content check, i.e. whether
// the checker needs to read the response body at all.
func HasChecks(m api.Monitor) bool {
	return strings.TrimSpace(m.KeywordPresent) != "" ||
		strings.TrimSpace(m.KeywordAbsent) != "" ||
		strings.TrimSpace(m.JSONPath) != ""
}

// ParsePath splits "checks.database" or "$.items.0.state" into its segments.
func ParsePath(path string) ([]string, error) {
	path = strings.TrimSpace(path)
	path = strings.TrimPrefix(path, "$.")
	if path == "" {
		return nil, errors.New("Enter a field path such as status or checks.database.")
	}
	segments := strings.Split(path, ".")
	for _, segment := range segments {
		if segment == "" || strings.IndexFunc(segment, unicode.IsSpace) >= 0 {
			return nil, errors.New("Use dot-separated field names without spaces, e.g. checks.database or items.0.status.")
		}
	}
	return segments, nil
}

// Lookup walks decoded JSON (maps, slices, values) along the segments. A numeric
// segment indexes a list; negative numbers count from the end, like Python.
func Lookup(data any, segments []string) (any, bool) {
	current := data
	for _, segment := range segments {
		switch node := current.(type) {
		case map[string]any:
			value, ok := node[segment]
			if !ok {
				return nil, false
			}
			current = value
		case []any:
			index, err := strconv.Atoi(segment)
			if err != nil {
				return nil, false
			}
			if index < 0 {
				index += len(node)
			}
			if index < 0 || index >= len(node) {
				return nil, false
			}
			current = node[index]
		default:
			return nil, false
		}
	}
	return current, true
}

// ValueMatches compares a decoded JSON value with the expected text from the form.
// Strings compare exactly; true/false/null ignore case; numbers compare numerically
// (1 matches "1.0"); objects and arrays compare as JSON.
func ValueMatches(value any, expected string) bool {
	expected = strings.TrimSpace(expected)
	switch v := value.(type) {
	case string:
		return v == expected
	case nil:
		return strings.ToLower(expected) == "null"
	case bool:
		return strconv.FormatBool(v) == strings.ToLower(expected)
	case json.Number:
		got, err1 := v.Float64()
		want, err2 := strconv.ParseFloat(expected, 64)
		return err1 == nil && err2 == nil && got == want
	default:
		var parsed any
		if err := decodeJSON([]byte(expected), &parsed); err != nil {
			return false
		}
		return reflect.DeepEqual(parsed, value)
	}
}

// Show formats a JSON value for a failure message: strings in quotes, everything
// else as compact JSON, cut to 80 characters with "…".
func Show(value any) string {
	text := ""
	if s, ok := value.(string); ok {
		text = s
	} else {
		var buf bytes.Buffer
		enc := json.NewEncoder(&buf)
		enc.SetEscapeHTML(false)
		_ = enc.Encode(value)
		text = strings.TrimSuffix(buf.String(), "\n")
	}
	runes := []rune(text)
	if len(runes) > shownValueChars {
		text = string(runes[:shownValueChars-1]) + "…"
	}
	if _, ok := value.(string); ok {
		return `"` + text + `"`
	}
	return text
}

// SizeLabel turns a byte limit into "128 KB" (from 1024 bytes) or "500 bytes".
func SizeLabel(maxBytes int) string {
	if maxBytes >= 1024 {
		return fmt.Sprintf("%d KB", maxBytes/1024)
	}
	return fmt.Sprintf("%d bytes", maxBytes)
}

// Evaluate runs the monitor's checks, in order: must contain, must not contain, JSON.
// body is at most maxBytes long; truncated says whether the real body was longer.
func Evaluate(m api.Monitor, body []byte, truncated bool, maxBytes int) Outcome {
	text := strings.ToValidUTF8(string(body), "�")
	folded := strings.ToLower(text)

	if present := strings.TrimSpace(m.KeywordPresent); present != "" && !strings.Contains(folded, strings.ToLower(present)) {
		where := ""
		if truncated {
			where = " in the first " + SizeLabel(maxBytes)
		}
		return Outcome{Message: fmt.Sprintf(`Expected text "%s" not found%s`, present, where)}
	}
	if absent := strings.TrimSpace(m.KeywordAbsent); absent != "" && strings.Contains(folded, strings.ToLower(absent)) {
		return Outcome{Message: fmt.Sprintf(`Unwanted text "%s" found`, absent)}
	}

	path := strings.TrimSpace(m.JSONPath)
	if path == "" {
		return Outcome{OK: true}
	}
	if truncated {
		return Outcome{Message: "JSON response is larger than " + SizeLabel(maxBytes)}
	}
	var data any
	if err := decodeJSON(body, &data); err != nil {
		return Outcome{Message: "Response is not valid JSON"}
	}
	segments, err := ParsePath(path)
	if err != nil {
		return Outcome{Message: "Invalid JSON field path " + path}
	}
	value, found := Lookup(data, segments)
	if !found {
		return Outcome{Message: fmt.Sprintf("JSON field %s is missing", path)}
	}
	expected := strings.TrimSpace(m.JSONExpected)
	if expected != "" {
		if !ValueMatches(value, expected) {
			return Outcome{Message: fmt.Sprintf(`JSON field %s is %s, expected "%s"`, path, Show(value), expected)}
		}
	} else if value == nil {
		return Outcome{Message: fmt.Sprintf("JSON field %s is null", path)}
	}
	return Outcome{OK: true}
}

// decodeJSON decodes exactly one JSON value, keeping numbers as json.Number.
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
