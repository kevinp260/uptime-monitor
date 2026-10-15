package check

import (
	"context"
	"io"
	"net"
	"net/http"
	"strings"
	"testing"
	"time"
)

// lookups is a transport whose first answers are DNS errors, then 200 OK.
type lookups struct {
	errs  []error
	calls int
}

func (l *lookups) RoundTrip(req *http.Request) (*http.Response, error) {
	l.calls++
	if l.calls <= len(l.errs) {
		return nil, l.errs[l.calls-1]
	}
	return &http.Response{StatusCode: 200, Header: http.Header{}, Body: io.NopCloser(strings.NewReader("")), Request: req}, nil
}

var (
	noAnswer = &net.DNSError{Err: "server misbehaving", Name: "example.com", IsTemporary: true}
	notFound = &net.DNSError{Err: "no such host", Name: "example.com", IsNotFound: true}
)

func checkWith(t *testing.T, timeoutSeconds int, errs ...error) (resultType, message string, calls int, success bool) {
	t.Helper()
	old := DNSRetryDelay
	DNSRetryDelay = 10 * time.Millisecond
	t.Cleanup(func() { DNSRetryDelay = old })
	transport := &lookups{errs: errs}
	m := monitor("https://example.com/")
	m.TimeoutSeconds = timeoutSeconds
	r := Check(context.Background(), &http.Client{Transport: transport}, m, testOpts)
	return r.ErrorType, r.ErrorMessage, transport.calls, r.Success
}

func TestDNSNoAnswerIsRetriedOnce(t *testing.T) {
	if _, _, calls, ok := checkWith(t, 5, noAnswer); !ok || calls != 2 {
		t.Errorf("one unanswered lookup: success=%v after %d attempts, want success after 2", ok, calls)
	}
	typ, msg, calls, ok := checkWith(t, 5, noAnswer, noAnswer)
	if ok || typ != DNSError || msg != DNSNoAnswerMessage || calls != 2 {
		t.Errorf("two unanswered lookups: %v %s %q after %d attempts", ok, typ, msg, calls)
	}
}

func TestDNSNameNotFoundIsNotRetried(t *testing.T) {
	typ, msg, calls, _ := checkWith(t, 5, notFound)
	if typ != DNSError || msg != DNSNotFoundMessage || calls != 1 {
		t.Errorf("got %s %q after %d attempts, want %s %q after 1", typ, msg, calls, DNSError, DNSNotFoundMessage)
	}
}

func TestDNSNoRetryWithoutTimeLeft(t *testing.T) {
	// A 1-second timeout leaves no room for the pause plus a fresh attempt.
	if _, msg, calls, _ := checkWith(t, 1, noAnswer); calls != 1 || msg != DNSNoAnswerMessage {
		t.Errorf("got %q after %d attempts, want no retry", msg, calls)
	}
}
