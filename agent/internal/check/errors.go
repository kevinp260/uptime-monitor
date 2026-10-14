package check

import (
	"errors"
	"time"
)

// MILESTONE 4 (with check.go and id.go). Make the tests pass:  go test ./internal/check/

// Error types, identical to CheckResult.ErrorType on the Django side. GIVEN.
// errors_test.go checks this list against testdata/contract/error_types.json.
const (
	ConnectionError = "CONNECTION_ERROR"
	ContentError    = "CONTENT_ERROR"
	DNSError        = "DNS_ERROR"
	HTTPError       = "HTTP_ERROR"
	InvalidURL      = "INVALID_URL"
	Timeout         = "TIMEOUT"
	TLSError        = "TLS_ERROR"
	UnknownError    = "UNKNOWN_ERROR"
)

// ErrorTypes lists every error type, sorted.
var ErrorTypes = []string{ConnectionError, ContentError, DNSError, HTTPError, InvalidURL, Timeout, TLSError, UnknownError}

// ErrPrivateTarget is returned by the dialer from NewHTTPClient when a monitor's
// host resolves to a private, loopback or otherwise reserved address.
var ErrPrivateTarget = errors.New("Hostname resolves to a private, local, or reserved address")

// Classify turns a request error into an error type and a short, human message.
// The messages match the built-in Python checker word for word.
//
//	errors.Is(err, ErrPrivateTarget)              -> INVALID_URL      ErrPrivateTarget's own text
//	context.DeadlineExceeded, or a net.Error
//	  whose Timeout() is true                     -> TIMEOUT          "Request exceeded 10 seconds"
//	*net.DNSError                                 -> DNS_ERROR        "Host could not be resolved"
//	certificate / handshake errors: x509.UnknownAuthorityError, x509.HostnameError,
//	  x509.CertificateInvalidError, *tls.CertificateVerificationError,
//	  tls.RecordHeaderError, tls.AlertError, or a message containing "tls: "
//	                                              -> TLS_ERROR        "TLS certificate or handshake validation failed"
//	syscall.ECONNREFUSED / ECONNRESET, io.EOF, io.ErrUnexpectedEOF, *net.OpError
//	                                              -> CONNECTION_ERROR "Connection failed"
//	anything else                                 -> UNKNOWN_ERROR    "HTTP client error: " + err.Error()
//
// Order matters: test the rows top to bottom (a timeout is also a *net.OpError).
// Errors arrive wrapped (*url.Error around *net.OpError around ...), so use
// errors.Is for sentinel values and errors.As for types, never a plain type switch:
//
//	var dnsErr *net.DNSError
//	if errors.As(err, &dnsErr) { ... }
func Classify(err error, timeout time.Duration) (errorType, message string) {
	// TODO(milestone 4)
	return "", ""
}
